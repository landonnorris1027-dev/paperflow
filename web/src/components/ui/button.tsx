import { cva, type VariantProps } from "class-variance-authority";
import type { ButtonHTMLAttributes } from "react";

import { cn } from "../../lib/utils";

export const buttonVariants = cva(
  "inline-flex items-center justify-center gap-1.5 rounded-md font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent disabled:pointer-events-none disabled:opacity-50 cursor-pointer",
  {
    variants: {
      variant: {
        primary: "border border-accent bg-accent text-white hover:border-accent-hover hover:bg-accent-hover",
        outline: "border border-line-strong bg-surface text-fg hover:bg-surface-raised",
        secondary: "border border-line bg-surface-subtle text-fg hover:bg-surface-raised",
        ghost: "border border-transparent bg-transparent text-fg-soft hover:bg-surface-raised hover:text-fg",
        soft: "border border-accent/20 bg-accent-soft text-accent hover:bg-accent/15",
        accept: "border border-ok bg-ok text-white hover:opacity-90",
        reject: "border border-error/40 bg-surface text-error hover:bg-error/10",
      },
      size: {
        xs: "h-7 px-2 text-xs",
        sm: "h-8 px-2.5 text-xs",
        md: "h-9 px-3.5 text-sm",
        icon: "h-7 w-7 p-0",
      },
    },
    defaultVariants: {
      variant: "outline",
      size: "md",
    },
  },
);

export interface ButtonProps
  extends ButtonHTMLAttributes<HTMLButtonElement>,
    VariantProps<typeof buttonVariants> {}

export function Button({
  className,
  variant,
  size,
  type = "button",
  ...props
}: ButtonProps) {
  return (
    <button
      type={type}
      className={cn(buttonVariants({ variant, size }), className)}
      {...props}
    />
  );
}
