import type { SlotRow } from "../api/types";
import { Badge, toneForCount, toneForFence } from "./Badge";

const progressTone = {
  ok: "accent-ok", warn: "accent-warn", error: "accent-error",
  muted: "accent-muted", accent: "accent-accent", orange: "accent-caution",
} as const;

export function SlotCard({ slot, onOpen }: { slot: SlotRow; onOpen: (slotId: string) => void }) {
  const { count, budget } = slot;
  const tone = toneForCount(count, budget);
  const percent = count !== null && budget !== null && budget > 0
    ? Math.min(100, Math.round((count / budget) * 100))
    : 0;
  const unit = slot.unit === "characters" ? "字" : slot.unit === "words" ? "词" : "";

  return (
    <a href={`/slots/${encodeURIComponent(slot.slot_id)}`}
      onClick={(event) => {
        if (event.button !== 0 || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
        event.preventDefault();
        onOpen(slot.slot_id);
      }}
      aria-label={`查看槽位 ${slot.slot_id} 详情`}
      className="flex min-w-0 flex-col rounded-lg border border-line bg-surface p-5 text-left hover:border-line-strong">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <h3 className="min-w-0 text-base font-semibold wrap-anywhere">{slot.slot_id}</h3>
        <div className="flex flex-wrap gap-1">
          <Badge tone="muted">{slot.language === "zh" ? "中文" : slot.language.toUpperCase()}</Badge>
          <Badge tone={toneForFence(slot.fence_ok)}>{slot.fence_ok ? "围栏正常" : "围栏错误"}</Badge>
        </div>
      </div>

      <p className="mt-3 line-clamp-2 font-paper text-base leading-relaxed wrap-anywhere">
        {slot.topic_sentence || slot.body?.trim() || "（空槽位正文）"}
      </p>

      <div className="mt-4 flex flex-wrap items-center gap-2 text-xs text-muted">
        <span>围栏内用量</span><Badge tone={tone}>{count ?? "—"} / {budget ?? "—"} {unit}</Badge>
      </div>
      <progress value={percent} max={100} aria-hidden="true" className={`mt-2 h-1.5 w-full ${progressTone[tone]}`} />

      {slot.citations_outside_allowed_refs.length > 0 ? (
        <p className="mt-3 text-xs leading-5 text-warn wrap-anywhere">
          正文引用差集：{slot.citations_outside_allowed_refs.join("、")}
        </p>
      ) : null}
      {slot.error ? (
        <div className="mt-3 rounded-md border border-error/40 bg-error/10 p-3 text-xs wrap-anywhere">
          <p className="font-mono font-semibold text-error">{slot.error.error_code}</p>
          <p className="mt-1">{slot.error.message}</p>
        </div>
      ) : null}

      <span className="mt-auto self-end pt-4 text-xs font-semibold text-accent">查看正文 →</span>
    </a>
  );
}

