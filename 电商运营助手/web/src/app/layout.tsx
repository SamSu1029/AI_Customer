import type { Metadata } from "next";
import "./globals.css";
import { WorkspaceShell } from "@/components/workspace-shell";
import { getWorkspaceView } from "@/lib/workspace-view";

export const metadata: Metadata = {
  title: "电商运营助手",
  description: "AI 单品运营工作台",
};

/** 渲染 RootLayout 组件，集中展示根布局所需的数据、状态和操作入口。 */
export default async function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  const view = await getWorkspaceView();
  return (
    <html
      lang="zh-CN"
      className="h-full antialiased"
    >
      <body><WorkspaceShell user={view.user?.display_name ?? null} workspaces={view.workspaces} activeWorkspace={view.workspace?.workspace.id ?? null}>{children}</WorkspaceShell></body>
    </html>
  );
}
