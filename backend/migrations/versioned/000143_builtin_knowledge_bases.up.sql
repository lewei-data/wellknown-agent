-- Migration: 000143_builtin_knowledge_bases
-- Built-in knowledge bases: seeded per workspace, toggled in settings, and
-- merged into the runtime retrieval scope when enabled.
DO $$ BEGIN RAISE NOTICE '[Migration 000143] Adding built-in knowledge base schema'; END $$;

ALTER TABLE knowledge_bases ADD COLUMN IF NOT EXISTS is_builtin BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE knowledge_bases ADD COLUMN IF NOT EXISTS builtin_slug VARCHAR(64);

-- One row per (workspace, built-in slug). The knowledge base itself is created
-- lazily the first time the workspace enables the entry.
CREATE TABLE IF NOT EXISTS builtin_kb_settings (
    tenant_id INTEGER NOT NULL,
    slug VARCHAR(64) NOT NULL,
    enabled BOOLEAN NOT NULL DEFAULT FALSE,
    kb_id VARCHAR(36),
    status VARCHAR(24) NOT NULL DEFAULT 'disabled',
    doc_total INTEGER NOT NULL DEFAULT 0,
    doc_ready INTEGER NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT '',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (tenant_id, slug)
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_knowledge_bases_tenant_builtin_slug
    ON knowledge_bases (tenant_id, builtin_slug)
    WHERE builtin_slug IS NOT NULL AND deleted_at IS NULL;
