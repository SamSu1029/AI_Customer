import Link from "next/link";
import { redirect } from "next/navigation";
import { ArrowRight, Plus, ClipboardCheck, Activity, CheckCheck, TriangleAlert, Package, Upload, Workflow, Store, ArrowUpRight } from "lucide-react";
import { getWorkspaceView } from "@/lib/workspace-view";
import { getAgentTasks, getAgentApprovals } from "@/lib/api";
import { PageHeading, EmptyState, LoadError, StatusBadge, displayTime } from "@/components/ops-ui";

export default async function Home({searchParams}:{searchParams:Promise<Record<string,string|undefined>>}) {
  const query=await searchParams;
  if(query.platform || query.store) { const params=new URLSearchParams();if(query.platform)params.set("platform",query.platform);if(query.store)params.set("store",query.store);redirect("/products?"+params); }
  const view=await getWorkspaceView();
  if(!view.user) redirect("/login");
  if(!view.workspace) return <main className="ops-page"><LoadError message={view.error ?? "暂无可用的工作空间，请联系管理员。"}/></main>;
  const id=view.workspace.workspace.id;
  const [taskResult,approvalResult]=await Promise.allSettled([getAgentTasks(id),getAgentApprovals(id)]);
  const tasks=taskResult.status==="fulfilled" ? taskResult.value : [];
  const approvals=approvalResult.status==="fulfilled" ? approvalResult.value : [];
  const metrics=[
    {label:"待处理审批",value:approvalResult.status==="fulfilled"?approvals.length:"—",foot:"等待你的确认",icon:ClipboardCheck,tone:"amber",href:"/agent?section=approvals"},
    {label:"进行中任务",value:taskResult.status==="fulfilled"?tasks.filter(t=>["queued","running"].includes(t.status)).length:"—",foot:"最近 50 条任务",icon:Activity,tone:"blue",href:"/agent?section=tasks&status=running"},
    {label:"已完成任务",value:taskResult.status==="fulfilled"?tasks.filter(t=>t.status==="completed").length:"—",foot:"最近 50 条任务",icon:CheckCheck,tone:"",href:"/agent?section=tasks&status=completed"},
    {label:"需要关注",value:taskResult.status==="fulfilled"?tasks.filter(t=>t.status==="failed").length:"—",foot:"最近任务中的失败记录",icon:TriangleAlert,tone:"rose",href:"/agent?section=tasks&status=failed"},
  ];
  return <main className="ops-page">
    <PageHeading eyebrow="YOUR DAILY WORKSPACE" title="运营工作台" description={view.user.display_name+"，从今天的待办开始，让每一个运营目标都有结果。"}>{view.workspace.membership.role!=="viewer"&&<Link className="ops-button secondary" href="/products?create=1"><Plus size={16}/>新建商品</Link>}<Link className="ops-button" href="/agent?section=start"><Workflow size={16}/>启动任务</Link></PageHeading>
    <div className="ops-metrics">{metrics.map(m=><Link key={m.label} href={m.href} className="ops-metric"><div className="metric-top"><span>{m.label}</span><span className={"metric-icon "+m.tone}><m.icon size={17}/></span></div><p className="metric-value">{m.value}</p><p className="metric-foot">{m.foot}</p></Link>)}</div>
    <div className="dashboard-grid"><div className="section-stack">
      <section className="ops-panel"><div className="panel-heading"><div><h2>待你确认</h2><p>审核方案，让下一步工作继续推进</p></div><Link className="text-link" href="/agent?section=approvals">全部审批 <ArrowRight size={14}/></Link></div>{approvalResult.status==="rejected"?<LoadError message="审批加载失败，请刷新重试。"/>:approvals.length===0?<EmptyState title="当前没有待处理审批" description="方案准备好后会出现在这里。你可以先查看商品，或开始一项新的运营任务。" href="/agent?section=start" action="开始新任务"/>:<div className="ops-table-wrap"><table className="ops-table"><tbody>{approvals.slice(0,4).map(a=><tr key={a.id}><td><p className="row-title">{tasks.find(t=>t.id===a.task_id)?.title ?? "运营方案审核"}</p><p className="row-detail">任务 #{a.task_id} · {displayTime(a.created_at)}</p></td><td><StatusBadge status="awaiting_approval"/></td><td><Link className="text-link" href={"/agent?section=approvals#approval-"+a.id}>查看审批 <ArrowUpRight size={14}/></Link></td></tr>)}</tbody></table></div>}</section>
      <section className="ops-panel"><div className="panel-heading"><div><h2>最近任务</h2><p>跟进执行状态，查看已完成的工作</p></div><Link className="text-link" href="/agent?section=tasks">任务中心 <ArrowRight size={14}/></Link></div>{taskResult.status==="rejected"?<LoadError message="任务加载失败，请刷新重试。"/>:tasks.length===0?<EmptyState title="还没有运营任务" description="从商品诊断、库存检查或经营复盘开始。"/>:<div className="ops-table-wrap"><table className="ops-table"><thead><tr><th>任务名称</th><th>状态</th><th>创建时间</th><th/></tr></thead><tbody>{tasks.slice(0,5).map(t=><tr key={t.id}><td><Link href={"/agent?section=tasks&task="+t.id} className="row-title">{t.title}</Link><p className="row-detail">任务 #{String(t.id).padStart(3,"0")}</p></td><td><StatusBadge status={t.status}/></td><td className="row-detail">{displayTime(t.created_at)}</td><td><Link href={"/agent?section=tasks&task="+t.id} aria-label={"查看任务 "+t.id} className="text-link"><ArrowUpRight size={16}/></Link></td></tr>)}</tbody></table></div>}</section>
    </div><div className="section-stack"><section className="ops-panel"><div className="panel-heading"><h2>快捷工作</h2><span className="eyebrow" style={{margin:0}}>QUICK ACCESS</span></div><div className="panel-content quick-grid">{[{icon:Package,title:"商品运营",detail:"资料、创意与复盘",href:"/products"},{icon:Workflow,title:"启动任务",detail:"让助手处理一个目标",href:"/agent?section=start"},{icon:Store,title:"店铺与库存",detail:"查看库存和流水",href:"/stores"},{icon:Upload,title:"导入数据",detail:"补充经营数据",href:"/imports"}].map(q=><Link className="quick-action" href={q.href} key={q.title}><q.icon size={22}/><strong>{q.title}</strong><span>{q.detail}</span></Link>)}</div></section><section className="ops-panel"><div className="panel-heading"><h2>让运营形成闭环</h2></div><div className="panel-content"><ol className="space-y-6">{[["01","整理商品资料","补充卖点、竞品和库存信息"],["02","形成可执行方案","启动诊断，审核创意和建议"],["03","用数据验证结果","回填经营数据，生成周期复盘"]].map(([n,t,d])=><li className="flex gap-3" key={n}><span className="text-xs text-teal-600 font-mono pt-1">{n}</span><div><p className="row-title">{t}</p><p className="row-detail" style={{lineHeight:1.8}}>{d}</p></div></li>)}</ol><Link className="text-link mt-7" href="/products">进入商品运营 <ArrowRight size={14}/></Link></div></section></div></div>
  </main>;
}
