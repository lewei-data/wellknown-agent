<template>
  <t-dialog v-model:visible="visible" :header="title" width="720px" placement="center" :footer="false" @close="close">
    <div class="system-job-runs">
      <div v-if="loading" class="system-job-runs__loading">
        <t-loading size="small" :text="t('common.loading')" />
      </div>
      <t-empty v-else-if="runs.length === 0" :description="t('automation.systemJobs.runs.empty')" />
      <div v-else class="system-job-runs__body">
        <ul class="system-job-runs__list">
          <li v-for="run in runs" :key="run.id">
            <button type="button" class="system-job-runs__item"
              :class="{ 'is-active': run.id === selectedId }" @click="selectRun(run.id)">
              <t-tag :theme="statusTheme(run.status)" variant="light" size="small">
                {{ t(`automation.systemJobs.status.${run.status}`) }}
              </t-tag>
              <span class="system-job-runs__time">
                {{ formatInZone(run.started_at, job?.timezone, locale) || '—' }}
              </span>
              <span class="system-job-runs__trigger">
                {{ t(`automation.systemJobs.trigger.${run.trigger}`) }}
              </span>
              <span class="system-job-runs__summary" :title="run.summary">{{ run.summary || '—' }}</span>
            </button>
          </li>
        </ul>
        <div class="system-job-runs__detail">
          <div v-if="!selected" class="system-job-runs__placeholder">
            {{ t('automation.systemJobs.runs.selectHint') }}
          </div>
          <template v-else>
            <div class="system-job-runs__meta">
              <span>{{ t('automation.systemJobs.runs.exitCode') }}: {{ selected.exit_code ?? '—' }}</span>
              <span>{{ t('automation.systemJobs.runs.startedAt') }}: {{ formatInZone(selected.started_at, job?.timezone, locale) || '—' }}</span>
              <span>{{ t('automation.systemJobs.runs.finishedAt') }}: {{ formatInZone(selected.finished_at, job?.timezone, locale) || '—' }}</span>
            </div>
            <p class="system-job-runs__summary-line">{{ selected.summary }}</p>
            <pre class="system-job-runs__log">{{ selected.log_tail || t('automation.systemJobs.runs.noLog') }}</pre>
          </template>
        </div>
      </div>
    </div>
  </t-dialog>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { getSystemJobRun, listSystemJobRuns, type SystemJob, type SystemJobRun } from '@/api/systemJobs'
import { formatInZone } from '@/utils/automationSchedule'

const props = defineProps<{ visible: boolean; job: SystemJob | null }>()
const emit = defineEmits<{ (e: 'update:visible', value: boolean): void }>()

const { t, locale } = useI18n()
const runs = ref<SystemJobRun[]>([])
const selected = ref<SystemJobRun | null>(null)
const selectedId = ref('')
const loading = ref(false)
let poll: ReturnType<typeof setTimeout> | undefined
let disposed = false

const visible = computed({
  get: () => props.visible,
  set: (value: boolean) => emit('update:visible', value),
})
const title = computed(() => props.job
  ? `${props.job.name} · ${t('automation.systemJobs.actions.history')}`
  : t('automation.systemJobs.actions.history'))

function statusTheme(status: string): 'success' | 'danger' | 'warning' | 'default' {
  if (status === 'succeeded') return 'success'
  if (status === 'failed' || status === 'timeout') return 'danger'
  if (status === 'running' || status === 'queued') return 'warning'
  return 'default'
}

async function load(silent = false) {
  const job = props.job
  if (!job) return
  clearTimeout(poll)
  if (!silent) loading.value = true
  try {
    const res = await listSystemJobRuns(job.id, 30)
    runs.value = res.data ?? []
    if (selectedId.value) {
      await selectRun(selectedId.value, true)
    } else if (runs.value.length > 0) {
      await selectRun(runs.value[0].id, true)
    }
  } catch {
    // 弹窗内的失败不打断轮询，下一次刷新会重试
  } finally {
    loading.value = false
    if (!disposed && props.visible) poll = setTimeout(() => void load(true), 5000)
  }
}

async function selectRun(runId: string, silent = false) {
  selectedId.value = runId
  if (!silent) {
    const local = runs.value.find((item) => item.id === runId)
    if (local) selected.value = local
  }
  try {
    const res = await getSystemJobRun(runId, 300)
    if (selectedId.value === runId) selected.value = res.data
  } catch {
    // 保留列表里的摘要即可
  }
}

watch(() => props.visible, (open) => {
  if (open) {
    disposed = false
    selectedId.value = ''
    selected.value = null
    void load()
  } else {
    clearTimeout(poll)
  }
}, { immediate: true })

function close() {
  visible.value = false
}

onBeforeUnmount(() => {
  disposed = true
  clearTimeout(poll)
})
</script>

<style scoped lang="less">
.system-job-runs {
  min-height: 240px;
}

.system-job-runs__loading {
  padding: 32px 0;
  text-align: center;
}

.system-job-runs__body {
  display: grid;
  grid-template-columns: minmax(0, 240px) minmax(0, 1fr);
  gap: 12px;
  max-height: 60vh;
}

.system-job-runs__list {
  margin: 0;
  padding: 0;
  overflow-y: auto;
  list-style: none;
}

.system-job-runs__item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  width: 100%;
  padding: 8px;
  border: 1px solid transparent;
  border-radius: var(--app-radius-sm);
  background: none;
  color: var(--td-text-color-primary);
  cursor: pointer;
  font: inherit;
  text-align: left;

  &:hover {
    background: var(--td-bg-color-container-hover);
  }

  &.is-active {
    border-color: var(--td-brand-color);
    background: color-mix(in srgb, var(--td-brand-color) 6%, transparent);
  }
}

.system-job-runs__time,
.system-job-runs__trigger {
  color: var(--td-text-color-placeholder);
  font-size: var(--app-text-xs);
}

.system-job-runs__summary {
  overflow: hidden;
  color: var(--td-text-color-secondary);
  font-size: var(--app-text-xs);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.system-job-runs__detail {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
  overflow-y: auto;
}

.system-job-runs__placeholder {
  padding: 32px 0;
  color: var(--td-text-color-placeholder);
  text-align: center;
}

.system-job-runs__meta {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 12px;
  color: var(--td-text-color-placeholder);
  font-size: var(--app-text-xs);
}

.system-job-runs__summary-line {
  margin: 0;
  color: var(--td-text-color-secondary);
  font-size: var(--app-text-sm);
}

.system-job-runs__log {
  margin: 0;
  padding: 8px;
  max-height: 320px;
  overflow: auto;
  border-radius: var(--app-radius-sm);
  background: var(--td-bg-color-secondarycontainer);
  color: var(--td-text-color-primary);
  font-family: var(--app-font-mono, monospace);
  font-size: 12px;
  line-height: 1.5;
  white-space: pre-wrap;
  word-break: break-all;
}
</style>
