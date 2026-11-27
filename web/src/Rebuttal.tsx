import { useCallback, useEffect, useState } from "react";
import type { FormEvent } from "react";

import { api, ApiError, toApiError } from "./api/client";
import type {
  JobView,
  RebuttalAnchorInput,
  RebuttalDiffReport,
  RebuttalItem,
  RebuttalItemHistory,
  RebuttalLetterExportRecord,
  RebuttalLocationView,
  RebuttalMigrationOption,
  RebuttalRound,
  RebuttalStatus,
  RebuttalTreatment,
} from "./api/types";
import { Badge, type Tone } from "./components/Badge";
import { ErrorBanner } from "./components/Feedback";
import {
  DiffBuildPanel,
  LetterExportPanel,
  LocationsPanel,
} from "./components/RebuttalPanels";

const panel = "min-w-0 space-y-4 rounded-md border border-line bg-surface p-5";
const field = "w-full min-w-0 rounded-sm border border-line-strong bg-canvas px-3 py-2 text-sm text-fg";
const button =
  "rounded-sm border border-line-strong bg-surface px-3 py-2 text-sm font-medium text-fg hover:bg-surface-raised disabled:cursor-not-allowed disabled:opacity-50";

const STATUS_TONE: Record<RebuttalStatus, Tone> = {
  pending: "muted",
  drafting: "warn",
  completed: "ok",
};

const STATUS_LABEL: Record<RebuttalStatus, string> = {
  pending: "待处理",
  drafting: "草拟中",
  completed: "已完成",
};

interface AnchorDraft {
  anchor_id?: string | null;
  tex_path: string;
  source_quote: string;
  context_before: string;
  context_after: string;
  visible_quote: string;
  source_line_hint: string;
}

function emptyAnchor(): AnchorDraft {
  return {
    anchor_id: null,
    tex_path: "",
    source_quote: "",
    context_before: "",
    context_after: "",
    visible_quote: "",
    source_line_hint: "",
  };
}

function toAnchorDrafts(item: RebuttalItem): AnchorDraft[] {
  return item.anchors.map((a) => ({
    anchor_id: a.anchor_id,
    tex_path: a.tex_path,
    source_quote: a.source_quote,
    context_before: a.context_before ?? "",
    context_after: a.context_after ?? "",
    visible_quote: a.visible_quote ?? "",
    source_line_hint: a.source_line_hint === null ? "" : String(a.source_line_hint),
  }));
}

function serializeAnchors(drafts: AnchorDraft[]): RebuttalAnchorInput[] {
  return drafts
    .filter(
      (a) =>
        a.tex_path.trim() ||
        a.source_quote.trim() ||
        a.context_before.trim() ||
        a.context_after.trim() ||
        a.visible_quote.trim() ||
        a.source_line_hint.trim(),
    )
    .map((a) => {
      const parsedHint = a.source_line_hint.trim()
        ? Number.parseInt(a.source_line_hint.trim(), 10)
        : null;
      return {
        anchor_id: a.anchor_id || undefined,
        tex_path: a.tex_path.trim(),
        source_quote: a.source_quote.trim(),
        context_before: a.context_before.trim() ? a.context_before : null,
        context_after: a.context_after.trim() ? a.context_after : null,
        visible_quote: a.visible_quote.trim() ? a.visible_quote.trim() : null,
        source_line_hint: parsedHint !== null && !Number.isNaN(parsedHint) ? parsedHint : null,
      };
    });
}

function initialUrlState() {
  const params = new URLSearchParams(window.location.search);
  return {
    round: params.get("round") ?? "",
    item: params.get("item") ?? "",
    run: params.get("run") ?? "",
  };
}

function syncUrlState(roundId: string, itemId: string, runId: string) {
  const params = new URLSearchParams();
  if (roundId) params.set("round", roundId);
  if (itemId) params.set("item", itemId);
  if (runId) params.set("run", runId);
  const query = params.toString();
  const nextUrl = query ? `/rebuttal?${query}` : "/rebuttal";
  window.history.replaceState(null, "", nextUrl);
}

export default function Rebuttal() {
  const initial = initialUrlState();
  const [rounds, setRounds] = useState<RebuttalRound[]>([]);
  const [migrations, setMigrations] = useState<RebuttalMigrationOption[]>([]);
  const [selectedRoundId, setSelectedRoundId] = useState(initial.round);
  const [selectedItemId, setSelectedItemId] = useState(initial.item);
  const [selectedRunId, setSelectedRunId] = useState(initial.run);

  const [items, setItems] = useState<RebuttalItem[]>([]);
  const [history, setHistory] = useState<RebuttalItemHistory[]>([]);
  const [runs, setRuns] = useState<RebuttalDiffReport[]>([]);
  const [locations, setLocations] = useState<RebuttalLocationView[]>([]);
  const [exportsList, setExportsList] = useState<RebuttalLetterExportRecord[]>([]);

  const [diffJob, setDiffJob] = useState<JobView | null>(null);
  const [refreshJob, setRefreshJob] = useState<JobView | null>(null);

  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<ApiError | null>(null);

  const [newRoundName, setNewRoundName] = useState("");
  const [creatingRound, setCreatingRound] = useState(false);

  const [showAddItem, setShowAddItem] = useState(false);
  const [addReviewer, setAddReviewer] = useState("Reviewer 1");
  const [addOrder, setAddOrder] = useState("1");
  const [addTreatment, setAddTreatment] = useState<RebuttalTreatment>("manuscript_change");
  const [addComment, setAddComment] = useState("");
  const [addReply, setAddReply] = useState("");
  const [addAnchors, setAddAnchors] = useState<AnchorDraft[]>([emptyAnchor()]);
  const [addBusy, setAddBusy] = useState(false);
  const [addError, setAddError] = useState<ApiError | null>(null);

  // Item editor state (preserved across HTTP 409 conflicts).
  const [editVersion, setEditVersion] = useState<number>(1);
  const [editComment, setEditComment] = useState("");
  const [editReply, setEditReply] = useState("");
  const [editTreatment, setEditTreatment] = useState<RebuttalTreatment>("explain_only");
  const [editAnchors, setEditAnchors] = useState<AnchorDraft[]>([]);
  const [savingItem, setSavingItem] = useState(false);
  const [saveError, setSaveError] = useState<ApiError | null>(null);
  const [conflictServerItem, setConflictServerItem] = useState<RebuttalItem | null>(null);

  const applyItemToEditor = useCallback((item: RebuttalItem) => {
    setEditVersion(item.version);
    setEditComment(item.comment);
    setEditReply(item.reply);
    setEditTreatment(item.treatment);
    setEditAnchors(toAnchorDrafts(item));
    setSaveError(null);
    setConflictServerItem(null);
  }, []);

  const loadRoundBundle = useCallback(
    async (roundId: string, preferredRunId?: string, preferredItemId?: string) => {
      if (!roundId) {
        setItems([]);
        setRuns([]);
        setLocations([]);
        setExportsList([]);
        return;
      }
      const [itemsPayload, runsPayload, exportsPayload] = await Promise.all([
        api.rebuttalItems(roundId),
        api.rebuttalRuns(roundId),
        api.rebuttalExports(roundId),
      ]);
      const loadedItems = itemsPayload.items;
      const loadedRuns = runsPayload.runs;
      setItems(loadedItems);
      setRuns(loadedRuns);
      setExportsList(exportsPayload.exports);
      setDiffJob(runsPayload.last_diff_job ?? null);

      const nextRunId =
        preferredRunId && loadedRuns.some((r) => r.run_id === preferredRunId)
          ? preferredRunId
          : (loadedRuns.find((r) => r.status === "succeeded")?.run_id ??
            loadedRuns[0]?.run_id ??
            "");
      setSelectedRunId(nextRunId);

      const selectedRunObj = loadedRuns.find((r) => r.run_id === nextRunId) ?? null;
      const succeededRunId =
        selectedRunObj && selectedRunObj.status === "succeeded" ? selectedRunObj.run_id : null;
      const locsPayload = await api.rebuttalLocations(roundId, succeededRunId, true);
      setLocations(locsPayload.locations);
      setRefreshJob(locsPayload.last_refresh_job ?? null);

      const nextItem =
        (preferredItemId && loadedItems.find((it) => it.item_id === preferredItemId)) ||
        loadedItems[0] ||
        null;
      setSelectedItemId(nextItem?.item_id ?? "");
      if (nextItem) {
        applyItemToEditor(nextItem);
        const hist = await api.rebuttalItemHistory(nextItem.item_id);
        setHistory(hist.history);
      } else {
        setHistory([]);
      }
    },
    [applyItemToEditor],
  );

  const refreshAll = useCallback(async () => {
    setLoading(true);
    setLoadError(null);
    try {
      const [optionsData, roundsData] = await Promise.all([
        api.rebuttalOptions(),
        api.rebuttalRounds(),
      ]);
      setMigrations(optionsData.migrations);
      setRounds(roundsData.rounds);

      const activeRound =
        (selectedRoundId &&
          roundsData.rounds.some((r) => r.round_id === selectedRoundId) &&
          selectedRoundId) ||
        roundsData.rounds[0]?.round_id ||
        "";
      setSelectedRoundId(activeRound);
      if (activeRound) {
        await loadRoundBundle(activeRound, selectedRunId, selectedItemId);
      }
    } catch (cause) {
      setLoadError(toApiError(cause));
    } finally {
      setLoading(false);
    }
  }, [loadRoundBundle, selectedItemId, selectedRoundId, selectedRunId]);

  useEffect(() => {
    void refreshAll();
    // Initial mount load only; subsequent changes are driven by explicit handlers.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    syncUrlState(selectedRoundId, selectedItemId, selectedRunId);
  }, [selectedRoundId, selectedItemId, selectedRunId]);

  // Poll active R2 diff build job.
  useEffect(() => {
    if (!diffJob || (diffJob.status !== "queued" && diffJob.status !== "running")) return;
    let cancelled = false;
    const timer = window.setTimeout(async () => {
      try {
        const res = await api.job(diffJob.job_id);
        if (cancelled) return;
        setDiffJob(res.job);
        if (res.job.status === "succeeded" || res.job.status === "failed") {
          const payload = res.job.status === "failed" ? res.job.error?.details : res.job.result;
          const runObj = payload?.run as RebuttalDiffReport | undefined;
          if (selectedRoundId) {
            await loadRoundBundle(selectedRoundId, runObj?.run_id ?? selectedRunId, selectedItemId);
          }
        }
      } catch (cause) {
        if (!cancelled) setLoadError(toApiError(cause));
      }
    }, 600);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [diffJob, loadRoundBundle, selectedItemId, selectedRoundId, selectedRunId]);

  // Poll active R3 location refresh job.
  useEffect(() => {
    if (!refreshJob || (refreshJob.status !== "queued" && refreshJob.status !== "running")) return;
    let cancelled = false;
    const timer = window.setTimeout(async () => {
      try {
        const res = await api.job(refreshJob.job_id);
        if (cancelled) return;
        setRefreshJob(res.job);
        if ((res.job.status === "succeeded" || res.job.status === "failed") && selectedRoundId) {
          await loadRoundBundle(selectedRoundId, selectedRunId, selectedItemId);
        }
      } catch (cause) {
        if (!cancelled) setLoadError(toApiError(cause));
      }
    }, 600);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [loadRoundBundle, refreshJob, selectedItemId, selectedRoundId, selectedRunId]);

  async function selectRound(roundId: string) {
    setDiffJob(null);
    setRefreshJob(null);
    setSelectedRoundId(roundId);
    setSelectedItemId("");
    setSelectedRunId("");
    setSaveError(null);
    setConflictServerItem(null);
    try {
      await loadRoundBundle(roundId);
    } catch (cause) {
      setLoadError(toApiError(cause));
    }
  }

  async function selectItem(item: RebuttalItem) {
    setSelectedItemId(item.item_id);
    applyItemToEditor(item);
    try {
      const hist = await api.rebuttalItemHistory(item.item_id);
      setHistory(hist.history);
    } catch (cause) {
      setLoadError(toApiError(cause));
    }
  }

  async function selectRun(runId: string) {
    setSelectedRunId(runId);
    if (!selectedRoundId) return;
    const runObj = runs.find((r) => r.run_id === runId) ?? null;
    const succeededRunId = runObj && runObj.status === "succeeded" ? runObj.run_id : null;
    try {
      const locsPayload = await api.rebuttalLocations(selectedRoundId, succeededRunId, true);
      setLocations(locsPayload.locations);
    } catch (cause) {
      setLoadError(toApiError(cause));
    }
  }

  async function handleCreateRound(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!newRoundName.trim() || creatingRound) return;
    setCreatingRound(true);
    setLoadError(null);
    try {
      const created = await api.createRebuttalRound(newRoundName.trim());
      setNewRoundName("");
      const roundsData = await api.rebuttalRounds();
      setRounds(roundsData.rounds);
      await selectRound(created.round.round_id);
    } catch (cause) {
      setLoadError(toApiError(cause));
    } finally {
      setCreatingRound(false);
    }
  }

  async function handleAddItem(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!selectedRoundId || addBusy) return;
    setAddBusy(true);
    setAddError(null);
    try {
      const orderNum = Number.parseInt(addOrder.trim(), 10);
      const created = await api.createRebuttalItem(selectedRoundId, {
        reviewer: addReviewer.trim(),
        order: Number.isNaN(orderNum) ? 1 : orderNum,
        comment: addComment,
        reply: addReply,
        treatment: addTreatment,
        anchors: serializeAnchors(addAnchors),
      });
      setShowAddItem(false);
      setAddComment("");
      setAddReply("");
      setAddAnchors([emptyAnchor()]);
      await loadRoundBundle(selectedRoundId, selectedRunId, created.item.item_id);
    } catch (cause) {
      setAddError(toApiError(cause));
    } finally {
      setAddBusy(false);
    }
  }

  const selectedItem = items.find((item) => item.item_id === selectedItemId) ?? null;
  const selectedRun = runs.find((run) => run.run_id === selectedRunId) ?? null;

  async function saveSelectedItem(targetStatus?: RebuttalStatus) {
    if (!selectedItem || savingItem) return;
    setSavingItem(true);
    setSaveError(null);
    setConflictServerItem(null);
    try {
      const updated = await api.updateRebuttalItem(selectedItem.item_id, {
        expected_version: editVersion,
        comment: editComment,
        reply: editReply,
        treatment: editTreatment,
        status: targetStatus,
        anchors: serializeAnchors(editAnchors),
      });
      await loadRoundBundle(selectedRoundId, selectedRunId, updated.item.item_id);
    } catch (cause) {
      const err = toApiError(cause);
      setSaveError(err);
      if (err.status === 409) {
        // Keep the user's unsaved form state intact and fetch the latest server record for comparison.
        try {
          const latest = await api.rebuttalItem(selectedItem.item_id);
          setConflictServerItem(latest.item);
        } catch {
          // Keep conflict banner even if background fetch fails.
        }
      }
    } finally {
      setSavingItem(false);
    }
  }

  const currentVersionConflict =
    saveError?.status === 409
      ? (conflictServerItem?.version ??
        (typeof saveError.details?.current_version === "number"
          ? saveError.details.current_version
          : null))
      : null;

  return (
    <div className="min-h-screen">
      <a
        href="#rebuttal-content"
        className="sr-only focus:not-sr-only focus:fixed focus:top-3 focus:left-3 focus:z-10 focus:bg-surface focus:px-4 focus:py-2"
      >
        跳到审稿回复内容
      </a>

      <header className="border-b border-line bg-surface">
        <div className="mx-auto flex w-full max-w-7xl flex-col gap-3 px-4 py-5 sm:px-6 md:flex-row md:items-center md:justify-between">
          <div className="min-w-0">
            <p className="text-[11px] font-semibold tracking-[0.22em] text-accent">
              PAPERFLOW · PHASE 2
            </p>
            <h1 className="mt-1 text-2xl font-semibold tracking-tight text-fg">审稿回复工作台</h1>
          </div>
          <nav aria-label="审稿回复导航" className="flex flex-wrap items-center gap-3 text-sm">
            <a href="/" className="rounded-sm px-2.5 py-1.5 font-semibold text-accent hover:bg-surface-raised">
              返回工作区
            </a>
            <a href="/submission" className="rounded-sm px-2.5 py-1.5 font-semibold text-accent hover:bg-surface-raised">
              期刊迁徙
            </a>
            <a href="/review" className="rounded-sm px-2.5 py-1.5 font-semibold text-accent hover:bg-surface-raised">
              Word 审阅
            </a>
            <button type="button" className={button} onClick={() => void refreshAll()} disabled={loading}>
              {loading ? "读取中…" : "重新读取"}
            </button>
          </nav>
        </div>
      </header>

      <main id="rebuttal-content" tabIndex={-1} className="mx-auto w-full max-w-7xl space-y-6 px-4 py-6 sm:px-6">
        {loadError ? (
          <ErrorBanner
            title="加载审稿回复工作台失败"
            code={loadError.code}
            message={loadError.message}
            hint={loadError.hint}
            onRetry={() => void refreshAll()}
          />
        ) : null}

        {/* Round selection & creation */}
        <section aria-labelledby="round-bar-heading" className={panel}>
          <h2 id="round-bar-heading" className="text-base font-semibold text-fg">
            1. 选择或创建返修批次
          </h2>
          <div className="grid gap-4 md:grid-cols-2">
            <label className="block space-y-1">
              <span className="text-xs font-medium text-muted">当前返修批次</span>
              <select
                aria-label="当前返修批次"
                className={field}
                value={selectedRoundId}
                onChange={(event) => void selectRound(event.target.value)}
              >
                {rounds.length === 0 ? <option value="">暂无返修批次</option> : null}
                {rounds.map((round) => (
                  <option key={round.round_id} value={round.round_id}>
                    {round.display_name} ({round.round_id.slice(0, 8)})
                  </option>
                ))}
              </select>
            </label>
            <form onSubmit={(event) => void handleCreateRound(event)} className="flex flex-wrap items-end gap-2">
              <label className="min-w-0 flex-1 space-y-1">
                <span className="text-xs font-medium text-muted">新建批次显示名</span>
                <input
                  aria-label="新建批次显示名"
                  className={field}
                  placeholder="例如：首轮返修 / Round 1"
                  value={newRoundName}
                  onChange={(event) => setNewRoundName(event.target.value)}
                  disabled={creatingRound}
                />
              </label>
              <button
                type="submit"
                className="primary-action shrink-0"
                disabled={creatingRound || !newRoundName.trim()}
              >
                {creatingRound ? "创建中…" : "创建批次"}
              </button>
            </form>
          </div>
        </section>

        {selectedRoundId ? (
          <>
            {/* Items list + Side-by-side Comment / Reply & Anchors workspace */}
            <section aria-labelledby="items-board-heading" className={panel}>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <h2 id="items-board-heading" className="text-base font-semibold text-fg">
                    2. 审稿意见、回复与锚点
                  </h2>
                  <p className="text-xs text-muted">
                    每条回复保存版本号，遇并发冲突返回 HTTP 409 并保留未提交输入。
                  </p>
                </div>
                <button
                  type="button"
                  className={button}
                  onClick={() => {
                    setShowAddItem((prev) => !prev);
                    setAddError(null);
                  }}
                >
                  {showAddItem ? "取消新增" : "新增审稿条目"}
                </button>
              </div>

              {showAddItem ? (
                <form
                  onSubmit={(event) => void handleAddItem(event)}
                  className="space-y-3 rounded-sm border border-line bg-inspector p-4 text-sm"
                >
                  <h3 className="font-semibold">新增审稿条目</h3>
                  <div className="grid gap-3 sm:grid-cols-3">
                    <label className="block space-y-1">
                      <span className="text-xs text-muted">审稿人标签</span>
                      <input
                        aria-label="新增审稿人标签"
                        required
                        className={field}
                        value={addReviewer}
                        onChange={(event) => setAddReviewer(event.target.value)}
                      />
                    </label>
                    <label className="block space-y-1">
                      <span className="text-xs text-muted">顺序编号</span>
                      <input
                        aria-label="新增顺序编号"
                        type="number"
                        min={1}
                        required
                        className={field}
                        value={addOrder}
                        onChange={(event) => setAddOrder(event.target.value)}
                      />
                    </label>
                    <label className="block space-y-1">
                      <span className="text-xs text-muted">处理方式</span>
                      <select
                        aria-label="新增处理方式"
                        className={field}
                        value={addTreatment}
                        onChange={(event) =>
                          setAddTreatment(event.target.value as RebuttalTreatment)
                        }
                      >
                        <option value="manuscript_change">修改稿件 (manuscript_change)</option>
                        <option value="explain_only">仅解释 (explain_only)</option>
                      </select>
                    </label>
                  </div>
                  <label className="block space-y-1">
                    <span className="text-xs text-muted">审稿意见原文</span>
                    <textarea
                      aria-label="新增意见原文"
                      required
                      rows={3}
                      className={field}
                      value={addComment}
                      onChange={(event) => setAddComment(event.target.value)}
                    />
                  </label>
                  <label className="block space-y-1">
                    <span className="text-xs text-muted">初始回复正文（可选）</span>
                    <textarea
                      aria-label="新增回复正文"
                      rows={2}
                      className={field}
                      value={addReply}
                      onChange={(event) => setAddReply(event.target.value)}
                    />
                  </label>
                  {addTreatment === "manuscript_change" ? (
                    <div className="space-y-2">
                      <div className="flex items-center justify-between">
                        <span className="text-xs font-semibold text-muted">初始锚点（可选）</span>
                        <button
                          type="button"
                          className="text-xs font-semibold text-accent hover:underline"
                          onClick={() => setAddAnchors((prev) => [...prev, emptyAnchor()])}
                        >
                          + 添加锚点
                        </button>
                      </div>
                      {addAnchors.map((anchor, index) => (
                        <div key={index} className="grid gap-2 rounded-sm border border-line bg-surface p-3 sm:grid-cols-2">
                          <input
                            aria-label={`新增锚点 ${index + 1} TeX 路径`}
                            className={`${field} font-mono text-xs`}
                            placeholder="TeX 相对路径，例如 sections/body.tex"
                            value={anchor.tex_path}
                            onChange={(event) =>
                              setAddAnchors((prev) =>
                                prev.map((a, i) =>
                                  i === index ? { ...a, tex_path: event.target.value } : a,
                                ),
                              )
                            }
                          />
                          <input
                            aria-label={`新增锚点 ${index + 1} 源码短引文`}
                            className={field}
                            placeholder="用于定位的 TeX 源码短引文"
                            value={anchor.source_quote}
                            onChange={(event) =>
                              setAddAnchors((prev) =>
                                prev.map((a, i) =>
                                  i === index ? { ...a, source_quote: event.target.value } : a,
                                ),
                              )
                            }
                          />
                        </div>
                      ))}
                    </div>
                  ) : null}
                  {addError ? (
                    <ErrorBanner
                      title="新增条目失败"
                      code={addError.code}
                      message={addError.message}
                      hint={addError.hint}
                    />
                  ) : null}
                  <button type="submit" className="primary-action" disabled={addBusy || !addComment.trim()}>
                    {addBusy ? "提交中…" : "确认新增条目"}
                  </button>
                </form>
              ) : null}

              {items.length === 0 ? (
                <p className="text-sm text-muted">当前批次暂无审稿条目，请点击上方「新增审稿条目」。</p>
              ) : (
                <div className="space-y-5">
                  {/* Horizontal/wrapped item selector */}
                  <div role="tablist" aria-label="审稿条目列表" className="flex flex-wrap gap-2">
                    {items.map((item) => {
                      const active = item.item_id === selectedItem?.item_id;
                      return (
                        <button
                          key={item.item_id}
                          type="button"
                          role="tab"
                          aria-selected={active}
                          onClick={() => void selectItem(item)}
                          className={`flex items-center gap-2 rounded-sm border px-3 py-2 text-left text-xs ${
                            active
                              ? "border-accent bg-accent/10 font-semibold text-fg"
                              : "border-line bg-inspector text-fg hover:bg-surface-raised"
                          }`}
                        >
                          <span>
                            {item.reviewer} #{item.order}
                          </span>
                          <Badge tone={STATUS_TONE[item.status]}>{STATUS_LABEL[item.status]}</Badge>
                          <span className="font-mono text-muted">v{item.version}</span>
                        </button>
                      );
                    })}
                  </div>

                  {selectedItem ? (
                    <div className="grid gap-6 md:grid-cols-2">
                      {/* Left column: Reviewer comment reading area & history */}
                      <div className="min-w-0 space-y-4">
                        <div className="rounded-sm border border-line bg-inspector p-4">
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <h3 className="text-sm font-semibold text-fg">
                              {selectedItem.reviewer} · 第 {selectedItem.order} 条意见
                            </h3>
                            <div className="flex items-center gap-2">
                              <Badge tone={STATUS_TONE[selectedItem.status]}>
                                {STATUS_LABEL[selectedItem.status]}
                              </Badge>
                              <span className="font-mono text-xs text-muted">
                                v{selectedItem.version}
                              </span>
                            </div>
                          </div>
                          <p className="mt-3 font-paper text-base leading-relaxed whitespace-pre-wrap wrap-anywhere text-fg">
                            {selectedItem.comment}
                          </p>
                        </div>

                        <label className="block space-y-1">
                          <span className="text-xs font-medium text-muted">编辑意见原文</span>
                          <textarea
                            aria-label="编辑意见原文"
                            rows={4}
                            className={field}
                            value={editComment}
                            onChange={(event) => setEditComment(event.target.value)}
                          />
                        </label>

                        <details className="rounded-sm border border-line bg-inspector p-3 text-xs">
                          <summary className="cursor-pointer font-semibold text-fg">
                            修订历史（只读 · 共 {history.length} 版）
                          </summary>
                          <ul className="mt-3 space-y-2">
                            {history.map((entry) => (
                              <li
                                key={entry.version}
                                className="rounded-sm border border-line bg-surface p-2.5"
                              >
                                <div className="flex flex-wrap items-center justify-between gap-2">
                                  <span className="font-mono font-semibold">
                                    v{entry.version} · {STATUS_LABEL[entry.snapshot.status]}
                                  </span>
                                  <span className="text-muted">
                                    {new Date(entry.changed_at).toLocaleString()}
                                  </span>
                                </div>
                                <p className="mt-1 text-fg wrap-anywhere">
                                  {entry.snapshot.reply || "（空白回复）"}
                                </p>
                              </li>
                            ))}
                          </ul>
                        </details>
                      </div>

                      {/* Right column: Author reply, treatment & anchors editor */}
                      <div className="min-w-0 space-y-4">
                        <label className="block space-y-1">
                          <span className="text-xs font-medium text-muted">处理方式</span>
                          <select
                            aria-label="编辑处理方式"
                            className={field}
                            value={editTreatment}
                            onChange={(event) =>
                              setEditTreatment(event.target.value as RebuttalTreatment)
                            }
                          >
                            <option value="manuscript_change">修改稿件 (manuscript_change)</option>
                            <option value="explain_only">仅解释 (explain_only)</option>
                          </select>
                        </label>

                        <label className="block space-y-1">
                          <span className="text-xs font-medium text-muted">作者回复正文</span>
                          <textarea
                            aria-label="作者回复正文"
                            rows={5}
                            className={field}
                            value={editReply}
                            onChange={(event) => setEditReply(event.target.value)}
                          />
                        </label>

                        <div className="space-y-2 rounded-sm border border-line bg-inspector p-3">
                          <div className="flex items-center justify-between gap-2">
                            <span className="text-xs font-semibold text-fg">
                              稿件锚点（{editAnchors.length} 个）
                            </span>
                            <button
                              type="button"
                              className="text-xs font-semibold text-accent hover:underline"
                              onClick={() => setEditAnchors((prev) => [...prev, emptyAnchor()])}
                            >
                              + 添加锚点
                            </button>
                          </div>

                          {editAnchors.length === 0 ? (
                            <p className="text-xs text-muted">
                              暂无锚点。若处理方式为「修改稿件」，完成前须至少提供一个锚点。
                            </p>
                          ) : null}

                          {editAnchors.map((anchor, index) => (
                            <div
                              key={anchor.anchor_id ?? `new-${index}`}
                              className="space-y-2 rounded-sm border border-line bg-surface p-3 text-xs"
                            >
                              <div className="flex flex-wrap items-center justify-between gap-2">
                                <span className="font-mono text-muted">
                                  {anchor.anchor_id
                                    ? `anchor ${anchor.anchor_id.slice(0, 8)}`
                                    : `新锚点 #${index + 1}`}
                                </span>
                                <button
                                  type="button"
                                  className="text-error hover:underline"
                                  onClick={() =>
                                    setEditAnchors((prev) => prev.filter((_, i) => i !== index))
                                  }
                                >
                                  移除
                                </button>
                              </div>
                              <div className="grid gap-2 sm:grid-cols-2">
                                <input
                                  aria-label={`锚点 ${index + 1} TeX 路径`}
                                  className={`${field} font-mono text-xs`}
                                  placeholder="sections/methods.tex"
                                  value={anchor.tex_path}
                                  onChange={(event) =>
                                    setEditAnchors((prev) =>
                                      prev.map((a, i) =>
                                        i === index ? { ...a, tex_path: event.target.value } : a,
                                      ),
                                    )
                                  }
                                />
                                <input
                                  aria-label={`锚点 ${index + 1} 源行提示`}
                                  type="number"
                                  min={1}
                                  className={field}
                                  placeholder="TeX 源行提示（可选）"
                                  value={anchor.source_line_hint}
                                  onChange={(event) =>
                                    setEditAnchors((prev) =>
                                      prev.map((a, i) =>
                                        i === index
                                          ? { ...a, source_line_hint: event.target.value }
                                          : a,
                                      ),
                                    )
                                  }
                                />
                              </div>
                              <input
                                aria-label={`锚点 ${index + 1} 源码短引文`}
                                className={field}
                                placeholder="用于定位的 TeX 源码短引文"
                                value={anchor.source_quote}
                                onChange={(event) =>
                                  setEditAnchors((prev) =>
                                    prev.map((a, i) =>
                                      i === index ? { ...a, source_quote: event.target.value } : a,
                                    ),
                                  )
                                }
                              />
                              <div className="grid gap-2 sm:grid-cols-2">
                                <input
                                  aria-label={`锚点 ${index + 1} 前文`}
                                  className={field}
                                  placeholder="前文上下文（可选）"
                                  value={anchor.context_before}
                                  onChange={(event) =>
                                    setEditAnchors((prev) =>
                                      prev.map((a, i) =>
                                        i === index
                                          ? { ...a, context_before: event.target.value }
                                          : a,
                                      ),
                                    )
                                  }
                                />
                                <input
                                  aria-label={`锚点 ${index + 1} 后文`}
                                  className={field}
                                  placeholder="后文上下文（可选）"
                                  value={anchor.context_after}
                                  onChange={(event) =>
                                    setEditAnchors((prev) =>
                                      prev.map((a, i) =>
                                        i === index
                                          ? { ...a, context_after: event.target.value }
                                          : a,
                                      ),
                                    )
                                  }
                                />
                              </div>
                            </div>
                          ))}
                        </div>

                        {saveError ? (
                          <div className="space-y-3">
                            <ErrorBanner
                              title={
                                saveError.status === 409
                                  ? "检测到并发版本冲突（已保留你的未提交输入）"
                                  : "保存审稿条目失败"
                              }
                              code={saveError.code}
                              message={saveError.message}
                              hint={saveError.hint}
                            />
                            {saveError.status === 409 && currentVersionConflict !== null ? (
                              <div className="flex flex-wrap items-center gap-2 rounded-sm border border-warn/40 bg-warn/10 p-3 text-xs">
                                <span className="font-medium text-fg">
                                  服务器最新版本为 v{currentVersionConflict}
                                  {conflictServerItem
                                    ? `（服务器当前回复：“${conflictServerItem.reply}”）`
                                    : ""}
                                </span>
                                <button
                                  type="button"
                                  className={button}
                                  onClick={() => {
                                    setEditVersion(currentVersionConflict);
                                    setSaveError(null);
                                  }}
                                >
                                  保留我的输入并同步版本号为 v{currentVersionConflict}
                                </button>
                                <button
                                  type="button"
                                  className={button}
                                  onClick={() => {
                                    if (conflictServerItem) {
                                      applyItemToEditor(conflictServerItem);
                                    } else {
                                      void refreshAll();
                                    }
                                  }}
                                >
                                  放弃本地输入并读取服务器版本
                                </button>
                              </div>
                            ) : null}
                          </div>
                        ) : null}

                        <div className="flex flex-wrap items-center gap-2">
                          <button
                            type="button"
                            className={button}
                            disabled={savingItem}
                            onClick={() => void saveSelectedItem()}
                          >
                            {savingItem ? "保存中…" : `保存修改 (v${editVersion})`}
                          </button>
                          <button
                            type="button"
                            className="primary-action"
                            disabled={savingItem}
                            onClick={() => void saveSelectedItem("completed")}
                          >
                            标记已完成
                          </button>
                          {selectedItem.status === "completed" ? (
                            <button
                              type="button"
                              className={button}
                              disabled={savingItem}
                              onClick={() => void saveSelectedItem("drafting")}
                            >
                              重开为草拟中
                            </button>
                          ) : null}
                        </div>
                      </div>
                    </div>
                  ) : null}
                </div>
              )}
            </section>

            {/* R2 Build panel */}
            <DiffBuildPanel
              roundId={selectedRoundId}
              migrations={migrations}
              runs={runs}
              selectedRunId={selectedRunId}
              onSelectRun={(runId) => void selectRun(runId)}
              diffJob={diffJob}
              disabled={loading}
              onStartDiff={async (body) => {
                setLoadError(null);
                try {
                  const data = await api.startRebuttalDiff(selectedRoundId, body);
                  setDiffJob(data.job);
                } catch (cause) {
                  setLoadError(toApiError(cause));
                }
              }}
            />

            {/* R3 Locations panel */}
            <LocationsPanel
              roundId={selectedRoundId}
              selectedItem={selectedItem}
              selectedRun={selectedRun}
              locations={locations}
              refreshJob={refreshJob}
              onStartRefresh={async (force) => {
                if (!selectedRun) return;
                setLoadError(null);
                try {
                  const data = await api.startRebuttalRefresh(selectedRoundId, {
                    run_id: selectedRun.run_id,
                    force,
                  });
                  setRefreshJob(data.job);
                } catch (cause) {
                  setLoadError(toApiError(cause));
                }
              }}
              onReload={async () => {
                await loadRoundBundle(selectedRoundId, selectedRunId, selectedItemId);
              }}
            />

            {/* R3 Letter Export panel */}
            <LetterExportPanel
              roundId={selectedRoundId}
              items={items}
              selectedRun={selectedRun}
              exportsList={exportsList}
              onExported={async () => {
                await loadRoundBundle(selectedRoundId, selectedRunId, selectedItemId);
              }}
              onJumpToItem={(itemId) => {
                const target = items.find((item) => item.item_id === itemId);
                if (target) void selectItem(target);
              }}
            />
          </>
        ) : null}
      </main>
    </div>
  );
}
