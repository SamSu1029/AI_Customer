"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useState } from "react";
import { LayoutDashboard, Package, Store, Workflow, Upload, Settings, PanelLeftClose, PanelLeftOpen, ChevronRight, LogOut, Layers3, ArrowUpRight } from "lucide-react";
import type { ReactNode } from "react";
import type { WorkspaceAccess } from "@/types";

const navigation = [
  { href: "/", label: "工作台", icon: LayoutDashboard, caption: "今天的运营工作" },
  { href: "/products", label: "商品运营", icon: Package, caption: "围绕商品，推进每一步" },
  { href: "/stores", label: "店铺与库存", icon: Store, caption: "管理店铺与商品库存" },
  { href: "/agent", label: "任务与审批", icon: Workflow, caption: "从目标到可执行的结果" },
  { href: "/imports", label: "数据导入", icon: Upload, caption: "让业务数据回到工作台" },
  { href: "/settings", label: "设置", icon: Settings, caption: "管理你的工作空间" },
];
export function WorkspaceShell({ children, user, workspaces, activeWorkspace }: { children: ReactNode; user: string | null; workspaces: WorkspaceAccess[]; activeWorkspace: number | null }) {
  const pathname = usePathname();
  const [collapsed, setCollapsed] = useState(false);
  if (pathname.startsWith("/login")) return <>{children}</>;
  const current = navigation.find(item => item.href === "/" ? pathname === "/" : pathname.startsWith(item.href)) ?? navigation[0];
  return <div className={"ops-shell " + (collapsed ? "is-collapsed" : "")}>
    <aside className="ops-sidebar">
      <Link href="/" className="ops-brand" aria-label="运营助手首页"><span className="brand-mark"><Layers3 size={23}/></span><span className="nav-copy">运营助手<small>OPERATIONS STUDIO</small></span></Link>
      <div className="nav-caption nav-copy">工作空间</div>
      <nav aria-label="主导航">{navigation.map(item => <Link key={item.href} href={item.href} aria-current={current.href === item.href ? "page" : undefined} title={item.label} className={"ops-nav-item " + (current.href === item.href ? "active" : "")}><item.icon size={19}/><span className="nav-copy">{item.label}</span>{current.href === item.href && <span className="nav-dot nav-copy"/>}</Link>)}</nav>
      <div className="sidebar-bottom"><div className="sidebar-note nav-copy"><span className="tiny-label">从想法到行动</span><p>把每一次运营决策<br/>变成可追踪的结果。</p><Link href="/agent?section=start">开始一项任务 <ArrowUpRight size={15}/></Link></div><button className="collapse-control" onClick={() => setCollapsed(!collapsed)} aria-label={collapsed ? "展开导航" : "收起导航"}>{collapsed ? <PanelLeftOpen size={18}/> : <PanelLeftClose size={18}/>}<span className="nav-copy">收起导航</span></button></div>
    </aside>
    <div className="ops-body"><header className="ops-topbar"><div className="breadcrumb"><span>工作空间</span><ChevronRight size={14}/><strong>{current.label}</strong></div><div className="topbar-actions">{workspaces.length > 1 ? <form action="/agent/workspaces/select" method="post" className="workspace-switch"><select name="workspace_id" aria-label="工作空间" defaultValue={activeWorkspace ?? undefined}>{workspaces.map(w => <option key={w.workspace.id} value={w.workspace.id}>{w.workspace.name}</option>)}</select><button type="submit">切换</button></form> : <span className="workspace-label"><span className="status-dot"/>{workspaces[0]?.workspace.name ?? "运营工作空间"}</span>}<span className="topbar-divider"/>{user ? <><span className="user-avatar">{user.slice(0,1).toUpperCase()}</span><span className="user-name">{user}</span><form action="/logout" method="post"><button aria-label="退出登录" title="退出登录"><LogOut size={17}/></button></form></> : <Link href="/login" className="ops-button">登录</Link>}</div></header><div className="workspace-content">{children}</div><footer className="ops-footer"><span>运营助手 · 每一步都有迹可循</span><span>商品 · 创意 · 执行 · 复盘</span></footer></div>
  </div>;
}
