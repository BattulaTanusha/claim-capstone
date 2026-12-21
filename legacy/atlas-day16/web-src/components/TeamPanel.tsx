import { useEffect, useRef, useState, type FormEvent } from "react";
import { ApiError } from "../api/client";
import {
  getPendingTeamApproval,
  getTeamStatus,
  streamTeam,
  type TeamApprovalPayload,
  type TeamNote,
  type TeamResumeRequest,
  type TeamStatusResponse,
  type TeamStreamEvent,
  type TeamWorkflowStatus,
} from "../api/sse";
import { useAuth } from "../auth/AuthContext";
import { Button } from "./Button";
import { ApprovalCard } from "./ApprovalCard";

type PanelStatus =
  | "idle"
  | "starting"
  | "running"
  | "recovering"
  | "unconfirmed"
  | TeamWorkflowStatus;

const THREAD_STORAGE_KEY = "atlas-team-thread-id";

function storedThreadId(): string | null {
  const value = window.sessionStorage.getItem(THREAD_STORAGE_KEY);
  return value && /^[A-Za-z0-9_-]{1,64}$/.test(value) ? value : null;
}

function newThreadId(): string {
  return crypto.randomUUID().replaceAll("-", "");
}

function statusLabel(status: PanelStatus): string {
  const labels: Record<PanelStatus, string> = {
    idle: "Ready",
    starting: "Starting team",
    running: "Team working",
    recovering: "Checking workflow status",
    unconfirmed: "Status unconfirmed",
    awaiting_approval: "Awaiting approval",
    completed: "Completed",
    rejected: "Rejected",
    failed: "Failed",
    interrupted: "Interrupted",
  };
  return labels[status];
}

function approvalStatus(status: PanelStatus): TeamWorkflowStatus {
  switch (status) {
    case "running":
    case "awaiting_approval":
    case "completed":
    case "rejected":
    case "failed":
    case "interrupted":
      return status;
    default:
      return "interrupted";
  }
}

function delay(milliseconds: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const timer = window.setTimeout(() => {
      signal.removeEventListener("abort", cancel);
      resolve();
    }, milliseconds);
    function cancel() {
      window.clearTimeout(timer);
      reject(new DOMException("The request was cancelled.", "AbortError"));
    }
    if (signal.aborted) {
      cancel();
    } else {
      signal.addEventListener("abort", cancel, { once: true });
    }
  });
}

export interface TeamPanelProps {
  onRunningChange?: (running: boolean) => void;
}

export function TeamPanel({ onRunningChange }: TeamPanelProps) {
  const { signOut } = useAuth();
  const [goal, setGoal] = useState("");
  const [threadId, setThreadId] = useState<string | null>(storedThreadId);
  const [status, setStatus] = useState<PanelStatus>(
    () => (storedThreadId() ? "recovering" : "idle"),
  );
  const [notes, setNotes] = useState<TeamNote[]>([]);
  const [approval, setApproval] = useState<TeamApprovalPayload | null>(null);
  const [answer, setAnswer] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [formError, setFormError] = useState("");
  const [lastNode, setLastNode] = useState("");
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  const controller = useRef<AbortController | null>(null);

  const isRunning = busy || status === "starting" || status === "running" || status === "recovering";

  useEffect(() => {
    onRunningChange?.(isRunning);
  }, [isRunning, onRunningChange]);

  useEffect(() => {
    const initialThread = storedThreadId();
    if (!initialThread) return;
    const active = new AbortController();
    controller.current = active;
    void recoverStatus(initialThread, active.signal);
    return () => {
      active.abort();
      if (controller.current === active) controller.current = null;
    };
    // Recovery is intentionally performed once on mount for the retained thread.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => () => controller.current?.abort(), []);

  function applyStatus(snapshot: TeamStatusResponse) {
    setStatus(snapshot.status);
    setNotes(snapshot.notes ?? []);
    setAnswer(snapshot.answer ?? "");
    setLastNode("");
    setError(null);
    if (snapshot.status !== "awaiting_approval") {
      setApproval((current) =>
        snapshot.status === "completed" || snapshot.status === "rejected"
          ? current
          : null,
      );
    }
  }

  async function loadPending(id: string) {
    try {
      const payload = await getPendingTeamApproval(id);
      setApproval(payload);
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 409) {
        const latest = await getTeamStatus(id);
        if (latest.status !== "awaiting_approval") {
          applyStatus(latest);
          setError("This approval was handled in another tab. The latest status is shown.");
          return;
        }
      }
      throw caught;
    }
  }

  async function recoverStatus(id: string, signal?: AbortSignal) {
    setStatus("recovering");
    try {
      let snapshot = await getTeamStatus(id, signal);
      for (let attempt = 0; snapshot.status === "running" && attempt < 8; attempt += 1) {
        await delay(350, signal ?? new AbortController().signal);
        snapshot = await getTeamStatus(id, signal);
      }
      applyStatus(snapshot);
      if (snapshot.status === "running") {
        setError("The workflow is still running. Check status again to refresh progress.");
      } else if (snapshot.status === "interrupted") {
        setError("The workflow stopped before completion. Its saved progress is shown below.");
      }
      if (snapshot.status === "awaiting_approval") {
        await loadPending(id);
      }
    } catch (caught) {
      if (signal?.aborted) return;
      if (caught instanceof ApiError && caught.status === 401) {
        signOut();
        setError("Your session expired. Sign in again to continue.");
        setStatus("unconfirmed");
        return;
      }
      setStatus("unconfirmed");
      setError(
        caught instanceof ApiError && caught.status === 404
          ? "This workflow is not available for the current account."
          : "The connection was lost and the latest workflow status could not be confirmed. Try checking again.",
      );
    }
  }

  function handleEvent(event: TeamStreamEvent) {
    if (event.event === "thread") {
      setThreadId(event.data.thread_id);
    } else if (event.event === "node") {
      setLastNode(event.data.node);
    } else if (event.event === "note") {
      setNotes((current) => [...current, event.data]);
    } else if (event.event === "interrupt") {
      setThreadId(event.data.thread_id);
      setApproval(event.data.payload);
      setStatus("awaiting_approval");
      setLastNode("");
    } else if (event.event === "stop") {
      setAnswer(event.data.answer);
      setStatus(
        event.data.status === "rejected"
          ? "rejected"
          : event.data.status === "written"
            ? "completed"
            : event.data.reason === "llm_error" || event.data.reason === "draft_missing"
              ? "failed"
              : "completed",
      );
      setLastNode("");
    }
  }

  async function executeStream(
    request:
      | { goal: string; thread_id: string }
      | TeamResumeRequest,
  ) {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    setError(null);
    setStatus("running");
    const active = new AbortController();
    controller.current = active;
    try {
      await streamTeam(request, active.signal, handleEvent);
    } catch (caught) {
      if (active.signal.aborted) return;
      if (caught instanceof ApiError && caught.status === 401) {
        signOut();
        setStatus("unconfirmed");
        setError("Your session expired. Sign in again to continue.");
      } else if (caught instanceof ApiError && caught.status === 422) {
        setStatus(approval ? "awaiting_approval" : "idle");
        setError(caught.message);
      } else if (
        caught instanceof ApiError &&
        (caught.status === 409 || caught.kind === "network" || caught.kind === "timeout")
      ) {
        const duplicateOrRace = caught.status === 409;
        setError(
          duplicateOrRace
            ? "This workflow may have been handled elsewhere. Checking its status…"
            : "The event stream disconnected. Checking the saved workflow status…",
        );
        await recoverStatus(request.thread_id);
        if (duplicateOrRace) {
          setError("The approval was handled elsewhere or is already being submitted. The latest status is shown.");
        }
      } else {
        setError(
          caught instanceof Error
            ? caught.message
            : "The workflow could not be completed.",
        );
        await recoverStatus(request.thread_id);
      }
    } finally {
      if (controller.current === active) controller.current = null;
      busyRef.current = false;
      setBusy(false);
    }
  }

  async function startWorkflow(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const trimmed = goal.trim();
    if (trimmed.length < 3 || trimmed.length > 500) {
      setFormError("Enter a goal between 3 and 500 characters.");
      return;
    }
    setFormError("");
    const id = newThreadId();
    window.sessionStorage.setItem(THREAD_STORAGE_KEY, id);
    setThreadId(id);
    setNotes([]);
    setApproval(null);
    setAnswer("");
    setLastNode("");
    setStatus("starting");
    await executeStream({ goal: trimmed, thread_id: id });
  }

  async function submitDecision(
    decision: TeamResumeRequest["decision"],
    value?: string,
  ) {
    if (!threadId || busyRef.current) return;
    const request: TeamResumeRequest = {
      thread_id: threadId,
      decision,
      ...(decision === "edit_and_approve" && value !== undefined
        ? { draft: value }
        : {}),
      ...(decision === "reject" && value !== undefined
        ? { reason: value }
        : {}),
    };
    await executeStream(request);
  }

  function checkStatus() {
    if (!threadId || busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    const active = new AbortController();
    controller.current?.abort();
    controller.current = active;
    void recoverStatus(threadId, active.signal).finally(() => {
      if (controller.current === active) controller.current = null;
      busyRef.current = false;
      setBusy(false);
    });
  }

  const displayProgress = status === "running" || status === "recovering";

  return (
    <div aria-label="Team workflow" className="space-y-5" role="region">
      <header>
        <p className="text-xs font-semibold uppercase tracking-wide text-atlas-primary">
          Supervisor-led support
        </p>
        <h2 className="mt-1 text-lg font-semibold text-atlas-ink">
          Atlas team
        </h2>
        <p className="mt-1 text-sm text-atlas-muted">
          Researcher, Resolver and Writer collaborate; a human approves every ticket note.
        </p>
      </header>

      <form className="space-y-2" onSubmit={(event) => void startWorkflow(event)}>
        <label className="block text-sm font-medium text-atlas-ink" htmlFor="team-goal">
          What should the team investigate?
        </label>
        <textarea
          aria-describedby={formError ? "team-goal-error" : undefined}
          aria-invalid={Boolean(formError)}
          className="min-h-24 w-full resize-y rounded-xl border border-atlas-line bg-white p-3 text-sm text-atlas-ink outline-none focus:border-atlas-primary/50 focus:ring-2 focus:ring-atlas-primary/10"
          disabled={isRunning}
          id="team-goal"
          maxLength={500}
          onChange={(event) => setGoal(event.target.value)}
          placeholder="For example: investigate ticket T-1042 and prepare a customer response."
          value={goal}
        />
        {formError && (
          <p className="text-xs text-atlas-red" id="team-goal-error" role="alert">
            {formError}
          </p>
        )}
        <div className="flex flex-wrap items-center justify-between gap-3">
          <p className="text-xs text-atlas-muted" role="status">
            {statusLabel(status)}
            {lastNode ? ` · ${lastNode}` : ""}
          </p>
          <Button
            disabled={isRunning || !goal.trim()}
            type="submit"
          >
            {status === "starting" || status === "running"
              ? "Team working…"
              : "Start team workflow"}
          </Button>
        </div>
      </form>

      {(displayProgress || notes.length > 0) && (
        <section
          aria-label="Team progress"
          aria-live="polite"
          className="space-y-3 rounded-xl border border-atlas-line bg-white p-4"
        >
          <div className="flex items-center justify-between gap-3">
            <h3 className="text-sm font-semibold text-atlas-ink">Workflow progress</h3>
            {threadId && (
              <span className="text-[11px] text-atlas-muted">
                {notes.length} finding{notes.length === 1 ? "" : "s"}
              </span>
            )}
          </div>
          {notes.length > 0 ? (
            <ol className="space-y-2">
              {notes.map((note, index) => (
                <li
                  className="rounded-lg bg-atlas-canvas px-3 py-2"
                  key={`${note.by}-${index}`}
                >
                  <span className="text-[11px] font-semibold capitalize text-atlas-primary">
                    {note.by}
                  </span>
                  <p className="mt-1 whitespace-pre-wrap text-xs leading-5 text-atlas-muted">
                    {note.text}
                  </p>
                </li>
              ))}
            </ol>
          ) : (
            <p className="text-xs text-atlas-muted">
              {displayProgress ? "The specialists are gathering information…" : "No specialist findings are available."}
            </p>
          )}
        </section>
      )}

      {approval && (
        <ApprovalCard
          approval={approval}
          onApprove={() => void submitDecision("approve")}
          onEditApprove={(draft) => void submitDecision("edit_and_approve", draft)}
          onReject={(reason) => void submitDecision("reject", reason)}
          status={approvalStatus(status)}
          submitting={busy}
        />
      )}

      {answer && (
        <section
          aria-label="Workflow result"
          className={`space-y-2 rounded-xl border p-4 ${
            status === "failed" || status === "rejected"
              ? "border-atlas-line bg-atlas-canvas"
              : "border-atlas-primary/20 bg-atlas-primary-soft/30"
          }`}
        >
          <h3 className="text-sm font-semibold text-atlas-ink">
            {status === "rejected" ? "Request rejected" : "Workflow result"}
          </h3>
          <p className="whitespace-pre-wrap text-sm leading-6 text-atlas-muted">
            {answer}
          </p>
        </section>
      )}

      {error && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg bg-atlas-rose px-3 py-2 text-xs text-atlas-red" role="alert">
          <p>{error}</p>
          {threadId && !busy && (
            <Button
              disabled={busy}
              onClick={checkStatus}
              size="sm"
              type="button"
              variant="secondary"
            >
              Check status
            </Button>
          )}
        </div>
      )}

      {threadId && (
        <p className="text-[10px] text-atlas-muted">
          Workflow reference: <code>{threadId}</code>
        </p>
      )}
    </div>
  );
}
