package tools

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"

	"github.com/sefs/metahub/internal/obsidian"
	"github.com/sefs/metahub/internal/types"
)

// Obsidian vault tools. They are registered only for agents that point at a
// vault (CustomAgentConfig.ObsidianVaultPath) and operate on Markdown files
// inside that directory. The knowledge base keeps a mirror of every note, so
// the tools never need the model to handle document IDs.

const obsidianListNotesSchema = `{
  "type": "object",
  "properties": {
    "directory": {
      "type": "string",
      "description": "Optional vault-relative directory to list; omit for the whole vault"
    },
    "limit": {
      "type": "integer",
      "description": "Maximum notes to return (default 100, max 500)",
      "minimum": 1,
      "maximum": 500
    }
  }
}`

const obsidianReadNoteSchema = `{
  "type": "object",
  "properties": {
    "path": {
      "type": "string",
      "description": "Vault-relative note path, e.g. 公司/周报/2026-W49.md"
    }
  },
  "required": ["path"]
}`

const obsidianSearchNotesSchema = `{
  "type": "object",
  "properties": {
    "query": {
      "type": "string",
      "description": "Case-insensitive text to find in note bodies"
    },
    "limit": {
      "type": "integer",
      "description": "Maximum matches to return (default 20, max 100)",
      "minimum": 1,
      "maximum": 100
    }
  },
  "required": ["query"]
}`

const obsidianWriteNoteSchema = `{
  "type": "object",
  "properties": {
    "path": {
      "type": "string",
      "description": "Vault-relative path of the note to write; must end in .md"
    },
    "content": {
      "type": "string",
      "description": "Complete Markdown content. Read the note first and preserve frontmatter, tags and links."
    }
  },
  "required": ["path", "content"]
}`

const obsidianSyncSchema = `{
  "type": "object",
  "properties": {
    "force": {
      "type": "boolean",
      "description": "Reserved; a sync always re-checks modification times"
    }
  }
}`

var (
	obsidianListNotesTool = BaseTool{
		name:        ToolObsidianListNotes,
		description: "List Markdown notes in the configured Obsidian vault. Returns vault-relative paths, sizes and modification times.",
		schema:      json.RawMessage(obsidianListNotesSchema),
	}
	obsidianReadNoteTool = BaseTool{
		name:        ToolObsidianReadNote,
		description: "Read one Obsidian note's complete Markdown. Always read before writing so frontmatter, tags and links survive.",
		schema:      json.RawMessage(obsidianReadNoteSchema),
	}
	obsidianSearchNotesTool = BaseTool{
		name:        ToolObsidianSearchNotes,
		description: "Search the Obsidian vault body text (case-insensitive) and return matching lines with their note path and line number.",
		schema:      json.RawMessage(obsidianSearchNotesSchema),
	}
	obsidianWriteNoteTool = BaseTool{
		name:        ToolObsidianWriteNote,
		description: "Write a complete Markdown note back to the Obsidian vault, then re-import it so the knowledge base and Wiki stay current. Requires write-back to be enabled.",
		schema:      json.RawMessage(obsidianWriteNoteSchema),
	}
	obsidianSyncTool = BaseTool{
		name:        ToolObsidianSync,
		description: "Synchronise the Obsidian vault into its knowledge base: import new notes, update changed ones, and trigger Wiki generation for them.",
		schema:      json.RawMessage(obsidianSyncSchema),
	}
)

// ObsidianListNotesTool lists notes in the vault.
type ObsidianListNotesTool struct {
	BaseTool
	service *obsidian.Service
}

// NewObsidianListNotesTool creates an obsidian_list_notes tool.
func NewObsidianListNotesTool(service *obsidian.Service) *ObsidianListNotesTool {
	return &ObsidianListNotesTool{BaseTool: obsidianListNotesTool, service: service}
}

// Execute lists vault notes, optionally restricted to one directory.
func (t *ObsidianListNotesTool) Execute(ctx context.Context, args json.RawMessage) (*types.ToolResult, error) {
	var input struct {
		Directory string `json:"directory"`
		Limit     int    `json:"limit"`
	}
	if err := json.Unmarshal(args, &input); err != nil {
		return failure("obsidian_list_notes: invalid arguments: %v", err)
	}
	if !t.service.Available() {
		return failure("obsidian: vault path is not configured for this agent")
	}
	notes, err := t.service.Scan()
	if err != nil {
		return failure("obsidian_list_notes: %v", err)
	}
	prefix := strings.Trim(strings.TrimSpace(input.Directory), "/")
	limit := input.Limit
	if limit <= 0 || limit > 500 {
		limit = 100
	}
	var sb strings.Builder
	count := 0
	for _, note := range notes {
		if prefix != "" && note.Path != prefix && !strings.HasPrefix(note.Path, prefix+"/") {
			continue
		}
		if count >= limit {
			break
		}
		fmt.Fprintf(&sb, "- %s (%d bytes, %s)\n", note.Path, note.Size, note.Modified.Format("2006-01-02 15:04"))
		count++
	}
	if count == 0 {
		return &types.ToolResult{Success: true, Output: "vault 中没有匹配的笔记。", Data: map[string]interface{}{"count": 0}}, nil
	}
	header := fmt.Sprintf("vault 共 %d 篇笔记，下列出 %d 篇：\n", len(notes), count)
	return &types.ToolResult{
		Success: true,
		Output:  header + sb.String(),
		Data:    map[string]interface{}{"count": count, "total": len(notes)},
	}, nil
}

// ObsidianReadNoteTool reads one note.
type ObsidianReadNoteTool struct {
	BaseTool
	service *obsidian.Service
}

// NewObsidianReadNoteTool creates an obsidian_read_note tool.
func NewObsidianReadNoteTool(service *obsidian.Service) *ObsidianReadNoteTool {
	return &ObsidianReadNoteTool{BaseTool: obsidianReadNoteTool, service: service}
}

// Execute returns the note body.
func (t *ObsidianReadNoteTool) Execute(ctx context.Context, args json.RawMessage) (*types.ToolResult, error) {
	var input struct {
		Path string `json:"path"`
	}
	if err := json.Unmarshal(args, &input); err != nil {
		return failure("obsidian_read_note: invalid arguments: %v", err)
	}
	if !t.service.Available() {
		return failure("obsidian: vault path is not configured for this agent")
	}
	content, err := t.service.Read(input.Path)
	if err != nil {
		return failure("obsidian_read_note: %v", err)
	}
	return &types.ToolResult{
		Success: true,
		Output:  content,
		Data:    map[string]interface{}{"path": input.Path, "bytes": len(content)},
	}, nil
}

// ObsidianSearchNotesTool searches note bodies.
type ObsidianSearchNotesTool struct {
	BaseTool
	service *obsidian.Service
}

// NewObsidianSearchNotesTool creates an obsidian_search_notes tool.
func NewObsidianSearchNotesTool(service *obsidian.Service) *ObsidianSearchNotesTool {
	return &ObsidianSearchNotesTool{BaseTool: obsidianSearchNotesTool, service: service}
}

// Execute runs the search.
func (t *ObsidianSearchNotesTool) Execute(ctx context.Context, args json.RawMessage) (*types.ToolResult, error) {
	var input struct {
		Query string `json:"query"`
		Limit int    `json:"limit"`
	}
	if err := json.Unmarshal(args, &input); err != nil {
		return failure("obsidian_search_notes: invalid arguments: %v", err)
	}
	if !t.service.Available() {
		return failure("obsidian: vault path is not configured for this agent")
	}
	matches, err := t.service.Search(input.Query, input.Limit)
	if err != nil {
		return failure("obsidian_search_notes: %v", err)
	}
	if len(matches) == 0 {
		return &types.ToolResult{Success: true, Output: "没有命中。", Data: map[string]interface{}{"matches": 0}}, nil
	}
	var sb strings.Builder
	for _, match := range matches {
		fmt.Fprintf(&sb, "- %s:%d — %s\n", match.Path, match.Line, match.Snippet)
	}
	return &types.ToolResult{
		Success: true,
		Output:  sb.String(),
		Data:    map[string]interface{}{"matches": len(matches)},
	}, nil
}

// ObsidianWriteNoteTool writes a note back to the vault.
type ObsidianWriteNoteTool struct {
	BaseTool
	service         *obsidian.Service
	writeBack       bool
	knowledgeBaseID string
}

// NewObsidianWriteNoteTool creates an obsidian_write_note tool.
func NewObsidianWriteNoteTool(service *obsidian.Service, writeBack bool, knowledgeBaseID string) *ObsidianWriteNoteTool {
	return &ObsidianWriteNoteTool{
		BaseTool:        obsidianWriteNoteTool,
		service:         service,
		writeBack:       writeBack,
		knowledgeBaseID: knowledgeBaseID,
	}
}

// Execute writes the note and re-imports it.
func (t *ObsidianWriteNoteTool) Execute(ctx context.Context, args json.RawMessage) (*types.ToolResult, error) {
	var input struct {
		Path    string `json:"path"`
		Content string `json:"content"`
	}
	if err := json.Unmarshal(args, &input); err != nil {
		return failure("obsidian_write_note: invalid arguments: %v", err)
	}
	if !t.service.Available() {
		return failure("obsidian: vault path is not configured for this agent")
	}
	if !t.writeBack {
		return failure("obsidian: 当前智能体为只读模式（未开启写回），不能修改笔记文件")
	}
	if strings.TrimSpace(input.Content) == "" {
		return failure("obsidian_write_note: content 不能为空；如需删除内容请说明原因并保留文件结构")
	}
	if err := t.service.Write(input.Path, input.Content); err != nil {
		return failure("obsidian_write_note: %v", err)
	}
	syncNote := ""
	if err := t.service.SyncNote(ctx, t.knowledgeBaseID, input.Path); err != nil {
		syncNote = fmt.Sprintf("；写入成功，但同步知识库失败：%v", err)
	} else {
		syncNote = "；已同步到知识库"
	}
	return &types.ToolResult{
		Success: true,
		Output:  fmt.Sprintf("已写回 %s（%d 字节）%s。", input.Path, len(input.Content), syncNote),
		Data:    map[string]interface{}{"path": input.Path, "bytes": len(input.Content)},
	}, nil
}

// ObsidianSyncTool syncs the whole vault.
type ObsidianSyncTool struct {
	BaseTool
	service         *obsidian.Service
	knowledgeBaseID string
	maxNotes        int
}

// NewObsidianSyncTool creates an obsidian_sync tool.
func NewObsidianSyncTool(service *obsidian.Service, knowledgeBaseID string, maxNotes int) *ObsidianSyncTool {
	return &ObsidianSyncTool{
		BaseTool:        obsidianSyncTool,
		service:         service,
		knowledgeBaseID: knowledgeBaseID,
		maxNotes:        maxNotes,
	}
}

// Execute runs a full vault sync.
func (t *ObsidianSyncTool) Execute(ctx context.Context, args json.RawMessage) (*types.ToolResult, error) {
	if !t.service.Available() {
		return failure("obsidian: vault path is not configured for this agent")
	}
	result, err := t.service.Sync(ctx, t.knowledgeBaseID, t.maxNotes)
	if err != nil {
		return failure("obsidian_sync: %v", err)
	}
	var sb strings.Builder
	fmt.Fprintf(&sb, "同步完成：扫描 %d 篇，新增 %d，更新 %d，未变化 %d，失败 %d，耗时 %dms。\n",
		result.Scanned, result.Created, result.Updated, result.Skipped, result.Failed, result.DurationMS)
	if result.HasMore {
		fmt.Fprintf(&sb, "本次达到单次导入上限，vault 中仍有笔记待同步；再次调用 obsidian_sync 可继续。\n")
	}
	fmt.Fprintf(&sb, "知识库：%s（Wiki %s）。\n", result.KnowledgeBaseID, enabledLabel(result.WikiEnabled))
	for i, fail := range result.Failures {
		if i >= 10 {
			fmt.Fprintf(&sb, "- ……另有 %d 条失败未展开\n", len(result.Failures)-i)
			break
		}
		fmt.Fprintf(&sb, "- %s：%s\n", fail.Path, fail.Error)
	}
	return &types.ToolResult{
		Success: true,
		Output:  sb.String(),
		Data: map[string]interface{}{
			"scanned":           result.Scanned,
			"total":             result.Total,
			"created":           result.Created,
			"updated":           result.Updated,
			"skipped":           result.Skipped,
			"failed":            result.Failed,
			"has_more":          result.HasMore,
			"knowledge_base_id": result.KnowledgeBaseID,
			"wiki_enabled":      result.WikiEnabled,
		},
	}, nil
}

func enabledLabel(enabled bool) string {
	if enabled {
		return "已启用"
	}
	return "未启用"
}

func failure(format string, args ...interface{}) (*types.ToolResult, error) {
	message := fmt.Sprintf(format, args...)
	return &types.ToolResult{Success: false, Error: message, Output: message}, nil
}
