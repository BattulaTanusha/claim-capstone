import type { ButtonHTMLAttributes } from "react";

export type ButtonVariant = "primary" | "secondary" | "ghost";
export type ButtonSize = "sm" | "md";

export interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: ButtonVariant;
  size?: ButtonSize;
}

const variantClasses: Record<ButtonVariant, string> = {
  primary:
    "bg-atlas-primary text-white shadow-sm hover:bg-atlas-primary-hover focus-visible:ring-atlas-primary",
  secondary:
    "border border-atlas-line bg-white text-atlas-ink hover:bg-atlas-canvas focus-visible:ring-atlas-primary",
  ghost:
    "bg-transparent text-atlas-muted hover:bg-atlas-canvas hover:text-atlas-ink focus-visible:ring-atlas-primary",
};

const sizeClasses: Record<ButtonSize, string> = {
  sm: "min-h-9 gap-2 rounded-lg px-3 text-xs",
  md: "min-h-11 gap-2.5 rounded-xl px-4 text-sm",
};

export function Button({
  variant = "primary",
  size = "md",
  className = "",
  type = "button",
  ...props
}: ButtonProps) {
  return (
    <button
      className={`inline-flex items-center justify-center font-semibold transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-offset-2 disabled:pointer-events-none disabled:opacity-50 ${variantClasses[variant]} ${sizeClasses[size]} ${className}`}
      type={type}
      {...props}
    />
  );
}
