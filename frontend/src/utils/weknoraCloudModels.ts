import type { ModelConfig } from '@/api/model'

/** 默认的 WellKnown Cloud 服务入口；生产可经运行时配置或构建变量覆盖。 */
export const WELLKNOWN_CLOUD_DEFAULT_BASE_URL = 'https://ai.boraydata.com/cloud'
/** 技术标识沿用上游 provider id，保证已保存的模型行继续可用。 */
export const WEKNORA_CLOUD_PROVIDER = 'weknoracloud'

type CloudRuntimeConfig = { WELLKNOWN_CLOUD_BASE_URL?: string }

/** 解析顺序：运行时配置 > 构建时环境变量 > 默认入口。 */
export function resolveWellKnownCloudBaseUrl(): string {
  const runtime =
    typeof window !== 'undefined'
      ? (window as Window & { __RUNTIME_CONFIG__?: CloudRuntimeConfig }).__RUNTIME_CONFIG__
      : undefined
  // tsx / node 跑单测时 import.meta.env 可能不存在
  const env = (import.meta.env as Record<string, string | undefined> | undefined) ?? {}
  const raw =
    runtime?.WELLKNOWN_CLOUD_BASE_URL?.trim() ||
    env.VITE_WELLKNOWN_CLOUD_BASE_URL?.trim() ||
    WELLKNOWN_CLOUD_DEFAULT_BASE_URL
  return raw.replace(/\/+$/, '')
}

export const WELLKNOWN_CLOUD_BASE_URL = resolveWellKnownCloudBaseUrl()

export type WkcModelKind = 'chat' | 'embedding' | 'rerank' | 'vllm'

const BACKEND_TYPE_BY_KIND: Record<WkcModelKind, ModelConfig['type']> = {
  chat: 'KnowledgeQA',
  embedding: 'Embedding',
  rerank: 'Rerank',
  vllm: 'VLLM',
}

export const WKC_MODEL_NAME_BY_KIND: Record<WkcModelKind, string> = {
  chat: 'chat',
  embedding: 'embedding',
  rerank: 'rerank',
  vllm: 'vlm',
}

export const WKC_MODEL_KINDS: WkcModelKind[] = ['chat', 'embedding', 'rerank', 'vllm']

export function isWeKnoraCloudModel(model: ModelConfig): boolean {
  return model.parameters?.provider === WEKNORA_CLOUD_PROVIDER
}

/** Returns kinds that already have a WeKnoraCloud model of the matching backend type. */
export function existingWkcKinds(models: ModelConfig[]): Set<WkcModelKind> {
  const found = new Set<WkcModelKind>()
  for (const model of models) {
    if (!isWeKnoraCloudModel(model)) continue
    for (const kind of WKC_MODEL_KINDS) {
      if (model.type === BACKEND_TYPE_BY_KIND[kind]) {
        found.add(kind)
      }
    }
  }
  return found
}

export function buildWkcModelConfig(
  kind: WkcModelKind,
  displayName: string,
  dimension?: number,
): ModelConfig {
  const name = WKC_MODEL_NAME_BY_KIND[kind]
  const type = BACKEND_TYPE_BY_KIND[kind]
  const parameters: ModelConfig['parameters'] = {
    base_url: WELLKNOWN_CLOUD_BASE_URL,
    provider: WEKNORA_CLOUD_PROVIDER,
  }

  if (kind === 'embedding' && dimension) {
    parameters.embedding_parameters = {
      dimension,
      truncate_prompt_tokens: 0,
    }
  }
  if (kind === 'vllm') {
    parameters.supports_vision = true
  }

  return {
    name,
    display_name: displayName,
    type,
    source: 'remote',
    description: '',
    parameters,
  }
}
