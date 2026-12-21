import { Icon } from "./Icon";

export type ToastVariant = "success" | "error" | "info";

export interface ToastProps {
  message: string;
  variant?: ToastVariant;
  onDismiss?: () => void;
}

const variantClasses: Record<ToastVariant, string> = {
  success: "border-atlas-green/20 bg-white text-atlas-green",
  error: "border-atlas-red/20 bg-white text-atlas-red",
  info: "border-atlas-primary/20 bg-white text-atlas-primary",
};

export function Toast({
  message,
  variant = "info",
  onDismiss,
}: ToastProps) {
  return (
    <div
      className={`flex items-center gap-3 rounded-xl border px-4 py-3 shadow-float ${variantClasses[variant]}`}
      role={variant === "error" ? "alert" : "status"}
    >
      <span className="text-sm font-semibold text-atlas-ink">{message}</span>
      {onDismiss && (
        <button
          aria-label="Dismiss notification"
          className="ml-auto rounded-md p-1 text-atlas-muted transition hover:bg-atlas-canvas hover:text-atlas-ink"
          onClick={onDismiss}
          type="button"
        >
          <Icon name="close" size={16} />
        </button>
      )}
    </div>
  );
}
