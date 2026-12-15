import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'

import type { ModelConfig } from '@/api/model'

import { groupModelsByGateway } from './modelGatewayGroups.ts'

const inputFieldSource = readFileSync(new URL('./Input-field.vue', import.meta.url), 'utf8')

function model(
  id: string,
  provider?: string,
  type: ModelConfig['type'] = 'KnowledgeQA',
): ModelConfig {
  return {
    id,
    name: id,
    type,
    source: 'remote',
    parameters: provider ? { provider } : {},
  }
}

test('rows of the same gateway share one section, in first-appearance order', () => {
  const groups = groupModelsByGateway([
    model('wk-qwen', 'wkagent'),
    model('od-flash', 'opendesign'),
    model('wk-ds', 'wkagent'),
  ])
  assert.deepEqual(
    groups.map((group) => group.provider),
    ['wkagent', 'opendesign'],
  )
  assert.deepEqual(groups[0].models.map((m) => m.id), ['wk-qwen', 'wk-ds'])
  assert.deepEqual(groups[1].models.map((m) => m.id), ['od-flash'])
})

test('rows without a provider keep their own section instead of joining a gateway', () => {
  const groups = groupModelsByGateway([model('local-ollama'), model('od-flash', 'opendesign'), model('local-2', '  ')])
  assert.deepEqual(
    groups.map((group) => group.provider),
    ['', 'opendesign'],
  )
  assert.deepEqual(groups[0].models.map((m) => m.id), ['local-ollama', 'local-2'])
})

test('an empty catalog produces no sections', () => {
  assert.deepEqual(groupModelsByGateway([]), [])
})

test('the composer dropdown renders gateway headings above the model rows', () => {
  assert.match(inputFieldSource, /groupModelsByGateway/)
  assert.match(inputFieldSource, /v-for="group in modelGatewayGroups"/)
  assert.match(inputFieldSource, /class="model-gateway-header"/)
  // The section heading must stay inside the model list, not replace the
  // existing per-row click handler that persists the pick.
  assert.match(inputFieldSource, /@click="handleModelChange\(model\.id \|\| ''\)"/)
})