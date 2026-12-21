import { useEffect, useRef, type ReactNode } from "react";
import { Link, useLocation } from "react-router-dom";
import { useAuth } from "../auth/AuthContext";

export function RoutePage({
  title,
  description,
  children,
}: {
  title: string;
  description?: string;
  children: ReactNode;
}) {
  const headingRef = useRef<HTMLHeadingElement>(null);
  const location = useLocation();
  const { token, signOut } = useAuth();

  useEffect(() => {
    headingRef.current?.focus();
  }, [location.key]);

  return (
    <div className="min-h-screen bg-atlas-canvas text-atlas-ink">
      <a
        className="sr-only z-50 rounded-lg bg-white p-3 text-atlas-primary focus:not-sr-only focus:fixed focus:left-4 focus:top-4"
        href="#main-content"
      >
        Skip to content
      </a>
      <header className="border-b border-atlas-line bg-white">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-4 px-5 py-4 sm:px-8">
          <Link
            aria-label="Atlas Copilot home"
            className="text-lg font-bold tracking-tight"
            to="/"
          >
            atlas<span className="text-atlas-primary">.</span>
          </Link>
          <nav aria-label="Main navigation" className="flex items-center gap-4">
            <Link className="text-sm font-medium text-atlas-muted hover:text-atlas-ink" to="/">
              Overview
            </Link>
            <Link className="text-sm font-medium text-atlas-muted hover:text-atlas-ink" to="/documents">
              Documents
            </Link>
            <Link className="text-sm font-medium text-atlas-muted hover:text-atlas-ink" to="/chat">
              Chat
            </Link>
            {token ? (
              <button
                className="rounded-lg border border-atlas-line px-3 py-2 text-sm font-semibold text-atlas-ink hover:bg-atlas-canvas"
                onClick={signOut}
                type="button"
              >
                Sign out
              </button>
            ) : (
              <Link
                className="rounded-lg border border-atlas-line px-3 py-2 text-sm font-semibold text-atlas-ink hover:bg-atlas-canvas"
                to="/login"
              >
                Sign in
              </Link>
            )}
          </nav>
        </div>
      </header>
      <main className="mx-auto max-w-6xl px-5 py-8 sm:px-8 sm:py-10" id="main-content">
        <h1
          className="text-2xl font-bold tracking-tight sm:text-3xl"
          ref={headingRef}
          tabIndex={-1}
        >
          {title}
        </h1>
        {description && <p className="mt-2 text-sm text-atlas-muted">{description}</p>}
        <div className="mt-6">{children}</div>
      </main>
    </div>
  );
}
