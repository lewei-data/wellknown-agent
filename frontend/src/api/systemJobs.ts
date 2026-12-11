import { get, post, put } from '@/utils/request'

// 内置数据任务的类型；每种类型在后端 wkjobs 执行器里对应一条固定命令。
export type SystemJobKind =
  | 'wkbot_crawl'
  | 'wkbot_check'
  | 'wkindex_daily'
  | 'wkindex_monthly'
  | 'wkindex_publish'

export type SystemJobRunStatus = 'queued' | 'running' | 'succeeded' | 'failed' | 'timeout'

export interface SystemJob {
  id: string
  name: string
  description: string
  kind: SystemJobKind
  enabled: boolean
  cron: string
  timezone: string
  config: Record<string, unknown>
  timeout_seconds: number
  next_run_at?: string | null
  last_run_at?: string | null
  last_status: SystemJobRunStatus | ''
  active_run_id?: string
  created_at: string
  updated_at: string
}

export interface SystemJobRun {
  id: string
  job_id: string
  trigger: 'schedule' | 'manual'
  status: SystemJobRunStatus
  started_at?: string | null
  finished_at?: string | null
  exit_code?: number | null
  summary: string
  log_tail?: string
}

export interface SystemJobPatch {
  name?: string
  description?: string
  enabled?: boolean
  cron?: string
  timezone?: string
  timeout_seconds?: number
  config?: Record<string, unknown>
}

const base = '/api/v1/system-jobs'
const enc = encodeURIComponent

export function listSystemJobs() {
  return get<{ success: boolean; data: SystemJob[] }>(base)
}

export function getSystemJob(id: string) {
  return get<{ success: boolean; data: SystemJob }>(`${base}/${enc(id)}`)
}

export function updateSystemJob(id: string, patch: SystemJobPatch) {
  return put<{ success: boolean; data: SystemJob }>(`${base}/${enc(id)}`, patch)
}

export function runSystemJob(id: string) {
  return post<{ success: boolean; data: SystemJobRun }>(`${base}/${enc(id)}/run`, {})
}

export function listSystemJobRuns(id: string, limit = 20) {
  return get<{ success: boolean; data: SystemJobRun[] }>(`${base}/${enc(id)}/runs?limit=${limit}`)
}

/** 运行详情；tail 为日志尾部行数。 */
export function getSystemJobRun(runId: string, tail = 200) {
  return get<{ success: boolean; data: SystemJobRun }>(
    `/api/v1/system-job-runs/${enc(runId)}?tail=${tail}`,
  )
}
