<script setup lang="ts">
import { onMounted, onUnmounted, ref, watch } from 'vue'
import { api } from '../api'
import { formatTime, operationError, pageSize, withQuery } from '../operationsUi'
import type { Page } from '../operationsUi'

type AuditTurn = { turn_id: string; conversation_id: string; user_id: string; username: string; created_at: string; question: string
  status: string; result_state: string | null; recalled_unit_ids: string[]; allowed_unit_ids: string[]; blocked_unit_ids: string[]
  usage: unknown; duration_ms: number | null }
type AuditEvent = { id: string; actor_id: string; event_type: string; object_id: string | null; created_at: string; details: unknown }
const tab = ref<'turns' | 'events'>('turns')
const turns = ref<AuditTurn[]>([])
const events = ref<AuditEvent[]>([])
const selectedTurn = ref<AuditTurn | null>(null)
const selectedEvent = ref<AuditEvent | null>(null)
const userId = ref('')
const eventType = ref('')
const range = ref<[string, string] | null>(null)
const page = ref(1)
const total = ref(0)
const error = ref('')
const loading = ref(false)
let request: AbortController | undefined
const stateLabels: Record<string, string> = {
  queued: '排队中', running: '进行中', completed: '已完成', failed: '失败', interrupted: '已中断', cancelled: '已取消',
  answered: '已回答', partial_restricted: '部分受限', restricted: '仅受限', no_evidence: '无依据',
  indeterminate: '待核实', technical_error: '技术故障',
}
const status = (value: string | null) => value ? stateLabels[value] || value : '—'
const json = (value: unknown) => JSON.stringify(value, (key, item) =>
  /^(?:api[_-]?key|password|secret|credential|authorization|access[_-]?token|refresh[_-]?token)$/i.test(key) ? '已隐藏' : item, 2)

async function load(nextPage=page.value) {
  request?.abort()
  const controller = new AbortController()
  request = controller
  const active = tab.value
  page.value = nextPage
  error.value = ''
  loading.value = true
  const paging = { offset: (nextPage - 1) * pageSize, limit: pageSize }
  try {
    if (active === 'turns') {
      const response = await api<Page<AuditTurn>>(withQuery('/operations/audit/turns', {
        ...paging, user_id: userId.value.trim(), start: range.value?.[0], end: range.value?.[1],
      }), { signal: controller.signal })
      if (!controller.signal.aborted) { turns.value = response.items; total.value = response.total }
    } else {
      const response = await api<Page<AuditEvent>>(withQuery('/operations/audit/events', {
        ...paging, event_type: eventType.value.trim(),
      }), { signal: controller.signal })
      if (!controller.signal.aborted) { events.value = response.items; total.value = response.total }
    }
  } catch (reason) {
    if (!controller.signal.aborted) { error.value = operationError(reason, true); total.value = 0 }
  } finally {
    if (!controller.signal.aborted) loading.value = false
  }
}

watch(tab, () => { total.value = 0; void load(1) })
onMounted(() => void load(1))
onUnmounted(() => request?.abort())
</script>

<template>
  <section class="page-heading"><div><h1>运营审计</h1></div></section>
  <section class="panel audit-panel">
    <el-tabs v-model="tab" aria-label="审计类型">
      <el-tab-pane name="turns" label="问答审计" /><el-tab-pane name="events" label="管理操作" />
    </el-tabs>
    <form class="audit-toolbar" @submit.prevent="load(1)">
      <template v-if="tab==='turns'">
        <el-input v-model="userId" clearable placeholder="用户编号" aria-label="用户编号" />
        <el-date-picker v-model="range" type="daterange" value-format="YYYY-MM-DD" start-placeholder="起始日期" end-placeholder="结束日期" />
      </template>
      <el-input v-else v-model="eventType" clearable maxlength="200" placeholder="事件类型" aria-label="事件类型" />
      <el-button type="primary" native-type="submit" :loading="loading">查询</el-button>
    </form>
    <el-alert v-if="error" :title="error" type="error" :closable="false" />
    <div v-else v-loading="loading">
      <el-table v-if="tab==='turns'" :data="turns" row-key="turn_id" empty-text="暂无问答审计">
        <el-table-column label="提问" min-width="200"><template #default="{row}"><el-button link type="primary" @click="selectedTurn=row">{{row.question}}</el-button></template></el-table-column>
        <el-table-column label="用户" prop="username" min-width="95" />
        <el-table-column label="时间" min-width="150"><template #default="{row}">{{formatTime(row.created_at)}}</template></el-table-column>
        <el-table-column label="任务状态" min-width="90"><template #default="{row}">{{status(row.status)}}</template></el-table-column>
        <el-table-column label="业务结果" min-width="90"><template #default="{row}">{{status(row.result_state)}}</template></el-table-column>
        <el-table-column label="耗时" min-width="95"><template #default="{row}">{{row.duration_ms===null?'未知':row.duration_ms+' ms'}}</template></el-table-column>
      </el-table>
      <el-table v-else :data="events" row-key="id" empty-text="暂无管理操作">
        <el-table-column label="事件类型" min-width="170"><template #default="{row}"><el-button link type="primary" @click="selectedEvent=row">{{row.event_type}}</el-button></template></el-table-column>
        <el-table-column label="操作人编号" min-width="180" prop="actor_id" show-overflow-tooltip />
        <el-table-column label="对象编号" min-width="180" prop="object_id" show-overflow-tooltip />
        <el-table-column label="时间" min-width="150"><template #default="{row}">{{formatTime(row.created_at)}}</template></el-table-column>
      </el-table>
      <el-pagination v-if="total>pageSize" layout="prev, pager, next, total" :total="total" :page-size="pageSize" :current-page="page" @current-change="load" />
    </div>
  </section>
  <el-dialog title="问答审计详情" :model-value="!!selectedTurn" width="min(720px,94vw)" @close="selectedTurn=null">
    <template v-if="selectedTurn">
      <h3>{{selectedTurn.question}}</h3><p class="muted">{{selectedTurn.username}} · {{formatTime(selectedTurn.created_at)}}</p>
      <dl class="audit-detail">
        <dt>会话编号</dt><dd>{{selectedTurn.conversation_id}}</dd>
        <dt>问答编号</dt><dd>{{selectedTurn.turn_id}}</dd>
        <dt>召回单元</dt><dd>{{selectedTurn.recalled_unit_ids.join('、') || '无'}}</dd>
        <dt>放行单元</dt><dd>{{selectedTurn.allowed_unit_ids.join('、') || '无'}}</dd>
        <dt>拦截单元</dt><dd>{{selectedTurn.blocked_unit_ids.join('、') || '无'}}</dd>
        <dt>Token 用量</dt><dd><pre>{{selectedTurn.usage ? json(selectedTurn.usage) : '未知'}}</pre></dd>
      </dl>
    </template>
  </el-dialog>
  <el-dialog title="管理操作详情" :model-value="!!selectedEvent" width="min(720px,94vw)" @close="selectedEvent=null">
    <template v-if="selectedEvent"><h3>{{selectedEvent.event_type}}</h3><p class="muted">{{formatTime(selectedEvent.created_at)}}</p><pre>{{json(selectedEvent.details)}}</pre></template>
  </el-dialog>
</template>

<style scoped>
.audit-panel{padding:16px 24px 24px}.audit-toolbar{display:flex;gap:10px;flex-wrap:wrap;margin-bottom:14px}
.audit-toolbar .el-input{width:220px}.el-pagination{margin-top:14px}
.audit-detail{display:grid;grid-template-columns:auto 1fr;gap:8px 16px;overflow-wrap:anywhere}
.audit-detail dd{margin:0;min-width:0}
pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f4f7fb;border-radius:7px;padding:9px;max-height:42vh;overflow:auto}
@media(max-width:760px){.audit-panel{padding:10px 12px}}
</style>
