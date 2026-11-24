import { api, ApiError, expireSession } from './api'

export type QueryStatus = 'queued' | 'running' | 'completed' | 'failed' | 'cancelled' | 'interrupted'
export type ResultState = 'answered' | 'partial_restricted' | 'restricted' | 'no_evidence' | 'indeterminate' | 'technical_error'
export type OpenPoint = { text: string; reason: 'needs_input' | 'no_evidence' | 'restricted' | 'uncertain' }
export type Citation = { citation_id: number; chunk_id: string; file_title: string; title_path: string[] }
export type QueryImage = { name: string; description: string | null; url: string; citation_ids: number[] }
export type Conversation = { conversation_id: string; title: string; created_at: string }
export type QuerySource = { file_title: string; title_path: string[]; content: string; edited: boolean; images?: QueryImage[] }

type QueryIdentity = { task_id: string; turn_id: string; attempt_id: string; status: QueryStatus }
type QueryResult = { answer: string | null; citations: Citation[]; images?: QueryImage[] }
type QueryTimestamps = { asked_at?: string | null; answered_at?: string | null }
type QueryOutcome = {
  result_state: ResultState | null; notice: string | null; access_revoked: boolean
  response_kind?: 'answer' | 'notice' | 'clarification' | null
  coverage?: 'complete' | 'partial' | 'none' | null
  open_points?: OpenPoint[]
  clarification?: string | null
}
export type QueryTurn = QueryIdentity & QueryOutcome & QueryResult & QueryTimestamps & { question: string }
export type QuerySnapshot = QueryIdentity & QueryOutcome & QueryTimestamps & { phase: string; result: QueryResult }
export type ConversationPage = { items: Conversation[]; next_cursor: string | null }
export type ConversationHistory = Conversation & { turns: QueryTurn[]; next_cursor: string | null }
export type ConnectionState = 'connecting' | 'live' | 'reconnecting' | 'snapshot'

export const queryActive = (status: QueryStatus) => status === 'queued' || status === 'running'
export const queryTask = (id: string, signal?: AbortSignal) => api<QuerySnapshot>('/tasks/' + encodeURIComponent(id), { signal })

const imageTypes: Record<string, string> = { png: 'image/png', jpg: 'image/jpeg', jpeg: 'image/jpeg', gif: 'image/gif', webp: 'image/webp' }
const assetPath = /^\/api\/v1\/knowledge\/[\w-]+\/revisions\/[\w-]+\/assets\/.+$/

export async function queryImage(image: QueryImage, signal: AbortSignal) {
  if (!image.url.startsWith('/api/v1/knowledge/')) throw new Error('图片地址无效')
  const url = new URL(image.url, window.location.origin)
  if (url.origin !== window.location.origin || !assetPath.test(url.pathname) || url.search || url.hash) {
    throw new Error('图片地址无效')
  }
  const extension = image.name.match(/\.([a-z]+)$/i)?.[1].toLowerCase() ?? ''
  const type = imageTypes[extension]
  if (!type) throw new Error('图片格式无法预览')
  const token = sessionStorage.getItem('hub-token')
  const response = await fetch(url.pathname, {
    headers: token ? { Authorization: 'Bearer ' + token } : {},
    signal, cache: 'no-store', credentials: 'omit', redirect: 'error',
  })
  if (response.status === 401) expireSession()
  if (!response.ok) throw new ApiError(response.status, '此图片当前不可访问。')
  // 受控附件接口返回 octet-stream，预览限定为导入支持的栅格图片。
  return new Blob([await response.blob()], { type })
}

type Listener = {
  state: (state: ConnectionState) => void
  delta: (value: string) => void
  phase: (phase: string) => void
  snapshot: (snapshot: QuerySnapshot) => void
  gap: () => void
  revoked: () => void
}

function readFrame(block: string) {
  const fields = block.split('\n')
  return {
    type: fields.find(line => line.startsWith('event:'))?.slice(6).trim(),
    id: fields.find(line => line.startsWith('id:'))?.slice(3).trim(),
    data: fields.filter(line => line.startsWith('data:')).map(line => line.slice(5).replace(/^ /, '')).join('\n'),
  }
}

function newerCursor(next: string, current: string) {
  if (!/^\d+-\d+$/.test(next)) return false
  const [time, count] = next.split('-').map(BigInt)
  const [currentTime, currentCount] = current.split('-').map(BigInt)
  return time > currentTime || (time === currentTime && count > currentCount)
}

function pause(signal: AbortSignal) {
  return new Promise<void>(resolve => {
    function done() {
      clearTimeout(timeout)
      signal.removeEventListener('abort', done)
      resolve()
    }
    const timeout = setTimeout(done, 2000)
    signal.addEventListener('abort', done, { once: true })
    if (signal.aborted) done()
  })
}

export async function followQuery(task: QueryIdentity, signal: AbortSignal, listener: Listener) {
  let cursor = '0-0'
  let snapshotOnly = false
  let canConnect = true
  listener.state('connecting')
  while (!signal.aborted) {
    if (!snapshotOnly && canConnect) {
      try {
        const token = sessionStorage.getItem('hub-token')
        const params = new URLSearchParams({ attempt_id: task.attempt_id, last_event_id: cursor })
        const response = await fetch('/api/v1/tasks/' + encodeURIComponent(task.task_id) + '/events?' + params, {
          headers: token ? { Authorization: 'Bearer ' + token } : {},
          signal,
        })
        if (signal.aborted) return
        if ([401, 403, 404].includes(response.status)) {
          listener.revoked()
          if (response.status === 401) expireSession()
          return
        }
        if (!response.ok || !response.body) throw new ApiError(response.status, '问答连接暂不可用')
        listener.state('live')
        const reader = response.body.getReader()
        const decoder = new TextDecoder()
        let buffer = ''
        try {
          frames: while (!signal.aborted) {
            const { value, done } = await reader.read()
            if (done || signal.aborted) break
            buffer = (buffer + decoder.decode(value, { stream: true })).replace(/\r\n/g, '\n')
            for (let end = buffer.indexOf('\n\n'); end >= 0; end = buffer.indexOf('\n\n')) {
              const frame = readFrame(buffer.slice(0, end))
              buffer = buffer.slice(end + 2)
              if (!frame.data) continue
              if (frame.type === 'access_revoked') { listener.revoked(); return }
              if (frame.type === 'resync_required') {
                snapshotOnly = true
                listener.gap()
                break frames
              }
              if (frame.type === 'stream_unavailable') break frames
              const data = JSON.parse(frame.data)
              if (!frame.id) {
                if (frame.type === 'task_snapshot' || frame.type === 'task_cancelled') {
                  if (data.task_id === task.task_id && data.attempt_id === task.attempt_id && !queryActive(data.status)) {
                    listener.snapshot(data)
                    return
                  }
                  break frames
                }
                continue
              }
              if (data.task_id !== task.task_id || data.attempt_id !== task.attempt_id || !newerCursor(frame.id, cursor)) continue
              cursor = frame.id
              if (frame.type === 'answer_delta' && typeof data.data?.delta === 'string') listener.delta(data.data.delta)
              if ((frame.type === 'task_started' || frame.type === 'progress') && typeof data.data?.phase === 'string') listener.phase(data.data.phase)
              if (['task_completed', 'task_failed', 'task_cancelled'].includes(frame.type ?? '')) {
                if (data.data?.task_id === task.task_id && data.data?.attempt_id === task.attempt_id) {
                  listener.snapshot(data.data)
                  return
                }
                break frames
              }
            }
          }
        } finally {
          await reader.cancel().catch(() => {})
        }
      } catch {
        if (signal.aborted) return
      }
    }

    if (signal.aborted) return
    listener.state(snapshotOnly ? 'snapshot' : 'reconnecting')
    try {
      const latest = await queryTask(task.task_id, signal)
      if (signal.aborted) return
      listener.snapshot(latest)
      if (latest.access_revoked || latest.attempt_id !== task.attempt_id || !queryActive(latest.status)) return
      canConnect = true
    } catch (error) {
      if (signal.aborted) return
      if (error instanceof ApiError && [401, 403, 404].includes(error.status)) { listener.revoked(); return }
      canConnect = false
    }
    await pause(signal)
  }
}
