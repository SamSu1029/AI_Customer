<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { ChatDotRound, Plus, Promotion, Refresh } from '@element-plus/icons-vue'
import { api, ApiError } from '../api'
import { followQuery, queryActive, queryTask } from '../queryApi'
import type {
  Citation, ConnectionState, Conversation, ConversationHistory, ConversationPage, QuerySnapshot, QuerySource, QueryStatus, QueryTurn, ResultState,
} from '../queryApi'
import { withQuery } from '../operationsUi'
import { useAuth } from '../stores/auth'
import ChatMarkdown from './ChatMarkdown.vue'
import QueryImages from './QueryImages.vue'

type Turn = QueryTurn & { delta: string; phase: string; connection?: ConnectionState }
type PendingQuestion = { conversationId: string; question: string; key: string }
const auth = useAuth()
const conversations = ref<Conversation[]>([])
const selectedId = ref('')
const turns = ref<Turn[]>([])
const draft = ref('')
const listLoading = ref(false)
const historyLoading = ref(false)
const olderLoading = ref(false)
const listCursor = ref<string | null>(null)
const historyCursor = ref<string | null>(null)
const sending = ref(false)
const creating = ref(false)
const listError = ref('')
const historyError = ref('')
const olderError = ref('')
const sendError = ref('')
const unavailable = ref(false)
const pending = ref<PendingQuestion>()
const suggestions = ref<{ id: string; question: string }[]>([])
const acting = ref<Record<string, boolean>>({})
const source = ref<{ turnId: string; value?: QuerySource; error?: string }>()
const sourceTurn = computed(() => turns.value.find(turn => turn.turn_id === source.value?.turnId))
const transcript = ref<HTMLElement>()
const composer = ref<{ focus: () => void }>()
const selection = computed(() => conversations.value.find(item => item.conversation_id === selectedId.value))
const activeTurn = computed(() => turns.value.some(turn => queryActive(turn.status) && !turn.access_revoked))
const canSend = computed(() => !!draft.value.trim() && !activeTurn.value && !historyLoading.value
  && !historyError.value && !sending.value && !creating.value)
const progressLabels: Record<string, string> = {
  prepare: '准备检索', basis_saved: '已核对参考资料', generating: '正在生成回答',
  routing: '正在判断问题类型', planning: '正在整理问题要点', searching: '正在检索有权知识',
  reading_context: '正在核对相关上下文',
}
const taskLabels: Record<QueryStatus, string> = {
  queued: '等待处理', running: '处理中', completed: '已完成', failed: '执行失败', cancelled: '已停止', interrupted: '执行中断',
}
const resultLabels: Record<ResultState, { title: string; type: 'success' | 'info' | 'warning' | 'error' }> = {
  answered: { title: '已回答', type: 'success' },
  partial_restricted: { title: '部分参考资料受限', type: 'warning' },
  restricted: { title: '相关知识访问受限', type: 'warning' },
  no_evidence: { title: '参考资料不足', type: 'info' },
  indeterminate: { title: '部分信息待核实', type: 'info' },
  technical_error: { title: '问答发生技术故障', type: 'error' },
}
const coverageLabels = { complete: '完整', partial: '部分覆盖', none: '未覆盖' }
const pointLabels = { needs_input: '需要补充信息', no_evidence: '依据不足', restricted: '访问受限', uncertain: '待核实' }
const date = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit' })
const turnTime = new Intl.DateTimeFormat('en-GB', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
})
const turnTimes = computed(() => new Map(turns.value.map(turn => [turn.turn_id, {
  asked: formatTurnTime(turn.asked_at),
  answered: formatTurnTime(turn.answered_at),
}])))
const subscriptions = new Map<string, AbortController>()
const pendingDeltas = new Map<Turn, string>()
const paintInterval = 40
const maxPendingChars = 160
const historyPageSize = 20
let deltaFrame: number | undefined
let lastDeltaPaint = -Infinity
let selectionVersion = 0
let sourceVersion = 0
let unmounted = false
let listRequest: AbortController | undefined
let historyRequest: AbortController | undefined

const message = (error: unknown) => error instanceof Error ? error.message : '请求暂未完成'
const mayRetry = (turn: Turn) => ['failed', 'cancelled', 'interrupted'].includes(turn.status)
const hasVisibleAnswer = (turn: QueryTurn) => turn.status === 'completed' && !turn.access_revoked && !!turn.answer
const enc = encodeURIComponent

function formatTurnTime(value?: string | null) {
  if (!value || !/^\d{4}-\d{2}-\d{2}T(?:[01]\d|2[0-3]):\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/.test(value)) return ''
  const time = Date.parse(value)
  if (!Number.isFinite(time)) return ''
  const dayStart = new Date(value.slice(0, 10) + 'T00:00:00Z')
  if (dayStart.toISOString().slice(0, 10) !== value.slice(0, 10)) return ''
  const { year, month, day, hour, minute, second } = Object.fromEntries(
    turnTime.formatToParts(time).map(({ type, value }) => [type, value]),
  )
  return `${year.padStart(4, '0')}/${month}/${day} ${hour}:${minute}:${second}`
}

function cancelIdleFrame() {
  if (pendingDeltas.size || deltaFrame === undefined) return
  cancelAnimationFrame(deltaFrame)
  deltaFrame = undefined
}

function clearPreview(turn: Turn) {
  pendingDeltas.delete(turn)
  cancelIdleFrame()
  turn.delta = ''
}

function stop(turn: Turn) {
  subscriptions.get(turn.turn_id)?.abort()
  subscriptions.delete(turn.turn_id)
  clearPreview(turn)
}

function stopViewing() {
  selectionVersion++
  historyRequest?.abort()
  historyRequest = undefined
  historyCursor.value = null
  olderLoading.value = false
  olderError.value = ''
  for (const controller of subscriptions.values()) controller.abort()
  subscriptions.clear()
  pendingDeltas.clear()
  cancelIdleFrame()
  closeSource()
}

function closeSource() {
  sourceVersion++
  source.value = undefined
}

function hideRevoked(turn: Turn) {
  turn.access_revoked = true
  clearPreview(turn)
  turn.answer = null
  turn.citations = []
  turn.images = []
  turn.notice = null
  turn.result_state = null
  turn.response_kind = null
  turn.coverage = null
  turn.open_points = []
  turn.clarification = null
  turn.connection = undefined
  if (source.value?.turnId === turn.turn_id) closeSource()
}

function displayHistory(turn: QueryTurn): Turn {
  const visible = turn.status === 'completed' && !turn.access_revoked
  return {
    ...turn, answer: visible ? turn.answer : null, citations: visible ? turn.citations : [],
    answered_at: turn.status === 'completed' ? turn.answered_at : null,
    images: hasVisibleAnswer(turn) ? turn.images ?? [] : [],
    clarification: visible ? turn.clarification : null, open_points: visible ? turn.open_points : [],
    delta: '', phase: '',
  }
}

function applySnapshot(turn: Turn, snapshot: QuerySnapshot) {
  if (turn.task_id !== snapshot.task_id || turn.turn_id !== snapshot.turn_id) return false
  const changed = turn.attempt_id !== snapshot.attempt_id
  if (changed || !queryActive(snapshot.status)) {
    clearPreview(turn)
    turn.connection = undefined
  }
  turn.attempt_id = snapshot.attempt_id
  turn.status = snapshot.status
  turn.phase = snapshot.phase
  turn.access_revoked = snapshot.access_revoked
  turn.result_state = snapshot.result_state
  turn.notice = snapshot.notice
  const complete = snapshot.status === 'completed' && !snapshot.access_revoked
  turn.asked_at = snapshot.asked_at ?? turn.asked_at
  turn.answered_at = snapshot.status === 'completed' ? snapshot.answered_at ?? (changed ? null : turn.answered_at) : null
  turn.answer = complete ? snapshot.result.answer : null
  turn.citations = complete ? snapshot.result.citations : []
  turn.images = hasVisibleAnswer(turn) ? snapshot.result.images ?? [] : []
  turn.response_kind = snapshot.response_kind ?? null
  turn.coverage = complete ? snapshot.coverage : null
  turn.open_points = complete ? snapshot.open_points : []
  turn.clarification = complete ? snapshot.clarification : null
  if (snapshot.access_revoked) hideRevoked(turn)
  if ((changed || !hasVisibleAnswer(turn)) && source.value?.turnId === turn.turn_id) closeSource()
  return changed
}

function scrollAfterRender(force=false) {
  const panel = transcript.value
  if (!panel) return
  const top = panel.scrollTop
  if (!force && panel.scrollHeight - top - panel.clientHeight > 2) return
  const version = selectionVersion
  return () => {
    void nextTick(() => {
      if (version !== selectionVersion || panel !== transcript.value || (!force && panel.scrollTop < top - 1)) return
      panel.scrollTop = panel.scrollHeight
    })
  }
}

function paintDeltas(time: number) {
  deltaFrame = undefined
  if (time - lastDeltaPaint >= paintInterval) {
    lastDeltaPaint = time
    const scroll = scrollAfterRender()
    for (const [turn, text] of pendingDeltas) {
      if (turn.access_revoked || !queryActive(turn.status) || turn.connection !== 'live') {
        pendingDeltas.delete(turn)
        continue
      }
      // 逐步显示小片段，积压较多时在同一帧多显示一些。
      let end = Math.max(Math.ceil(text.length / 6), text.length - maxPendingChars)
      const tail = text.charCodeAt(end - 1)
      if (end < text.length && tail >= 0xd800 && tail <= 0xdbff) end++
      turn.delta += text.slice(0, end)
      if (end === text.length) pendingDeltas.delete(turn)
      else pendingDeltas.set(turn, text.slice(end))
    }
    scroll?.()
  }
  if (pendingDeltas.size) deltaFrame = requestAnimationFrame(paintDeltas)
}

function subscribe(turn: Turn, allowPreview = true) {
  stop(turn)
  if (unmounted || !auth.user || !queryActive(turn.status) || turn.access_revoked) return
  const controller = new AbortController()
  const key = turn.turn_id
  const attempt = turn.attempt_id
  const version = selectionVersion
  let showPreview = allowPreview
  subscriptions.set(key, controller)
  const current = () => !controller.signal.aborted && selectionVersion === version && turn.attempt_id === attempt
  void followQuery({ task_id: turn.task_id, turn_id: key, attempt_id: attempt, status: turn.status }, controller.signal, {
    state: state => {
      if (!current()) return
      turn.connection = state
      if (state !== 'live' && (turn.delta || pendingDeltas.has(turn))) {
        // 重连沿用事件游标，放弃已清除的部分预览，等待完整快照。
        showPreview = false
        clearPreview(turn)
      }
    },
    delta: value => {
      if (!current() || !showPreview || turn.access_revoked || !queryActive(turn.status) || !value) return
      turn.status = 'running'
      pendingDeltas.set(turn, (pendingDeltas.get(turn) ?? '') + value)
      deltaFrame ??= requestAnimationFrame(paintDeltas)
    },
    phase: phase => {
      if (!current()) return
      turn.status = 'running'
      turn.phase = phase
    },
    snapshot: snapshot => {
      if (!current()) return
      const scroll = snapshot.access_revoked ? undefined : scrollAfterRender()
      if (applySnapshot(turn, snapshot)) subscribe(turn)
      scroll?.()
    },
    gap: () => {
      if (!current()) return
      showPreview = false
      clearPreview(turn)
    },
    revoked: () => { if (current()) hideRevoked(turn) },
  }).finally(() => {
    if (subscriptions.get(key) !== controller) return
    subscriptions.delete(key)
    clearPreview(turn)
  })
}

function switchTo(id: string, keepDraft=false) {
  stopViewing()
  selectedId.value = id
  turns.value = []
  historyLoading.value = false
  historyError.value = ''
  sendError.value = ''
  if (!keepDraft) draft.value = pending.value?.conversationId === id ? pending.value.question : ''
}

function prependHistory(page: QueryTurn[]) {
  const byId = new Map(turns.value.map(turn => [turn.turn_id, turn]))
  const additions: Turn[] = []
  for (const item of page) {
    const existing = byId.get(item.turn_id)
    if (existing) {
      if (item.access_revoked && item.attempt_id === existing.attempt_id) {
        stop(existing)
        hideRevoked(existing)
      }
      continue
    }
    const turn = displayHistory(item)
    byId.set(turn.turn_id, turn)
    additions.push(turn)
  }
  if (!additions.length) return
  turns.value = [...additions, ...turns.value]
  for (const turn of turns.value.slice(0, additions.length)) subscribe(turn)
}

function openConversation(id: string) {
  if (unmounted || !auth.user) return
  switchTo(id)
  return loadHistory(id)
}

function loadEarlier() {
  if (historyCursor.value) return loadHistory(selectedId.value, historyCursor.value)
}

function onTranscriptScroll(event: Event) {
  if ((event.currentTarget as HTMLElement).scrollTop <= 8 && !olderError.value) void loadEarlier()
}

async function loadHistory(id: string, before?: string) {
  if (unmounted || !auth.user || historyRequest) return
  const controller = new AbortController()
  historyRequest = controller
  const current = () => historyRequest === controller && !controller.signal.aborted
  const loading = before ? olderLoading : historyLoading
  const error = before ? olderError : historyError
  loading.value = true
  error.value = ''
  try {
    const path = withQuery('/conversations/' + enc(id), { limit: historyPageSize, before })
    const page = await api<ConversationHistory>(path, { signal: controller.signal })
    if (!current()) return
    // 用同一条消息定位，避免把同时增长的流式回答算进上方插入高度。
    const panel = before ? transcript.value : undefined
    const anchor = panel?.querySelector('.query-turn')
    const anchorTop = anchor?.getBoundingClientRect().top
    const previousScrollTop = panel?.scrollTop
    prependHistory(page.turns)
    historyCursor.value = page.next_cursor === before ? null : page.next_cursor
    if (!before) scrollAfterRender(true)?.()
    else if (panel && anchor && anchorTop !== undefined) {
      await nextTick()
      if (current() && panel === transcript.value && anchor.isConnected && panel.scrollTop === previousScrollTop) {
        panel.scrollTop += anchor.getBoundingClientRect().top - anchorTop
      }
    }
  } catch (failure) {
    if (current()) error.value = message(failure)
  } finally {
    if (current()) {
      historyRequest = undefined
      loading.value = false
    }
  }
}

function stopConversationList() {
  listRequest?.abort()
  listRequest = undefined
  listCursor.value = null
  listLoading.value = false
  listError.value = ''
}

async function loadConversations(older = false) {
  const before = older ? listCursor.value ?? undefined : undefined
  if (unmounted || !auth.user || listRequest || (older && !before)) return
  const controller = new AbortController()
  listRequest = controller
  const current = () => listRequest === controller && !controller.signal.aborted
  listLoading.value = true
  listError.value = ''
  try {
    const path = withQuery('/conversations', { limit: historyPageSize, before })
    const page = await api<ConversationPage>(path, { signal: controller.signal })
    if (!current()) return
    const ids = new Set(conversations.value.map(item => item.conversation_id))
    for (const item of page.items) {
      if (ids.has(item.conversation_id)) continue
      ids.add(item.conversation_id)
      conversations.value.push(item)
    }
    listCursor.value = page.next_cursor === before ? null : page.next_cursor
    if (!older && !selectedId.value && !creating.value && conversations.value.length) {
      await openConversation(conversations.value[0].conversation_id)
    }
  } catch (error) {
    if (current()) listError.value = message(error)
  } finally {
    if (current()) {
      listRequest = undefined
      listLoading.value = false
    }
  }
}

async function createConversation(title='新会话', keepDraft=false) {
  creating.value = true
  try {
    const item = await api<Conversation>('/conversations', { method: 'POST', body: JSON.stringify({ title }) })
    conversations.value = [item, ...conversations.value.filter(conversation => conversation.conversation_id !== item.conversation_id)]
    switchTo(item.conversation_id, keepDraft)
    return item.conversation_id
  } finally {
    creating.value = false
  }
}

async function newConversation() {
  sendError.value = ''
  try {
    await createConversation()
    await nextTick()
    composer.value?.focus()
  } catch (error) {
    sendError.value = message(error)
  }
}

async function submitQuestion() {
  if (!canSend.value) return
  const question = draft.value.trim()
  sending.value = true
  sendError.value = ''
  try {
    const id = selectedId.value || await createConversation(Array.from(question.replace(/\s+/g, ' ')).slice(0, 48).join(''), true)
    const previous = pending.value
    const key = previous?.conversationId === id && previous.question === question ? previous.key : crypto.randomUUID()
    pending.value = { conversationId: id, question, key }
    const snapshot = await api<QuerySnapshot>('/conversations/' + enc(id) + '/turns', {
      method: 'POST', body: JSON.stringify({ question, idempotency_key: key }),
    })
    pending.value = undefined
    unavailable.value = false
    if (selectedId.value !== id) return
    const existing = turns.value.find(turn => turn.turn_id === snapshot.turn_id)
    if (!existing) {
      turns.value.push(displayHistory({ ...snapshot, question, answer: null, citations: [] }))
    }
    const turn = existing ?? turns.value[turns.value.length - 1]
    applySnapshot(turn, snapshot)
    subscribe(turn)
    if (draft.value.trim() === question) draft.value = ''
    scrollAfterRender(true)?.()
  } catch (error) {
    if (error instanceof ApiError && error.status === 503) unavailable.value = true
    if (error instanceof ApiError && error.status < 500) pending.value = undefined
    sendError.value = message(error)
  } finally {
    sending.value = false
  }
}

function enterToSend(event: KeyboardEvent) {
  if (event.isComposing) return
  event.preventDefault()
  void submitQuestion()
}

watch([draft, activeTurn], ([text, active], _, cleanup) => {
  suggestions.value = []
  const term = text.trim()
  if (active || term.length < 2 || term.length > 200) return
  const controller = new AbortController()
  const timer = setTimeout(() => {
    void api<{ items: { id: string; question: string }[] }>(withQuery('/faq/suggestions', { q: term }), { signal: controller.signal })
      .then(response => {
        if (!controller.signal.aborted) suggestions.value = response.items.filter(item => item.question !== term)
      }).catch(() => {})
  }, 300)
  cleanup(() => { clearTimeout(timer); controller.abort() })
})

function chooseSuggestion(question: string) {
  draft.value = question
  suggestions.value = []
  composer.value?.focus()
}

async function act(turn: Turn, action: 'cancel' | 'retry') {
  const id = turn.turn_id
  const attempt = turn.attempt_id
  const version = selectionVersion
  if (acting.value[id]) return
  acting.value[id] = true
  sendError.value = ''
  stop(turn)
  if (source.value?.turnId === id) closeSource()
  try {
    const snapshot = await api<QuerySnapshot>('/turns/' + enc(id) + '/' + action, {
      method: 'POST', body: action === 'retry' ? JSON.stringify({ attempt_id: attempt }) : undefined,
    })
    if (version !== selectionVersion) return
    if (action === 'retry') unavailable.value = false
    applySnapshot(turn, snapshot)
  } catch (error) {
    if (version !== selectionVersion) return
    if (error instanceof ApiError && error.status === 503) unavailable.value = true
    sendError.value = message(error)
    try {
      const snapshot = await queryTask(turn.task_id)
      if (version === selectionVersion) applySnapshot(turn, snapshot)
    } catch (snapshotError) {
      if (version === selectionVersion && snapshotError instanceof ApiError && [401,403,404].includes(snapshotError.status)) hideRevoked(turn)
    }
  } finally {
    delete acting.value[id]
    if (version === selectionVersion) subscribe(turn, turn.attempt_id !== attempt)
  }
}

async function openSource(turn: Turn, citation: Citation) {
  const request = ++sourceVersion
  source.value = { turnId: turn.turn_id }
  try {
    const value = await api<QuerySource>('/turns/' + enc(turn.turn_id) + '/sources/' + enc(citation.chunk_id))
    if (request === sourceVersion) source.value = { turnId: turn.turn_id, value }
  } catch (error) {
    if (request !== sourceVersion) return
    if (error instanceof ApiError && [401,403,404].includes(error.status)) hideRevoked(turn)
    source.value = { turnId: turn.turn_id, error: '此引用当前不可访问。' }
  }
}

async function handleImageDenied(turn: Turn, status: number) {
  if (status !== 404) { hideRevoked(turn); return }
  const version = selectionVersion
  const attempt = turn.attempt_id
  const current = () => selectionVersion === version && turn.attempt_id === attempt
  try {
    const snapshot = await queryTask(turn.task_id)
    if (!current()) return
    if (snapshot.access_revoked || snapshot.status !== 'completed' || !snapshot.result.answer || snapshot.attempt_id !== attempt) {
      if (applySnapshot(turn, snapshot)) subscribe(turn)
    }
  } catch (error) {
    if (current() && error instanceof ApiError && [401, 403, 404].includes(error.status)) hideRevoked(turn)
  }
}

function handleSourceImageDenied(status: number) {
  if (sourceTurn.value) void handleImageDenied(sourceTurn.value, status)
}

function stageText(turn: Turn) {
  if (acting.value[turn.turn_id]) return '正在更新任务状态…'
  if (turn.connection === 'connecting') return '正在连接问答任务…'
  if (turn.connection === 'reconnecting') return '连接已断开，正在重连…'
  if (turn.connection === 'snapshot') return '正在查询任务状态…'
  return progressLabels[turn.phase] ?? taskLabels[turn.status]
}

watch(() => auth.user?.id, () => {
  stopConversationList()
  conversations.value = []
  switchTo('')
}, { flush: 'sync' })
onMounted(() => loadConversations())
onUnmounted(() => {
  unmounted = true
  stopConversationList()
  stopViewing()
})
</script>

<template>
  <section class="query-page">
    <div class="page-heading"><div><h1>智能问答</h1><p>搜索你有权查阅的知识，并查看回答依据。</p></div></div>
    <div class="query-layout panel">
      <aside class="query-history" aria-label="历史会话">
        <div class="history-heading"><h2>会话</h2><el-button :icon="Plus" size="small" :loading="creating" :disabled="sending||listLoading" @click="newConversation">新会话</el-button></div>
        <p v-if="listLoading && !conversations.length" class="muted">正在读取会话…</p>
        <div v-else-if="listError && !listCursor" class="muted">{{ listError }} <el-button link :icon="Refresh" @click="loadConversations()">重新加载</el-button></div>
        <p v-else-if="!conversations.length && !listCursor" class="muted">暂无历史会话</p>
        <button v-for="item in conversations" :key="item.conversation_id" class="history-item"
          :aria-current="item.conversation_id===selectedId?'true':undefined" :disabled="sending||creating"
          @click="openConversation(item.conversation_id)">
          <span>{{ item.title }}</span><small>{{ date.format(new Date(item.created_at)) }}</small>
        </button>
        <div v-if="listCursor" class="history-pagination">
          <p v-if="listError" class="muted" role="status">{{ listError }}</p>
          <el-button link type="primary" :loading="listLoading" @click="loadConversations(true)">
            {{ listError ? '重试加载更多会话' : '加载更多会话' }}
          </el-button>
        </div>
      </aside>

      <div class="query-main">
        <h2 class="transcript-title">{{ selection?.title || '新会话' }}</h2>
        <div ref="transcript" class="transcript" aria-label="会话内容" @scroll.passive="onTranscriptScroll">
          <p v-if="historyLoading" class="muted">正在读取会话内容…</p>
          <div v-else-if="historyError">
            <el-alert :title="historyError" type="error" :closable="false" />
            <el-button text @click="openConversation(selectedId)">重新加载会话</el-button>
          </div>
          <div v-else-if="!turns.length" class="query-empty">
            <el-icon><ChatDotRound /></el-icon><h3>输入你的问题</h3>
          </div>
          <div v-if="!historyLoading && historyCursor" class="history-pagination">
            <p v-if="olderError" class="muted" role="status">{{ olderError }}</p>
            <el-button link type="primary" :loading="olderLoading" @click="loadEarlier">
              {{ olderError ? '重试加载更早消息' : '加载更早消息' }}
            </el-button>
          </div>
          <article v-for="turn in turns" :key="turn.turn_id" class="query-turn">
            <div class="question-wrap"><div class="question-text">{{ turn.question }}</div></div>
            <time v-if="turnTimes.get(turn.turn_id)?.asked" class="turn-time question-time" :datetime="turn.asked_at ?? undefined">
              提问于 {{ turnTimes.get(turn.turn_id)?.asked }}
            </time>
            <div class="answer-wrap">
              <el-alert v-if="turn.access_revoked" title="回答当前不可访问" description="关联的知识已失效或访问权限已变更。" type="warning" :closable="false" />
              <template v-else>
                <p v-if="queryActive(turn.status)" class="muted live-state" role="status">{{ stageText(turn) }}</p>
                <p v-else-if="turn.status==='cancelled'||turn.status==='interrupted'" class="muted" role="status">{{ taskLabels[turn.status] }}</p>
                <el-alert v-else-if="turn.status==='completed'&&turn.response_kind==='clarification'&&turn.clarification"
                  title="请补充信息" :description="turn.clarification" type="info" :closable="false" class="result-notice" />
                <el-alert v-else-if="turn.result_state && turn.result_state!=='answered'"
                  :title="resultLabels[turn.result_state].title" :description="turn.notice || undefined"
                  :type="resultLabels[turn.result_state].type" :closable="false" class="result-notice" />
                <p v-else-if="turn.status==='failed'" class="muted">{{ turn.notice || taskLabels.failed }}</p>
                <p v-else-if="turn.result_state==='answered'" class="muted">{{ resultLabels.answered.title }}</p>
                <ChatMarkdown v-if="turn.status==='completed' && turn.answer" :text="turn.answer" />
                <ChatMarkdown v-else-if="queryActive(turn.status) && turn.connection==='live' && turn.delta" :text="turn.delta" />
                <QueryImages v-if="hasVisibleAnswer(turn)&&turn.images?.length" :key="turn.attempt_id"
                  :images="turn.images" label="关联图片" @access-denied="handleImageDenied(turn, $event)" />
                <p v-if="turn.status==='completed'&&turn.coverage" class="muted">回答覆盖度 · {{coverageLabels[turn.coverage]}}</p>
                <section v-if="turn.status==='completed'&&turn.open_points?.length" class="open-points">
                  <h3>未解决事项</h3>
                  <ul><li v-for="(point,index) in turn.open_points" :key="index">{{point.text}} <small>· {{pointLabels[point.reason]}}</small></li></ul>
                </section>
                <el-button v-if="turn.status==='completed'&&turn.response_kind==='clarification'&&turn.clarification"
                  size="small" @click="composer?.focus()">补充信息</el-button>
                <div v-if="turn.status==='completed' && turn.citations.length" class="citations">
                  <h3>参考来源</h3>
                  <button v-for="citation in turn.citations" :key="citation.citation_id+':'+citation.chunk_id" class="citation"
                    @click="openSource(turn,citation)">
                    <span>[{{ citation.citation_id }}] {{ citation.file_title }}</span>
                    <small v-if="citation.title_path.length">{{ citation.title_path.join(' / ') }}</small>
                  </button>
                </div>
                <el-button v-if="queryActive(turn.status)" size="small" :loading="acting[turn.turn_id]" @click="act(turn,'cancel')">停止生成</el-button>
                <el-button v-else-if="mayRetry(turn)" size="small" :loading="acting[turn.turn_id]" @click="act(turn,'retry')">重试此问题</el-button>
              </template>
            </div>
            <time v-if="turnTimes.get(turn.turn_id)?.answered" class="turn-time" :datetime="turn.answered_at ?? undefined">
              回答于 {{ turnTimes.get(turn.turn_id)?.answered }}
            </time>
          </article>
        </div>

        <div class="composer">
          <el-alert v-if="unavailable" title="问答生成暂不可用" :description="sendError || '可以继续查阅已有会话。'" type="warning" :closable="false" />
          <el-alert v-else-if="sendError" :title="sendError" type="error" :closable="false" />
          <el-input ref="composer" v-model="draft" type="textarea" :autosize="{minRows:2,maxRows:5}" maxlength="8000"
            aria-label="输入问题" placeholder="输入问题，Shift + Enter 换行" :disabled="historyLoading||sending||creating"
            @keydown.enter.exact="enterToSend" />
          <div v-if="suggestions.length" class="query-suggestions" aria-label="联想问题">
            <button v-for="item in suggestions" :key="item.id" type="button" :disabled="sending||creating"
              @click="chooseSuggestion(item.question)">{{item.question}}</button>
          </div>
          <div class="composer-actions">
            <p v-if="pending?.conversationId===selectedId && !unavailable && !sending" class="muted">发送结果待核对，再次发送原问题会沿用同一提交编号。</p>
            <p v-else-if="activeTurn" class="muted">当前会话有一个问题正在处理。</p>
            <el-button type="primary" :icon="Promotion" :disabled="!canSend" :loading="sending" @click="submitQuestion">发送</el-button>
          </div>
        </div>
      </div>
    </div>
    <el-dialog :model-value="!!source" title="参考来源" width="min(720px, 94vw)" @close="closeSource">
      <el-alert v-if="source?.error" :title="source.error" type="warning" :closable="false" />
      <template v-else-if="source?.value">
        <h3>{{ source.value.file_title }}</h3>
        <p v-if="source.value.title_path.length" class="muted">{{ source.value.title_path.join(' / ') }}</p>
        <p v-if="source.value.edited" class="muted">此段来自维护后的知识修订。</p>
        <pre class="source-content">{{ source.value.content }}</pre>
        <QueryImages v-if="sourceTurn&&hasVisibleAnswer(sourceTurn)&&source.value.images?.length"
          :images="source.value.images" label="本切片的图片" @access-denied="handleSourceImageDenied" />
      </template>
      <p v-else class="muted">正在核对并读取来源…</p>
    </el-dialog>
  </section>
</template>

<style scoped>
.query-layout{display:grid;grid-template-columns:minmax(170px,230px) minmax(0,1fr);min-height:560px}
.query-history{border-right:1px solid #e4eaf2;background:#f8faff;padding:14px;max-height:73vh;overflow:auto}
.history-heading{display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:12px}
.history-item{border:0;background:transparent;color:#253a55;display:flex;align-items:center;justify-content:space-between;gap:8px;width:100%;text-align:left;font-size:16px;border-radius:8px;padding:10px;cursor:pointer}
.history-item[aria-current],.history-item:hover{background:#e8f0ff;color:#1c50aa}
.history-item span{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.history-item small{color:#596d8b;flex:none}
.history-pagination{display:grid;justify-items:center;gap:4px;padding:8px 0;text-align:center;overflow-anchor:none}
.query-main{display:flex;flex-direction:column;min-width:0}
.transcript-title{padding:14px 20px;border-bottom:1px solid #e8edf5;overflow-wrap:anywhere}
.transcript{height:clamp(300px,50vh,660px);padding:18px 20px;overflow:auto}
.query-empty{height:100%;display:grid;justify-content:center;align-content:center;justify-items:center;gap:12px;color:#596d8b}
.query-empty .el-icon{font-size:28px}
.query-turn{margin-bottom:20px}
.question-wrap{display:flex;justify-content:flex-end}
.question-text{max-width:85%;background:#edf3ff;border-radius:12px 12px 4px 12px;padding:9px 13px;white-space:pre-wrap;overflow-wrap:anywhere}
.turn-time{display:block;margin-top:5px;color:#596d8b;font-size:14px;line-height:1.5;font-variant-numeric:tabular-nums}
.question-time{text-align:right}
.answer-wrap{min-width:0;background:#f7f9fd;border:1px solid #e8edf6;border-radius:12px;padding:12px;margin-top:10px}
.answer-wrap > .el-button{margin-top:8px}
.result-notice,.live-state{margin-bottom:8px}
.citations{margin-top:10px;border-top:1px solid #e7edf7;padding-top:10px;display:grid;gap:6px;justify-items:start}
.citations h3{font-size:16px}
.open-points h3{font-size:16px;margin-top:8px}.open-points ul{margin:4px 0;padding-left:22px}.open-points small{color:#596d8b}
.citation{display:block;background:#fff;border:1px solid #dbe5f4;border-radius:7px;color:#24559c;padding:7px 10px;text-align:left;cursor:pointer;overflow-wrap:anywhere;max-width:100%}
.citation small{display:block;color:#596d8b}
.composer{padding:14px 20px;border-top:1px solid #e4eaf2;display:grid;gap:8px}
.composer-actions{display:flex;justify-content:space-between;align-items:center;gap:8px}
.composer-actions .el-button{margin-left:auto;flex:none}
.query-suggestions{display:flex;flex-wrap:wrap;gap:6px}
.query-suggestions button{background:#edf3ff;border:1px solid #dbe5f4;border-radius:7px;color:#24559c;padding:5px 8px;text-align:left;cursor:pointer;overflow-wrap:anywhere}
.source-content{max-height:56vh;overflow:auto;background:#f4f7fc;padding:12px;border-radius:8px;white-space:pre-wrap;overflow-wrap:anywhere}
@media(max-width:760px){.query-layout{grid-template-columns:minmax(0,1fr)}.query-history{max-height:180px;border-right:0;border-bottom:1px solid #e4eaf2}.transcript,.composer{padding-left:12px;padding-right:12px}}
</style>
