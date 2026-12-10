DROP TABLE IF EXISTS builtin_kb_settings;
DROP INDEX IF EXISTS idx_knowledge_bases_tenant_builtin_slug;
ALTER TABLE knowledge_bases DROP COLUMN IF EXISTS builtin_slug;
ALTER TABLE knowledge_bases DROP COLUMN IF EXISTS is_builtin;
