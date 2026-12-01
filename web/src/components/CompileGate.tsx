import { useEffect, useRef, useState } from "react";

import { api, toApiError, type ApiError } from "../api/client";
import type { BaselinePreview, CompileResult, DoctorItem, DoctorResult } from "../api/types";
import { ErrorBanner } from "./Feedback";

const panel = "mt-6 min-w-0 rounded-md border border-line bg-surface p-4";
const button = "rounded-sm border border-line-strong px-3 py-2 text-sm hover:bg-surface-raised disabled:opacity-50";
const pre = "mt-2 max-h-64 overflow-auto whitespace-pre-wrap break-all rounded-sm bg-canvas p-3 font-mono text-xs";

function DoctorList({ title, items }: { title: string; items: DoctorItem[] }) {
  return (
    <div className="mt-3">
      <h3 className="text-sm font-semibold">{title}</h3>
      <ul className="mt-2 grid gap-2 text-xs md:grid-cols-2">
        {items.map((item) => (
          <li key={item.name} className="min-w-0 rounded-sm border border-line p-2">
            <span className="font-semibold">{item.name}</span>
            <span className={item.status === "ok" ? "ml-2 text-ok" : "ml-2 text-warn"}>
              {item.status}
            </span>
            <p className="mt-1 break-words text-muted">{item.detail}</p>
          </li>
        ))}
      </ul>
    </div>
  );
}

function OperationError({ error }: { error: ApiError | null }) {
  if (!error) return null;
  return (
    <>
      <ErrorBanner title="操作失败" code={error.code} message={error.message} hint={error.hint} />
      {error.details && Object.keys(error.details).length > 0 ? (
        <pre className={pre}>{JSON.stringify(error.details, null, 2)}</pre>
      ) : null}
    </>
  );
}

export function CompileGate({ onApproved }: { onApproved: () => void }) {
  const [result, setResult] = useState<CompileResult | null>(null);
  const [compileError, setCompileError] = useState<ApiError | null>(null);
  const [compiling, setCompiling] = useState(false);
  const [preview, setPreview] = useState<BaselinePreview | null>(null);
  const [baselineError, setBaselineError] = useState<ApiError | null>(null);
  const [reading, setReading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [approved, setApproved] = useState(false);
  const [confirm, setConfirm] = useState("");
  const dialog = useRef<HTMLDialogElement>(null);
  const cancelButton = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (preview) {
      dialog.current?.showModal();
      cancelButton.current?.focus();
    }
  }, [preview]);

  async function compile() {
    setCompileError(null);
    setResult(null);
    setCompiling(true);
    try {
      setResult(await api.compile());
    } catch (cause) {
      setCompileError(toApiError(cause));
    } finally {
      setCompiling(false);
    }
  }

  async function readPreview() {
    if (reading) return;
    setBaselineError(null);
    setApproved(false);
    setConfirm("");
    setReading(true);
    try {
      setPreview(await api.baseline());
    } catch (cause) {
      setBaselineError(toApiError(cause));
    } finally {
      setReading(false);
    }
  }

  async function approve() {
    if (!preview || confirm !== "REFRESH" || saving) return;
    setSaving(true);
    setResult(null);
    setCompileError(null);
    try {
      await api.approveBaseline(confirm, preview);
      setApproved(true);
      onApproved();
    } catch (cause) {
      setBaselineError(toApiError(cause));
    } finally {
      dialog.current?.close();
      setSaving(false);
    }
  }

  return (
    <section className={panel} aria-labelledby="compile-heading">
      <h2 id="compile-heading" className="mb-3 text-sm font-semibold">编译闸门</h2>
      <div className="flex flex-wrap gap-2">
        <button type="button" className={button} disabled={compiling} onClick={() => void compile()}>
          {compiling ? "校验中…" : "运行编译校验"}
        </button>
        <button type="button" className={button} aria-disabled={reading} onClick={() => void readPreview()}>
          {reading ? "读取中…" : "预览保护区"}
        </button>
      </div>
      <p role="status" className="mt-2 text-sm text-ok">
        {approved ? "保护区基线已批准。" : ""}
      </p>
      <OperationError error={baselineError} />
      <OperationError error={compileError} />
      <p role="status" className="mt-2 text-sm text-ok">
        {result ? "E1 编译校验通过" : ""}
      </p>
      {result ? (
        <>
          <ul className="mt-2 space-y-1 text-sm">
            {result.slots.map((slot) => (
              <li key={slot.slot_id}>
                <code>{slot.slot_id}</code> · {slot.count} / {slot.budget} {slot.unit}
                {" · 硬上限 "}{slot.limit}
                {slot.citations.length ? " · 引用 " + slot.citations.join(", ") : ""}
              </li>
            ))}
          </ul>
          <p className="mt-2 break-all text-xs text-muted">
            草稿 SHA-256 <code>{result.source_sha256}</code>
          </p>
        </>
      ) : null}
      <dialog
        ref={dialog}
        aria-labelledby="baseline-heading"
        onClose={() => { setPreview(null); setConfirm(""); }}
        onCancel={(event) => { if (saving) event.preventDefault(); }}
        className="m-auto max-h-[90vh] w-[calc(100%-2rem)] max-w-2xl overflow-auto rounded-md border border-line bg-surface p-5 text-fg backdrop:bg-black/70"
      >
        {preview ? (
          <form onSubmit={(event) => { event.preventDefault(); void approve(); }}>
            <h3 id="baseline-heading" className="font-semibold">
              {preview.approved_protected_text_sha256 ? "刷新保护区基线" : "首次批准保护区基线"}
            </h3>
            <p className="mt-2 break-all text-xs text-muted">草稿 <code>{preview.draft_file}</code></p>
            <dl className="mt-3 space-y-1 break-all text-xs">
              <dt className="text-muted">已批准哈希</dt>
              <dd className="font-mono">{preview.approved_protected_text_sha256 ?? "尚无基线"}</dd>
              <dt className="text-muted">当前保护区哈希</dt>
              <dd className="font-mono">{preview.protected_text_sha256}</dd>
            </dl>
            <pre aria-label="当前保护区文本" tabIndex={0} className={pre}>{preview.protected_text}</pre>
            <label htmlFor="baseline-confirm" className="mt-4 block text-sm">
              输入 REFRESH 确认批准当前保护区
            </label>
            <input
              id="baseline-confirm"
              className="mt-2 w-full rounded-sm border border-line-strong bg-canvas p-2 font-mono"
              value={confirm}
              disabled={saving}
              autoComplete="off"
              spellCheck={false}
              onChange={(event) => setConfirm(event.target.value)}
            />
            <div className="mt-4 flex justify-end gap-2">
              <button type="button" className={button} ref={cancelButton} disabled={saving} onClick={() => dialog.current?.close()}>
                取消
              </button>
              <button type="submit" className={button} disabled={saving || confirm !== "REFRESH"}>
                {saving ? "批准中…" : "批准保护区基线"}
              </button>
            </div>
          </form>
        ) : null}
      </dialog>
    </section>
  );
}

export function DoctorPanel() {
  const [strict, setStrict] = useState(false);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<DoctorResult | null>(null);
  const [error, setError] = useState<ApiError | null>(null);

  async function diagnose() {
    setBusy(true);
    setResult(null);
    setError(null);
    try {
      setResult(await api.doctor(strict));
    } catch (cause) {
      setError(toApiError(cause));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className={panel} aria-labelledby="doctor-heading">
      <h2 id="doctor-heading" className="mb-3 text-sm font-semibold">环境诊断 · pf doctor</h2>
      <div className="flex flex-wrap items-center gap-3">
        <button type="button" className={button} disabled={busy} onClick={() => void diagnose()}>
          {busy ? "诊断中…" : "运行环境诊断"}
        </button>
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={strict} disabled={busy} onChange={(event) => {
            setStrict(event.target.checked);
            setResult(null);
          }} />
          严格模式（Git、Pandoc、Papilot 命令）
        </label>
      </div>
      <OperationError error={error} />
      <p role="status" className="mt-2 text-sm">
        {result ? (result.passed ? "诊断通过" : "诊断未通过") : ""}
      </p>
      {result ? (
        <>
          <DoctorList title="基础运行时与工作区" items={result.checks} />
          <DoctorList title="功能前置条件" items={[...result.tools, ...(result.features ?? [])]} />
        </>
      ) : null}
    </section>
  );
}
