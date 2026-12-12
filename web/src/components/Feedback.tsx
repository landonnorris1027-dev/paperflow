import type { ReactNode } from "react";
import { AlertCircle } from "lucide-react";

import { sanitizeWriterMessage } from "../lib/uiText";
import { Button } from "./ui/button";

export function ErrorBanner({
  title,
  message,
  hint,
  onRetry,
}: {
  title: string;
  code: string;
  message: string;
  hint?: string;
  onRetry?: () => void;
}) {
  return (
    <div
      role="alert"
      className="rounded-md border border-error/30 bg-error/5 p-3.5 text-sm"
    >
      <div className="flex flex-wrap items-center gap-2">
        <AlertCircle className="h-4 w-4 shrink-0 text-error" />
        <h2 className="text-sm font-semibold text-fg">{title}</h2>
        {onRetry ? (
          <Button
            variant="outline"
            size="xs"
            onClick={onRetry}
            className="ml-auto"
          >
            重试
          </Button>
        ) : null}
      </div>
      <p className="mt-1.5 text-sm leading-6 text-fg-soft">{sanitizeWriterMessage(message)}</p>
      {hint ? <p className="mt-1 text-xs leading-5 text-muted">{sanitizeWriterMessage(hint)}</p> : null}
    </div>
  );
}

export function EmptyState({
  eyebrow,
  title,
  description,
  steps,
  action,
}: {
  eyebrow: string;
  title: string;
  description: string;
  steps: string[];
  action?: ReactNode;
}) {
  return (
    <section className="mx-auto max-w-xl rounded-lg border border-line bg-surface p-8 paper-sheet">
      <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-muted">
        {eyebrow}
      </p>
      <h2 className="mt-2 text-lg font-semibold text-fg">{title}</h2>
      <p className="mt-2 text-sm leading-6 text-muted">{description}</p>
      {action ? <div className="mt-4 flex flex-wrap gap-2">{action}</div> : null}
      <ol className="mt-5 space-y-2">
        {steps.map((step, index) => (
          <li key={step} className="flex items-start gap-2.5 text-sm text-fg-soft">
            <span className="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-md border border-line bg-surface-subtle font-mono text-[11px] text-muted">
              {index + 1}
            </span>
            <span className="font-mono text-[13px] leading-6">{step}</span>
          </li>
        ))}
      </ol>
    </section>
  );
}

export function Warnings({ items }: { items: string[] }) {
  if (items.length === 0) {
    return null;
  }
  return (
    <ul className="space-y-1.5 rounded-md border border-line bg-surface px-3.5 py-2.5">
      {items.map((item) => (
        <li key={item} className="flex items-center gap-2 text-xs leading-5 text-fg-soft">
          <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-warn" />
          <span>{item}</span>
        </li>
      ))}
    </ul>
  );
}
