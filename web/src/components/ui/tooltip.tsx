import type { ReactNode } from "react";

import { cn } from "../../lib/utils";

/**
 * Pure Tailwind static-positioned tooltip (no runtime inline styles; CSP-safe).
 */
export function Tooltip({
  label,
  side = "bottom",
  children,
  className,
}: {
  label: string;
  side?: "top" | "bottom";
  children: ReactNode;
  className?: string;
}) {
  return (
    <span className={cn("group relative inline-flex items-center", className)}>
      {children}
      <span
        role="tooltip"
        className={cn(
          "pointer-events-none absolute left-1/2 z-40 hidden -translate-x-1/2 whitespace-nowrap rounded-md border border-line bg-surface px-2 py-1 text-[11px] font-medium text-fg shadow-sm group-hover:block group-focus-within:block",
          side === "top" ? "bottom-full mb-1.5" : "top-full mt-1.5",
        )}
      >
        {label}
      </span>
    </span>
  );
}
