package repository

import (
	"context"
	"errors"

	"github.com/sefs/metahub/internal/types"
	"github.com/sefs/metahub/internal/types/interfaces"
	"gorm.io/gorm"
	"gorm.io/gorm/clause"
)

// builtinKnowledgeRepository persists the per-workspace on/off state of the
// built-in knowledge bases and answers the bookkeeping queries used while
// seeding their documents.
type builtinKnowledgeRepository struct {
	db *gorm.DB
}

// NewBuiltinKnowledgeRepository creates the built-in knowledge base repository.
func NewBuiltinKnowledgeRepository(db *gorm.DB) interfaces.BuiltinKnowledgeRepository {
	return &builtinKnowledgeRepository{db: db}
}

// ListSettings returns every built-in entry this workspace has a row for.
func (r *builtinKnowledgeRepository) ListSettings(
	ctx context.Context, tenantID uint64,
) ([]*types.BuiltinKBSettingsRow, error) {
	var rows []*types.BuiltinKBSettingsRow
	if err := r.db.WithContext(ctx).
		Where("tenant_id = ?", tenantID).
		Find(&rows).Error; err != nil {
		return nil, err
	}
	return rows, nil
}

// UpsertSettings inserts or replaces one workspace entry.
func (r *builtinKnowledgeRepository) UpsertSettings(
	ctx context.Context, row *types.BuiltinKBSettingsRow,
) error {
	if row == nil {
		return errors.New("builtin knowledge: settings row is nil")
	}
	return r.db.WithContext(ctx).Clauses(clause.OnConflict{
		Columns: []clause.Column{{Name: "tenant_id"}, {Name: "slug"}},
		DoUpdates: clause.AssignmentColumns([]string{
			"enabled", "kb_id", "status", "doc_total", "doc_ready", "error", "updated_at",
		}),
	}).Create(row).Error
}

// GetKnowledgeBaseBySlug finds the seeded knowledge base of one entry.
func (r *builtinKnowledgeRepository) GetKnowledgeBaseBySlug(
	ctx context.Context, tenantID uint64, slug string,
) (*types.KnowledgeBase, error) {
	var kb types.KnowledgeBase
	err := r.db.WithContext(ctx).
		Where("tenant_id = ? AND builtin_slug = ?", tenantID, slug).
		First(&kb).Error
	if err != nil {
		if errors.Is(err, gorm.ErrRecordNotFound) {
			return nil, nil
		}
		return nil, err
	}
	return &kb, nil
}

// CountDocuments returns the total number of documents and how many of them
// finished indexing.
func (r *builtinKnowledgeRepository) CountDocuments(
	ctx context.Context, tenantID uint64, kbID string,
) (int, int, error) {
	type counts struct {
		Total int
		Ready int
	}
	var c counts
	err := r.db.WithContext(ctx).
		Model(&types.Knowledge{}).
		Select("COUNT(*) AS total, COUNT(*) FILTER (WHERE parse_status = ?) AS ready", types.ParseStatusCompleted).
		Where("tenant_id = ? AND knowledge_base_id = ?", tenantID, kbID).
		Scan(&c).Error
	if err != nil {
		return 0, 0, err
	}
	return c.Total, c.Ready, nil
}

// ListDocumentTitles returns the titles already stored in a knowledge base.
func (r *builtinKnowledgeRepository) ListDocumentTitles(
	ctx context.Context, tenantID uint64, kbID string,
) ([]string, error) {
	var titles []string
	err := r.db.WithContext(ctx).
		Model(&types.Knowledge{}).
		Where("tenant_id = ? AND knowledge_base_id = ?", tenantID, kbID).
		Pluck("title", &titles).Error
	if err != nil {
		return nil, err
	}
	return titles, nil
}
