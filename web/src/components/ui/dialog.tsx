import { useEffect, useId, useRef } from "react";
import type { ReactNode } from "react";
import { X } from "lucide-react";

import { cn } from "../../lib/utils";
import { Button } from "./button";

export function ModalDialog({
  open,
  onClose,
  title,
  description,
  children,
  maxWidthClass = "max-w-2xl",
}: {
  open: boolean;
  onClose: () => void;
  title: string;
  description?: string;
  children: ReactNode;
  maxWidthClass?: string;
}) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  const descriptionId = useId();

  useEffect(() => {
    const dialog = dialogRef.current;
    if (open && dialog && !dialog.open) dialog.showModal();
    if (!open && dialog?.open) dialog.close();
  }, [open]);

  return (
    <dialog
      ref={dialogRef}
      aria-labelledby={titleId}
      onKeyDown={(event) => {
        if (event.key !== "Tab" || event.defaultPrevented) return;
        const controls = Array.from(event.currentTarget.querySelectorAll<HTMLElement>(
          'button, input, textarea, select, a[href], summary, [tabindex]',
        )).filter((el) => el.tabIndex >= 0 && !el.matches(":disabled") && el.getClientRects().length);
        const first = controls[0];
        const last = controls.at(-1);
        if (!first || !last) return;
        if (event.target === event.currentTarget ||
            event.target === (event.shiftKey ? first : last)) {
          event.preventDefault();
          (event.shiftKey ? last : first).focus();
        }
      }}
      aria-describedby={description ? descriptionId : undefined}
      onClose={(event) => {
        if (!event.currentTarget.open && open) onClose();
      }}
      {...{ closedby: "any" }}
      className={cn(
        "fixed inset-0 m-auto max-h-[88dvh] w-[calc(100%-2rem)] overflow-hidden rounded-lg border border-line bg-surface text-fg shadow-lg open:flex open:flex-col",
        maxWidthClass,
      )}
    >
      {open ? <>
        <header className="flex shrink-0 items-start justify-between gap-4 border-b border-line px-5 py-3.5">
          <div className="min-w-0">
            <h1 id={titleId} className="text-sm font-semibold text-fg">{title}</h1>
            {description ? <p id={descriptionId} className="mt-0.5 text-xs text-muted">{description}</p> : null}
          </div>
          <Button
            variant="ghost"
            size="icon"
            aria-label={`关闭${title}`}
            onClick={onClose}
          >
            <X className="h-4 w-4" />
          </Button>
        </header>
        <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">{children}</div>
      </> : null}
    </dialog>
  );
}
