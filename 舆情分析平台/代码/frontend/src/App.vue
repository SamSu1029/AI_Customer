<script setup>
import { ref,computed,nextTick,onMounted,onBeforeUnmount,watch } from 'vue'
import Chart from './Chart.vue'
import InvestigationPanel from './InvestigationPanel.vue'
const user=ref(null),role=ref('analyst'),password=ref('Demo2026!'),page=ref('dashboard'),error=ref(''),toast=ref(''),busy=ref(false),task=ref(null)
const topicId=ref('T001'),topics=ref([]),settings=ref(null),run=ref(null),alerts=ref([]),reports=ref([]),selectedReport=ref(null)
const modelBudget=ref({})
const budgetFields=[
 {key:'max_calls',label:'请求次数上限',max:40},
 {key:'max_input_tokens',label:'输入 token 上限',max:80000},
 {key:'max_output_tokens',label:'输出 token 上限',max:20000}
]
const eventId=ref(''),detail=ref(null),evidence=ref(null),filter=ref({source_type:'',sentiment:'',risk_level:'',start:'',end:''}),items=ref([]),total=ref(0),listPage=ref(1)
const mode=ref('mock/fixture'),start=ref('2026-11-20T09:00'),end=ref('2026-11-20T11:00'),reviewLevel=ref('S'),note=ref(''),refs=ref('M12'),toState=ref('verified'),draftText=ref('')
const keywords=ref(''),exclusions=ref(''),newTopicName=ref(''),topicName=ref('')
const nav=[['dashboard','◫','态势大盘'],['workbench','⌕','事件研判'],['reports','▤','报告中心'],['settings','⚙','监测配置']]
const title=computed(()=>nav.find(n=>n[0]===page.value)?.[2])
const analyst=computed(()=>user.value?.role==='analyst'),pr=computed(()=>user.value?.role==='pr'),admin=computed(()=>user.value?.role==='admin')
const draftId=ref(''),draftEditor=ref(null),reportInvestigation=ref(null)
const selectedDraft=computed(()=>detail.value?.drafts?.find(d=>d.id===draftId.value))
const eventScope=computed(()=>detail.value?.event.id===eventId.value ? detail.value : null)
const reportChoice=computed(()=>{
 const choice=reportInvestigation.value
 return analyst.value&&choice?.event_id===eventId.value&&choice?.run_id===eventScope.value?.run_id ? choice : null
})
let eventRequest=0
const period=computed(()=>run.value?.results?.topic?.period||{})
const currentEvents=computed(()=>Object.values(run.value?.results?.events||{}))
const selectedAnalysis=computed(()=>detail.value?.analysis)
const currentRisk=computed(()=>selectedAnalysis.value?.risk||currentEvents.value[0]?.risk||{})
const percent=x=>x==null?'—':(x*100).toFixed(2)+'%'
const time=x=>x?new Date(x).toLocaleString('zh-CN',{hour12:false,timeZone:'Asia/Shanghai'}):'—'
const shortTime=x=>x?new Date(x).toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit',hour12:false,timeZone:'Asia/Shanghai'}):''
const key=()=>crypto.randomUUID()
const emotion={positive:'正向',neutral:'中性',negative:'负向',unknown:'待研判'}
const disposition={tracking:'跟踪',verified:'已核实',refuting:'辟谣处理',ignored:'忽略'}
async function api(path,method='GET',body,{signal}={}){
 const session=user.value
 const r=await fetch('/api'+path,{method,signal,credentials:'same-origin',headers:{'Content-Type':'application/json','X-CSRF-Token':session?.csrf||''},body:body===undefined?undefined:JSON.stringify(body)})
 const data=await r.json().catch(e=>{if(e.name==='AbortError')throw e;return null})
 if(!r.ok){
  if(r.status===401&&session===user.value)user.value=null
  throw Object.assign(new Error(data?.message||(data?.detail&&JSON.stringify(data.detail))||r.statusText||`HTTP ${r.status}`),{code:data?.code,status:r.status})
 }
 if(data===null)throw new Error('服务器返回了无法读取的响应')
 return data
}
async function guarded(fn){error.value='';busy.value=true;try{return await fn()}catch(e){error.value=e.message}finally{busy.value=false}}
async function login(){await guarded(async()=>{user.value=await api('/auth/login','POST',{username:role.value,password:password.value});await refresh()})}
async function logout(){await guarded(async()=>{await api('/auth/logout','POST',{});user.value=null})}
async function pollJob(response){
 task.value={id:response.job_id,status:'queued',stage:'排队'}
 for(let i=0;i<600;i++){
  const j=await api('/jobs/'+response.job_id);task.value=j
  if(j.status==='failed')throw new Error(j.error_message||j.error_code)
  if(['succeeded','partial'].includes(j.status)){if(j.status==='partial')toast.value='任务部分完成，请检查未分析内容和错误';return j}
  await new Promise(r=>setTimeout(r,1000))
 }
 throw new Error('任务仍在运行，可查看运行记录。没有将其标记为成功。')
}
async function refresh(){
 const requestedTopic=topicId.value,session=user.value
 const values=await Promise.all([api('/topics'),api('/settings'),api('/dashboard?topic_id='+requestedTopic),api('/alerts'),api('/reports')])
 if(requestedTopic!==topicId.value||session!==user.value)return
 topics.value=values[0];settings.value=values[1];run.value=values[2].empty?null:values[2];alerts.value=values[3];reports.value=values[4]
 const t=topics.value.find(x=>x.id===topicId.value);if(t){keywords.value=t.include_any.join('、');exclusions.value=t.exclude_any.join('、');topicName.value=t.name}
 if(!currentEvents.value.some(e=>e.id===eventId.value))eventId.value=currentEvents.value[0]?.id||''
 await loadEvent()
 if(requestedTopic===topicId.value&&session===user.value)await loadItems()
}
function selectDraft(id){
 draftId.value=id
 draftText.value=selectedDraft.value?.body.paragraphs.map(p=>p.text).join('\n')||''
}
async function loadEvent(preferredDraftId=''){
 const id=eventId.value,session=user.value,request=++eventRequest
 if(!id||!session)return
 const current=()=>request===eventRequest&&id===eventId.value&&session===user.value
 let value
 try{value=await api('/events/'+id)}catch(e){if(current())throw e;return}
 if(!current()||value.event.id!==id)return
 detail.value=value
 if(preferredDraftId&&value.drafts.some(d=>d.id===preferredDraftId))selectDraft(preferredDraftId)
 else if(!selectedDraft.value)selectDraft(value.drafts.at(-1)?.id||'')
}
function selectEvent(id){
 eventId.value=id
 loadEvent().catch(e=>error.value=e.message)
}
async function loadItems(){
 if(!run.value){items.value=[];total.value=0;return}
 const q=new URLSearchParams({topic_id:topicId.value,run_id:run.value.id,page:listPage.value,page_size:10,...filter.value})
 const r=await api('/contents?'+q);items.value=r.items;total.value=r.total
}
async function analyze(){
 const [llm_mode,embedding_mode]=mode.value.split('/')
 await pollJob(await api('/topics/'+topicId.value+'/runs','POST',{start:start.value+':00+08:00',end:end.value+':00+08:00',llm_mode,embedding_mode,request_key:key()}))
 await refresh()
}
async function importDemo(name='raw'){await guarded(async()=>{
 const rows=await api('/fixtures/'+name);await pollJob(await api('/imports','POST',{topic_id:topicId.value,rows,request_key:key()}));await analyze();toast.value=name==='late'?'迟到样本已重算，历史报告保持原值':'模拟事件已完成分析'
})}
async function importFile(event){await guarded(async()=>{
 const file=event.target.files[0];if(!file)return
 if(file.size>10*1024*1024)throw new Error('文件最大10MB')
 const rows=(await file.text()).split(/\r?\n/).filter(s=>s.trim()).map(s=>JSON.parse(s))
 await pollJob(await api('/imports','POST',{topic_id:topicId.value,rows,request_key:key()}));await analyze()
})}
async function correction(){await guarded(async()=>{
 await api('/contents/'+evidence.value.id+'/correction','PATCH',{force_unique:!evidence.value.force_unique,reason:note.value||'人工检查原文后调整独立计数'})
 evidence.value=null;await analyze()
})}
async function performAction(type){await guarded(async()=>{
 if(!note.value.trim())throw new Error('请填写核实对象或操作理由')
 await api('/events/'+eventId.value+'/actions','POST',{type,run_id:detail.value.run_id,reason:note.value,evidence_ids:refs.value.split(/[,，\s]+/).filter(Boolean),request_key:key(),...(type==='risk_review'?{level:reviewLevel.value}:{from_state:detail.value.event.disposition,to_state:toState.value})})
 await refresh();toast.value='操作和证据已记录'
})}
async function draft(){await guarded(async()=>{
 const id=eventScope.value?.event.id
 if(!id)return
 const job=await pollJob(await api('/events/'+id+'/drafts','POST',{request_key:key()}))
 if(id===eventId.value)await loadEvent(job.result_ref.id)
})}
async function showAdoptedDraft({event_id,draft_id,created}){
 await guarded(async()=>{
  if(event_id!==eventId.value||page.value!=='workbench')return
  await loadEvent(draft_id)
  // A dashboard refresh can supersede the detail GET while adoption is in flight.
  if(event_id!==eventId.value||page.value!=='workbench')return
  if(!detail.value?.drafts.some(d=>d.id===draft_id))await loadEvent(draft_id)
  if(event_id!==eventId.value||page.value!=='workbench')return
  if(!detail.value?.drafts.some(d=>d.id===draft_id))throw new Error('草稿已采纳，暂时无法读取指定草稿，请刷新事件后查看。')
  selectDraft(draft_id)
  toast.value=created?'回应草稿已保存，待人工复核':'已打开此前采纳的回应草稿'
  await nextTick()
  draftEditor.value?.focus()
 })
}
async function saveDraft(review=false){await guarded(async()=>{
 const d=selectedDraft.value,id=eventId.value
 if(!d||!eventScope.value)return
 await api('/drafts/'+d.id,'PATCH',{updated_at:d.updated_at,...(review?{review:true}:{text:draftText.value})})
 if(id!==eventId.value)return
 await loadEvent(draftId.value===d.id?d.id:'');toast.value=review?'草稿已人工审核，未发布':'草稿已保存，需重新审核'
})}
async function createReport(kind='event'){await guarded(async()=>{
 const eventReport=kind==='event',choice=eventReport?reportChoice.value:null
 if(eventReport&&!eventScope.value)return
 const body={kind,run_id:choice?.run_id||run.value.id,event_id:eventReport?eventId.value:null,request_key:key()}
 if(choice)body.investigation_id=choice.id
 let queued
 try{queued=await api('/reports','POST',body)}catch(e){
  if(e.code==='STALE_INVESTIGATION')throw new Error('所选研判的依据已更新。请重新研判并选择新结果后再生成专项报告。')
  throw e
 }
 const result=await pollJob(queued)
 await refresh();selectedReport.value=await api('/reports/'+result.result_ref.id);page.value='reports'
})}
const agentModel=origin=>origin.agent_models?.join('、')||origin.agent_model||'未记录'
const usageText=usage=>`${usage.calls} 次请求 · 输入 ${usage.input_tokens} / 输出 ${usage.output_tokens} token${usage.known===false?'（含用量未知的预留）':''}`
async function openReport(r){await guarded(async()=>{selectedReport.value=await api('/reports/'+r.id)})}
async function reviewReport(){await guarded(async()=>{await api('/reports/'+selectedReport.value.id+'/review','POST',{});selectedReport.value=await api('/reports/'+selectedReport.value.id);await refresh()})}
async function download(fmt){await guarded(async()=>{
 await pollJob(await api('/reports/'+selectedReport.value.id+'/exports','POST',{format:fmt,request_key:key()}))
 selectedReport.value=await api('/reports/'+selectedReport.value.id)
 const a=document.createElement('a');a.href='/api/reports/'+selectedReport.value.id+'/files/'+fmt;a.download=selectedReport.value.id+'.'+fmt;a.click()
})}
async function saveTopic(){await guarded(async()=>{
 await api('/topics/'+topicId.value,'PATCH',{name:topicName.value,include_any:keywords.value.split(/[、,，\n]/).map(x=>x.trim()).filter(Boolean),exclude_any:exclusions.value.split(/[、,，\n]/).map(x=>x.trim()).filter(Boolean),aliases:topics.value.find(x=>x.id===topicId.value)?.aliases||{},active:true})
 await refresh();toast.value='词包已保存；重新分析后生效'
})}
async function addTopic(){await guarded(async()=>{
 const t=await api('/topics','POST',{name:newTopicName.value,include_any:[newTopicName.value],exclude_any:[],aliases:{},active:true})
 topicId.value=t.id;await refresh()
})}
async function saveSettings(){await guarded(async()=>{await api('/settings','PATCH',settings.value);await refresh();toast.value='监测配置已保存'})}
async function saveModelBudget(){await guarded(async()=>{
 const model={...modelBudget.value}
 if(!budgetFields.every(({key,max})=>Number.isInteger(model[key])&&model[key]>=1&&model[key]<=max)){
  throw new Error('请输入有效的预算整数')
 }
 const current=await api('/settings')
 const saved=await api('/settings','PATCH',{...current,model})
 settings.value.model=saved.model
 toast.value='模型预算已保存，新任务按新额度创建'
})}
const trend=computed(()=>({color:['#188b98','#e27262'],tooltip:{trigger:'axis'},legend:{bottom:0},grid:{left:38,right:24,top:24,bottom:48},xAxis:{type:'category',data:(run.value?.results.topic.hours||[]).map(x=>shortTime(x.hour)),boundaryGap:false,axisLine:{lineStyle:{color:'#bdcbd4'}}},yAxis:{type:'value',minInterval:1,splitLine:{lineStyle:{color:'#ecf0f3'}}},series:[{name:'独立内容',type:'line',smooth:true,symbolSize:8,areaStyle:{opacity:.09},data:(run.value?.results.topic.hours||[]).map(x=>x.unique)},{name:'负向',type:'line',smooth:true,symbolSize:7,data:(run.value?.results.topic.hours||[]).map(x=>x.negative)}]}))
const sentimentChart=computed(()=>({color:['#219985','#a5b6c3','#dd786b','#d8dfe5'],tooltip:{trigger:'item'},legend:{bottom:0},series:[{type:'pie',radius:['50%','74%'],center:['50%','43%'],label:{show:false},data:['positive','neutral','negative','unknown'].map(k=>({name:emotion[k],value:period.value[k]||0}))}]}))
const graph=computed(()=>({tooltip:{},series:[{type:'graph',layout:'force',roam:true,label:{show:true,fontSize:13},force:{repulsion:230},symbolSize:42,data:(selectedAnalysis.value?.entities||[]).map(n=>({...n,itemStyle:{color:n.type==='product'?'#188b98':'#3e628a'}})),links:(selectedAnalysis.value?.relations||[]).map(e=>({source:e.source,target:e.target})),lineStyle:{color:'#a9c4cc'}}]}))
const words=computed(()=>{const counts={};for(const x of run.value?.results.items||[])if(x.id===x.canonical_id)for(const w of ['发热','续航','核实','散热','说明','屏幕','售后','起火','失望','体验'])if(x.raw_text.includes(w))counts[w]=(counts[w]||0)+1;return Object.entries(counts).sort((a,b)=>b[1]-a[1])})
let timer
onMounted(async()=>{try{user.value=await api('/auth/me');await refresh()}catch{};timer=setInterval(async()=>{if(user.value&&!busy.value){try{alerts.value=await api('/alerts');const latest=await api('/dashboard?topic_id='+topicId.value);if(latest.id!==run.value?.id&&!latest.empty)await refresh()}catch{}}},2000)})
onBeforeUnmount(()=>{clearInterval(timer);eventRequest++})
watch([eventId,topicId,()=>user.value?.username],()=>{
 eventRequest++
 detail.value=null
 selectDraft('')
 reportInvestigation.value=null
},{flush:'sync'})
watch(()=>eventScope.value?.run_id,()=>{reportInvestigation.value=null},{flush:'sync'})
watch(budgetFields.map(field=>()=>settings.value?.model?.[field.key]),()=>{
 modelBudget.value={...settings.value?.model}
})
watch(()=>user.value?.username,()=>{modelBudget.value={...settings.value?.model}})
watch(filter,()=>{listPage.value=1;loadItems().catch(e=>error.value=e.message)},{deep:true})
</script>

<template>
 <div v-if="!user" class="login-shell">
  <div class="login-story"><div class="brand"><span class="brand-icon">澄</span>澄观 <small>OPINION INTELLIGENCE</small></div><p class="eyebrow">从声音，到有据可查的判断</p><h1>看见趋势。<br>理解争议。<br><em>回应有据。</em></h1><p>围绕一场产品发布争议，连接多源信息、观点研判与人工处置。</p><div class="login-tags"><span>四类模拟信源</span><span>来源可追溯</span><span>人工审核回应</span></div></div>
  <form class="login-card" @submit.prevent="login"><p class="eyebrow">本地演示工作台</p><h2>进入舆情研判</h2><p class="muted">选择角色，查看对应的分析与处置权限。</p><label>演示角色<select v-model="role"><option value="analyst">舆情分析师</option><option value="pr">公关运营</option><option value="admin">系统管理员</option></select></label><label>密码<input v-model="password" type="password" autocomplete="current-password"></label><button class="primary" :disabled="busy">登录工作台</button><p v-if="error" class="error">{{error}}</p><p class="fine">虚构品牌与数据 · 不接入真实平台 · 不自动发布回应</p></form>
 </div>
 <div v-else class="app-shell">
  <aside class="sidebar"><div class="brand"><span class="brand-icon">澄</span>澄观</div><p class="sidebar-caption">舆情研判工作台</p><nav><button v-for="n in nav" :key="n[0]" :class="{active:page===n[0]}" @click="page=n[0]"><span>{{n[1]}}</span>{{n[2]}}</button></nav><div class="sidebar-foot"><span class="pill soft">模拟数据环境</span><p>记录来源，保留不确定性。<br>每一次回应都由人确认。</p><div class="user-row"><span class="avatar">{{user.role==='analyst'?'析':user.role==='pr'?'公':'管'}}</span><div>{{{analyst:'舆情分析师',pr:'公关运营',admin:'系统管理员'}[user.role]}}<small>{{user.username}}</small></div><button class="logout" @click="logout">退出</button></div></div></aside>
  <main>
   <header class="topbar"><div class="breadcrumb">监测工作空间 <span>/</span> {{title}}</div><div class="top-controls"><select v-model="topicId" @change="guarded(refresh)"><option v-for="t in topics" :value="t.id">{{t.name}}</option></select><span class="mode-tag">{{run?run.llm_mode+' / '+run.embedding_mode:'尚未分析'}}</span></div></header>
   <div class="content">
    <div v-if="error" class="notice danger" role="alert"><b>操作未完成</b> {{error}}<button @click="error=''">关闭</button></div>
    <div v-if="toast" class="notice">{{toast}}<button @click="toast=''">关闭</button></div>
    <div v-if="task" class="taskbar"><span :class="['task-dot',task.status]"></span><b>{{{queued:'等待处理',running:'正在处理',succeeded:'处理完成',partial:'部分完成',failed:'处理失败'}[task.status]}}</b><span>{{task.stage}}</span><code>{{task.id}}</code><button v-if="['failed','partial'].includes(task.status)" @click="guarded(async()=>{await pollJob(await api('/jobs/'+task.id+'/retry','POST',{}));await refresh()})">重试任务</button></div>
    <div v-if="run?.results.errors.length" class="notice danger"><b>部分语义结果不可用</b><p v-for="e in run.results.errors">{{e.content_id}} · {{e.code}}</p></div>
    <section v-if="page==='dashboard'">
     <div class="page-heading"><div><p class="eyebrow">OVERVIEW / 样本内态势</p><h1>舆情态势大盘</h1><p class="muted">聚焦{{topics.find(t=>t.id===topicId)?.name}}，从变化中找到需要关注的信号。</p></div><div class="actions"><button @click="page='settings'">监测配置</button><button class="primary" :disabled="busy||!analyst" @click="importDemo()">载入演示事件</button></div></div>
     <div class="period-bar"><span>统计窗口</span><strong>{{run?time(run.start)+' — '+time(run.end):'2026/11/20 09:00 — 11:00'}}</strong><span class="muted">数据截至 {{time(run?.as_of)}}</span><span class="pill">{{run?'按发布时间统计':'等待导入'}}</span></div>
     <div class="stats"><article><span>原始声量</span><strong>{{period.raw??'—'}}<small>条</small></strong><p>保留各信源原始记录</p></article><article><span>独立内容</span><strong>{{period.unique??'—'}}<small>条</small></strong><p>清洗与近重复折叠后</p></article><article><span>全时段负面率</span><strong class="negative">{{percent(period.negative_rate)}}</strong><p>已知情感覆盖 {{percent(period.coverage)}}</p></article><article><span>当前事件风险</span><strong :class="'risk-'+currentRisk.effective_level">{{currentRisk.effective_level||'—'}} <small>{{currentRisk.score==null?'待分析':Number(currentRisk.score).toFixed(1)}}</small></strong><p>演示规则 · {{({complete:'数据完整',provisional:'暂估 · 需复核',unknown:'无法研判'})[currentRisk.risk_status]||'无结果'}}</p></article></div>
     <div class="dashboard-grid"><article class="panel trend-panel"><div class="panel-heading"><h2>声量与负向趋势</h2><span class="muted">按小时 · 去重口径</span></div><Chart :option="trend"/><div class="chart-note">负向小时增幅 <b>{{currentRisk.growth==null?(currentRisk.growth_label||'—'):percent(currentRisk.growth)}}</b><span>零基期不显示无限百分比</span></div></article><article class="panel"><div class="panel-heading"><h2>情感分布</h2><span class="muted">未知单列</span></div><Chart :option="sentimentChart"/></article><article class="panel"><div class="panel-heading"><h2>风险提醒</h2><span class="pill">{{alerts.length}} 条团队告警</span></div><div v-if="!alerts.length" class="empty">尚无告警，载入演示数据后查看。</div><p v-if="settings?.rules.station_enabled===false" class="muted">站内提醒已关闭，历史记录仍可在事件中查看。</p><button v-for="a in (settings?.rules.station_enabled===false?[]:alerts)" class="alert-row" @click="selectEvent(a.event_id);page='workbench'"><span :class="['risk-badge','risk-'+a.current_level]">{{a.current_level}}</span><div><b>{{a.reasons.join(' · ')||'本次无新增命中'}}</b><p>{{shortTime(a.bucket)}} · {{a.status==='open'?'待确认':'团队已确认'}}{{a.historical_revision?' · 历史修订':''}}</p></div><span>查看</span></button></article><article class="panel"><div class="panel-heading"><h2>样本关注词</h2><span class="muted">词频不等于观点</span></div><div class="word-cloud"><span v-for="[word,count] in words" :style="{fontSize:(17+count*2)+'px'}">{{word}}<sup>{{count}}</sup></span><span v-if="!words.length">等待数据</span></div></article></div>
     <p class="footnote">本页仅覆盖导入样本，不代表真实全网声量。SimHash不用于判定水军，时间先后不代表传播因果。</p>
    </section>
    <section v-if="page==='workbench'">
     <div class="page-heading"><div><p class="eyebrow">INVESTIGATION / 证据优先</p><h1>事件研判工作台</h1></div><div class="actions wrap"><select :value="eventId" aria-label="当前事件" @change="selectEvent($event.target.value)"><option v-for="e in currentEvents" :key="e.id" :value="e.id">{{e.title}}</option></select><button class="primary" :disabled="busy||!analyst||!run||!eventScope" @click="createReport()">生成专项报告</button></div></div>
     <InvestigationPanel v-if="eventScope" :key="user.username+':'+eventId"
      :api="api" :event-id="eventId" :run-id="eventScope.run_id" :topic-id="topicId"
      :base-run="run?.id===eventScope.run_id?run:null" :role="user.role"
      :settings="settings?.model" :selected-report-id="reportChoice?.id"
      @adopted="showAdoptedDraft" @choose-report="reportInvestigation=$event"/>
     <div v-if="reportChoice" class="notice">事件专项将采用「{{reportChoice.question}}」 · {{reportChoice.run_id}}<button @click="reportInvestigation=null">取消采用</button></div>
     <div class="workbench-grid">
      <article class="panel stream"><div class="panel-heading"><h2>监测内容</h2><span>{{total}} 条</span></div><div class="filters"><select v-model="filter.source_type"><option value="">全部信源</option><option value="social">社交</option><option value="news">新闻</option><option value="forum">论坛</option><option value="short_video">短视频</option></select><select v-model="filter.sentiment"><option value="">全部情感</option><option v-for="(v,k) in emotion" :value="k">{{v}}</option></select><select v-model="filter.risk_level"><option value="">全部风险</option><option v-for="k in ['S','A','B','C']">{{k}}</option></select><input v-model="filter.start" type="datetime-local" aria-label="筛选开始"><input v-model="filter.end" type="datetime-local" aria-label="筛选结束"></div><button v-for="i in items" class="content-card" @click="evidence=i"><div><b>{{i.id}}</b><span :class="['sentiment',i.sentiment]">{{emotion[i.sentiment]}}</span></div><p>{{i.raw_text}}</p><small>{{i.source_type}} · {{shortTime(i.published_at)}}{{i.id!==i.canonical_id?' · 折叠至 '+i.canonical_id:''}}</small></button><div class="pager"><button :disabled="listPage===1" @click="listPage--;loadItems()">上页</button><span>{{listPage}}</span><button :disabled="listPage*10>=total" @click="listPage++;loadItems()">下页</button></div></article>
      <div class="analysis-column"><article class="panel"><div class="panel-heading"><h2>核心观点</h2><span class="muted">每条一个主观点</span></div><div v-if="!selectedAnalysis" class="empty">请先载入并分析事件。</div><div v-for="o in selectedAnalysis?.opinions" class="opinion"><div><b>{{o.label}}</b><span class="pill">{{o.member_ids.length}} 条独立内容</span></div><p>{{o.intent}}</p><button v-for="id in o.representative_ids" class="source-link" @click="evidence=run.results.items.find(x=>x.id===id)">{{id}}</button></div></article><article class="panel"><div class="panel-heading"><h2>样本传播时间线</h2><span class="muted">显式关系与时间顺序分开</span></div><div class="key-nodes"><p class="muted">关键节点（显式转发证据）</p><span v-for="n in selectedAnalysis?.key_nodes" class="pill">{{n.id}} · 被显式引用 {{n.explicit_outdegree}} 次</span></div><div v-for="(i,index) in selectedAnalysis?.timeline" class="timeline-item"><time>{{shortTime(i.published_at)}}</time><div><b>{{index===0?'样本内最早观测':'记录'}} · {{i.id}}</b><p>{{i.raw_text}}</p><span v-if="i.repost_of_external_id" class="pill">显式引用 {{i.repost_of_external_id}}</span><button class="source-link" @click="evidence=i">查原文</button></div></div></article><article class="panel"><div class="panel-heading"><h2>实体共现关系</h2><span class="muted">共现不代表责任归属</span></div><Chart v-if="selectedAnalysis?.entities?.length" :option="graph"/><p v-else class="empty">暂无实体关系可展示。</p></article></div>
      <aside class="review-column"><article class="panel"><div class="panel-heading"><h2>风险与人工复核</h2><span :class="['risk-badge','risk-'+currentRisk.effective_level]">{{currentRisk.effective_level||'—'}}</span></div><div class="risk-number">{{currentRisk.score==null?'—':Number(currentRisk.score).toFixed(1)}}<small>/ 100</small></div><p class="muted">DEMO_PROPOSAL · 非行业标准</p><dl class="risk-parts"><template v-for="(v,k) in currentRisk.components"><dt>{{k}}</dt><dd>{{Number(v).toFixed(2)}}</dd></template></dl><p v-for="h in currentRisk.sensitive_hits" class="small-warning">待核实关键词「{{h.word}}」 · {{h.content_id}}</p><label>复核等级<select v-model="reviewLevel"><option v-for="k in ['S','A','B','C']">{{k}}</option></select></label><label>核实对象 / 理由<textarea v-model="note" rows="3" placeholder="例如：仅核实模拟公告存在，不代表产品安全已证实"></textarea></label><label>来源 ID<input v-model="refs" placeholder="M05,M12"></label><button :disabled="busy||(!pr&&!analyst)||!detail" @click="performAction('risk_review')">记录风险复核</button></article><article class="panel"><h2>协同处置</h2><p>当前：<b>{{disposition[detail?.event.disposition]||'待创建'}}</b></p><select v-model="toState"><option v-for="(v,k) in disposition" :value="k">{{v}}</option></select><button :disabled="busy||!pr||!detail" @click="performAction('disposition')">保存处置记录</button><div v-for="a in detail?.actions" class="action-record"><b>{{a.actor_id}} · {{a.type}}</b><p>{{a.reason}}</p><small>{{time(a.created_at)}}</small></div><button v-for="a in alerts.filter(a=>a.event_id===eventId&&a.status==='open')" :disabled="admin||busy" @click="guarded(async()=>{await api('/alerts/'+a.id+'/ack','POST',{});await refresh()})">确认团队告警</button></article>
      <article class="panel">
       <h2>回应草稿</h2>
       <p class="muted">仅供人工复核，系统不对外发布。</p>
       <button :disabled="busy||!pr||!eventScope" @click="draft()">生成建议草稿</button>
       <label v-if="eventScope?.drafts.length">当前草稿
        <select :value="draftId" :disabled="busy" @change="selectDraft($event.target.value)">
         <option v-for="d in eventScope.drafts" :key="d.id" :value="d.id">{{d.origin?.type==='investigation'?'研判采纳':'建议草稿'}} · {{d.id}}</option>
        </select>
       </label>
       <textarea ref="draftEditor" v-model="draftText" rows="8" aria-label="回应草稿正文" placeholder="草稿生成后显示在这里" :readonly="!pr||!selectedDraft"></textarea>
       <div class="actions wrap"><button :disabled="busy||!pr||!selectedDraft" @click="saveDraft()">保存编辑</button><button :disabled="busy||!pr||!selectedDraft" @click="saveDraft(true)">审核草稿</button></div>
       <span class="pill">{{selectedDraft?.review_status||'尚未生成'}}</span>
       <div v-if="selectedDraft?.origin?.type==='investigation'" class="agent-origin">
        <h3>原研判依据</h3>
        <p>{{selectedDraft.origin.question}} · {{selectedDraft.origin.investigation_id}}</p>
        <p v-if="selectedDraft.human_edited" class="small-warning">{{selectedDraft.provenance_note}}</p>
        <p>基础分析 {{selectedDraft.origin.base_llm_mode}} / {{selectedDraft.origin.embedding_mode}}</p>
        <p>Agent {{selectedDraft.origin.agent_mode}} · {{agentModel(selectedDraft.origin)}}</p>
        <p>本次采纳 {{usageText(selectedDraft.usage)}}</p>
        <p>关联研判历史用量 {{usageText(selectedDraft.origin.investigation_usage)}}</p>
        <p v-for="note in selectedDraft.origin.unknowns" :key="'unknown-'+note">待核实 · {{note}}</p>
        <p v-for="note in selectedDraft.origin.limitations" :key="'limit-'+note">研判限制 · {{note}}</p>
        <p v-if="selectedDraft.origin.stop_reason">停止原因 · {{selectedDraft.origin.stop_reason.message}}</p>
        <details v-for="source in selectedDraft.origin.evidence_snapshot" :key="source.id" class="agent-source-details">
         <summary>冻结原文 {{source.id}}</summary>
         <p>{{source.raw_text}}</p><small>SHA-256 {{source.raw_hash}}</small>
        </details>
       </div>
      </article></aside>
     </div>
    </section>
    <section v-if="page==='reports'">
     <div class="page-heading"><div><p class="eyebrow">REPORTS / 固定输入与来源</p><h1>报告中心</h1><p class="muted">新数据会产生新分析，已生成报告保持原有证据与数值。</p></div><div class="actions"><button :disabled="busy||!analyst||!run" @click="createReport('period')">生成周期简报</button><button class="primary" :disabled="busy||!analyst||!run||!eventScope" @click="createReport()">生成事件专项</button></div></div>
     <div v-if="reportChoice" class="notice">事件专项将采用「{{reportChoice.question}}」 · {{reportChoice.run_id}}<button @click="reportInvestigation=null">取消采用</button></div>
     <div class="report-layout"><article class="panel report-list"><h2>已生成报告 <small>{{reports.length}}</small></h2><button v-for="r in reports" :class="['report-card',{selected:selectedReport?.id===r.id}]" @click="openReport(r)"><span class="pill">{{r.kind==='event'?'事件专项':'周期简报'}}</span><b>{{r.id}}</b><small>{{time(r.created_at)}} · {{r.review_status}}</small></button><div v-if="!reports.length" class="empty">暂无报告。完成分析后可生成。</div></article><article class="panel report-preview"><div v-if="!selectedReport" class="empty large">选择一份报告查看完整研判与引用。</div><template v-else><div class="report-toolbar"><span class="pill">{{selectedReport.frozen_input.llm_mode}} / {{selectedReport.frozen_input.embedding_mode}}</span><span v-if="run?.id!==selectedReport.run_id" class="small-warning">有更新的分析结果，当前报告保持原值</span><div class="actions"><button :disabled="!analyst||busy" @click="reviewReport()">确认预览</button><button :disabled="!analyst||busy||selectedReport.review_status!=='reviewed'" @click="download('md')">Markdown</button><button class="primary" :disabled="!analyst||busy||selectedReport.review_status!=='reviewed'" @click="download('pdf')">导出 PDF</button></div></div><div class="report-document"><div v-if="selectedReport.origin?.type==='investigation'" class="agent-origin report-origin"><h3>研判采纳记录</h3><p>基础分析 {{selectedReport.origin.base_llm_mode}} / {{selectedReport.origin.embedding_mode}}</p><p>Agent {{selectedReport.origin.agent_mode}} · {{agentModel(selectedReport.origin)}}</p><p>本次排版 {{usageText(selectedReport.usage)}}</p><p>关联研判历史用量 {{usageText(selectedReport.origin.investigation_usage)}}</p><details v-for="source in selectedReport.origin.evidence_snapshot" :key="source.id" class="agent-source-details"><summary>冻结原文 {{source.id}}</summary><p>{{source.raw_text}}</p><small>SHA-256 {{source.raw_hash}}</small></details></div><template v-for="line in selectedReport.markdown.split('\n')"><h1 v-if="line.startsWith('# ')">{{line.slice(2)}}</h1><h2 v-else-if="line.startsWith('## ')">{{line.slice(3)}}</h2><p v-else-if="line">{{line}}</p></template></div></template></article></div>
    </section>
    <section v-if="page==='settings'">
     <div class="page-heading"><div><p class="eyebrow">MONITORING / 范围与规则</p><h1>监测配置</h1><p class="muted">配置变更在下一次分析生效，旧报告保留生成时的规则。</p></div></div>
     <div class="settings-grid"><article class="panel"><h2>监测主题</h2><label>主题名称<input v-model="topicName" :disabled="!analyst"></label><label>包含任一关键词<textarea v-model="keywords" rows="2" :disabled="!analyst"></textarea></label><label>排除关键词<input v-model="exclusions" :disabled="!analyst"></label><button class="primary" :disabled="!analyst||busy" @click="saveTopic()">保存主题</button><hr><label>新建主题<input v-model="newTopicName" :disabled="!analyst"></label><button :disabled="!analyst||busy||!newTopicName.trim()" @click="addTopic()">创建监测主题</button></article><article class="panel"><h2>模拟信源</h2><p class="muted">未连接真实社交、新闻或视频平台。</p><label v-for="s in settings?.sources" class="switch-row"><span>{{s.name}}<small>{{s.type}}</small></span><input type="checkbox" v-model="s.enabled" :disabled="!admin"></label><p class="small-warning">OCR / ASR 为人工模拟文本，不提供识别能力。</p><button :disabled="!admin||busy" @click="saveSettings()">保存信源开关</button></article><article class="panel"><h2>导入与运行</h2><label>开始（北京时间）<input type="datetime-local" v-model="start"></label><label>结束（北京时间）<input type="datetime-local" v-model="end"></label><label>分析模式<select v-model="mode"><option value="mock/fixture">mock / fixture · 完整回放</option><option value="mock/local">mock / local · 真向量、回放标签</option><option value="live/local">live / local · 真实语义</option></select></label><div class="actions wrap"><button :disabled="!analyst||busy" @click="importDemo()">载入14条样本</button><button :disabled="!analyst||busy" @click="importDemo('late')">加入迟到样本 M15</button><button class="primary" :disabled="!analyst||busy" @click="guarded(analyze)">重新分析</button></div><label>导入 JSONL<input type="file" accept=".jsonl" @change="importFile" :disabled="!analyst||busy"></label><p class="fine">最多 2,000 行 / 10MB；真实语义集合最多 500 条。</p></article><article class="panel" v-if="settings"><h2>风险与站内提醒</h2><p class="muted">演示提议 DEMO_PROPOSAL，不是行业标准。</p><div class="thresholds"><label v-for="(v,i) in settings.rules.levels">{{['S级下限','A级下限','B级下限'][i]}}<input type="number" v-model.number="settings.rules.levels[i]" :disabled="!admin"></label></div><label>负向增长阈值（1=100%）<input type="number" step=".1" v-model.number="settings.rules.growth_threshold" :disabled="!admin"></label><label class="switch-row"><span>站内滚动提醒</span><input type="checkbox" v-model="settings.rules.station_enabled" :disabled="!admin"></label><button class="primary" :disabled="!admin||busy" @click="saveSettings()">保存风险配置</button></article>
       <form v-if="settings" class="panel" @submit.prevent="saveModelBudget">
        <h2>模型预算</h2>
        <p class="muted">新研判取本设置与平台上限（10 次请求、80,000 输入、20,000 输出 token）的较小值。已创建的研判保留原额度。</p>
        <label v-for="field in budgetFields" :key="field.key">{{field.label}}
         <input v-model.number="modelBudget[field.key]" type="number" min="1" :max="field.max" step="1" required :disabled="!admin||busy">
        </label>
        <button class="primary" type="submit" :disabled="!admin||busy">保存模型预算</button>
       </form>
      </div>
    </section>
   </div>
  </main>
  <div v-if="evidence" class="modal-backdrop" @click.self="evidence=null"><article class="evidence-modal"><div class="panel-heading"><div><p class="eyebrow">来源证据</p><h2>{{evidence.id}} · {{evidence.source_id}}</h2></div><button @click="evidence=null">关闭</button></div><div class="evidence-meta"><span class="pill">{{evidence.content_type}}</span><span>{{time(evidence.published_at)}}</span><span>{{evidence.author_alias}}</span></div><blockquote>{{evidence.raw_text}}</blockquote><p class="small-warning" v-if="evidence.media_note">{{evidence.media_note}}</p><dl><dt>外部来源ID</dt><dd>{{evidence.external_id}}</dd><dt>去重代表</dt><dd>{{evidence.canonical_id||'下次分析后确定'}} · 距离 {{evidence.dedup_distance??'—'}}</dd><dt>标签</dt><dd>{{emotion[evidence.sentiment]||'待分析'}} / {{evidence.negative_emotions?.join('、')}}</dd><dt>显式父记录</dt><dd>{{evidence.repost_of_external_id||'未提供，不推测首发'}}</dd></dl><label>校正理由<input v-model="note" placeholder="说明为什么应独立计数"></label><button :disabled="!analyst||busy||!note.trim()" @click="correction()">{{evidence.force_unique?'恢复自动去重':'标记独立计数并重跑'}}</button><p class="fine">这仅修正计数，不判定账号是否为水军。</p></article></div>
 </div>
</template>
