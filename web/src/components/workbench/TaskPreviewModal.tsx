import { confirmationFor, displayReceiver, type SendConfirmation } from "../../lib/sendConfirmation";
import { createContext, useCallback, useEffect, useRef, useState } from "react";
import { AlertTriangle, Eye, FileText, Image as ImageIcon, RefreshCw, Send, Table2 } from "lucide-react";

import { ApiError, api, toApiError } from "../../api/client";
import type {
  AgentOptionsResponse,
  DispatchOptions,
  AgentRunnerKind,
  AgentRunnerOption,
  AgentTask,
  DocumentSection,
  MaterialScope,
  MetricsTableDetailResponse,
  RebuttalItem,
  RebuttalRound,
  TaskInput,
  TaskPreview,
  TaskRetryRequest,
} from "../../api/types";
import { RUNNER_LABELS, isRunnerAvailable, runnerAvailabilityTag } from "../../lib/agentConfig";
import { sanitizeWriterMessage } from "../../lib/uiText";
import { ModelPicker } from "./inspector/ModelPicker";
import { Badge } from "../Badge";
import { ErrorBanner } from "../Feedback";
import { Button } from "../ui/button";
import { ModalDialog } from "../ui/dialog";
import { Input } from "../ui/input";
import { Select } from "../ui/select";
import { Textarea } from "../ui/textarea";

export type ConfirmDispatch = <T>(
  path: string,
  body: object,
  send: (options: DispatchOptions) => Promise<T>,
  tables?: string[],
) => Promise<T | null>;

export const DispatchContext = createContext<ConfirmDispatch>(async () => {
  throw new Error("请从工作台打开外发预览。");
});

function overrides(input: TaskInput): DispatchOptions {
  return { runner: input.runner, model: input.model, materials: input.scope?.materials };
}

function sectionDisplayLabel(
  sectionId: string | null | undefined,
  sections: DocumentSection[],
  filePath?: string | null,
): string | null {
  if (!sectionId) return null;
  const match =
    (filePath
      ? sections.find(
          (section) => section.section_id === sectionId && section.file_path === filePath,
        )
      : undefined) ??
    sections.find((section) => section.section_id === sectionId);
  const title = match?.title?.trim();
  return title || sectionId;
}

export interface TaskPreviewSession {
  compact?: boolean;
  remember?: (value: SendConfirmation | null) => void;
  forget?: () => void;
  dispatch?: {
    path: string;
    body: object;
    submit: (options: DispatchOptions) => Promise<void>;
  };
  mode: "create" | "retry";
  taskId?: string;
  onReselect?: (error: ApiError) => void;
  input: TaskInput;
  onCompleted: (task: AgentTask) => Promise<void> | void;
}

export function TaskPreviewModal({
  session,
  runnerOptions,
  agentOptions,
  sections = [],
  onClose,
}: {
  session: TaskPreviewSession | null;
  runnerOptions: AgentRunnerOption[];
  agentOptions: AgentOptionsResponse | null;
  sections?: DocumentSection[];
  onClose: () => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const [draftInput, setDraftInput] = useState<TaskInput | null>(null);
  const [preview, setPreview] = useState<TaskPreview | null>(null);
  const [loadingPreview, setLoadingPreview] = useState(false);
  const [previewError, setPreviewError] = useState<ApiError | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<ApiError | null>(null);
  const [driftWarning, setDriftWarning] = useState<string | null>(null);
  const [tableDetails, setTableDetails] = useState<Record<string, MetricsTableDetailResponse>>({});
  const [rebuttalRounds, setRebuttalRounds] = useState<RebuttalRound[]>([]);
  const [rebuttalItems, setRebuttalItems] = useState<RebuttalItem[]>([]);

  const previewEpochRef = useRef(0);
  const mountedRef = useRef(true);
  const sessionRef = useRef<TaskPreviewSession | null>(session);
  sessionRef.current = session;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const fetchPreview = useCallback(async (body: TaskInput) => {
    const epoch = ++previewEpochRef.current;
    setLoadingPreview(true);
    setPreviewError(null);
    setPreview(null);
    try {
      const dispatch = sessionRef.current?.dispatch;
      const next = dispatch
        ? await api.previewDispatch(dispatch.path, { ...dispatch.body, ...overrides(body) })
        : await api.previewTask(body);
      if (!mountedRef.current || epoch !== previewEpochRef.current) return;
      setPreview(next);
    } catch (cause) {
      if (!mountedRef.current || epoch !== previewEpochRef.current) return;
      setPreviewError(toApiError(cause));
    } finally {
      if (mountedRef.current && epoch === previewEpochRef.current) {
        setLoadingPreview(false);
      }
    }
  }, []);

  useEffect(() => {
    if (!session) {
      previewEpochRef.current += 1;
      setExpanded(false);
      setDraftInput(null);
      setPreview(null);
      setPreviewError(null);
      setSubmitError(null);
      setDriftWarning(null);
      setTableDetails({});
      setRebuttalRounds([]);
      setRebuttalItems([]);
      return;
    }
    const initial: TaskInput = {
      ...session.input,
      ref_keys: [...(session.input.ref_keys ?? [])],
      metric_table_ids: [...(session.input.metric_table_ids ?? [])],
      scope: {
        ...session.input.scope,
        figure_keys: [...(session.input.scope?.figure_keys ?? [])],
        annotation_ids: session.input.scope?.annotation_ids
          ? [...session.input.scope.annotation_ids]
          : undefined,
        materials: {
          ...session.input.scope?.materials,
          excluded_refs: [...(session.input.scope?.materials?.excluded_refs ?? [])],
          excluded_tables: [...(session.input.scope?.materials?.excluded_tables ?? [])],
          excluded_figures: [...(session.input.scope?.materials?.excluded_figures ?? [])],
          rows: { ...(session.input.scope?.materials?.rows ?? {}) },
          columns: { ...(session.input.scope?.materials?.columns ?? {}) },
          include_context: session.input.scope?.materials?.include_context ?? true,
          include_reviews: session.input.scope?.materials?.include_reviews ?? false,
        },
      },
    };
    setDraftInput(initial);
    setSubmitError(null);
    setDriftWarning(null);
    void fetchPreview(initial);

    const tableIds = session.input.metric_table_ids ?? [];
    for (const tid of tableIds) {
      void api
        .metricsTable(tid)
        .then((res) => {
          if (mountedRef.current && sessionRef.current === session) {
            setTableDetails((prev) => ({ ...prev, [tid]: res }));
          }
        })
        .catch(() => {});
    }
  }, [session, fetchPreview]);

  function updateDraftAndPreview(updater: (prev: TaskInput) => TaskInput) {
    if (!draftInput) return;
    const next = updater(draftInput);
    setDraftInput(next);
    setPreview(null);
    setSubmitError(null);
    setDriftWarning(null);
    void fetchPreview(next);
  }

  useEffect(() => {
    if (!session || session.mode !== "create" || draftInput?.skill !== "rebuttal-draft") return;
    let cancelled = false;
    void api
      .rebuttalRounds()
      .then((res) => {
        if (!cancelled) setRebuttalRounds(res.rounds);
      })
      .catch(() => {
        if (!cancelled) setRebuttalRounds([]);
      });
    return () => {
      cancelled = true;
    };
  }, [session, draftInput?.skill]);

  const activeRebuttalRoundId =
    draftInput?.scope?.rebuttal_round_id ?? preview?.rebuttal_target?.round_id ?? "";

  useEffect(() => {
    if (
      !session ||
      session.mode !== "create" ||
      draftInput?.skill !== "rebuttal-draft" ||
      !activeRebuttalRoundId
    ) {
      setRebuttalItems([]);
      return;
    }
    let cancelled = false;
    void api
      .rebuttalItems(activeRebuttalRoundId)
      .then((res) => {
        if (!cancelled) setRebuttalItems(res.items);
      })
      .catch(() => {
        if (!cancelled) setRebuttalItems([]);
      });
    return () => {
      cancelled = true;
    };
  }, [session, draftInput?.skill, activeRebuttalRoundId]);

  function updateMaterials(updater: (prev: MaterialScope) => MaterialScope) {
    updateDraftAndPreview((prev) => ({
      ...prev,
      scope: {
        ...prev.scope,
        materials: updater(prev.scope?.materials ?? {}),
      },
    }));
  }

  async function handleConfirm() {
    if (!session || !draftInput || !preview || loadingPreview || submitting) return;
    const confirmedSession = session;
    setSubmitting(true);
    setSubmitError(null);
    setDriftWarning(null);
    try {
      if (confirmedSession.dispatch) {
        await confirmedSession.dispatch.submit({
          ...overrides(draftInput), preview_sha256: preview.preview_sha256,
        });
        return;
      }
      let task: AgentTask;
      if (confirmedSession.mode === "retry" && confirmedSession.taskId) {
        const retryBody: TaskRetryRequest = {
          runner: draftInput.runner,
          model: draftInput.model ?? null,
          effort: draftInput.scope?.effort ?? null,
          instruction: draftInput.instruction,
          ...(draftInput.scope?.selection
            ? {
                ...(draftInput.scope.file_path !== undefined
                  ? { file_path: draftInput.scope.file_path }
                  : {}),
                selection: draftInput.scope.selection,
              }
            : {}),
          preview_sha256: preview.preview_sha256,
        };
        const res = await api.retryTask(confirmedSession.taskId, retryBody);
        task = res.task;
      } else {
        const res = await api.createTask({
          ...draftInput,
          preview_sha256: preview.preview_sha256,
        });
        task = res.task;
      }
      confirmedSession.remember?.(confirmationFor(preview));
      await confirmedSession.onCompleted(task);
      if (mountedRef.current && sessionRef.current === confirmedSession) {
        onClose();
      }
    } catch (cause) {
      const apiErr = toApiError(cause);
      if (apiErr.code === "ERR_TASK_PREVIEW_CHANGED") {
        confirmedSession.remember?.(null);
        confirmedSession.forget?.();
        setDriftWarning(
          "发送前文稿、资料范围或接收方配置已发生变化，原预览已失效。已重新拉取最新外发预览，请再次核对后确认发送。",
        );
        void fetchPreview(draftInput);
      } else {
        setSubmitError(apiErr);
      }
    } finally {
      if (mountedRef.current) setSubmitting(false);
    }
  }

  const isCreate = session?.mode === "create";
  const currentRunner = draftInput?.runner ?? preview?.runner ?? "codex";
  const currentRunnerOpt = runnerOptions.find((r) => r.runner === currentRunner) ?? null;
  const runnerUnavailable = Boolean(currentRunnerOpt && !isRunnerAvailable(currentRunnerOpt));
  const currentModels = currentRunnerOpt?.models ?? [];

  const materials = draftInput?.scope?.materials ?? {};
  const excludedRefs = new Set(materials.excluded_refs ?? []);
  const excludedTables = new Set(materials.excluded_tables ?? []);
  const excludedFigures = new Set(materials.excluded_figures ?? []);
  const allRefs = draftInput?.ref_keys ?? [];
  const allTables = draftInput?.metric_table_ids ?? [];
  const allFigures = draftInput?.scope?.figure_keys ?? [];

  const selectedText =
    draftInput?.scope?.selection?.selected_text ||
    preview?.scope?.selection?.selected_text ||
    "";
  const hasSelection = Boolean(preview?.selection || draftInput?.scope?.selection);
  const selectedCharCount = Array.from(selectedText).length;
  const targetSectionId =
    draftInput?.scope?.section_id ??
    preview?.scope?.section_id ??
    preview?.target_section ??
    null;
  const targetSectionLabel = sectionDisplayLabel(
    targetSectionId,
    sections,
    draftInput?.scope?.file_path ?? preview?.scope?.file_path ?? null,
  );
  const referenceItems = preview
    ? [
        ...preview.automatic,
        ...preview.references.map((reference) => reference.cite_key),
        ...preview.tables.map((table) => table.name),
        ...preview.figures.map((figure) => figure.key),
      ]
    : [];
  const denyExtraReads = Boolean(
    draftInput?.scope?.deny_extra_reads || preview?.scope?.deny_extra_reads,
  );

  if (session?.compact && !expanded && !previewError && !submitError && !driftWarning) {
    return (
      <ModalDialog open onClose={onClose} title="确认本次发送" maxWidthClass="max-w-sm"
        description="请核对接收方和修改范围。">
        {preview && !loadingPreview ? <div className="space-y-3 text-sm">
          <p className="break-all">
            模型：{RUNNER_LABELS[preview.runner] ?? preview.runner} ·{" "}
            {preview.model || "引擎默认"} · {draftInput?.scope?.effort ?? "默认强度"}
          </p>
          <p className="break-all">接收方：<span className="font-mono">{displayReceiver(preview.runner, preview.receiver)}</span></p>
          {denyExtraReads && <p>额外读取请求将被拒绝</p>}
          <p>
            {hasSelection
              ? `仅修改选中文字（${selectedCharCount} 字）`
              : `仅修改${targetSectionLabel || "全文"}`}
            {preview.reanchored ? " · 已重新定位" : ""}
          </p>
          {hasSelection && targetSectionLabel ? (
            <p>所在章节：{targetSectionLabel}</p>
          ) : null}
          {hasSelection && selectedText ? (
            <details className="rounded border border-line bg-surface-subtle px-2.5 py-1.5 text-xs">
              <summary className="cursor-pointer select-none font-medium text-muted">
                查看选中文字
              </summary>
              <p className="mt-1.5 whitespace-pre-wrap break-words text-fg-soft">
                {selectedText}
              </p>
            </details>
          ) : null}
          {referenceItems.length > 0 ? (
            <p className="break-words">
              参考资料 · {referenceItems.join("、")}（仅供 AI 参考，不修改这些内容）
            </p>
          ) : null}
          {preview.omitted.length > 0 && <p>未附或截断 · {preview.omitted.join("、")}</p>}
          {runnerUnavailable ? (
            <p className="rounded border border-warn/35 bg-warn-soft px-2.5 py-1.5 text-xs text-warn">
              当前选择的引擎不可用：{currentRunnerOpt?.detail || "请切换其他可用引擎。"}
            </p>
          ) : null}
          {preview.image_capability?.warning_message ? (
            <p className="rounded border border-warn/35 bg-warn-soft px-2.5 py-1.5 text-xs text-warn">
              {preview.image_capability.warning_message}
            </p>
          ) : null}
          <div className="flex justify-between gap-2">
            <Button type="button" variant="outline" onClick={() => setExpanded(true)}>发送预览</Button>
            <Button type="button" disabled={submitting || runnerUnavailable} onClick={() => void handleConfirm()}>确认发送</Button>
          </div>
        </div> : <p>正在核对资料…</p>}
      </ModalDialog>
    );
  }

  return (
    <ModalDialog
      open={Boolean(session)}
      onClose={onClose}
      title={session?.mode === "retry" ? "重试任务外发资料确认" : "发送前外发资料预览与确认"}
      description="核对即将交给 AI 引擎的实际文稿范围、文献题录、实验表行列、图片说明与完整提示文本；确认后携带校验摘要提交。"
      maxWidthClass="max-w-4xl"
    >
      {draftInput ? (
        <div className="space-y-4 text-xs">
          {driftWarning ? (
            <div
              role="alert"
              className="flex items-start gap-2 rounded-md border border-warn/40 bg-warn-soft p-3 text-fg"
            >
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-warn" />
              <div className="space-y-1">
                <p className="font-semibold text-warn">外发内容版本已变化（已阻止自动发送）</p>
                <p className="text-[11px]">{driftWarning}</p>
              </div>
            </div>
          ) : null}

          {preview?.reanchored ? (
            <div
              role="status"
              className="flex items-start gap-2 rounded-md border border-accent-border bg-accent-soft p-3 text-fg"
            >
              <Eye className="mt-0.5 h-4 w-4 shrink-0 text-accent" />
              <div className="space-y-1">
                <p className="font-semibold text-accent">已根据原文与上下文自动重新定位选区</p>
                <p className="text-[11px] text-fg-soft">
                  文稿版本已更新，系统已自动将重试范围重新锁定到原选区文字（字符{" "}
                  {preview.selection ? `${preview.selection[0]}..${preview.selection[1]}` : ""}），未改变原目标对象。
                </p>
              </div>
            </div>
          ) : null}

          {preview?.full_doc_strategy === "segmented" ? (
            <div
              role="status"
              className="flex items-start gap-2 rounded-md border border-line bg-surface-subtle p-3 text-fg"
            >
              <FileText className="mt-0.5 h-4 w-4 shrink-0 text-accent" />
              <div className="space-y-1">
                <p className="font-semibold text-fg">
                  全文长文档已启用可追踪分段处理（共 {preview.segments?.length ?? 0} 段）
                </p>
                <p className="text-[11px] text-muted">
                  各分段按既定章节顺序送入并在候选生成后检查覆盖完整性；如部分失败或缺失章节将整单拦截，不会写入半成品。
                </p>
              </div>
            </div>
          ) : null}

          {previewError ? (
            <ErrorBanner
              title="无法生成外发预览"
              code={previewError.code}
              message={sanitizeWriterMessage(previewError.message)}
              hint={sanitizeWriterMessage(previewError.hint)}
              onRetry={() => void fetchPreview(draftInput)}
            />
          ) : null}

          {submitError ? (
            <ErrorBanner
              title="发送任务失败"
              code={submitError.code}
              message={sanitizeWriterMessage(submitError.message)}
              hint={sanitizeWriterMessage(submitError.hint)}
            />
          ) : null}

          {session?.onReselect && (previewError ?? submitError)?.code === "ERR_SELECTION_RELOCATE_REQUIRED" ? (
            <Button type="button" variant="outline" onClick={() => {
              const error = previewError ?? submitError;
              if (error) session.onReselect?.(error);
            }}>
              回到文稿重新选区
            </Button>
          ) : null}

          {/* 1 & 2: 接收方、模型、运行模式与边界说明 */}
          <section
            aria-label="接收方与指令配置"
            className="space-y-3 rounded-md border border-line bg-surface-subtle p-3"
          >
            {session?.mode === "retry" ? <ModelPicker retry runner={currentRunner}
              denyExtraReads={draftInput.scope?.deny_extra_reads}
              model={draftInput.model ?? ""} effort={draftInput.scope?.effort}
              runners={runnerOptions} disabled={submitting}
              onSelect={(runner, model, effort) => updateDraftAndPreview(prev => ({
                ...prev, runner, model: model || null, scope: { ...prev.scope, effort },
              }))}/> : <div className="grid gap-3 sm:grid-cols-2">
              <label className="space-y-1">
                <span className="font-medium text-muted">接收引擎</span>
                <Select
                  aria-label="预览接收 AI 引擎"
                  value={currentRunner}
                  disabled={submitting}
                  onChange={(event) => {
                    const nextRunner = event.target.value as AgentRunnerKind;
                    const nextModel =
                      nextRunner !== currentRunner
                        ? agentOptions?.runner_models?.[nextRunner] ?? null
                        : draftInput.model ?? null;
                    updateDraftAndPreview((prev) => ({
                      ...prev,
                      runner: nextRunner,
                      model: nextModel,
                        scope: { ...prev.scope, effort: null },
                    }));
                  }}
                >
                  {runnerOptions.map((opt) => (
                    <option key={opt.runner} value={opt.runner}>
                      {opt.label || RUNNER_LABELS[opt.runner] || opt.runner}
                      {runnerAvailabilityTag(opt)}
                    </option>
                  ))}
                </Select>
              </label>

              <label className="space-y-1">
                <span className="font-medium text-muted">模型覆盖（留空使用引擎默认）</span>
                {currentModels.length > 0 ? (
                  <Select
                    aria-label="预览使用模型"
                    value={draftInput.model ?? ""}
                    disabled={submitting}
                    onChange={(event) =>
                      updateDraftAndPreview((prev) => ({
                        ...prev,
                        model: event.target.value || null,
                        scope: { ...prev.scope, effort: null },
                      }))
                    }
                  >
                    <option value="">引擎默认模型</option>
                    {currentModels.map((m) => (
                      <option key={m} value={m}>
                        {m}
                      </option>
                    ))}
                  </Select>
                ) : (
                  <Input
                    aria-label="预览使用模型"
                    value={draftInput.model ?? ""}
                    placeholder="留空使用引擎默认模型"
                    disabled={submitting}
                    onChange={(event) => {
                      const val = event.target.value.trim() || null;
                      setPreview(null);
                      setDraftInput((prev) => (prev ? { ...prev, model: val, scope: { ...prev.scope, effort: null } } : prev));
                    }}
                    onBlur={() => {
                      if (draftInput) void fetchPreview(draftInput);
                    }}
                  />
                )}
              </label>
            </div>}

            {session?.dispatch ? (
              <p>指令由当前操作生成，请展开下方完整文本核对。同步所需的数值属于指令，排除附件不会移除指令中的数值。</p>
            ) : <label className="block space-y-1">
              <span className="font-medium text-muted">任务指令</span>
              <Textarea
                aria-label="预览任务指令"
                rows={2}
                value={draftInput.instruction ?? ""}
                disabled={submitting}
                onChange={(event) => {
                  const val = event.target.value;
                  setPreview(null);
                  setDraftInput((prev) => (prev ? { ...prev, instruction: val } : prev));
                }}
                onBlur={() => {
                  if (draftInput) void fetchPreview(draftInput);
                }}
              />
            </label>}

            {preview ? (
              <div className="space-y-1.5 rounded border border-line bg-surface p-2.5 text-[11px]">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span>
                    实际接收方：<strong className="break-all font-mono text-fg">{displayReceiver(preview.runner, preview.receiver)}</strong>
                  </span>
                  <div className="flex flex-wrap items-center gap-1.5">
                    <Badge tone="accent">{preview.mode}</Badge>
                    <Badge tone="muted">{preview.model || "默认模型"}</Badge>
                    <Badge tone="muted">思考强度 · {draftInput.scope?.effort ?? "跟随默认"}</Badge>
                  </div>
                </div>
                <p className="text-muted">
                  {preview.boundary === "http_body"
                    ? "外发边界（http_body）：以下预览文本将作为请求正文发送至该 OpenAI 兼容服务地址。"
                    : "外发边界（cli_input）：以下展示的是 PaperFlow 交给本机程序的工作输入，不承诺第三方 CLI 自身全部后续网络行为。"}
                </p>
              </div>
            ) : null}

            {runnerUnavailable ? (
              <p className="rounded border border-warn/35 bg-warn-soft px-2.5 py-1.5 text-[11px] text-warn">
                当前选择的引擎不可用：{currentRunnerOpt?.detail || "请切换其他可用引擎。"}
              </p>
            ) : null}
          </section>

          {draftInput.skill === "rebuttal-draft" ? (
            <section
              aria-label="审稿回复目标确认"
              className="space-y-2.5 rounded-md border border-accent-border bg-surface-subtle p-3"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="font-semibold text-fg">审稿回复目标与写回确认</span>
                <Badge tone={preview?.rebuttal_target?.mode === "standalone" ? "warn" : "accent"}>
                  {preview?.rebuttal_target?.mode === "standalone"
                    ? "独立草稿（不自动写回条目）"
                    : "写回指定审稿条目"}
                </Badge>
              </div>

              {isCreate ? (
                <div className="grid gap-2 sm:grid-cols-3">
                  <label className="space-y-1">
                    <span className="text-[11px] font-medium text-muted">回复模式</span>
                    <Select
                      aria-label="预览审稿回复模式"
                      value={draftInput.scope?.rebuttal_mode ?? (draftInput.scope?.rebuttal_item_id ? "item" : "standalone")}
                      disabled={submitting}
                      onChange={(event) => {
                        const nextMode = event.target.value as "item" | "standalone";
                        if (nextMode === "standalone") {
                          updateDraftAndPreview((prev) => ({
                            ...prev,
                            scope: {
                              ...prev.scope,
                              rebuttal_mode: "standalone",
                              rebuttal_item_id: null,
                              rebuttal_expected_version: null,
                            },
                          }));
                        } else {
                          const fallbackRound =
                            draftInput.scope?.rebuttal_round_id || rebuttalRounds[0]?.round_id || "";
                          const firstItem = rebuttalItems[0] ?? null;
                          updateDraftAndPreview((prev) => ({
                            ...prev,
                            scope: {
                              ...prev.scope,
                              rebuttal_mode: "item",
                              rebuttal_round_id: fallbackRound || null,
                              rebuttal_item_id: firstItem?.item_id ?? null,
                              rebuttal_expected_version: firstItem?.version ?? null,
                            },
                          }));
                        }
                      }}
                    >
                      <option value="item">写回审稿条目</option>
                      <option value="standalone">独立草稿（手动关联）</option>
                    </Select>
                  </label>

                  <label className="space-y-1">
                    <span className="text-[11px] font-medium text-muted">审稿轮次</span>
                    <Select
                      aria-label="预览审稿轮次"
                      value={activeRebuttalRoundId}
                      disabled={submitting}
                      onChange={(event) => {
                        const nextRound = event.target.value || null;
                        void (async () => {
                          const loaded = nextRound
                            ? (await api.rebuttalItems(nextRound).catch(() => ({ items: [] }))).items
                            : [];
                          const nextItem = loaded[0] ?? null;
                          const isItemMode =
                            (draftInput.scope?.rebuttal_mode ?? "item") === "item";
                          updateDraftAndPreview((prev) => ({
                            ...prev,
                            scope: {
                              ...prev.scope,
                              rebuttal_round_id: nextRound,
                              rebuttal_item_id: isItemMode ? (nextItem?.item_id ?? null) : null,
                              rebuttal_expected_version: isItemMode ? (nextItem?.version ?? null) : null,
                            },
                          }));
                        })();
                      }}
                    >
                      <option value="">不限定轮次</option>
                      {rebuttalRounds.map((rnd) => (
                        <option key={rnd.round_id} value={rnd.round_id}>
                          {rnd.display_name}
                        </option>
                      ))}
                    </Select>
                  </label>

                  {(draftInput.scope?.rebuttal_mode ?? "item") === "item" ? (
                    <label className="space-y-1">
                      <span className="text-[11px] font-medium text-muted">目标审稿条目</span>
                      <Select
                        aria-label="预览目标审稿条目"
                        value={draftInput.scope?.rebuttal_item_id ?? ""}
                        disabled={submitting}
                        onChange={(event) => {
                          const nextItemId = event.target.value || null;
                          const chosen =
                            rebuttalItems.find((it) => it.item_id === nextItemId) ?? null;
                          updateDraftAndPreview((prev) => ({
                            ...prev,
                            scope: {
                              ...prev.scope,
                              rebuttal_mode: "item",
                              rebuttal_round_id: chosen?.round_id ?? prev.scope?.rebuttal_round_id ?? null,
                              rebuttal_item_id: chosen?.item_id ?? nextItemId,
                              rebuttal_expected_version: chosen?.version ?? null,
                            },
                          }));
                        }}
                      >
                        <option value="">请选择审稿条目</option>
                        {rebuttalItems.map((it) => (
                          <option key={it.item_id} value={it.item_id}>
                            {it.reviewer} #{it.order} (v{it.version})
                          </option>
                        ))}
                      </Select>
                    </label>
                  ) : null}
                </div>
              ) : null}

              {preview?.rebuttal_target ? (
                <div className="space-y-1 rounded border border-line bg-surface p-2.5 text-[11px]">
                  <div>
                    目标轮次：<strong>{preview.rebuttal_target.round_name || "未指定"}</strong>
                    {preview.rebuttal_target.mode === "item" && preview.rebuttal_target.reviewer ? (
                      <>
                        {" "}· 目标条目：
                        <strong>
                          {preview.rebuttal_target.reviewer} #{preview.rebuttal_target.order}
                        </strong>
                        {preview.rebuttal_target.expected_version ? (
                          <span className="text-muted">
                            {" "}(当前版本 v{preview.rebuttal_target.expected_version})
                          </span>
                        ) : null}
                      </>
                    ) : null}
                  </div>
                  {preview.rebuttal_target.comment ? (
                    <p className="line-clamp-3 text-fg-soft">
                      审稿意见：{preview.rebuttal_target.comment}
                    </p>
                  ) : (
                    <p className="text-muted">
                      将保存为完整独立草稿，不会自动覆盖任何已有审稿条目的回复内容。
                    </p>
                  )}
                </div>
              ) : null}
            </section>
          ) : null}

          {/* 3: 正文范围与上下文开关 */}
          <section aria-label="正文范围与上下文" className="space-y-2 rounded-md border border-line bg-surface p-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-semibold text-fg">正文范围与补充参考内容</span>
              {isCreate ? (
                <div className="flex flex-wrap items-center gap-3 text-[11px]">
                  <label className="inline-flex cursor-pointer items-center gap-1.5">
                    <input
                      type="checkbox"
                      checked={draftInput.scope?.selection ? !!materials.context_sources?.length && !!materials.include_context : materials.include_context ?? true}
                      disabled={submitting}
                      onChange={(event) =>
                        updateMaterials((prev) => ({
                          ...prev,
                          include_context: event.target.checked,
                          context_sources: draftInput.scope?.selection && event.target.checked && !prev.context_sources?.length
                            ? ["neighbors"] : prev.context_sources,
                        }))
                      }
                    />
                    <span>{draftInput.scope?.selection ? materials.context_sources?.length
                      ? "附带选区已选参考资料" : "附带前后段落" : "附带全文大纲、前文摘要与术语表"}</span>
                  </label>
                  {draftInput.skill === "rebuttal-draft" ? (
                    <label className="inline-flex cursor-pointer items-center gap-1.5">
                      <input
                        type="checkbox"
                        checked={materials.include_reviews ?? false}
                        disabled={submitting}
                        onChange={(event) =>
                          updateMaterials((prev) => ({
                            ...prev,
                            include_reviews: event.target.checked,
                          }))
                        }
                      />
                      <span>附带同轮次其他审稿意见</span>
                    </label>
                  ) : null}
                </div>
              ) : (
                <span className="text-[11px] text-muted">重试沿用原任务正文与资料排除策略</span>
              )}
            </div>

            {preview ? (
              <div className="grid gap-2 text-[11px] text-fg-soft sm:grid-cols-2">
                <div>
                  目标文件：<span className="font-mono text-fg">{preview.target_files.join(", ") || "无"}</span>
                </div>
                <div>
                  章节 / 选区：
                  <span className="font-mono text-fg">
                    {preview.selection ? "选区" : preview.target_section || "全文"}
                    {preview.selection ? ` (字符 ${preview.selection[0]}..${preview.selection[1]})` : ""}
                  </span>
                </div>
                <div>
                  补充参考内容：
                  {preview.selection && preview.automatic.length ? "已按选区授权附带" : preview.outline
                    ? `含大纲、前 ${preview.prior_sections} 节末 ${preview.tail_limit > 0 ? 120 : 0} 词、连续尾窗 ${preview.tail_limit} 词、术语 ${preview.terms_limit} 项`
                    : "已关闭（仅发送目标内容与明确挂接资料）"}
                </div>
                <div>
                  {preview.automatic.length > 0 ? (
                    <span>自动补充：{preview.automatic.join("、")}</span>
                  ) : (
                    <span>自动补充：无</span>
                  )}
                </div>
              </div>
            ) : null}

            {preview && preview.recommendations.length > 0 ? (
              <p className="rounded bg-surface-subtle px-2.5 py-1.5 text-[11px] text-muted">
                正文或指令中提及但未自动附加的标识（仅提示，未自动外发）：
                <span className="font-mono text-fg"> {preview.recommendations.join(", ")}</span>
              </p>
            ) : null}
          </section>

          {/* 4, 6, 7, 8: 用户挂接资料、文献、实验表行列选择与图片说明 */}
          <section aria-label="外发附件清单" className="space-y-3 rounded-md border border-line bg-surface p-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="font-semibold text-fg">外发资料清单与排除控制</span>
              <Button
                type="button"
                variant="outline"
                size="xs"
                disabled={loadingPreview || submitting}
                onClick={() => void fetchPreview(draftInput)}
              >
                <RefreshCw className="h-3 w-3" />
                <span>重新预览</span>
              </Button>
            </div>

            {/* 文献题录 */}
            {allRefs.length > 0 || (preview?.references.length ?? 0) > 0 ? (
              <div className="space-y-1.5">
                <div className="flex items-center gap-1.5 font-medium text-fg-soft">
                  <FileText className="h-3.5 w-3.5 text-accent" />
                  <span>文献题录（仅传 cite_key、标题、年份、页数，不传全文 PDF）</span>
                </div>
                <div className="space-y-1">
                  {allRefs.map((citeKey) => {
                    const excluded = excludedRefs.has(citeKey);
                    const meta = preview?.references.find((r) => r.cite_key === citeKey);
                    return (
                      <div
                        key={citeKey}
                        className="flex flex-wrap items-center justify-between gap-2 rounded border border-line bg-surface-subtle px-2.5 py-1.5 text-[11px]"
                      >
                        <div className="min-w-0 flex-1">
                          <span className="font-mono font-semibold text-fg">@{citeKey}</span>
                          {meta ? (
                            <span className="ml-2 text-muted">
                              {meta.title} ({meta.year ?? "n.d."}, {meta.page_count} 页)
                            </span>
                          ) : excluded ? (
                            <span className="ml-2 text-warn">已排除，不会外发</span>
                          ) : null}
                        </div>
                        {isCreate ? (
                          <Button
                            type="button"
                            variant="outline"
                            size="xs"
                            disabled={submitting}
                            onClick={() =>
                              updateMaterials((prev) => {
                                const cur = new Set(prev.excluded_refs ?? []);
                                if (excluded) cur.delete(citeKey);
                                else cur.add(citeKey);
                                return { ...prev, excluded_refs: Array.from(cur) };
                              })
                            }
                          >
                            {excluded ? "恢复附加" : "排除此文献"}
                          </Button>
                        ) : null}
                      </div>
                    );
                  })}
                </div>
              </div>
            ) : null}

            {/* 实验数据表与精确行列选择器 */}
            {allTables.length > 0 || (preview?.tables.length ?? 0) > 0 ? (
              <div className="space-y-2">
                <div className="flex items-center gap-1.5 font-medium text-fg-soft">
                  <Table2 className="h-3.5 w-3.5 text-metric" />
                  <span>实验数据表（支持按稳定行 ID 与列筛选）</span>
                </div>
                {allTables.map((tid) => {
                  const excluded = excludedTables.has(tid);
                  const previewTbl = preview?.tables.find((t) => t.id === tid);
                  const detail = tableDetails[tid]?.table;
                  const selectedRows = materials.rows?.[tid] ?? [];
                  const selectedCols = materials.columns?.[tid] ?? [];

                  return (
                    <div
                      key={tid}
                      className="space-y-2 rounded border border-line bg-surface-subtle p-2.5 text-[11px]"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div>
                          <span className="font-mono font-semibold text-fg">@{tid}</span>
                          {previewTbl ? (
                            <span className="ml-2 text-muted">
                              {previewTbl.name} · 本次传递 {previewTbl.rows.length} / 共 {previewTbl.total} 行 · 列：[
                              {previewTbl.columns.join(", ")}]
                            </span>
                          ) : excluded ? (
                            <span className="ml-2 text-warn">已排除整张实验表，不会外发</span>
                          ) : null}
                        </div>
                        {isCreate ? (
                          <Button
                            type="button"
                            variant="outline"
                            size="xs"
                            disabled={submitting}
                            onClick={() =>
                              updateMaterials((prev) => {
                                const cur = new Set(prev.excluded_tables ?? []);
                                if (excluded) cur.delete(tid);
                                else cur.add(tid);
                                return { ...prev, excluded_tables: Array.from(cur) };
                              })
                            }
                          >
                            {excluded ? "恢复此表" : "排除此表"}
                          </Button>
                        ) : null}
                      </div>

                      {previewTbl?.truncated ? (
                        <p className="rounded border border-warn/35 bg-warn-soft px-2 py-1 text-warn">
                          提示：未指定具体行时仅截取前 20 行（共 {previewTbl.total} 行）。如需传递第 21 行及后续数据，请在下方勾选具体行。
                        </p>
                      ) : null}

                      {!excluded && isCreate && detail ? (
                        <div className="space-y-2 rounded border border-line bg-surface p-2">
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <span className="font-medium text-muted">
                              选择传递列（未选默认全列）：
                            </span>
                            {(selectedRows.length > 0 || selectedCols.length > 0) ? (
                              <button
                                type="button"
                                className="cursor-pointer text-[11px] font-medium text-accent hover:underline"
                                onClick={() =>
                                  updateMaterials((prev) => {
                                    const nextRows = { ...(prev.rows ?? {}) };
                                    const nextCols = { ...(prev.columns ?? {}) };
                                    delete nextRows[tid];
                                    delete nextCols[tid];
                                    return { ...prev, rows: nextRows, columns: nextCols };
                                  })
                                }
                              >
                                重置为默认（前 20 行 / 全列）
                              </button>
                            ) : null}
                          </div>
                          <div className="flex flex-wrap gap-2">
                            {detail.columns.map((col) => {
                              const checked = selectedCols.includes(col.key);
                              return (
                                <label
                                  key={col.key}
                                  className="inline-flex cursor-pointer items-center gap-1 rounded border border-line bg-surface-subtle px-2 py-0.5 font-mono"
                                >
                                  <input
                                    type="checkbox"
                                    checked={checked}
                                    onChange={(event) => {
                                      const next = event.target.checked
                                        ? [...selectedCols, col.key]
                                        : selectedCols.filter((c) => c !== col.key);
                                      updateMaterials((prev) => {
                                        const nextCols = { ...(prev.columns ?? {}) };
                                        if (next.length === 0) delete nextCols[tid];
                                        else nextCols[tid] = next;
                                        return { ...prev, columns: nextCols };
                                      });
                                    }}
                                  />
                                  <span>{col.key}</span>
                                </label>
                              );
                            })}
                          </div>

                          <div className="font-medium text-muted">
                            选择传递行（未选默认前 20 行；共 {detail.rows.length} 行）：
                          </div>
                          <div className="max-h-36 space-y-1 overflow-y-auto rounded border border-line bg-surface-subtle p-1.5">
                            {detail.rows.map((row, idx) => {
                              const checked = selectedRows.includes(row.row_id);
                              const summary = Object.entries(row.values)
                                .slice(0, 4)
                                .map(([k, v]) => `${k}=${v}`)
                                .join(", ");
                              return (
                                <label
                                  key={row.row_id}
                                  className="flex cursor-pointer items-center gap-2 rounded px-1.5 py-0.5 hover:bg-surface"
                                >
                                  <input
                                    type="checkbox"
                                    aria-label={`选择表 ${tid} 第 ${idx + 1} 行 ${row.row_id}`}
                                    checked={checked}
                                    onChange={(event) => {
                                      const next = event.target.checked
                                        ? [...selectedRows, row.row_id]
                                        : selectedRows.filter((r) => r !== row.row_id);
                                      updateMaterials((prev) => {
                                        const nextRows = { ...(prev.rows ?? {}) };
                                        if (next.length === 0) delete nextRows[tid];
                                        else nextRows[tid] = next;
                                        return { ...prev, rows: nextRows };
                                      });
                                    }}
                                  />
                                  <span className="shrink-0 font-mono text-muted">#{idx + 1}</span>
                                  <span className="shrink-0 font-mono font-medium text-fg">
                                    {row.row_id}
                                  </span>
                                  <span className="truncate font-mono text-muted">{summary}</span>
                                </label>
                              );
                            })}
                          </div>
                        </div>
                      ) : null}
                    </div>
                  );
                })}
              </div>
            ) : null}

            {/* 图片传图方式与元信息明细 */}
            {allFigures.length > 0 || (preview?.figures.length ?? 0) > 0 ? (
              <div className="space-y-1.5">
                <div className="flex flex-wrap items-center justify-between gap-2 font-medium text-fg-soft">
                  <div className="flex items-center gap-1.5">
                    <ImageIcon
                      className={
                        preview?.image_capability?.can_read_image
                          ? "h-3.5 w-3.5 text-ok"
                          : "h-3.5 w-3.5 text-warn"
                      }
                    />
                    <span>
                      {preview?.image_capability?.delivery_mode === "multimodal_image"
                        ? "论文插图（将随请求直传原图像素）"
                        : preview?.image_capability?.delivery_mode === "readonly_tool"
                          ? "论文插图（通过任务级受控只读读图工具访问选中原图）"
                          : preview?.image_capability?.delivery_mode === "mixed"
                            ? "论文插图（混合传入：部分传递原图，部分降级仅文字）"
                            : "论文插图（当前仅传图题与文字元信息，未传原图像素）"}
                    </span>
                  </div>
                  {preview?.image_capability ? (
                    <span className="text-[10.5px] text-muted">
                      原图直传 {preview.image_capability.transmitted_count} · 工具授权{" "}
                      {preview.image_capability.tool_authorized_count} · 仅文字降级{" "}
                      {preview.image_capability.metadata_only_count}
                    </span>
                  ) : null}
                </div>

                {preview?.image_capability &&
                preview.image_capability.metadata_only_count > 0 &&
                preview.image_capability.warning_message ? (
                  <div className="space-y-1.5 rounded border border-warn/35 bg-warn-soft px-2.5 py-2 text-[11px] text-fg-soft">
                    <p className="font-medium text-warn">
                      {preview.image_capability.warning_message}
                    </p>
                    {isCreate ? (
                      <div className="flex flex-wrap items-center gap-1.5">
                        {runnerOptions
                          .filter(
                            (opt) =>
                              opt.runner !== currentRunner &&
                              opt.available !== false &&
                              (opt.capabilities?.image === "supported_input" ||
                                opt.capabilities?.image === "supported_readonly_tool"),
                          )
                          .map((opt) => (
                            <Button
                              key={opt.runner}
                              type="button"
                              variant="outline"
                              size="xs"
                              disabled={submitting}
                              onClick={() =>
                                updateDraftAndPreview((prev) => ({
                                  ...prev,
                                  runner: opt.runner,
                                  scope: { ...prev.scope, effort: null },
                                  model:
                                    agentOptions?.runner_models?.[opt.runner] ??
                                    null,
                                }))
                              }
                            >
                              改用 {opt.label || RUNNER_LABELS[opt.runner] || opt.runner}
                            </Button>
                          ))}
                      </div>
                    ) : null}
                  </div>
                ) : null}

                <div className="space-y-1">
                  {allFigures.map((figKey) => {
                    const excluded = excludedFigures.has(figKey);
                    const figMeta = preview?.figures.find((f) => f.key === figKey);
                    const delivery = figMeta?.delivery ?? "metadata_only";
                    const deliveryBadge =
                      delivery === "multimodal_image"
                        ? { tone: "ok" as const, label: "直传原图 (multimodal_image)" }
                        : delivery === "readonly_tool"
                          ? { tone: "accent" as const, label: "受控读图工具 (readonly_tool)" }
                          : delivery === "unavailable"
                            ? { tone: "error" as const, label: "图片不可用 (unavailable)" }
                            : { tone: "warn" as const, label: "仅文字元信息 (metadata_only)" };
                    return (
                      <div
                        key={figKey}
                        className="flex flex-wrap items-center justify-between gap-2 rounded border border-line bg-surface-subtle px-2.5 py-1.5 text-[11px]"
                      >
                        <div className="min-w-0 flex-1">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="font-mono font-semibold text-fg">
                              @{figKey}
                              {figMeta?.fig_number ? ` (Fig. ${figMeta.fig_number})` : ""}
                            </span>
                            <Badge tone={deliveryBadge.tone}>{deliveryBadge.label}</Badge>
                            {figMeta?.sha256 && figMeta.sha256 !== "missing" ? (
                              <span className="font-mono text-[10px] text-muted">
                                {figMeta.mime_type || ""} · {figMeta.sha256.slice(0, 10)}…
                              </span>
                            ) : null}
                          </div>
                          {figMeta?.fallback_reason ? (
                            <p className="mt-0.5 text-[10.5px] text-warn">
                              {figMeta.fallback_reason}
                            </p>
                          ) : null}
                          {figMeta ? (
                            <p className="mt-0.5 truncate font-mono text-muted">{figMeta.content}</p>
                          ) : excluded ? (
                            <p className="mt-0.5 text-warn">已排除，不会外发</p>
                          ) : null}
                        </div>
                        {isCreate ? (
                          <Button
                            type="button"
                            variant="outline"
                            size="xs"
                            disabled={submitting}
                            onClick={() =>
                              updateMaterials((prev) => {
                                const cur = new Set(prev.excluded_figures ?? []);
                                if (excluded) cur.delete(figKey);
                                else cur.add(figKey);
                                return { ...prev, excluded_figures: Array.from(cur) };
                              })
                            }
                          >
                            {excluded ? "恢复此图" : "排除此图"}
                          </Button>
                        ) : null}
                      </div>
                    );
                  })}
                </div>
              </div>
            ) : null}

            {preview && preview.omitted.length > 0 ? (
              <div className="rounded border border-line bg-surface-subtle px-2.5 py-1.5 text-[11px] text-muted">
                截断或未命中项：<span className="font-mono">{preview.omitted.join(", ")}</span>
              </div>
            ) : null}
          </section>

          {/* 9: 完整即将交给程序的真实 Prompt */}
          <details className="rounded-md border border-line bg-surface-subtle p-3">
            <summary className="flex cursor-pointer items-center gap-1.5 font-medium text-fg">
              <Eye className="h-3.5 w-3.5 text-accent" />
              <span>
                {loadingPreview
                  ? "正在向后端生成真实外发输入预览…"
                  : `展开查看完整外发文本（共 ${preview?.prompt.length ?? 0} 字符）`}
              </span>
            </summary>
            {preview ? (
              <pre className="mt-2.5 max-h-60 overflow-y-auto whitespace-pre-wrap break-words rounded border border-line bg-surface p-2.5 font-mono text-[11px] leading-relaxed text-fg-body">
                {preview.prompt}
              </pre>
            ) : null}
          </details>

          <footer className="flex flex-wrap items-center justify-between gap-2 border-t border-line pt-3">
            <span className="font-mono text-[10.5px] text-muted">
              {preview ? `校验摘要：${preview.preview_sha256.slice(0, 12)}…` : "等待预览摘要…"}
            </span>
            <div className="flex items-center gap-2">
              <Button type="button" variant="outline" size="sm" onClick={onClose} disabled={submitting}>
                取消
              </Button>
              <Button
                type="button"
                variant="primary"
                size="sm"
                disabled={loadingPreview || submitting || !preview || runnerUnavailable}
                onClick={() => void handleConfirm()}
              >
                <Send className="h-3.5 w-3.5" />
                <span>{submitting ? "发送中…" : "确认发送"}</span>
              </Button>
            </div>
          </footer>
        </div>
      ) : null}
    </ModalDialog>
  );
}
