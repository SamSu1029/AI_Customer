"use client";

import { useState, useRef, useEffect } from "react";
import { useRouter } from "next/navigation";
import type { ReactNode, FormEvent } from "react";
import { formResult } from "@/lib/ops-interactions";

export function OpsForm({ action, children, className = "", confirmMessage }: {
  action: string; children: ReactNode; className?: string; confirmMessage?: string;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [expired, setExpired] = useState(false);
  const [dirty, setDirty] = useState(false);
  const submitting = useRef(false);
  const router = useRouter();

  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); };
    const leave = (event: MouseEvent) => {
      const target = event.target instanceof Element ? event.target.closest("a[href]") : null;
      if (!(target instanceof HTMLAnchorElement) || target.target === "_blank" || target.getAttribute("href")?.startsWith("#")) return;
      if (!window.confirm("还有未提交的内容，确定离开当前页面吗？")) {
        event.preventDefault();
        event.stopPropagation();
      } else setDirty(false);
    };
    window.addEventListener("beforeunload", warn);
    document.addEventListener("click", leave, true);
    return () => {
      window.removeEventListener("beforeunload", warn);
      document.removeEventListener("click", leave, true);
    };
  }, [dirty]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submitting.current || (confirmMessage && !window.confirm(confirmMessage))) return;
    const form = event.currentTarget;
    const data = new FormData(form);
    submitting.current = true;
    setBusy(true);
    setError("");
    setExpired(false);
    try {
      const response = await fetch(action, { method: "POST", body: data });
      const result = formResult(response, window.location.origin);
      if (!result.href) {
        setExpired(result.expired);
        setError(result.error ?? "请求失败，请重试。");
        return;
      }
      setDirty(false);
      form.closest("dialog")?.close();
      router.push(result.href);
      router.refresh();
    } catch {
      setError("暂时无法连接服务，输入内容已保留，请稍后重试。");
    } finally {
      submitting.current = false;
      setBusy(false);
    }
  }

  return <form action={action} method="post" onSubmit={submit} onInput={() => setDirty(true)}
    aria-busy={busy} data-ops-dirty={dirty ? "true" : undefined} className={className}>
    <fieldset disabled={busy} className="contents">{children}</fieldset>
    {busy && <p role="status" className="mt-3 text-sm text-teal-700">正在提交，请稍候…</p>}
    {error && <p role="alert" className="mt-3 text-sm text-rose-700">{error}</p>}
    {expired && <a href="/login" target="_blank" rel="noopener noreferrer" className="text-link mt-3">在新窗口重新登录</a>}
  </form>;
}
