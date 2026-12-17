/** Internal VitePress docs served by the frontend container at `/docs/`. */
const APP_BASE = ((import.meta as any).env?.BASE_URL || '/').replace(/\/+$/, '/')
export const DOCS_BASE_URL = `${APP_BASE}docs/`

/**
 * Doc pages linked from the UI, as website-docs paths without the `.md`
 * suffix. docsUrl.test.ts checks each one (and its anchor) still exists.
 * `08-internal/*` are WellKnown-specific internal operations pages.
 */
export const DOC_PAGES = {
  home: '',
  internalOverview: '08-internal/01-overview',
  internalDeployment: '08-internal/02-deployment',
  internalGeo: '08-internal/03-geo',
  wellknownCloud: '08-internal/08-wellknown-cloud',
  localBrowser: '05-clients/09-local-browser',
  cli: '05-clients/02-cli',
  tenantAuth: '03-features/01-tenant-auth',
  models: '03-features/06-models',
  modelsCompat: '03-features/06-models#协议兼容覆盖-compat-json',
  knowledgeGraph: '03-features/09-knowledge-graph',
  imIntegration: '03-features/12-im-integration',
  apiOverview: '04-api/01-api-overview',
  troubleshootingMigrations: '01-getting-started/05-troubleshooting#database-migrations',
  sandboxDeployment: '06-development/04-sandbox-deployment',
} as const

export type DocPage = keyof typeof DOC_PAGES

export function docsUrl(page: DocPage): string {
  const target = DOC_PAGES[page]
  const hashAt = target.indexOf('#')
  const path = hashAt === -1 ? target : target.slice(0, hashAt)
  const hash = hashAt === -1 ? '' : target.slice(hashAt)
  return DOCS_BASE_URL + (path ? `${path}.html` : 'index.html') + hash
}
