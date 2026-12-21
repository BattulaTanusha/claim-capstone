import { useState, type FormEvent } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { useAuth } from "../auth/AuthContext";
import { RoutePage } from "./RoutePage";

function returnPath(state: unknown): string {
  if (
    typeof state === "object" &&
    state !== null &&
    "from" in state &&
    typeof state.from === "object" &&
    state.from !== null &&
    "pathname" in state.from &&
    typeof state.from.pathname === "string" &&
    state.from.pathname.startsWith("/") &&
    !state.from.pathname.startsWith("//")
  ) {
    return state.from.pathname;
  }
  return "/chat";
}

export default function LoginPage() {
  const [draft, setDraft] = useState("");
  const [error, setError] = useState("");
  const { signIn } = useAuth();
  const location = useLocation();
  const navigate = useNavigate();

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const token = draft.trim().replace(/^Bearer\s+/i, "");
    if (!token) {
      setError("Enter your bearer token to continue.");
      return;
    }

    signIn(token);
    navigate(returnPath(location.state), { replace: true });
  }

  return (
    <RoutePage
      description="Use your team-issued bearer token to open protected Atlas chat."
      title="Sign in to Atlas"
    >
      <form
        className="max-w-lg space-y-4 rounded-2xl border border-atlas-line bg-white p-6 shadow-sm"
        onSubmit={handleSubmit}
      >
        <div>
          <label
            className="mb-2 block text-sm font-semibold"
            htmlFor="access-token"
          >
            Bearer token
          </label>
          <input
            autoComplete="off"
            className="w-full rounded-xl border border-atlas-line px-3 py-2.5 text-sm outline-none focus-visible:ring-2 focus-visible:ring-atlas-primary"
            id="access-token"
            onChange={(event) => {
              setDraft(event.target.value);
              setError("");
            }}
            type="password"
            value={draft}
          />
        </div>
        {error && (
          <p className="text-sm text-atlas-red" role="alert">
            {error}
          </p>
        )}
        <p className="text-xs leading-5 text-atlas-muted">
          The token stays in memory for this tab and is sent only in the
          Authorization header.
        </p>
        <button
          className="rounded-xl bg-atlas-primary px-4 py-2.5 text-sm font-semibold text-white hover:bg-atlas-primary-hover focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-atlas-primary"
          type="submit"
        >
          Continue to chat
        </button>
      </form>
    </RoutePage>
  );
}
