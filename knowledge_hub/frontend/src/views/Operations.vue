<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api } from '../api'
import { useAuth } from '../stores/auth'
import { formatTime, observeOperation, operationError, operationStatus, pageSize, withQuery } from '../operationsUi'
import type { OperationTask, Page } from '../operationsUi'
import GapDiagnosis from './GapDiagnosis.vue'

type Tab = 'candidates' | 'published' | 'gaps' | 'supplements'
type Category = { id: string; name: string }
type Department = { id: string; name: string; count: number }
type Faq = {
  id: string; status: string; enabled: boolean; question: string; answer: string | null; aliases: string[]
  frequency: number; confidence: number | null; confidence_basis: string | null
  sources: { unit_id: string; revision_id: string; chunk_id: string }[]; updated_at: string
}
type Gap = {
  id: string; question: string; frequency: number; departments: Department[]; first_seen_at: string; last_seen_at: string
  highest_relevance: number | null; suggested_category_id: string | null; type: string
}
type Supplement = {
  id: string; title: string; notes: string; category_id: string | null; status: string; retest_task_id: string | null
  retest_result: { status: string; highest_relevance?: number | null; error_code?: string | null } | null; updated_at: string
}
const auth = useAuth()
const faqPermission = computed(() => auth.has('faq.review'))
const gapPermission = computed(() => auth.has('ops.review'))
const canSupplement = computed(() => auth.has('knowledge.write') || auth.has('knowledge.manage_all'))
const tab = ref<Tab>(faqPermission.value ? 'candidates' : 'gaps')
const search = ref('')
const faqStatus = ref('pending')
const faqEnabled = ref('')
const departmentFilter = ref('')
const departments = ref<Department[]>([])
const categories = ref<Category[]>([])
const faqs = ref<Faq[]>([])
const gaps = ref<Gap[]>([])
const supplements = ref<Supplement[]>([])
const total = ref(0)
const page = ref(1)
const loading = ref(false)
const action = ref(false)
const error = ref('')
const detail = ref<Faq | null>(null)
const editing = ref<Faq | null>(null)
const supplementGap = ref<Gap | null>(null)
const supplementDetail = ref<Supplement | null>(null)
const diagnosedGap = ref<Gap | null>(null)
const analysisTask = ref<OperationTask>()
const analyzing = ref(false)
const form = ref({ question: '', answer: '', aliases: '' })
const supplementForm = ref({ title: '', notes: '', category_id: '' })
const isFaq = computed(() => tab.value === 'candidates' || tab.value === 'published')
const statuses: Record<string, string> = {
  pending: '待审核', published: '已发布', rejected: '已驳回',
  open: '待补充', retesting: '复测中', resolved: '已解决', unresolved: '仍待补充', unverifiable: '暂无法核实',
  failed: '复测失败', cancelled: '复测已取消',
}
let request: AbortController | undefined
let analysisRequest: AbortController | undefined
let refreshTimer: ReturnType<typeof setTimeout> | undefined

const categoryName = (id: string | null) => id ? categories.value.find(row => row.id === id)?.name || id : '未指定'

async function load(nextPage=page.value) {
  request?.abort()
  clearTimeout(refreshTimer)
  const controller = new AbortController()
  request = controller
  const active = tab.value
  loading.value = true
  error.value = ''
  page.value = nextPage
  const paging = { offset: (nextPage - 1) * pageSize, limit: pageSize }
  const q = search.value.trim()
  const opts = { signal: controller.signal }
  try {
    if (active === 'candidates' || active === 'published') {
      const path = active === 'candidates'
        ? withQuery('/operations/faq/candidates', {...paging, q, status: faqStatus.value})
        : withQuery('/operations/faqs', {...paging, q, enabled: faqEnabled.value})
      const rows = await api<Page<Faq>>(path, opts)
      if (!controller.signal.aborted) { faqs.value = rows.items; total.value = rows.total }
    } else if (active === 'gaps') {
      const rows = await api<Page<Gap>>(withQuery('/operations/gaps', {...paging, q, department_id: departmentFilter.value}), opts)
      if (!controller.signal.aborted) {
        gaps.value = rows.items
        total.value = rows.total
        const options = new Map(departments.value.map(item => [item.id, item]))
        for (const row of rows.items) for (const item of row.departments) options.set(item.id, item)
        departments.value = Array.from(options.values())
      }
    } else {
      const rows = await api<Page<Supplement>>(withQuery('/operations/supplements', paging), opts)
      if (!controller.signal.aborted) {
        supplements.value = rows.items
        total.value = rows.total
        if (supplementDetail.value) {
          const updated = rows.items.find(item => item.id === supplementDetail.value?.id)
          if (updated) supplementDetail.value = updated
        }
        if (rows.items.some(item => item.status === 'retesting')) refreshTimer = setTimeout(() => void load(), 5000)
      }
    }
  } catch (reason) {
    if (!controller.signal.aborted) {
      error.value = operationError(reason, true)
      faqs.value = []
      gaps.value = []
      supplements.value = []
      total.value = 0
    }
  } finally {
    if (!controller.signal.aborted) loading.value = false
  }
}

function edit(row: Faq) {
  detail.value = null
  editing.value = row
  form.value = { question: row.question, answer: row.answer ?? '', aliases: row.aliases.join('\n') }
}

async function saveFaq() {
  if (!editing.value || action.value) return
  const { question, answer, aliases } = form.value
  const alternatives = aliases.split('\n').map(item => item.trim()).filter(Boolean)
  if (alternatives.length > 12) { ElMessage.warning('最多填写 12 条相似问法'); return }
  action.value = true
  try {
    await api('/operations/faq/candidates/' + encodeURIComponent(editing.value.id), {
      method: 'PATCH', body: JSON.stringify({ question: question.trim(), answer: answer.trim(), aliases: alternatives }),
    })
    editing.value = null
    ElMessage.success('候选已保存')
    await load()
  } catch (reason) { ElMessage.error(operationError(reason)) }
  finally { action.value = false }
}

async function review(row: Faq, choice: 'publish' | 'reject' | 'toggle') {
  if (action.value) return
  action.value = true
  const label = choice === 'publish' ? '发布' : choice === 'reject' ? '驳回' : row.enabled ? '停用' : '启用'
  try {
    await ElMessageBox.confirm('确认' + label + '此 FAQ？', label + ' FAQ', {
      type: 'warning', confirmButtonText: '确认', cancelButtonText: '取消',
    })
    const id = encodeURIComponent(row.id)
    if (choice === 'toggle') {
      await api('/operations/faqs/' + id, { method: 'PATCH', body: JSON.stringify({ enabled: !row.enabled }) })
    } else {
      await api('/operations/faq/candidates/' + id + '/' + choice, { method: 'POST' })
    }
    ElMessage.success('已' + label)
    await load()
  } catch (reason) { if (reason instanceof Error) ElMessage.error(operationError(reason)) }
  finally { action.value = false }
}

function startSupplement(gap: Gap) {
  supplementGap.value = gap
  supplementForm.value = { title: Array.from(gap.question).slice(0, 148).join(''), notes: '', category_id: gap.suggested_category_id ?? '' }
}

async function saveSupplement() {
  if (!supplementGap.value || action.value) return
  action.value = true
  try {
    await api('/operations/gaps/' + encodeURIComponent(supplementGap.value.id) + '/supplements', {
      method: 'POST', body: JSON.stringify({
        title: supplementForm.value.title.trim(), notes: supplementForm.value.notes.trim(),
        category_id: supplementForm.value.category_id || null,
      }),
    })
    supplementGap.value = null
    tab.value = 'supplements'
    ElMessage.success('补充任务已保存')
  } catch (reason) { ElMessage.error(operationError(reason)) }
  finally { action.value = false }
}

async function retest(row: Supplement) {
  if (action.value) return
  action.value = true
  try {
    const result = await api<Supplement>('/operations/supplements/' + encodeURIComponent(row.id) + '/retest', { method: 'POST' })
    if (supplementDetail.value?.id === row.id) supplementDetail.value = result
    ElMessage.success('复测已提交')
    await load()
  } catch (reason) { ElMessage.error(operationError(reason)) }
  finally { action.value = false }
}

async function analyzeFaq() {
  if (analyzing.value) return
  analyzing.value = true
  try {
    await ElMessageBox.confirm('运行一次 FAQ 分析并生成待审核候选？', 'FAQ 分析', {
      confirmButtonText: '运行分析', cancelButtonText: '取消', type: 'info',
    })
    const controller = new AbortController()
    analysisRequest = controller
    const started = await api<OperationTask>('/operations/faq/analysis', { method: 'POST', signal: controller.signal })
    if (controller.signal.aborted) return
    analysisTask.value = started
    const final = await observeOperation<OperationTask>('/tasks/' + encodeURIComponent(started.task_id),
      controller.signal, current => { analysisTask.value = current })
    if (final?.status === 'completed' && tab.value === 'candidates') await load(1)
  } catch (reason) {
    if (reason instanceof Error && !analysisRequest?.signal.aborted) ElMessage.error(operationError(reason, true))
  } finally { analyzing.value = false }
}

function diagnosisSaved(kind: 'faq' | 'supplement') {
  diagnosedGap.value = null
  tab.value = kind === 'faq' ? 'candidates' : 'supplements'
}

watch(tab, () => {
  search.value = ''
  total.value = 0
  void load(1)
})
onMounted(() => {
  void load(1)
  if (gapPermission.value) void api<Category[]>('/categories').then(rows => { categories.value = rows }).catch(() => {})
})
onUnmounted(() => { request?.abort(); analysisRequest?.abort(); clearTimeout(refreshTimer) })
</script>

<template>
  <section class="page-heading"><div><h1>知识运营</h1></div></section>
  <section class="panel operations-panel">
    <el-tabs v-model="tab" aria-label="知识运营">
      <el-tab-pane v-if="faqPermission" name="candidates" label="FAQ 候选" />
      <el-tab-pane v-if="faqPermission" name="published" label="已发布 FAQ" />
      <el-tab-pane v-if="gapPermission" name="gaps" label="知识缺口" />
      <el-tab-pane v-if="gapPermission" name="supplements" label="补充任务" />
    </el-tabs>
    <form class="operations-toolbar" @submit.prevent="load(1)">
      <el-input v-if="tab!=='supplements'" v-model="search" maxlength="200" clearable aria-label="搜索问题" placeholder="搜索问题" />
      <el-select v-if="tab==='candidates'" v-model="faqStatus" aria-label="审核状态">
        <el-option label="待审核" value="pending" /><el-option label="已发布" value="published" /><el-option label="已驳回" value="rejected" />
      </el-select>
      <el-select v-if="tab==='published'" v-model="faqEnabled" aria-label="启停状态" placeholder="全部启停状态">
        <el-option label="全部启停状态" value="" /><el-option label="启用" value="true" /><el-option label="停用" value="false" />
      </el-select>
      <el-select v-if="tab==='gaps' && departments.length" v-model="departmentFilter" aria-label="来源部门" placeholder="全部部门">
        <el-option label="全部部门" value="" /><el-option v-for="department in departments" :key="department.id" :label="department.name" :value="department.id" />
      </el-select>
      <el-button :loading="loading" type="primary" native-type="submit">{{tab==='supplements'?'刷新任务':'查询'}}</el-button>
      <template v-if="tab==='candidates' && auth.isSystemAdmin">
        <el-button :loading="analyzing" @click="analyzeFaq">运行 FAQ 分析</el-button>
        <span v-if="analysisTask" class="muted" role="status">{{operationStatus[analysisTask.status] || analysisTask.status}}</span>
      </template>
    </form>
    <el-alert v-if="error" :title="error" type="error" :closable="false" />
    <div v-else v-loading="loading">
      <el-table v-if="isFaq" :data="faqs" row-key="id" empty-text="暂无 FAQ">
        <el-table-column label="问题" min-width="200"><template #default="{row}"><el-button link type="primary" @click="detail=row">{{row.question}}</el-button></template></el-table-column>
        <el-table-column label="频次" prop="frequency" width="75" />
        <el-table-column label="参考分" width="95"><template #default="{row}">{{row.confidence ?? '未知'}}</template></el-table-column>
        <el-table-column label="状态" width="95"><template #default="{row}">{{tab==='published'?(row.enabled?'启用':'停用'):statuses[row.status] || row.status}}</template></el-table-column>
        <el-table-column label="更新时间" min-width="150"><template #default="{row}">{{formatTime(row.updated_at)}}</template></el-table-column>
        <el-table-column label="操作" min-width="175">
          <template #default="{row}">
            <template v-if="tab==='candidates' && row.status==='pending'">
              <el-button link :disabled="action||row.answer===null" @click="edit(row)">编辑</el-button>
              <el-button link type="primary" :disabled="action||row.answer===null" @click="review(row,'publish')">发布</el-button>
              <el-button link type="danger" :disabled="action" @click="review(row,'reject')">驳回</el-button>
            </template>
            <el-button v-else-if="tab==='published'" link :disabled="action||(!row.enabled&&row.answer===null)" @click="review(row,'toggle')">{{row.enabled?'停用':'启用'}}</el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-table v-else-if="tab==='gaps'" :data="gaps" row-key="id" empty-text="暂无知识缺口">
        <el-table-column label="问题" prop="question" min-width="200" show-overflow-tooltip />
        <el-table-column label="频次" prop="frequency" width="70" />
        <el-table-column label="部门" min-width="110"><template #default="{row}">{{row.departments.map((item:Department)=>item.name+'（'+item.count+'）').join('、')}}</template></el-table-column>
        <el-table-column label="首次 / 最近出现" min-width="150"><template #default="{row}"><div>{{formatTime(row.first_seen_at)}}</div>{{formatTime(row.last_seen_at)}}</template></el-table-column>
        <el-table-column label="最高相关分" min-width="100"><template #default="{row}">{{row.highest_relevance ?? '未知'}}</template></el-table-column>
        <el-table-column label="建议分类" min-width="100"><template #default="{row}">{{categoryName(row.suggested_category_id)}}</template></el-table-column>
        <el-table-column v-if="canSupplement" label="操作" width="170"><template #default="{row}">
          <el-button link type="primary" @click="startSupplement(row)">转补充任务</el-button>
          <el-button link @click="diagnosedGap=row">诊断缺口</el-button>
        </template></el-table-column>
      </el-table>
      <el-table v-else :data="supplements" row-key="id" empty-text="暂无补充任务">
        <el-table-column label="任务" min-width="180"><template #default="{row}"><el-button link type="primary" @click="supplementDetail=row">{{row.title}}</el-button></template></el-table-column>
        <el-table-column label="分类" min-width="110"><template #default="{row}">{{categoryName(row.category_id)}}</template></el-table-column>
        <el-table-column label="状态" width="100"><template #default="{row}">{{statuses[row.status] || row.status}}</template></el-table-column>
        <el-table-column label="更新时间" min-width="150"><template #default="{row}">{{formatTime(row.updated_at)}}</template></el-table-column>
        <el-table-column label="操作" width="125"><template #default="{row}"><el-button link type="primary" :disabled="action||row.status==='retesting'" @click="retest(row)">按原身份复测</el-button></template></el-table-column>
      </el-table>
      <el-pagination v-if="total>pageSize" layout="prev, pager, next, total" :total="total" :page-size="pageSize" :current-page="page" @current-change="load" />
    </div>
  </section>
  <GapDiagnosis v-if="diagnosedGap" :gap-id="diagnosedGap.id" :question="diagnosedGap.question"
    :can-save-faq="faqPermission" @close="diagnosedGap=null" @saved="diagnosisSaved" />
  <el-dialog title="FAQ 详情" :model-value="!!detail" width="min(690px, 94vw)" @close="detail=null">
    <template v-if="detail">
      <h3>{{detail.question}}</h3>
      <p v-if="detail.aliases.length" class="muted">相似问法 {{detail.aliases.join('、')}}</p>
      <p class="muted">参考分 {{detail.confidence ?? '未知'}}<template v-if="detail.confidence_basis"> · {{detail.confidence_basis}}</template></p>
      <p v-if="detail.answer===null" class="muted">当前答案或来源不可访问。</p>
      <pre v-else class="ops-text">{{detail.answer}}</pre>
      <ul v-if="detail.sources.length" class="source-list"><li v-for="item in detail.sources" :key="item.chunk_id">知识 {{item.unit_id}} · 修订 {{item.revision_id}}</li></ul>
    </template>
  </el-dialog>
  <el-dialog title="编辑 FAQ 候选" :model-value="!!editing" width="min(690px, 94vw)" @close="editing=null">
    <el-form label-position="top" :disabled="action">
      <el-form-item label="问题"><el-input v-model="form.question" maxlength="8000" /></el-form-item>
      <el-form-item label="答案"><el-input v-model="form.answer" type="textarea" :rows="6" maxlength="16000" /></el-form-item>
      <el-form-item label="相似问法"><el-input v-model="form.aliases" type="textarea" :rows="3" placeholder="每行一条，最多 12 条" /></el-form-item>
    </el-form>
    <template #footer><el-button @click="editing=null">取消</el-button><el-button type="primary" :loading="action" :disabled="!form.question.trim()||!form.answer.trim()" @click="saveFaq">保存</el-button></template>
  </el-dialog>
  <el-dialog title="创建补充任务" :model-value="!!supplementGap" width="min(620px, 94vw)" @close="supplementGap=null">
    <el-form label-position="top" :disabled="action">
      <el-form-item label="标题"><el-input v-model="supplementForm.title" maxlength="160" /></el-form-item>
      <el-form-item label="分类"><el-select v-model="supplementForm.category_id" clearable placeholder="使用建议分类"><el-option v-for="item in categories" :key="item.id" :label="item.name" :value="item.id" /></el-select></el-form-item>
      <el-form-item label="补充说明"><el-input v-model="supplementForm.notes" type="textarea" :rows="4" maxlength="8000" /></el-form-item>
    </el-form>
    <template #footer><el-button @click="supplementGap=null">取消</el-button><el-button type="primary" :loading="action" :disabled="!supplementForm.title.trim()" @click="saveSupplement">创建任务</el-button></template>
  </el-dialog>
  <el-dialog title="补充任务详情" :model-value="!!supplementDetail" width="min(650px, 94vw)" @close="supplementDetail=null">
    <template v-if="supplementDetail">
      <h3>{{supplementDetail.title}}</h3>
      <p class="muted">{{categoryName(supplementDetail.category_id)}} · {{statuses[supplementDetail.status] || supplementDetail.status}}</p>
      <pre v-if="supplementDetail.notes" class="ops-text">{{supplementDetail.notes}}</pre>
      <p v-if="supplementDetail.retest_task_id" class="muted">复测任务 {{supplementDetail.retest_task_id}}</p>
      <div v-if="supplementDetail.retest_result" class="ops-text">
        <p>复测结果 · {{statuses[supplementDetail.retest_result.status] || supplementDetail.retest_result.status}}</p>
        <p v-if="supplementDetail.retest_result.highest_relevance!==undefined">最高相关分 · {{supplementDetail.retest_result.highest_relevance ?? '未知'}}</p>
      </div>
    </template>
  </el-dialog>
</template>

<style scoped>
.operations-panel{padding:16px 24px 24px}.operations-toolbar{display:flex;align-items:center;flex-wrap:wrap;gap:10px;margin-bottom:14px}
.operations-toolbar .el-input{width:220px}.operations-toolbar .el-select{width:150px}
.el-pagination{margin-top:14px}.ops-text{white-space:pre-wrap;overflow-wrap:anywhere;padding:12px;background:#f4f7fb;border-radius:7px}
.source-list{overflow-wrap:anywhere;padding-left:20px}.muted{overflow-wrap:anywhere}
@media(max-width:760px){.operations-panel{padding:10px 12px}}
</style>
