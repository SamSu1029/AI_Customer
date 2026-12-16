"use client";

import { useRef, useState, useEffect, useId } from "react";
import type { ReactNode } from "react";
import { X, Plus } from "lucide-react";

export function OpsDrawer({ title, label, children, initialOpen = false, wide = false }: {
  title: string; label: string; children: ReactNode; initialOpen?: boolean; wide?: boolean;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const dirty = useRef(false);
  const [version, setVersion] = useState(0);
  const [notice, setNotice] = useState("");
  const id = useId();

  useEffect(() => { if (initialOpen) dialog.current?.showModal(); }, [initialOpen]);
  useEffect(() => {
    const warn = (event: BeforeUnloadEvent) => {
      if (dirty.current && dialog.current?.open) event.preventDefault();
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, []);

  function close() {
    if (dialog.current?.querySelector('form[aria-busy="true"]')) {
      setNotice("正在提交，请等待结果后再关闭。");
      return;
    }
    if (!dirty.current || window.confirm("还有未提交的内容，确定关闭吗？")) dialog.current?.close();
  }

  return <>
    <button ref={trigger} type="button" className="ops-button" onClick={() => dialog.current?.showModal()}>
      {label.startsWith("新建") && <Plus size={16}/>} {label}
    </button>
    <dialog ref={dialog} className={"ops-drawer" + (wide ? " wide" : "")} aria-labelledby={id}
      onClose={() => { dirty.current = false; setNotice(""); setVersion(v => v + 1); trigger.current?.focus(); }}
      onCancel={event => { event.preventDefault(); close(); }}>
      <div className="drawer-heading">
        <div><p className="eyebrow">WORKSPACE</p><h2 id={id}>{title}</h2></div>
        <button type="button" onClick={close} aria-label="关闭面板" className="icon-button"><X size={20}/></button>
      </div>
      {notice && <p role="status" className="ops-alert">{notice}</p>}
      <div key={version} className="drawer-content" onInput={() => { dirty.current = true; }}
        onSubmit={event => { if (!event.defaultPrevented) dirty.current = false; }}>
        {children}
      </div>
    </dialog>
  </>;
}
