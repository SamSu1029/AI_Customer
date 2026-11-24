import { onUnmounted, ref } from 'vue'
import { api } from './api'

export interface ImportStage {
  node: string
  status: 'running' | 'completed' | 'failed' | 'cancelled' | 'interrupted'
  started_at: string
  finished_at: string | null
}

export interface ImportProgress {
  attempt_id: string
  stages: ImportStage[]
  images?: { processed: number; total: number; described: number; failed: number }
}

export interface ImportTask {
  task_id: string
  attempt_id: string
  revision_id?: string | null
  status: string
  phase: string
  result?: { relative_path?: string; error_message?: string; ingestion_progress?: ImportProgress }
  error_code?: string | null
}

export const taskStatusText: Record<string, string> = {
  completed: '索引完成',
  running: '处理中',
  cancelled: '已取消',
  queued: '排队中',
  failed: '执行失败',
  interrupted: '执行中断',
  pending: '等待执行',
  ready: '索引已核验',
}

const stageText: Record<string, string> = {
  task_started: '开始处理',
  prepare: '准备文件',
  detect_document_type: '识别格式',
  convert_to_markdown: '转换文档',
  process_markdown_images: '处理图片',
  split_document: '生成切片',
  attach_metadata: '整理元数据',
  embed_chunks: '生成向量',
  write_milvus: '写入索引',
  ready: '索引已核验',
}

export const stageStatusText: Record<ImportStage['status'], string> = {
  running: '进行中',
  completed: '已完成',
  failed: '失败',
  cancelled: '已取消',
  interrupted: '已中断',
}

export function stageLabel(node: string) {
  return stageText[node] ?? node
}

export function taskImportProgress(task: ImportTask) {
  const progress = task.result?.ingestion_progress
  return progress?.attempt_id === task.attempt_id ? progress : undefined
}

export function mergeImportProgress(current?: ImportProgress, incoming?: ImportProgress): ImportProgress | undefined {
  if (!incoming) return current
  if (!current || current.attempt_id !== incoming.attempt_id) return incoming

  const stages = new Map(current.stages.map(stage => [stage.node, stage]))
  for (const stage of incoming.stages) {
    const previous = stages.get(stage.node)
    // 刷新或重连可能先收到比任务快照更早的事件。
    if (previous && previous.status !== 'running' && stage.status === 'running') continue
    if (previous && Date.parse(previous.finished_at ?? previous.started_at) > Date.parse(stage.finished_at ?? stage.started_at)) continue
    stages.set(stage.node, stage)
  }
  const images = incoming.images && (!current.images || incoming.images.processed >= current.images.processed)
    ? incoming.images
    : current.images
  return { attempt_id: current.attempt_id, stages: Array.from(stages.values()), images }
}

export function activeImport(task: ImportTask) {
  return ['queued', 'running'].includes(task.status)
}

export function canRetryImport(task: ImportTask) {
  return ['failed', 'interrupted'].includes(task.status) || (task.status === 'cancelled' && task.phase === 'cancelled')
}

export function importStage(task: ImportTask) {
  return task.status !== 'queued' ? stageText[task.phase] ?? '' : ''
}

const terminalEvents = ['task_completed', 'task_failed', 'task_cancelled']

export function useImportProgress(
  onSnapshot: (snapshot: ImportTask) => void,
  onProgress: (taskId: string, progress: ImportProgress) => void,
) {
  const state = ref<'connecting' | 'live' | 'snapshot' | 'unavailable' | 'idle'>('idle')
  let controller: AbortController | undefined
  let timer: ReturnType<typeof setTimeout> | undefined

  function stop() {
    controller?.abort()
    clearTimeout(timer)
    state.value = 'idle'
  }

  function tracking(task: ImportTask) {
    return activeImport(task) || (task.status === 'cancelled' && !canRetryImport(task))
  }

  function start(task: ImportTask) {
    stop()
    if (!tracking(task)) return
    const { task_id: id, attempt_id: attempt } = task
    const { signal } = controller = new AbortController()
    let cursor = '0-0'
    let snapshotOnly = !activeImport(task)
    state.value = 'connecting'

    async function connect() {
      if (!snapshotOnly) {
        try {
          const response = await fetch(`/api/v1/tasks/${id}/events?last_event_id=${cursor}`, {
            headers: { Authorization: `Bearer ${sessionStorage.getItem('hub-token')}` },
            signal,
          })
          if (signal.aborted) return
          if ([401, 403, 404].includes(response.status)) {
            state.value = 'unavailable'
            if (response.status === 401) await api(`/tasks/${id}`, { signal })
            return
          }
          if (!response.ok || !response.body) throw new Error('事件服务暂不可用')
          state.value = 'live'
          const reader = response.body.getReader()
          const decoder = new TextDecoder()
          let buffer = ''
          try {
            while (!signal.aborted) {
              const { value, done } = await reader.read()
              if (done || signal.aborted) break
              buffer += decoder.decode(value, { stream: true })
              let end = buffer.indexOf('\n\n')
              while (end >= 0) {
                const lines = buffer.slice(0, end).split('\n')
                buffer = buffer.slice(end + 2)
                end = buffer.indexOf('\n\n')
                const type = lines.find(line => line.startsWith('event: '))?.slice(7) ?? ''
                const payload = lines.find(line => line.startsWith('data: '))?.slice(6)
                if (!payload) continue
                if (type === 'access_revoked') {
                  state.value = 'unavailable'
                  return
                }
                if (['resync_required', 'stream_unavailable', 'task_snapshot'].includes(type)) {
                  snapshotOnly = true
                  break
                }
                const data = JSON.parse(payload) as { attempt_id?: string; data?: { ingestion_progress?: ImportProgress } }
                const eventId = lines.find(line => line.startsWith('id: '))?.slice(4)
                if (eventId === cursor || data.attempt_id !== attempt) continue
                if (eventId) cursor = eventId
                const update = data.data?.ingestion_progress
                if (update?.attempt_id === attempt && Array.isArray(update.stages)) onProgress(id, update)
                if (terminalEvents.includes(type)) {
                  snapshotOnly = true
                  break
                }
              }
              if (snapshotOnly) break
            }
          } finally {
            await reader.cancel().catch(() => {})
          }
        } catch {
          if (signal.aborted) return
        }
      }

      if (signal.aborted) return
      try {
        const snapshot = await api<ImportTask>(`/tasks/${id}`, { signal })
        if (signal.aborted) return
        onSnapshot(snapshot)
        state.value = 'snapshot'
        if (!tracking(snapshot) || snapshot.attempt_id !== attempt) return
      } catch {
        if (signal.aborted) return
        state.value = 'unavailable'
      }
      timer = setTimeout(connect, 4000)
    }

    void connect()
  }

  onUnmounted(stop)
  return { state, start, stop }
}
