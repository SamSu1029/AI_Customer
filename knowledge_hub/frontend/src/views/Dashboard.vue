<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { api } from '../api'
import { operationError, withQuery } from '../operationsUi'
import DashboardChart from './DashboardChart.vue'

type Rank = { label: string; count: number; unit_id?: string }
type Tokens = {
  date: string; input_tokens: number | null; output_tokens: number | null; total_tokens: number | null; unknown_turns: number
  rerank_total_tokens?: number | null; rerank_unknown_turns?: number | null
}
type LatencyNumbers = { count: number; mean_ms: number | null; p95_ms: number | null }
type Latency = LatencyNumbers & {
  trend: (LatencyNumbers & { date: string })[]
  distribution: { min_ms: number; max_ms: number | null; count: number }[]
}
type Dashboard = {
  start: string; end: string; pv: number; uv: number; failed: number; knowledge_total: number; knowledge_effective: number
  questions: Rank[]; cited_knowledge: Rank[]; token_trend: Tokens[]; latency: { success: Latency; failed: Latency }
  faq_hits: number; faq_hit_rate: number | null; coverage: number | null; coverage_excluded: number
  partial_answers?: number; clarifications?: number
}

const period = ref<'day' | 'week' | 'custom'>('day')
const range = ref<[string, string] | null>(null)
const dashboard = ref<Dashboard | null>(null)
const loading = ref(false)
const error = ref('')
let request: AbortController | undefined
const formatNumber = (value?: number | null) => value == null ? '未知' : value.toLocaleString('zh-CN')
const formatRate = (value: number | null) => value === null ? '未知' : (value * 100).toFixed(1) + '%'
const latencies = computed(() => dashboard.value ? [
  { title: '成功轮次', data: dashboard.value.latency.success },
  { title: '失败轮次', data: dashboard.value.latency.failed },
] : [])
const ranks = computed(() => dashboard.value ? [
  { title: '高频问题', items: dashboard.value.questions },
  { title: '热门知识', items: dashboard.value.cited_knowledge },
] : [])
const tokenCharts = computed(() => {
  const rows = dashboard.value?.token_trend ?? []
  const categories = rows.map(row => row.date)
  const generation = [
    { name: '输入', values: rows.map(row => row.input_tokens) },
    { name: '输出', values: rows.map(row => row.output_tokens) },
    { name: '生成合计', values: rows.map(row => row.total_tokens) },
  ].filter(item => item.values.some(value => value !== null))
  const rerank = { name: '重排 Token', values: rows.map(row => row.rerank_total_tokens ?? null) }
  return [
    { label: '生成模型 Token 趋势', categories, series: generation },
    { label: '重排 Token 趋势', categories, series: rerank.values.some(value => value !== null) ? [rerank] : [] },
  ].filter(group => group.series.length)
})
const durationBucket = (bucket: Latency['distribution'][number]) =>
  bucket.max_ms === null ? bucket.min_ms + ' ms 及以上' : bucket.min_ms + '–' + bucket.max_ms + ' ms'
const summary = computed(() => {
  const data = dashboard.value
  if (!data) return []
  return [
    { label: '提问量（PV）', value: formatNumber(data.pv), detail: '其中失败 ' + formatNumber(data.failed) },
    { label: '提问人数（UV）', value: formatNumber(data.uv) },
    { label: '知识量', value: formatNumber(data.knowledge_total), detail: '当前有效 ' + formatNumber(data.knowledge_effective) },
    { label: 'FAQ 命中率', value: formatRate(data.faq_hit_rate), detail: '命中轮次 ' + formatNumber(data.faq_hits) },
    { label: '提问知识覆盖率', value: formatRate(data.coverage), detail: '未纳入计算 ' + formatNumber(data.coverage_excluded) },
    { label: '部分回答', value: formatNumber(data.partial_answers) },
    { label: '追问轮次', value: formatNumber(data.clarifications) },
  ]
})

async function load() {
  if (period.value === 'custom' && !range.value) { error.value = '请选择起止日期。'; return }
  request?.abort()
  const controller = new AbortController()
  request = controller
  loading.value = true
  error.value = ''
  dashboard.value = null
  const dates = period.value === 'custom' && range.value
    ? { start: range.value[0], end: range.value[1] }
    : { period: period.value }
  try {
    const data = await api<Dashboard>(withQuery('/operations/dashboard', dates), { signal: controller.signal })
    if (!controller.signal.aborted) dashboard.value = data
  } catch (reason) {
    if (!controller.signal.aborted) error.value = operationError(reason, true)
  } finally {
    if (!controller.signal.aborted) loading.value = false
  }
}

onMounted(load)
onUnmounted(() => request?.abort())
</script>

<template>
  <section class="page-heading"><div><h1>运营看板</h1><p>统计时间按北京时间计算。</p></div></section>
  <form class="dashboard-toolbar" @submit.prevent="load">
    <el-radio-group v-model="period" aria-label="统计时间范围">
      <el-radio-button value="day">今日</el-radio-button><el-radio-button value="week">本周</el-radio-button><el-radio-button value="custom">指定日期</el-radio-button>
    </el-radio-group>
    <el-date-picker v-if="period==='custom'" v-model="range" type="daterange" value-format="YYYY-MM-DD" start-placeholder="起始日期" end-placeholder="结束日期" />
    <el-button type="primary" native-type="submit" :loading="loading">查询</el-button>
  </form>
  <el-alert v-if="error" :title="error" type="error" :closable="false" />
  <p v-else-if="loading" class="muted" role="status">正在读取统计…</p>
  <template v-if="dashboard">
    <p class="muted">{{dashboard.start}} 至 {{dashboard.end}}</p>
    <div class="dashboard-summary">
      <section v-for="item in summary" :key="item.label" class="panel metric">
        <h2>{{item.label}}</h2><strong>{{item.value}}</strong><small v-if="item.detail">{{item.detail}}</small>
      </section>
    </div>
    <div class="dashboard-columns">
      <section v-for="group in ranks" :key="group.title" class="panel dashboard-section">
        <h2>{{group.title}}</h2>
        <el-table :data="group.items" empty-text="暂无记录">
          <el-table-column prop="label" label="名称" min-width="180" show-overflow-tooltip />
          <el-table-column prop="count" label="次数" width="85" />
        </el-table>
      </section>
    </div>
    <section class="panel dashboard-section">
      <h2>Token 趋势</h2>
      <div v-if="tokenCharts.length" class="dashboard-columns">
        <div v-for="group in tokenCharts" :key="group.label">
          <h3>{{group.label}}</h3>
          <DashboardChart :label="group.label" :categories="group.categories" :series="group.series" kind="line" />
        </div>
      </div>
      <el-table :data="dashboard.token_trend" empty-text="暂无 Token 记录">
        <el-table-column prop="date" label="日期" min-width="120" />
        <el-table-column label="生成输入" min-width="100"><template #default="{row}">{{formatNumber(row.input_tokens)}}</template></el-table-column>
        <el-table-column label="生成输出" min-width="100"><template #default="{row}">{{formatNumber(row.output_tokens)}}</template></el-table-column>
        <el-table-column label="生成合计" min-width="100"><template #default="{row}">{{formatNumber(row.total_tokens)}}</template></el-table-column>
        <el-table-column prop="unknown_turns" label="生成用量未知轮次" min-width="140" />
        <el-table-column label="重排合计" min-width="100"><template #default="{row}">{{formatNumber(row.rerank_total_tokens)}}</template></el-table-column>
        <el-table-column label="重排用量未知轮次" min-width="140"><template #default="{row}">{{formatNumber(row.rerank_unknown_turns)}}</template></el-table-column>
      </el-table>
    </section>
    <div class="dashboard-columns">
      <section v-for="group in latencies" :key="group.title" class="panel dashboard-section">
        <h2>响应耗时 · {{group.title}}</h2>
        <p class="muted">{{group.data.count}} 轮 · 均值 {{formatNumber(group.data.mean_ms)}} ms · P95 {{formatNumber(group.data.p95_ms)}} ms</p>
        <DashboardChart v-if="group.data.trend.length" :label="group.title+'的耗时趋势（毫秒）'"
          :categories="group.data.trend.map(row=>row.date)"
          :series="[{name:'均值（ms）',values:group.data.trend.map(row=>row.mean_ms)},{name:'P95（ms）',values:group.data.trend.map(row=>row.p95_ms)}]" kind="line" />
        <el-table :data="group.data.trend" empty-text="暂无耗时趋势">
          <el-table-column prop="date" label="日期" min-width="105" />
          <el-table-column prop="count" label="轮次" width="65" />
          <el-table-column label="均值（ms）" min-width="95"><template #default="{row}">{{formatNumber(row.mean_ms)}}</template></el-table-column>
          <el-table-column label="P95（ms）" min-width="95"><template #default="{row}">{{formatNumber(row.p95_ms)}}</template></el-table-column>
        </el-table>
        <h3>耗时分布</h3>
        <DashboardChart v-if="group.data.count" :label="group.title+'的耗时分布'"
          :categories="group.data.distribution.map(durationBucket)"
          :series="[{name:'轮次', values:group.data.distribution.map(item=>item.count)}]" kind="bar" />
        <dl class="distribution">
          <div v-for="bucket in group.data.distribution" :key="bucket.min_ms"><dt>{{durationBucket(bucket)}}</dt><dd>{{bucket.count}} 轮</dd></div>
        </dl>
      </section>
    </div>
  </template>
</template>

<style scoped>
.dashboard-toolbar{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin-bottom:14px}
.dashboard-summary,.dashboard-columns{display:grid;gap:14px;margin:14px 0}
.dashboard-summary{grid-template-columns:repeat(auto-fit,minmax(140px,1fr))}
.dashboard-columns{grid-template-columns:repeat(auto-fit,minmax(min(100%,350px),1fr))}
.metric,.dashboard-section{padding:14px 16px}
.metric h2,.dashboard-section h3{font-size:16px;color:#536780}
.metric strong{display:block;font-size:24px;margin:5px 0}
.metric small{color:#536780}.dashboard-section .el-table{margin-top:8px}
.dashboard-section h3{margin-top:12px}.distribution{margin-bottom:0}
.distribution div{display:flex;justify-content:space-between;padding:5px 0;border-bottom:1px solid #edf1f6;font-size:15px}
</style>
