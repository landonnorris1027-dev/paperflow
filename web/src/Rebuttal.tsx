import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";

import { BookOpenCheck, FileDiff, FileSearch, Sparkles } from "lucide-react";

import { api, ApiError, toApiError } from "./api/client";
import type {
  AgentTask,
  BlockDiffDocument,
  DocumentSection,
  JobView,
  RebuttalAnchorInput,
  RebuttalDiffReport,
  RebuttalDraftRecord,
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
import { Button } from "./components/ui/button";
import { Input } from "./components/ui/input";
import { Select } from "./components/ui/select";
import { Textarea } from "./components/ui/textarea";
import { sanitizeWriterMessage } from "./lib/uiText";

const panel = "min-w-0 space-y-4 rounded-lg border border-line bg-surface p-5 paper-sheet";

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

const anchorDetails = [
  { key: "source_line_hint", label: "TeX 源行提示", numeric: true },
  { key: "visible_quote", label: "PDF 可见短引" },
  { key: "context_before", label: "前文上下文" },
  { key: "context_after", label: "后文上下文" },
] as const;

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

export interface RebuttalProps {
  docSections?: DocumentSection[];
  docSha256?: string;
  pendingDiffs?: BlockDiffDocument[];
  agentTasks?: AgentTask[];
  rebuttalRefreshSeq?: number;
  onJumpToManuscript?: (filePath: string, sectionId?: string | null) => void;
  onOpenDiff?: (taskId: string) => void;
  onOpenEvidence?: (section: DocumentSection) => void;
  onDraftReplyWithAi?: (item: RebuttalItem, section: DocumentSection | null) => Promise<void> | void;
}

export default function Rebuttal({
  docSections = [],
  docSha256,
  pendingDiffs = [],
  agentTasks = [],
  rebuttalRefreshSeq = 0,
  onJumpToManuscript,
  onOpenDiff,
  onOpenEvidence,
  onDraftReplyWithAi,
}: RebuttalProps = {}) {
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

  const [editVersion, setEditVersion] = useState<number>(1);
  const [editComment, setEditComment] = useState("");
  const [editReply, setEditReply] = useState("");
  const [editTreatment, setEditTreatment] = useState<RebuttalTreatment>("explain_only");
  const [editAnchors, setEditAnchors] = useState<AnchorDraft[]>([]);
  const [savingItem, setSavingItem] = useState(false);
  const [saveError, setSaveError] = useState<ApiError | null>(null);
  const [conflictServerItem, setConflictServerItem] = useState<RebuttalItem | null>(null);
  const [concurrentItemUpdate, setConcurrentItemUpdate] = useState<RebuttalItem | null>(null);
  const [draftsList, setDraftsList] = useState<RebuttalDraftRecord[]>([]);
  const [assigningDraftId, setAssigningDraftId] = useState<string | null>(null);
  const [draftActionNotice, setDraftActionNotice] = useState<string | null>(null);
  const [draftActionError, setDraftActionError] = useState<ApiError | null>(null);
  const editorItem = useRef<RebuttalItem | null>(null);
  const editorDirty = useRef(false);
  const original = editorItem.current;
  editorDirty.current = Boolean(original && (
    editComment !== original.comment || editReply !== original.reply ||
    editTreatment !== original.treatment ||
    JSON.stringify(editAnchors) !== JSON.stringify(toAnchorDrafts(original))
  ));

  const applyItemToEditor = useCallback((item: RebuttalItem) => {
    editorItem.current = item;
    editorDirty.current = false;
    setEditVersion(item.version);
    setEditComment(item.comment);
    setEditReply(item.reply);
    setEditTreatment(item.treatment);
    setEditAnchors(toAnchorDrafts(item));
    setSaveError(null);
    setConflictServerItem(null);
    setConcurrentItemUpdate(null);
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
      const [itemsPayload, runsPayload, exportsPayload, draftsPayload] = await Promise.all([
        api.rebuttalItems(roundId),
        api.rebuttalRuns(roundId),
        api.rebuttalExports(roundId),
        api.rebuttalDrafts().catch(() => ({ drafts: [] as RebuttalDraftRecord[] })),
      ]);
      const loadedItems = itemsPayload.items;
      const loadedRuns = runsPayload.runs;
      setItems(loadedItems);
      setRuns(loadedRuns);
      setExportsList(exportsPayload.exports);
      setDraftsList(draftsPayload.drafts);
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
        if (editorItem.current?.item_id !== nextItem.item_id || !editorDirty.current) {
          applyItemToEditor(nextItem);
        } else if (nextItem.version !== editVersion) {
          setConcurrentItemUpdate(nextItem);
        }
        const hist = await api.rebuttalItemHistory(nextItem.item_id);
        setHistory(hist.history);
      } else {
        setHistory([]);
      }
    },
    [applyItemToEditor, editVersion],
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
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (rebuttalRefreshSeq > 0 && selectedRoundId) {
      void loadRoundBundle(selectedRoundId, selectedRunId, selectedItemId)
        .catch((cause) => setLoadError(toApiError(cause)));
    }
  }, [rebuttalRefreshSeq, selectedRoundId, selectedRunId, selectedItemId, loadRoundBundle]);

  useEffect(() => {
    if (loading) return;
    const params = new URLSearchParams();
    if (selectedRoundId) params.set("round", selectedRoundId);
    if (selectedItemId) params.set("item", selectedItemId);
    if (selectedRunId) params.set("run", selectedRunId);
    const query = params.toString();
    window.history.replaceState(null, "", query ? `/rebuttal?${query}` : "/rebuttal");
  }, [loading, selectedRoundId, selectedItemId, selectedRunId]);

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
  const [linkedSection, setLinkedSection] = useState<{
    itemId: string;
    section: DocumentSection;
    quote: string;
  } | null>(null);
  const link = linkedSection?.itemId === selectedItemId ? linkedSection : null;
  const linkedTaskIds = new Set(agentTasks.filter(
    (task) => !!selectedItem && task.scope.rebuttal_item_id === selectedItem.item_id,
  ).map((task) => task.worktree_task_id));
  const linkedDiff = pendingDiffs.find((diff) => linkedTaskIds.has(diff.task_id) &&
    diff.hunks.some((hunk) => hunk.status === "pending"));

  useEffect(() => {
    setLinkedSection(null);
    if (!selectedItem?.anchors.length || !docSections.length) return;
    let stale = false;
    const files = [...new Set(docSections.map((section) => section.file_path))];
    void Promise.all(files.map(async (file) => [file, (await api.document(file)).content] as const))
      .then((snapshots) => {
        if (stale) return;
        const documents = new Map(snapshots.map(([file, content]) => [file, content.split(/\r?\n/)]));
        for (const anchor of selectedItem.anchors) {
          for (const quote of [anchor.visible_quote, anchor.source_quote]) {
            if (!quote?.trim()) continue;
            const normalized = quote.trim().replace(/\s+/g, " ");
            const matches = docSections.filter((section) => documents.get(section.file_path)
              ?.slice(section.start_line - 1, section.end_line).join(" ")
              .replace(/\s+/g, " ").includes(normalized));
            if (matches.length === 1) {
              setLinkedSection({ itemId: selectedItem.item_id, section: matches[0], quote });
              return;
            }
          }
        }
      })
      .catch(() => { if (!stale) setLinkedSection(null); });
    return () => { stale = true; };
  }, [docSections, docSha256, selectedItem]);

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
      applyItemToEditor(updated.item);
      await loadRoundBundle(selectedRoundId, selectedRunId, updated.item.item_id);
    } catch (cause) {
      const err = toApiError(cause);
      setSaveError(err);
      if (err.status === 409) {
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
    <div id="rebuttal-content" className="mx-auto w-full max-w-6xl space-y-5 px-4 py-6 sm:px-6">
      {loadError ? (
        <ErrorBanner
          title="无法读取审稿回复数据"
          code={loadError.code}
          message={sanitizeWriterMessage(loadError.message)}
          hint={sanitizeWriterMessage(loadError.hint)}
          onRetry={() => void refreshAll()}
        />
      ) : null}

      <section aria-labelledby="round-bar-heading" className={panel}>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 id="round-bar-heading" className="text-sm font-semibold text-fg">
            1. 返修批次管理
          </h2>
          <Button variant="ghost" size="xs" onClick={() => void refreshAll()} disabled={loading}>
            {loading ? "读取中…" : "重新读取"}
          </Button>
        </div>

        <div className="grid gap-4 md:grid-cols-2">
          <label className="block space-y-1 text-xs">
            <span className="font-medium text-muted">当前返修批次</span>
            <Select
              aria-label="当前返修批次"
              value={selectedRoundId}
              onChange={(event) => void selectRound(event.target.value)}
            >
              {rounds.length === 0 ? <option value="">暂无返修批次</option> : null}
              {rounds.map((round) => (
                <option key={round.round_id} value={round.round_id}>
                  {round.display_name}
                </option>
              ))}
            </Select>
          </label>
          <form onSubmit={(event) => void handleCreateRound(event)} className="flex flex-wrap items-end gap-2">
            <label className="min-w-0 flex-1 space-y-1 text-xs">
              <span className="font-medium text-muted">新建批次名称</span>
              <Input
                aria-label="新建批次显示名"
                placeholder="例如：首轮返修 / Round 1"
                value={newRoundName}
                onChange={(event) => setNewRoundName(event.target.value)}
                disabled={creatingRound}
              />
            </label>
            <Button type="submit" variant="primary" size="md" disabled={creatingRound || !newRoundName.trim()}>
              {creatingRound ? "创建中…" : "创建批次"}
            </Button>
          </form>
        </div>
      </section>

      {selectedRoundId ? (
        <>
          <section aria-labelledby="items-board-heading" className={panel}>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h2 id="items-board-heading" className="text-sm font-semibold text-fg">
                  2. 审稿意见、逐点回复与源码定位
                </h2>
                <p className="text-xs text-muted">每条回复自动记录版本，防止多人或跨标签覆盖。</p>
              </div>
              <Button
                variant="outline"
                size="sm"
                onClick={() => {
                  setShowAddItem((prev) => !prev);
                  setAddError(null);
                }}
              >
                {showAddItem ? "取消新增" : "新增审稿条目"}
              </Button>
            </div>

            {showAddItem ? (
              <form
                onSubmit={(event) => void handleAddItem(event)}
                className="space-y-3 rounded-md border border-line bg-surface-subtle p-4 text-xs"
              >
                <h3 className="text-xs font-semibold text-fg">新增审稿条目</h3>
                <div className="grid gap-3 sm:grid-cols-3">
                  <label className="block space-y-1">
                    <span className="text-muted">审稿人标签</span>
                    <Input
                      aria-label="新增审稿人标签"
                      required
                      value={addReviewer}
                      onChange={(event) => setAddReviewer(event.target.value)}
                    />
                  </label>
                  <label className="block space-y-1">
                    <span className="text-muted">顺序编号</span>
                    <Input
                      aria-label="新增顺序编号"
                      type="number"
                      min={1}
                      required
                      value={addOrder}
                      onChange={(event) => setAddOrder(event.target.value)}
                    />
                  </label>
                  <label className="block space-y-1">
                    <span className="text-muted">处理方式</span>
                    <Select
                      aria-label="新增处理方式"
                      value={addTreatment}
                      onChange={(event) =>
                        setAddTreatment(event.target.value as RebuttalTreatment)
                      }
                    >
                      <option value="manuscript_change">需要修改稿件</option>
                      <option value="explain_only">仅作解释说明</option>
                    </Select>
                  </label>
                </div>
                <label className="block space-y-1">
                  <span className="text-muted">审稿意见原文</span>
                  <Textarea
                    aria-label="新增意见原文"
                    required
                    rows={3}
                    value={addComment}
                    onChange={(event) => setAddComment(event.target.value)}
                  />
                </label>
                <label className="block space-y-1">
                  <span className="text-muted">初始回复草稿（可选）</span>
                  <Textarea
                    aria-label="新增回复正文"
                    rows={2}
                    value={addReply}
                    onChange={(event) => setAddReply(event.target.value)}
                  />
                </label>
                {addTreatment === "manuscript_change" ? (
                  <div className="space-y-2">
                    <div className="flex items-center justify-between">
                      <span className="font-medium text-muted">修改定位（可选）</span>
                      <button
                        type="button"
                        className="cursor-pointer font-medium text-accent hover:underline"
                        onClick={() => setAddAnchors((prev) => [...prev, emptyAnchor()])}
                      >
                        + 添加定位
                      </button>
                    </div>
                    {addAnchors.map((anchor, index) => (
                      <div key={index} className="grid gap-2 rounded-md border border-line bg-surface p-3 sm:grid-cols-2">
                        <Input
                          aria-label={`新增定位 ${index + 1} TeX 路径`}
                          className="font-mono text-xs"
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
                        <Input
                          aria-label={`新增定位 ${index + 1} 原文短引`}
                          placeholder="用于定位的正文短引"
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
                <Button type="submit" variant="primary" size="sm" disabled={addBusy || !addComment.trim()}>
                  {addBusy ? "提交中…" : "确认新增条目"}
                </Button>
              </form>
            ) : null}

            {items.length === 0 ? (
              <p className="text-xs text-muted">当前批次暂无审稿条目，请点击右上角「新增审稿条目」。</p>
            ) : (
              <div className="space-y-5">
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
                        className={`flex cursor-pointer items-center gap-2 rounded-md border px-3 py-1.5 text-left text-xs transition-colors ${
                          active
                            ? "border-accent/40 bg-accent-soft font-semibold text-accent"
                            : "border-line bg-surface text-fg-soft hover:bg-surface-subtle"
                        }`}
                      >
                        <span>
                          {item.reviewer} #{item.order}
                        </span>
                        <Badge tone={STATUS_TONE[item.status]} showDot>{STATUS_LABEL[item.status]}</Badge>
                      </button>
                    );
                  })}
                </div>

                {selectedItem ? (
                  <div className="space-y-4">
                    <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-line bg-surface-subtle px-3.5 py-2.5 text-xs">
                      <div className="flex flex-wrap items-center gap-2 text-muted">
                        {link ? <span>{link.section.title} · {link.section.file_path}</span> : (
                          <span>本条意见暂无可唯一定位的正文章节</span>
                        )}
                        {linkedDiff ? (
                          <Badge tone="warn">有待审阅 Diff</Badge>
                        ) : null}
                      </div>
                      <div className="flex flex-wrap items-center gap-1.5">
                        {onDraftReplyWithAi ? (
                          <Button
                            variant="soft"
                            size="xs"
                            onClick={() => void onDraftReplyWithAi(selectedItem, link?.section ?? null)}
                          >
                            <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />
                            AI 起草回复
                          </Button>
                        ) : null}
                        {onJumpToManuscript && link ? (
                          <Button
                            variant="outline"
                            size="xs"
                            onClick={() => onJumpToManuscript(link.section.file_path, link.section.section_id)}
                          >
                            <FileSearch className="h-3.5 w-3.5" aria-hidden="true" />
                            定位正文章节
                          </Button>
                        ) : null}
                        {onOpenDiff && linkedDiff ? (
                          <Button variant="outline" size="xs" onClick={() => onOpenDiff(linkedDiff.task_id)}>
                            <FileDiff className="h-3.5 w-3.5" aria-hidden="true" />
                            查看 Diff
                          </Button>
                        ) : null}
                        {onOpenEvidence && link ? (
                          <Button variant="outline" size="xs" onClick={() => onOpenEvidence(link.section)}>
                            <BookOpenCheck className="h-3.5 w-3.5" aria-hidden="true" />
                            右栏证据溯源
                          </Button>
                        ) : null}
                      </div>
                    </div>
                    {link ? <blockquote className="border-l-2 border-line pl-3 text-sm">{link.quote}</blockquote> : null}

                    <div className="grid gap-6 md:grid-cols-2">
                    <div className="min-w-0 space-y-4">
                      <div className="rounded-md border border-line bg-surface-subtle p-4">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <h3 className="text-xs font-semibold text-fg">
                            {selectedItem.reviewer} · 第 {selectedItem.order} 条意见
                          </h3>
                          <Badge tone={STATUS_TONE[selectedItem.status]} showDot>
                            {STATUS_LABEL[selectedItem.status]}
                          </Badge>
                        </div>
                        <p className="mt-2.5 font-paper text-sm leading-relaxed whitespace-pre-wrap wrap-anywhere text-fg">
                          {selectedItem.comment}
                        </p>
                      </div>

                      <label className="block space-y-1 text-xs">
                        <span className="font-medium text-muted">编辑意见原文</span>
                        <Textarea
                          aria-label="编辑意见原文"
                          rows={4}
                          value={editComment}
                          onChange={(event) => setEditComment(event.target.value)}
                        />
                      </label>

                      <details className="rounded-md border border-line bg-surface-subtle p-3 text-xs">
                        <summary className="cursor-pointer font-medium text-fg">
                          历史修订版本（共 {history.length} 版）
                        </summary>
                        <ul className="mt-2.5 space-y-2">
                          {history.map((entry) => (
                            <li key={entry.version} className="rounded border border-line bg-surface p-2.5">
                              <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
                                <span className="font-mono font-semibold text-fg">
                                  v{entry.version} · {STATUS_LABEL[entry.snapshot.status]}
                                </span>
                                <span className="text-muted">
                                  {new Date(entry.changed_at).toLocaleString()}
                                </span>
                              </div>
                              <p className="mt-1 text-fg-soft wrap-anywhere">
                                {entry.snapshot.reply || "（空白回复）"}
                              </p>
                            </li>
                          ))}
                        </ul>
                      </details>
                    </div>

                    <div className="min-w-0 space-y-4">
                      <label className="block space-y-1 text-xs">
                        <span className="font-medium text-muted">处理方式</span>
                        <Select
                          aria-label="编辑处理方式"
                          value={editTreatment}
                          onChange={(event) =>
                            setEditTreatment(event.target.value as RebuttalTreatment)
                          }
                        >
                          <option value="manuscript_change">需要修改稿件</option>
                          <option value="explain_only">仅作解释说明</option>
                        </Select>
                      </label>

                      <label className="block space-y-1 text-xs">
                        <span className="font-medium text-muted">作者回复正文</span>
                        <Textarea
                          aria-label="作者回复正文"
                          rows={5}
                          value={editReply}
                          onChange={(event) => setEditReply(event.target.value)}
                        />
                      </label>

                      <div className="space-y-2 rounded-md border border-line bg-surface-subtle p-3 text-xs">
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-medium text-muted">稿件修改定位（{editAnchors.length}）</span>
                          <button
                            type="button"
                            className="cursor-pointer font-medium text-accent hover:underline"
                            onClick={() => setEditAnchors((prev) => [...prev, emptyAnchor()])}
                          >
                            + 添加定位
                          </button>
                        </div>
                        {editAnchors.map((anchor, index) => (
                          <div key={index} className="space-y-2 rounded border border-line bg-surface p-2.5">
                            <div className="flex items-center justify-between gap-2">
                              <span className="font-medium text-muted">定位 #{index + 1}</span>
                              <button
                                type="button"
                                className="cursor-pointer text-error hover:underline"
                                onClick={() =>
                                  setEditAnchors((prev) => prev.filter((_, i) => i !== index))
                                }
                              >
                                移除
                              </button>
                            </div>
                            <Input
                              aria-label={`定位 ${index + 1} TeX 路径`}
                              className="h-8 font-mono text-xs"
                              placeholder="TeX 文件路径"
                              value={anchor.tex_path}
                              onChange={(event) =>
                                setEditAnchors((prev) =>
                                  prev.map((a, i) =>
                                    i === index ? { ...a, tex_path: event.target.value } : a,
                                  ),
                                )
                              }
                            />
                            <Input
                              aria-label={`定位 ${index + 1} 原文短引`}
                              className="h-8 text-xs"
                              placeholder="用于定位的原文字句"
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
                              {anchorDetails.map((field) => (
                                <label key={field.key} className="min-w-0 space-y-1 text-xs text-muted">
                                  <span>{field.label}（可选）</span>
                                  <Input
                                    aria-label={`定位 ${index + 1} ${field.label}`}
                                    type={"numeric" in field ? "number" : "text"}
                                    min={"numeric" in field ? 1 : undefined}
                                    value={anchor[field.key]}
                                    onChange={(event) => {
                                      const value = event.target.value;
                                      setEditAnchors((prev) => prev.map((item, i) =>
                                        i === index ? { ...item, [field.key]: value } : item));
                                    }}
                                  />
                                </label>
                              ))}
                            </div>
                          </div>
                        ))}
                      </div>

                      {concurrentItemUpdate && selectedItem ? (
                        <div
                          role="alert"
                          className="rounded-md border border-warn/40 bg-warn-soft p-3 text-xs text-fg"
                        >
                          <p className="font-semibold text-warn">
                            后台或协同进程已将本条目更新至 v{concurrentItemUpdate.version}，您的当前编辑内容已完整保留未被覆盖。
                          </p>
                          <div className="mt-2 flex flex-wrap gap-2">
                            <Button
                              variant="outline"
                              size="xs"
                              onClick={() => applyItemToEditor(concurrentItemUpdate)}
                            >
                              放弃未保存修改并载入最新 v{concurrentItemUpdate.version}
                            </Button>
                            <Button
                              variant="soft"
                              size="xs"
                              onClick={() => {
                                setEditVersion(concurrentItemUpdate.version);
                                setConcurrentItemUpdate(null);
                              }}
                            >
                              保留当前输入并准备以 v{concurrentItemUpdate.version} 保存
                            </Button>
                          </div>
                        </div>
                      ) : null}

                      {saveError ? (
                        <div className="space-y-2">
                          <ErrorBanner
                            title="保存审稿条目失败"
                            code={saveError.code}
                            message={saveError.message}
                            hint={saveError.hint}
                          />
                          {saveError.status === 409 ? (
                            <div className="rounded-md border border-warn/30 bg-warn/5 p-3 text-xs">
                              <p className="font-semibold text-warn">
                                检测到新版本（当前版本 v{currentVersionConflict ?? "?"}），您的编辑已保留。
                              </p>
                              {conflictServerItem?.reply ? (
                                <p className="mt-2 whitespace-pre-wrap break-words">
                                  服务器当前回复：{conflictServerItem.reply}
                                </p>
                              ) : null}
                              <div className="mt-2 flex flex-wrap gap-2">
                                {currentVersionConflict !== null ? (
                                  <Button variant="outline" size="xs" onClick={() => {
                                    setEditVersion(currentVersionConflict);
                                    setSaveError(null);
                                    setConflictServerItem(null);
                                  }}>保留我的输入并同步版本号为 v{currentVersionConflict}</Button>
                                ) : null}
                                {conflictServerItem ? (
                                  <Button variant="outline" size="xs" onClick={() => applyItemToEditor(conflictServerItem)}>
                                    放弃本地改动并加载最新版
                                  </Button>
                                ) : null}
                              </div>
                            </div>
                          ) : null}
                        </div>
                      ) : null}

                      <div className="flex flex-wrap gap-2">
                        <Button
                          variant="primary"
                          size="sm"
                          disabled={savingItem}
                          onClick={() => void saveSelectedItem()}
                        >
                          {savingItem ? "保存中…" : "保存修改"}
                        </Button>
                        <Button
                          variant="outline"
                          size="sm"
                          disabled={savingItem}
                          onClick={() => void saveSelectedItem("drafting")}
                        >
                          标记草拟中
                        </Button>
                        <Button
                          variant="accept"
                          size="sm"
                          disabled={savingItem}
                          onClick={() => void saveSelectedItem("completed")}
                        >
                          标记已完成
                        </Button>
                      </div>
                    </div>
                    </div>
                  </div>
                ) : null}
              </div>
            )}
          </section>

          {draftsList.length > 0 ? (
            <section aria-label="独立与冲突保留的审稿回复草稿" className={panel}>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="text-sm font-semibold text-fg">
                  AI 生成的完整回复草稿记录（{draftsList.length} 条）
                </h2>
                <span className="text-xs text-muted">
                  独立草稿或冲突保留草稿均可在此完整回看并按版本锁写回当前选中条目
                </span>
              </div>
              {draftActionNotice ? (
                <p role="status" className="text-xs font-medium text-ok">
                  {draftActionNotice}
                </p>
              ) : null}
              {draftActionError ? (
                <ErrorBanner
                  title="关联草稿失败"
                  code={draftActionError.code}
                  message={sanitizeWriterMessage(draftActionError.message)}
                  hint={sanitizeWriterMessage(draftActionError.hint)}
                />
              ) : null}
              <ul className="space-y-3">
                {draftsList.map((draft) => (
                  <li key={draft.draft_id} className="space-y-2 rounded-md border border-line bg-surface-subtle p-3 text-xs">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <Badge
                          tone={
                            draft.status === "linked"
                              ? "ok"
                              : draft.status === "conflict_preserved"
                                ? "warn"
                                : "muted"
                          }
                        >
                          {draft.status === "linked"
                            ? "已关联写回"
                            : draft.status === "conflict_preserved"
                              ? "并发冲突保留"
                              : "独立草稿（待关联）"}
                        </Badge>
                        <code className="font-mono text-[11px] text-muted">{draft.draft_path}</code>
                      </div>
                      {selectedItem && (draft.status !== "linked" || draft.item_id !== selectedItem.item_id) ? (
                        <Button
                          type="button"
                          variant="soft"
                          size="xs"
                          disabled={assigningDraftId === draft.draft_id}
                          onClick={() => {
                            setAssigningDraftId(draft.draft_id);
                            setDraftActionError(null);
                            setDraftActionNotice(null);
                            void api
                              .assignRebuttalDraft(draft.draft_id, {
                                item_id: selectedItem.item_id,
                                expected_version: selectedItem.version,
                                mode: "replace",
                              })
                              .then(async (res) => {
                                setDraftActionNotice(
                                  `已将草稿写入 ${res.item.reviewer} #${res.item.order} (v${res.item.version})。`,
                                );
                                await loadRoundBundle(selectedRoundId, selectedRunId, res.item.item_id);
                              })
                              .catch((cause) => setDraftActionError(toApiError(cause)))
                              .finally(() => setAssigningDraftId(null));
                          }}
                        >
                          {assigningDraftId === draft.draft_id
                            ? "写回中…"
                            : `写回当前选中 (${selectedItem.reviewer} #${selectedItem.order})`}
                        </Button>
                      ) : null}
                    </div>
                    <pre className="max-h-48 overflow-y-auto whitespace-pre-wrap break-words rounded border border-line bg-surface p-2.5 font-paper text-xs leading-relaxed text-fg-body">
                      {draft.content}
                    </pre>
                  </li>
                ))}
              </ul>
            </section>
          ) : null}

          <DiffBuildPanel
            roundId={selectedRoundId}
            migrations={migrations}
            runs={runs}
            selectedRunId={selectedRunId}
            onSelectRun={(id) => void selectRun(id)}
            diffJob={diffJob}
            onStartDiff={async (body) => {
              const started = await api.startRebuttalDiff(selectedRoundId, body);
              setDiffJob(started.job);
            }}
            disabled={loading}
          />

          <LocationsPanel
            roundId={selectedRoundId}
            selectedItem={selectedItem}
            selectedRun={selectedRun}
            locations={locations}
            refreshJob={refreshJob}
            onStartRefresh={async (force) => {
              if (!selectedRun) return;
              const started = await api.startRebuttalRefresh(selectedRoundId, {
                run_id: selectedRun.run_id,
                force,
              });
              setRefreshJob(started.job);
            }}
            onReload={async () => {
              await loadRoundBundle(selectedRoundId, selectedRunId, selectedItemId);
            }}
          />

          <LetterExportPanel
            roundId={selectedRoundId}
            items={items}
            selectedRun={selectedRun}
            exportsList={exportsList}
            onExported={async () => {
              await loadRoundBundle(selectedRoundId, selectedRunId, selectedItemId);
            }}
            onJumpToItem={(itemId) => {
              const found = items.find((it) => it.item_id === itemId);
              if (found) void selectItem(found);
            }}
          />
        </>
      ) : null}
    </div>
  );
}
