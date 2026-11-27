import type { ReactNode } from "react";

export type Tone = "ok" | "warn" | "error" | "muted" | "accent" | "orange";

const TONE_CLASSES: Record<Tone, string> = {
  ok: "border-ok/40 bg-ok/10 text-ok",
  warn: "border-warn/40 bg-warn/10 text-warn",
  orange: "border-caution/40 bg-caution/10 text-caution",
  error: "border-error/40 bg-error/10 text-error",
  muted: "border-line bg-surface-raised text-muted",
  accent: "border-accent/40 bg-accent/10 text-accent",
};

export function Badge({
  tone = "muted",
  children,
}: {
  tone?: Tone;
  children: ReactNode;
}) {
  return (
    <span
      className={`inline-flex items-center gap-1 rounded-sm border px-2 py-0.5 text-[11px] font-semibold tracking-wide ${TONE_CLASSES[tone]}`}
    >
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
