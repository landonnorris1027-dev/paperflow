import { cn } from "../../lib/utils";

export type StatusDotKind = "verified" | "metric" | "risk" | "mismatch" | "neutral";

const DOT_CLASSES: Record<StatusDotKind, string> = {
  verified: "bg-ok",
  metric: "bg-metric",
  risk: "bg-warn",
  mismatch: "bg-error",
  neutral: "bg-line-strong",
};

export function StatusDot({
  kind = "neutral",
  label,
  className,
}: {
  kind?: StatusDotKind;
  label?: string;
  className?: string;
}) {
  return (
    <span
      aria-label={label}
      title={label}
      className={cn("inline-block h-1.5 w-1.5 shrink-0 rounded-full", DOT_CLASSES[kind], className)}
    />
  );
}
