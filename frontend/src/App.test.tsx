// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import App from "./App";
import "./styles.css";

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const claimList = [
  { claim_id: "CLM-1", product: "MOTOR", claim_type: "collision", claimed_amount: 25000, status: "open", incident_date: "2026-01-01", reported_date: "2026-01-02" },
  { claim_id: "CLM-2", product: "HOME", claim_type: "burst_pipe", claimed_amount: 18000, status: "under_review", incident_date: "2026-02-01", reported_date: "2026-02-03" },
];
const claimDetails = {
  claim: { ...claimList[0], policy_number: "POL-1", documents_received: ["repair_estimate"], claimant_statement: "Vehicle was damaged in a collision.", vehicle: { age_years: 2 }, estimate: { parts: 20000, labour: 5000 } },
  policy: { policy_number: "POL-1", product: "MOTOR", inception_date: "2025-01-01", expiry_date: "2027-01-01", sum_insured: 100000, deductible: 2500, currency: "INR" },
};
const dashboardData = {
  days: 7,
  timezone: "Asia/Kolkata",
  range: { start: "2026-06-01", end: "2026-06-07" },
  refreshed_at: "2026-06-07T12:00:00+05:30",
  kpis: { total_claims: 8, covered: 3, needs_info: 2, siu_referrals: 1, not_covered: 2 },
  approval_status: { approved: 2, pending_approval: 1, rejected: 0, awaiting_information: 2 },
  settlement_by_product: [{ product: "MOTOR", claimed_amount: 25000, approved_settlement_amount: 20000 }],
  daily_trend: [{ date: "2026-06-01", received: 2, completed: 1 }],
  decision_distribution: { covered: 3, not_covered: 2, needs_info: 2, siu_referrals: 1 },
  fraud_siu: { indicators: { a: 1, b: 0, c: 0 }, siu_referrals: 1, overlap_note: "Fraud indicator counts may overlap." },
  leakage: { available: false, completed_results: 0, potential_overpayment: 0, potential_underpayment: 0, other: 0, confirmed: null, confirmation_tracking_available: false },
};

describe("ClaimSense workspace", () => {
  it("opens a separate intelligence dashboard with real API aggregates", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/auth/login") return { ok: true, json: async () => ({ access_token: "test-token", user: { username: "handler" } }) };
      if (url === "/api/claims") return { ok: true, json: async () => claimList };
      if (url === "/api/health") return { ok: true, json: async () => ({ status: "ok" }) };
      if (url === "/api/dashboard/intelligence?days=7") return { ok: true, json: async () => dashboardData };
      throw new Error(`Unexpected request: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<App />);
    fireEvent.change(screen.getByLabelText("Username"), { target: { value: "handler" } });
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "secret" } });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    await screen.findByText("Open claims queue");
    fireEvent.click(screen.getByRole("button", { name: "Intelligence Dashboard" }));
    expect(await screen.findByRole("heading", { name: "Intelligence dashboard" })).toBeTruthy();
    expect(screen.getByText("Total claims received")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Potential leakage" })).toBeTruthy();
    expect(screen.getByText("Leakage analysis data is unavailable for this period.")).toBeTruthy();
    expect(fetchMock).toHaveBeenCalledWith("/api/dashboard/intelligence?days=7", expect.any(Object));
    fireEvent.change(screen.getByLabelText("Date range"), { target: { value: "15" } });
    expect(await screen.findByRole("heading", { name: "Intelligence dashboard" })).toBeTruthy();
    expect(fetchMock).toHaveBeenCalledWith("/api/dashboard/intelligence?days=15", expect.any(Object));
  });

  it("filters the queue and shows claim age", async () => {
    vi.stubGlobal("fetch", vi.fn()
      .mockResolvedValueOnce({ ok: true, json: async () => ({ access_token: "test-token", user: { username: "handler" } }) })
      .mockResolvedValueOnce({ ok: true, json: async () => claimList })
      .mockResolvedValueOnce({ ok: true, json: async () => ({ status: "ok" }) }));
    render(<App />);
    fireEvent.change(screen.getByLabelText("Username"), { target: { value: "handler" } });
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "secret" } });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    await screen.findByText("Open claims queue");
    await screen.findByRole("button", { name: /CLM-1/ });
    expect(screen.getByText("Age")).toBeTruthy();
    expect(screen.getAllByText(/\d+d/)).toHaveLength(claimList.length);
    fireEvent.change(screen.getByLabelText("Product"), { target: { value: "HOME" } });
    expect(screen.getByRole("button", { name: /CLM-2/ })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /CLM-1/ })).toBeNull();
  });

  it("shows handler approval only after an awaiting-approval triage decision", async () => {
    const encoder = new TextEncoder();
    const intelligence = {
      claim_id: "CLM-1",
      enabled: { leakage: true, relationship: true },
      core_triage_available: true,
      agents: {
        leakage: { task_id: "leak-task", status: "completed", error_code: null, result: {
          status: "completed", independently_calculated_payout: 22500,
          primary_payout: 20000, variance_amount: 2500, variance_type: "potential_underpayment",
          explanation: "The independent structured calculation differs from the primary payout; handler review is required.",
        } },
        relationship: { task_id: "relationship-task", status: "completed", error_code: null, result: {
          status: "completed",
          relationships: [
            { related_claim_id: "CLM-100112", product: "MOTOR", claim_type: "minor_damage", incident_date: "2026-08-18", is_historical: true, relationship_types: ["same_vehicle", "within_90_days"], matched_fields: ["vehicle.registration"], checked_fields: ["vehicle.registration", "policy_number", "customer_id"], unmatched_fields: ["policy_number", "customer_id"] },
            { related_claim_id: "CLM-100298", product: "MOTOR", claim_type: "windshield_damage", incident_date: "2026-10-05", is_historical: true, relationship_types: ["same_vehicle"], matched_fields: ["vehicle.registration"], checked_fields: ["vehicle.registration", "policy_number", "customer_id"], unmatched_fields: ["policy_number", "customer_id"] },
          ],
        } },
      },
    };
    const decisionStream = {
      read: vi.fn()
        .mockResolvedValueOnce({ value: encoder.encode('id: 1\nevent: decision\ndata: {"claim_id":"CLM-1","decision":"COVERED","payout_amount":20000,"primary_clause":"MOTOR-5.1","cited_clauses":["MOTOR-5.1"],"clause_evidence":[],"missing_documents":[],"fraud_indicators":[],"rationale":"Covered under the policy.","status":"awaiting_approval","payout_breakdown":{},"guard_codes":[],"thread_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","job_id":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","approval_version":"cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"}\n\nid: 2\nevent: approval_required\ndata: {"job_id":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"}\n\n'), done: false })
        .mockResolvedValueOnce({ value: undefined, done: true }),
    };
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/auth/login") return { ok: true, json: async () => ({ access_token: "test-token", user: { username: "handler" } }) };
      if (url === "/api/claims") return { ok: true, json: async () => claimList };
      if (url === "/api/health") return { ok: true, json: async () => ({ status: "ok" }) };
      if (url === "/api/claims/CLM-1") return { ok: true, json: async () => claimDetails };
      if (url === "/api/claims/CLM-1/intelligence") return { ok: true, json: async () => intelligence };
      if (url === "/api/claims/CLM-1/triage") return { ok: true, status: 202, json: async () => ({ job_id: "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", state: "QUEUED" }) };
      if (url === "/api/triage/jobs/bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb/events") return { ok: true, headers: { get: () => "text/event-stream" }, body: { getReader: () => decisionStream } };
      if (url === "/api/triage/jobs/bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb") return { ok: true, json: async () => ({ state: "AWAITING_APPROVAL", result: { claim_id: "CLM-1", decision: "COVERED", payout_amount: 20000, primary_clause: "MOTOR-5.1", cited_clauses: ["MOTOR-5.1"], clause_evidence: [], missing_documents: [], fraud_indicators: [], rationale: "Covered under the policy.", status: "awaiting_approval", payout_breakdown: {}, guard_codes: [], thread_id: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", job_id: "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", approval_version: "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc" } }) };
      throw new Error(`Unexpected request: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<App />);
    fireEvent.change(screen.getByLabelText("Username"), { target: { value: "handler" } });
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "secret" } });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    await screen.findByText("Open claims queue");
    fireEvent.click(await screen.findByRole("button", { name: /CLM-1/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Start triage" }));
    expect(await screen.findByRole("heading", { name: "Handler approval" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Approve recommendation" })).toBeTruthy();
    const leakageHeading = await screen.findByRole("heading", { name: "Claim Leakage Intelligence" });
    expect(leakageHeading).toBeTruthy();
    expect(screen.getByText("Independent payout")).toBeTruthy();
    expect(screen.getByText(/Handler review: verify the repair-cost details and settlement/)).toBeTruthy();
    const relationshipHeading = await screen.findByRole("heading", { name: "Claim Relationship Discovery" });
    expect(relationshipHeading).toBeTruthy();
    expect(leakageHeading.closest(".insight-card")?.parentElement).toBe(relationshipHeading.closest(".insight-card")?.parentElement);
    expect(screen.getByText("Related Claims Found")).toBeTruthy();
    expect(screen.getByText("2 historical claims are associated with the same vehicle registration.")).toBeTruthy();
    expect(screen.getAllByText("Same").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Not matched").length).toBeGreaterThan(0);
    expect(screen.getByText(/CLM-100112 – MOTOR, Minor Damage/)).toBeTruthy();
    expect(screen.getByText(/Review related claim records/)).toBeTruthy();
    expect(screen.queryByText("The handler-approved decision was recorded.")).toBeNull();
  });

  it("signs in, selects a claim, and displays a streamed policy answer", async () => {
    const encoder = new TextEncoder();
    const reader = {
      read: vi.fn()
        .mockResolvedValueOnce({ value: encoder.encode('event: status\ndata: {"message":"Retrieving relevant policy clauses"}\n\n'), done: false })
        .mockResolvedValueOnce({ value: encoder.encode('event: answer\ndata: {"answer":"The deductible applies.","citations":[{"clause_id":"MOTOR-5.1","title":"Settlement","text":"The deductible is applied."}]}\n\nevent: done\ndata: {}\n\n'), done: false })
        .mockResolvedValueOnce({ value: undefined, done: true }),
    };
    vi.stubGlobal("fetch", vi.fn()
      .mockResolvedValueOnce({ ok: true, json: async () => ({ access_token: "test-token", user: { username: "handler" } }) })
      .mockResolvedValueOnce({ ok: true, json: async () => claimList })
      .mockResolvedValueOnce({ ok: true, json: async () => ({ status: "ok" }) })
      .mockResolvedValueOnce({ ok: true, json: async () => claimDetails })
      .mockResolvedValueOnce({ ok: true, json: async () => ({
        enabled: { leakage: true, relationship: false },
        core_triage_available: true,
        agents: {
          leakage: { task_id: "task-1", status: "completed", error_code: null, result: {
            status: "completed", independently_calculated_payout: 22500,
            primary_payout: 20000, variance_amount: 2500, variance_type: "potential_underpayment",
          } },
          relationship: { task_id: null, status: "disabled", error_code: null, result: null },
        },
      }) })
      .mockResolvedValueOnce({ ok: true, headers: { get: () => "text/event-stream" }, body: { getReader: () => reader } }));
    render(<App />);
    expect(screen.getByText("ASTER")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Username"), { target: { value: "handler" } });
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "secret" } });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    await screen.findByText("Open claims queue");
    fireEvent.click(await screen.findByRole("button", { name: /CLM-1/ }));
    expect(await screen.findByText("Policy summary")).toBeTruthy();
    expect(screen.getByText("Documents checklist")).toBeTruthy();
    expect(screen.getByText("Vehicle was damaged in a collision.")).toBeTruthy();
    expect(await screen.findByText("Payout verification")).toBeTruthy();
    expect(screen.getByText("Potential Underpayment")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Open chat" }));
    expect(screen.getByRole("heading", { name: "Claim assistant" })).toBeTruthy();
    fireEvent.change(screen.getAllByRole("textbox", { name: "Ask about this claim" }).at(-1)!, { target: { value: "How does the deductible apply?" } });
    fireEvent.click(screen.getByRole("button", { name: "Send question" }));
    expect((await screen.findAllByText("The deductible applies.")).at(-1)).toBeTruthy();
    expect(screen.getAllByText("MOTOR-5.1 · Settlement").at(-1)).toBeTruthy();
    expect(screen.getByText("Claim details")).toBeTruthy();
  });

  it("requires an explicit chat confirmation before streaming triage", async () => {
    const encoder = new TextEncoder();
    const decisionStream = {
      read: vi.fn()
        .mockResolvedValueOnce({ value: encoder.encode('event: status\ndata: {"message":"Computing fraud indicators"}\n\nevent: decision\ndata: {"claim_id":"CLM-1","decision":"REFER_SIU","payout_amount":0,"primary_clause":"GEN-3.1","cited_clauses":["GEN-3.1"],"clause_evidence":[],"missing_documents":[],"fraud_indicators":["a","b"],"rationale":"Referral required.","status":"referred","payout_breakdown":{},"guard_codes":[],"thread_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}\n\nevent: done\ndata: {"status":"referred"}\n\n'), done: false })
        .mockResolvedValueOnce({ value: undefined, done: true }),
    };
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/auth/login") return { ok: true, json: async () => ({ access_token: "test-token", user: { username: "handler" } }) };
      if (url === "/api/claims") return { ok: true, json: async () => [{ claim_id: "CLM-1", product: "MOTOR", claim_type: "collision", claimed_amount: 25000, status: "open" }] };
      if (url === "/api/claims/CLM-1") return { ok: true, json: async () => claimDetails };
      if (url === "/api/chat") return { ok: true, headers: { get: () => "application/json" }, json: async () => ({ intent: "START_TRIAGE", confidence: 0.98, selected_claim_id: "CLM-1", requested_action: "start_triage", required_missing_information: [], confirmation_required: true, thread_id: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", confirmation_token: "bound-token", message: "Reply confirm triage to start." }) };
      return { ok: true, body: { getReader: () => decisionStream } };
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<App />);
    fireEvent.change(screen.getByLabelText("Username"), { target: { value: "handler" } });
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "secret" } });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    await screen.findByText("Open claims queue");
    fireEvent.click(await screen.findByRole("button", { name: /CLM-1/ }));
    fireEvent.click(screen.getByRole("button", { name: "Open chat" }));
    fireEvent.change(screen.getAllByRole("textbox", { name: "Ask about this claim" }).at(-1)!, { target: { value: "Start triage for my claim" } });
    fireEvent.click(screen.getByRole("button", { name: "Send question" }));
    expect((await screen.findAllByText("Reply confirm triage to start.")).at(-1)).toBeTruthy();
    fireEvent.change(screen.getAllByRole("textbox", { name: "Ask about this claim" }).at(-1)!, { target: { value: "confirm triage" } });
    fireEvent.click(screen.getByRole("button", { name: "Send question" }));
    expect((await screen.findAllByText(/Triage recommendation: Refer to SIU/)).at(-1)).toBeTruthy();
    expect(fetchMock).toHaveBeenCalledWith("/api/chat/confirm", expect.objectContaining({ method: "POST" }));
  });

  it("opens from the bottom-right launcher without selecting a claim", async () => {
    vi.stubGlobal("fetch", vi.fn()
      .mockResolvedValueOnce({ ok: true, json: async () => ({ access_token: "test-token", user: { username: "handler" } }) })
      .mockResolvedValueOnce({ ok: true, json: async () => claimList })
      .mockResolvedValueOnce({ ok: true, json: async () => ({ status: "ok" }) })
      .mockResolvedValueOnce({ ok: true, headers: { get: () => "application/json" }, json: async () => ({ intent: "CLARIFICATION_REQUIRED", message: "Select a claim to answer claim-specific questions." }) }));
    render(<App />);
    fireEvent.change(screen.getByLabelText("Username"), { target: { value: "handler" } });
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "secret" } });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    await screen.findByText("Open claims queue");
    fireEvent.click(screen.getByRole("button", { name: "Open chat" }));
    fireEvent.change(screen.getByRole("textbox", { name: "Ask about this claim" }), { target: { value: "Can you help me?" } });
    fireEvent.click(screen.getByRole("button", { name: "Send question" }));
    expect(await screen.findByText("Select a claim to answer claim-specific questions.")).toBeTruthy();
    expect(screen.getByRole("button", { name: /CLM-1/ })).toBeTruthy();
  });
});
