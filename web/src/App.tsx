import { useCallback, useEffect, useRef, useState } from "react";

import type { ApiError } from "./api/client";
import { api, toApiError } from "./api/client";
import type { ErrorDetail, SlotRow, WorkspaceSnapshot } from "./api/types";
import { Badge } from "./components/Badge";
import { CompileGate, DoctorPanel } from "./components/CompileGate";
import { EmptyState, ErrorBanner, Warnings } from "./components/Feedback";
import { SlotCard } from "./components/SlotCard";
import { SlotDrawer } from "./components/SlotDrawer";
import { StatusStrip } from "./components/StatusStrip";

export function slotPath(path: string): string | null {
  const match = /^\/slots\/([^/]+)\/?$/.exec(path);
  if (!match) return null;
  try {
    return decodeURIComponent(match[1]);
  } catch {
    return match[1];
  }
}

function App() {
  const [workspace, setWorkspace] = useState<WorkspaceSnapshot | null>(null);
  const [slots, setSlots] = useState<SlotRow[]>([]);
  const [outlineStatus, setOutlineStatus] = useState<string>("loading");
  const [outlineError, setOutlineError] = useState<ErrorDetail | null>(null);
  const [busy, setBusy] = useState(true);
  const [manualRefresh, setManualRefresh] = useState(0);
  const [loadError, setLoadError] = useState<ApiError | null>(null);

  const [selectedId, setSelectedId] = useState(() => slotPath(window.location.pathname));
  const [detailRevision, setDetailRevision] = useState(0);
  const overview = useRef<HTMLElement>(null);
  const openedFromOverview = useRef(false);
  const [detail, setDetail] = useState<SlotRow | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<ApiError | null>(null);

  const load = useCallback(async (): Promise<SlotRow[] | null> => {
    setBusy(true);
    setLoadError(null);
    try {
      const [workspacePayload, slotsPayload] = await Promise.all([
        api.workspace(),
        api.slots(),
      ]);
      setWorkspace(workspacePayload);
      setSlots(slotsPayload.slots);
      setOutlineStatus(slotsPayload.outline_status);
      setOutlineError(slotsPayload.outline_error);
      return slotsPayload.slots;
    } catch (cause) {
      setLoadError(toApiError(cause));
      return null;
    } finally {
      setBusy(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    const syncLocation = () => setSelectedId(slotPath(window.location.pathname));
    window.addEventListener("popstate", syncLocation);
    return () => window.removeEventListener("popstate", syncLocation);
  }, []);

  useEffect(() => {
    if (selectedId === null) return;
    let current = true;
    setDetail(null);
    setDetailError(null);
    setDetailLoading(true);
    void api.slot(selectedId).then(
      (payload) => { if (current) setDetail(payload.slot); },
      (cause) => { if (current) setDetailError(toApiError(cause)); },
    ).finally(() => { if (current) setDetailLoading(false); });
    return () => { current = false; };
  }, [selectedId, detailRevision]);

  function openSlot(slotId: string) {
    openedFromOverview.current = true;
    window.history.pushState({ fromOverview: true }, "", `/slots/${encodeURIComponent(slotId)}`);
    setSelectedId(slotId);
  }

  const closeSlot = useCallback(() => {
    setSelectedId(null);
    if (openedFromOverview.current && window.history.state?.fromOverview) {
      window.history.back();
    } else {
      window.history.replaceState(null, "", "/");
      overview.current?.focus();
    }
  }, []);

  const refresh = useCallback(async () => {
    await load();
    setDetailRevision((revision) => revision + 1);
  }, [load]);

  const refreshPublishedSlot = useCallback(async (slotId: string) => {
    setManualRefresh((revision) => revision + 1);
    const list = await load();
    const published = list?.find((slot) => slot.slot_id === slotId);
    if (published) {
      setDetail((current) => current?.slot_id === slotId ? published : current);
    }
  }, [load]);

  const ready = Boolean(workspace?.initialized && workspace.outline.status === "ok");
  const uninitialized = Boolean(workspace && !workspace.initialized);
  const outlineMissing = Boolean(
    workspace?.initialized && workspace.outline.status === "missing",
  );
  const outlineInvalid = Boolean(
    workspace?.initialized && workspace.outline.status === "error",
  );

  return (
    <div className="min-h-screen">
      <a href="#overview-content" className="sr-only focus:not-sr-only focus:fixed focus:z-10 focus:top-3 focus:left-3 focus:bg-surface focus:px-4 focus:py-2">
        跳到工作区内容
      </a>
      <header className="border-b border-line bg-surface">
        <div className="mx-auto flex w-full max-w-7xl flex-col gap-4 px-6 py-6 md:flex-row md:items-center md:justify-between">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-[11px] font-semibold tracking-[0.24em] text-accent">
                PAPERFLOW
              </span>
            </div>
            <h1 className="mt-2 truncate text-2xl font-semibold tracking-tight text-fg">
              {workspace?.name ?? "工作区总览"}
            </h1>
          </div>
          <nav aria-label="工作台" className="flex shrink-0 flex-wrap items-center gap-3">
            <a href="/rebuttal" className="rounded-sm px-3 py-2 text-sm font-semibold text-accent hover:bg-surface-raised">
              审稿回复
            </a>
            <a href="/submission" className="rounded-sm px-3 py-2 text-sm font-semibold text-accent hover:bg-surface-raised">
              期刊迁徙
            </a>
            <a href="/review" className="rounded-sm px-3 py-2 text-sm font-semibold text-accent hover:bg-surface-raised">
              Word 审阅
            </a>
            <a href="/assets" className="rounded-sm px-3 py-2 text-sm font-semibold text-accent hover:bg-surface-raised">
              实验资产
            </a>
            <a href="/search" className="rounded-sm px-3 py-2 text-sm font-semibold text-accent hover:bg-surface-raised">
              检索
            </a>
            <a href="/library" className="rounded-sm px-3 py-2 text-sm font-semibold text-accent hover:bg-surface-raised">
              文献库
            </a>
            <Badge tone="accent">只读快照</Badge>
            <button
              type="button"
              onClick={() => {
                setManualRefresh((revision) => revision + 1);
                void refresh();
              }}
              disabled={busy}
              className="rounded-sm border border-line-strong bg-surface px-4 py-2 text-xs font-semibold text-fg hover:bg-surface-raised disabled:cursor-not-allowed disabled:opacity-50"
            >
              {busy ? "读取中…" : "重新读取"}
            </button>
          </nav>
        </div>
      </header>

      <main ref={overview} id="overview-content" tabIndex={-1} className="mx-auto w-full max-w-7xl px-6 py-8">
        {loadError ? (
          <ErrorBanner
            title="无法读取工作区状态"
            code={loadError.code}
            message={loadError.message}
            hint={loadError.hint}
            onRetry={() => void refresh()}
          />
        ) : null}

        {workspace ? <Warnings items={workspace.warnings} /> : null}

        {uninitialized ? (
          <EmptyState
            eyebrow="Empty workspace"
            title="这个目录还没有 PaperFlow 工作区"
            description="初始化后刷新页面即可看到数据库、outline 与槽位状态。"
            steps={[
              'uv run pf init --workspace "<当前工作区>"',
              "创建或复制 prewrite/outline.yaml 与 draft_md/draft.md",
              "点击页面右上角“重新读取”",
            ]}
          />
        ) : null}

        {outlineMissing ? (
          <EmptyState
            eyebrow="Outline missing"
            title="未找到 prewrite/outline.yaml"
            description="槽位总览依赖 outline.yaml 声明槽位、白名单、语言与锁定首尾句。"
            steps={[
              "创建 prewrite/outline.yaml",
              "在 version 1 下声明 slots 与 draft_file",
              "点击页面右上角“重新读取”",
            ]}
          />
        ) : null}

        {outlineInvalid ? (
          <EmptyState
            eyebrow="Outline invalid"
            title="outline.yaml 无法解析"
            description={
              workspace?.outline.error?.message ??
              "请修复 YAML 语法与槽位声明后重新读取。"
            }
            steps={[
              "检查 YAML 缩进与 slots 结构",
              "确认每个槽位在草稿中有唯一一对围栏",
              "点击页面右上角“重新读取”",
            ]}
          />
        ) : null}

        {ready ? (
          <section aria-labelledby="slots-heading">
            <div className="mb-4 flex flex-wrap items-end justify-between gap-3">
              <div>
                <h2
                  id="slots-heading"
                  className="text-sm font-semibold uppercase tracking-[0.16em] text-fg"
                >
                  槽位
                </h2>
                <p className="mt-1 text-xs text-muted">
                  {slots.length} 个槽位 · 来自 outline.yaml 与草稿围栏的只读快照
                </p>
              </div>
              <div className="flex items-center gap-2">
                <Badge tone={outlineStatus === "ok" ? "ok" : "error"}>
                  {outlineStatus === "ok" ? "outline 已加载" : "outline 异常"}
                </Badge>
                {outlineError ? <Badge tone="error">{outlineError.error_code}</Badge> : null}
              </div>
            </div>

            {slots.length === 0 ? (
              <EmptyState
                eyebrow="No slots"
                title="outline 尚未声明槽位"
                description="在 outline.yaml 的 slots 下添加至少一个槽位，然后在草稿中写入对应的一对围栏。"
                steps={[
                  "在 prewrite/outline.yaml 添加 slots.<slot_id>",
                  "在草稿中加入 SLOT_START / SLOT_END 围栏",
                  "点击页面右上角“重新读取”",
                ]}
              />
            ) : (
              <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
                {slots.map((slot) => (
                  <SlotCard
                    key={slot.slot_id}
                    slot={slot}
                    onOpen={openSlot}
                  />
                ))}
              </div>
            )}
          </section>
        ) : null}

        {workspace ? (
          <details className="mt-6 rounded-lg border border-line bg-surface p-4">
            <summary className="cursor-pointer text-sm font-semibold text-accent">工作区状态、编译与诊断</summary>
            <p className="my-4 font-mono text-xs text-muted wrap-anywhere">{workspace.path}</p>
            <StatusStrip workspace={workspace} />
            <CompileGate key={manualRefresh} onApproved={() => void refresh()} />
            <DoctorPanel />
          </details>
        ) : null}

        <footer className="mt-12 border-t border-line pt-5 text-[11px] leading-5 text-muted">
          PaperFlow · 本地工作台
        </footer>
      </main>

      {selectedId ? (
        <SlotDrawer
          key={selectedId}
          slotId={selectedId}
          slot={detail?.slot_id === selectedId ? detail : null}
          loading={detailLoading}
          error={detailError}
          onClose={closeSlot}
          onPublished={refreshPublishedSlot}
        />
      ) : null}
    </div>
  );
}

export default App;
