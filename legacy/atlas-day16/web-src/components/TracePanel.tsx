import { useEffect, useRef, useState, type FormEvent } from "react";
import { ApiError } from "../api/client";
import { cancelAgent, streamAgent, type AgentTraceEvent, type AgentStreamRequest } from "../api/sse";
import { Button } from "./Button";

type ToolStep = {
  n: number;
  tool: string;
  args: unknown;
  ok: boolean;
  observation: string;
  ms: number;
  tokens: number;
};

type ExecutionStatus =
  | "idle"
  | "running"
  | "stopping"
  | "disconnected"
  | "resumable"
  | "completed"
  | "failed"
  | "cancelled";

function newThreadId(): string {
  return crypto.randomUUID().replaceAll("-", "");
}

export function TracePanel({ onRunningChange }: { onRunningChange?: (running: boolean) => void }) {
  const [goal, setGoal] = useState("");
  const [steps, setSteps] = useState<ToolStep[]>([]);
  const [thought, setThought] = useState("");
  const [answer, setAnswer] = useState("");
  const [stop, setStop] = useState<{ reason: string; steps: number; tokens: number | null } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [threadId, setThreadId] = useState<string | null>(null);
  const [threadResumed, setThreadResumed] = useState<boolean | null>(null);
  const [status, setStatus] = useState<ExecutionStatus>("idle");
  const [activeNode, setActiveNode] = useState<string | null>(null);
  const controller = useRef<AbortController | null>(null);
  const executionActive = useRef(false);
  const renderedSteps = useRef(new Set<string>());
  const running = status === "running" || status === "stopping";

  useEffect(() => () => controller.current?.abort(), []);
  useEffect(() => onRunningChange?.(running), [onRunningChange, running]);

  async function execute(request: AgentStreamRequest, resume: boolean) {
    if (executionActive.current) return;
    executionActive.current = true;
    const active = new AbortController();
    controller.current = active;
    if (!resume) {
      setSteps([]);
      setThought("");
      setAnswer("");
      setThreadResumed(false);
      renderedSteps.current.clear();
    }
    setStop(null);
    setError(null);
    setActiveNode("agent");
    setStatus("running");
    try {
      await streamAgent(request, active.signal, (item: AgentTraceEvent) => {
        if (item.event === "thread") {
          setThreadId(item.data.thread_id);
          setThreadResumed(item.data.resumed);
        } else if (item.event === "node") {
          setActiveNode(item.data.node);
        } else if (item.event === "thought") {
          setThought(item.data.text);
        } else if (item.event === "step") {
          const stepId = String(item.data.n);
          if (!renderedSteps.current.has(stepId)) {
            renderedSteps.current.add(stepId);
            setSteps((current) => [...current, item.data]);
          }
        } else if (item.event === "answer") {
          setAnswer(item.data.text);
        } else if (item.event === "interrupt") {
          setThreadId(item.data.thread_id);
          setActiveNode(null);
          setStatus("resumable");
        } else if (item.event === "stop") {
          setStop({
            reason: item.data.reason,
            steps: item.data.steps,
            tokens: item.data.tokens,
          });
          setActiveNode(null);
          setStatus(item.data.reason === "llm_error" ? "failed" : "completed");
        }
      });
    } catch (caught) {
      if (!active.signal.aborted) {
        setError(caught instanceof Error ? caught.message : "The agent stream failed.");
        setActiveNode(null);
        setStatus(caught instanceof ApiError && caught.kind === "network" ? "disconnected" : "failed");
      }
    } finally {
      if (controller.current === active) controller.current = null;
      executionActive.current = false;
      setActiveNode((current) => current === "agent" || current === "tools" ? null : current);
    }
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (executionActive.current || goal.trim().length < 3) return;
    const id = newThreadId();
    setThreadId(id);
    await execute({ goal: goal.trim(), thread_id: id }, false);
  }

  async function resumeRun() {
    if (!threadId || executionActive.current) return;
    await execute({ thread_id: threadId }, true);
  }

  async function stopRun() {
    if (!threadId || executionActive.current === false) return;
    setStatus("stopping");
    try {
      await cancelAgent(threadId);
      setStop({ reason: "cancelled", steps: steps.length, tokens: null });
      setError(null);
      setStatus("cancelled");
    } catch (caught) {
      setError(`The backend did not confirm cancellation. ${caught instanceof Error ? caught.message : "The cancellation request failed."}`);
      setStatus("disconnected");
    } finally {
      controller.current?.abort();
    }
  }

  const sources = steps.flatMap((step) => {
    if (step.tool !== "search_kb" || !step.ok) return [];
    return [...step.observation.matchAll(/^\[(\d+)\]\s+([^|]+)\|\s*([^|]+)\|\s*(.*)$/gm)]
      .map((match) => ({
        id: `agent-step-${step.n}-source-${match[1]}`,
        reference: Number(match[1]),
        label: `Source ${step.n}.${match[1]}: ${match[3].trim()}`,
        docId: match[2].trim(),
        title: match[3].trim(),
        quote: match[4].trim(),
      }));
  });
  const canResume = Boolean(threadId) &&
    ["disconnected", "resumable", "cancelled"].includes(status);
  const statusLabel: Record<ExecutionStatus, string> = {
    idle: "Idle",
    running: activeNode === "tools" ? "Tools executing" : "Agent executing",
    stopping: "Stopping",
    disconnected: "Disconnected · checkpoint retained",
    resumable: "Interrupted · ready to resume",
    completed: "Completed",
    failed: "Failed",
    cancelled: "Cancelled · checkpoint retained",
  };

  return (
    <section aria-label="Agent trace" className="space-y-4">
      <form className="flex gap-2" onSubmit={submit}>
        <label className="sr-only" htmlFor="agent-goal">Ask the agent</label>
        <input
          className="min-w-0 flex-1 rounded-lg border border-atlas-line bg-white px-3 py-2 text-sm text-atlas-ink outline-none focus:border-atlas-primary"
          disabled={running}
          id="agent-goal"
          maxLength={500}
          onChange={(event) => setGoal(event.target.value)}
          placeholder="Ask a question that may need multiple tools..."
          value={goal}
        />
        <Button disabled={running || goal.trim().length < 3} size="sm" type="submit">Run</Button>
        {canResume && <Button disabled={running} onClick={() => void resumeRun()} size="sm" type="button" variant="secondary">Resume</Button>}
        {running && <Button disabled={status === "stopping"} onClick={() => void stopRun()} size="sm" type="button" variant="secondary">{status === "stopping" ? "Stopping…" : "Stop"}</Button>}
      </form>
      {threadId && <div aria-label="Current agent thread" className="flex flex-wrap items-center justify-between gap-2 border-b border-atlas-line pb-3 text-xs">
        <span className="text-atlas-muted">Thread <code className="select-all font-mono text-atlas-ink">{threadId}</code></span>
        <span className="text-atlas-muted">{threadResumed === null ? "Execution" : threadResumed ? "Resumed execution" : "New execution"} · {statusLabel[status]}</span>
      </div>}
      <div aria-busy={running} aria-label="Agent progress" className="space-y-4" role="region">
      {!running && status === "idle" && !steps.length && !answer && !error && !stop && (
        <p className="text-sm text-atlas-muted">No agent run yet.</p>
      )}
      {running && !thought && !steps.length && !answer && (
        <p className="text-sm text-atlas-muted" role="status">{statusLabel[status]}…</p>
      )}
      {running && activeNode && <p className="text-xs text-atlas-muted">{activeNode === "tools" ? "Tools executing" : "Agent reasoning"}</p>}
      {thought && <p className="text-xs text-atlas-muted" role="status">{thought}</p>}
      {steps.length > 0 && <ol aria-label="Tool trace" className="space-y-4">
      {steps.map((step, index) => (
        <li key={`${step.n}-${index}`}>
        <article className={`border-l-2 pl-3 ${step.ok ? "border-emerald-500" : "border-atlas-red"}`}>
          <div className="flex flex-wrap items-baseline justify-between gap-2 text-xs">
            <strong className="text-atlas-ink">{step.tool.replaceAll("_", " ")}</strong>
            <span className={step.ok ? "text-emerald-700" : "text-atlas-red"}>{step.ok ? "Succeeded" : "Failed"} · {step.ms} ms</span>
          </div>
          <pre className="mt-1 overflow-x-auto whitespace-pre-wrap break-words text-[11px] text-atlas-muted">{typeof step.args === "string" ? step.args : JSON.stringify(step.args, null, 2)}</pre>
          <p className="mt-1 whitespace-pre-wrap text-xs text-atlas-ink">{step.observation}</p>
        </article>
        </li>
      ))}
      </ol>}
      {sources.length > 0 && <section aria-label="Agent sources" className="space-y-2 border-t border-atlas-line pt-3">
        <h3 className="text-sm font-semibold text-atlas-ink">Sources</h3>
        {sources.map((source) => <div id={source.id} key={source.id} tabIndex={-1}>
          <a aria-label={source.label} className="text-xs font-semibold text-atlas-primary underline" href={`#${source.id}`}>{source.label}</a>
          <p className="text-[11px] text-atlas-muted">{source.docId}</p>
          <p className="whitespace-pre-wrap text-xs text-atlas-muted">{source.quote}</p>
        </div>)}
      </section>}
      {answer && <div className="border-t border-atlas-line pt-3"><h3 className="text-sm font-semibold text-atlas-ink">Answer</h3><p className="mt-1 whitespace-pre-wrap text-sm text-atlas-ink">{answer.split(/(\[\d+\])/g).map((part, index) => {
        const match = /^\[(\d+)\]$/.exec(part);
        const source = match && sources.find((item) => item.reference === Number(match[1]));
        return source ? <a aria-label={source.label} href={`#${source.id}`} key={index}>{part}</a> : part;
      })}</p></div>}
      {stop && <p className="text-xs text-atlas-muted" role="status">{stop.reason === "cancelled" ? "Stopped by you" : `Run stopped: ${stop.reason}`} · {stop.steps} {stop.steps === 1 ? "step" : "steps"}{stop.tokens === null ? "" : ` · ${stop.tokens} tokens`}</p>}
      {error && <p className="text-xs text-atlas-red" role="alert">{error}</p>}
      </div>
    </section>
  );
}