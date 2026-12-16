import Link from "next/link";
import { ArrowRight, AlertCircle, Inbox } from "lucide-react";
import type { ReactNode } from "react";
import { parseApiDateTime } from "@/lib/datetime";

export function PageHeading({ eyebrow, title, description, children }: { eyebrow: string; title: string; description: string; children?: ReactNode }) {
  return <header className="ops-page-heading"><div><p className="eyebrow">{eyebrow}</p><h1>{title}</h1><p className="page-description">{description}</p></div><div className="heading-actions">{children}</div></header>;
}
export function EmptyState({ title, description, href, action }: { title: string; description: string; href?: string; action?: string }) {
  return <div className="ops-empty"><Inbox size={26}/><h3>{title}</h3><p>{description}</p>{href && <Link className="ops-button secondary" href={href}>{action ?? "开始处理"}<ArrowRight size={15}/></Link>}</div>;
}
export function LoadError({ message = "数据加载失败，请刷新页面后重试。" }: { message?: string }) { return <div role="alert" className="ops-alert"><AlertCircle size={18}/>{message}</div>; }
export const taskLabels: Record<string,string> = { queued: "排队中", running: "执行中", awaiting_approval: "待审批", awaiting_review: "待审核", resume_queued: "等待恢复", completed: "已完成", succeeded: "已完成", failed: "失败", cancelled: "已取消", rejected: "已驳回", pending: "待处理", approved: "已批准", active: "启用", paused: "暂停", closed: "关闭" };
export function StatusBadge({ status }: { status: string }) { return <span className={"ops-badge status-" + status}><span/>{taskLabels[status] ?? status}</span>; }
export function displayTime(value: string) { return new Intl.DateTimeFormat("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", timeZone: "Asia/Shanghai" }).format(parseApiDateTime(value)); }
export const platformNames: Record<string,string> = { douyin:"抖音",taobao:"淘宝",tmall:"天猫",pinduoduo:"拼多多",jd:"京东",tiktok_shop:"TikTok Shop",amazon:"Amazon",other:"其他" };
