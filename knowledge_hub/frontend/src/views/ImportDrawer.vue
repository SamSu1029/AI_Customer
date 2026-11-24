<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { UploadFilled } from '@element-plus/icons-vue'
import {
  droppedFiles, failedImportDocuments, importFile, importFileLabel, ImportRejected, prepareImport, submitImport,
} from '../importUpload'
import type { ImportFile, ImportResult } from '../importUpload'

const props = defineProps<{ modelValue: boolean; categoryId: string; categoryName: string }>()
const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  accepted: [result: ImportResult, excluded: Pick<ImportFile, 'path' | 'error'>[]]
}>()

const files = ref<ImportFile[]>([])
const allowDuplicate = ref(false)
const reading = ref(false)
const dragging = ref(false)
const uploading = ref(false)
const transferred = ref<number | null>(null)
const message = ref('')
const errors = ref<ImportResult['errors']>([])
type TargetCategory = { id: string; name: string }
const pending = ref<{ form: FormData; target: TargetCategory }>()
const retryTarget = ref<TargetCategory>()
const target = computed(() => pending.value?.target ?? retryTarget.value ?? { id: props.categoryId, name: props.categoryName })
const selection = computed(() => prepareImport(files.value))
const groups = computed(() => [
  { label: '文档', entries: selection.value.documents.map(source => ({ path: source.path, error: source.error, source })) },
  { label: '配套图片', entries: selection.value.attachments.map(source => ({ path: source.path, error: source.error, source })) },
  { label: '未加入上传', entries: selection.value.excluded },
].filter(group => group.entries.length))
const locked = computed(() => uploading.value || reading.value || !!pending.value)
let request: AbortController | undefined
let dragDepth = 0
let readVersion = 0

function resetDraft() {
  readVersion++
  reading.value = false
  dragDepth = 0
  dragging.value = false
  files.value = []
  retryTarget.value = undefined
  allowDuplicate.value = false
  transferred.value = null
  message.value = ''
  errors.value = []
}

function addFiles(entries: ImportFile[]) {
  if (!entries.length) {
    message.value = '未找到可读取的文件'
    return
  }
  files.value = files.value.concat(entries)
  errors.value = []
  message.value = ''
}

function removeFile(entry: ImportFile) {
  if (locked.value) return
  const index = files.value.indexOf(entry)
  if (index === -1) return
  files.value.splice(index, 1)
  if (!files.value.length) retryTarget.value = undefined
  errors.value = []
  message.value = ''
}

function clearFiles() {
  if (!locked.value) resetDraft()
}

function fileChange(event: Event) {
  const input = event.target as HTMLInputElement
  if (props.modelValue && input.files?.length && !locked.value) addFiles(Array.from(input.files, file => importFile(file)))
  input.value = ''
}

function dragEnter(event: DragEvent) {
  if (locked.value || !event.dataTransfer?.types.includes('Files')) return
  dragDepth++
  dragging.value = true
}

function dragLeave() {
  dragDepth = Math.max(0, dragDepth - 1)
  dragging.value = dragDepth > 0
}

async function drop(event: DragEvent) {
  dragDepth = 0
  dragging.value = false
  if (!props.modelValue || locked.value || !event.dataTransfer) return
  const version = ++readVersion
  reading.value = true
  try {
    const entries = await droppedFiles(event.dataTransfer)
    if (version === readVersion && props.modelValue) addFiles(entries)
  } catch {
    if (version === readVersion && props.modelValue) {
      message.value = '无法读取拖入的目录，请重新拖入或使用文件夹选择入口'
    }
  } finally {
    if (version === readVersion) reading.value = false
  }
}

function close() {
  if (!uploading.value && !reading.value) emit('update:modelValue', false)
}

async function upload() {
  const { documents, attachments, excluded, blocker } = selection.value
  if (uploading.value || reading.value || !documents.length || blocker) return
  const retrying = Boolean(pending.value)
  if (!pending.value) {
    const form = new FormData()
    form.append('category_id', target.value.id)
    form.append('submission_id', crypto.randomUUID())
    form.append('allow_duplicate', String(allowDuplicate.value))
    for (const { file, path } of documents) form.append('files', file, path)
    for (const { file, path } of attachments) form.append('attachments', file, path)
    pending.value = { form, target: target.value }
  }
  const submission = pending.value

  const controller = new AbortController()
  request = controller
  uploading.value = true
  transferred.value = null
  message.value = ''
  errors.value = []
  try {
    const result = await submitImport(submission.form, controller.signal, value => { transferred.value = value })
    pending.value = undefined
    if (result.items.length) {
      emit('accepted', result, excluded.map(({ path, error }) => ({ path, error })))
      const failed = failedImportDocuments(result, documents)
      if (failed.length) {
        const retrySelection = prepareImport([...failed, ...attachments])
        files.value = [...retrySelection.documents, ...retrySelection.attachments]
        retryTarget.value = submission.target
        errors.value = result.errors
        message.value = '本批部分文档未受理'
      } else {
        files.value = []
        retryTarget.value = undefined
        emit('update:modelValue', false)
      }
    } else {
      errors.value = result.errors
      message.value = '本批未受理'
    }
  } catch (error) {
    if (error instanceof ImportRejected) {
      // 首次请求被明确拒绝时可修正输入。重放前仍可能已受理，保留原始提交。
      if (!retrying) pending.value = undefined
      message.value = error.message
    } else {
      message.value = controller.signal.aborted ? '已停止上传。服务端可能已受理部分文件。' : '未收到受理确认。服务端可能已受理部分文件。'
    }
  } finally {
    request = undefined
    uploading.value = false
    if (!props.modelValue && !pending.value) resetDraft()
  }
}

function discardPending() {
  pending.value = undefined
  resetDraft()
}

watch(() => props.modelValue, open => {
  if (!open && !pending.value) resetDraft()
})

onUnmounted(() => {
  readVersion++
  request?.abort()
})
</script>

<template>
  <el-drawer
    :model-value="modelValue" title="导入知识" size="min(520px, 100vw)"
    :close-on-click-modal="!uploading && !reading" :close-on-press-escape="!uploading && !reading"
    :show-close="!uploading && !reading" @update:model-value="(value: boolean) => { if (!value) close() }"
  >
    <p>目标分类 · {{ target.name }}</p>
    <div
      class="upload-box" :class="{ dragging }"
      @dragenter.prevent="dragEnter" @dragover.prevent @dragleave="dragLeave" @drop.prevent="drop"
    >
      <el-icon><UploadFilled /></el-icon>
      <h3>拖入文件或文件夹</h3>
      <p>支持 PDF、DOCX、MD、TXT，每篇最多 20 MiB，每批最多 20 篇。</p>
      <label>选择文件<input type="file" multiple accept=".md,.txt,.docx,.pdf" :disabled="locked" @change="fileChange" /></label>
      <label>选择文件夹<input type="file" webkitdirectory multiple :disabled="locked" @change="fileChange" /></label>
    </div>
    <el-alert title="导入引用本地图片的 Markdown" type="info" :closable="false">
      <p>请选择或拖入包含 Markdown 和同级 images 文件夹的目录，保留相对路径。</p>
      <p>支持 PNG、JPEG、GIF、WebP。每张最多 20 MiB，每批最多 200 张、合计 100 MiB。远程图片保留原链接。</p>
    </el-alert>
    <el-checkbox v-model="allowDuplicate" :disabled="locked">内容重复时仍创建新资料</el-checkbox>
    <div v-if="files.length" class="file-actions">
      <el-button :disabled="locked" @click="clearFiles">清空已选</el-button>
    </div>
    <p v-if="reading" role="status">正在读取文件夹…</p>
    <el-alert v-if="selection.blocker" :title="selection.blocker" type="error" :closable="false" />
    <section v-for="group in groups" :key="group.label" class="file-group">
      <h4>{{ group.label }}（{{ group.entries.length }}）</h4>
      <ul class="file-list">
        <li v-for="(entry, index) in group.entries" :key="index">
          <div class="file-row">
            <div>
              <span>{{ entry.path }}</span>
              <small v-if="entry.error" class="file-error">{{ entry.error }}</small>
            </div>
            <el-button text :disabled="locked" :aria-label="`移除 ${entry.path}`" @click="removeFile(entry.source)">移除</el-button>
          </div>
        </li>
      </ul>
    </section>
    <p v-if="selection.attachments.length" class="attachment-note">系统保存正文实际引用的图片。</p>
    <div v-if="uploading" role="status" class="upload-progress">
      <p>{{ transferred === 100 ? '文件已发送，等待服务端受理' : '正在上传文件' }}</p>
      <el-progress :percentage="transferred ?? 0" :indeterminate="transferred === null" :show-text="transferred !== null" />
    </div>
    <el-alert v-if="message" :title="message" :type="retryTarget && !pending ? 'warning' : 'error'" :closable="false">
      <p v-if="pending">可使用同一提交编号重试，已受理的文件会沿用原任务。</p>
      <p v-else-if="retryTarget">已保留未受理的文档及其配图。需要替换时，请先移除旧文件，再添加修正后的文件。</p>
    </el-alert>
    <ul v-if="errors.length" class="file-list">
      <li v-for="(error, index) in errors" :key="index">{{ importFileLabel(error, error.filename) }} · {{ error.message }}</li>
    </ul>
    <template #footer>
      <el-button v-if="uploading" @click="request?.abort()">停止上传</el-button>
      <el-button v-else :disabled="reading" @click="close">关闭</el-button>
      <el-popconfirm v-if="pending && !uploading" title="服务端可能已受理部分文件。确认放弃本批核对？" @confirm="discardPending">
        <template #reference><el-button>放弃重试</el-button></template>
      </el-popconfirm>
      <el-button
        type="primary" :loading="uploading" :disabled="!selection.documents.length || !!selection.blocker || reading"
        @click="upload"
      >{{ pending && !uploading ? '重试同一批次' : retryTarget ? '提交未受理文档' : '提交导入' }}</el-button>
    </template>
  </el-drawer>
</template>

<style scoped>
.upload-box{border:1px dashed #bbc8e7;background:#f7f9ff;padding:22px;border-radius:12px;margin:18px 0}
.upload-box.dragging{border-color:#2863d5;background:#eaf1ff}
.upload-box .el-icon{font-size:32px;color:#2863d5}
.upload-box p,.file-list,.upload-progress p{font-size:15px;color:#536780;line-height:1.7}
.upload-box label{display:block;margin-top:10px;font-size:15px;font-weight:600}
.upload-box input{display:block;max-width:100%;margin-top:4px;font-weight:400}
.file-actions{margin:8px 0}
.file-group{margin:10px 0}
.file-group h4{margin:0;font-size:16px}
.file-list{max-height:130px;overflow:auto;margin:4px 0 12px;padding-left:20px;overflow-wrap:anywhere}
.file-list small{display:block}
.file-row{display:flex;align-items:flex-start;justify-content:space-between;gap:8px}
.file-row > div{min-width:0}
.file-row .el-button{flex-shrink:0}
.file-error{color:var(--el-color-danger)}
.attachment-note{font-size:15px;color:#536780}
.upload-progress{margin:12px 0}
.upload-progress p{margin-bottom:6px}
</style>
