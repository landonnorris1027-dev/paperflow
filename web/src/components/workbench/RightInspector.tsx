import { useLayoutEffect, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { PanelRight, PictureInPicture2, Plus, SlidersHorizontal, X } from "lucide-react";
import { ComposerMenu } from "./inspector/ComposerMenu";
import { readWritingPreferences } from "./inspector/writingPreferences";

import { ApiError, api, toApiError } from "../../api/client";
import type {
  AgentOptionsResponse,
  AgentPermissionChoice,
  AgentRunnerKind,
  AgentRunnerOption,
  AgentSkill,
  AgentTask,
  AgentTaskScope,
  AuditAnnotation,
  AuditMetricCoverage,
  DocumentSection,
  DocumentSnapshot,
  ExperimentAsset,
  FigureRecord,
  MetricsTableDetailResponse,
  MetricsTableSummary,
  RebuttalItem,
  RebuttalRound,
  ReferenceSummary,
  ReviewAnnotation,
  ReviewAnnotationColor,
  SlotRow,
  TaskDetailResponse,
  TaskRetryRequest,
} from "../../api/types";
import { APPROVED_RUNNERS, isRunnerAvailable } from "../../lib/agentConfig";
import { getDynamicFigureNumber } from "../../lib/editorFigures";
import { Button } from "../ui/button";
import { SegmentedTabs, type TabOption } from "../ui/tabs";
import { Tooltip } from "../ui/tooltip";
import { FigurePreview, MetricsTablePreview } from "./EvidencePreviews";
import { AiAssistantTab } from "./inspector/AiAssistantTab";
import { AiComposer } from "./inspector/AiComposer";
import { AnnotationsTab } from "./inspector/AnnotationsTab";
import { CsvAssetPreview } from "./inspector/CsvAssetPreview";
import { PdfPhysicalPreview } from "./inspector/PdfPhysicalPreview";
import { SectionAuditEvidence } from "./inspector/SectionAuditEvidence";
import {
  RUNNER_DISPLAY_LABELS,
  type AnnotationDraftTarget,
  type EvidenceTarget,
  type RightInspectorMode,
  type RightInspectorTab,
} from "./inspector/types";
import type { EditorSelectionInfo } from "./TiptapDocumentEditor";

export type {
  AnnotationDraftTarget,
  EvidenceTarget,
  RightInspectorMode,
  RightInspectorTab,
};

const sourceLabels = {
  neighbors: "前后段落", outline: "论文大纲", terms: "术语表", section: "当前章节", document: "全文",
};

export function RightInspector({
  workspaceKey,
  mode,
  onChangeMode,
  tab,
  onChangeTab,
  evidenceTarget,
  onChangeEvidenceTarget,
  docState,
  activeFilePath,
  selectedDocSection,
  editorSelection,
  activeAgentTask,
  taskDetail = null,
  currentInstanceId = null,
  taskLogs,
  taskTokens = {},
  taskSseConnected = false,
  onCreateTask,
  onAbortTask,
  onRetryTask,
  onNewChatTask,
  onOpenDiffForTask,
  onSelectTaskById,
  onJumpToManuscript,
  onReplyPermission,
  auditAnnotations = [],
  auditMetricCoverage = null,
  reviewAnnotations = [],
  annotationDraftTarget = null,
  focusedAnnotationId = null,
  onCancelAnnotationDraft,
  onCreateAnnotation,
  onFocusAnnotation,
  onRunAudit,
  onDispatchAnnotations,
  onUpdateAnnotation,
  onDeleteAnnotation,
  selectedSection,
  selectedIndex,
  legacySectionId,
  references,
  assets,
  metricsTables = [],
  metricsRefreshSeq = 0,
  syncMetricsBusy = false,
  onPatchedMetricsTable,
  onSyncMetricsDiff,
  figures = [],
  onUpdateFigure,
  onInsertFigure,
  agentOptions = null,
  rebuttalRefreshSeq = 0,
  onRebuttalChanged,
  pendingAttachment = null,
  prefillPrompt,
  onUsePrompt,
  onPublished,
  onOpenSettings,
  onOpenLibrarySettings,
  onSelectionActiveChange,
  onClearSelection,
}: {
  workspaceKey?: string;
  mode: RightInspectorMode;
  onChangeMode: (next: RightInspectorMode) => void;
  tab: RightInspectorTab;
  onChangeTab: (next: RightInspectorTab) => void;
  evidenceTarget: EvidenceTarget;
  onChangeEvidenceTarget: (next: EvidenceTarget) => void;
  docState: DocumentSnapshot | null;
  activeFilePath: string | null;
  selectedDocSection: DocumentSection | null;
  editorSelection: EditorSelectionInfo | null;
  activeAgentTask: AgentTask | null;
  taskDetail?: TaskDetailResponse | null;
  currentInstanceId?: string | null;
  taskLogs: Record<string, string[]>;
  taskTokens?: Record<string, string>;
  taskSseConnected?: boolean;
  onCreateTask: (req: {
    composer?: boolean;
    inspect?: boolean;
    skill: AgentSkill;
    instruction: string;
    scope: AgentTaskScope;
    refKeys: string[];
    metricTableIds: string[];
    figureKeys?: string[];
    runner?: AgentRunnerKind;
    model?: string | null;
  }) => Promise<boolean | void>;
  onAbortTask: (taskId: string) => Promise<void>;
  onRetryTask?: (taskId: string, body: TaskRetryRequest) => Promise<void>;
  onNewChatTask: () => void;
  onOpenDiffForTask: (taskId: string) => void;
  onSelectTaskById?: (taskId: string) => void;
  onJumpToManuscript?: (filePath?: string | null) => void;
  onReplyPermission?: (
    taskId: string,
    requestId: string,
    decision: AgentPermissionChoice,
  ) => Promise<void>;
  auditAnnotations?: AuditAnnotation[];
  auditMetricCoverage?: AuditMetricCoverage | null;
  reviewAnnotations?: ReviewAnnotation[];
  annotationDraftTarget?: AnnotationDraftTarget | null;
  focusedAnnotationId?: string | null;
  onCancelAnnotationDraft?: () => void;
  onCreateAnnotation?: (body: {
    file_path: string;
    doc_sha256: string;
    color: ReviewAnnotationColor;
    char_start: number;
    char_end: number;
    comment: string;
  }, selectedSource?: string) => Promise<void>;
  onFocusAnnotation?: (annotation: ReviewAnnotation) => void;
  onRunAudit?: (mode: "fact_check" | "reviewer_attack", sectionId?: string | null) => Promise<void>;
  onDispatchAnnotations?: (opts: {
    color?: ReviewAnnotationColor;
    annotation_ids?: string[];
  }) => Promise<void>;
  onUpdateAnnotation?: (
    annotationId: string,
    body: { comment?: string; color?: ReviewAnnotationColor },
  ) => Promise<void>;
  onDeleteAnnotation?: (annotationId: string) => Promise<void>;
  selectedSection: SlotRow | null;
  selectedIndex: number;
  legacySectionId: string | null;
  references: ReferenceSummary[];
  assets: ExperimentAsset[];
  metricsTables?: MetricsTableSummary[];
  metricsRefreshSeq?: number;
  syncMetricsBusy?: boolean;
  onPatchedMetricsTable?: (res: MetricsTableDetailResponse) => void;
  onSyncMetricsDiff?: (tableId: string) => Promise<void>;
  figures?: FigureRecord[];
  onUpdateFigure?: (
    figKey: string,
    body: { caption?: string; ai_summary?: string },
  ) => Promise<FigureRecord>;
  onInsertFigure?: (figKey: string) => void;
  agentOptions?: AgentOptionsResponse | null;
  rebuttalRefreshSeq?: number;
  onRebuttalChanged?: () => void;
  pendingAttachment?: { kind: "figure" | "metric" | "ref"; id: string; seq: number } | null;
  prefillPrompt: string;
  onUsePrompt: (prompt: string) => void;
  onPublished: (sectionId: string) => Promise<void>;
  onOpenSettings: () => void;
  onOpenLibrarySettings: () => void;
  onSelectionActiveChange?: (active: boolean) => void;
  onClearSelection?: () => void;
}) {
  const [preferences, setPreferences] = useState(() => readWritingPreferences(workspaceKey ?? ""));
  const preferencesRef = useRef(preferences);
  const [denyExtraReads, setDenyExtraReads] = useState(false);
  const [effort, setEffort] = useState<string | null>(() => preferences.pinned?.effort ?? null);
  const [sources, setSources] = useState<("outline" | "neighbors" | "terms" | "section" | "document")[]>([]);
  const [sectionContext, setSectionContext] = useState(preferences.auto);
  const initialized = useRef<string | null>(null);
  const busy = useRef(false);
  const [composerText, setComposerText] = useState("");
  const [scopeKind, setScopeKind] = useState<"section" | "selection" | "full">("section");
  const [selectedSkill, setSelectedSkill] = useState<AgentSkill>("draft-section");
  const [skillsMenuOpen, setSkillsMenuOpen] = useState(false);
  const [attachMenuOpen, setAttachMenuOpen] = useState(false);
  const [refChips, setRefChips] = useState<string[]>([]);
  const [metricChips, setMetricChips] = useState<string[]>([]);
  const [figChips, setFigChips] = useState<string[]>([]);
  const [composerRunner, setComposerRunner] = useState<AgentRunnerKind>(() => preferences.pinned?.runner ?? "codex");
  const [composerModel, setComposerModel] = useState<string>(() => preferences.pinned?.model ?? "");
  const [rebuttalRounds, setRebuttalRounds] = useState<RebuttalRound[]>([]);
  const [rebuttalItems, setRebuttalItems] = useState<RebuttalItem[]>([]);
  const [rebuttalMode, setRebuttalMode] = useState<"item" | "standalone">("item");
  const [rebuttalRoundId, setRebuttalRoundId] = useState<string>("");
  const [rebuttalItemId, setRebuttalItemId] = useState<string>("");
  const [rebuttalLoading, setRebuttalLoading] = useState<boolean>(false);
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<ApiError | null>(null);
  const lastAttachSeqRef = useRef(0);

  const runnerOptions: AgentRunnerOption[] =
    agentOptions?.runners && agentOptions.runners.length > 0
      ? agentOptions.runners
      : APPROVED_RUNNERS.map((r) => ({
          runner: r,
          label: RUNNER_DISPLAY_LABELS[r] ?? r,
          available: true,
          identity: "pending",
          models: [],
        }));

  const currentWorkspace = useRef(workspaceKey);
  useLayoutEffect(() => {
    if (currentWorkspace.current === workspaceKey) return;
    currentWorkspace.current = workspaceKey;
    initialized.current = null;
    setComposerText("");
    setComposerRunner("codex");
    setComposerModel("");
    setEffort(null);
    setSubmitError(null);
    setRebuttalMode("item");
    setRebuttalRoundId("");
    setRebuttalItemId("");
    setRebuttalRounds([]);
    setRebuttalItems([]);
    setRebuttalLoading(false);
    startNextTask();
  }, [workspaceKey]);

  function startNextTask() {
    onClearSelection?.();
    const previous = preferencesRef.current;
    const next = readWritingPreferences(workspaceKey ?? "");
    preferencesRef.current = next;
    setPreferences(next);
    setScopeKind("section");
    setSources([]);
    setSectionContext(next.auto);
    setRefChips([]);
    setMetricChips([]);
    setFigChips([]);
    setSkillsMenuOpen(false);
    setAttachMenuOpen(false);
    setSelectedSkill("draft-section");
    if (previous.pinned && !next.pinned) {
      initialized.current = null;
      setEffort(null);
      if (!agentOptions) {
        setComposerRunner("codex");
        setComposerModel("");
      }
    }
    if (next.pinned) {
      setComposerRunner(next.pinned.runner);
      setComposerModel(next.pinned.model);
      setEffort(next.pinned.effort ?? null);
    }
  }

  function changeScope(next: typeof scopeKind) {
    if (next === scopeKind) return;
    setSources([]);
    setSectionContext(false);
    setScopeKind(next);
  }

  useLayoutEffect(() => {
    if (!agentOptions) return;
    const revision = JSON.stringify([workspaceKey, agentOptions.config?.revision, agentOptions.default_runner,
      agentOptions.default_model, agentOptions.selection, agentOptions.runner_models]);
    if (initialized.current === revision) return;
    const firstConfiguration = initialized.current === null;
    initialized.current = revision;
    const pinned = preferencesRef.current.pinned;
    if (pinned) {
      setComposerRunner(pinned.runner);
      setComposerModel(pinned.model);
      setEffort(pinned.effort ?? null);
      return;
    }
    if (!firstConfiguration) setEffort(null);
    const defaultRunner =
      agentOptions.default_runner ??
      agentOptions.selection?.runner ??
      (agentOptions.selection?.agent as AgentRunnerKind | undefined);
    if (defaultRunner) {
      setComposerRunner(defaultRunner);
    }
    const defaultModel =
      agentOptions.selection?.model ??
      (defaultRunner ? agentOptions.runner_models?.[defaultRunner] : undefined) ??
      agentOptions.default_model ??
      "";
    if (defaultModel !== undefined) {
      setComposerModel(defaultModel ?? "");
    }
  }, [agentOptions, workspaceKey, preferences]);

  useEffect(() => {
    if (!pendingAttachment || pendingAttachment.seq === lastAttachSeqRef.current) return;
    lastAttachSeqRef.current = pendingAttachment.seq;
    if (pendingAttachment.kind === "figure") {
      setFigChips((prev) =>
        prev.includes(pendingAttachment.id) ? prev : [...prev, pendingAttachment.id],
      );
    } else if (pendingAttachment.kind === "metric") {
      setMetricChips((prev) =>
        prev.includes(pendingAttachment.id) ? prev : [...prev, pendingAttachment.id],
      );
    } else if (pendingAttachment.kind === "ref") {
      setRefChips((prev) =>
        prev.includes(pendingAttachment.id) ? prev : [...prev, pendingAttachment.id],
      );
    }
  }, [pendingAttachment]);

  useEffect(() => {
    if (prefillPrompt) {
      setComposerText(prefillPrompt);
      onUsePrompt("");
    }
  }, [prefillPrompt, onUsePrompt]);

  useLayoutEffect(() => {
    onSelectionActiveChange?.(scopeKind === "selection");
  }, [scopeKind, onSelectionActiveChange]);

  useLayoutEffect(() => {
    setSources([]);
    if (editorSelection?.text.trim()) {
      setScopeKind("selection");
      setSectionContext(false);
      setSubmitError(null);
    }
  }, [editorSelection]);

  const isV2Doc = docState?.source_mode === "v2_manuscript";
  const isRebuttalIntent =
    selectedSkill === "rebuttal-draft" ||
    composerText.trimStart().toLowerCase().startsWith("/rebuttal-draft");

  useEffect(() => {
    if (!isV2Doc || (!isRebuttalIntent && activeAgentTask?.skill !== "rebuttal-draft")) return;
    let cancelled = false;
    setRebuttalLoading(true);
    void api
      .rebuttalRounds()
      .then((res) => {
        if (cancelled) return;
        setRebuttalRounds(res.rounds);
        setRebuttalRoundId((prev) =>
          prev && res.rounds.some((r) => r.round_id === prev) ? prev : res.rounds[0]?.round_id ?? "",
        );
      })
      .catch(() => {
        if (!cancelled) setRebuttalRounds([]);
      })
      .finally(() => {
        if (!cancelled) setRebuttalLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [activeAgentTask?.skill, isRebuttalIntent, isV2Doc, rebuttalRefreshSeq, workspaceKey]);

  useEffect(() => {
    if (!isV2Doc || !rebuttalRoundId || (!isRebuttalIntent && activeAgentTask?.skill !== "rebuttal-draft")) {
      if (!rebuttalRoundId) {
        setRebuttalItems([]);
        setRebuttalItemId("");
      }
      return;
    }
    let cancelled = false;
    void api
      .rebuttalItems(rebuttalRoundId)
      .then((res) => {
        if (cancelled) return;
        setRebuttalItems(res.items);
        setRebuttalItemId((prev) =>
          prev && res.items.some((it) => it.item_id === prev) ? prev : res.items[0]?.item_id ?? "",
        );
      })
      .catch(() => {
        if (!cancelled) {
          setRebuttalItems([]);
          setRebuttalItemId("");
        }
      });
    return () => {
      cancelled = true;
    };
  }, [activeAgentTask?.skill, isRebuttalIntent, isV2Doc, rebuttalRefreshSeq, rebuttalRoundId, workspaceKey]);

  if (mode === "collapsed") return null;

  const isFloat = mode === "float";

  const activePdfRef =
    evidenceTarget.kind === "pdf"
      ? references.find((ref) => ref.cite_key === evidenceTarget.citeKey) ?? null
      : null;
  const legacySection =
    selectedSection && selectedSection.slot_id === legacySectionId ? selectedSection : null;
  const isV2Editable = Boolean(isV2Doc && !docState?.read_only && activeFilePath);
  const selectedFigureForDescribe =
    evidenceTarget.kind === "figure"
      ? (evidenceTarget.figKey
          ? figures.find((f) => f.fig_key === evidenceTarget.figKey)
          : figures[0]) ?? null
      : null;
  const hasFigureForDescribe =
    figChips.length > 0 || selectedFigureForDescribe !== null;

  async function handleSubmitComposer(event?: FormEvent<HTMLFormElement>, inspect = false) {
    event?.preventDefault();
    if (!isV2Editable || submitting || busy.current) return;
    const selectedRunnerOpt = runnerOptions.find((r) => r.runner === composerRunner);
    if ((!selectedRunnerOpt && preferencesRef.current.pinned)
        || (selectedRunnerOpt && !isRunnerAvailable(selectedRunnerOpt))) {
      setSubmitError(
        new ApiError(
          "ERR_TASK_RUNNER_UNAVAILABLE",
          `${selectedRunnerOpt?.label || composerRunner} 当前不可用，无法派发任务。`,
          selectedRunnerOpt?.detail || "请打开设置检查本机程序或切换其他可用 AI 引擎。",
          422,
        ),
      );
      return;
    }
    const raw = composerText.trim();
    let skill: AgentSkill = selectedSkill;
    let instruction = raw;
    let resolvedFigKeys = [...figChips];

    const slashMatch = /^(\/[a-z-]+)(?:\s+(.*))?$/is.exec(raw);
    if (slashMatch) {
      const cmd = slashMatch[1].toLowerCase();
      const rest = (slashMatch[2] ?? "").trim();
      if (cmd === "/draft-section") {
        skill = "draft-section";
        instruction = rest;
      } else if (cmd === "/polish") {
        skill = "polish";
        instruction = rest;
      } else if (cmd === "/fact-check") {
        skill = "fact-check";
        instruction = rest;
      } else if (cmd === "/reviewer-attack") {
        skill = "reviewer-attack";
        instruction = rest;
      } else if (cmd === "/sync-metrics") {
        skill = "sync-metrics";
        instruction = rest;
      } else if (cmd === "/rebuttal-draft") {
        skill = "rebuttal-draft";
        instruction = rest;
      } else if (cmd === "/describe-figure") {
        skill = "custom";
        if (resolvedFigKeys.length === 0 && selectedFigureForDescribe) {
          resolvedFigKeys = [selectedFigureForDescribe.fig_key];
        }
        if (resolvedFigKeys.length === 0) {
          setSubmitError(
            toApiError(new Error("请先通过 @ 挂接或选中一张论文插图后再使用 /describe-figure。")),
          );
          return;
        }
        const keysNote = resolvedFigKeys.join(", ");
        instruction = rest.includes("fig:")
          ? `/describe-figure ${rest}`
          : `/describe-figure (${keysNote}) ${rest || "结合插图撰写论文分析段落"}`.trim();
      } else if (cmd === "/custom") {
        skill = "custom";
        instruction = rest;
      } else {
        setSubmitError(
          toApiError(
            new Error(
              "未识别的技能指令，请使用 /draft-section、/polish、/fact-check、/reviewer-attack、/sync-metrics、/rebuttal-draft、/describe-figure 或 /custom。",
            ),
          ),
        );
        return;
      }
    }

    if ((scopeKind === "selection" && !editorSelection) ||
        (scopeKind === "section" && !selectedDocSection)) {
      setSubmitError(toApiError(new Error("修改目标已失效，请重新选择正文范围。")));
      return;
    }
    const scope: AgentTaskScope = {
      ...(effort ? { effort } : {}),
      ...(denyExtraReads ? { deny_extra_reads: true } : {}),
      materials: {
        include_context: scopeKind === "selection" ? sources.length > 0 : sectionContext,
        ...(scopeKind === "selection" ? { context_sources: sources } : {}),
      },
    };
    if (scopeKind === "selection" && editorSelection) {
      scope.file_path = activeFilePath ?? selectedDocSection?.file_path ?? null;
      scope.section_id = editorSelection.sectionId;
      scope.selection = {
        start: editorSelection.start,
        end: editorSelection.end,
        doc_sha256: docState?.doc_sha256 ?? null,
        selected_text: editorSelection.text,
      };
    } else if (scopeKind === "section" && selectedDocSection) {
      scope.file_path = selectedDocSection.file_path;
      scope.section_id = selectedDocSection.section_id;
    } else {
      scope.file_path = null;
      scope.section_id = null;
    }
    if (resolvedFigKeys.length > 0) {
      scope.figure_keys = resolvedFigKeys;
    }
    if (skill === "rebuttal-draft") {
      if (rebuttalMode === "item") {
        const chosenItem = rebuttalItems.find((it) => it.item_id === rebuttalItemId) ?? null;
        if (!rebuttalRoundId || !chosenItem) {
          setSubmitError(
            new ApiError(
              "ERR_REBUTTAL_TARGET_REQUIRED",
              "发起审稿回复前请先选择目标审稿轮次与审稿条目，或切换为独立草稿模式。",
              "若当前暂无审稿条目，可切换为「独立回复草稿」，生成后再手动关联写回。",
              422,
            ),
          );
          return;
        }
        scope.rebuttal_round_id = chosenItem.round_id;
        scope.rebuttal_item_id = chosenItem.item_id;
        scope.rebuttal_mode = "item";
        scope.rebuttal_expected_version = chosenItem.version;
      } else {
        scope.rebuttal_round_id = rebuttalRoundId || null;
        scope.rebuttal_item_id = null;
        scope.rebuttal_mode = "standalone";
        scope.rebuttal_expected_version = null;
      }
    }

    busy.current = true;
    setSubmitting(true);
    setSubmitError(null);
    try {
      const submitted = await onCreateTask({
        composer: true, inspect,
        skill,
        instruction,
        scope,
        refKeys: refChips,
        metricTableIds: metricChips,
        figureKeys: resolvedFigKeys,
        runner: composerRunner,
        model: composerModel.trim() || null,
      });
      if (submitted !== false) {
        setComposerText("");
        startNextTask();
      }
    } catch (cause) {
      setSubmitError(toApiError(cause));
    } finally {
      busy.current = false;
      setSubmitting(false);
    }
  }

  const dynamicTabs: TabOption<RightInspectorTab>[] = [
    { id: "ai", label: "AI 助手" },
    { id: "annotations", label: "批注", badge: reviewAnnotations.length },
    { id: "evidence", label: "证据溯源" },
  ];

  return (
    <aside
      data-paperflow-inspector
      aria-label="证据溯源与 AI 助手"
      className={
        isFloat
          ? "fixed top-[54px] right-3.5 bottom-3.5 z-35 flex w-[376px] flex-col overflow-hidden rounded-[10px] border border-line-strong bg-surface shadow-xl"
          : "fixed top-11 right-0 bottom-0 z-35 flex w-[364px] flex-col overflow-hidden border-l border-line bg-surface shadow-lg lg:static lg:top-auto lg:right-auto lg:bottom-auto lg:z-auto lg:shrink-0 lg:shadow-none"
      }
    >
      {/* 44px 右栏顶栏：AI 助手 | 批注 (N) | 证据溯源 + 新建/浮动/收起 */}
      <header className="relative z-20 flex h-11 shrink-0 items-center justify-between gap-1 border-b border-line bg-surface px-2">
        <SegmentedTabs
          tabs={dynamicTabs}
          value={tab}
          onChange={onChangeTab}
          ariaLabel="右栏功能切换"
          compact
          className="[&>button]:px-1.5"
        />
        <div className="flex items-center gap-0.5">
          {tab === "ai" && isV2Doc && (
            <ComposerMenu label="本次写作设置" trigger={<SlidersHorizontal size={15} />} top disabled={submitting}
              onOpen={() => { setSkillsMenuOpen(false); setAttachMenuOpen(false); }}>
              {close => <>
                <strong className="px-2 pt-1">本次写作 · 额外参考</strong>
                {scopeKind === "selection" ? <>
                  {(Object.keys(sourceLabels) as (keyof typeof sourceLabels)[]).map(key =>
                    <label key={key} className="flex items-center gap-2 px-2 py-1">
                      <input type="checkbox" checked={sources.includes(key)}
                        onChange={() => setSources(prev => prev.includes(key) ? prev.filter(k => k !== key) : [...prev, key])} />
                      {sourceLabels[key]}
                    </label>)}
                  <small className="px-2 text-muted">最多 4000 字，文献与数据另行挂接</small>
                </> : <label className="flex items-center gap-2 p-2">
                  <input type="checkbox" checked={sectionContext} onChange={e => setSectionContext(e.target.checked)} />
                  大纲、前文与术语
                </label>}
                <button type="button" onClick={() => { close(); void handleSubmitComposer(undefined, true); }}>发送预览</button>
              </>}
            </ComposerMenu>
          )}
          {tab === "ai" && isV2Doc ? (
            <Tooltip label="新建任务对话">
              <Button
                variant="ghost"
                size="icon"
                aria-label="新建对话"
                disabled={submitting}
                onClick={() => {
                  setSubmitError(null);
                  setComposerText("");
                  startNextTask();
                  onNewChatTask();
                }}
              >
                <Plus className="h-4 w-4" />
              </Button>
            </Tooltip>
          ) : null}
          <Tooltip label={isFloat ? "停靠到右侧" : "切换为浮动窗口"}>
            <Button
              variant={isFloat ? "soft" : "ghost"}
              size="icon"
              aria-label={isFloat ? "停靠到右侧" : "切换为浮动窗口"}
              onClick={() => onChangeMode(isFloat ? "dock" : "float")}
              className="hidden lg:inline-flex"
            >
              {isFloat ? (
                <PanelRight className="h-4 w-4" />
              ) : (
                <PictureInPicture2 className="h-4 w-4" />
              )}
            </Button>
          </Tooltip>
          <Tooltip label="收起右栏 (Ctrl+J)">
            <Button
              variant="ghost"
              size="icon"
              aria-label="关闭右栏"
              onClick={() => onChangeMode("collapsed")}
            >
              <X className="h-4 w-4" />
            </Button>
          </Tooltip>
        </div>
      </header>

      {/* 内容区 */}
      <div className="min-h-0 flex-1 overflow-y-auto p-4">
        {tab === "evidence" ? (
          <div className="space-y-4">
            <div
              className="flex flex-wrap gap-1 border-b border-line pb-2.5"
              role="group"
              aria-label="证据预览类型"
            >
              <Button
                variant={evidenceTarget.kind === "section" ? "soft" : "ghost"}
                size="xs"
                onClick={() => onChangeEvidenceTarget({ kind: "section" })}
              >
                章节核验
              </Button>
              <Button
                variant={evidenceTarget.kind === "pdf" ? "soft" : "ghost"}
                size="xs"
                onClick={() =>
                  onChangeEvidenceTarget(
                    references[0]
                      ? { kind: "pdf", citeKey: references[0].cite_key, page: 1 }
                      : { kind: "pdf", citeKey: "" },
                  )
                }
              >
                PDF 原页
              </Button>
              <Button
                variant={evidenceTarget.kind === "metrics" || evidenceTarget.kind === "csv" ? "soft" : "ghost"}
                size="xs"
                onClick={() => {
                  if (metricsTables.length > 0 || (isV2Doc && assets.length === 0)) {
                    onChangeEvidenceTarget({
                      kind: "metrics",
                      tableId: metricsTables[0]?.table_id ?? "",
                    });
                  } else {
                    onChangeEvidenceTarget({
                      kind: "csv",
                      assetId: assets[0]?.asset_id ?? "",
                    });
                  }
                }}
              >
                实验数据表
              </Button>
              <Button
                variant={evidenceTarget.kind === "figure" ? "soft" : "ghost"}
                size="xs"
                onClick={() =>
                  onChangeEvidenceTarget({
                    kind: "figure",
                    figKey: figures[0]?.fig_key,
                  })
                }
              >
                论文图片
              </Button>
            </div>

            {evidenceTarget.kind === "pdf" ? (
              <PdfPhysicalPreview
                key={JSON.stringify([evidenceTarget.citeKey, evidenceTarget.page])}
                reference={activePdfRef}
                initialPage={evidenceTarget.page}
                excerpt={evidenceTarget.excerpt}
                excerptSha256={evidenceTarget.excerptSha256}
                highlightBoxes={evidenceTarget.highlightBoxes}
                staleAnnotation={Boolean(evidenceTarget.auditAnnotationId &&
                  !auditAnnotations.some((item) => item.annotation_id === evidenceTarget.auditAnnotationId))}
                autoRender={evidenceTarget.autoRender}
                onUsePrompt={(prompt) => {
                  onUsePrompt(prompt);
                  onChangeTab("ai");
                }}
                onOpenSettingsLibrary={onOpenLibrarySettings}
              />
            ) : null}

            {evidenceTarget.kind === "csv" ? (
              <CsvAssetPreview
                key={evidenceTarget.assetId || assets[0]?.asset_id}
                assetId={evidenceTarget.assetId}
                assets={assets}
                onUsePrompt={(prompt) => {
                  onUsePrompt(prompt);
                  onChangeTab("ai");
                }}
              />
            ) : null}

            {evidenceTarget.kind === "metrics" ? (
              <MetricsTablePreview
                key={evidenceTarget.tableId || metricsTables[0]?.table_id || "empty-metrics"}
                tableId={evidenceTarget.tableId}
                tables={metricsTables}
                refreshSeq={metricsRefreshSeq}
                syncBusy={syncMetricsBusy}
                onSelectTable={(tableId) =>
                  onChangeEvidenceTarget({ kind: "metrics", tableId })
                }
                onPatchedTable={onPatchedMetricsTable}
                onSyncMetricsDiff={onSyncMetricsDiff}
                onUsePrompt={(prompt) => {
                  onUsePrompt(prompt);
                  onChangeTab("ai");
                }}
              />
            ) : null}

            {evidenceTarget.kind === "figure" ? (
              <FigurePreview
                figKey={evidenceTarget.figKey}
                figures={figures}
                onSelectFigure={(figKey) =>
                  onChangeEvidenceTarget({ kind: "figure", figKey })
                }
                onUpdateFigure={
                  onUpdateFigure ??
                  (async (figKey, body) => {
                    const res = await api.updateFigure(figKey, body);
                    return res.figure;
                  })
                }
                onInsertFigure={(figKey) => onInsertFigure?.(figKey)}
                onDescribeFigure={(fig) => {
                  const figNum = getDynamicFigureNumber(figures, fig.fig_key) ?? 1;
                  setFigChips((prev) =>
                    prev.includes(fig.fig_key) ? prev : [...prev, fig.fig_key],
                  );
                  setComposerText(
                    `/describe-figure 结合 Fig. ${figNum} (${fig.fig_key}) 撰写图表分析段落`,
                  );
                  onChangeTab("ai");
                }}
              />
            ) : null}

            {evidenceTarget.kind === "section" ? (
              <SectionAuditEvidence
                isV2Doc={isV2Doc}
                selectedDocSection={selectedDocSection}
                auditAnnotations={auditAnnotations}
                auditMetricCoverage={auditMetricCoverage}
                metricsTables={metricsTables}
                assets={assets}
                selectedSection={selectedSection}
                selectedIndex={selectedIndex}
                onRunAudit={onRunAudit}
                onChangeEvidenceTarget={onChangeEvidenceTarget}
                onUsePrompt={onUsePrompt}
                onChangeTab={onChangeTab}
                initialScopeAll={
                  evidenceTarget.kind === "section" && evidenceTarget.scope === "all"
                }
                scopeSeq={
                  evidenceTarget.kind === "section" ? evidenceTarget.scopeSeq : undefined
                }
              />
            ) : null}
          </div>
        ) : tab === "annotations" ? (
          <AnnotationsTab
            isV2Doc={isV2Doc}
            tab={tab}
            reviewAnnotations={reviewAnnotations}
            annotationDraftTarget={annotationDraftTarget}
            focusedAnnotationId={focusedAnnotationId}
            onCancelAnnotationDraft={onCancelAnnotationDraft}
            onCreateAnnotation={onCreateAnnotation}
            onFocusAnnotation={onFocusAnnotation}
            onDispatchAnnotations={onDispatchAnnotations}
            onUpdateAnnotation={onUpdateAnnotation}
            onDeleteAnnotation={onDeleteAnnotation}
            onChangeTab={onChangeTab}
          />
        ) : (
          <AiAssistantTab
            legacySection={legacySection}
            selectedIndex={selectedIndex}
            isV2Doc={isV2Doc}
            activeAgentTask={activeAgentTask}
            taskDetail={taskDetail}
            currentInstanceId={currentInstanceId}
            editorSelection={editorSelection}
            activeFilePath={activeFilePath}
            taskLogs={taskLogs}
            taskTokens={taskTokens}
            taskSseConnected={taskSseConnected}
            runnerOptions={runnerOptions}
            agentOptions={agentOptions}
            submitError={submitError}
            selectedSection={selectedSection}
            onPublished={onPublished}
            onOpenSettings={onOpenSettings}
            onAbortTask={onAbortTask}
            onRetryTask={onRetryTask}
            onOpenDiffForTask={onOpenDiffForTask}
            onSelectTaskById={onSelectTaskById}
            onJumpToManuscript={onJumpToManuscript}
            onReplyPermission={onReplyPermission}
            onQuickStartPrompt={(skill, text) => {
              setSelectedSkill(skill);
              setComposerText(text);
            }}
            onRebuttalAssigned={() => {
              onRebuttalChanged?.();
              void onPublished("");
            }}
          />
        )}
      </div>

      {/* M2 Composer（仅在 v2 可编辑文稿 + AI 助手 Tab 显示） */}
      {tab === "ai" && isV2Doc ? (
        <AiComposer
          denyExtraReads={denyExtraReads}
          onReadPolicyChange={setDenyExtraReads}
          effort={effort}
          onEffortChange={setEffort}
          workspaceKey={workspaceKey}
          skipRestore={!!preferences.pinned}
          onPreview={() => void handleSubmitComposer(undefined, true)}
          contextControls={scopeKind === "selection" ? sources.map(key =>
            <button type="button" key={key} disabled={submitting}
              className="rounded bg-accent-soft px-1.5 py-0.5 text-[11px] text-accent"
              onClick={() => setSources(prev => prev.filter(k => k !== key))}>
              参考 · {sourceLabels[key]} ×
            </button>) : sectionContext && (
              <button type="button" disabled={submitting}
                className="rounded bg-accent-soft px-1.5 py-0.5 text-[11px] text-accent"
                onClick={() => setSectionContext(false)}>参考 · 大纲、前文与术语 ×</button>
            )}
          composerText={composerText}
          setComposerText={setComposerText}
          scopeKind={scopeKind}
          setScopeKind={changeScope}
          selectedSkill={selectedSkill}
          setSelectedSkill={setSelectedSkill}
          skillsMenuOpen={skillsMenuOpen}
          setSkillsMenuOpen={setSkillsMenuOpen}
          attachMenuOpen={attachMenuOpen}
          setAttachMenuOpen={setAttachMenuOpen}
          refChips={refChips}
          setRefChips={setRefChips}
          metricChips={metricChips}
          setMetricChips={setMetricChips}
          figChips={figChips}
          setFigChips={setFigChips}
          composerRunner={composerRunner}
          setComposerRunner={setComposerRunner}
          composerModel={composerModel}
          setComposerModel={setComposerModel}
          rebuttalRounds={rebuttalRounds}
          rebuttalItems={rebuttalItems}
          rebuttalMode={rebuttalMode}
          setRebuttalMode={setRebuttalMode}
          rebuttalRoundId={rebuttalRoundId}
          setRebuttalRoundId={setRebuttalRoundId}
          rebuttalItemId={rebuttalItemId}
          setRebuttalItemId={setRebuttalItemId}
          rebuttalLoading={rebuttalLoading}
          submitting={submitting}
          readOnly={!isV2Editable}
          runnerOptions={runnerOptions}
          agentOptions={agentOptions}
          hasFigureForDescribe={hasFigureForDescribe}
          selectedFigureForDescribe={selectedFigureForDescribe}
          selectedDocSection={selectedDocSection}
          editorSelection={editorSelection}
          figures={figures}
          metricsTables={metricsTables}
          references={references}
          assets={assets}
          onSubmit={handleSubmitComposer}
          onOpenSettings={onOpenSettings}
        />
      ) : null}
    </aside>
  );
}
