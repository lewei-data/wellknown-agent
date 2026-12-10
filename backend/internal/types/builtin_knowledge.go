package types

import "time"

// Builtin knowledge base lifecycle states surfaced to the settings page.
const (
	// BuiltinKBStatusDisabled means the workspace has not enabled the entry.
	BuiltinKBStatusDisabled = "disabled"
	// BuiltinKBStatusProvisioning means the knowledge base and its seed
	// documents are being created.
	BuiltinKBStatusProvisioning = "provisioning"
	// BuiltinKBStatusIndexing means every seed document exists but at least one
	// is still being parsed, chunked or embedded.
	BuiltinKBStatusIndexing = "indexing"
	// BuiltinKBStatusReady means every seed document was indexed successfully.
	BuiltinKBStatusReady = "ready"
	// BuiltinKBStatusFailed means provisioning stopped with an error.
	BuiltinKBStatusFailed = "failed"
)

// BuiltinKnowledgeBase is one entry of the built-in knowledge base registry,
// merged with the workspace's own on/off state.
type BuiltinKnowledgeBase struct {
	Slug            string    `json:"slug"`
	Name            string    `json:"name"`
	Description     string    `json:"description"`
	Enabled         bool      `json:"enabled"`
	Status          string    `json:"status"`
	KnowledgeBaseID string    `json:"knowledge_base_id,omitempty"`
	DocTotal        int       `json:"doc_total"`
	DocReady        int       `json:"doc_ready"`
	Error           string    `json:"error,omitempty"`
	UpdatedAt       time.Time `json:"updated_at"`
}

// UpdateBuiltinKnowledgeBaseRequest is the body of the settings toggle.
type UpdateBuiltinKnowledgeBaseRequest struct {
	Enabled bool `json:"enabled"`
}

// BuiltinKBSettingsRow mirrors one row of builtin_kb_settings.
type BuiltinKBSettingsRow struct {
	TenantID  uint64    `gorm:"column:tenant_id;primaryKey"`
	Slug      string    `gorm:"column:slug;primaryKey"`
	Enabled   bool      `gorm:"column:enabled"`
	KBID      string    `gorm:"column:kb_id"`
	Status    string    `gorm:"column:status"`
	DocTotal  int       `gorm:"column:doc_total"`
	DocReady  int       `gorm:"column:doc_ready"`
	Error     string    `gorm:"column:error"`
	UpdatedAt time.Time `gorm:"column:updated_at"`
}

// TableName fixes the table name for GORM.
func (BuiltinKBSettingsRow) TableName() string { return "builtin_kb_settings" }
