<template>
  <t-dialog v-model:visible="visible" :header="t('automation.systemJobs.editor.title')" width="640px"
    placement="center" :confirm-btn="{ content: t('common.save'), loading: saving }"
    :cancel-btn="t('common.cancel')" @confirm="submit" @close="close">
    <div v-if="job" class="system-job-editor">
      <section class="system-job-editor__section">
        <h4>{{ t('automation.systemJobs.editor.scheduleTitle') }}</h4>
        <div class="system-job-editor__row">
          <label>{{ t('automation.systemJobs.editor.cron') }}</label>
          <t-input v-model="form.cron" placeholder="0 3 * * *" />
        </div>
        <p class="system-job-editor__hint">{{ t('automation.systemJobs.editor.cronHint') }}</p>
        <div class="system-job-editor__row">
          <label>{{ t('automation.systemJobs.editor.timezone') }}</label>
          <t-input v-model="form.timezone" placeholder="Asia/Shanghai" />
        </div>
        <div class="system-job-editor__row">
          <label>{{ t('automation.systemJobs.editor.timeout') }}</label>
          <t-input-number v-model="form.timeout_seconds" :min="30" :step="60" theme="normal" />
        </div>
      </section>

      <section v-if="kind === 'wkbot_crawl' || kind === 'wkbot_check'" class="system-job-editor__section">
        <h4>{{ t(`automation.systemJobs.kinds.${kind}`) }}</h4>
        <template v-if="kind === 'wkbot_crawl'">
          <div class="system-job-editor__row system-job-editor__row--stack">
            <label>{{ t('automation.systemJobs.editor.seeds') }}</label>
            <t-textarea v-model="seeds" :autosize="{ minRows: 4, maxRows: 10 }"
              :placeholder="t('automation.systemJobs.editor.seedsPlaceholder')" />
          </div>
          <p class="system-job-editor__hint">{{ t('automation.systemJobs.editor.seedsHint') }}</p>
          <div class="system-job-editor__row">
            <label>{{ t('automation.systemJobs.editor.limit') }}</label>
            <t-input-number v-model="cfg.limit" :min="0" theme="normal" />
          </div>
          <div class="system-job-editor__row">
            <label>{{ t('automation.systemJobs.editor.concurrency') }}</label>
            <t-input-number v-model="cfg.concurrency" :min="1" :max="64" theme="normal" />
          </div>
          <div class="system-job-editor__row">
            <label>{{ t('automation.systemJobs.editor.segmentMb') }}</label>
            <t-input-number v-model="cfg.segment_mb" :min="16" theme="normal" />
          </div>
          <div class="system-job-editor__row">
            <label>{{ t('automation.systemJobs.editor.ignoreRobots') }}</label>
            <t-switch v-model="cfg.ignore_robots" />
          </div>
          <div class="system-job-editor__row">
            <label>{{ t('automation.systemJobs.editor.proxy') }}</label>
            <t-input v-model="cfg.proxy" placeholder="http://192.168.31.208:3128" />
          </div>
        </template>
        <div class="system-job-editor__row">
          <label>{{ t('automation.systemJobs.editor.dataRoot') }}</label>
          <t-input v-model="cfg.data_root" placeholder="/mnt/sefs/wkbot" />
        </div>
        <div class="system-job-editor__row">
          <label>{{ t('automation.systemJobs.editor.dsn') }}</label>
          <t-input v-model="cfg.dsn" type="password" placeholder="mysql://user:pass@host:port/db" />
        </div>
        <p class="system-job-editor__hint">{{ t('automation.systemJobs.editor.dsnHint') }}</p>
      </section>

      <section v-if="kind === 'wkindex_daily' || kind === 'wkindex_monthly'" class="system-job-editor__section">
        <h4>{{ t(`automation.systemJobs.kinds.${kind}`) }}</h4>
        <div class="system-job-editor__row">
          <label>{{ t('automation.systemJobs.editor.cohort') }}</label>
          <t-select v-model="cfg.cohort" :options="cohortOptions" />
        </div>
        <template v-if="kind === 'wkindex_daily'">
          <div class="system-job-editor__row">
            <label>{{ t('automation.systemJobs.editor.limit') }}</label>
            <t-input-number v-model="cfg.limit" :min="0" theme="normal" />
          </div>
          <div class="system-job-editor__row">
            <label>{{ t('automation.systemJobs.editor.workers') }}</label>
            <t-input-number v-model="cfg.workers" :min="1" :max="64" theme="normal" />
          </div>
          <div class="system-job-editor__row">
            <label>{{ t('automation.systemJobs.editor.requestTimeout') }}</label>
            <t-input-number v-model="cfg.timeout" :min="1" :max="60" theme="normal" />
          </div>
          <div class="system-job-editor__row">
            <label>{{ t('automation.systemJobs.editor.shard') }}</label>
            <t-switch v-model="cfg.shard" />
          </div>
          <div class="system-job-editor__row">
            <label>{{ t('automation.systemJobs.editor.resume') }}</label>
            <t-switch v-model="cfg.resume" />
          </div>
          <div class="system-job-editor__row">
            <label>{{ t('automation.systemJobs.editor.rpdsqlDsn') }}</label>
            <t-input v-model="cfg.rpdsql_dsn" type="password" placeholder="mysql://wkbot:pass@192.168.31.207:13316/wkbot" />
          </div>
          <p class="system-job-editor__hint">{{ t('automation.systemJobs.editor.rpdsqlDsnHint') }}</p>
          <div class="system-job-editor__row">
            <label>{{ t('automation.systemJobs.editor.exportDetail') }}</label>
            <t-switch v-model="cfg.export_detail" />
          </div>
        </template>
        <div v-else class="system-job-editor__row">
          <label>{{ t('automation.systemJobs.editor.month') }}</label>
          <t-input v-model="cfg.month" placeholder="2026-12" />
        </div>
        <p class="system-job-editor__hint">{{ t('automation.systemJobs.editor.monthHint') }}</p>
      </section>

      <section v-if="kind === 'wkindex_publish'" class="system-job-editor__section">
        <h4>{{ t('automation.systemJobs.kinds.wkindex_publish') }}</h4>
        <div class="system-job-editor__row">
          <label>{{ t('automation.systemJobs.editor.repoUrl') }}</label>
          <t-input v-model="cfg.repo_url" placeholder="https://github.com/org/site.git" />
        </div>
        <p class="system-job-editor__hint">{{ t('automation.systemJobs.editor.repoUrlHint') }}</p>
        <div class="system-job-editor__row">
          <label>{{ t('automation.systemJobs.editor.branch') }}</label>
          <t-input v-model="cfg.branch" placeholder="main" />
        </div>
        <div class="system-job-editor__row">
          <label>{{ t('automation.systemJobs.editor.subdir') }}</label>
          <t-input v-model="cfg.subdir" placeholder="data/index" />
        </div>
        <div class="system-job-editor__row">
          <label>{{ t('automation.systemJobs.editor.tokenFile') }}</label>
          <t-input v-model="cfg.token_file" placeholder="/etc/wkjobs/site-token" />
        </div>
        <div class="system-job-editor__row">
          <label>{{ t('automation.systemJobs.editor.sshKeyFile') }}</label>
          <t-input v-model="cfg.ssh_key_file" placeholder="/etc/wkjobs/deploy_key" />
        </div>
        <div class="system-job-editor__row">
          <label>{{ t('automation.systemJobs.editor.commitMessage') }}</label>
          <t-input v-model="cfg.commit_message" placeholder="chore(index): update index {date}" />
        </div>
      </section>
    </div>
  </t-dialog>
</template>

<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { MessagePlugin } from 'tdesign-vue-next'
import { updateSystemJob, type SystemJob } from '@/api/systemJobs'

const props = defineProps<{ visible: boolean; job: SystemJob | null }>()
const emit = defineEmits<{
  (e: 'update:visible', value: boolean): void
  (e: 'saved', job: SystemJob): void
}>()

const { t } = useI18n()
const saving = ref(false)
const seeds = ref('')
const cfg = reactive<Record<string, any>>({})
const form = reactive({ cron: '', timezone: 'Asia/Shanghai', timeout_seconds: 3600 })

const visible = computed({
  get: () => props.visible,
  set: (value: boolean) => emit('update:visible', value),
})
const kind = computed(() => props.job?.kind ?? 'wkbot_crawl')
const cohortOptions = [
  { label: 'cn', value: 'cn' },
  { label: 'global', value: 'global' },
  { label: 'all', value: 'all' },
]

watch(() => props.job, (job) => {
  if (!job) return
  form.cron = job.cron || ''
  form.timezone = job.timezone || 'Asia/Shanghai'
  form.timeout_seconds = job.timeout_seconds || 3600
  for (const key of Object.keys(cfg)) delete cfg[key]
  Object.assign(cfg, job.config || {})
  seeds.value = String(job.config?.seeds || '')
}, { immediate: true })

function close() {
  visible.value = false
}

async function submit() {
  const job = props.job
  if (!job) return
  saving.value = true
  try {
    const res = await updateSystemJob(job.id, {
      cron: form.cron.trim(),
      timezone: form.timezone.trim() || 'Asia/Shanghai',
      timeout_seconds: form.timeout_seconds,
      config: { ...cfg, seeds: seeds.value },
    })
    MessagePlugin.success(t('common.saveSuccess'))
    emit('saved', res.data)
    visible.value = false
  } catch (e: any) {
    MessagePlugin.error(e?.message || t('common.operationFailed'))
  } finally {
    saving.value = false
  }
}
</script>

<style scoped lang="less">
.system-job-editor {
  display: flex;
  flex-direction: column;
  gap: 16px;
  max-height: 60vh;
  overflow-y: auto;
}

.system-job-editor__section {
  display: flex;
  flex-direction: column;
  gap: 8px;

  h4 {
    margin: 0;
    font-size: var(--app-text-base);
    font-weight: 600;
  }
}

.system-job-editor__row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;

  label {
    flex-shrink: 0;
    min-width: 128px;
    color: var(--td-text-color-secondary);
    font-size: var(--app-text-sm);
  }

  &--stack {
    flex-direction: column;
    align-items: stretch;
  }
}

.system-job-editor__hint {
  margin: 0;
  color: var(--td-text-color-placeholder);
  font-size: var(--app-text-xs);
  line-height: 1.5;
}
</style>
