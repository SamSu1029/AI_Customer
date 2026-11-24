import { api, ApiError } from './api'

export type Page<T> = { items: T[]; total: number }
export const pageSize = 30

export function withQuery(path: string, values: Record<string, string | number | undefined>) {
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(values)) {
    if (value !== undefined && value !== '') params.set(key, String(value))
  }
  return params.size ? path + '?' + params : path
}

const localTime = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
})
export function formatTime(value: string | null) {
  const time = value ? Date.parse(value) : NaN
  return Number.isFinite(time) ? localTime.format(time) : '未知'
}

export function operationError(error: unknown, endpoint=false) {
  if (endpoint && error instanceof ApiError && error.status === 404) return '此服务接口暂不可用。'
  return error instanceof Error ? error.message : '请求暂未完成，请重试。'
}

export type OperationTask = { task_id: string; status: string }
export const operationRunning = (task: OperationTask) => ['queued', 'running'].includes(task.status)
export const operationStatus: Record<string, string> = {
  queued: '排队中', running: '处理中', completed: '已完成', failed: '执行失败', cancelled: '已取消', interrupted: '已中断',
}

export async function observeOperation<T extends OperationTask>(path: string, signal: AbortSignal, update: (task: T) => void) {
  while (!signal.aborted) {
    const task = await api<T>(path, { signal })
    if (signal.aborted) return
    update(task)
    if (!operationRunning(task)) return task
    await new Promise<void>(resolve => {
      const timer = setTimeout(done, 3000)
      function done() {
        clearTimeout(timer)
        signal.removeEventListener('abort', done)
        resolve()
      }
      signal.addEventListener('abort', done, { once: true })
    })
  }
}
