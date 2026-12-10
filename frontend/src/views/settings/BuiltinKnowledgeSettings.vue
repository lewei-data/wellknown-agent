<template>
  <div class="builtin-kb-settings">
    <div class="section-header">
      <h2>{{ t('builtinKnowledge.title') }}</h2>
      <p class="section-description">{{ t('builtinKnowledge.description') }}</p>
    </div>

    <div v-if="errorMessage" class="error-banner">
      {{ errorMessage }}
    </div>

    <div v-if="loading" class="loading-row">
      <t-loading size="small" />
      <span>{{ t('builtinKnowledge.loading') }}</span>
    </div>

    <div v-else class="builtin-kb-list">
      <div v-for="item in items" :key="item.slug" class="builtin-kb-card">
        <div class="card-main">
          <div class="card-title-row">
            <span class="card-title">{{ item.name }}</span>
            <span :class="['status-badge', `status-${item.status}`]">
              {{ statusText(item) }}
            </span>
          </div>
          <p class="card-desc">{{ item.description }}</p>
          <div class="card-meta">
            <span>{{ t('builtinKnowledge.docCount', { ready: item.doc_ready, total: item.doc_total }) }}</span>
            <span v-if="item.status === 'indexing'">{{ t('builtinKnowledge.indexingHint') }}</span>
          </div>
          <p v-if="item.error" class="card-error">{{ item.error }}</p>
        </div>
        <div class="card-control">
          <t-switch
            :value="item.enabled"
            :loading="pending.has(item.slug)"
            :disabled="pending.has(item.slug)"
            @change="(value: boolean) => handleToggle(item, value)"
          />
        </div>
      </div>
    </div>

    <p class="footnote">{{ t('builtinKnowledge.footnote') }}</p>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  listBuiltinKnowledgeBases,
  updateBuiltinKnowledgeBase,
  type BuiltinKnowledgeBaseItem,
} from '@/api/builtinKnowledge'

const { t } = useI18n()

const items = ref<BuiltinKnowledgeBaseItem[]>([])
const loading = ref(true)
const errorMessage = ref('')
const pending = ref<Set<string>>(new Set())

let pollTimer: ReturnType<typeof setInterval> | null = null

const busy = computed(() =>
  items.value.some((item) => item.status === 'provisioning' || item.status === 'indexing'),
)

async function load(showLoading = false) {
  if (showLoading) loading.value = true
  try {
    items.value = await listBuiltinKnowledgeBases()
    errorMessage.value = ''
  } catch (error: any) {
    errorMessage.value = error?.message || String(error)
  } finally {
    loading.value = false
    syncPolling()
  }
}

function syncPolling() {
  if (busy.value && !pollTimer) {
    pollTimer = setInterval(() => {
      void load()
    }, 5000)
  } else if (!busy.value && pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

async function handleToggle(item: BuiltinKnowledgeBaseItem, value: boolean) {
  const next = new Set(pending.value)
  next.add(item.slug)
  pending.value = next
  try {
    await updateBuiltinKnowledgeBase(item.slug, value)
    await load()
  } catch (error: any) {
    errorMessage.value = error?.message || String(error)
  } finally {
    const rest = new Set(pending.value)
    rest.delete(item.slug)
    pending.value = rest
  }
}

function statusText(item: BuiltinKnowledgeBaseItem): string {
  if (!item.enabled && item.status !== 'failed') {
    return t('builtinKnowledge.status.disabled')
  }
  return t(`builtinKnowledge.status.${item.status}`)
}

onMounted(() => {
  void load(true)
})

onBeforeUnmount(() => {
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
})
</script>

<style scoped>
.builtin-kb-settings {
  max-width: 820px;
}

.section-header h2 {
  margin: 0 0 6px;
  font-size: 18px;
  font-weight: 600;
}

.section-description {
  margin: 0 0 20px;
  color: var(--td-text-color-secondary, #666);
  font-size: 13px;
  line-height: 1.6;
}

.error-banner {
  margin-bottom: 16px;
  padding: 10px 14px;
  border-radius: 8px;
  background: rgba(220, 60, 60, 0.08);
  color: #c9353f;
  font-size: 13px;
}

.loading-row {
  display: flex;
  align-items: center;
  gap: 10px;
  color: var(--td-text-color-secondary, #666);
  font-size: 13px;
}

.builtin-kb-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.builtin-kb-card {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 20px;
  padding: 16px 18px;
  border: 1px solid var(--td-component-stroke, #eee);
  border-radius: 10px;
  background: var(--td-bg-color-container, #fff);
}

.card-main {
  min-width: 0;
}

.card-title-row {
  display: flex;
  align-items: center;
  gap: 10px;
}

.card-title {
  font-size: 15px;
  font-weight: 600;
}

.status-badge {
  padding: 1px 8px;
  border-radius: 10px;
  font-size: 12px;
  line-height: 18px;
  background: rgba(0, 0, 0, 0.05);
  color: var(--td-text-color-secondary, #666);
}

.status-ready {
  background: rgba(46, 160, 67, 0.12);
  color: #2a8c3b;
}

.status-indexing,
.status-provisioning {
  background: rgba(230, 150, 30, 0.14);
  color: #b8730c;
}

.status-failed {
  background: rgba(220, 60, 60, 0.12);
  color: #c9353f;
}

.card-desc {
  margin: 8px 0 10px;
  color: var(--td-text-color-secondary, #666);
  font-size: 13px;
  line-height: 1.6;
}

.card-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 14px;
  color: var(--td-text-color-placeholder, #999);
  font-size: 12px;
}

.card-error {
  margin: 8px 0 0;
  color: #c9353f;
  font-size: 12px;
  word-break: break-all;
}

.card-control {
  padding-top: 2px;
}

.footnote {
  margin: 20px 0 0;
  color: var(--td-text-color-placeholder, #999);
  font-size: 12px;
  line-height: 1.6;
}
</style>
