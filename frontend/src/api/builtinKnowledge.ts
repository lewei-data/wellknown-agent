import { get, put } from '../utils/request'

export type BuiltinKnowledgeStatus =
  | 'disabled'
  | 'provisioning'
  | 'indexing'
  | 'ready'
  | 'failed'

export interface BuiltinKnowledgeBaseItem {
  slug: string
  name: string
  description: string
  enabled: boolean
  status: BuiltinKnowledgeStatus
  knowledge_base_id?: string
  doc_total: number
  doc_ready: number
  error?: string
  updated_at?: string
}

interface Envelope<T> {
  success: boolean
  data: T
}

/** Lists the built-in knowledge bases with this workspace's toggle state. */
export async function listBuiltinKnowledgeBases(): Promise<BuiltinKnowledgeBaseItem[]> {
  const res = (await get<Envelope<BuiltinKnowledgeBaseItem[]>>(
    '/api/v1/builtin-knowledge-bases',
  )) as unknown as Envelope<BuiltinKnowledgeBaseItem[]>
  return res?.data ?? []
}

/** Turns one built-in knowledge base on or off for this workspace. */
export async function updateBuiltinKnowledgeBase(
  slug: string,
  enabled: boolean,
): Promise<BuiltinKnowledgeBaseItem | null> {
  const res = (await put<Envelope<BuiltinKnowledgeBaseItem>>(
    `/api/v1/builtin-knowledge-bases/${encodeURIComponent(slug)}`,
    { enabled },
  )) as unknown as Envelope<BuiltinKnowledgeBaseItem>
  return res?.data ?? null
}
