import { watch } from 'vue'
import { createI18n } from 'vue-i18n'
import { isEmbedPage } from '../utils/authRefresh.ts'
import { pluralRules } from './pluralizationRules.ts'
import { BUILT_IN_DEFAULT, resolveDefaultLocale } from './resolveDefaultLocale.ts'

export const SUPPORTED_MAIN_LOCALES = [
  'zh-CN',
  'zh-TW',
  'en-US',
  'ru-RU',
  'ko-KR',
  'ja-JP',
  'fr-FR',
  'de-DE',
  'es-ES',
  'pt-BR',
  'ar-SA',
] as const

export type SupportedMainLocale = (typeof SUPPORTED_MAIN_LOCALES)[number]

type LocaleModule = { default: Record<string, unknown> }

const LOCALE_LOADERS: Record<SupportedMainLocale, () => Promise<LocaleModule>> = {
  'zh-CN': () => import('./locales/zh-CN.ts'),
  'zh-TW': () => import('./locales/zh-TW.ts'),
  'en-US': () => import('./locales/en-US.ts'),
  'ru-RU': () => import('./locales/ru-RU.ts'),
  'ko-KR': () => import('./locales/ko-KR.ts'),
  'ja-JP': () => import('./locales/ja-JP.ts'),
  'fr-FR': () => import('./locales/fr-FR.ts'),
  'de-DE': () => import('./locales/de-DE.ts'),
  'es-ES': () => import('./locales/es-ES.ts'),
  'pt-BR': () => import('./locales/pt-BR.ts'),
  'ar-SA': () => import('./locales/ar-SA.ts'),
}

/** 严格匹配语言标识；无法识别返回 null（与“回退到默认语言”区分开）。 */
export function matchMainLocale(raw?: string | null): SupportedMainLocale | null {
  const trimmed = raw?.trim() ?? ''
  if (!trimmed) return null
  const lower = trimmed.toLowerCase().replace(/_/g, '-')
  if ((SUPPORTED_MAIN_LOCALES as readonly string[]).includes(trimmed)) {
    return trimmed as SupportedMainLocale
  }
  if (
    lower === 'zh-tw' ||
    lower === 'zh-hk' ||
    lower === 'zh-mo' ||
    lower.startsWith('zh-hant')
  ) {
    return 'zh-TW'
  }
  if (lower.startsWith('zh')) return 'zh-CN'
  if (lower.startsWith('en')) return 'en-US'
  if (lower.startsWith('ru')) return 'ru-RU'
  if (lower.startsWith('ko')) return 'ko-KR'
  if (lower.startsWith('ja')) return 'ja-JP'
  if (lower.startsWith('fr')) return 'fr-FR'
  if (lower.startsWith('de')) return 'de-DE'
  if (lower.startsWith('es')) return 'es-ES'
  if (lower.startsWith('pt')) return 'pt-BR'
  if (lower.startsWith('ar')) return 'ar-SA'
  return null
}

export function normalizeMainLocale(raw?: string | null): SupportedMainLocale {
  return matchMainLocale(raw) || (BUILT_IN_DEFAULT as SupportedMainLocale)
}

function readStoredLocale(): string | null {
  try {
    if (typeof localStorage !== 'undefined' && typeof localStorage.getItem === 'function') {
      return localStorage.getItem('locale')
    }
  } catch {
    // localStorage may be unavailable in restricted/private contexts or Node tests.
  }
  return null
}

function writeStoredLocale(locale: string): void {
  try {
    if (typeof localStorage !== 'undefined' && typeof localStorage.setItem === 'function') {
      localStorage.setItem('locale', locale)
    }
  } catch {
    // Ignore storage quota/security errors.
  }
}

function readUrlLocale(): string | null {
  if (typeof window === 'undefined' || !window.location) return null
  try {
    const params = new URLSearchParams(window.location.search)
    for (const [key, value] of params.entries()) {
      if (['lang', 'language', 'locale'].includes(key.toLowerCase()) && value.trim()) {
        return value.trim()
      }
    }
  } catch {
    // ignore malformed query strings
  }
  return null
}

function readBrowserLocale(): SupportedMainLocale | null {
  if (typeof navigator === 'undefined') return null
  const candidates = [navigator.language, ...(navigator.languages || [])]
  for (const candidate of candidates) {
    const matched = matchMainLocale(candidate)
    if (matched) return matched
  }
  return null
}

function resolveInitialLocale(): SupportedMainLocale {
  const runtimeDefault =
    typeof window !== 'undefined' ? window.__RUNTIME_CONFIG__?.DEFAULT_LOCALE : undefined
  const viteEnv = (import.meta as { env?: Record<string, string | undefined> }).env
  // 优先级：URL ?lang= > 本地已保存偏好 > 浏览器语言 > 部署默认
  const urlMatched = matchMainLocale(readUrlLocale())
  if (urlMatched) {
    writeStoredLocale(urlMatched)
    return urlMatched
  }
  const storedMatched = matchMainLocale(readStoredLocale())
  if (storedMatched) return storedMatched
  const browserMatched = readBrowserLocale()
  if (browserMatched) return browserMatched
  return normalizeMainLocale(resolveDefaultLocale(runtimeDefault, viteEnv?.VITE_DEFAULT_LOCALE))
}

function isEmbedSurface(): boolean {
  if (isEmbedPage()) return true
  if (typeof document !== 'undefined' && typeof document.getElementById === 'function') {
    return document.getElementById('embed-app') !== null
  }
  return false
}

const savedLocale = resolveInitialLocale()

const i18n = createI18n({
  legacy: false,
  locale: savedLocale,
  fallbackLocale: BUILT_IN_DEFAULT,
  globalInjection: true,
  pluralRules,
  // Some translations intentionally embed `<strong>` markup (e.g. agent step summaries).
  // We render them via v-html with our own sanitization, so silence vue-i18n's HTML warning
  // to avoid flooding the console and slowing renders during history loads.
  warnHtmlMessage: false,
  messages: {},
})

const loadedLocales = new Set<SupportedMainLocale>()
const inflightLoads = new Map<SupportedMainLocale, Promise<SupportedMainLocale>>()
const embedSeedMessages = new Map<SupportedMainLocale, Record<string, unknown>>()

function mergePlainRecords(
  base: Record<string, unknown>,
  override: Record<string, unknown>,
): Record<string, unknown> {
  const out: Record<string, unknown> = { ...base }
  for (const [key, val] of Object.entries(override)) {
    const prev = out[key]
    if (
      val &&
      typeof val === 'object' &&
      !Array.isArray(val) &&
      prev &&
      typeof prev === 'object' &&
      !Array.isArray(prev)
    ) {
      out[key] = mergePlainRecords(
        prev as Record<string, unknown>,
        val as Record<string, unknown>,
      )
    } else {
      out[key] = val
    }
  }
  return out
}

export function isLocaleLoaded(locale: string): boolean {
  return loadedLocales.has(normalizeMainLocale(locale))
}

export async function loadLocaleMessages(rawLocale: string): Promise<SupportedMainLocale> {
  const target = normalizeMainLocale(rawLocale)
  if (loadedLocales.has(target)) {
    return target
  }
  const existing = inflightLoads.get(target)
  if (existing) {
    return existing
  }
  const task = LOCALE_LOADERS[target]()
    .then((mod) => {
      const embedSeed = embedSeedMessages.get(target)
      const bundle = embedSeed ? mergePlainRecords(embedSeed, mod.default) : mod.default
      i18n.global.setLocaleMessage(target, bundle as never)
      loadedLocales.add(target)
      return target
    })
    .finally(() => {
      inflightLoads.delete(target)
    })
  inflightLoads.set(target, task)
  return task
}

export function syncEmbedSharedLocale(rawLocale: string): SupportedMainLocale {
  const target = normalizeMainLocale(rawLocale)
  i18n.global.locale.value = target
  void loadLocaleMessages(target).catch(() => {
    // Non-fatal on embed: seeded EMBED_MESSAGES remain available offline.
  })
  return target
}

export function seedEmbedLocaleMessages(
  bundles: Partial<Record<SupportedMainLocale, Record<string, unknown>>>,
  activeLocale: string,
): SupportedMainLocale {
  for (const locale of SUPPORTED_MAIN_LOCALES) {
    const seed = bundles[locale]
    if (!seed) continue
    embedSeedMessages.set(locale, seed)
    if (loadedLocales.has(locale)) {
      const current = i18n.global.getLocaleMessage(locale) as unknown as Record<string, unknown>
      i18n.global.setLocaleMessage(locale, mergePlainRecords(seed, current) as never)
    } else {
      i18n.global.setLocaleMessage(locale, seed as never)
    }
  }
  return syncEmbedSharedLocale(activeLocale)
}

let languageSwitchSeq = 0

// 品牌名不随普通文案走翻译文件，统一在这里维护：对外一律叫 WellKnown
// 中文旧名「同心元」只保留在文档叙述里，不进界面
const BRAND_NAMES: Record<string, string> = {
  'zh-CN': 'WellKnown',
  'zh-TW': 'WellKnown',
}

export function brandName(locale?: string): string {
  const code = locale || i18n.global.locale.value
  return BRAND_NAMES[code] || 'WellKnown'
}

// Logo 下方的本地语言定位词，保证每种语言的品牌区都有对应文案
const BRAND_TAGLINES: Record<string, string> = {
  'zh-CN': '智能体底座',
  'zh-TW': '智慧代理平台',
  'en-US': 'Agent Platform',
  'ja-JP': 'エージェント基盤',
  'ko-KR': '에이전트 플랫폼',
  'ru-RU': 'Агентная платформа',
  'fr-FR': 'Plateforme d’agents',
  'de-DE': 'Agentenplattform',
  'es-ES': 'Plataforma de agentes',
  'pt-BR': 'Plataforma de agentes',
  'ar-SA': 'منصة وكلاء',
}

export function brandTagline(locale?: string): string {
  const code = locale || i18n.global.locale.value
  return BRAND_TAGLINES[code] || 'Agent Platform'
}

/** 同步 <html lang/dir> 与页面标题；阿拉伯语切到 RTL。 */
function applyDocumentLocale(locale: string) {
  if (typeof document === 'undefined') return
  const el = document.documentElement
  if (el) {
    el.lang = locale
    el.dir = locale.startsWith('ar') ? 'rtl' : 'ltr'
  }
  try {
    document.title = `${brandName(locale)} · ${i18n.global.t('platform.subtitle')}`
  } catch {
    // ignore title failures
  }
}

export async function setI18nLanguage(rawLocale: string): Promise<SupportedMainLocale> {
  const seq = ++languageSwitchSeq
  const target = await loadLocaleMessages(rawLocale)
  if (seq !== languageSwitchSeq) {
    return normalizeMainLocale(i18n.global.locale.value)
  }
  i18n.global.locale.value = target
  writeStoredLocale(target)
  applyDocumentLocale(target)
  return target
}

let bootstrapPromise: Promise<SupportedMainLocale> | null = null

export function initI18n(): Promise<SupportedMainLocale> {
  if (!bootstrapPromise) {
    const active = normalizeMainLocale(i18n.global.locale.value || savedLocale)
    const task = loadLocaleMessages(active)
      .then((loaded) => {
        i18n.global.locale.value = loaded
        applyDocumentLocale(loaded)
        return loaded
      })
      .catch((err) => {
        bootstrapPromise = null
        throw err
      })
    bootstrapPromise = task
  }
  return bootstrapPromise
}

watch(
  () => i18n.global.locale.value,
  (next) => {
    if (next && !isEmbedSurface()) {
      void loadLocaleMessages(next).catch(() => {})
    }
  },
)

if (typeof window !== 'undefined' && !isEmbedSurface()) {
  void initI18n().catch((err) => {
    console.warn('[WeKnora] Initial locale bundle failed to preload; will retry on bootstrap:', err)
  })
}

export default i18n
