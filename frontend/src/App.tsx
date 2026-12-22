import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";

type Claim = {
  claim_id: string;
  product: string;
  claim_type: string;
  claimed_amount: number;
  status: string;
  incident_date?: string;
  reported_date?: string;
  received_at?: string;
  processed_at?: string;
  latest_decision?: string | null;
  approval_status?: string;
  fraud_indicators?: string[];
  leakage_type?: string | null;
};
type ClaimRecord = Claim & {
  policy_number: string;
  claimant_statement?: string;
  documents_received?: string[];
  [key: string]: unknown;
};
type Policy = {
  policy_number: string;
  product: string;
  inception_date: string;
  expiry_date: string;
  sum_insured: number;
  deductible: number;
  currency: string;
};
type Citation = { clause_id: string; title: string; text: string; score?: number };
type Result = {
  claim_id: string;
  decision: string;
  payout_amount: number;
  primary_clause: string;
  cited_clauses: string[];
  clause_evidence: Citation[];
  missing_documents: string[];
  fraud_indicators: string[];
  rationale: string;
  status: string;
  payout_breakdown: Record<string, number | string>;
  guard_codes: string[];
  thread_id: string;
  job_id?: string;
  approval_version?: string;
  approved_by?: string;
  handler_action?: string;
  handler_action_at?: string;
  action_references?: { action: string; reference: string; timestamp: string }[];
};
type IntelligenceAgent = {
  task_id: string | null;
  status: string;
  error_code: string | null;
  result: Record<string, unknown> | null;
};
type IntelligenceStatus = {
  enabled: { leakage: boolean; relationship: boolean };
  core_triage_available: boolean;
  agents: { leakage: IntelligenceAgent; relationship: IntelligenceAgent };
};
type ChatMessage = { role: "user" | "assistant"; content: string; citations?: Citation[] };
type PendingChat = { claim_id: string; thread_id: string; confirmation_token: string };
type StageKey = "load_claim" | "screen_input" | "fraud_check" | "retrieve_clauses" | "assess" | "validate_output" | "approval_gate" | "act";
type StageState = "pending" | "running" | "completed" | "waiting" | "failed";
type RunEvent = { id: number; time: string; stage: string; message: string; kind: string };
type Listener = (event: string, payload: Record<string, unknown>) => void;
type JobListener = (event: string, payload: Record<string, unknown>, id?: string) => void;
type DashboardData = {
  days: number;
  range: { start: string; end: string };
  refreshed_at: string;
  kpis: { total_claims: number; covered: number; needs_info: number; siu_referrals: number; not_covered: number };
  approval_status: { approved: number; pending_approval: number; rejected: number; awaiting_information: number };
  settlement_by_product: { product: string; claimed_amount: number; approved_settlement_amount: number }[];
  daily_trend: { date: string; received: number; completed: number }[];
  decision_distribution: { covered: number; not_covered: number; needs_info: number; siu_referrals: number };
  fraud_siu: { indicators: Record<string, number>; siu_referrals: number; overlap_note: string };
  leakage: { available: boolean; completed_results: number; potential_overpayment: number; potential_underpayment: number; other: number; confirmed: number | null; confirmation_tracking_available: boolean };
};

const REQUIRED_DOCUMENTS: Record<string, string[]> = {
  "MOTOR:collision": ["repair_estimate", "driving_licence", "registration_certificate"],
  "MOTOR:flood": ["repair_estimate", "registration_certificate", "photos"],
  "MOTOR:theft": ["fir", "registration_certificate", "original_keys"],
  "HOME:burst_pipe": ["photos", "invoice_or_estimate"],
  "HOME:fire": ["photos", "invoice_or_estimate", "fire_brigade_report"],
  "HOME:burglary": ["fir", "invoice_or_estimate"],
  "TRAVEL:trip_cancellation": ["medical_certificate", "booking_invoice"],
  "TRAVEL:baggage_delay": ["airline_pir"],
  "TRAVEL:medical_abroad": ["hospital_bill", "discharge_summary"],
};

const STAGES: { key: StageKey; label: string }[] = [
  { key: "load_claim", label: "Load claim and policy" },
  { key: "screen_input", label: "Screen input and redact PII" },
  { key: "fraud_check", label: "Evaluate fraud indicators" },
  { key: "retrieve_clauses", label: "Retrieve policy clauses" },
  { key: "assess", label: "Assess coverage and calculate settlement" },
  { key: "validate_output", label: "Validate recommendation" },
  { key: "approval_gate", label: "Handler approval" },
  { key: "act", label: "Record outcome or follow-up" },
];

const FRAUD_LABELS: Record<string, string> = {
  a: "Incident shortly after policy inception",
  b: "Multiple prior claims in the last year",
  c: "Claim reported more than 30 days after the incident",
};
const money = (value: number) => new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", maximumFractionDigits: 0 }).format(value);
const label = (value: string) => value.replaceAll("_", " ").replace(/\b\w/g, character => character.toUpperCase());
const dateLabel = (value?: string) => {
  if (!value) return "Not provided";
  const parsed = new Date(`${value.slice(0, 10)}T00:00:00`);
  return Number.isNaN(parsed.getTime()) ? value : new Intl.DateTimeFormat("en-IN", { day: "2-digit", month: "short", year: "numeric" }).format(parsed);
};
const timestampLabel = (value?: string) => {
  if (!value) return "Not recorded";
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? value : new Intl.DateTimeFormat("en-IN", { dateStyle: "medium", timeStyle: "short" }).format(parsed);
};
const claimAge = (reportedDate?: string) => {
  if (!reportedDate) return "—";
  const timestamp = new Date(`${reportedDate.slice(0, 10)}T00:00:00`).getTime();
  return Number.isNaN(timestamp) ? "—" : `${Math.max(0, Math.floor((Date.now() - timestamp) / 86_400_000))}d`;
};
const objectValue = (value: unknown): Record<string, unknown> => value && typeof value === "object" ? value as Record<string, unknown> : {};
const initials = (username: string) => username.split(/[.\s_-]/).filter(Boolean).map(part => part[0]).join("").slice(0, 2).toUpperCase();

async function consumeSse(response: Response, listener: Listener) {
  if (!response.body) throw new Error("The server returned an empty event stream.");
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const blocks = buffer.split(/\r?\n\r?\n/);
    buffer = blocks.pop() ?? "";
    for (const block of blocks) {
      const event = block.match(/^event: (.+)$/m)?.[1];
      const data = block.split(/\r?\n/).filter(line => line.startsWith("data:")).map(line => line.slice(5).trim()).join("\n");
      if (!event || !data) continue;
      listener(event, objectValue(JSON.parse(data)));
    }
  }
}

async function consumeJobSse(response: Response, listener: JobListener) {
  if (!response.body) throw new Error("The job event stream is unavailable.");
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const blocks = buffer.split(/\r?\n\r?\n/);
    buffer = blocks.pop() ?? "";
    for (const block of blocks) {
      const event = block.match(/^event: (.+)$/m)?.[1];
      const id = block.match(/^id: (.+)$/m)?.[1];
      const data = block.split(/\r?\n/).filter(line => line.startsWith("data:")).map(line => line.slice(5).trim()).join("\n");
      if (event && data) listener(event, objectValue(JSON.parse(data)), id);
    }
  }
}

function statusText(status: string) {
  const names: Record<string, string> = {
    open: "Open", submitted: "Submitted", under_review: "In review", awaiting_approval: "Awaiting approval",
    info_requested: "Needs information", referred: "Referred to SIU", recorded: "Recorded", rejected: "Rejected",
    NEEDS_INFO: "Needs information", REFER_SIU: "Refer to SIU", NOT_COVERED: "Not covered", COVERED: "Covered",
  };
  return names[status] ?? label(status);
}

function StatusBadge({ status }: { status: string }) {
  return <span className={`status-badge status-${status.toLowerCase().replaceAll("_", "-")}`}>{statusText(status)}</span>;
}

function App() {
  const [session, setSession] = useState<{ token: string; username: string; role: string } | null>(null);
  const [loginUser, setLoginUser] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function signIn(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const response = await fetch("/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username: loginUser, password }),
      });
      if (!response.ok) throw new Error(response.status === 401 ? "Invalid username or password" : "Login service is unavailable");
      const data = await response.json() as { access_token: string; user: { username: string; role?: string } };
      setSession({ token: data.access_token, username: data.user.username, role: data.user.role ?? "claims_handler" });
      setPassword("");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Login failed");
    } finally {
      setBusy(false);
    }
  }

  if (!session) {
    return <main className="login-page"><form className="login-panel" onSubmit={signIn}>
      <div className="brand-mark"><span>ASTER</span><small>CLAIMSENSE</small></div>
      <p className="eyebrow">Claims operations</p><h1>Handler sign in</h1>
      <p className="muted">Access is restricted to authenticated claims handlers.</p>
      <label className="field-label">Username<input autoComplete="username" required value={loginUser} onChange={event => setLoginUser(event.target.value)} /></label>
      <label className="field-label">Password<input type="password" autoComplete="current-password" required value={password} onChange={event => setPassword(event.target.value)} /></label>
      {error && <div className="error-banner" role="alert">{error}</div>}
      <button className="button button-primary login-submit" disabled={busy}>{busy ? "Signing in…" : "Sign in"}</button>
    </form></main>;
  }

  return <ClaimsWorkspace token={session.token} username={session.username} role={session.role} onLogout={() => setSession(null)} />;
}

function ClaimsWorkspace({ token, username, role, onLogout }: { token: string; username: string; role: string; onLogout: () => void }) {
  const [claims, setClaims] = useState<Claim[]>([]);
  const [queueLoading, setQueueLoading] = useState(true);
  const [queueError, setQueueError] = useState("");
  const [health, setHealth] = useState<"checking" | "online" | "degraded">("checking");
  const [view, setView] = useState<"queue" | "dashboard" | "details" | "triage">("queue");
  const [selectedId, setSelectedId] = useState("");
  const [jobId, setJobId] = useState("");
  const lastEventId = useRef(0);
  const approvalRequest = useRef<{ fingerprint: string; key: string } | null>(null);
  const [claim, setClaim] = useState<ClaimRecord | null>(null);
  const [policy, setPolicy] = useState<Policy | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState("");
  const [search, setSearch] = useState("");
  const [productFilter, setProductFilter] = useState("");
  const [typeFilter, setTypeFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [decisionFilter, setDecisionFilter] = useState("");
  const [approvalFilter, setApprovalFilter] = useState("");
  const [indicatorFilter, setIndicatorFilter] = useState("");
  const [leakageFilter, setLeakageFilter] = useState("");
  const [dateFilter, setDateFilter] = useState<{ field: "received_at" | "processed_at"; value: string } | null>(null);
  const [periodFilter, setPeriodFilter] = useState<{ start: string; end: string } | null>(null);
  const [sortBy, setSortBy] = useState("reported_desc");
  const [dashboard, setDashboard] = useState<DashboardData | null>(null);
  const [dashboardDays, setDashboardDays] = useState(7);
  const [dashboardRetry, setDashboardRetry] = useState(0);
  const [dashboardLoading, setDashboardLoading] = useState(false);
  const [dashboardError, setDashboardError] = useState("");
  const [runStatus, setRunStatus] = useState("idle");
  const [connection, setConnection] = useState("Not connected");
  const [stages, setStages] = useState<Partial<Record<StageKey, StageState>>>({});
  const [runEvents, setRunEvents] = useState<RunEvent[]>([]);
  const [liveMessage, setLiveMessage] = useState("");
  const [runError, setRunError] = useState("");
  const [retryAllowed, setRetryAllowed] = useState(false);
  const [result, setResult] = useState<Result | null>(null);
  const [approvalBusy, setApprovalBusy] = useState(false);
  const [approvalError, setApprovalError] = useState("");
  const [approvalNote, setApprovalNote] = useState("");
  const [payoutOverride, setPayoutOverride] = useState("");
  const authHeaders = { Authorization: `Bearer ${token}` };

  async function refreshClaims() {
    setQueueLoading(true);
    setQueueError("");
    try {
      const response = await fetch("/api/claims", { headers: authHeaders });
      if (!response.ok) throw new Error(response.status === 503 ? "Claims are temporarily unavailable. Check database health and retry." : "Could not load the claims queue.");
      setClaims(await response.json() as Claim[]);
    } catch (cause) {
      setQueueError(cause instanceof Error ? cause.message : "Could not load claims.");
    } finally {
      setQueueLoading(false);
    }
  }

  useEffect(() => {
    void refreshClaims();
    fetch("/api/health").then(response => response.json()).then(data => setHealth(data.status === "ok" ? "online" : "degraded")).catch(() => setHealth("degraded"));
  }, []);

  useEffect(() => {
    if (view !== "dashboard") return;
    let active = true;
    setDashboardLoading(true);
    setDashboardError("");
    fetch(`/api/dashboard/intelligence?days=${dashboardDays}`, { headers: authHeaders })
      .then(async response => {
        if (!response.ok) throw new Error("Intelligence dashboard data is temporarily unavailable.");
        return await response.json() as DashboardData;
      })
      .then(data => { if (active) setDashboard(data); })
      .catch(cause => { if (active) setDashboardError(cause instanceof Error ? cause.message : "Dashboard data could not be loaded."); })
      .finally(() => { if (active) setDashboardLoading(false); });
    return () => { active = false; };
  }, [view, dashboardDays, dashboardRetry]);

  async function openClaim(claimId: string) {
    setSelectedId(claimId);
    setClaim(null);
    setPolicy(null);
    setDetailError("");
    setDetailLoading(true);
    setView("details");
    try {
      const response = await fetch(`/api/claims/${claimId}`, { headers: authHeaders });
      if (!response.ok) throw new Error(response.status === 404 ? "This claim could not be found." : "Claim details are temporarily unavailable.");
      const data = await response.json() as { claim: ClaimRecord; policy: Policy };
      setClaim(data.claim);
      setPolicy(data.policy);
    } catch (cause) {
      setDetailError(cause instanceof Error ? cause.message : "Claim details could not be loaded.");
    } finally {
      setDetailLoading(false);
    }
  }

  function recordEvent(kind: string, stage: string, message: string) {
    setRunEvents(current => [...current, { id: current.length + 1, time: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }), stage, message, kind }]);
  }

  function onTriageEvent(event: string, payload: Record<string, unknown>) {
    if (event === "status") {
      const node = String(payload.node ?? "");
      const message = String(payload.message ?? "Processing triage stage");
      setLiveMessage(message);
      if (STAGES.some(stage => stage.key === node)) {
        const key = node as StageKey;
        setStages(current => {
          const next = { ...current };
          if (message === "Loading claim from PostgreSQL") next[key] = "running";
          else {
            next[key] = "completed";
            const following = STAGES[STAGES.findIndex(stage => stage.key === key) + 1];
            if (following && !next[following.key]) next[following.key] = "running";
          }
          return next;
        });
      }
      recordEvent("status", node ? label(node) : "Triage", message);
      return;
    }
    if (event === "evidence") {
      recordEvent("evidence", "Policy retrieval", `${String(payload.clause_id ?? "Policy clause")} · ${String(payload.title ?? "Retrieved clause")}`);
      return;
    }
    if (event === "guard") {
      recordEvent("guard", "Safety check", String(payload.detail ?? payload.code ?? "Guardrail event"));
      return;
    }
    if (event === "decision") {
      const nextResult = payload as unknown as Result;
      setResult(nextResult);
      if (nextResult.job_id) setJobId(nextResult.job_id);
      setRunStatus(nextResult.status);
      setStages(current => nextResult.status === "awaiting_approval" ? { ...current, approval_gate: "waiting" } : current);
      recordEvent("decision", "Recommendation", `${statusText(nextResult.decision)} · ${statusText(nextResult.status)}`);
      return;
    }
    if (event === "approval_required") {
      setStages(current => ({ ...current, approval_gate: "waiting" }));
      recordEvent("status", "Handler approval", "Recommendation is waiting for handler review.");
      return;
    }
    if (event === "error") {
      const message = String(payload.message ?? "Triage failed safely. Check service health and retry.");
      setRunError(message);
      setRetryAllowed(payload.retryable === true);
      setRunStatus("failed");
      setConnection("Disconnected");
      setStages(current => {
        const running = STAGES.find(stage => current[stage.key] === "running")?.key;
        return running ? { ...current, [running]: "failed" } : current;
      });
      recordEvent("error", "Triage", message);
      return;
    }
    if (event === "done") {
      const status = String(payload.status ?? "completed");
      setRunStatus(status);
      setConnection("Stream complete");
      if (status === "awaiting_approval") setStages(current => ({ ...current, approval_gate: "waiting" }));
      else if (["recorded", "referred", "info_requested", "rejected"].includes(status)) setStages(current => ({ ...current, act: "completed" }));
      recordEvent("terminal", "Run complete", statusText(status));
    }
  }

  async function followJob(id: string) {
    let finished = false;
    let reconnectAttempts = 0;
    while (!finished) {
      const headers: Record<string, string> = { ...authHeaders };
      if (lastEventId.current) headers["Last-Event-ID"] = String(lastEventId.current);
      try {
        const response = await fetch(`/api/triage/jobs/${id}/events`, { headers });
        if (!response.ok) {
          if (response.status < 500) throw new Error("Could not reconnect to triage events.");
          throw new TypeError("Triage event stream is temporarily unavailable.");
        }
        await consumeJobSse(response, (event, payload, eventId) => {
          if (eventId) lastEventId.current = Number(eventId) || lastEventId.current;
          onTriageEvent(event, payload);
          if (event === "approval_required" || event === "done") finished = true;
        });
        reconnectAttempts = 0;
      } catch (error) {
        if (error instanceof TypeError || (error instanceof Error && error.message.includes("temporarily unavailable"))) {
          reconnectAttempts += 1;
          await new Promise(resolve => window.setTimeout(resolve, Math.min(5000, 250 * 2 ** Math.min(reconnectAttempts, 5))));
          continue;
        }
        throw error;
      }
      const statusResponse = await fetch(`/api/triage/jobs/${id}`, { headers: authHeaders });
      if (!statusResponse.ok) throw new Error("Could not refresh triage job status.");
      const job = await statusResponse.json() as { state: string; result?: Result; error_message?: string };
      if (job.state === "AWAITING_APPROVAL") {
        if (job.result) setResult(job.result);
        setRunStatus("awaiting_approval");
        finished = true;
      } else if (["COMPLETED", "FAILED", "CANCELLED"].includes(job.state)) {
        if (job.result) setResult(job.result);
        setRunStatus(job.result?.status ?? job.state.toLowerCase());
        if (job.state === "FAILED") setRunError(job.error_message ?? "Triage failed after the configured retry limit.");
        if (job.state === "CANCELLED") setRunError("Triage was cancelled at a safe graph boundary.");
        finished = true;
      } else {
        await new Promise(resolve => window.setTimeout(resolve, 500));
      }
    }
    setConnection("Stream complete");
  }

  async function startTriage(claimId: string) {
    setSelectedId(claimId);
    setView("triage");
    setResult(null);
    setRunError("");
    setApprovalError("");
    setApprovalNote("");
    setPayoutOverride("");
    setRunEvents([]);
    setJobId("");
    lastEventId.current = 0;
    setStages({ load_claim: "running" });
    setRunStatus("running");
    setConnection("Connecting");
    setRetryAllowed(false);
    setLiveMessage("Opening triage event stream");
    try {
      const response = await fetch(`/api/claims/${claimId}/triage`, { method: "POST", headers: { ...authHeaders, "Idempotency-Key": crypto.randomUUID() } });
      if (!response.ok) throw new Error(response.status === 503 ? "Triage is unavailable. Check service health and retry." : "Triage request failed safely.");
      const job = await response.json() as { job_id: string };
      setJobId(job.job_id);
      setConnection("Connected");
      await followJob(job.job_id);
    } catch (cause) {
      const message = cause instanceof Error ? cause.message : "Triage failed safely. Check service health and retry.";
      setRunError(message);
      setRunStatus("failed");
      setConnection("Disconnected");
      recordEvent("error", "Connection", message);
    }
  }

  async function submitApproval(approve: boolean) {
    if (!result || !result.job_id || !result.approval_version || approvalBusy) return;
    const approvalPayload = { approve, note: approvalNote, payout_override: payoutOverride ? Number(payoutOverride) : null, expected_version: result.approval_version };
    const fingerprint = JSON.stringify(approvalPayload);
    if (approvalRequest.current?.fingerprint !== fingerprint) {
      approvalRequest.current = { fingerprint, key: crypto.randomUUID() };
    }
    setApprovalBusy(true);
    setApprovalError("");
    try {
      const response = await fetch(`/api/triage/jobs/${result.job_id}/approval`, {
        method: "POST",
        headers: { ...authHeaders, "Content-Type": "application/json", "Idempotency-Key": approvalRequest.current.key },
        body: JSON.stringify(approvalPayload),
      });
      if (!response.ok) throw new Error(response.status === 409 ? "This approval was already processed or the recommendation changed. Refresh the claim." : "Approval could not be queued. Review the claim and retry.");
      approvalRequest.current = null;
      await followJob(result.job_id);
      void refreshClaims();
    } catch (cause) {
      setApprovalError(cause instanceof Error ? cause.message : "Approval failed safely.");
    } finally {
      setApprovalBusy(false);
    }
  }

  async function cancelTriage() {
    if (!jobId) return;
    const response = await fetch(`/api/triage/jobs/${jobId}/cancel`, { method: "POST", headers: authHeaders });
    if (!response.ok) setRunError("Cancellation could not be requested.");
  }

  const productOptions = useMemo(() => [...new Set(claims.map(item => item.product))].sort(), [claims]);
  const typeOptions = useMemo(() => [...new Set(claims.filter(item => !productFilter || item.product === productFilter).map(item => item.claim_type))].sort(), [claims, productFilter]);
  const statusOptions = useMemo(() => [...new Set(claims.map(item => item.status))].sort(), [claims]);
  const visibleClaims = useMemo(() => {
    const filtered = claims.filter(item => {
      const term = search.trim().toLowerCase();
      return (!term || item.claim_id.toLowerCase().includes(term)) && (!productFilter || item.product === productFilter)
        && (!typeFilter || item.claim_type === typeFilter) && (!statusFilter || item.status === statusFilter)
        && (!decisionFilter || item.latest_decision === decisionFilter)
        && (!approvalFilter || (item.approval_status ?? "not_reviewed") === approvalFilter)
        && (!indicatorFilter || item.fraud_indicators?.includes(indicatorFilter))
        && (!leakageFilter || item.leakage_type === leakageFilter)
        && (!dateFilter || item[dateFilter.field]?.slice(0, 10) === dateFilter.value)
        && (!periodFilter || Boolean(item.received_at && item.received_at.slice(0, 10) >= periodFilter.start && item.received_at.slice(0, 10) <= periodFilter.end));
    });
    return filtered.sort((left, right) => {
      if (sortBy === "amount_desc") return right.claimed_amount - left.claimed_amount;
      if (sortBy === "amount_asc") return left.claimed_amount - right.claimed_amount;
      const dateOrder = new Date(left.reported_date ?? left.incident_date ?? 0).getTime() - new Date(right.reported_date ?? right.incident_date ?? 0).getTime();
      return sortBy === "reported_asc" ? dateOrder : -dateOrder;
    });
  }, [claims, search, productFilter, typeFilter, statusFilter, decisionFilter, approvalFilter, indicatorFilter, leakageFilter, dateFilter, periodFilter, sortBy]);

  function resetFilters() {
    setSearch(""); setProductFilter(""); setTypeFilter(""); setStatusFilter(""); setDecisionFilter("");
    setApprovalFilter(""); setIndicatorFilter(""); setLeakageFilter(""); setDateFilter(null); setPeriodFilter(null); setSortBy("reported_desc");
  }

  function drillToQueue(filter: { decision?: string; approval?: string; product?: string; indicator?: string; leakage?: string; date?: { field: "received_at" | "processed_at"; value: string } }) {
    resetFilters();
    setDecisionFilter(filter.decision ?? "");
    setApprovalFilter(filter.approval ?? "");
    setProductFilter(filter.product ?? "");
    setIndicatorFilter(filter.indicator ?? "");
    setLeakageFilter(filter.leakage ?? "");
    setDateFilter(filter.date ?? null);
    setPeriodFilter(dashboard?.range ?? null);
    setView("queue");
  }

  const barWidth = (value: number, max: number) => `${max > 0 ? Math.max(value > 0 ? 5 : 0, (value / max) * 100) : 0}%`;
  const environment = window.location.hostname === "localhost" || window.location.hostname === "127.0.0.1" ? "Local environment" : "Claims workspace";

  return <div className="workspace-shell">
    <aside className="sidebar">
      <div className="sidebar-brand"><span>ASTER</span><small>CLAIMSENSE</small></div>
      <nav aria-label="Primary navigation">
        <button className={`nav-item ${view === "queue" || view === "details" || view === "triage" ? "active" : ""}`} onClick={() => setView("queue")}><span className="nav-dot" />Claims Queue</button>
        <button className={`nav-item ${view === "dashboard" ? "active" : ""}`} onClick={() => setView("dashboard")}><span className="nav-dot" />Intelligence Dashboard</button>
      </nav>
      <div className="sidebar-footer"><span className={`health-dot health-${health}`} />{health === "checking" ? "Checking services" : health === "online" ? "Services online" : "Degraded service"}</div>
    </aside>
    <main className="workspace-main">
      <header className="topbar"><div className="mobile-brand"><span>ASTER</span><small>CLAIMSENSE</small></div><div className="environment-label">{environment}</div><div className="handler-profile"><span className="avatar">{initials(username)}</span><span><b>{username}</b><small>{label(role)}</small></span><button className="button button-quiet" onClick={onLogout}>Sign out</button></div></header>
      <div className="page-content">
        {view === "dashboard" && <section aria-labelledby="dashboard-title">
          <div className="page-heading"><div><p className="eyebrow">Claims intelligence</p><h1 id="dashboard-title">Intelligence dashboard</h1><p className="muted">Operational trends and outcomes from recorded claim data.</p></div><div className="dashboard-controls"><label htmlFor="dashboard-range">Date range</label><select id="dashboard-range" value={dashboardDays} onChange={event => setDashboardDays(Number(event.target.value))}><option value={7}>Last 7 days</option><option value={15}>Last 15 days</option><option value={30}>Last 30 days</option></select></div></div>
          {dashboardLoading && <div className="panel loading-panel" role="status">Loading intelligence data…</div>}
          {dashboardError && <div className="error-banner" role="alert">{dashboardError}<button className="button button-small" onClick={() => setDashboardRetry(retry => retry + 1)}>Retry</button></div>}
          {!dashboardLoading && !dashboardError && dashboard && <>
            <p className="dashboard-range">Showing {dateLabel(dashboard.range.start)} – {dateLabel(dashboard.range.end)} · Updated {timestampLabel(dashboard.refreshed_at)}</p>
            <div className="dashboard-kpis">
              <button className="dashboard-kpi" onClick={() => drillToQueue({})}><span>Total claims received</span><strong>{dashboard.kpis.total_claims}</strong><small>All claims in selected period</small></button>
              <button className="dashboard-kpi" onClick={() => drillToQueue({ decision: "COVERED" })}><span>Covered decisions</span><strong>{dashboard.kpis.covered}</strong><small>Latest decision is covered</small></button>
              <button className="dashboard-kpi" onClick={() => drillToQueue({ approval: "approved" })}><span>Approved claims</span><strong>{dashboard.approval_status.approved}</strong><small>Handler-approved outcomes</small></button>
              <button className="dashboard-kpi" onClick={() => drillToQueue({ decision: "REFER_SIU" })}><span>SIU referrals</span><strong>{dashboard.kpis.siu_referrals}</strong><small>Latest decision refers to SIU</small></button>
            </div>
            <div className="dashboard-grid">
              <section className="panel dashboard-panel"><h2>Claims received and completed</h2><p className="muted">Select a day to see matching open claims in the queue.</p>
                {dashboard.daily_trend.length === 0 ? <p className="chart-empty">No trend data available.</p> : <div className="trend-chart" role="list">{dashboard.daily_trend.map(day => <button key={day.date} className="trend-day" onClick={() => drillToQueue({ date: { field: "received_at", value: day.date } })} aria-label={`${day.date}: ${day.received} received, ${day.completed} completed`}><span className="trend-bars"><i style={{ height: `${Math.max(3, day.received * 100 / Math.max(1, ...dashboard.daily_trend.map(item => item.received)))}%` }} /><i className="completed-bar" style={{ height: `${Math.max(3, day.completed * 100 / Math.max(1, ...dashboard.daily_trend.map(item => item.completed)))}%` }} /></span><small>{day.date.slice(5)}</small></button>)}</div>}
                <div className="chart-legend"><span>Received</span><span>Completed</span></div>
              </section>
              <section className="panel dashboard-panel"><h2>Approval status</h2><p className="muted">Current handler disposition for claims received in this period.</p>
                {Object.entries({ approved: dashboard.approval_status.approved, pending: dashboard.approval_status.pending_approval, rejected: dashboard.approval_status.rejected, "awaiting information": dashboard.approval_status.awaiting_information }).map(([name, value]) => <button key={name} className="dashboard-bar-row" onClick={() => name === "awaiting information" ? drillToQueue({ decision: "NEEDS_INFO" }) : drillToQueue({ approval: name })}><span>{label(name)}</span><i><b style={{ width: barWidth(value, Math.max(1, ...Object.values(dashboard.approval_status))) }} /></i><strong>{value}</strong></button>)}
              </section>
              <section className="panel dashboard-panel"><h2>Claimed vs approved settlement</h2><p className="muted">Approved settlement counts only handler-approved outcomes. Amounts in INR.</p>
                {dashboard.settlement_by_product.length === 0 ? <p className="chart-empty">No settlement data available.</p> : dashboard.settlement_by_product.map(item => <div key={item.product} className="settlement-row"><button onClick={() => drillToQueue({ product: item.product })}>{item.product}</button><div><span>Claimed {money(item.claimed_amount)}</span><span>Approved {money(item.approved_settlement_amount)}</span><i><b style={{ width: barWidth(item.approved_settlement_amount, Math.max(1, item.claimed_amount)) }} /></i></div></div>)}
              </section>
              <section className="panel dashboard-panel"><h2>Decision distribution</h2><p className="muted">Counts use each claim’s latest recorded decision.</p>
                {Object.entries(dashboard.decision_distribution).map(([key, value]) => <button key={key} className="dashboard-bar-row" onClick={() => drillToQueue({ decision: key === "siu_referrals" ? "REFER_SIU" : key.toUpperCase() })}><span>{key === "siu_referrals" ? "SIU referrals" : label(key)}</span><i><b style={{ width: barWidth(value, Math.max(1, ...Object.values(dashboard.decision_distribution))) }} /></i><strong>{value}</strong></button>)}
              </section>
              <section className="panel dashboard-panel"><h2>Fraud indicators and SIU</h2><p className="muted">{dashboard.fraud_siu.overlap_note}</p>
                {Object.entries(dashboard.fraud_siu.indicators).map(([code, value]) => <button key={code} className="dashboard-bar-row" onClick={() => drillToQueue({ indicator: code })}><span>{FRAUD_LABELS[code] ?? label(code)}</span><i><b style={{ width: barWidth(value, Math.max(1, ...Object.values(dashboard.fraud_siu.indicators))) }} /></i><strong>{value}</strong></button>)}
                <button className="dashboard-bar-row" onClick={() => drillToQueue({ decision: "REFER_SIU" })}><span>SIU referrals</span><i><b style={{ width: barWidth(dashboard.fraud_siu.siu_referrals, Math.max(1, dashboard.fraud_siu.siu_referrals)) }} /></i><strong>{dashboard.fraud_siu.siu_referrals}</strong></button>
              </section>
              <section className="panel dashboard-panel"><h2>Potential leakage</h2><p className="muted">Specialist results are indicators, not confirmed leakage.</p>
                {!dashboard.leakage.available ? <p className="chart-empty">Leakage analysis data is unavailable for this period.</p> : <>
                  <button className="dashboard-bar-row" onClick={() => drillToQueue({ leakage: "potential_overpayment" })}><span>Potential overpayment</span><i><b style={{ width: barWidth(dashboard.leakage.potential_overpayment, dashboard.leakage.completed_results) }} /></i><strong>{dashboard.leakage.potential_overpayment}</strong></button>
                  <button className="dashboard-bar-row" onClick={() => drillToQueue({ leakage: "potential_underpayment" })}><span>Potential underpayment</span><i><b style={{ width: barWidth(dashboard.leakage.potential_underpayment, dashboard.leakage.completed_results) }} /></i><strong>{dashboard.leakage.potential_underpayment}</strong></button>
                  <p className="chart-disclaimer">{dashboard.leakage.confirmation_tracking_available ? `Handler-confirmed: ${dashboard.leakage.confirmed ?? 0}` : "Handler-confirmed outcomes are not tracked in the system."}</p>
                </>}
              </section>
            </div>
          </>}
        </section>}
        {view === "queue" && <section aria-labelledby="queue-title">
          <div className="page-heading"><div><p className="eyebrow">Claims operations</p><h1 id="queue-title">Open claims queue</h1><p className="muted">Open, unapproved claims available for review.</p></div><button className="button button-secondary" onClick={() => void refreshClaims()} disabled={queueLoading}>{queueLoading ? "Refreshing…" : "Refresh queue"}</button></div>
          {queueError && <div className="error-banner" role="alert"><span>{queueError}</span><button className="button button-small" onClick={() => void refreshClaims()}>Retry</button></div>}
          <section className="panel queue-panel" aria-label="Open claims">
            <div className="panel-heading"><div><h2>Claims</h2><p className="muted">{periodFilter ? `Dashboard results are scoped to ${dateLabel(periodFilter.start)} – ${dateLabel(periodFilter.end)}; approved claims are excluded.` : "Select a claim to inspect its details and documents."}</p></div><button className="button button-quiet" onClick={resetFilters}>Clear filters</button></div>
            <div className="filter-bar">
              <label className="filter-field search-field">Claim ID<input value={search} onChange={event => setSearch(event.target.value)} placeholder="Search claim ID" /></label>
              <label className="filter-field">Product<select value={productFilter} onChange={event => { setProductFilter(event.target.value); setTypeFilter(""); }}><option value="">All products</option>{productOptions.map(option => <option key={option}>{option}</option>)}</select></label>
              <label className="filter-field">Claim type<select value={typeFilter} onChange={event => setTypeFilter(event.target.value)}><option value="">All types</option>{typeOptions.map(option => <option key={option} value={option}>{label(option)}</option>)}</select></label>
              <label className="filter-field">Status<select value={statusFilter} onChange={event => setStatusFilter(event.target.value)}><option value="">All statuses</option>{statusOptions.map(option => <option key={option} value={option}>{statusText(option)}</option>)}</select></label>
              <label className="filter-field">Decision<select value={decisionFilter} onChange={event => setDecisionFilter(event.target.value)}><option value="">All decisions</option>{[...new Set(claims.map(item => item.latest_decision).filter((value): value is string => Boolean(value)))].sort().map(option => <option key={option} value={option}>{statusText(option)}</option>)}</select></label>
              <label className="filter-field">Approval<select value={approvalFilter} onChange={event => setApprovalFilter(event.target.value)}><option value="">All approval states</option>{[...new Set(claims.map(item => item.approval_status ?? "not_reviewed"))].sort().map(option => <option key={option} value={option}>{label(option)}</option>)}</select></label>
              <label className="filter-field sort-field">Sort by<select value={sortBy} onChange={event => setSortBy(event.target.value)}><option value="reported_desc">Newest reported</option><option value="reported_asc">Oldest reported</option><option value="amount_desc">Highest amount</option><option value="amount_asc">Lowest amount</option></select></label>
            </div>
            {queueLoading ? <div className="queue-loading" role="status">Loading claims…</div> : visibleClaims.length === 0 ? <div className="empty-state"><strong>{claims.length ? "No claims match these filters" : "No open, unapproved claims"}</strong><p>{claims.length ? "Clear a filter or search a different claim ID." : "There are no claims currently available in the queue."}</p>{claims.length > 0 && <button className="button button-secondary" onClick={resetFilters}>Clear filters</button>}</div> : <div className="table-scroll"><table className="claims-table"><thead><tr><th>Claim ID</th><th>Product / type</th><th>Incident</th><th>Reported</th><th>Age</th><th>Claimed amount</th><th>Decision / approval</th><th>Status</th><th><span className="sr-only">Action</span></th></tr></thead><tbody>
              {visibleClaims.map(item => <tr key={item.claim_id}><td><button className="claim-link" onClick={() => void openClaim(item.claim_id)}>{item.claim_id}</button></td><td><span className="product-name">{item.product}</span><small>{label(item.claim_type)}</small></td><td>{dateLabel(item.incident_date)}</td><td>{dateLabel(item.reported_date)}</td><td>{claimAge(item.reported_date)}</td><td className="amount-cell">{money(item.claimed_amount)}</td><td><span>{item.latest_decision ? statusText(item.latest_decision) : "Not triaged"}</span><small>{label(item.approval_status ?? "not_reviewed")}</small></td><td><StatusBadge status={item.status} /></td><td><button className="button button-link" onClick={() => void openClaim(item.claim_id)}>Open <span aria-hidden="true">→</span></button></td></tr>)}
            </tbody></table></div>}
          </section>
        </section>}

        {view === "details" && <section aria-labelledby="details-title"><div className="page-heading"><div><button className="back-link" onClick={() => setView("queue")}>← Claims queue</button><p className="eyebrow">Claim review</p><h1 id="details-title">Claim details</h1><p className="muted">Claim facts, policy summary and required documents.</p></div></div>{detailLoading && <div className="panel loading-panel" role="status">Loading claim details…</div>}{detailError && <div className="error-banner" role="alert">{detailError}<button className="button button-small" onClick={() => void openClaim(selectedId)}>Retry</button></div>}{claim && policy && <ClaimDetails claim={claim} policy={policy} token={token} onStart={() => void startTriage(claim.claim_id)} />}</section>}

        {view === "triage" && <section aria-labelledby="triage-title">
          <div className="page-heading"><div><button className="back-link" onClick={() => void openClaim(selectedId)}>← Claim details</button><p className="eyebrow">Live workflow</p><h1 id="triage-title">Live triage</h1><p className="muted">Progress is streamed from the running claims assessment.</p></div><div className="triage-heading-actions"><StatusBadge status={runStatus === "running" ? "RUNNING" : runStatus} />{runStatus === "running" && jobId && <button className="button button-secondary" onClick={() => void cancelTriage()}>Cancel run</button>}</div></div>
          <section className="panel live-panel" aria-label="Live triage progress"><div className="panel-heading"><div><h2>Triage run · {selectedId}</h2><p className="muted">Thread ID: {result?.thread_id ?? "Assigned when the recommendation is returned"}</p></div><div className={`connection-state connection-${connection.toLowerCase().replaceAll(" ", "-")}`}><span className="connection-dot" />{connection}</div></div>
            <ol className="stage-list">{STAGES.map((stage, index) => { const stageState = stages[stage.key] ?? "pending"; return <li key={stage.key} className={`stage-item stage-${stageState}`}><span className="stage-number">{stageState === "completed" ? "✓" : index + 1}</span><span className="stage-copy"><strong>{stage.label}</strong><small>{stageState === "running" ? liveMessage || "Running" : stageState === "completed" ? "Completed" : stageState === "waiting" ? "Awaiting handler" : stageState === "failed" ? "Failed" : "Pending"}</small></span><span className="stage-state-label">{stageState === "running" ? "Running" : stageState === "completed" ? "Done" : stageState === "waiting" ? "Waiting" : stageState === "failed" ? "Failed" : "—"}</span></li>; })}</ol>
            {runError && <div className="error-banner" role="alert"><div><strong>Triage failed</strong><p>{runError}</p></div>{retryAllowed && <button className="button button-secondary" onClick={() => void startTriage(selectedId)}>Start a new run</button>}</div>}
            <p className="stream-note">Events are shown in the order received. This API does not provide event replay after disconnect.</p>
          </section>
          {runEvents.length > 0 && <section className="panel event-panel"><div className="panel-heading"><div><h2>Run activity</h2><p className="muted">Received during this session.</p></div></div><ol className="event-list" aria-live="polite">{runEvents.map(event => <li key={event.id} className={`event-row event-${event.kind}`}><time>{event.time}</time><strong>{event.stage}</strong><span>{event.message}</span></li>)}</ol></section>}
          {result && <Recommendation result={result} username={username} busy={approvalBusy} error={approvalError} note={approvalNote} override={payoutOverride} onNote={setApprovalNote} onOverride={setPayoutOverride} onApproval={submitApproval} />}
          {result && <IntelligencePanel claimId={selectedId} token={token} triageView />}
          {runStatus === "failed" && <p className="muted retry-note">No result was accepted. Return to claim details to review the claim before starting another run.</p>}
        </section>}
      </div>
    </main>
    <ChatWidget token={token} selectedClaim={claim} onTriageEvent={onTriageEvent} onTriageStart={claimId => { setSelectedId(claimId); setView("triage"); setResult(null); setRunError(""); setRunEvents([]); setStages({ load_claim: "running" }); setRunStatus("running"); setConnection("Connected"); }} onDecision={nextResult => { setResult(nextResult); setRunStatus(nextResult.status); }} />
  </div>;
}

function ClaimDetails({ claim, policy, token, onStart }: { claim: ClaimRecord; policy: Policy; token: string; onStart: () => void }) {
  const required = REQUIRED_DOCUMENTS[`${claim.product}:${claim.claim_type}`] ?? [];
  const received = Array.isArray(claim.documents_received) ? claim.documents_received : [];
  const extra = received.filter(document => !required.includes(document));
  const vehicle = objectValue(claim.vehicle);
  const estimate = objectValue(claim.estimate);
  const trip = objectValue(claim.trip);
  const facts: [string, string][] = [];
  if (typeof vehicle.age_years === "number") facts.push(["Vehicle age", `${vehicle.age_years} years`]);
  if (typeof estimate.parts === "number") facts.push(["Parts estimate", money(estimate.parts)]);
  if (typeof estimate.labour === "number") facts.push(["Labour estimate", money(estimate.labour)]);
  if (typeof trip.baggage_delay_hours === "number") facts.push(["Baggage delay", `${trip.baggage_delay_hours} hours`]);
  return <article className="panel detail-panel">
    <div className="detail-title-row"><div><h2>Claim {claim.claim_id}</h2><p className="muted">{claim.product} <span>·</span> {label(claim.claim_type)} <span>·</span> Reported {dateLabel(claim.reported_date)}</p></div><StatusBadge status={claim.status} /></div>
    <div className="detail-columns"><section className="subpanel"><h3>Claim information</h3><dl className="fact-list"><Fact label="Claimed amount" value={money(claim.claimed_amount)} /><Fact label="Incident date" value={dateLabel(claim.incident_date)} /><Fact label="Reported date" value={dateLabel(claim.reported_date)} /><Fact label="Policy number" value={claim.policy_number} />{facts.map(([name, value]) => <Fact key={name} label={name} value={value} />)}</dl></section>
      <section className="subpanel"><h3>Policy summary</h3><dl className="fact-list"><Fact label="Policy reference" value={policy.policy_number} /><Fact label="Product" value={policy.product} /><Fact label="Inception" value={dateLabel(policy.inception_date)} /><Fact label="Expiry" value={dateLabel(policy.expiry_date)} /><Fact label="Sum insured" value={money(policy.sum_insured)} /><Fact label="Deductible" value={money(policy.deductible)} /></dl><p className="policy-caveat">Dates and limits are shown as recorded; this is not a coverage decision.</p></section></div>
    <section className="subpanel statement-panel"><div><h3>Claimant statement</h3><p className="muted">Screened claim text · treated as untrusted evidence</p></div><blockquote>{claim.claimant_statement || "No claimant statement was provided."}</blockquote></section>
    <IntelligencePanel claimId={claim.claim_id} token={token} />
    <section className="subpanel documents-panel"><div className="section-title-row"><div><h3>Documents checklist</h3><p className="muted">Required documents for {label(claim.claim_type)} claims.</p></div><span className="document-count">{required.filter(document => received.includes(document)).length} / {required.length} received</span></div>
      {required.length ? <ul className="document-list">{required.map(document => <li key={document}><span className={`document-mark ${received.includes(document) ? "received" : "missing"}`}>{received.includes(document) ? "✓" : "!"}</span><span>{label(document)}</span><StatusBadge status={received.includes(document) ? "received" : "missing"} /></li>)}</ul> : <p className="muted">No required-document matrix is configured for this claim type.</p>}
      {extra.length > 0 && <div className="extra-documents"><h4>Other received documents</h4><ul>{extra.map(document => <li key={document}>{label(document)}</li>)}</ul></div>}
      <div className="detail-actions"><button className="button button-primary" onClick={onStart}>Start triage <span aria-hidden="true">→</span></button></div>
    </section>
  </article>;
}

function IntelligencePanel({ claimId, token, triageView = false }: { claimId: string; token: string; triageView?: boolean }) {
  const [snapshot, setSnapshot] = useState<IntelligenceStatus | null>(null);
  const [error, setError] = useState("");
  const [requesting, setRequesting] = useState(false);
  const [refreshKey, setRefreshKey] = useState(0);
  const autoQueueWaitStartedAt = useRef(Date.now());

  useEffect(() => {
    let active = true;
    let timer: number | undefined;
    const load = async () => {
      try {
        const response = await fetch(`/api/claims/${claimId}/intelligence`, {
          headers: { Authorization: `Bearer ${token}` },
        });
        if (!response.ok) throw new Error("Optional insights are temporarily unavailable.");
        const data = await response.json() as IntelligenceStatus;
        if (!active) return;
        setSnapshot(data);
        setError("");
        const pendingTask = Object.values(data.agents).some(agent =>
          agent.task_id !== null && ["queued", "running", "pending"].includes(agent.status),
        );
        const leakagePendingQueue = triageView
          && data.enabled.leakage
          && data.agents.leakage.task_id === null
          && Date.now() - autoQueueWaitStartedAt.current < 60_000;
        if (pendingTask || leakagePendingQueue) timer = window.setTimeout(() => void load(), 2500);
        else if (triageView && data.enabled.leakage && data.agents.leakage.task_id === null) {
          setError("The leakage check was not queued. You can request it from claim details.");
        }
      } catch (cause) {
        if (!active) return;
        setError(cause instanceof Error ? cause.message : "Optional insights are temporarily unavailable.");
        timer = window.setTimeout(() => void load(), 5000);
      }
    };
    void load();
    return () => {
      active = false;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [claimId, token, refreshKey, triageView]);

  async function requestInsights() {
    setRequesting(true);
    setError("");
    try {
      const response = await fetch(`/api/claims/${claimId}/intelligence`, {
        method: "POST",
        headers: { Authorization: `Bearer ${token}` },
      });
      if (!response.ok) {
        const body = await response.json().catch(() => ({})) as { detail?: string };
        throw new Error(body.detail ?? "Optional insights could not be requested.");
      }
      setSnapshot(await response.json() as IntelligenceStatus);
      setRefreshKey(value => value + 1);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Optional insights could not be requested.");
    } finally {
      setRequesting(false);
    }
  }

  const enabled = snapshot && Object.values(snapshot.enabled).some(Boolean);
  const hasUnqueued = snapshot?.core_triage_available && Object.entries(snapshot.agents).some(
    ([agentType, agent]) => snapshot.enabled[agentType as keyof IntelligenceStatus["enabled"]] && !agent.task_id,
  );
  if (triageView) return <div className="triage-agent-grid" aria-label="Triage intelligence agents">
    {error && <p className="insight-error" role="alert">{error}</p>}
    {!snapshot ? <>
      <section className="insight-card triage-agent-card"><h3>Claim Leakage Intelligence</h3><p className="muted">Loading independent payout verification…</p></section>
      <section className="insight-card triage-agent-card"><h3>Claim Relationship Discovery</h3><p className="muted">Loading related claim analysis…</p></section>
    </> : <>
      <SpecialistResult title="Claim Leakage Intelligence" agent={snapshot.agents.leakage} enabled={snapshot.enabled.leakage} agentType="leakage" triageView />
      <SpecialistResult title="Claim Relationship Discovery" agent={snapshot.agents.relationship} enabled={snapshot.enabled.relationship} agentType="relationship" triageView />
    </>}
  </div>;
  return <section className={`subpanel intelligence-panel ${triageView ? "triage-intelligence-panel" : ""}`} aria-labelledby="intelligence-title">
    <div className="section-title-row"><div><h3 id="intelligence-title">Optional claim insights</h3><p className="muted">Independent, read-only checks. They do not change the triage recommendation or approval workflow.</p></div>
      {hasUnqueued && <button className="button button-secondary" onClick={() => void requestInsights()} disabled={requesting}>{requesting ? "Queueing…" : "Request checks"}</button>}
    </div>
    {error && <p className="insight-error" role="alert">{error}</p>}
    {!snapshot ? <p className="muted">Loading specialist status…</p> : !enabled ? <p className="muted">Specialist checks are disabled.</p> : !snapshot.core_triage_available
      ? <p className="muted">Run the primary triage first to enable optional checks.</p>
      : <div className="insight-grid">
        <SpecialistResult title="Payout verification" agent={snapshot.agents.leakage} enabled={snapshot.enabled.leakage} agentType="leakage" />
        <SpecialistResult title="Claim relationships" agent={snapshot.agents.relationship} enabled={snapshot.enabled.relationship} agentType="relationship" />
      </div>}
  </section>;
}

function SpecialistResult({ title, agent, enabled, agentType, triageView = false }: { title: string; agent: IntelligenceAgent; enabled: boolean; agentType: "leakage" | "relationship"; triageView?: boolean }) {
  if (!enabled) return <section className={`insight-card ${triageView ? "triage-agent-card" : ""}`}><h3>{title}</h3><p className="muted">Disabled</p></section>;
  const result = agent.result ?? {};
  const relationships = Array.isArray(result.relationships) ? result.relationships as Record<string, unknown>[] : [];
  const relationshipTypes = [...new Set(relationships.flatMap(item =>
    Array.isArray(item.relationship_types)
      ? item.relationship_types.filter((type): type is string => typeof type === "string" && !type.startsWith("within_"))
      : [],
  ))];
  const historicalClaims = relationships.filter(item =>
    item.is_historical === true
    || (Array.isArray(item.relationship_types) && item.relationship_types.includes("same_customer_history")),
  ).length;
  const evidenceFields = [
    ["vehicle.registration", "Vehicle registration"],
    ["policy_number", "Policy number"],
    ["customer_id", "Customer ID"],
  ] as const;
  const relationshipLabel = (type: string) => ({
    same_vehicle: "Same vehicle",
    same_customer: "Same customer",
    same_policy: "Same policy",
    same_customer_history: "Same customer history",
  }[type] ?? label(type));
  const relationshipEvidence = (field: string) => {
    const matched = relationships.some(item => Array.isArray(item.matched_fields) && item.matched_fields.includes(field));
    const checked = relationships.some(item =>
      (Array.isArray(item.checked_fields) && item.checked_fields.includes(field))
      || (Array.isArray(item.unmatched_fields) && item.unmatched_fields.includes(field))
      || (Array.isArray(item.matched_fields) && item.matched_fields.includes(field)),
    );
    return matched ? "Same" : checked ? "Not matched" : "Not checked";
  };
  const finalInsight = relationships.length && historicalClaims === relationships.length && relationshipTypes.includes("same_vehicle")
    ? `${historicalClaims} historical claims are associated with the same vehicle registration.`
    : relationships.length
      ? `${relationships.length} related claim${relationships.length === 1 ? "" : "s"} found through ${relationshipTypes.length ? relationshipTypes.map(relationshipLabel).join(", ") : "exact structured identifiers"}.`
    : result.status === "no_relationships"
      ? "No exact structured relationships were found."
      : "Relationship analysis is not available yet.";
  return <section className={`insight-card ${triageView ? "triage-agent-card" : ""}`}>
    <div className="insight-title"><h3>{title}</h3><StatusBadge status={agent.status} /></div>
    {agent.error_code && <p className="muted">Task error: {label(agent.error_code)}</p>}
    {typeof result.independently_calculated_payout === "number" && <dl className="fact-list">
      <Fact label="Independent payout" value={money(result.independently_calculated_payout)} />
      {typeof result.primary_payout === "number" && <Fact label="Primary payout" value={money(result.primary_payout)} />}
      {typeof result.variance_amount === "number" && <Fact label="Difference" value={money(Math.abs(result.variance_amount))} />}
      {typeof result.variance_type === "string" && <Fact label="Comparison" value={label(result.variance_type)} />}
    </dl>}
    {agentType === "relationship" && relationships.length > 0 && <ul className="insight-relationships">{relationships.map((item, index) =>
      <li key={`${String(item.related_claim_id)}-${index}`}>
        <strong>{String(item.related_claim_id)} – {typeof item.product === "string" ? item.product : item.is_historical ? "Historical" : "Claim"}{typeof item.claim_type === "string" ? `, ${label(item.claim_type)}` : ""}{typeof item.incident_date === "string" ? ` (${dateLabel(item.incident_date)})` : ""}</strong>
        <span>{Array.isArray(item.relationship_types) ? item.relationship_types.filter((type): type is string => typeof type === "string" && !type.startsWith("within_")).map(relationshipLabel).join(", ") || "Structured match" : "Structured match"}</span>
        {typeof item.time_gap_days === "number" && <small>{item.time_gap_days} days apart</small>}
      </li>,
    )}</ul>}
    {agentType === "relationship" && agent.result && <div className="relationship-analysis">
      <div className="relationship-metrics">
        <div><strong>{relationships.length}</strong><span>Related Claims Found</span></div>
        <div><strong>{relationshipTypes.length}</strong><span>Relationship Types</span></div>
        <div><strong>{historicalClaims}</strong><span>Historical claims</span></div>
      </div>
      <div className="relationship-evidence"><h4>Relationship Evidence</h4>{evidenceFields.map(([field, fieldLabel]) =>
        <p key={field}><span>{fieldLabel}</span><strong>{relationshipEvidence(field)}</strong></p>,
      )}</div>
      <div className="relationship-insight"><strong>Final Insight</strong><p>{finalInsight}</p></div>
      <div className="suggested-action"><strong>Suggested Action</strong><p>{relationships.length
        ? "Review related claim records. These exact-field matches are investigation leads, not a fraud determination."
        : "No related claim records require follow-up based on the identifiers checked."}</p></div>
    </div>}
    {typeof result.explanation === "string" && <p className="muted">{result.explanation}</p>}
    {agentType === "leakage" && <div className="suggested-action"><strong>Suggested action</strong><p>{result.variance_type === "potential_underpayment" || result.variance_type === "potential_overpayment"
      ? "Handler review: verify the repair-cost details and settlement before approving."
      : result.variance_type === "none"
        ? "No discrepancy detected; continue with the normal handler review."
        : result.status === "not_applicable"
          ? "No payout comparison is needed for this decision."
          : "Manually verify the repair-cost details and settlement; the available data was insufficient for a reliable comparison."}</p></div>}
    {!agent.result && <p className="muted">{agent.status === "pending" ? "Waiting for a task." : label(agent.status)}</p>}
    {result.status === "no_relationships" && <p className="muted">No exact structured relationships found.</p>}
    {result.status === "insufficient_data" && <p className="muted">Insufficient structured data for this check.</p>}
  </section>;
}

function Fact({ label: name, value }: { label: string; value: string }) {
  return <div><dt>{name}</dt><dd>{value}</dd></div>;
}

function Recommendation({ result, username, busy, error, note, override, onNote, onOverride, onApproval }: {
  result: Result; username: string; busy: boolean; error: string; note: string; override: string;
  onNote: (value: string) => void; onOverride: (value: string) => void; onApproval: (approve: boolean) => void;
}) {
  const indicators = new Set(result.fraud_indicators);
  const awaitingApproval = result.status === "awaiting_approval";
  const originalPayout = result.payout_amount;
  const overrideAmount = override === "" ? originalPayout : Number(override);
  const changedPayout = override !== "" && overrideAmount !== originalPayout;
  const proposedPayout = Number(result.payout_breakdown.payout_amount ?? result.payout_amount);
  const approvedPayoutChanged = result.status === "recorded" && proposedPayout !== result.payout_amount;
  const outcomeText: Record<string, string> = {
    info_requested: "Required documents were requested. No payout was issued.",
    referred: "The claim was referred to the Special Investigations Unit. No payout was issued.",
    rejected: "The recommendation was rejected. No consequential write was performed.",
    recorded: "The handler-approved decision was recorded.",
  };
  return <section className="panel recommendation-panel" aria-labelledby="recommendation-title">
    <div className="panel-heading"><div><p className="eyebrow">Validated recommendation</p><h2 id="recommendation-title">Recommendation and evidence</h2><p className="muted">Claim {result.claim_id} · thread {result.thread_id}</p></div><StatusBadge status={result.decision} /></div>
    <div className="recommendation-grid"><section className="subpanel"><h3>Decision summary</h3><div className={`decision-word decision-${result.decision.toLowerCase()}`}>{statusText(result.decision)}</div><p className="recommendation-rationale">{result.rationale}</p><div className="primary-clause"><span>Primary clause</span><strong>{result.primary_clause}</strong></div></section>
      {result.decision === "COVERED" && <section className="subpanel payout-panel"><h3>{approvedPayoutChanged ? "Original recommendation" : "Recommended settlement"}</h3><strong className="payout-amount">{money(proposedPayout)}</strong>{approvedPayoutChanged && <div className="final-payout"><span>Final approved amount</span><strong>{money(result.payout_amount)}</strong></div>}<dl className="breakdown-list">{Object.entries(result.payout_breakdown).filter(([key]) => key !== "reviewer_override").map(([key, value]) => <Fact key={key} label={label(key)} value={typeof value === "number" && !key.includes("rate") ? money(value) : String(value)} />)}</dl></section>}</div>
    <section className="subpanel evidence-panel"><div className="section-title-row"><div><h3>Policy evidence</h3><p className="muted">Only clauses returned by the policy retrieval step are shown.</p></div></div>{result.clause_evidence.length ? <div className="clause-list">{result.clause_evidence.map(clause => <details key={clause.clause_id} className="clause-item"><summary><strong>{clause.clause_id}</strong><span>{clause.title}</span></summary><p>{clause.text}</p></details>)}</div> : <p className="muted">No clause text was returned for this recommendation.</p>}</section>
    <section className="subpanel fraud-panel"><h3>Fraud indicators</h3><ul>{Object.entries(FRAUD_LABELS).map(([code, explanation]) => <li key={code}><span className={`indicator-value ${indicators.has(code) ? "flagged" : "clear"}`}>{indicators.has(code) ? "Flagged" : "Not flagged"}</span><span><strong>Indicator {code.toUpperCase()}</strong><small>{explanation}</small></span></li>)}</ul></section>
    {result.decision === "NEEDS_INFO" && result.missing_documents.length > 0 && <section className="subpanel outcome-callout"><h3>Missing documents</h3><ul>{result.missing_documents.map(document => <li key={document}>{label(document)}</li>)}</ul></section>}
    {result.guard_codes.length > 0 && <section className="subpanel guard-callout"><h3>Validation and safety checks</h3><ul>{result.guard_codes.map(code => <li key={code}>{label(code)}</li>)}</ul></section>}
    {awaitingApproval ? <section className="subpanel approval-panel"><div className="section-title-row"><div><h3>Handler approval</h3><p className="muted">Review the exact recommendation before submitting an action.</p></div><StatusBadge status="awaiting_approval" /></div><p className="approval-proposal">Proposed action: {result.decision === "COVERED" ? `record the covered decision and issue ${money(result.payout_amount)}.` : "record the not-covered decision."}</p>
      {result.decision === "COVERED" && <label className="field-label">Edit payout amount<input type="number" min="0" value={override} onChange={event => onOverride(event.target.value)} placeholder={String(originalPayout)} /><small>Original recommendation: {money(originalPayout)}. A note is required for an edit.</small></label>}
      <label className="field-label">Review note<textarea value={note} onChange={event => onNote(event.target.value)} rows={3} placeholder="Required when rejecting or editing the payout" /></label>
      {error && <div className="error-banner" role="alert">{error}</div>}
      <div className="approval-actions"><span className="reviewer-label">Handler: {username}</span><div><button className="button button-success" disabled={busy || (changedPayout && !note.trim())} onClick={() => onApproval(true)}>{busy ? "Submitting…" : "Approve recommendation"}</button><button className="button button-danger" disabled={busy || !note.trim()} onClick={() => onApproval(false)}>Reject</button></div></div>
    </section> : <section className="subpanel outcome-panel"><h3>Outcome</h3><StatusBadge status={result.status} /><p>{outcomeText[result.status] ?? "This recommendation does not require handler approval through the current workflow."}</p>{result.handler_action && <p>Handler action: {label(result.handler_action)} by {result.approved_by} · {timestampLabel(result.handler_action_at)}</p>}{result.action_references?.map(action => <p key={`${action.action}-${action.reference}`}>{label(action.action)} reference: {action.reference} · {timestampLabel(action.timestamp)}</p>)}</section>}
  </section>;
}

function ChatWidget({ token, selectedClaim, onTriageEvent, onTriageStart, onDecision }: {
  token: string; selectedClaim: ClaimRecord | null; onTriageEvent: Listener; onTriageStart: (claimId: string) => void; onDecision: (result: Result) => void;
}) {
  const [open, setOpen] = useState(false);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [question, setQuestion] = useState("");
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState("");
  const [error, setError] = useState("");
  const [pending, setPending] = useState<PendingChat | null>(null);
  const headers = { Authorization: `Bearer ${token}` };

  async function send(text: string) {
    if (!text || busy) return;
    setMessages(current => [...current, { role: "user", content: text }]);
    setQuestion(""); setBusy(true); setError("");
    try {
      if (pending && /^(confirm|confirm triage|yes|start triage)$/i.test(text)) {
        const confirmation = pending;
        setPending(null); onTriageStart(confirmation.claim_id); setStatus("Starting the confirmed triage workflow…");
        const response = await fetch("/api/chat/confirm", { method: "POST", headers: { ...headers, "Content-Type": "application/json" }, body: JSON.stringify(confirmation) });
        if (!response.ok) throw new Error("Triage confirmation failed. Check service health and retry.");
        await consumeSse(response, (eventName, payload) => {
          onTriageEvent(eventName, payload);
          if (eventName === "status") setStatus(String(payload.message ?? "Working…"));
          if (eventName === "decision") {
            const nextResult = payload as unknown as Result;
            onDecision(nextResult);
            setMessages(current => [...current, { role: "assistant", content: `Triage recommendation: ${statusText(nextResult.decision)} · ${statusText(nextResult.status)}\n${nextResult.rationale}`, citations: nextResult.clause_evidence }]);
          }
          if (eventName === "error") setError(String(payload.message ?? "Triage failed safely."));
        });
        setStatus("Triage stream complete");
        return;
      }
      if (pending && /^(cancel|no|do not start)$/i.test(text)) {
        setPending(null); setMessages(current => [...current, { role: "assistant", content: "Triage was not started." }]); return;
      }
      setPending(null);
      const history = messages.slice(-8).map(message => ({ role: message.role, content: message.content }));
      setStatus("Routing your request…");
      const response = await fetch("/api/chat", { method: "POST", headers: { ...headers, "Content-Type": "application/json" }, body: JSON.stringify({ message: text, claim_id: selectedClaim?.claim_id, history }) });
      if (!response.ok) throw new Error("The assistant could not start. Check service health and retry.");
      if (response.headers.get("content-type")?.includes("text/event-stream")) {
        await consumeSse(response, (eventName, payload) => {
          if (eventName === "status") setStatus(String(payload.message ?? "Working…"));
          if (eventName === "answer") setMessages(current => [...current, { role: "assistant", content: String(payload.answer ?? ""), citations: payload.citations as Citation[] | undefined }]);
          if (eventName === "error") setError(String(payload.message ?? "The assistant could not answer."));
        });
      } else {
        const reply = await response.json() as Record<string, unknown>;
        if (reply.intent === "START_TRIAGE" && reply.confirmation_required) setPending({ claim_id: String(reply.selected_claim_id), thread_id: String(reply.thread_id), confirmation_token: String(reply.confirmation_token) });
        setMessages(current => [...current, { role: "assistant", content: String(reply.message ?? ""), citations: reply.citations as Citation[] | undefined }]);
      }
      setStatus("");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "The assistant could not complete this request.");
    } finally {
      setBusy(false);
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void send(question.trim());
  }

  return <div className="chat-widget-root">
    {open && <section className="chat-widget-panel" aria-label="Claim assistant"><header className="chat-widget-header"><div><h2>Claim assistant</h2><p>{selectedClaim ? `${selectedClaim.claim_id} · ${selectedClaim.product}` : "General assistance"}</p></div><button type="button" onClick={() => setOpen(false)} aria-label="Close chat">×</button></header>
      <div className="chat-widget-messages" aria-live="polite">{messages.length === 0 && <p className="chat-widget-welcome">Ask about policy terms, or select a claim for claim-specific information and triage.</p>}{messages.map((message, index) => <div key={`${message.role}-${index}`} className={`chat-widget-message ${message.role}`}><p>{message.content}</p>{message.citations?.map(citation => <details key={citation.clause_id}><summary>{citation.clause_id} · {citation.title}</summary><p>{citation.text}</p></details>)}</div>)}</div>
      {busy && <p className="chat-widget-status" role="status">{status}</p>}{error && <p className="chat-widget-error" role="alert">{error}</p>}
      {pending && <div className="chat-widget-confirm"><span>Start triage for {pending.claim_id}?</span><button type="button" disabled={busy} onClick={() => void send("confirm triage")}>Confirm</button></div>}
      <form className="chat-widget-form" onSubmit={submit}><input aria-label="Ask about this claim" value={question} onChange={event => setQuestion(event.target.value)} maxLength={1000} disabled={busy} placeholder="Type a question or action…" /><button type="submit" aria-label="Send question" disabled={busy || !question.trim()}>Send</button></form>
    </section>}
    <button type="button" className="chat-widget-launcher" onClick={() => setOpen(value => !value)} aria-label={open ? "Close chat" : "Open chat"} aria-expanded={open}><span className="chat-launcher-icon" aria-hidden="true" /></button>
  </div>;
}

export default App;