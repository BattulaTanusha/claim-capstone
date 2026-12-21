import type { HTMLAttributes, ReactNode } from "react";

export interface CardProps extends HTMLAttributes<HTMLElement> {
  title?: string;
  description?: string;
  action?: ReactNode;
  children: ReactNode;
}

export function Card({
  title,
  description,
  action,
  children,
  className = "",
  ...props
}: CardProps) {
  return (
    <article
      className={`rounded-2xl border border-atlas-line bg-atlas-surface shadow-card ${className}`}
      {...props}
    >
      {(title || description || action) && (
        <header className="flex items-start justify-between gap-4 px-5 pt-5">
          <div className="min-w-0">
            {title && (
              <h2 className="text-sm font-bold text-atlas-ink">{title}</h2>
            )}
            {description && (
              <p className="mt-1 text-xs leading-5 text-atlas-muted">
                {description}
              </p>
            )}
          </div>
          {action}
        </header>
      )}
      <div className={title || description || action ? "p-5 pt-4" : "p-5"}>
        {children}
      </div>
    </article>
  );
}
