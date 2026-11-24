<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { UploadFilled, Document, Refresh } from '@element-plus/icons-vue'
import { api } from '../api'
import { useAuth } from '../stores/auth'
import {
  activeImport, canRetryImport, importStage, mergeImportProgress,
  stageLabel, stageStatusText, taskImportProgress, taskStatusText, useImportProgress,
} from '../useImportProgress'
import type { ImportProgress, ImportTask } from '../useImportProgress'
import type { ImportFile, ImportResult } from '../importUpload'
import { importFileLabel } from '../importUpload'
import ImportDrawer from './ImportDrawer.vue'
import KnowledgeGrants from './KnowledgeGrants.vue'

type Category = { id: string; name: string }
type GrantProps = InstanceType<typeof KnowledgeGrants>['$props']
type DocumentFormat = 'pdf' | 'docx' | 'md' | 'txt'
type Publication = 'published' | 'unpublished'
type GrantLabel = GrantProps['grants'][number] & { label: string | null }
type LedgerItem = {
  id: string; title: string; category_id: string; enabled: boolean; active_revision_id: string | null; synthetic: boolean
  display_revision_id?: string | null; display_format?: DocumentFormat | null; processing_status?: string | null
  publication_status?: Publication; updated_at?: string | null; grant_labels?: GrantLabel[]
}
type LedgerFilters = { title: string; format: DocumentFormat | ''; enabled: 'true' | 'false' | ''; publication_status: Publication | '' }
type BatchItem = ImportResult['items'][number] & { snapshot?: ImportTask; unavailable?: boolean }

const auth=useAuth(), manager=computed(()=>auth.has('knowledge.write')||auth.has('knowledge.manage_all'))
const mode=ref(manager.value?'manage':'read'), bases=ref<Category[]>([]), base=ref('default'), items=ref<LedgerItem[]>([])
const emptyFilters: LedgerFilters = { title: '', format: '', enabled: '', publication_status: '' }
const filterDraft = ref<LedgerFilters>({ ...emptyFilters })
const appliedFilters = ref<LedgerFilters>({ ...emptyFilters })
const filtering = computed(() => mode.value === 'manage' && Object.values(appliedFilters.value).some(Boolean))
const documentFormats: DocumentFormat[] = ['pdf', 'docx', 'md', 'txt']
const updatedTime = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
})
const stageClock = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
})
const stageDate = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
})
const stageTag = { running: 'primary', completed: 'success', failed: 'danger', cancelled: 'info', interrupted: 'warning' } as const
const selected=ref<any>(null), revisionId=ref(''), drawer=ref(false), busy=ref(false)
const layout=ref<'cards'|'table'>('cards')
const batch=ref<BatchItem[]>([]), batchErrors=ref<ImportResult['errors']>([]), taskAction=ref('')
const batchExcluded = ref<Pick<ImportFile, 'path' | 'error'>[]>([])
const grantDraft=ref<{ id: string; rowVersion: number; principals: GrantProps['principals']; grants: GrantProps['grants'] }>()
const savingGrants=ref(false), editOpen=ref(false), edited=ref<any[]>([]), reading=ref(''), readOpen=ref(false)
const revision=computed(()=>selected.value?.revisions.find((r:any)=>r.id===revisionId.value))
const job=computed<ImportTask|undefined>(()=>revision.value?.job)
const ingestionProgress = computed(() => job.value && taskImportProgress(job.value))
const missingRevisionImage = computed(() => !revision.value?.provenance_revision_id &&
  missingMarkdownImage(job.value, revision.value?.filename))
const missingMarkdownImageHelp = '请核对正文中的图片路径，再选择包含 Markdown 和同级 images 的文件夹重新导入。'
const progress=useImportProgress(applySnapshot, applyProgress)
let selectionRequest=0, listRequest=0
let batchRequest: AbortController | undefined
let batchTimer: ReturnType<typeof setTimeout> | undefined
let disposed = false

async function run(action:()=>Promise<void>){busy.value=true;try{await action()}catch(e:any){ElMessage.error(e.message)}finally{busy.value=false}}
async function refresh(){
  const request = ++listRequest
  const params = new URLSearchParams({ mode: mode.value })
  if (base.value) params.set('category_id', base.value)
  if (mode.value === 'manage') {
    for (const [name, value] of Object.entries(appliedFilters.value)) {
      if (value) params.set(name, value)
    }
  }
  const listing = await api<LedgerItem[]>(`/knowledge?${params}`)
  if (request === listRequest) items.value = listing
}
function categoryName(id: string){return bases.value.find(category=>category.id===id)?.name ?? '未知'}
function publicationLabel(item: LedgerItem) {
  return (item.publication_status ?? (item.active_revision_id ? 'published' : 'unpublished')) === 'published' ? '已发布' : '待发布'
}
function processingLabel(item: LedgerItem) {
  return item.processing_status ? taskStatusText[item.processing_status] ?? item.processing_status : '暂无记录'
}
function updatedLabel(timestamp?: string | null) {
  const time = timestamp ? Date.parse(timestamp) : NaN
  return Number.isFinite(time) ? updatedTime.format(time) : '未知'
}
function stageTimeLabel(timestamp: string, full=false) {
  const time = Date.parse(timestamp)
  if (!Number.isFinite(time)) return '未记录'
  return full ? `${stageDate.format(time)}（北京时间）` : stageClock.format(time)
}
function grantLabels(labels?: GrantLabel[]) {
  if (!labels) return '未知'
  if (!labels.length) return '未配置'
  const kinds = { department: '部门', role: '角色', user: '个人' }
  return labels.map(grant => grant.kind === 'global'
    ? grant.label || '全局'
    : `${kinds[grant.kind]} · ${grant.label || grant.subject_id || '未知'}`).join('、')
}
function changeListing(){
  selectionRequest++
  selected.value=null
  items.value=[]
  void run(refresh)
}
function applyFilters() {
  appliedFilters.value = { ...filterDraft.value, title: filterDraft.value.title.trim() }
  changeListing()
}
function resetFilters() {
  filterDraft.value = { ...emptyFilters }
  applyFilters()
}
async function categoryAction(action:'create'|'rename'|'delete'){
  try{
    if(action==='delete'){
      await ElMessageBox.confirm('确认删除当前空分类？','删除分类')
      await api('/categories/'+base.value,{method:'DELETE'});base.value='default'
    }else{
      const {value}=await ElMessageBox.prompt('分类名称',action==='create'?'新增分类':'修改分类',{inputValue:action==='rename'?bases.value.find(b=>b.id===base.value)?.name:'',inputValidator:(v:string)=>!!v?.trim()&&v.length<=80||'请输入1～80个字符'})
      const item=await api('/categories'+(action==='rename'?'/'+base.value:''),{method:action==='rename'?'PUT':'POST',body:JSON.stringify({name:value.trim()})})
      base.value=item.id
    }
    bases.value=await api('/categories');selectionRequest++;selected.value=null;await refresh()
  }catch(error:any){if(error instanceof Error)ElMessage.error(error.message)}
}
async function downloadAsset(name:string){await run(async()=>{
  const response=await fetch(`/api/v1/knowledge/${selected.value.id}/revisions/${revisionId.value}/assets/${encodeURIComponent(name)}`,{headers:{Authorization:`Bearer ${sessionStorage.getItem('hub-token')}`}})
  if(!response.ok)throw new Error('附件不可访问')
  const url=URL.createObjectURL(await response.blob()),anchor=document.createElement('a');anchor.href=url;anchor.download=name;anchor.click();setTimeout(()=>URL.revokeObjectURL(url),1000)
})}
async function open(id:string, preferredRevision=revisionId.value){
  const request=++selectionRequest
  const detail=await api(`/knowledge/${id}`)
  if(request!==selectionRequest)return
  selected.value=detail
  revisionId.value=detail.revisions.some((r:any)=>r.id===preferredRevision)?preferredRevision:detail.revisions[0]?.id||''
}
function stopBatchPoll(){
  batchRequest?.abort()
  clearTimeout(batchTimer)
}
function needsSnapshot(task?: ImportTask) {
  return !task || activeImport(task) || (task.status === 'cancelled' && !canRetryImport(task))
}
function missingMarkdownImage(task?: ImportTask, path?: string) {
  return task?.status === 'failed' && task.error_code === 'IMAGE_NOT_FOUND' &&
    /\.md$/i.test(path ?? task.result?.relative_path ?? '')
}
function applyProgress(taskId: string, update: ImportProgress) {
  const current = job.value
  if (current?.task_id !== taskId || current.attempt_id !== update.attempt_id) return
  current.result = {
    ...current.result,
    ingestion_progress: mergeImportProgress(taskImportProgress(current), update),
  }
  if (current.status === 'queued' && update.stages.length) current.status = 'running'
}
function applySnapshot(snapshot: ImportTask) {
  const current = job.value
  if (current?.task_id === snapshot.task_id && current.attempt_id === snapshot.attempt_id &&
    activeImport(snapshot) && (!activeImport(current) || (current.status === 'running' && snapshot.status === 'queued'))) return
  const item = batch.value.find(entry => entry.job_id === snapshot.task_id)
  if (item) {
    item.snapshot = snapshot
    item.unavailable = false
  }
  if (mode.value === 'manage' && snapshot.revision_id) {
    const entry = items.value.find(row => row.display_revision_id === snapshot.revision_id)
    if (entry) entry.processing_status = snapshot.status
  }
  if (current?.task_id !== snapshot.task_id) return
  const refreshRevision = current.attempt_id !== snapshot.attempt_id ||
    (!activeImport(snapshot) && (current.status !== snapshot.status || current.phase !== snapshot.phase))
  const savedProgress = mergeImportProgress(
    current.attempt_id === snapshot.attempt_id ? taskImportProgress(current) : undefined,
    taskImportProgress(snapshot),
  )
  Object.assign(current, snapshot, {
    result: savedProgress ? { ...snapshot.result, ingestion_progress: savedProgress } : snapshot.result,
  })
  if (refreshRevision) {
    const request = selectionRequest
    void api(`/knowledge/${selected.value.id}`).then(detail => {
      if (request === selectionRequest && job.value?.attempt_id === snapshot.attempt_id && job.value.status === snapshot.status) {
        selected.value = detail
      }
    }).catch(() => {})
  }
}
async function pollBatch(force=false) {
  if (disposed) return
  stopBatchPoll()
  const controller = new AbortController()
  batchRequest = controller
  const entries = batch.value.filter(item => force || needsSnapshot(item.snapshot))
  await Promise.all(entries.map(async item => {
    try {
      const snapshot = await api<ImportTask>(`/tasks/${item.job_id}`, { signal: controller.signal })
      if (!controller.signal.aborted) applySnapshot(snapshot)
    } catch {
      if (!controller.signal.aborted) item.unavailable = true
    }
  }))
  if (!controller.signal.aborted && batch.value.some(item => needsSnapshot(item.snapshot) && !item.unavailable)) {
    batchTimer = setTimeout(pollBatch, 4000)
  }
}
function acceptedImport(result: ImportResult, excluded: Pick<ImportFile, 'path' | 'error'>[]) {
  stopBatchPoll()
  batch.value = result.items
  batchErrors.value = result.errors
  batchExcluded.value = excluded
  void pollBatch()
  void run(refresh)
}
async function changeTask(task: ImportTask, action: 'cancel' | 'retry') {
  if (taskAction.value) return
  taskAction.value = task.task_id
  stopBatchPoll()
  if (job.value?.task_id === task.task_id) progress.stop()
  try {
    const snapshot = await api<ImportTask>(`/tasks/${task.task_id}/${action}`, { method: 'POST' })
    applySnapshot(snapshot)
    ElMessage.success(action === 'retry' ? '已提交重试' : snapshot.status === 'cancelled' ? '已取消' : '任务已结束')
  } catch (error) {
    ElMessage.error((error as Error).message)
  } finally {
    taskAction.value = ''
    if (!disposed && job.value?.task_id === task.task_id && job.value.attempt_id === task.attempt_id) {
      progress.start(job.value)
    }
    void pollBatch()
  }
}
async function refreshTask() {
  const current = job.value
  if (!current) return
  const { task_id: id, attempt_id: attempt } = current
  await run(async () => {
    const snapshot = await api<ImportTask>(`/tasks/${id}`)
    if (job.value?.task_id !== id || job.value.attempt_id !== attempt) return
    applySnapshot(snapshot)
    progress.start(job.value)
  })
}
watch([() => job.value?.task_id, () => job.value?.attempt_id], () => {
  if (job.value) progress.start(job.value)
  else progress.stop()
})
onUnmounted(() => {
  disposed = true
  stopBatchPoll()
})
async function publish(){await run(async()=>{await api(`/knowledge/${selected.value.id}/publish`,{method:'POST',body:JSON.stringify({revision_id:revisionId.value,expected_row_version:selected.value.row_version})});await open(selected.value.id);await refresh();ElMessage.success('已发布；普通阅读仍以授权为准')})}
async function toggle(){await run(async()=>{await api(`/knowledge/${selected.value.id}`,{method:'PUT',body:JSON.stringify({title:selected.value.title,enabled:!selected.value.enabled,expected_row_version:selected.value.row_version})});await open(selected.value.id);await refresh()})}
async function rename(){try{const {value}=await ElMessageBox.prompt('输入知识显示标题','修改标题',{inputValue:selected.value.title,inputValidator:(v:string)=>!!v?.trim()&&v.length<=160||'请输入 1～160 个字符'});await run(async()=>{await api(`/knowledge/${selected.value.id}`,{method:'PUT',body:JSON.stringify({title:value.trim(),enabled:selected.value.enabled,expected_row_version:selected.value.row_version})});await open(selected.value.id);await refresh()})}catch{}}
async function remove(){try{await ElMessageBox.confirm('逻辑删除后普通用户将无法读取此知识。确认删除？','删除知识',{type:'warning'});await run(async()=>{await api(`/knowledge/${selected.value.id}`,{method:'DELETE'});selected.value=null;await refresh()})}catch{}}
async function grantDialog(){
  const { id, row_version, grants } = selected.value
  await run(async()=>{
    const principals = await api<GrantProps['principals']>('/knowledge/principals')
    if (selected.value?.id === id) grantDraft.value = { id, rowVersion: row_version, principals, grants }
  })
}
async function saveGrants(grants: GrantProps['grants']) {
  if (!grantDraft.value || savingGrants.value) return
  const { id, rowVersion } = grantDraft.value
  savingGrants.value = true
  try {
    await api(`/knowledge/${id}/grants`, {
      method:'PUT', body:JSON.stringify({ grants, expected_row_version: rowVersion }),
    })
    grantDraft.value = undefined
    ElMessage.success('授权已更新')
    await Promise.all([refresh(), selected.value?.id === id ? open(id) : Promise.resolve()])
  } catch (error) {
    ElMessage.error((error as Error).message)
  } finally {
    savingGrants.value = false
  }
}
function edit(){edited.value=revision.value.chunks.map((c:any)=>({title_path:[...c.title_path],content:c.content}));editOpen.value=true}
function split(index:number){const c=edited.value[index], middle=c.content.indexOf('\n\n',Math.floor(c.content.length/3));if(middle<0){ElMessage.info('请先在正文中用空行标出分割位置');return}edited.value.splice(index,1,{...c,content:c.content.slice(0,middle)},{...c,content:c.content.slice(middle+2)})}
function merge(index:number){edited.value[index].content+='\n\n'+edited.value[index+1].content;edited.value.splice(index+1,1)}
async function saveEdit(){await run(async()=>{const result=await api(`/knowledge/${selected.value.id}/revisions`,{method:'POST',body:JSON.stringify({provenance_revision_id:revisionId.value,chunks:edited.value,expected_row_version:selected.value.row_version})});editOpen.value=false;await open(selected.value.id);revisionId.value=result.revision_id;await refresh();ElMessage.success('已创建维护修订，当前发布版本保持可用')})}
async function read(unitId:string,admin=false,original=false){await run(async()=>{
 const path=admin?`/knowledge/${unitId}/revisions/${revisionId.value}/preview`:`/knowledge/${unitId}/source`
 const response=await fetch('/api/v1'+path+'?view='+(original?'original':'normalized'),{headers:{Authorization:`Bearer ${sessionStorage.getItem('hub-token')}`}})
 if(!response.ok)throw new Error('当前无法读取此知识，请刷新权限或检查索引状态')
 if(original){const url=URL.createObjectURL(await response.blob()),link=document.createElement('a');link.href=url;link.download=admin?revision.value.filename:'document';link.click();URL.revokeObjectURL(url)}else{reading.value=await response.text();readOpen.value=true}
})}
onMounted(()=>run(async()=>{bases.value=await api('/categories');await refresh()}))
</script>

<template>
  <section class="knowledge-page">
    <div class="page-heading"><div><div class="eyebrow">KNOWLEDGE LIBRARY</div><h1>知识中心</h1><p>导入、维护与发布，让团队使用经过授权的知识。</p></div><el-button v-if="manager&&mode==='manage'" type="primary" size="large" @click="drawer=true"><el-icon><UploadFilled/></el-icon>&nbsp;导入知识</el-button></div>
    <div class="library-toolbar">
      <el-select v-model="base" aria-label="按分类筛选" class="category-filter" @change="changeListing">
        <el-option label="全部分类" value="" />
        <el-option v-for="category in bases" :key="category.id" :label="category.name" :value="category.id" />
      </el-select>
      <el-radio-group v-if="manager" v-model="mode" @change="changeListing">
        <el-radio-button value="manage">维护工作台</el-radio-button>
        <el-radio-button value="read">我可阅读的知识</el-radio-button>
      </el-radio-group>
      <el-radio-group v-model="layout" aria-label="查阅方式">
        <el-radio-button value="cards">卡片</el-radio-button>
        <el-radio-button value="table">列表</el-radio-button>
      </el-radio-group>
      <el-button :icon="Refresh" circle aria-label="刷新知识列表" @click="run(refresh)" />
    </div>
    <form v-if="mode==='manage'" class="ledger-filters" aria-label="台账筛选" @submit.prevent="applyFilters">
      <el-input v-model="filterDraft.title" aria-label="搜索文档名称" placeholder="搜索文档名称" maxlength="160" clearable />
      <el-select v-model="filterDraft.format" aria-label="按格式筛选" placeholder="全部格式">
        <el-option label="全部格式" value="" />
        <el-option v-for="format in documentFormats" :key="format" :label="format.toUpperCase()" :value="format" />
      </el-select>
      <el-select v-model="filterDraft.enabled" aria-label="按启停筛选" placeholder="全部启停状态">
        <el-option label="全部启停状态" value="" />
        <el-option label="启用" value="true" />
        <el-option label="停用" value="false" />
      </el-select>
      <el-select v-model="filterDraft.publication_status" aria-label="按发布筛选" placeholder="全部发布状态">
        <el-option label="全部发布状态" value="" />
        <el-option label="已发布" value="published" />
        <el-option label="待发布" value="unpublished" />
      </el-select>
      <el-button type="primary" native-type="submit">查询</el-button>
      <el-button @click="resetFilters">重置筛选</el-button>
    </form>
    <div v-if="manager" class="detail-actions"><el-button size="small" @click="categoryAction('create')">新增分类</el-button><el-button size="small" :disabled="!base" @click="categoryAction('rename')">修改分类</el-button><el-button size="small" :disabled="!base||base==='default'" @click="categoryAction('delete')">删除空分类</el-button></div>
    <el-alert v-if="mode==='manage'" title="索引完成后须手动发布并配置阅读授权。未发布修订仅供维护者预览。" type="info" :closable="false" show-icon/>
    <div v-if="mode==='manage' && batch.length" class="progress-panel">
      <div class="detail-heading">
        <strong>本批已受理 {{ batch.length }} 个文件</strong>
        <el-button text :disabled="!!taskAction" @click="pollBatch(true)">刷新任务</el-button>
      </div>
      <ul class="batch-task-list">
        <li v-for="item in batch" :key="item.job_id">
          <div>
            <el-button link type="primary" class="batch-filename" @click="run(()=>open(item.document_id,item.revision_id))">
              {{ importFileLabel(item, item.snapshot?.result?.relative_path || item.document_id) }}
            </el-button>
            <p v-if="item.snapshot" class="muted">
              {{ taskStatusText[item.snapshot.status] ?? item.snapshot.status }}
              <template v-if="importStage(item.snapshot)"> · {{ importStage(item.snapshot) }}</template>
              <template v-if="item.snapshot.status==='cancelled' && !canRetryImport(item.snapshot)"> · 等待 Worker 确认</template>
              <template v-if="['failed','interrupted'].includes(item.snapshot.status) && item.snapshot.result?.error_message"> · {{ item.snapshot.result.error_message }}</template>
            </p>
            <p v-if="missingMarkdownImage(item.snapshot, item.relative_path)" class="muted">{{ missingMarkdownImageHelp }}</p>
            <p v-if="item.unavailable" class="muted">暂未获取最新任务状态</p>
            <p v-else-if="!item.snapshot" class="muted">正在读取任务状态</p>
          </div>
          <div v-if="item.snapshot && !item.unavailable" class="task-actions">
            <el-button v-if="activeImport(item.snapshot)" text :disabled="!!taskAction" @click="changeTask(item.snapshot,'cancel')">取消任务</el-button>
            <el-button v-if="missingMarkdownImage(item.snapshot, item.relative_path)" text type="primary" @click="drawer=true">重新导入</el-button>
            <el-button v-else-if="canRetryImport(item.snapshot)" text type="primary" :disabled="!!taskAction" @click="changeTask(item.snapshot,'retry')">重试</el-button>
          </div>
        </li>
      </ul>
      <el-alert v-if="batchErrors.length || batchExcluded.length" title="未上传或未受理的文件" type="warning" :closable="false">
        <ul class="batch-errors">
          <li v-for="(entry,index) in batchExcluded" :key="'excluded-'+index">{{entry.path}} · {{entry.error}}</li>
          <li v-for="(error,index) in batchErrors" :key="index">{{importFileLabel(error, error.filename)}} · {{error.message}}</li>
        </ul>
      </el-alert>
    </div>
    <div class="library-grid" :class="{ 'table-layout': layout==='table' }">
      <div class="library-list">
        <el-table v-if="layout==='table' && items.length" :data="items" row-key="id" stripe>
          <el-table-column label="名称" min-width="180">
            <template #default="{row}"><el-button link type="primary" @click="mode==='manage'?run(()=>open(row.id)):read(row.id)">{{row.title}}</el-button></template>
          </el-table-column>
          <el-table-column label="文档编号" prop="id" min-width="138" show-overflow-tooltip />
          <el-table-column label="分类" min-width="115"><template #default="{row}">{{categoryName(row.category_id)}}</template></el-table-column>
          <el-table-column label="发布状态" min-width="95"><template #default="{row}">{{publicationLabel(row)}}</template></el-table-column>
          <el-table-column label="启停状态" min-width="95"><template #default="{row}">{{row.enabled?'启用':'停用'}}</template></el-table-column>
          <template v-if="mode==='manage'">
            <el-table-column label="格式" width="80"><template #default="{row}">{{row.display_format?.toUpperCase() || '未知'}}</template></el-table-column>
            <el-table-column label="最新修订" min-width="110"><template #default="{row}">{{processingLabel(row)}}</template></el-table-column>
            <el-table-column label="授权范围" min-width="155" show-overflow-tooltip><template #default="{row}">{{grantLabels(row.grant_labels)}}</template></el-table-column>
            <el-table-column label="更新时间（北京时间）" min-width="165"><template #default="{row}">{{updatedLabel(row.updated_at)}}</template></el-table-column>
          </template>
        </el-table>
        <template v-else-if="layout==='cards'">
          <button v-for="item in items" :key="item.id" type="button" class="knowledge-card"
            :class="{selected:selected?.id===item.id}" @click="mode==='manage'?run(()=>open(item.id)):read(item.id)">
            <div class="doc-icon"><el-icon><Document/></el-icon></div>
            <div class="knowledge-card-text">
              <h3>{{item.title}}</h3>
              <p>{{categoryName(item.category_id)}} · {{publicationLabel(item)}} · {{item.enabled?'启用':'停用'}}<span v-if="item.synthetic"> · 合成样例</span></p>
              <template v-if="mode==='manage'">
                <p>{{item.display_format?.toUpperCase() || '格式未知'}} · 最新修订 {{processingLabel(item)}}</p>
                <p class="card-grants" :title="grantLabels(item.grant_labels)">授权范围 {{grantLabels(item.grant_labels)}}</p>
                <p>更新时间 {{updatedLabel(item.updated_at)}}</p>
              </template>
              <p class="document-id">{{item.id}}</p>
            </div><span class="card-arrow" aria-hidden="true">›</span>
          </button>
        </template>
        <el-empty v-if="!items.length && !busy" :description="filtering?'未找到符合筛选条件的知识':mode==='manage'?'该分类暂无知识':'当前分类暂无已授权的知识'" />
      </div>
      <div v-if="selected&&mode==='manage'" class="knowledge-detail">
        <div class="detail-heading"><h2>{{selected.title}}</h2><el-tag :type="selected.enabled?'success':'info'">{{selected.enabled?'启用':'停用'}}</el-tag></div>
        <div class="detail-actions"><el-button @click="rename">修改标题</el-button><el-button @click="grantDialog" v-if="auth.has('knowledge.grant')">阅读授权</el-button><el-button @click="toggle">{{selected.enabled?'停用':'启用'}}</el-button><el-button type="danger" plain @click="remove">删除</el-button></div>
        <el-select v-model="revisionId" class="revision-select" aria-label="选择修订"><el-option v-for="(r,i) in selected.revisions" :key="r.id" :value="r.id" :label="`修订 ${selected.revisions.length-i} · ${taskStatusText[r.status]||r.status}${r.id===selected.active_revision_id?' · 当前发布':''}${r.provenance_revision_id?' · 人工维护版':''}`"/></el-select>
        <template v-if="revision && job">
        <div class="revision-state">
          <strong>{{revision.id===selected.active_revision_id?'当前发布版本':job.status==='completed'?'索引完成，待发布':taskStatusText[job.status]||job.status}}</strong>
          <small v-if="job.error_code && ['failed','interrupted'].includes(job.status)">{{job.result?.error_message||'本次执行未完成，请先核对结果再重试。'}}（{{job.error_code}}）</small>
          <small v-if="missingRevisionImage">{{ missingMarkdownImageHelp }}</small>
          <small>{{revision.chunks.length}} 个切片 · {{job.result?.relative_path || revision.filename}}</small>
        </div>
        <div class="detail-actions"><el-button v-if="revision.status==='ready'&&revision.id!==selected.active_revision_id" type="primary" :loading="busy" @click="publish">发布此修订</el-button><el-button v-if="revision.chunks.length" @click="edit">编辑 / 分割合并</el-button><el-button v-if="revision.chunks.length" @click="read(selected.id,true)">管理预览</el-button><el-button @click="read(selected.id,true,true)">下载原文</el-button></div>
        <div class="progress-panel">
          <div class="detail-heading">
            <strong>处理进度</strong>
            <el-button text :disabled="!!taskAction" @click="refreshTask">刷新进度</el-button>
          </div>
          <p v-if="progress.state.value==='connecting'" class="muted">正在连接进度服务…</p>
          <p v-if="progress.state.value==='snapshot' && activeImport(job)" class="muted">通过任务快照更新进度</p>
          <p v-if="progress.state.value==='unavailable'" class="muted">暂未获取实时进度</p>
          <p v-if="job.status==='cancelled' && !canRetryImport(job)" class="muted">等待 Worker 确认取消后可重试。</p>
          <table v-if="ingestionProgress?.stages.length" class="stage-table" aria-label="导入阶段进度，时间为北京时间">
            <thead><tr><th scope="col">节点</th><th scope="col">状态</th><th scope="col">完成时间</th></tr></thead>
            <tbody>
              <tr v-for="stage in ingestionProgress.stages" :key="stage.node">
                <th scope="row">
                  {{ stageLabel(stage.node) }}
                  <small v-if="stage.node==='process_markdown_images' && ingestionProgress.images" class="muted">
                    已处理 {{ ingestionProgress.images.processed }} / {{ ingestionProgress.images.total }} 张
                    <br />描述成功 {{ ingestionProgress.images.described }} · 失败 {{ ingestionProgress.images.failed }}
                  </small>
                </th>
                <td>
                  <el-tag size="small" effect="light" :type="stageTag[stage.status]">
                    {{ stageStatusText[stage.status] }}
                  </el-tag>
                  <small v-if="stage.status==='running' && stage.started_at" class="muted">
                    开始于 <time :datetime="stage.started_at" :title="stageTimeLabel(stage.started_at,true)">{{ stageTimeLabel(stage.started_at) }}</time>
                  </small>
                </td>
                <td>
                  <time v-if="stage.finished_at" :datetime="stage.finished_at" :title="stageTimeLabel(stage.finished_at,true)">
                    {{ stageTimeLabel(stage.finished_at) }}
                  </time>
                  <span v-else class="muted">{{ stage.status==='running'?'未完成':'未记录' }}</span>
                </td>
              </tr>
            </tbody>
          </table>
          <p v-else-if="job.status==='queued'" class="muted">等待执行</p>
          <p v-else class="muted">
            <template v-if="importStage(job)">最近记录阶段 · {{ importStage(job) }} · </template>完成时间未记录
          </p>
          <div v-if="activeImport(job) || canRetryImport(job)" class="detail-actions">
            <el-button v-if="activeImport(job)" :disabled="!!taskAction" @click="changeTask(job,'cancel')">取消任务</el-button>
            <el-button v-if="missingRevisionImage" type="primary" @click="drawer=true">重新导入</el-button>
            <el-button v-else-if="canRetryImport(job)" :disabled="!!taskAction" @click="changeTask(job,'retry')">重试处理</el-button>
          </div>
        </div>
        <div v-if="revision.warnings?.length" class="detail-actions">
          <el-alert type="warning" :closable="false" show-icon title="部分图片未生成描述">
            <ul><li v-for="warning in revision.warnings" :key="warning">{{warning}}</li></ul>
          </el-alert>
        </div>
        <div v-if="revision.images?.length" class="detail-actions"><span>解析附件：</span><el-button v-for="name in revision.images" :key="name" text @click="downloadAsset(name)">{{name}}</el-button></div><div class="chunk-preview" v-for="c in revision.chunks" :key="c.id"><small>切片 {{c.chunk_index+1}} <span v-if="c.title_path.length">· {{c.title_path.join(' / ')}}</span></small><pre>{{c.content}}</pre></div></template>
      </div><div v-else-if="mode==='manage'" class="knowledge-detail placeholder"><el-icon><Document/></el-icon><h3>选择一份知识</h3><p>查看修订、索引进度与阅读授权</p></div>
    </div>
    <ImportDrawer v-model="drawer" :category-id="base || 'default'" :category-name="categoryName(base || 'default')" @accepted="acceptedImport" />
    <KnowledgeGrants v-if="grantDraft" :principals="grantDraft.principals" :grants="grantDraft.grants"
      :saving="savingGrants" @close="grantDraft=undefined" @save="saveGrants" />
    <el-dialog v-model="editOpen" title="创建维护修订" class="chunk-edit-dialog" width="min(780px, calc(100vw - 24px))" align-center>
      <el-alert class="chunk-edit-notice" title="保存后生成新修订并重新索引。核验完成后仍需手动发布。" :closable="false" />
      <div class="chunk-edit-list">
        <div v-for="(c,i) in edited" :key="i" class="edit-chunk">
          <div class="detail-heading">
            <strong>切片 {{i+1}}</strong>
            <div>
              <el-button text @click="split(i)">按空行分割</el-button>
              <el-button v-if="i<edited.length-1" text @click="merge(i)">与下一片合并</el-button>
              <el-button v-if="edited.length>1" text type="danger" @click="edited.splice(i,1)">移除</el-button>
            </div>
          </div>
          <el-input v-model="c.content" type="textarea" :rows="7" />
        </div>
      </div>
      <template #footer>
        <el-button @click="editOpen=false">取消</el-button>
        <el-button type="primary" :loading="busy" @click="saveEdit">保存为新修订</el-button>
      </template>
    </el-dialog>
    <el-dialog v-model="readOpen" title="知识正文" width="780px"><pre class="reading">{{reading}}</pre></el-dialog>
  </section>
</template>

<style scoped>
.library-toolbar,.detail-actions,.detail-heading{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.library-toolbar{margin:26px 0 18px}
.category-filter{width:180px}
.ledger-filters{display:flex;align-items:center;flex-wrap:wrap;gap:10px;margin-bottom:18px}
.ledger-filters .el-input{width:210px}
.ledger-filters .el-select{width:140px}
.ledger-filters .el-button{margin-left:0}
.library-grid{display:grid;grid-template-columns:minmax(280px,0.8fr) minmax(400px,1.4fr);gap:22px;margin-top:22px;align-items:start}
.library-grid.table-layout{grid-template-columns:minmax(0,1fr)}
.library-list{min-width:0}
.knowledge-card{display:flex;gap:14px;align-items:center;width:100%;text-align:left;color:inherit;background:white;border:1px solid #e2e8f0;border-radius:12px;padding:20px;margin-bottom:12px;cursor:pointer}
.knowledge-card:hover,.knowledge-card.selected{border-color:#4f6bf2;background:#f5f7ff}
.knowledge-card h3{margin:0 0 8px;font-size:17px;overflow-wrap:anywhere}
.knowledge-card-text{min-width:0}
.knowledge-card p{margin:0;color:#596b83;font-size:14px;line-height:1.65;overflow-wrap:anywhere}
.knowledge-card .card-grants{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.knowledge-card .document-id{margin-top:5px}
.doc-icon{font-size:23px;color:#4964de;background:#edf1ff;padding:13px;border-radius:10px}
.card-arrow{margin-left:auto;color:#9da9bf}
.knowledge-detail{background:white;border:1px solid #e2e8f0;border-radius:14px;padding:25px;min-width:0}
.detail-heading{justify-content:space-between}
.detail-heading h2{font-size:20px;margin:0 0 16px}
.detail-actions{margin:12px 0}
.detail-actions .el-button{margin-left:0}
.revision-select{width:100%;margin-top:16px}
.revision-state{background:#f5f8fc;padding:18px;margin:15px 0;border-radius:8px;overflow-wrap:anywhere}
.revision-state small{display:block;color:#596b83;margin-top:8px}
.chunk-preview{border-top:1px solid #e9edf3;margin-top:20px;padding-top:18px}
.chunk-preview small{color:#66758b}
.chunk-preview pre,.reading{white-space:pre-wrap;overflow-wrap:anywhere;font-family:inherit;line-height:1.8;font-size:16px}
.progress-panel{border:1px solid #e3eaf5;background:white;padding:15px;border-radius:9px;margin-top:20px}
.stage-table{width:100%;border-collapse:collapse;font-size:15px;text-align:left}
.stage-table th,.stage-table td{padding:8px 6px;vertical-align:top;border-bottom:1px solid #edf1f6}
.stage-table thead th{color:#596b83;font-weight:500}
.stage-table tbody th{font-weight:500}
.stage-table small{display:block;margin-top:4px;font-weight:400}
.stage-table time{white-space:nowrap;font-variant-numeric:tabular-nums}
.batch-task-list{list-style:none;margin:0;padding:0;max-height:280px;overflow:auto}
.batch-task-list li{display:flex;justify-content:space-between;gap:16px;align-items:center;padding:8px 0;border-top:1px solid #edf1f6}
.batch-task-list li > div:first-child{min-width:0;overflow-wrap:anywhere}
.batch-filename{white-space:normal;text-align:left;line-height:1.5;height:auto}
.batch-errors{margin:0;padding-left:18px;overflow-wrap:anywhere}
.task-actions{flex:none}
.muted,.placeholder p{font-size:14px;color:#596b83}
.placeholder{text-align:center;padding:90px 25px;color:#7d8ca5}
.placeholder>.el-icon{font-size:40px}
:global(.el-dialog.chunk-edit-dialog){
  display:flex;
  flex-direction:column;
  max-height:calc(100vh - 24px);
  max-height:calc(100dvh - 24px);
}
:global(.chunk-edit-dialog > .el-dialog__header),
:global(.chunk-edit-dialog > .el-dialog__footer){flex:none}
:global(.chunk-edit-dialog > .el-dialog__body){
  display:flex;
  flex:1 1 auto;
  flex-direction:column;
  min-height:0;
}
.chunk-edit-notice{flex:none}
.chunk-edit-list{
  min-height:0;
  margin-top:12px;
  padding-bottom:4px;
  overflow-y:auto;
  overscroll-behavior-y:contain;
}
.edit-chunk + .edit-chunk{margin-top:22px}
.reading{max-height:65vh;overflow:auto}
@media(max-width:1100px){.library-grid{grid-template-columns:minmax(0,1fr)}}
</style>

