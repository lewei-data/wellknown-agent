<template>
  <div class="my-files-page">
    <div class="header">
      <div class="header-title">
        <h2>
          <t-icon name="folder" size="24px" />
          <span>我的文件</span>
        </h2>
        <p class="header-subtitle">
          SeFS 共享存储 · 当前租户 <b>{{ tenantLabel }}</b>
          <span v-if="me?.mapping?.home" class="path-hint">（{{ me.mapping.home }}）</span>
        </p>
      </div>
    </div>

    <div class="content">
      <div class="files-card">
        <div class="toolbar">
          <div class="scope-tabs" role="tablist">
            <button
              type="button"
              role="tab"
              :aria-selected="scope === 'home'"
              :class="['scope-tab', { active: scope === 'home' }]"
              @click="switchScope('home')"
            >
              <t-icon name="user" size="16px" />
              我的文件
            </button>
            <button
              type="button"
              role="tab"
              :aria-selected="scope === 'shared'"
              :class="['scope-tab', { active: scope === 'shared' }]"
              @click="switchScope('shared')"
            >
              <t-icon name="usergroup" size="16px" />
              租户共享
            </button>
          </div>
          <div class="toolbar-actions">
            <t-button variant="outline" size="small" :loading="loading" @click="loadList()">
              <template #icon><t-icon name="refresh" size="16px" /></template>
              刷新
            </t-button>
            <t-button variant="outline" size="small" @click="openMkdir">
              <template #icon><t-icon name="folder-add" size="16px" /></template>
              新建文件夹
            </t-button>
            <t-button theme="primary" size="small" :loading="uploading" @click="triggerUpload">
              <template #icon><t-icon name="upload" size="16px" /></template>
              {{ uploading ? '上传中…' : '上传文件' }}
            </t-button>
            <input ref="fileInputRef" type="file" multiple class="hidden-input" @change="onFilesPicked" />
          </div>
        </div>

        <div class="crumb-row">
          <button
            v-if="currentPath"
            type="button"
            class="crumb-up"
            title="返回上一级"
            @click="goParent"
          >
            <t-icon name="chevron-left" size="16px" />
            上一级
          </button>
          <div class="crumbs">
            <button type="button" class="crumb" @click="goPath('')">
              {{ scope === 'home' ? '我的文件' : '租户共享' }}
            </button>
            <template v-for="c in breadcrumbs" :key="c.path">
              <span class="crumb-sep">/</span>
              <button type="button" class="crumb" @click="goPath(c.path)">{{ c.name }}</button>
            </template>
          </div>
        </div>

        <div v-if="loading && entries.length === 0" class="empty-box">
          <t-loading size="small" text="加载中…" />
        </div>
        <div v-else-if="entries.length === 0" class="empty-box">
          <t-icon name="folder-open" size="36px" />
          <p>{{ scope === 'home' ? '当前目录还没有文件' : '租户共享空间还没有文件' }}</p>
          <span class="empty-tip">点击右上角「上传文件」，或通过 WebDAV 客户端同步内容到这里</span>
        </div>
        <div v-else class="file-table">
          <div class="file-row file-row--head">
            <span class="col-name">名称</span>
            <span class="col-size">大小</span>
            <span class="col-time">修改时间</span>
            <span class="col-actions">操作</span>
          </div>
          <div v-for="ent in entries" :key="ent.path" class="file-row">
            <span class="col-name">
              <button type="button" class="name-btn" @click="openEntry(ent)">
                <t-icon :name="ent.is_dir ? 'folder' : 'file'" size="20px" :class="ent.is_dir ? 'icon-dir' : 'icon-file'" />
                <span class="name-text" :title="ent.name">{{ ent.name }}</span>
              </button>
            </span>
            <span class="col-size">{{ ent.is_dir ? '—' : formatSize(ent.size) }}</span>
            <span class="col-time">{{ formatTime(ent.modified) }}</span>
            <span class="col-actions">
              <t-button v-if="!ent.is_dir" variant="text" size="small" @click="downloadEntry(ent)">
                <template #icon><t-icon name="download" size="16px" /></template>
                下载
              </t-button>
              <t-button variant="text" size="small" @click="openRename(ent)">重命名</t-button>
              <t-button variant="text" size="small" theme="danger" @click="openDelete(ent)">删除</t-button>
            </span>
          </div>
        </div>
      </div>

      <div class="webdav-card">
        <div class="webdav-head">
          <div>
            <h3><t-icon name="link" size="18px" /> 客户端同步（WebDAV）</h3>
            <p class="webdav-desc">
              在 Finder、Windows 资源管理器、rclone、Cyberduck 等支持 WebDAV 的客户端中挂载，即可把本地内容同步到 SeFS 共享存储。
              写入「我的文件」的内容仅自己可见，写入「租户共享」的内容同租户成员均可见。
            </p>
          </div>
        </div>
        <div class="kv-list">
          <div class="kv-row">
            <span class="kv-label">WebDAV 地址</span>
            <code class="kv-value">{{ me?.webdav?.url || 'https://ai.boraydata.com/sefs/dav/' }}</code>
            <t-button variant="text" size="small" @click="copyText(me?.webdav?.url || 'https://ai.boraydata.com/sefs/dav/')">
              复制
            </t-button>
          </div>
          <div class="kv-row">
            <span class="kv-label">用户名</span>
            <code class="kv-value">{{ me?.webdav?.username || '-' }}</code>
            <t-button variant="text" size="small" @click="copyText(me?.webdav?.username || '')">复制</t-button>
          </div>
          <div class="kv-row">
            <span class="kv-label">密码</span>
            <span class="kv-value">下方生成的「访问令牌」</span>
          </div>
        </div>

        <div class="token-toolbar">
          <t-button size="small" theme="primary" variant="outline" @click="openCreateToken">
            <template #icon><t-icon name="add" size="16px" /></template>
            生成访问令牌
          </t-button>
        </div>

        <div v-if="createdToken" class="token-created">
          <div class="token-created-title">
            <t-icon name="check-circle-filled" size="16px" />
            新令牌已生成，请立即复制保存（关闭页面后不再完整显示）
          </div>
          <code class="token-created-value">{{ createdToken.token }}</code>
          <t-button size="small" variant="outline" @click="copyText(createdToken.token)">复制令牌</t-button>
        </div>

        <div v-if="tokens.length === 0" class="token-empty">暂无访问令牌，点击「生成访问令牌」后即可用客户端同步。</div>
        <div v-else class="token-list">
          <div v-for="tk in tokens" :key="tk.id" class="token-row">
            <div class="token-info">
              <span class="token-name">{{ tk.name }}</span>
              <span class="token-prefix">{{ tk.token_prefix }}…</span>
              <span class="token-meta">租户 {{ tk.tenant_id }} · {{ formatTime(tk.created_at) }}</span>
            </div>
            <t-button variant="text" size="small" theme="danger" @click="openRevokeToken(tk)">吊销</t-button>
          </div>
        </div>
      </div>
    </div>

    <!-- 新建文件夹 -->
    <t-dialog
      v-model:visible="mkdirVisible"
      header="新建文件夹"
      width="420px"
      :confirm-btn="{ content: '创建', loading: mkdirBusy }"
      cancel-btn="取消"
      @confirm="submitMkdir"
      @close="newFolderName = ''"
    >
      <t-input v-model="newFolderName" placeholder="请输入文件夹名称" :autofocus="true" @enter="submitMkdir" />
    </t-dialog>

    <!-- 重命名 -->
    <t-dialog
      v-model:visible="renameVisible"
      header="重命名"
      width="420px"
      :confirm-btn="{ content: '保存', loading: renameBusy }"
      cancel-btn="取消"
      @confirm="submitRename"
    >
      <t-input v-model="renameTarget.newName" placeholder="请输入新名称" :autofocus="true" @enter="submitRename" />
    </t-dialog>

    <!-- 删除确认 -->
    <t-dialog
      v-model:visible="deleteVisible"
      theme="warning"
      header="删除确认"
      width="440px"
      :confirm-btn="{ content: '删除', theme: 'danger', loading: deleteBusy }"
      cancel-btn="取消"
      @confirm="submitDelete"
    >
      <p class="dialog-text">
        确定删除{{ deleteTarget?.is_dir ? '文件夹' : '文件' }}「{{ deleteTarget?.name }}」吗？
        <template v-if="deleteTarget?.is_dir">文件夹内的全部内容会一并删除，</template>此操作不可恢复。
      </p>
    </t-dialog>

    <!-- 生成令牌 -->
    <t-dialog
      v-model:visible="tokenVisible"
      header="生成访问令牌"
      width="420px"
      :confirm-btn="{ content: '生成', loading: tokenBusy }"
      cancel-btn="取消"
      @confirm="submitCreateToken"
      @close="tokenName = ''"
    >
      <t-input v-model="tokenName" placeholder="令牌备注，如：MacBook 同步" :autofocus="true" @enter="submitCreateToken" />
    </t-dialog>

    <!-- 吊销令牌 -->
    <t-dialog
      v-model:visible="revokeVisible"
      theme="warning"
      header="吊销访问令牌"
      width="440px"
      :confirm-btn="{ content: '吊销', theme: 'danger', loading: revokeBusy }"
      cancel-btn="取消"
      @confirm="submitRevokeToken"
    >
      <p class="dialog-text">吊销后，使用令牌「{{ revokeTarget?.name }}」的客户端将无法继续同步，确定吊销吗？</p>
    </t-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { MessagePlugin } from 'tdesign-vue-next'

const API = '/sefs/api'

interface Entry {
  name: string
  path: string
  is_dir: boolean
  size: number
  mtime: number
  modified: string
}

interface TokenItem {
  id: string
  name: string
  token_prefix: string
  created_at: string
  tenant_id: number
  tenant_name?: string
}

const scope = ref<'home' | 'shared'>('home')
const paths = reactive<Record<'home' | 'shared', string>>({ home: '', shared: '' })
const entries = ref<Entry[]>([])
const breadcrumbs = ref<{ name: string; path: string }[]>([])
const loading = ref(false)
const uploading = ref(false)
const fileInputRef = ref<HTMLInputElement | null>(null)

const me = ref<any>(null)
const tokens = ref<TokenItem[]>([])
const createdToken = ref<any>(null)

const tenantLabel = computed(() => {
  const t = me.value?.tenant
  if (!t) return '-'
  return t.name ? `${t.name}（ID ${t.id}）` : `ID ${t.id}`
})
const currentPath = computed(() => paths[scope.value])

const mkdirVisible = ref(false)
const newFolderName = ref('')
const mkdirBusy = ref(false)

const renameVisible = ref(false)
const renameTarget = reactive({ scope: 'home' as 'home' | 'shared', path: '', newName: '' })
const renameBusy = ref(false)

const deleteVisible = ref(false)
const deleteTarget = ref<Entry | null>(null)
const deleteBusy = ref(false)

const tokenVisible = ref(false)
const tokenName = ref('')
const tokenBusy = ref(false)

const revokeVisible = ref(false)
const revokeTarget = ref<TokenItem | null>(null)
const revokeBusy = ref(false)

function authHeaders(): Record<string, string> {
  const headers: Record<string, string> = {}
  const token = localStorage.getItem('weknora_token')
  if (token) headers.Authorization = `Bearer ${token}`
  const tenantId = localStorage.getItem('weknora_selected_tenant_id')
  if (tenantId) headers['X-Tenant-ID'] = tenantId
  return headers
}

async function apiFetch(path: string, init: RequestInit = {}) {
  const resp = await fetch(`${API}${path}`, {
    ...init,
    headers: { ...authHeaders(), ...(init.headers || {}) },
  })
  if (!resp.ok) {
    let message = `请求失败（${resp.status}）`
    try {
      const data = await resp.json()
      if (data?.error) message = data.error
    } catch {
      // ignore
    }
    if (resp.status === 401) message = '登录状态无效或已过期，请刷新后重新登录'
    throw new Error(message)
  }
  return resp.json()
}

function errMsg(e: any) {
  return e?.message || '操作失败'
}

async function loadMe() {
  try {
    me.value = await apiFetch('/me')
  } catch (e) {
    MessagePlugin.error(errMsg(e))
  }
}

async function loadTokens() {
  try {
    const data = await apiFetch('/tokens')
    tokens.value = data.tokens || []
  } catch (e) {
    MessagePlugin.error(errMsg(e))
  }
}

async function loadList() {
  loading.value = true
  try {
    const path = paths[scope.value]
    const qs = `scope=${scope.value}&path=${encodeURIComponent(path)}`
    const data = await apiFetch(`/list?${qs}`)
    entries.value = data.entries || []
    breadcrumbs.value = data.breadcrumbs || []
  } catch (e) {
    entries.value = []
    breadcrumbs.value = []
    MessagePlugin.error(errMsg(e))
  } finally {
    loading.value = false
  }
}

function switchScope(next: 'home' | 'shared') {
  if (scope.value === next) return
  scope.value = next
  loadList()
}

function goPath(path: string) {
  paths[scope.value] = path
  loadList()
}

function goParent() {
  const cur = paths[scope.value]
  if (!cur) return
  const idx = cur.lastIndexOf('/')
  goPath(idx === -1 ? '' : cur.slice(0, idx))
}

function openEntry(ent: Entry) {
  if (ent.is_dir) {
    goPath(ent.path)
  } else {
    downloadEntry(ent)
  }
}

function formatSize(size: number) {
  if (size < 1024) return `${size} B`
  const units = ['KB', 'MB', 'GB', 'TB']
  let v = size / 1024
  let i = 0
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024
    i++
  }
  return `${v.toFixed(v >= 100 ? 0 : v >= 10 ? 1 : 2)} ${units[i]}`
}

function formatTime(input: string | number) {
  if (!input) return '-'
  const d = new Date(input)
  if (Number.isNaN(d.getTime())) return String(input)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

async function copyText(text: string) {
  if (!text) return
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
    } else {
      const ta = document.createElement('textarea')
      ta.value = text
      ta.style.position = 'fixed'
      ta.style.opacity = '0'
      document.body.appendChild(ta)
      ta.select()
      document.execCommand('copy')
      document.body.removeChild(ta)
    }
    MessagePlugin.success('已复制')
  } catch {
    MessagePlugin.error('复制失败，请手动选择复制')
  }
}

async function downloadEntry(ent: Entry) {
  try {
    const qs = `scope=${scope.value}&path=${encodeURIComponent(ent.path)}`
    const resp = await fetch(`${API}/download?${qs}`, { headers: authHeaders() })
    if (!resp.ok) {
      let message = `下载失败（${resp.status}）`
      try {
        message = (await resp.json()).error || message
      } catch {
        // ignore
      }
      throw new Error(message)
    }
    const blob = await resp.blob()
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = ent.name
    document.body.appendChild(a)
    a.click()
    document.body.removeChild(a)
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  } catch (e) {
    MessagePlugin.error(errMsg(e))
  }
}

function triggerUpload() {
  fileInputRef.value?.click()
}

async function onFilesPicked(event: Event) {
  const input = event.target as HTMLInputElement
  const files = Array.from(input.files || [])
  input.value = ''
  if (!files.length) return
  uploading.value = true
  let ok = 0
  let failed = 0
  try {
    for (const file of files) {
      try {
        const qs = `scope=${scope.value}&path=${encodeURIComponent(paths[scope.value])}&name=${encodeURIComponent(file.name)}`
        const resp = await fetch(`${API}/upload?${qs}`, {
          method: 'PUT',
          headers: { ...authHeaders(), 'Content-Type': 'application/octet-stream' },
          body: file,
        })
        if (!resp.ok) {
          let message = `上传失败（${resp.status}）`
          try {
            message = (await resp.json()).error || message
          } catch {
            // ignore
          }
          throw new Error(message)
        }
        ok++
      } catch (e) {
        failed++
        MessagePlugin.error(`${file.name}：${errMsg(e)}`)
      }
    }
    if (ok > 0) MessagePlugin.success(`已上传 ${ok} 个文件`)
  } finally {
    uploading.value = false
    await loadList()
  }
}

function openMkdir() {
  newFolderName.value = ''
  mkdirVisible.value = true
}

async function submitMkdir() {
  const name = newFolderName.value.trim()
  if (!name) {
    MessagePlugin.warning('请输入文件夹名称')
    return
  }
  mkdirBusy.value = true
  try {
    await apiFetch('/mkdir', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ scope: scope.value, path: paths[scope.value], name }),
    })
    mkdirVisible.value = false
    MessagePlugin.success('文件夹已创建')
    await loadList()
  } catch (e) {
    MessagePlugin.error(errMsg(e))
  } finally {
    mkdirBusy.value = false
  }
}

function openRename(ent: Entry) {
  renameTarget.scope = scope.value
  renameTarget.path = ent.path
  renameTarget.newName = ent.name
  renameVisible.value = true
}

async function submitRename() {
  const name = renameTarget.newName.trim()
  if (!name) {
    MessagePlugin.warning('请输入新名称')
    return
  }
  renameBusy.value = true
  try {
    await apiFetch('/rename', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ scope: renameTarget.scope, path: renameTarget.path, new_name: name }),
    })
    renameVisible.value = false
    MessagePlugin.success('已重命名')
    await loadList()
  } catch (e) {
    MessagePlugin.error(errMsg(e))
  } finally {
    renameBusy.value = false
  }
}

function openDelete(ent: Entry) {
  deleteTarget.value = ent
  deleteVisible.value = true
}

async function submitDelete() {
  const target = deleteTarget.value
  if (!target) return
  deleteBusy.value = true
  try {
    const qs = `scope=${scope.value}&path=${encodeURIComponent(target.path)}`
    await apiFetch(`/delete?${qs}`, { method: 'DELETE' })
    deleteVisible.value = false
    MessagePlugin.success('已删除')
    await loadList()
  } catch (e) {
    MessagePlugin.error(errMsg(e))
  } finally {
    deleteBusy.value = false
  }
}

function openCreateToken() {
  tokenName.value = ''
  tokenVisible.value = true
}

async function submitCreateToken() {
  tokenBusy.value = true
  try {
    const data = await apiFetch('/tokens', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: tokenName.value.trim() || 'WebDAV 访问令牌' }),
    })
    createdToken.value = data
    tokenVisible.value = false
    MessagePlugin.success('访问令牌已生成')
    await loadTokens()
  } catch (e) {
    MessagePlugin.error(errMsg(e))
  } finally {
    tokenBusy.value = false
  }
}

function openRevokeToken(tk: TokenItem) {
  revokeTarget.value = tk
  revokeVisible.value = true
}

async function submitRevokeToken() {
  const target = revokeTarget.value
  if (!target) return
  revokeBusy.value = true
  try {
    await apiFetch(`/tokens/${encodeURIComponent(target.id)}`, { method: 'DELETE' })
    revokeVisible.value = false
    MessagePlugin.success('令牌已吊销')
    if (createdToken.value?.id === target.id) createdToken.value = null
    await loadTokens()
  } catch (e) {
    MessagePlugin.error(errMsg(e))
  } finally {
    revokeBusy.value = false
  }
}

onMounted(async () => {
  await loadMe()
  await Promise.all([loadList(), loadTokens()])
})
</script>

<style scoped>
.my-files-page {
  display: flex;
  flex-direction: column;
  height: 100%;
  overflow: hidden;
  background: var(--td-bg-color-page, #f5f6f7);
}

.header {
  padding: 24px 32px 8px;
}

.header-title h2 {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 0;
  font-size: 20px;
  font-weight: 600;
  color: var(--td-text-color-primary, #1d2129);
}

.header-subtitle {
  margin: 6px 0 0 32px;
  font-size: 13px;
  color: var(--td-text-color-secondary, #6b7280);
}

.path-hint {
  color: var(--td-text-color-placeholder, #9aa0a6);
}

.content {
  flex: 1;
  overflow: auto;
  padding: 12px 32px 32px;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.files-card,
.webdav-card {
  background: var(--td-bg-color-container, #fff);
  border: 1px solid var(--td-component-border, #e7e7e7);
  border-radius: 10px;
  padding: 16px 20px;
}

.toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.scope-tabs {
  display: inline-flex;
  gap: 4px;
  padding: 3px;
  background: var(--td-bg-color-secondarycontainer, #f1f2f4);
  border-radius: 8px;
}

.scope-tab {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 14px;
  border: none;
  border-radius: 6px;
  background: transparent;
  cursor: pointer;
  font-size: 13px;
  color: var(--td-text-color-secondary, #4b5563);
}

.scope-tab.active {
  background: var(--td-bg-color-container, #fff);
  color: var(--td-brand-color, #0052d9);
  font-weight: 500;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.06);
}

.toolbar-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.hidden-input {
  display: none;
}

.crumb-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 14px 0 10px;
  min-height: 28px;
  flex-wrap: wrap;
}

.crumb-up {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  border: 1px solid var(--td-component-border, #e7e7e7);
  background: transparent;
  border-radius: 4px;
  padding: 2px 8px;
  font-size: 12px;
  cursor: pointer;
  color: var(--td-text-color-primary, #333);
}

.crumbs {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-wrap: wrap;
  font-size: 13px;
}

.crumb {
  border: none;
  background: transparent;
  cursor: pointer;
  padding: 2px 4px;
  border-radius: 4px;
  color: var(--td-text-color-secondary, #4b5563);
}

.crumb:hover {
  color: var(--td-brand-color, #0052d9);
  background: var(--td-bg-color-container-hover, #f3f4f6);
}

.crumb-sep {
  color: var(--td-text-color-placeholder, #9aa0a6);
}

.empty-box {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 48px 0;
  color: var(--td-text-color-secondary, #6b7280);
  font-size: 13px;
}

.empty-box p {
  margin: 0;
}

.empty-tip {
  font-size: 12px;
  color: var(--td-text-color-placeholder, #9aa0a6);
}

.file-table {
  border-top: 1px solid var(--td-component-border, #f0f0f0);
}

.file-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 100px 150px 190px;
  align-items: center;
  gap: 8px;
  padding: 8px 4px;
  border-bottom: 1px solid var(--td-component-border, #f3f4f6);
  font-size: 13px;
  color: var(--td-text-color-primary, #1d2129);
}

.file-row--head {
  font-size: 12px;
  color: var(--td-text-color-placeholder, #8a8f99);
  padding: 8px 4px;
}

.col-size,
.col-time {
  color: var(--td-text-color-secondary, #6b7280);
  white-space: nowrap;
}

.col-actions {
  display: flex;
  justify-content: flex-end;
  gap: 2px;
}

.col-name {
  min-width: 0;
}

.name-btn {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  max-width: 100%;
  border: none;
  background: transparent;
  cursor: pointer;
  padding: 2px 0;
  font-size: 13px;
  color: var(--td-text-color-primary, #1d2129);
  text-align: left;
}

.name-btn:hover .name-text {
  color: var(--td-brand-color, #0052d9);
  text-decoration: underline;
}

.name-text {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.icon-dir {
  color: #f5a623;
}

.icon-file {
  color: var(--td-text-color-secondary, #6b7280);
}

.webdav-head h3 {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--td-text-color-primary, #1d2129);
}

.webdav-desc {
  margin: 6px 0 12px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--td-text-color-secondary, #6b7280);
}

.kv-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 10px 12px;
  background: var(--td-bg-color-secondarycontainer, #f7f8fa);
  border-radius: 8px;
}

.kv-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
}

.kv-label {
  width: 96px;
  flex-shrink: 0;
  color: var(--td-text-color-secondary, #6b7280);
}

.kv-value {
  flex: 1;
  min-width: 0;
  overflow-wrap: anywhere;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12px;
  color: var(--td-text-color-primary, #1d2129);
}

.token-toolbar {
  margin-top: 12px;
}

.token-created {
  margin-top: 10px;
  padding: 10px 12px;
  border: 1px solid var(--td-success-color-border, #c6f0d5);
  background: var(--td-success-color-1, #e8f8ef);
  border-radius: 8px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  align-items: flex-start;
}

.token-created-title {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--td-success-color, #2ba471);
}

.token-created-value {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12px;
  word-break: break-all;
  color: var(--td-text-color-primary, #1d2129);
}

.token-empty {
  margin-top: 10px;
  font-size: 12px;
  color: var(--td-text-color-placeholder, #9aa0a6);
}

.token-list {
  margin-top: 10px;
  border-top: 1px solid var(--td-component-border, #f0f0f0);
}

.token-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 8px 2px;
  border-bottom: 1px solid var(--td-component-border, #f3f4f6);
}

.token-info {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 12px;
}

.token-name {
  font-weight: 500;
  color: var(--td-text-color-primary, #1d2129);
}

.token-prefix {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  color: var(--td-text-color-secondary, #6b7280);
}

.token-meta {
  color: var(--td-text-color-placeholder, #9aa0a6);
}

.dialog-text {
  margin: 0;
  font-size: 13px;
  line-height: 1.7;
  color: var(--td-text-color-primary, #1d2129);
}
</style>
