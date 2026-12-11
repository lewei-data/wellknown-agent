<template>
  <section v-if="isAdmin" class="system-jobs">
    <header class="system-jobs__header">
      <div>
        <h3 class="system-jobs__title">{{ t('automation.systemJobs.title') }}</h3>
        <p class="system-jobs__hint">{{ t('automation.systemJobs.description') }}</p>
      </div>
      <t-button v-if="loadError" size="small" variant="text" @click="load()">
        {{ t('common.refresh') }}
      </t-button>
    </header>

    <div v-if="loadError" class="system-jobs__error" role="status">
      <t-icon name="error-circle" size="16px" />
      <span>{{ t('automation.systemJobs.unavailable') }}</span>
      <span class="system-jobs__error-detail" :title="loadError">{{ loadError }}</span>
    </div>

    <div v-else-if="loading && jobs.length === 0" class="system-jobs__loading">
      <t-loading size="small" :text="t('common.loading')" />
    </div>

    <div v-else class="system-jobs__grid">
      <article v-for="job in jobs" :key="job.id" class="system-job" :class="{ 'is-paused': !job.enabled }">
        <div class="system-job__head">
          <span class="system-job__kind">{{ t(`automation.systemJobs.kinds.${job.kind}`) }}</span>
          <t-switch :value="job.enabled" size="small" :loading="busy.has(job.id)"
            :label="[t('common.off'), t('common.on')]" @change="(value: unknown) => toggle(job, value === true)" />
        </div>
        <h4 class="system-job__name" :title="job.name">{{ job.name }}</h4>
        <p class="system-job__desc" :title="job.description">{{ job.description }}</p>
        <p class="system-job__cron">
          <code>{{ job.cron || t('automation.systemJobs.noSchedule') }}</code>
          <span> · {{ job.timezone }}</span>
        </p>
        <div class="system-job__meta">
          <span v-if="job.last_run_at">{{ t('automation.systemJobs.lastRun') }} {{ formatInZone(job.last_run_at, job.timezone, locale) }}</span>
          <span v-else>{{ t('automation.systemJobs.neverRun') }}</span>
          <span v-if="job.next_run_at">{{ t('automation.systemJobs.nextRun') }} {{ formatInZone(job.next_run_at, job.timezone, locale) }}</span>
          <t-tag v-if="job.active_run_id" theme="primary" variant="light" size="small">
            {{ t('automation.systemJobs.status.running') }}
          </t-tag>
          <t-tag v-else-if="job.last_status" :theme="statusTheme(job.last_status)" variant="light" size="small">
            {{ t(`automation.systemJobs.status.${job.last_status}`) }}
          </t-tag>
        </div>
        <div class="system-job__actions">
          <t-button size="small" variant="outline" :loading="busy.has(job.id)" :disabled="!!job.active_run_id"
            @click="runNow(job)">
            {{ t('automation.systemJobs.actions.runNow') }}
          </t-button>
          <t-button size="small" variant="text" @click="openEditor(job)">
            {{ t('common.edit') }}
          </t-button>
          <t-button size="small" variant="text" @click="openRuns(job)">
            {{ t('automation.systemJobs.actions.history') }}
          </t-button>
        </div>
      </article>
    </div>

    <SystemJobEditor v-model:visible="editorVisible" :job="editing" @saved="onSaved" />
    <SystemJobRuns v-model:visible="runsVisible" :job="historyJob" />
  </section>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { MessagePlugin } from 'tdesign-vue-next'
import {
  listSystemJobs,
  runSystemJob,
  updateSystemJob,
  type SystemJob,
} from '@/api/systemJobs'
import { formatInZone } from '@/utils/automationSchedule'
import { useAuthStore } from '@/stores/auth'
import SystemJobEditor from './SystemJobEditor.vue'
import SystemJobRuns from './SystemJobRuns.vue'

const { t, locale } = useI18n()
const authStore = useAuthStore()

const isAdmin = computed(() => authStore.hasRole('admin'))
const jobs = ref<SystemJob[]>([])
const loading = ref(false)
const loadError = ref('')
const busy = ref(new Set<string>())
const editorVisible = ref(false)
const editing = ref<SystemJob | null>(null)
const runsVisible = ref(false)
const historyJob = ref<SystemJob | null>(null)
let poll: ReturnType<typeof setTimeout> | undefined
let disposed = false

function statusTheme(status: string): 'success' | 'danger' | 'warning' | 'default' {
  if (status === 'succeeded') return 'success'
  if (status === 'failed' || status === 'timeout') return 'danger'
  if (status === 'running' || status === 'queued') return 'warning'
  return 'default'
}

async function load(silent = false) {
  if (!isAdmin.value) return
  clearTimeout(poll)
  if (!silent) loading.value = true
  try {
    const res = await listSystemJobs()
    jobs.value = res.data ?? []
    loadError.value = ''
  } catch (e: any) {
    loadError.value = e?.message || e?.error?.message || ''
  } finally {
    loading.value = false
    if (!disposed) poll = setTimeout(() => void load(true), 10000)
  }
}

function replace(job: SystemJob) {
  const index = jobs.value.findIndex((item) => item.id === job.id)
  if (index >= 0) jobs.value.splice(index, 1, job)
}

function onSaved(job: SystemJob) {
  replace(job)
  void load(true)
}

function openEditor(job: SystemJob) {
  editing.value = job
  editorVisible.value = true
}

function openRuns(job: SystemJob) {
  historyJob.value = job
  runsVisible.value = true
}

async function toggle(job: SystemJob, enabled: boolean) {
  if (busy.value.has(job.id)) return
  busy.value.add(job.id)
  try {
    const res = await updateSystemJob(job.id, { enabled })
    replace(res.data)
    MessagePlugin.success(t('common.saveSuccess'))
  } catch (e: any) {
    MessagePlugin.error(e?.message || t('common.operationFailed'))
  } finally {
    busy.value.delete(job.id)
  }
}

async function runNow(job: SystemJob) {
  if (busy.value.has(job.id)) return
  busy.value.add(job.id)
  try {
    await runSystemJob(job.id)
    MessagePlugin.success(t('automation.systemJobs.actions.queued'))
    openRuns(job)
    void load(true)
  } catch (e: any) {
    MessagePlugin.error(e?.message || t('common.operationFailed'))
  } finally {
    busy.value.delete(job.id)
  }
}

onMounted(() => { void load() })
onBeforeUnmount(() => {
  disposed = true
  clearTimeout(poll)
})
</script>

<style scoped lang="less">
.system-jobs {
  margin-bottom: 20px;
  padding-bottom: 16px;
  border-bottom: 1px solid var(--td-component-stroke);
}

.system-jobs__header {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 10px;
}

.system-jobs__title {
  margin: 0;
  font-size: var(--app-text-lg);
  font-weight: 600;
  line-height: 24px;
}

.system-jobs__hint {
  margin: 2px 0 0;
  color: var(--td-text-color-secondary);
  font-size: var(--app-text-sm);
}

.system-jobs__error {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 10px 12px;
  border: 1px solid var(--td-warning-color);
  border-radius: var(--app-radius-md);
  background: color-mix(in srgb, var(--td-warning-color) 8%, transparent);
  color: var(--td-text-color-primary);
  font-size: var(--app-text-sm);
}

.system-jobs__error-detail {
  overflow: hidden;
  color: var(--td-text-color-placeholder);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.system-jobs__loading {
  padding: 16px 0;
}

.system-jobs__grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(100%, 320px), 1fr));
  gap: 10px;
}

.system-job {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 12px;
  border: 1px solid var(--td-component-stroke);
  border-radius: var(--app-radius-md);
  background: var(--td-bg-color-container);

  &.is-paused .system-job__cron {
    color: var(--td-text-color-placeholder);
  }
}

.system-job__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.system-job__kind {
  padding: 1px 8px;
  border-radius: 999px;
  background: var(--td-bg-color-secondarycontainer);
  color: var(--td-text-color-secondary);
  font-size: var(--app-text-xs);
  line-height: 18px;
}

.system-job__name {
  margin: 0;
  overflow: hidden;
  font-size: var(--app-text-base);
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.system-job__desc,
.system-job__cron {
  margin: 0;
  overflow: hidden;
  color: var(--td-text-color-secondary);
  font-size: var(--app-text-sm);
  line-height: 1.5;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.system-job__cron code {
  font-family: var(--app-font-mono, monospace);
}

.system-job__meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 8px;
  color: var(--td-text-color-placeholder);
  font-size: var(--app-text-xs);
}

.system-job__actions {
  display: flex;
  align-items: center;
  gap: 4px;
  margin-top: auto;
}
</style>
