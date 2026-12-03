import type { ReactNode } from "react";

import { cn } from "../lib/utils";
import { StatusDot, type StatusDotKind } from "./ui/status-dot";

export type Tone = "ok" | "warn" | "error" | "muted" | "accent" | "orange";

const TONE_CLASSES: Record<Tone, string> = {
  ok: "border-line bg-surface text-fg-soft",
  warn: "border-line bg-surface text-fg-soft",
  orange: "border-line bg-surface text-fg-soft",
  error: "border-error/30 bg-error/5 text-error",
  muted: "border-line bg-surface-subtle text-muted",
  accent: "border-accent/25 bg-accent-soft text-accent",
};

const TONE_DOT: Partial<Record<Tone, StatusDotKind>> = {
  ok: "verified",
  warn: "risk",
  orange: "risk",
  error: "mismatch",
  accent: "metric",
};

export function Badge({
  tone = "muted",
  showDot = false,
  className,
  children,
}: {
  tone?: Tone;
  showDot?: boolean;
  className?: string;
  children: ReactNode;
}) {
  const dotKind = TONE_DOT[tone] ?? "neutral";
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5 rounded-md border px-2 py-0.5 text-[11px] font-medium tracking-tight",
        TONE_CLASSES[tone],
        className,
      )}
    >
      {showDot ? <StatusDot kind={dotKind} /> : null}
      {children}
    </span>
  );
}

export function toneForFence(ok: boolean): Tone {
  return ok ? "ok" : "error";
}

export function toneForBaseline(status: string): Tone {
  switch (status) {
    case "match":
      return "ok";
    case "mismatch":
      return "error";
    case "missing":
      return "warn";
    default:
      return "muted";
  }
}

export function toneForDatabase(status: string): Tone {
  switch (status) {
    case "ok":
      return "ok";
    case "missing":
      return "warn";
    case "error":
      return "error";
    default:
      return "muted";
  }
}

export function toneForCount(count: number | null, budget: number | null): Tone {
  if (count === null || budget === null) {
    return "muted";
  }
  if (count > budget) {
    return "error";
  }
  if (budget > 0 && count / budget >= 0.9) {
    return "warn";
  }
  return "ok";
}

export function shortHash(value: string | null): string {
  if (!value) {
    return "—";
  }
  return `${value.slice(0, 12)}…`;
}
