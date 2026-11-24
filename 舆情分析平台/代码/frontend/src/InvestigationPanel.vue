<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

const props = defineProps({
  api: { type: Function, required: true },
  eventId: { type: String, required: true },
  runId: { type: String, required: true },
  topicId: { type: String, required: true },
  baseRun: Object,
  role: { type: String, required: true },
  settings: Object,
  selectedReportId: String,
})
const emit = defineEmits(['adopted', 'choose-report'])

const examples = {
  dispute: '当前主要争议是什么？',
  check: '现有材料能否支持产品存在安全问题？',
  response: '根据当前证据拟定回应与下一步行动。',
}
const scenarios = { dispute: '争议梳理', check: '材料核对', response: '回应建议' }
const statuses = { queued: '排队中', running: '执行中', succeeded: '执行完成', failed: '执行失败' }
const availability = { unavailable: '无可用结果', complete: '已形成结果', limited: '结果有限' }
const roles = { analyst: '争议分析 Agent', verifier: '材料核对 Agent', responder: '回应建议 Agent' }
const modes = { mock: '固定回放', live: '真实模型' }
const tools = {
  read_metrics: '读取代码指标', read_analysis: '读取分析材料', find_evidence: '查找证据',
  read_sources: '读取冻结原文', read_duplicates: '核对去重关系', read_actions: '读取人工记录',
}
const kinds = { propagation: '传播态势', focus: '争议焦点', assessment: '材料判断', response: '回应建议', action: '下一步行动' }
const natures = { source_statement: '来源陈述', assessment: '判断', suggestion: '建议' }
const budgetFields = { requests: '模型请求（次）', input_tokens: '输入 token', output_tokens: '输出 token' }
const canCreate = computed(() => ['analyst', 'pr'].includes(props.role))
const allowedScenarios = computed(() => props.role === 'pr' ? Object.keys(scenarios) : ['dispute', 'check'])
const scenario = ref('dispute')
const question = ref('')
const agentMode = ref('mock')
const recent = ref([])
const selected = ref(null)
const selectedId = ref('')
const listLoading = ref(false)
const detailLoading = ref(false)
const action = ref('')
const errors = ref({ list: '', detail: '', base: '', action: '' })
const confirmRetry = ref(false)
const pendingCreate = ref(null)
const frozenSource = ref(null)
const sourceTrigger = ref(null)
const sourceClose = ref(null)
const otherBaseRun = ref(null)
const base = computed(() => props.baseRun?.id === props.runId ? props.baseRun : otherBaseRun.value)
const model = computed(() => selected.value?.agent_models?.join('、') || selected.value?.agent_model || '未记录')
const currentRole = computed(() => {
  const last = selected.value?.steps?.at(-1)
  return roles[last?.kind === 'handoff' ? last.details.to : last?.role]
})
const finalResult = computed(() => selected.value?.status === 'succeeded' ? selected.value.result : null)
const reportEligible = computed(() => selected.value?.can_use_in_report && selected.value.run_id === props.runId)
const preflight = computed(() => {
  const s = props.settings
  return s ? {
    requests: Math.min(10, s.max_calls), input_tokens: Math.min(80000, s.max_input_tokens),
    output_tokens: Math.min(20000, s.max_output_tokens),
  } : null
})
const canSubmit = computed(() => canCreate.value && !action.value && !listLoading.value &&
  (pendingCreate.value || (base.value?.id === props.runId && allowedScenarios.value.includes(scenario.value) &&
    question.value.trim() && question.value.length <= 1000)))

const time = value => value ? new Date(value).toLocaleString('zh-CN', { hour12: false, timeZone: 'Asia/Shanghai' }) : '—'
const isActive = status => status === 'queued' || status === 'running'
const formatMetric = value => value == null ? '无法计算' : String(value)
const sourceLabel = source => source.external_id && source.external_id !== source.id ? `${source.id} · ${source.external_id}` : source.id
const failureText = e => e.status ? e.message : '连接中断或响应未收到'
const route = id => '/investigations/' + id
const listRoute = '/events/' + props.eventId + '/investigations'
const lifetime = new AbortController()
let detailRequest
let pollTimer
let generation = 0
const alive = () => !lifetime.signal.aborted

function keepRecent(item) {
  const index = recent.value.findIndex(row => row.id === item.id)
  if (index === -1) recent.value = [item, ...recent.value].slice(0, 20)
  else recent.value[index] = { ...recent.value[index], ...item }
}

function stopPolling() {
  clearTimeout(pollTimer)
  detailRequest?.abort()
  return ++generation
}

async function readSelected(id, ticket) {
  detailRequest = new AbortController()
  const current = () => alive() && ticket === generation && selectedId.value === id
  detailLoading.value = true
  try {
    const item = await props.api(route(id), 'GET', undefined, { signal: detailRequest.signal })
    if (!current() || item.id !== id || item.event_id !== props.eventId) return
    selected.value = item
    keepRecent({ id, status: item.status, availability: item.availability, scenario: item.scenario,
      question: item.question, created_at: item.created_at, run_id: item.run_id })
    errors.value.detail = ''
  } catch (e) {
    if (current()) errors.value.detail = `暂时无法读取研判状态（${failureText(e)}）。页面保留上次收到的状态。`
  } finally {
    if (current()) {
      detailLoading.value = false
      if (isActive(selected.value?.status ?? recent.value.find(row => row.id === id)?.status)) {
        pollTimer = setTimeout(() => readSelected(id, ticket), 2000)
      }
    }
  }
}

function openTask(id) {
  const ticket = stopPolling()
  selectedId.value = id
  selected.value = id === selected.value?.id ? selected.value : null
  frozenSource.value = null
  confirmRetry.value = false
  errors.value.detail = ''
  errors.value.action = ''
  if (id) return readSelected(id, ticket)
}

async function loadRecent() {
  listLoading.value = true
  errors.value.list = ''
  try {
    const rows = await props.api(listRoute, 'GET', undefined, { signal: lifetime.signal })
    if (!alive()) return
    recent.value = rows
    if (!selectedId.value && rows.length) openTask(rows[0].id)
  } catch (e) {
    if (alive()) errors.value.list = `无法读取近期研判（${failureText(e)}），请重试。`
  } finally {
    if (alive()) listLoading.value = false
  }
}

watch(() => [props.runId, props.baseRun], async ([runId, supplied], _, onCleanup) => {
  otherBaseRun.value = null
  errors.value.base = ''
  if (supplied?.id === runId) return
  const control = new AbortController()
  onCleanup(() => control.abort())
  try {
    const query = new URLSearchParams({ topic_id: props.topicId, run_id: runId })
    const item = await props.api('/dashboard?' + query, 'GET', undefined, { signal: control.signal })
    if (!control.signal.aborted && item.id === runId) otherBaseRun.value = item
  } catch (e) {
    if (!control.signal.aborted) errors.value.base = `无法读取绑定的基础分析（${failureText(e)}）。`
  }
}, { immediate: true })
onMounted(loadRecent)
onBeforeUnmount(() => {
  lifetime.abort()
  stopPolling()
})

function fillExample(id) {
  scenario.value = id
  question.value = examples[id]
}

async function create() {
  if (!canSubmit.value) return
  const payload = pendingCreate.value || {
    run_id: props.runId, scenario: scenario.value, question: question.value,
    agent_mode: agentMode.value, request_key: crypto.randomUUID(),
  }
  pendingCreate.value = payload
  action.value = 'create'
  errors.value.action = ''
  try {
    const response = await props.api(listRoute, 'POST', payload)
    if (!alive()) return
    pendingCreate.value = null
    keepRecent({ id: response.investigation_id, status: response.status, run_id: payload.run_id,
      question: payload.question, scenario: payload.scenario })
    await openTask(response.investigation_id)
  } catch (e) {
    if (!alive()) return
    if (e.status >= 400 && e.status < 500) {
      pendingCreate.value = null
      errors.value.action = e.message
    } else {
      errors.value.action = '提交结果暂未确认。重试提交会沿用原运行和请求标识，以免重复创建。'
    }
  } finally {
    if (alive()) action.value = ''
  }
}

async function retry() {
  const item = selected.value
  if (!item?.can_retry || action.value) return
  confirmRetry.value = false
  action.value = 'retry'
  errors.value.action = ''
  try {
    const response = await props.api('/jobs/' + item.job_id + '/retry', 'POST', {})
    if (!alive()) return
    selected.value = null
    keepRecent({ id: item.id, status: response.status })
    await openTask(item.id)
  } catch (e) {
    if (alive()) errors.value.action = e.status ? e.message : '重试状态暂未确认。请先读取任务状态。'
  } finally {
    if (alive()) action.value = ''
  }
}

async function adopt() {
  const item = selected.value
  if (!item?.can_adopt_draft || action.value) return
  action.value = 'adopt'
  errors.value.action = ''
  try {
    const response = await props.api(route(item.id) + '/adopt-draft', 'POST', {})
    if (alive()) {
      selected.value = { ...item, adopted_draft_id: response.draft_id }
      emit('adopted', { ...response, event_id: item.event_id })
    }
  } catch (e) {
    if (alive()) errors.value.action = `无法打开采纳的草稿（${failureText(e)}）。`
  } finally {
    if (alive()) action.value = ''
  }
}

function chooseReport() {
  if (!reportEligible.value) return
  const { id, event_id, run_id, question } = selected.value
  emit('choose-report', props.selectedReportId === id ? null : { id, event_id, run_id, question })
}

async function openSource(id, event, quote) {
  const source = selected.value?.source_evidence.find(row => row.id === id)
  if (!source) return
  sourceTrigger.value = event.currentTarget
  frozenSource.value = { ...source, quote }
  await nextTick()
  sourceClose.value?.focus()
}

function closeSource() {
  frozenSource.value = null
  sourceTrigger.value?.focus()
}
</script>

<template>
  <section class="panel agent-panel" aria-label="Agent 研判">
    <div class="panel-heading">
      <h2>Agent 研判</h2>
      <span v-if="!canCreate" class="pill">管理员仅查看</span>
    </div>
    <div class="agent-base">
      <span>基础分析 <strong>{{ runId }}</strong></span>
      <span v-if="base">{{ base.llm_mode }} / {{ base.embedding_mode }}</span>
      <span v-if="base">{{ time(base.start) }} 至 {{ time(base.end) }}（北京时间）</span>
      <span v-if="base">截至 {{ time(base.as_of) }}</span>
    </div>
    <p v-if="errors.base" class="notice danger" role="alert">{{ errors.base }} 请重新打开当前事件。</p>
    <div class="agent-workspace">
      <form v-if="canCreate" class="agent-form" @submit.prevent="create">
        <div class="agent-form-options">
          <label>研判场景<select v-model="scenario" :disabled="!!pendingCreate">
            <option v-for="id in allowedScenarios" :key="id" :value="id">{{ scenarios[id] }}</option>
          </select></label>
          <label>Agent 模式<select v-model="agentMode" :disabled="!!pendingCreate">
            <option value="mock">mock · 固定回放</option>
            <option value="live">live · 真实模型</option>
          </select></label>
        </div>
        <label>研判问题<textarea v-model="question" maxlength="1000" rows="2" :disabled="!!pendingCreate"></textarea></label>
        <div v-if="agentMode === 'mock'" class="agent-form-note">
          <p>固定回放使用 2026-11-20 09:00–11:00 的完整 14 条演示样本及基础 mock / fixture 分析。请选择对应的精确问题。模型请求为 0，执行步骤仍使用任务额度。</p>
          <div class="agent-examples">
            <button v-for="id in Object.keys(examples)" :key="id" type="button"
              :disabled="!!pendingCreate || !allowedScenarios.includes(id)" @click="fillExample(id)">{{ examples[id] }}</button>
          </div>
        </div>
        <div v-else class="agent-form-note">
          <p>提交后，所有 Agent、格式修正、内容修订和同任务重试均使用同一份额度。</p>
          <p v-if="preflight">按当前配置最多 {{ preflight.requests }} 次请求，输入 {{ preflight.input_tokens }} / 输出 {{ preflight.output_tokens }} token。创建时由服务端冻结额度。</p>
        </div>
        <div class="actions wrap agent-submit">
          <button class="primary" :disabled="!canSubmit">{{ pendingCreate && !action ? '重试提交' : '提交研判' }}</button>
          <small>{{ question.length }} / 1000</small>
        </div>
      </form>
      <div class="agent-history">
        <label>最近研判<select :value="selectedId" :disabled="!!action || listLoading || !recent.length" @change="openTask($event.target.value)">
          <option v-if="!recent.length" value="">{{ listLoading ? '正在读取' : '暂无任务' }}</option>
          <option v-for="item in recent" :key="item.id" :value="item.id">{{ scenarios[item.scenario] }} · {{ statuses[item.status] }} · {{ item.question }} · {{ time(item.created_at) }}</option>
        </select></label>
        <button v-if="errors.list" type="button" @click="loadRecent">重新读取列表</button>
        <p v-if="errors.list" class="notice danger" role="alert">{{ errors.list }}</p>
        <p v-if="selectedId && !selected && !errors.detail" class="muted">正在读取研判详情…</p>
        <p v-if="selected && selected.run_id !== runId" class="small-warning">此任务引用较早的基础分析 {{ selected.run_id }}。</p>
      </div>
    </div>
    <p v-if="errors.action" class="notice danger" role="alert">{{ errors.action }}</p>
    <div v-if="errors.detail" class="notice danger" role="alert">
      {{ errors.detail }}<button type="button" :disabled="detailLoading || !!action" @click="openTask(selectedId)">立即读取</button>
    </div>
    <div v-if="selected" class="agent-task">
      <div class="agent-task-heading">
        <div><h3>{{ selected.question }}</h3><p class="fine">{{ scenarios[selected.scenario] }} · {{ selected.id }}</p></div>
        <div class="agent-tags" aria-live="polite">
          <span class="pill">任务状态 · {{ statuses[selected.status] }}</span>
          <span class="pill">结果可用性 · {{ availability[selected.availability] }}</span>
        </div>
      </div>
      <div class="agent-base">
        <span>冻结基础 {{ selected.run_id }} · {{ selected.base_llm_mode }} / {{ selected.embedding_mode }}</span>
        <span>{{ time(selected.scope.start) }} 至 {{ time(selected.scope.end) }}（北京时间）</span>
        <span>数据截至 {{ time(selected.scope.as_of) }} · 冻结于 {{ time(selected.frozen_at) }}</span>
      </div>
      <div class="agent-base">
        <span>Agent {{ selected.agent_mode }} · {{ modes[selected.agent_mode] }}</span>
        <span>实际模型 {{ model }}</span>
        <span v-if="currentRole">{{ isActive(selected.status) ? '当前记录角色' : '最后记录角色' }} {{ currentRole }}</span>
      </div>
      <div v-if="selected.stop_reason || selected.budget.stop_reason" class="small-warning">
        停止原因 · {{ (selected.stop_reason || selected.budget.stop_reason).message }}
        <code>{{ (selected.stop_reason || selected.budget.stop_reason).code }}</code>
      </div>
      <div v-if="finalResult" class="agent-result">
        <div v-if="reportEligible || selected.can_adopt_draft" class="actions wrap agent-result-actions">
          <button v-if="reportEligible" type="button" :aria-pressed="selectedReportId === selected.id" @click="chooseReport">
            {{ selectedReportId === selected.id ? '取消在报告中采用' : '在专项报告中采用' }}
          </button>
          <button v-if="selected.can_adopt_draft" type="button" :disabled="!!action" @click="adopt">
            {{ selected.adopted_draft_id ? '打开已采纳草稿' : '保存为回应草稿' }}
          </button>
        </div>
        <h3>研判结果</h3>
        <article v-for="(section, index) in finalResult.answer_sections" :key="index" class="agent-answer">
          <h4>{{ kinds[section.kind] }} <span class="pill">{{ natures[section.nature] }}</span></h4>
          <p>{{ section.text }}</p>
          <button v-for="(ref, refIndex) in section.evidence_refs" :key="refIndex" type="button" class="source-link"
            @click="openSource(ref.source_id, $event, ref.quote)">原文 {{ ref.source_id }}</button>
          <dl v-if="section.metric_refs.length" class="agent-metrics">
            <template v-for="ref in section.metric_refs" :key="ref.metric_ref">
              <dt>{{ ref.metric_ref }}</dt><dd>{{ formatMetric(selected.metric_values[ref.metric_ref]) }}</dd>
            </template>
          </dl>
        </article>
        <div v-if="finalResult.evidence_refs.length" class="agent-evidence">
          <b>结果引用</b>
          <button v-for="(ref, index) in finalResult.evidence_refs" :key="index" type="button" class="source-link"
            @click="openSource(ref.source_id, $event, ref.quote)">原文 {{ ref.source_id }}</button>
        </div>
        <div v-if="finalResult.metric_refs.length" class="agent-evidence">
          <b>结果引用的代码指标</b>
          <dl class="agent-metrics">
            <template v-for="ref in finalResult.metric_refs" :key="ref.metric_ref">
              <dt>{{ ref.metric_ref }}</dt><dd>{{ formatMetric(selected.metric_values[ref.metric_ref]) }}</dd>
            </template>
          </dl>
        </div>
        <div v-if="finalResult.unknowns.length || finalResult.limitations.length || finalResult.stop_reason" class="agent-boundaries">
          <div v-if="finalResult.unknowns.length"><h4>待核实</h4><ul><li v-for="(item, index) in finalResult.unknowns" :key="index">{{ item }}</li></ul></div>
          <div v-if="finalResult.limitations.length"><h4>研判限制</h4><ul><li v-for="(item, index) in finalResult.limitations" :key="index">{{ item }}</li></ul></div>
          <p v-if="finalResult.stop_reason">结果说明 · {{ finalResult.stop_reason }}</p>
        </div>
      </div>
      <div v-if="selected.can_retry" class="agent-retry">
        <button v-if="!confirmRetry" type="button" :disabled="!!action" @click="confirmRetry = true">重试同一任务</button>
        <template v-else>
          <p>重试继续使用原冻结依据、剩余额度和累计用量。真实模式的新增请求会计入同一份额度。</p>
          <div class="actions wrap"><button type="button" @click="retry">确认重试</button><button type="button" @click="confirmRetry = false">取消</button></div>
        </template>
      </div>
      <details class="agent-disclosure">
        <summary>执行记录 · {{ selected.steps.length }} 条步骤 · {{ selected.handoffs.length }} 次交接</summary>
        <ol v-if="selected.steps.length" class="agent-steps">
          <li v-for="step in selected.steps" :key="step.sequence">
            <b>{{ roles[step.role] || '任务调度' }}</b>
            <span>{{ tools[step.details.name] || step.summary }}</span>
            <span v-if="step.kind === 'tool'"> · {{ step.details.total }} 项{{ step.details.truncated ? '（部分返回）' : '' }}</span>
            <span v-if="step.kind === 'tool_failed'"> · {{ step.details.code }}</span>
            <span v-if="step.kind === 'review'"> · {{ {pass:'通过', revise:'退回修订', reject:'未通过'}[step.details.verdict] }}</span>
            <span v-if="step.kind === 'stop'"> · {{ step.details.summary }}</span>
            <small v-if="step.attempt > 1">第 {{ step.attempt }} 次尝试</small>
          </li>
        </ol>
        <article v-for="{ packet } in selected.handoffs" :key="packet.handoff_id" class="agent-handoff">
          <b>{{ roles[packet.from] }} → {{ roles[packet.to] }}</b>
          <p>{{ packet.task }}</p>
          <small>{{ packet.finding_ids.length }} 项材料 · {{ packet.metric_refs.length }} 项代码指标</small>
          <button v-for="id in packet.source_ids" :key="id" type="button" class="source-link" @click="openSource(id, $event)">原文 {{ id }}</button>
        </article>
      </details>
      <details v-if="selected.source_evidence.length" class="agent-disclosure">
        <summary>冻结来源 · {{ selected.source_evidence.length }} 条</summary>
        <button v-for="source in selected.source_evidence" :key="source.id" type="button" class="source-link"
          @click="openSource(source.id, $event)">原文 {{ sourceLabel(source) }}</button>
      </details>
      <details class="agent-disclosure agent-budget" open>
        <summary>任务共享额度</summary>
        <p v-if="selected.budget.usage_known === false" class="small-warning">已用额度含用量未知的预留。</p>
        <table>
          <thead><tr><th scope="col">项目</th><th scope="col">上限</th><th scope="col">已用</th><th scope="col">剩余</th></tr></thead>
          <tbody><tr v-for="(label, field) in budgetFields" :key="field">
            <th scope="row">{{ label }}</th><td>{{ selected.budget.limits[field] }}</td>
            <td>{{ selected.budget.used[field] }}</td><td>{{ selected.budget.remaining[field] }}</td>
          </tr></tbody>
        </table>
      </details>
    </div>
    <div v-if="frozenSource" class="modal-backdrop" @click.self="closeSource" @keydown.esc="closeSource" @keydown.tab.prevent>
      <article class="evidence-modal agent-frozen-source" role="dialog" aria-modal="true" aria-label="冻结来源原文">
        <div class="panel-heading"><h2>冻结来源 {{ sourceLabel(frozenSource) }}</h2><button ref="sourceClose" @click="closeSource">关闭</button></div>
        <div class="evidence-meta"><span class="pill">{{ frozenSource.content_type }}</span><span>{{ time(frozenSource.published_at) }}</span><span>{{ frozenSource.source_type }}</span></div>
        <p class="fine">模拟信源 · 冻结时的只读依据</p>
        <blockquote>{{ frozenSource.raw_text }}</blockquote>
        <dl>
          <template v-if="frozenSource.quote"><dt>段落引用</dt><dd>{{ frozenSource.quote }}</dd></template>
          <dt>SHA-256</dt><dd><code>{{ frozenSource.raw_hash }}</code></dd>
          <dt>去重代表</dt><dd>{{ frozenSource.canonical_id || '—' }}</dd>
        </dl>
      </article>
    </div>
  </section>
</template>
