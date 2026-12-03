import { cn } from "../../lib/utils";

export interface TabOption<T extends string> {
  id: T;
  label: string;
  badge?: string | number | null;
}

export function SegmentedTabs<T extends string>({
  tabs,
  value,
  onChange,
  ariaLabel,
  compact = false,
  className,
}: {
  tabs: readonly TabOption<T>[];
  value: T;
  onChange: (next: T) => void;
  ariaLabel: string;
  compact?: boolean;
  className?: string;
}) {
  return (
    <div
      role="tablist"
      aria-label={ariaLabel}
      className={cn(
        "inline-flex items-center gap-0.5 rounded-[7px] border border-line bg-surface-raised p-0.5",
        className,
      )}
    >
      {tabs.map((tab, index) => {
        const active = tab.id === value;
        return (
          <button
            key={tab.id}
            type="button"
            role="tab"
            aria-selected={active}
            tabIndex={active ? 0 : -1}
            onClick={() => onChange(tab.id)}
            onKeyDown={(event) => {
              const offsets = { ArrowLeft: -1, ArrowRight: 1 };
              const direction = offsets[event.key as keyof typeof offsets];
              const next = event.key === "Home" ? 0
                : event.key === "End" ? tabs.length - 1
                : direction ? (index + direction + tabs.length) % tabs.length : null;
              if (next === null) return;
              event.preventDefault();
              event.currentTarget.parentElement?.querySelectorAll("button")[next]?.focus();
              onChange(tabs[next].id);
            }}
            className={cn(
              "inline-flex cursor-pointer items-center gap-[5px] rounded-[5px] font-medium whitespace-nowrap transition-all",
              compact ? "px-2.5 py-1 text-xs" : "px-3 py-1 text-xs",
              active
                ? "bg-surface text-fg shadow-[0_1px_2px_rgba(15,23,42,0.06)]"
                : "text-muted hover:text-fg",
            )}
          >
            <span>{tab.label}</span>
            {tab.badge !== undefined && tab.badge !== null && tab.badge !== 0 ? (
              <span className="rounded-full bg-accent-soft px-[5px] text-[11px] font-semibold text-accent">
                {tab.badge}
              </span>
            ) : null}
          </button>
        );
      })}
    </div>
  );
}
