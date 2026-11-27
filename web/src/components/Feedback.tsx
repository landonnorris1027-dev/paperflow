import { Badge } from "./Badge";

export function ErrorBanner({
  title,
  code,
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
      className="mt-6 rounded-md border border-error/40 bg-error/10 p-4"
    >
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone="error">{code}</Badge>
        <h2 className="text-sm font-semibold text-fg">{title}</h2>
        {onRetry ? (
          <button
            type="button"
            onClick={onRetry}
            className="ml-auto rounded-sm border border-error/40 px-3 py-1 text-xs font-semibold text-error hover:bg-error/10"
          >
            重试
          </button>
        ) : null}
      </div>
      <p className="mt-2 text-sm leading-6 text-fg/85">{message}</p>
      {hint ? <p className="mt-1 text-xs leading-5 text-muted">{hint}</p> : null}
    </div>
  );
}

export function EmptyState({
  eyebrow,
  title,
  description,
  steps,
}: {
  eyebrow: string;
  title: string;
  description: string;
  steps: string[];
}) {
  return (
    <section className="mt-8 rounded-md border border-line bg-surface p-8">
      <p className="text-[11px] font-semibold uppercase tracking-[0.18em] text-muted">
        {eyebrow}
      </p>
      <h2 className="mt-2 text-xl font-semibold text-fg">{title}</h2>
      <p className="mt-2 max-w-2xl text-sm leading-6 text-muted">{description}</p>
      <ol className="mt-6 space-y-2">
        {steps.map((step, index) => (
          <li key={step} className="flex gap-3 text-sm text-fg/90">
            <span className="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-sm border border-line bg-surface-raised font-mono text-[11px] text-muted">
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
    <ul className="mt-4 space-y-1.5 border-l-2 border-warn/60 pl-3">
      {items.map((item) => (
        <li key={item} className="text-xs leading-5 text-warn">
          {item}
        </li>
      ))}
    </ul>
  );
}
