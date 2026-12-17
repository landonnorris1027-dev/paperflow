import { useState } from "react";
import type { FormEvent } from "react";
import { Check, MessageSquarePlus, Sparkles, X } from "lucide-react";

import type { DiffHunk } from "../../api/types";
import { Button } from "../ui/button";
import { Input } from "../ui/input";

export function InlineDiffBox({
  taskId,
  hunk,
  sourceLabel,
  busy,
  accepting,
  errorMessage,
  onAccept,
  onReject,
  onComment,
  onOpenReview,
  advice = false,
}: {
  taskId: string;
  hunk: DiffHunk;
  sourceLabel: string;
  busy: boolean;
  accepting?: boolean;
  errorMessage?: string;
  onOpenReview?: () => void;
  advice?: boolean;
  onAccept: (taskId: string, hunkId: string) => Promise<void>;
  onReject: (taskId: string, hunkId: string) => Promise<void>;
  onComment: (
    taskId: string,
    hunkId: string,
    comment: string,
    action: "save_only" | "revise_now",
  ) => Promise<void>;
}) {
  const [commentOpen, setCommentOpen] = useState(false);
  const [commentText, setCommentText] = useState("");
  const [commentAction, setCommentAction] = useState<"save_only" | "revise_now">("save_only");

  async function submitComment(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const trimmed = commentText.trim();
    if (!trimmed || busy) return;
    await onComment(taskId, hunk.hunk_id, trimmed, commentAction);
    setCommentText("");
    setCommentOpen(false);
  }

  return (
    <div
      data-hunk-id={hunk.hunk_id}
      className="my-3.5 overflow-hidden rounded-lg border border-line-strong bg-surface font-sans shadow-xs"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line bg-sidebar px-3 py-2 text-[11.5px] text-muted">
        <div className="flex min-w-0 items-center gap-2">
          <span className="truncate font-medium text-fg-soft">{sourceLabel}</span>
          <span className="font-mono text-[11px] text-muted">
            {hunk.file_path} · L{hunk.before_start_line}
          </span>
          {hunk.status !== "pending" ? (
            <span className="rounded bg-surface-raised px-1.5 py-0.5 text-[10.5px] font-medium text-fg-soft">
              {hunk.status === "accepted"
                ? "已采纳"
                : hunk.status === "rejected"
                  ? "已拒绝"
                  : "存在冲突"}
            </span>
          ) : null}
        </div>
        {onOpenReview ? (
          <Button type="button" size="xs" variant="soft" onClick={onOpenReview}>
            审阅导师提案
          </Button>
        ) : hunk.status === "pending" || hunk.status === "conflicted" ? (
          <div className="flex items-center gap-1.5">
            <Button
              type="button"
              variant="ghost"
              size="xs"
              disabled={busy}
              onClick={() => setCommentOpen((prev) => !prev)}
            >
              <MessageSquarePlus className="h-3 w-3" />
              <span>批注</span>
            </Button>
            <Button
              type="button"
              variant="outline"
              size="xs"
              disabled={busy}
              className="border-error/30 text-error hover:bg-error-soft"
              onClick={() => void onReject(taskId, hunk.hunk_id)}
            >
              <X className="h-3 w-3" />
              <span>拒绝</span>
            </Button>
            <Button
              type="button"
              size="xs"
              disabled={busy}
              className="bg-ok text-white hover:bg-ok/90"
              onClick={() => void onAccept(taskId, hunk.hunk_id)}
            >
              <Check className="h-3 w-3" />
              <span>{accepting ? "正在采纳…" : "采纳"}</span>
            </Button>
          </div>
        ) : null}
      </div>

      {errorMessage && (
        <div role="alert" className="border-b border-error/15 bg-error-soft px-3.5 py-2 text-sm text-error">
          {errorMessage}
        </div>
      )}
      {hunk.before_markdown ? (
        <div className="border-b border-error/15 bg-error-soft px-3.5 py-2.5 font-paper text-[14px] leading-relaxed whitespace-pre-wrap text-error">
          {hunk.before_markdown}
        </div>
      ) : (
        <div className="border-b border-line bg-surface-subtle px-3.5 py-1.5 text-[11px] text-muted">
          ［在 L{hunk.before_start_line} 处新增段落］
        </div>
      )}

      {advice ? (
        <div className="bg-accent-soft px-3.5 py-2.5 text-sm whitespace-pre-wrap text-fg">
          {hunk.after_markdown}
        </div>
      ) : hunk.after_markdown ? (
        <div className="bg-ok-soft px-3.5 py-2.5 font-paper text-[14px] leading-relaxed whitespace-pre-wrap text-ok">
          {hunk.after_markdown}
        </div>
      ) : (
        <div className="bg-surface-subtle px-3.5 py-1.5 text-[11px] text-muted">
          ［删除原段落］
        </div>
      )}

      {hunk.comments.length > 0 ? (
        <div className="space-y-1 border-t border-line bg-sidebar px-3.5 py-2 text-xs">
          {hunk.comments.map((c) => (
            <div key={c.comment_id} className="flex items-start justify-between gap-2 text-fg-soft">
              <span>{c.comment}</span>
              {c.followup_task_id ? (
                <span className="shrink-0 rounded bg-accent-soft px-1.5 py-0.5 text-[10.5px] text-accent">
                  已派发修订
                </span>
              ) : null}
            </div>
          ))}
        </div>
      ) : null}

      {commentOpen ? (
        <form
          onSubmit={(event) => void submitComment(event)}
          className="flex flex-wrap items-center gap-2 border-t border-line bg-surface-subtle px-3 py-2"
        >
          <Input
            aria-label="Diff 块级批注"
            placeholder="输入针对此修改块的批注意见…"
            value={commentText}
            onChange={(event) => setCommentText(event.target.value)}
            disabled={busy}
            className="h-7 flex-1 min-w-[180px] text-xs"
          />
          <Button
            type="submit"
            variant="outline"
            size="xs"
            disabled={busy || !commentText.trim()}
            onClick={() => setCommentAction("save_only")}
          >
            保存批注
          </Button>
          <Button
            type="submit"
            variant="primary"
            size="xs"
            disabled={busy || !commentText.trim()}
            onClick={() => setCommentAction("revise_now")}
          >
            <Sparkles className="h-3 w-3" />
            <span>立即按批注修改</span>
          </Button>
        </form>
      ) : null}
    </div>
  );
}
