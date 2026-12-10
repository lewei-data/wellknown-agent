package interfaces

import (
	"context"

	"github.com/sefs/metahub/internal/types"
)

// BuiltinKnowledgeService manages the platform's built-in knowledge bases.
// Entries are declared in code; each workspace toggles them on or off, and the
// first enable seeds a real knowledge base with the bundled documents.
type BuiltinKnowledgeService interface {
	// List returns every registry entry with the workspace's current state.
	List(ctx context.Context, tenantID uint64) ([]types.BuiltinKnowledgeBase, error)
	// SetEnabled turns one entry on or off. Enabling seeds the knowledge base
	// asynchronously and returns the entry in its provisioning state.
	SetEnabled(ctx context.Context, tenantID uint64, slug string, enabled bool) (*types.BuiltinKnowledgeBase, error)
	// EnabledKnowledgeBaseIDs returns the knowledge base IDs that must be
	// merged into every retrieval scope of the workspace.
	EnabledKnowledgeBaseIDs(ctx context.Context, tenantID uint64) ([]string, error)
}

// BuiltinKnowledgeRepository persists per-workspace built-in knowledge base
// state and answers the document bookkeeping needed while seeding.
type BuiltinKnowledgeRepository interface {
	ListSettings(ctx context.Context, tenantID uint64) ([]*types.BuiltinKBSettingsRow, error)
	UpsertSettings(ctx context.Context, row *types.BuiltinKBSettingsRow) error
	GetKnowledgeBaseBySlug(ctx context.Context, tenantID uint64, slug string) (*types.KnowledgeBase, error)
	// CountDocuments returns how many documents a knowledge base holds and how
	// many of them finished indexing.
	CountDocuments(ctx context.Context, tenantID uint64, kbID string) (total int, ready int, err error)
	// ListDocumentTitles returns the titles already stored in a knowledge base.
	ListDocumentTitles(ctx context.Context, tenantID uint64, kbID string) ([]string, error)
}
