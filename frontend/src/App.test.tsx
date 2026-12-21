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

describe("ClaimSense workspace", () => {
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
