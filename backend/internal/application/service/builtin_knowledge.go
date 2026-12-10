package service

import (
	"context"
	"fmt"
	"sort"
	"strings"
	"sync"
	"time"

	builtinkb "github.com/sefs/metahub/internal/builtin/knowledge"
	"github.com/sefs/metahub/internal/logger"
	"github.com/sefs/metahub/internal/types"
	"github.com/sefs/metahub/internal/types/interfaces"
)

// builtinKnowledgeService turns the code-declared built-in knowledge bases
// into real, per-workspace knowledge bases on first enable, and reports their
// indexing progress back to the settings page.
type builtinKnowledgeService struct {
	repo             interfaces.BuiltinKnowledgeRepository
	kbService        interfaces.KnowledgeBaseService
	knowledgeService interfaces.KnowledgeService
	modelService     interfaces.ModelService
	tenantService    interfaces.TenantService

	// provisioning guards against two concurrent enables of the same entry.
	mu           sync.Mutex
	provisioning map[string]bool
}

// NewBuiltinKnowledgeService creates the built-in knowledge base service.
func NewBuiltinKnowledgeService(
	repo interfaces.BuiltinKnowledgeRepository,
	kbService interfaces.KnowledgeBaseService,
	knowledgeService interfaces.KnowledgeService,
	modelService interfaces.ModelService,
	tenantService interfaces.TenantService,
) interfaces.BuiltinKnowledgeService {
	return &builtinKnowledgeService{
		repo:             repo,
		kbService:        kbService,
		knowledgeService: knowledgeService,
		modelService:     modelService,
		tenantService:    tenantService,
		provisioning:     make(map[string]bool),
	}
}

// List returns the registry merged with the workspace's stored state.
func (s *builtinKnowledgeService) List(
	ctx context.Context, tenantID uint64,
) ([]types.BuiltinKnowledgeBase, error) {
	rows, err := s.repo.ListSettings(ctx, tenantID)
	if err != nil {
		return nil, err
	}
	bySlug := make(map[string]*types.BuiltinKBSettingsRow, len(rows))
	for _, row := range rows {
		if row != nil {
			bySlug[row.Slug] = row
		}
	}

	defs := builtinkb.All()
	out := make([]types.BuiltinKnowledgeBase, 0, len(defs))
	for _, def := range defs {
		item := types.BuiltinKnowledgeBase{
			Slug:        def.Slug,
			Name:        def.Name,
			Description: def.Description,
			Status:      types.BuiltinKBStatusDisabled,
			DocTotal:    len(def.Documents),
		}
		row := bySlug[def.Slug]
		if row != nil {
			item.Enabled = row.Enabled
			item.KnowledgeBaseID = row.KBID
			item.Status = row.Status
			item.Error = row.Error
			item.UpdatedAt = row.UpdatedAt
			if row.Status == "" {
				item.Status = types.BuiltinKBStatusDisabled
			}
		}
		// Progress is derived from the documents themselves so a restarted
		// process never leaves a stale "provisioning" label behind.
		if item.KnowledgeBaseID != "" {
			total, ready, countErr := s.repo.CountDocuments(ctx, tenantID, item.KnowledgeBaseID)
			if countErr == nil && total > 0 {
				item.DocTotal = total
				item.DocReady = ready
				if item.Status != types.BuiltinKBStatusFailed {
					switch {
					case ready >= total:
						item.Status = types.BuiltinKBStatusReady
					default:
						item.Status = types.BuiltinKBStatusIndexing
					}
				}
			}
		}
		out = append(out, item)
	}
	sort.SliceStable(out, func(i, j int) bool { return out[i].Name < out[j].Name })
	return out, nil
}

// SetEnabled flips one entry. Enabling seeds the knowledge base in the
// background so the settings request returns immediately.
func (s *builtinKnowledgeService) SetEnabled(
	ctx context.Context, tenantID uint64, slug string, enabled bool,
) (*types.BuiltinKnowledgeBase, error) {
	def, ok := builtinkb.Get(slug)
	if !ok {
		return nil, fmt.Errorf("unknown built-in knowledge base: %s", slug)
	}

	rows, err := s.repo.ListSettings(ctx, tenantID)
	if err != nil {
		return nil, err
	}
	row := &types.BuiltinKBSettingsRow{TenantID: tenantID, Slug: slug}
	for _, existing := range rows {
		if existing != nil && existing.Slug == slug {
			row = existing
			break
		}
	}
	row.TenantID = tenantID
	row.Slug = slug
	row.Enabled = enabled
	row.UpdatedAt = time.Now()
	if !enabled {
		row.Status = types.BuiltinKBStatusDisabled
		row.Error = ""
	} else if row.KBID == "" || row.Status == types.BuiltinKBStatusDisabled {
		row.Status = types.BuiltinKBStatusProvisioning
		row.Error = ""
	}
	if err := s.repo.UpsertSettings(ctx, row); err != nil {
		return nil, err
	}

	if enabled {
		s.startProvisioning(tenantID, def)
	}

	item := types.BuiltinKnowledgeBase{
		Slug:            def.Slug,
		Name:            def.Name,
		Description:     def.Description,
		Enabled:         row.Enabled,
		Status:          row.Status,
		KnowledgeBaseID: row.KBID,
		DocTotal:        len(def.Documents),
		Error:           row.Error,
		UpdatedAt:       row.UpdatedAt,
	}
	return &item, nil
}

// EnabledKnowledgeBaseIDs returns the seeded knowledge bases that must join
// every retrieval scope of the workspace.
func (s *builtinKnowledgeService) EnabledKnowledgeBaseIDs(
	ctx context.Context, tenantID uint64,
) ([]string, error) {
	rows, err := s.repo.ListSettings(ctx, tenantID)
	if err != nil {
		return nil, err
	}
	ids := make([]string, 0, len(rows))
	for _, row := range rows {
		if row != nil && row.Enabled && row.KBID != "" {
			ids = append(ids, row.KBID)
		}
	}
	return ids, nil
}

func (s *builtinKnowledgeService) startProvisioning(tenantID uint64, def builtinkb.Definition) {
	key := fmt.Sprintf("%d:%s", tenantID, def.Slug)
	s.mu.Lock()
	if s.provisioning[key] {
		s.mu.Unlock()
		return
	}
	s.provisioning[key] = true
	s.mu.Unlock()

	go func() {
		defer func() {
			s.mu.Lock()
			delete(s.provisioning, key)
			s.mu.Unlock()
		}()
		ctx, cancel := context.WithTimeout(context.Background(), 30*time.Minute)
		defer cancel()
		ctx = types.WithExecutionTenant(ctx, tenantID)
		ctx = types.WithCaller(ctx, types.Caller{TenantID: tenantID, Role: types.TenantRoleAdmin})
		// Knowledge base creation resolves the workspace storage engine from
		// the tenant carried in the request context; a background job has to
		// attach it explicitly.
		if tenant, tenantErr := s.tenantService.GetTenantByID(ctx, tenantID); tenantErr == nil && tenant != nil {
			ctx = context.WithValue(ctx, types.TenantInfoContextKey, tenant)
		}
		if err := s.provision(ctx, tenantID, def); err != nil {
			logger.Errorf(ctx, "builtin knowledge: provisioning %s failed: %v", def.Slug, err)
			s.saveFailure(ctx, tenantID, def.Slug, err)
		}
	}()
}

func (s *builtinKnowledgeService) provision(
	ctx context.Context, tenantID uint64, def builtinkb.Definition,
) error {
	kb, err := s.repo.GetKnowledgeBaseBySlug(ctx, tenantID, def.Slug)
	if err != nil {
		return err
	}
	if kb == nil {
		embeddingModelID, summaryModelID, err := s.resolveModels(ctx)
		if err != nil {
			return err
		}
		kb = &types.KnowledgeBase{
			Name:             def.Name,
			Description:      def.Description,
			Type:             types.KnowledgeBaseTypeDocument,
			EmbeddingModelID: embeddingModelID,
			SummaryModelID:   summaryModelID,
			IndexingStrategy: types.DefaultIndexingStrategy(),
			IsBuiltin:        true,
			BuiltinSlug:      def.Slug,
		}
		created, err := s.kbService.CreateKnowledgeBase(ctx, kb)
		if err != nil {
			return fmt.Errorf("create knowledge base: %w", err)
		}
		kb = created
		s.saveState(ctx, tenantID, def.Slug, kb.ID, types.BuiltinKBStatusProvisioning, "", len(def.Documents), 0)
	}

	existingTitles, err := s.repo.ListDocumentTitles(ctx, tenantID, kb.ID)
	if err != nil {
		return err
	}
	have := make(map[string]bool, len(existingTitles))
	for _, title := range existingTitles {
		have[title] = true
	}

	for _, doc := range def.Documents {
		if have[doc.Title] {
			continue
		}
		payload := &types.ManualKnowledgePayload{
			Title:   doc.Title,
			Content: doc.Content,
			Status:  types.ManualKnowledgeStatusPublish,
		}
		if _, err := s.knowledgeService.CreateKnowledgeFromManual(ctx, kb.ID, payload, "builtin"); err != nil {
			return fmt.Errorf("seed document %q: %w", doc.Title, err)
		}
	}

	total, ready, err := s.repo.CountDocuments(ctx, tenantID, kb.ID)
	if err != nil {
		return err
	}
	status := types.BuiltinKBStatusIndexing
	if total > 0 && ready >= total {
		status = types.BuiltinKBStatusReady
	}
	s.saveState(ctx, tenantID, def.Slug, kb.ID, status, "", total, ready)
	return nil
}

// resolveModels picks the workspace defaults for embedding and summary, the
// same pair the knowledge base creation form pre-selects.
func (s *builtinKnowledgeService) resolveModels(
	ctx context.Context,
) (string, string, error) {
	models, err := s.modelService.ListModels(ctx)
	if err != nil {
		return "", "", fmt.Errorf("list models: %w", err)
	}
	var embeddingID, summaryID string
	for _, model := range models {
		if model == nil || model.Status != types.ModelStatusActive {
			continue
		}
		switch model.Type {
		case types.ModelTypeEmbedding:
			if embeddingID == "" || model.IsDefault {
				embeddingID = model.ID
			}
		case types.ModelTypeKnowledgeQA:
			if summaryID == "" || model.IsDefault {
				summaryID = model.ID
			}
		}
	}
	if embeddingID == "" {
		return "", "", fmt.Errorf("workspace has no active embedding model; configure one in settings first")
	}
	return embeddingID, summaryID, nil
}

func (s *builtinKnowledgeService) saveState(
	ctx context.Context, tenantID uint64, slug, kbID, status, errMsg string, total, ready int,
) {
	// Preserve the current toggle: a user may switch the entry off while its
	// documents are still being seeded, and the finishing job must not turn it
	// back on.
	enabled := true
	if rows, err := s.repo.ListSettings(ctx, tenantID); err == nil {
		for _, row := range rows {
			if row != nil && row.Slug == slug {
				enabled = row.Enabled
				break
			}
		}
	}
	row := &types.BuiltinKBSettingsRow{
		TenantID:  tenantID,
		Slug:      slug,
		Enabled:   enabled,
		KBID:      kbID,
		Status:    status,
		DocTotal:  total,
		DocReady:  ready,
		Error:     errMsg,
		UpdatedAt: time.Now(),
	}
	if err := s.repo.UpsertSettings(ctx, row); err != nil {
		logger.Warnf(ctx, "builtin knowledge: saving state for %s failed: %v", slug, err)
	}
}

func (s *builtinKnowledgeService) saveFailure(
	ctx context.Context, tenantID uint64, slug string, cause error,
) {
	rows, err := s.repo.ListSettings(ctx, tenantID)
	if err != nil {
		return
	}
	kbID := ""
	for _, row := range rows {
		if row != nil && row.Slug == slug {
			kbID = row.KBID
			break
		}
	}
	msg := strings.TrimSpace(cause.Error())
	if len(msg) > 500 {
		msg = msg[:500]
	}
	s.saveState(ctx, tenantID, slug, kbID, types.BuiltinKBStatusFailed, msg, 0, 0)
}
