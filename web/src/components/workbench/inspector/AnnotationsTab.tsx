import { useEffect, useRef, useState } from "react";
import { Check, Trash2 } from "lucide-react";

import { toApiError, type ApiError } from "../../../api/client";
import type { ReviewAnnotation, ReviewAnnotationColor } from "../../../api/types";
import {
  ANNOTATION_COLOR_OPTIONS,
  annotationColorMeta,
  REVIEW_ANNOTATION_STATUS_LABEL,
} from "../../../lib/auditHelpers";
import { sanitizeWriterMessage } from "../../../lib/uiText";
import { cn } from "../../../lib/utils";
import { ErrorBanner } from "../../Feedback";
import { Button } from "../../ui/button";
import { Textarea } from "../../ui/textarea";
import type { AnnotationDraftTarget, RightInspectorTab } from "./types";

export function AnnotationsTab({
  isV2Doc,
  tab,
  reviewAnnotations,
  annotationDraftTarget,
  focusedAnnotationId,
  onCancelAnnotationDraft,
  onCreateAnnotation,
  onFocusAnnotation,
  onDispatchAnnotations,
  onUpdateAnnotation,
  onDeleteAnnotation,
  onChangeTab,
}: {
  isV2Doc: boolean;
  tab: RightInspectorTab;
  reviewAnnotations: ReviewAnnotation[];
  annotationDraftTarget: AnnotationDraftTarget | null;
  focusedAnnotationId: string | null;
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
  onDispatchAnnotations?: (opts: {
    color?: ReviewAnnotationColor;
    annotation_ids?: string[];
  }) => Promise<void>;
  onUpdateAnnotation?: (
    annotationId: string,
    body: { comment?: string; color?: ReviewAnnotationColor },
  ) => Promise<void>;
  onDeleteAnnotation?: (annotationId: string) => Promise<void>;
  onChangeTab: (next: RightInspectorTab) => void;
}) {
  const [colorFilter, setColorFilter] = useState<ReviewAnnotationColor | "all">("all");
  const [draftColor, setDraftColor] = useState<ReviewAnnotationColor>("yellow");
  const [draftComment, setDraftComment] = useState("");
  const [draftBusy, setDraftBusy] = useState(false);
  const [draftError, setDraftError] = useState<string | null>(null);
  const [dispatchBusy, setDispatchBusy] = useState(false);
  const [annotationActionError, setAnnotationActionError] = useState<ApiError | null>(null);
  const [editingAnnId, setEditingAnnId] = useState<string | null>(null);
  const [editingAnnText, setEditingAnnText] = useState("");
  const [editingAnnColor, setEditingAnnColor] = useState<ReviewAnnotationColor>("yellow");
  const draftInputRef = useRef<HTMLTextAreaElement | null>(null);

  useEffect(() => {
    if (annotationDraftTarget) {
      setDraftComment("");
      setDraftError(null);
      if (tab === "annotations") {
        draftInputRef.current?.focus();
      }
    }
  }, [annotationDraftTarget, tab]);

  if (!isV2Doc) {
    return (
      <div className="space-y-3">
        <div className="rounded-md border border-dashed border-line bg-sidebar p-3.5 text-xs leading-6 text-muted">
          当前工作区处于旧稿只读兼容模式。请先在画布顶部点击「升级为可编辑文稿」，即可启用划词批注与颜色分组派发。
        </div>
      </div>
    );
  }

  async function submitNewAnnotation() {
    if (
      !annotationDraftTarget ||
      !onCreateAnnotation ||
      !draftComment.trim() ||
      draftBusy
    ) {
      return;
    }
    setDraftBusy(true);
    setDraftError(null);
    try {
      await onCreateAnnotation({
        file_path: annotationDraftTarget.file_path,
        doc_sha256: annotationDraftTarget.doc_sha256,
        color: draftColor,
        char_start: annotationDraftTarget.start,
        char_end: annotationDraftTarget.end,
        comment: draftComment.trim(),
      }, annotationDraftTarget.selectedSource);
      setDraftComment("");
      setColorFilter((prev) => (prev !== "all" && prev !== draftColor ? "all" : prev));
      onCancelAnnotationDraft?.();
    } catch (cause) {
      setDraftError(sanitizeWriterMessage(toApiError(cause).message));
    } finally {
      setDraftBusy(false);
    }
  }

  async function runDispatch(opts: {
    color?: ReviewAnnotationColor;
    annotation_ids?: string[];
  }) {
    if (!onDispatchAnnotations || dispatchBusy) return;
    setDispatchBusy(true);
    setAnnotationActionError(null);
    try {
      await onDispatchAnnotations(opts);
    } catch (cause) {
      setAnnotationActionError(toApiError(cause));
    } finally {
      setDispatchBusy(false);
    }
  }

  const openAnnotations = reviewAnnotations.filter((ann) => ann.status === "open");
  const openByColor = ANNOTATION_COLOR_OPTIONS.map((opt) => ({
    opt,
    count: openAnnotations.filter((ann) => ann.color === opt.id).length,
  })).filter((entry) => entry.count > 0);
  const filtered = reviewAnnotations.filter(
    (ann) => colorFilter === "all" || ann.color === colorFilter,
  );

  return (
    <div className="space-y-3">
      {/* 五色自由分组语义说明 */}
      <div className="rounded-md border border-line bg-sidebar p-2.5 text-[11px] leading-5 text-fg-soft">
        <div className="font-semibold text-fg">为什么有五种颜色？</div>
        <p className="mt-0.5 text-muted">
          黄/蓝/绿/红/紫仅作自由联动修改分组标签，无固定严重等级语义。把分散在不同章节、希望 AI 一起联合改写的文段标成同色，即可一次打包派发并生成同一份连贯 Diff。
        </p>
      </div>

      {/* 新建批注表单（点「批注修改」自动打开） */}
      {annotationDraftTarget ? (
        <div className="space-y-2 rounded-lg border border-accent-border bg-accent-soft/45 p-3">
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs font-semibold text-fg">新建批注 · 选一个分组色</span>
            <div className="flex items-center gap-1" role="group" aria-label="批注颜色">
              {ANNOTATION_COLOR_OPTIONS.map((opt) => (
                <button
                  key={opt.id}
                  type="button"
                  aria-label={`颜色 ${opt.label}`}
                  aria-pressed={draftColor === opt.id}
                  onClick={() => setDraftColor(opt.id)}
                  className={cn(
                    "inline-flex h-5 w-5 cursor-pointer items-center justify-center rounded-full border",
                    draftColor === opt.id
                      ? "border-fg ring-2 ring-accent/30"
                      : "border-transparent",
                  )}
                >
                  <span className={cn("h-3 w-3 rounded-full", opt.dotClass)} />
                </button>
              ))}
            </div>
          </div>
          <p className="line-clamp-2 rounded border-l-2 border-accent bg-surface px-2 py-1 font-paper text-[11px] text-fg-body">
            {annotationDraftTarget.text}
          </p>
          <Textarea
            ref={draftInputRef}
            aria-label="批注修改指令"
            rows={2}
            value={draftComment}
            onChange={(event) => setDraftComment(event.target.value)}
            placeholder="输入针对这段文字的修改要求（同色将自动合批改写）…"
            className="bg-surface text-xs"
          />
          {draftError ? (
            <p role="alert" className="text-[11px] text-error">
              {draftError}
            </p>
          ) : null}
          <div className="flex justify-end gap-1.5">
            <Button
              type="button"
              variant="ghost"
              size="xs"
              onClick={() => onCancelAnnotationDraft?.()}
            >
              取消
            </Button>
            <Button
              type="button"
              variant="primary"
              size="xs"
              disabled={draftBusy || !draftComment.trim()}
              onClick={() => void submitNewAnnotation()}
            >
              {draftBusy ? "保存中…" : "保存批注"}
            </Button>
          </div>
        </div>
      ) : null}

      {/* 一键派发区（按色组派发 / 派发全部待处理） */}
      <div className="space-y-2 rounded-lg border border-accent-border bg-accent-soft/35 p-2.5">
        <div className="flex items-center justify-between gap-2">
          <strong className="text-xs font-semibold text-fg">
            派发给 AI 生成联合 Diff
          </strong>
          <span className="text-[10.5px] text-muted">按色组或全部派发</span>
        </div>
        <p className="text-[11px] leading-4 text-muted">
          派发后将自动切换到「AI 助手」跟踪进度，完成后进入「Diff 审阅」逐块采纳或拒绝。
        </p>
        {openAnnotations.length > 0 && onDispatchAnnotations ? (
          <div className="flex flex-wrap gap-1.5">
            <Button
              type="button"
              variant="primary"
              size="xs"
              disabled={dispatchBusy}
              onClick={() =>
                void runDispatch({
                  annotation_ids: openAnnotations.map((a) => a.annotation_id),
                })
              }
            >
              派发全部待处理 ({openAnnotations.length})
            </Button>
            {openByColor.map(({ opt, count }) => (
              <Button
                key={opt.id}
                type="button"
                variant="outline"
                size="xs"
                disabled={dispatchBusy}
                onClick={() => void runDispatch({ color: opt.id })}
                className="bg-surface"
              >
                <span className={cn("h-2 w-2 rounded-full", opt.dotClass)} />
                <span>
                  派发{opt.label}色组 ({count})
                </span>
              </Button>
            ))}
          </div>
        ) : (
          <p className="text-[11px] text-muted">
            {reviewAnnotations.some((ann) => ann.status === "bundled")
              ? "待处理批注已派发运行，可在「AI 助手」页签查看进度。"
              : "在正文划选任意片段并点击「批注修改」，即可按颜色分组保存意见。"}
          </p>
        )}
      </div>

      {annotationActionError ? (
        <ErrorBanner
          title="批注操作未完成"
          code={annotationActionError.code}
          message={sanitizeWriterMessage(annotationActionError.message)}
          hint={sanitizeWriterMessage(annotationActionError.hint)}
        />
      ) : null}

      {/* 批注列表与颜色筛选 */}
      <section aria-label="划词批注列表" className="space-y-2 border-t border-line pt-2.5">
        <div className="flex flex-wrap items-center justify-between gap-1.5">
          <span className="text-[11px] font-semibold text-muted">
            当前文档批注（点击定位高亮原文）
          </span>
          <div className="flex flex-wrap items-center gap-1">
            <button
              type="button"
              onClick={() => setColorFilter("all")}
              className={cn(
                "cursor-pointer rounded px-1.5 py-0.5 text-[10.5px]",
                colorFilter === "all"
                  ? "bg-accent-soft font-semibold text-accent"
                  : "text-muted hover:bg-surface-raised",
              )}
            >
              全部
            </button>
            {ANNOTATION_COLOR_OPTIONS.map((opt) => (
              <button
                key={opt.id}
                type="button"
                aria-label={`筛选 ${opt.label}色批注`}
                onClick={() => setColorFilter(opt.id)}
                className={cn(
                  "inline-flex cursor-pointer items-center gap-1 rounded px-1.5 py-0.5 text-[10.5px]",
                  colorFilter === opt.id
                    ? "bg-accent-soft font-semibold text-accent"
                    : "text-muted hover:bg-surface-raised",
                )}
              >
                <span className={cn("h-2 w-2 rounded-full", opt.dotClass)} />
                <span>{opt.label}</span>
              </button>
            ))}
          </div>
        </div>

        {filtered.length === 0 ? (
          <p className="rounded-md border border-dashed border-line bg-sidebar p-3 text-xs leading-5 text-muted">
            当前筛选下暂无批注。在正文划选片段后点击「批注修改」即可新增。
          </p>
        ) : (
          <div className="space-y-2">
            {filtered.map((ann) => {
              const cmeta = annotationColorMeta(ann.color);
              const isEditing = editingAnnId === ann.annotation_id;
              const isFocused = focusedAnnotationId === ann.annotation_id;
              return (
                <div
                  key={ann.annotation_id}
                  className={cn(
                    "space-y-1.5 rounded-lg border p-2.5 text-xs transition-colors",
                    isFocused
                      ? "border-accent bg-accent-soft/35"
                      : "border-line bg-surface hover:border-accent-border",
                  )}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span
                      className={cn(
                        "inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10.5px] font-medium",
                        cmeta.badgeClass,
                      )}
                    >
                      <span className={cn("h-2 w-2 rounded-full", cmeta.dotClass)} />
                      <span>
                        {cmeta.label}色组 · {REVIEW_ANNOTATION_STATUS_LABEL[ann.status]}
                      </span>
                    </span>
                    {ann.status !== "bundled" ? (
                      <div className="flex items-center gap-2 text-[11px]">
                        <button
                          type="button"
                          onClick={() => {
                            setEditingAnnId(ann.annotation_id);
                            setEditingAnnText(ann.comment);
                            setEditingAnnColor(ann.color);
                          }}
                          className="cursor-pointer text-muted hover:text-accent"
                        >
                          编辑
                        </button>
                        <button
                          type="button"
                          aria-label={`删除批注 ${ann.comment}`}
                          onClick={() => {
                            setAnnotationActionError(null);
                            void onDeleteAnnotation?.(ann.annotation_id).catch(
                              (cause) => setAnnotationActionError(toApiError(cause)),
                            );
                          }}
                          className="inline-flex cursor-pointer items-center gap-0.5 text-muted hover:text-error"
                        >
                          <Trash2 className="h-3 w-3" />
                          <span>删除</span>
                        </button>
                      </div>
                    ) : ann.linked_task_id ? (
                      <button
                        type="button"
                        onClick={() => onChangeTab("ai")}
                        className="cursor-pointer text-[11px] font-medium text-accent hover:underline"
                      >
                        查看任务
                      </button>
                    ) : null}
                  </div>

                  {isEditing ? (
                    <>
                      <div className="space-y-2">
                        <div className="flex items-center gap-1" role="group" aria-label="切换分组颜色">
                          {ANNOTATION_COLOR_OPTIONS.map((opt) => (
                            <button
                              key={opt.id}
                              type="button"
                              aria-label={`编辑颜色 ${opt.label}`}
                              aria-pressed={editingAnnColor === opt.id}
                              onClick={() => setEditingAnnColor(opt.id)}
                              className={cn(
                                "inline-flex h-5 w-5 cursor-pointer items-center justify-center rounded-full border",
                                editingAnnColor === opt.id
                                  ? "border-fg ring-2 ring-accent/30"
                                  : "border-transparent",
                              )}
                            >
                              <span className={cn("h-3 w-3 rounded-full", opt.dotClass)} />
                            </button>
                          ))}
                        </div>
                        <Textarea
                          rows={2}
                          value={editingAnnText}
                          onChange={(event) => setEditingAnnText(event.target.value)}
                          className="text-xs"
                        />
                        <div className="flex justify-end gap-1.5">
                          <Button
                            type="button"
                            variant="ghost"
                            size="xs"
                            onClick={() => setEditingAnnId(null)}
                          >
                            取消
                          </Button>
                          <Button
                            type="button"
                            variant="primary"
                            size="xs"
                            onClick={() => {
                              if (!editingAnnText.trim()) return;
                              setAnnotationActionError(null);
                              void onUpdateAnnotation?.(ann.annotation_id, {
                                comment: editingAnnText.trim(),
                                color: editingAnnColor,
                              })
                                .then(() => setEditingAnnId(null))
                                .catch((cause) =>
                                  setAnnotationActionError(toApiError(cause)),
                                );
                            }}
                          >
                            <Check className="h-3 w-3" />
                            <span>保存</span>
                          </Button>
                        </div>
                      </div>
                      <p className="line-clamp-2 rounded bg-sidebar px-2 py-1 font-paper text-[11px] text-fg-soft">
                        “{ann.selected_text}”
                      </p>
                    </>
                  ) : (
                    <button
                      type="button"
                      aria-pressed={isFocused}
                      onClick={() => onFocusAnnotation?.(ann)}
                      className="block w-full cursor-pointer space-y-1.5 rounded text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent"
                    >
                      <p className="font-medium text-fg">{ann.comment}</p>
                      <p className="line-clamp-2 rounded bg-sidebar px-2 py-1 font-paper text-[11px] text-fg-soft">
                        “{ann.selected_text}”
                      </p>
                    </button>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
}
