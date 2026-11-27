import { useId, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";

import type { ApiError } from "../api/client";
import type { SlotRow } from "../api/types";
import { AuditPanel } from "./AuditPanel";
import { Badge, toneForCount, toneForFence } from "./Badge";
import { ExpandPanel } from "./ExpandPanel";
import { ErrorBanner } from "./Feedback";

const tabLabels = { body: "正文", audit: "核验", expand: "扩写" } as const;
const desktop = window.matchMedia("(min-width: 64rem)");

function subscribeViewport(onChange: () => void) {
  desktop.addEventListener("change", onChange);
  return () => desktop.removeEventListener("change", onChange);
}

function LockedSentence({ label, text }: { label: string; text: string }) {
  return text ? (
    <div className="rounded-r-md border-s-3 border-line-strong bg-sidebar px-4 py-3">
      <p className="text-xs font-semibold text-muted">{label}</p>
      <p className="mt-1 font-paper text-lg leading-relaxed wrap-anywhere">{text}</p>
    </div>
  ) : null;
}

function ReadingPane({ slot }: { slot: SlotRow }) {
  return (
    <article aria-label="当前正文" className="min-w-0 px-5 py-6 sm:px-8">
      <h3 className="mb-5 border-b border-line pb-3 text-lg font-semibold">当前正文</h3>
      {slot.error ? (
        <ErrorBanner title="正文读取异常" code={slot.error.error_code} message={slot.error.message} hint={slot.error.hint} />
      ) : null}
      <div className="mx-auto max-w-[70ch] space-y-5">
        <LockedSentence label="锁定首句" text={slot.topic_sentence} />
        <section className="border-y border-line py-4">
          <h4 className="mb-2 text-xs font-semibold text-muted">围栏内正文</h4>
          <div lang={slot.body ? slot.language : undefined} className="font-paper text-lg leading-relaxed whitespace-pre-wrap wrap-anywhere">
            {slot.body || "（空槽位正文）"}
          </div>
        </section>
        <LockedSentence label="锁定尾句" text={slot.closing_bridge} />
      </div>
      {slot.citations_outside_allowed_refs.length ? (
        <p className="mt-4 rounded-md border border-warn/40 bg-warn/10 p-3 text-sm text-warn wrap-anywhere">
          正文引用差集：{slot.citations_outside_allowed_refs.join("、")}
        </p>
      ) : null}
      <details className="mt-5 border-t border-line pt-3">
        <summary className="cursor-pointer text-sm font-semibold text-accent">预算、正文版本与引用</summary>
        <dl className="mt-4 grid gap-3 text-sm sm:grid-cols-2">
          <div><dt className="text-muted">围栏内用量</dt><dd>{slot.count ?? "—"} / {slot.budget ?? "—"} {slot.unit === "characters" ? "字" : slot.unit === "words" ? "词" : ""}</dd></div>
          <div><dt className="text-muted">硬上限</dt><dd>{slot.limit ?? "—"}</dd></div>
          <div className="sm:col-span-2"><dt className="text-muted">正文 SHA-256</dt><dd><code className="wrap-anywhere">{slot.content_hash ?? "不可用"}</code></dd></div>
          <div><dt className="text-muted">文献白名单</dt><dd className="wrap-anywhere">{slot.allowed_refs.join("、") || "未授权任何文献"}</dd></div>
          <div><dt className="text-muted">正文引用</dt><dd className="wrap-anywhere">{slot.citations.join("、") || "无"}</dd></div>
        </dl>
      </details>
    </article>
  );
}

export function SlotDrawer({
  slotId, slot, loading, error, onClose, onPublished,
}: {
  slotId: string;
  slot: SlotRow | null;
  loading: boolean;
  error: ApiError | null;
  onClose: () => void;
  onPublished: (slotId: string) => Promise<void>;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const tabId = useId();
  const [selectedTab, setTab] = useState<keyof typeof tabLabels>("body");
  const wide = useSyncExternalStore(subscribeViewport, () => desktop.matches);
  const tab = wide && selectedTab === "audit" ? "body" : selectedTab;
  const tabs = wide ? (["body", "expand"] as const) : (["body", "audit", "expand"] as const);

  useLayoutEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => element?.close();
  }, []);

  return (
    <dialog ref={dialog} onClose={(event) => { if (!event.currentTarget.open) onClose(); }}
      aria-labelledby="slot-drawer-title"
      className="fixed inset-0 m-auto h-dvh max-h-none w-full max-w-none flex-col bg-surface text-fg shadow-xl
        open:flex overscroll-contain backdrop:bg-black/35 lg:h-[calc(100dvh-3rem)] lg:w-[calc(100%-3rem)]
        lg:max-w-[86rem] lg:rounded-xl lg:border lg:border-line">
      <header className="flex shrink-0 items-start justify-between gap-4 border-b border-line px-5 py-4">
        <div className="min-w-0">
          <p className="text-xs font-semibold text-muted">槽位详情</p>
          <h2 id="slot-drawer-title" className="mt-1 text-xl font-semibold wrap-anywhere">{slotId}</h2>
          {slot ? (
            <div className="mt-2 flex flex-wrap gap-1.5">
              <Badge tone="muted">{slot.language === "zh" ? "中文" : slot.language.toUpperCase()}</Badge>
              <Badge tone={toneForFence(slot.fence_ok)}>{slot.fence_ok ? "围栏正常" : "围栏错误"}</Badge>
              <Badge tone={toneForCount(slot.count, slot.budget)}>{slot.count ?? "—"} / {slot.budget ?? "—"}</Badge>
            </div>
          ) : null}
        </div>
        <button autoFocus type="button" onClick={() => dialog.current?.close()} aria-label="关闭槽位详情"
          className="shrink-0 rounded-md border border-line-strong px-3 py-2 text-sm hover:bg-surface-raised">
          关闭 Esc
        </button>
      </header>

      {slot && !loading && !error ? (
        <div role="tablist" aria-label="槽位详情" className="flex shrink-0 gap-2 border-b border-line bg-sidebar px-5 py-3"
          onKeyDown={(event) => {
            if (!["Home", "End", "ArrowLeft", "ArrowRight"].includes(event.key)) return;
            const buttons = [...event.currentTarget.querySelectorAll<HTMLButtonElement>('[role="tab"]')];
            const current = buttons.findIndex((button) => button === event.target);
            const step = event.key === "ArrowLeft" ? -1 : 1;
            const next = (current + step + buttons.length) % buttons.length;
            const target = event.key === "Home" ? 0 : event.key === "End" ? buttons.length - 1 : next;
            event.preventDefault();
            buttons[target]?.focus();
          }}>
          {tabs.map((key) => (
            <button key={key} type="button" role="tab" id={tabId + key} aria-controls={tabId + key + "-panel"}
              aria-selected={tab === key} tabIndex={tab === key ? 0 : -1}
              className="rounded-md border border-line bg-surface px-3 py-2 text-sm aria-selected:border-accent aria-selected:text-accent aria-selected:underline aria-selected:underline-offset-4"
              onClick={() => setTab(key)}>
              {wide && key === "body" ? "正文与核验" : tabLabels[key]}
            </button>
          ))}
        </div>
      ) : null}

      <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain">
        {loading ? <p role="status" className="px-5 py-8 text-sm text-muted">读取槽位状态…</p> : null}
        {error ? <div className="p-5"><ErrorBanner title="无法读取槽位" code={error.code} message={error.message} hint={error.hint} /></div> : null}
        {slot && !loading && !error ? (
          <>
            <div role="tabpanel" id={tabId + "body-panel"} aria-labelledby={tabId + "body"} hidden={tab !== "body"} tabIndex={0}>
              <div className="grid lg:grid-cols-[minmax(0,1fr)_minmax(20rem,36%)]">
                <ReadingPane slot={slot} />
                {wide && tab === "body" ? (
                  <aside aria-label="证据核验" className="min-w-0 border-s border-line bg-inspector">
                    <AuditPanel key={slot.content_hash} slotId={slotId} />
                  </aside>
                ) : null}
              </div>
            </div>
            {!wide ? (
              <div role="tabpanel" id={tabId + "audit-panel"} aria-labelledby={tabId + "audit"} hidden={tab !== "audit"}>
                {tab === "audit" ? <AuditPanel key={slot.content_hash} slotId={slotId} /> : null}
              </div>
            ) : null}
            <div role="tabpanel" id={tabId + "expand-panel"} aria-labelledby={tabId + "expand"} hidden={tab !== "expand"}>
              <ExpandPanel key={slotId} slotId={slotId} active={tab === "expand"} onPublished={onPublished} />
            </div>
          </>
        ) : null}
      </div>
    </dialog>
  );
}

