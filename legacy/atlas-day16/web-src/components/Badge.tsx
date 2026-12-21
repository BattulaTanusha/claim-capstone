import type { HTMLAttributes } from "react";

export type BadgeVariant = "neutral" | "success" | "warning" | "danger" | "primary";

export interface BadgeProps extends HTMLAttributes<HTMLSpanElement> {
  variant?: BadgeVariant;
  dot?: boolean;
}

const variantClasses: Record<BadgeVariant, string> = {
  neutral: "bg-atlas-canvas text-atlas-muted",
  success: "bg-atlas-mint text-atlas-green",
  warning: "bg-atlas-amber text-atlas-orange",
  danger: "bg-atlas-rose text-atlas-red",
  primary: "bg-atlas-primary-soft text-atlas-primary",
};

const dotClasses: Record<BadgeVariant, string> = {
  neutral: "bg-atlas-muted",
  success: "bg-atlas-green",
  warning: "bg-atlas-orange",
  danger: "bg-atlas-red",
  primary: "bg-atlas-primary",
};

export function Badge({
  variant = "neutral",
  dot = false,
  className = "",
  children,
  ...props
}: BadgeProps) {
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[11px] font-semibold leading-none ${variantClasses[variant]} ${className}`}
      {...props}
    >
      {dot && (
        <span
          aria-hidden="true"
          className={`h-1.5 w-1.5 rounded-full ${dotClasses[variant]}`}
        />
      )}
      {children}
    </span>
  );
}
