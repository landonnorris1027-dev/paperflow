import { useEffect, useRef, useState, type ReactNode } from "react";
import { cn } from "../../../lib/utils";

export function ComposerMenu({ label, trigger, children, top, disabled, onOpen }: {
  label: string;
  trigger: ReactNode;
  children: (close: () => void) => ReactNode;
  top?: boolean;
  disabled?: boolean;
  onOpen?: () => void;
}) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (!open) return;
    function dismiss(e: Event) {
      if (!root.current?.contains(e.target as Node)) setOpen(false);
    }
    document.addEventListener("pointerdown", dismiss);
    document.addEventListener("focusin", dismiss);
    return () => {
      document.removeEventListener("pointerdown", dismiss);
      document.removeEventListener("focusin", dismiss);
    };
  }, [open]);
  function close() {
    setOpen(false);
    button.current?.focus();
  }
  return (
    <div ref={root} className={top ? "" : "relative shrink-0"} onKeyDown={e => {
      if (open && e.key === "Escape") {
        e.stopPropagation();
        close();
      }
    }}>
      <button type="button" ref={button} aria-label={label} title={label} aria-expanded={open}
        className="flex h-7 min-w-7 cursor-pointer items-center justify-center gap-0.5 rounded-md text-xs hover:bg-surface-raised aria-expanded:text-accent"
        disabled={disabled} onClick={() => {
          if (!open) onOpen?.();
          setOpen(!open);
        }}>{trigger}</button>
      {open && <div role="group" aria-label={label} className={cn(
        "absolute z-40 grid max-h-72 w-56 gap-1 overflow-auto rounded-lg border border-line bg-surface p-2 text-xs text-fg shadow-lg [&>button]:flex [&>button]:items-center [&>button]:gap-2 [&>button]:rounded [&>button]:p-2 [&>button]:text-left [&>button:hover]:bg-surface-raised [&>button[aria-pressed=true]]:text-accent",
        top ? "right-2 top-11" : "bottom-full left-0 mb-2",
      )}>{children(close)}</div>}
    </div>
  );
}
