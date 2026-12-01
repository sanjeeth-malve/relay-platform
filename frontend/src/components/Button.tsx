import type { ButtonHTMLAttributes, ReactNode } from "react";

export type ButtonVariant = "primary" | "secondary" | "ghost" | "danger";
export type ButtonSize = "sm" | "md" | "lg";

export interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: ButtonVariant;
  size?: ButtonSize;
  children: ReactNode;
}

const variantClasses: Record<ButtonVariant, string> = {
  primary:
    "bg-accent-sage text-on-accent border border-accent-sage hover:bg-accent-sage-hover hover:border-accent-sage-hover shadow-[var(--shadow-control)] font-medium",
  secondary:
    "bg-surface-elevated text-text-primary border border-border-interactive hover:bg-surface-hover hover:border-border-strong shadow-[var(--shadow-control)] font-medium",
  ghost:
    "bg-transparent text-text-secondary border border-transparent hover:bg-surface-hover hover:text-text-primary",
  danger:
    "bg-danger/10 text-danger border border-danger/35 hover:bg-danger/18",
};

const sizeClasses: Record<ButtonSize, string> = {
  sm: "h-8 px-2.5 text-xs",
  md: "h-9 px-3.5 text-[13px]",
  lg: "h-11 px-4 text-sm",
};

export function Button({
  variant = "secondary",
  size = "md",
  type = "button",
  className = "",
  children,
  ...props
}: ButtonProps) {
  return (
    <button
      type={type}
      className={`inline-flex items-center justify-center gap-1.5 rounded-[var(--radius-control)] whitespace-nowrap transition-colors motion-reduce:transition-none focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus-ring disabled:cursor-not-allowed disabled:border-border-default disabled:bg-surface-disabled disabled:text-text-disabled disabled:shadow-none ${variantClasses[variant]} ${sizeClasses[size]} ${className}`}
      {...props}
    >
      {children}
    </button>
  );
}
