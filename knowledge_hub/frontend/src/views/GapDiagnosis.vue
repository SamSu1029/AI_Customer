<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api } from '../api'
import { observeOperation, operationError, operationStatus } from '../operationsUi'
import type { OperationTask } from '../operationsUi'

type Draft = { kind: 'supplement' | 'faq'; title: string; body: string }
type Report = {
  diagnosis: 'content_missing' | 'ambiguous' | 'retrieval_issue' | 'uncertain'
  suggestion: string; tools_used: number; draft: Draft | null
  references: { unit_id: string; revision_id: string; chunk_id: string }[]
}
type DiagnosisTask = OperationTask & { report?: Report | null }
const props = defineProps<{ gapId: string; question: string; canSaveFaq: boolean }>()
const emit = defineEmits<{ close: []; saved: [kind: Draft['kind']] }>()
const task = ref<DiagnosisTask>()
const pending = ref(false)
const saving = ref(false)
const error = ref('')
let request: AbortController | undefined
const report = computed(() => task.value?.status === 'completed' ? task.value.report : null)
const diagnosisLabels = {
  content_missing: '内容缺失', ambiguous: '表述含糊', retrieval_issue: '可能存在检索问题', uncertain: '待人工核实',
}

async function load(start=false) {
  if (pending.value) return
  request?.abort()
  const controller = new AbortController()
  request = controller
  pending.value = true
  error.value = ''
  try {
    if (start) {
      const created = await api<DiagnosisTask>('/operations/gaps/' + encodeURIComponent(props.gapId) + '/diagnoses', {
        method: 'POST', signal: controller.signal,
      })
      if (controller.signal.aborted) return
      task.value = created
    }
    if (task.value) {
      await observeOperation<DiagnosisTask>('/operations/diagnoses/' + encodeURIComponent(task.value.task_id), controller.signal,
        current => { task.value = current })
    }
  } catch (reason) {
    if (!controller.signal.aborted) {
      error.value = operationError(reason, start)
      if (task.value) task.value.report = null
    }
  } finally {
    if (!controller.signal.aborted) pending.value = false
  }
}

async function save() {
  if (!task.value || !report.value?.draft || saving.value) return
  const kind = report.value.draft.kind
  const label = kind === 'faq' ? 'FAQ 待审核候选' : '补充任务'
  saving.value = true
  try {
    await ElMessageBox.confirm('将此草稿保存为' + label + '？', '保存诊断草稿', {
      type: 'warning', confirmButtonText: '保存草稿', cancelButtonText: '取消',
    })
    const result = await api<{ kind: Draft['kind'] }>('/operations/diagnoses/' + encodeURIComponent(task.value.task_id) + '/draft', { method: 'POST' })
    ElMessage.success('草稿已保存')
    emit('saved', result.kind)
  } catch (reason) { if (reason instanceof Error) ElMessage.error(operationError(reason)) }
  finally { saving.value = false }
}

onMounted(() => void load(true))
onUnmounted(() => request?.abort())
</script>

<template>
  <el-dialog :model-value="true" title="知识缺口诊断" width="min(680px,94vw)" :show-close="!saving"
    :close-on-click-modal="!saving" :close-on-press-escape="!saving" @close="emit('close')">
    <p class="diagnosis-question">{{question}}</p>
    <el-alert v-if="error" :title="error" type="error" :closable="false" />
    <p v-else class="muted" role="status">{{task?(operationStatus[task.status] || task.status):'正在提交诊断…'}}</p>
    <div v-if="report" class="diagnosis-content">
      <h3>{{diagnosisLabels[report.diagnosis]}}</h3>
      <p class="diagnosis-text">{{report.suggestion}}</p>
      <p v-if="report.references.length" class="muted">诊断依据</p>
      <ul v-if="report.references.length" class="diagnosis-refs">
        <li v-for="item in report.references" :key="item.chunk_id">知识 {{item.unit_id}} · 修订 {{item.revision_id}}</li>
      </ul>
      <section v-if="report.draft">
        <h3>{{report.draft.kind==='faq'?'FAQ 草稿':'补充任务草稿'}}</h3>
        <strong>{{report.draft.title}}</strong>
        <p class="diagnosis-text">{{report.draft.body}}</p>
      </section>
    </div>
    <template #footer>
      <el-button :disabled="saving" @click="emit('close')">关闭</el-button>
      <el-button v-if="error&&task" :loading="pending" @click="load()">重新读取诊断</el-button>
      <el-button v-if="report?.draft&&(report.draft.kind!=='faq'||canSaveFaq)" type="primary" :loading="saving" @click="save">保存草稿</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.diagnosis-question{font-weight:600;overflow-wrap:anywhere;margin-bottom:8px}
.diagnosis-content{display:grid;gap:8px;margin-top:12px}.diagnosis-content h3{margin-bottom:5px}
.diagnosis-text{white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.65}
.diagnosis-refs{margin:0;overflow-wrap:anywhere;padding-left:20px}
</style>
