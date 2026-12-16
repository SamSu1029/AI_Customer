"use client";
import { useState } from "react";
import { Check,RotateCcw } from "lucide-react";
import type { AgentApproval } from "@/types";
import { OpsForm } from "@/components/ops-form";
import { normalizeApprovalDraft } from "@/lib/ops-interactions";
import { BusinessSummary } from "@/components/business-summary";
type Row=Record<string,unknown>;
function object(value:unknown):Row{return value!==null&&typeof value==="object"&&!Array.isArray(value)?value as Row:{};}
const diagnosisFields:Record<string,string>={positioning:"商品定位",price_band:"价格带",audience_insights:"人群洞察",pain_points:"用户痛点",selling_point_analysis:"卖点分析",risks:"风险提醒",recommendations:"行动建议"};
const planFields:Record<string,string>={title:"方案标题",headline:"主文案",sub_headline:"辅助文案",angle:"创意方向",visual_focus:"画面重点",proof_points:"证明点",layout:"版式建议",image_prompt:"图片描述",suitable_audience:"适合人群"};
export function ApprovalEditor({approval,workspaceId,canEdit}:{approval:AgentApproval;workspaceId:number;canEdit:boolean}) {
 const original=object(approval.status==="approved"&&approval.decision_payload.edited_output?approval.decision_payload.edited_output:approval.request_payload.draft_output);const [draft,setDraft]=useState<Row>(structuredClone(original));const [editing,setEditing]=useState(false);
 const diagnosis=object(draft.diagnosis);const plans=Array.isArray(draft.creative_plans)?draft.creative_plans.map(object):[];const structured=Boolean(draft.diagnosis)&&plans.length>0;const changed=JSON.stringify(draft)!==JSON.stringify(original);
 function change(group:"diagnosis"|"plan",key:string,value:string,index=0){setDraft(prev=>{const next=structuredClone(prev);const row=group==="diagnosis"?object(next.diagnosis):object((next.creative_plans as unknown[])[index]);row[key]=Array.isArray(row[key])?value.split("\n"):value;return next;});}
 function field(group:"diagnosis"|"plan",row:Row,key:string,label:string,index=0){const value=row[key];if(value===undefined)return null;const before=group==="diagnosis"?object(original.diagnosis)[key]:object((original.creative_plans as unknown[])[index])[key];const modified=JSON.stringify(value)!==JSON.stringify(before);return <label className="editor-field" key={key}><span>{label}{modified&&<span className="ml-2 text-teal-600 text-[10px]">已修改</span>}</span>{editing?<textarea className="ops-input" aria-label={(group==="plan"?"方案 "+(index+1)+" · ":"")+label} value={Array.isArray(value)?value.join("\n"):String(value??"")} onChange={e=>change(group,key,e.target.value,index)}/>:<div className="text-slate-700 leading-7 whitespace-pre-wrap">{Array.isArray(value)?value.join("\n"):String(value??"")}</div>}{modified&&<span className="text-[10px] text-slate-400">原内容：{Array.isArray(before)?before.join("；"):String(before??"")}</span>}</label>;}
 return <div><p className="approval-note">{approval.status!=="pending"?"这是一条已处理的审批记录，当前仅供查看。":structured?"批准后将保存商品诊断与 "+plans.length+" 个主图文字方案，不会自动生成图片或发布到平台。":"请核对任务目标及以下结果后确认审批。"}</p>
 {canEdit&&structured&&<div className="mb-5 flex gap-2"><button className="ops-button secondary" onClick={()=>setEditing(!editing)}>{editing?"查看预览":"编辑方案内容"}</button>{changed&&<button className="ops-button secondary" onClick={()=>{if(window.confirm("放弃本次修改并恢复原方案？"))setDraft(structuredClone(original));}}><RotateCcw size={14}/>恢复原稿</button>}</div>}
 <OpsForm action={"/agent/approvals/"+approval.id+"/decision"}>
 <input type="hidden" name="workspace_id" value={workspaceId}/><input type="hidden" name="decision" value="approve"/>{changed&&<input type="hidden" name="edited_output" value={JSON.stringify(normalizeApprovalDraft(draft))}/>}
 {structured?<div className="editor-grid"><div className="editor-card"><div className="flex justify-between"><h3>商品诊断</h3><span className="ops-badge">{diagnosis.source==="rules"?"规则生成":diagnosis.source==="llm"?"模型生成":"来源待确认"}</span></div><div className="editor-grid">{Object.entries(diagnosisFields).map(([k,l])=>field("diagnosis",diagnosis,k,l))}</div></div>{plans.map((plan,i)=><div className="editor-card" key={i}><h3>方案 {String(i+1).padStart(2,"0")} · {String(plan.title??"主图方案")}</h3><div className="editor-grid">{Object.entries(planFields).map(([k,l])=>field("plan",plan,k,l,i))}</div></div>)}</div>:<BusinessSummary value={approval.request_payload}/>}
 {canEdit&&<div className="editor-actions"><button className="ops-button" type="submit"><Check size={16}/>{changed?"保存修改并批准":structured?"批准并保存方案":"批准并继续"}</button></div>}</OpsForm>
 {canEdit&&<OpsForm action={"/agent/approvals/"+approval.id+"/decision"} className="mt-3" confirmMessage="确定驳回这项审批？该任务将停止继续执行。"><input type="hidden" name="workspace_id" value={workspaceId}/><input type="hidden" name="decision" value="reject"/><button type="submit" className="ops-button danger">驳回方案</button></OpsForm>}
 <details className="technical-details"><summary>查看原始数据</summary><pre>{JSON.stringify(approval.request_payload,null,2)}</pre></details></div>;
}
