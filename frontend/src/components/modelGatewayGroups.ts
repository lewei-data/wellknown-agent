import type { ModelConfig } from '@/api/model'

/**
 * One gateway section of the chat model picker: every row configured against
 * the same provider (`parameters.provider`, e.g. "opendesign", "openai").
 *
 * Rows with no provider are the workspace's own/local connections; they keep
 * an empty `provider` and render under their own heading.
 */
export interface ModelGatewayGroup {
  provider: string
  models: ModelConfig[]
}

/**
 * Split a model list into gateway sections, preserving the order the catalog
 * returned: a section sits where its first row appeared, and rows inside a
 * section keep their relative order. Grouping is presentation only — callers
 * still select rows by model id.
 */
export function groupModelsByGateway(models: readonly ModelConfig[]): ModelGatewayGroup[] {
  const groups = new Map<string, ModelGatewayGroup>()
  for (const model of models) {
    const provider = String(model.parameters?.provider || '').trim()
    const existing = groups.get(provider)
    if (existing) {
      existing.models.push(model)
      continue
    }
    groups.set(provider, { provider, models: [model] })
  }
  return [...groups.values()]
}