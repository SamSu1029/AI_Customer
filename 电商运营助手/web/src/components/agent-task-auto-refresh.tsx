"use client";

import { useRouter } from "next/navigation";
import { useEffect } from "react";


/** 渲染 AgentTaskAutoRefresh 组件，集中展示Agent任务自动刷新所需的数据、状态和操作入口。 */
export function AgentTaskAutoRefresh({ active }: { active: boolean }) {
  const router = useRouter();

  useEffect(() => {
    if (!active) {
      return;
    }
    const timer = window.setInterval(() => { if (document.visibilityState === "visible" && !document.querySelector('[data-ops-dirty="true"]') && !document.querySelector("dialog[open]")) router.refresh(); }, 4000);
    return () => window.clearInterval(timer);
  }, [active, router]);

  return null;
}
