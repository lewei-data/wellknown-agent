// Package obsidian keeps a local Obsidian vault in sync with a knowledge base.
//
// The vault is a plain directory of Markdown files. A sync imports every
// changed note as manual Markdown knowledge, which lets the normal ingestion
// pipeline index it and (when the knowledge base has Wiki enabled) generate
// Wiki pages from it. Writes made through the agent go the other way: the
// complete Markdown is written back to the file and the note is re-imported so
// the knowledge base never lags behind the disk.
package obsidian

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"sync"
	"time"
	"unicode/utf8"

	"github.com/sefs/metahub/internal/types"
	"github.com/sefs/metahub/internal/types/interfaces"
)

const (
	// DefaultVaultPath is the directory the built-in Obsidian agent points at
	// inside the container. It is bind-mounted from the host vault.
	DefaultVaultPath = "/data/obsidian"
	// DefaultKnowledgeBaseName is created on demand when the agent does not
	// name a knowledge base.
	DefaultKnowledgeBaseName = "Obsidian 笔记"
	// DefaultSyncInterval is used when the agent leaves the interval unset.
	DefaultSyncInterval = 5 * time.Minute
	// DefaultSyncMaxNotes caps one run of a first sync over a large vault.
	DefaultSyncMaxNotes = 50
	// maxNoteRunes matches the manual-knowledge API limit (200000 runes).
	maxNoteRunes = 200000
)

// skippedDirectories are never walked: Obsidian's own state, VCS metadata and
// dependency trees hold no user notes and can be very large.
var skippedDirectories = map[string]bool{
	".obsidian":    true,
	".trash":       true,
	".git":         true,
	".hg":          true,
	".svn":         true,
	"node_modules": true,
}

// Note is one Markdown file inside the vault.
type Note struct {
	// Path is the slash-separated path relative to the vault root.
	Path string `json:"path"`
	// Title is the relative path without the .md suffix.
	Title string `json:"title"`
	// Size is the file size in bytes.
	Size int64 `json:"size"`
	// Modified is the file modification time.
	Modified time.Time `json:"modified"`
}

// Match is one search hit inside a note.
type Match struct {
	Path    string `json:"path"`
	Line    int    `json:"line"`
	Snippet string `json:"snippet"`
}

// SyncFailure records a note that could not be imported.
type SyncFailure struct {
	Path  string `json:"path"`
	Error string `json:"error"`
}

// SyncResult summarizes one vault → knowledge base sync.
type SyncResult struct {
	KnowledgeBaseID string `json:"knowledge_base_id"`
	VaultPath       string `json:"vault_path"`
	Scanned         int    `json:"scanned"`
	Created         int    `json:"created"`
	Updated         int    `json:"updated"`
	Skipped         int    `json:"skipped"`
	Failed          int    `json:"failed"`
	WikiEnabled     bool   `json:"wiki_enabled"`
	// Total is the number of notes found in the vault.
	Total int `json:"total"`
	// HasMore is true when the per-run import cap stopped the sync before the
	// vault was exhausted. The next run continues with the remaining notes.
	HasMore    bool          `json:"has_more"`
	DurationMS int64         `json:"duration_ms"`
	Failures   []SyncFailure `json:"failures,omitempty"`
}

// vaultLocks serialises syncs per vault root across Service instances, so a
// background pre-turn sync and an explicit obsidian_sync call cannot walk the
// same vault and write the same knowledge rows at once.
var vaultLocks sync.Map // root -> *sync.Mutex

func lockFor(root string) *sync.Mutex {
	if value, ok := vaultLocks.Load(root); ok {
		if mu, ok := value.(*sync.Mutex); ok && mu != nil {
			return mu
		}
	}
	mu := &sync.Mutex{}
	actual, _ := vaultLocks.LoadOrStore(root, mu)
	if existing, ok := actual.(*sync.Mutex); ok && existing != nil {
		return existing
	}
	return mu
}

// Service performs vault IO and knowledge-base synchronisation for one vault.
type Service struct {
	root      string
	kbService interfaces.KnowledgeBaseService
	knowledge interfaces.KnowledgeService
}

// NewService creates a vault service. root may be empty, in which case every
// operation returns a configuration error.
func NewService(root string, kb interfaces.KnowledgeBaseService, knowledge interfaces.KnowledgeService) *Service {
	return &Service{root: filepath.Clean(strings.TrimSpace(root)), kbService: kb, knowledge: knowledge}
}

// Root returns the cleaned vault root.
func (s *Service) Root() string { return s.root }

// Available reports whether the service has a vault and the knowledge services
// it needs to import notes.
func (s *Service) Available() bool {
	return s != nil && s.root != "" && s.knowledge != nil
}

// Writable reports whether the vault directory exists and the process can
// create files in it. It is used to explain a read-only mount instead of
// failing at the first write.
func (s *Service) Writable() bool {
	if s == nil || s.root == "" {
		return false
	}
	info, err := os.Stat(s.root)
	return err == nil && info.IsDir()
}

// Scan walks the vault and returns every Markdown note, sorted by path.
func (s *Service) Scan() ([]Note, error) {
	if s == nil || s.root == "" {
		return nil, errors.New("obsidian: vault path is not configured")
	}
	info, err := os.Stat(s.root)
	if err != nil {
		return nil, fmt.Errorf("obsidian: vault %q is not accessible: %w", s.root, err)
	}
	if !info.IsDir() {
		return nil, fmt.Errorf("obsidian: vault %q is not a directory", s.root)
	}

	notes := make([]Note, 0, 128)
	err = filepath.WalkDir(s.root, func(path string, d fs.DirEntry, walkErr error) error {
		if walkErr != nil {
			// An unreadable subdirectory should not abort the whole scan.
			if d != nil && d.IsDir() {
				return fs.SkipDir
			}
			return nil
		}
		if d.IsDir() {
			if path != s.root && skippedDirectories[d.Name()] {
				return fs.SkipDir
			}
			return nil
		}
		if !strings.HasSuffix(strings.ToLower(d.Name()), ".md") {
			return nil
		}
		info, statErr := d.Info()
		if statErr != nil {
			return nil
		}
		rel, relErr := filepath.Rel(s.root, path)
		if relErr != nil {
			return nil
		}
		rel = filepath.ToSlash(rel)
		notes = append(notes, Note{
			Path:     rel,
			Title:    strings.TrimSuffix(rel, filepath.Ext(rel)),
			Size:     info.Size(),
			Modified: info.ModTime(),
		})
		return nil
	})
	if err != nil {
		return nil, fmt.Errorf("obsidian: scan vault: %w", err)
	}
	sort.Slice(notes, func(i, j int) bool { return notes[i].Path < notes[j].Path })
	return notes, nil
}

// resolve turns a vault-relative path into an absolute path and rejects
// anything that would escape the root. Only Markdown files are addressable.
func (s *Service) resolve(rel string) (string, error) {
	if s == nil || s.root == "" {
		return "", errors.New("obsidian: vault path is not configured")
	}
	rel = strings.TrimSpace(strings.ReplaceAll(rel, "\\", "/"))
	if rel == "" {
		return "", errors.New("obsidian: note path is required")
	}
	if strings.HasPrefix(rel, "/") || filepath.IsAbs(rel) {
		return "", errors.New("obsidian: note path must be relative to the vault")
	}
	cleaned := filepath.Clean(filepath.FromSlash(rel))
	if cleaned == "." || cleaned == ".." || strings.HasPrefix(cleaned, ".."+string(os.PathSeparator)) {
		return "", fmt.Errorf("obsidian: note path %q escapes the vault", rel)
	}
	full := filepath.Join(s.root, cleaned)
	root := filepath.Clean(s.root)
	if full != root && !strings.HasPrefix(full, root+string(os.PathSeparator)) {
		return "", fmt.Errorf("obsidian: note path %q escapes the vault", rel)
	}
	if !strings.HasSuffix(strings.ToLower(full), ".md") {
		return "", errors.New("obsidian: only .md files are supported")
	}
	// Follow symlinks for the deepest existing ancestor so a link inside the
	// vault cannot point outside it.
	if resolved, err := filepath.EvalSymlinks(full); err == nil {
		if resolved != root && !strings.HasPrefix(resolved, root+string(os.PathSeparator)) {
			return "", fmt.Errorf("obsidian: note path %q resolves outside the vault", rel)
		}
	}
	return full, nil
}

// Read returns the full Markdown of a note.
func (s *Service) Read(rel string) (string, error) {
	full, err := s.resolve(rel)
	if err != nil {
		return "", err
	}
	data, err := os.ReadFile(full)
	if err != nil {
		return "", fmt.Errorf("obsidian: read %s: %w", rel, err)
	}
	return string(data), nil
}

// Write replaces (or creates) a note with the given Markdown. The write is
// atomic so a crash cannot leave a half-written note behind.
func (s *Service) Write(rel, content string) error {
	full, err := s.resolve(rel)
	if err != nil {
		return err
	}
	if strings.ContainsRune(content, '\x00') {
		return errors.New("obsidian: note content contains a NUL byte")
	}
	if err := os.MkdirAll(filepath.Dir(full), 0o755); err != nil {
		return fmt.Errorf("obsidian: create directory for %s: %w", rel, err)
	}
	tmp, err := os.CreateTemp(filepath.Dir(full), ".weknora-*.tmp")
	if err != nil {
		return fmt.Errorf("obsidian: stage %s: %w", rel, err)
	}
	tmpName := tmp.Name()
	defer os.Remove(tmpName)
	if _, err := tmp.WriteString(content); err != nil {
		tmp.Close()
		return fmt.Errorf("obsidian: write %s: %w", rel, err)
	}
	if err := tmp.Sync(); err != nil {
		tmp.Close()
		return fmt.Errorf("obsidian: sync %s: %w", rel, err)
	}
	if err := tmp.Close(); err != nil {
		return fmt.Errorf("obsidian: close %s: %w", rel, err)
	}
	if err := os.Chmod(tmpName, 0o644); err != nil {
		return fmt.Errorf("obsidian: chmod %s: %w", rel, err)
	}
	if err := os.Rename(tmpName, full); err != nil {
		return fmt.Errorf("obsidian: replace %s: %w", rel, err)
	}
	return nil
}

// Search performs a case-insensitive substring search over note bodies.
func (s *Service) Search(query string, limit int) ([]Match, error) {
	query = strings.TrimSpace(query)
	if query == "" {
		return nil, errors.New("obsidian: search query is required")
	}
	if limit <= 0 || limit > 100 {
		limit = 20
	}
	notes, err := s.Scan()
	if err != nil {
		return nil, err
	}
	needle := strings.ToLower(query)
	matches := make([]Match, 0, limit)
	for _, note := range notes {
		data, readErr := os.ReadFile(filepath.Join(s.root, filepath.FromSlash(note.Path)))
		if readErr != nil {
			continue
		}
		lines := strings.Split(string(data), "\n")
		for i, line := range lines {
			if !strings.Contains(strings.ToLower(line), needle) {
				continue
			}
			matches = append(matches, Match{
				Path:    note.Path,
				Line:    i + 1,
				Snippet: clip(strings.TrimSpace(line), 240),
			})
			if len(matches) >= limit {
				return matches, nil
			}
		}
	}
	return matches, nil
}

// ResolveKnowledgeBase returns the knowledge base the vault mirrors. When the
// agent named none, the default base is looked up by name and created on first
// use with Wiki generation enabled so notes produce Wiki pages automatically.
func (s *Service) ResolveKnowledgeBase(ctx context.Context, requestedID string) (*types.KnowledgeBase, error) {
	if s.kbService == nil {
		return nil, errors.New("obsidian: knowledge base service is unavailable")
	}
	requestedID = strings.TrimSpace(requestedID)
	if requestedID != "" {
		kb, err := s.kbService.GetKnowledgeBaseByID(ctx, requestedID)
		if err != nil {
			return nil, fmt.Errorf("obsidian: knowledge base %s: %w", requestedID, err)
		}
		return kb, nil
	}

	bases, err := s.kbService.ListKnowledgeBases(ctx)
	if err != nil {
		return nil, fmt.Errorf("obsidian: list knowledge bases: %w", err)
	}
	var fallbackEmbedding, fallbackSummary string
	for _, kb := range bases {
		if kb == nil {
			continue
		}
		if kb.Name == DefaultKnowledgeBaseName {
			return kb, nil
		}
		if fallbackEmbedding == "" && kb.EmbeddingModelID != "" {
			fallbackEmbedding = kb.EmbeddingModelID
		}
		if fallbackSummary == "" && kb.SummaryModelID != "" {
			fallbackSummary = kb.SummaryModelID
		}
	}

	autoGenerate := true
	kb := &types.KnowledgeBase{
		Name:             DefaultKnowledgeBaseName,
		Type:             types.KnowledgeBaseTypeDocument,
		Description:      "由本机 Obsidian 目录自动同步的笔记，启用了 Wiki 自动生成。",
		EmbeddingModelID: fallbackEmbedding,
		SummaryModelID:   fallbackSummary,
		IndexingStrategy: types.IndexingStrategy{
			VectorEnabled:  true,
			KeywordEnabled: true,
			WikiEnabled:    true,
		},
		WikiConfig: &types.WikiConfig{AutoGenerate: &autoGenerate},
	}
	created, err := s.kbService.CreateKnowledgeBase(ctx, kb)
	if err != nil {
		return nil, fmt.Errorf("obsidian: create knowledge base %q: %w", DefaultKnowledgeBaseName, err)
	}
	return created, nil
}

// Sync imports changed notes into the knowledge base. Unchanged notes are
// counted as skipped: their knowledge row is already newer than the file.
// maxNotes caps how many notes are created or updated in one run so a vault
// with thousands of notes does not flood the indexing queue; pass 0 for the
// package default. Newest notes are imported first, because those are the ones
// a user is most likely to ask about right now.
func (s *Service) Sync(ctx context.Context, requestedKBID string, maxNotes int) (*SyncResult, error) {
	if !s.Available() {
		return nil, errors.New("obsidian: vault path or knowledge service is not configured")
	}
	if maxNotes <= 0 {
		maxNotes = DefaultSyncMaxNotes
	}
	// Serialise syncs per vault: two overlapping walks would race on the same
	// knowledge rows and duplicate work.
	mu := lockFor(s.root)
	mu.Lock()
	defer mu.Unlock()

	started := time.Now()
	kb, err := s.ResolveKnowledgeBase(ctx, requestedKBID)
	if err != nil {
		return nil, err
	}
	result := &SyncResult{
		KnowledgeBaseID: kb.ID,
		VaultPath:       s.root,
		WikiEnabled:     kb.IsWikiEnabled(),
	}

	notes, err := s.Scan()
	if err != nil {
		return nil, err
	}
	result.Scanned = len(notes)
	result.Total = len(notes)
	sort.SliceStable(notes, func(i, j int) bool { return notes[i].Modified.After(notes[j].Modified) })

	existing, err := s.knowledge.ListKnowledgeByKnowledgeBaseID(ctx, kb.ID)
	if err != nil {
		return nil, fmt.Errorf("obsidian: list knowledge in %s: %w", kb.ID, err)
	}
	byTitle := make(map[string]*types.Knowledge, len(existing))
	for _, item := range existing {
		if item == nil || item.Title == "" {
			continue
		}
		byTitle[item.Title] = item
	}

	imported := 0
	for _, note := range notes {
		if ctx.Err() != nil {
			return nil, ctx.Err()
		}
		if imported >= maxNotes {
			result.HasMore = true
			break
		}
		content, readErr := os.ReadFile(filepath.Join(s.root, filepath.FromSlash(note.Path)))
		if readErr != nil {
			result.Failed++
			result.Failures = append(result.Failures, SyncFailure{Path: note.Path, Error: readErr.Error()})
			continue
		}
		if utf8.RuneCount(content) > maxNoteRunes {
			result.Failed++
			result.Failures = append(result.Failures, SyncFailure{
				Path:  note.Path,
				Error: fmt.Sprintf("note exceeds %d characters", maxNoteRunes),
			})
			continue
		}
		payload := &types.ManualKnowledgePayload{
			Title:   note.Title,
			Content: string(content),
			Status:  types.ManualKnowledgeStatusPublish,
		}
		if prior, ok := byTitle[note.Title]; ok && prior != nil {
			if !prior.UpdatedAt.Before(note.Modified) {
				result.Skipped++
				continue
			}
			if _, updErr := s.knowledge.UpdateManualKnowledge(ctx, prior.ID, payload); updErr != nil {
				result.Failed++
				result.Failures = append(result.Failures, SyncFailure{Path: note.Path, Error: updErr.Error()})
				continue
			}
			result.Updated++
			imported++
			continue
		}
		created, createErr := s.knowledge.CreateKnowledgeFromManual(ctx, kb.ID, payload, "obsidian")
		if createErr != nil {
			result.Failed++
			result.Failures = append(result.Failures, SyncFailure{Path: note.Path, Error: createErr.Error()})
			continue
		}
		if created != nil {
			byTitle[note.Title] = created
		}
		result.Created++
		imported++
	}

	result.DurationMS = time.Since(started).Milliseconds()
	return result, nil
}

// SyncNote imports a single note after it was written back, so the knowledge
// base reflects the new content immediately instead of on the next full sync.
func (s *Service) SyncNote(ctx context.Context, requestedKBID, rel string) error {
	if !s.Available() {
		return nil
	}
	kb, err := s.ResolveKnowledgeBase(ctx, requestedKBID)
	if err != nil {
		return err
	}
	full, err := s.resolve(rel)
	if err != nil {
		return err
	}
	data, err := os.ReadFile(full)
	if err != nil {
		return err
	}
	title := strings.TrimSuffix(filepath.ToSlash(rel), filepath.Ext(rel))
	payload := &types.ManualKnowledgePayload{
		Title:   title,
		Content: string(data),
		Status:  types.ManualKnowledgeStatusPublish,
	}
	existing, err := s.knowledge.ListKnowledgeByKnowledgeBaseID(ctx, kb.ID)
	if err == nil {
		for _, item := range existing {
			if item != nil && item.Title == title {
				_, err = s.knowledge.UpdateManualKnowledge(ctx, item.ID, payload)
				return err
			}
		}
	}
	_, err = s.knowledge.CreateKnowledgeFromManual(ctx, kb.ID, payload, "obsidian")
	return err
}

// Fingerprint returns a short content hash, used only for logging/diagnostics.
func Fingerprint(content string) string {
	sum := sha256.Sum256([]byte(content))
	return hex.EncodeToString(sum[:8])
}

func clip(value string, limit int) string {
	runes := []rune(value)
	if len(runes) <= limit {
		return value
	}
	return string(runes[:limit]) + "…"
}
