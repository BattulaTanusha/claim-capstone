import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { setAccessToken } from "../auth/token";
import { AuthProvider } from "../auth/AuthContext";
import { TeamPanel } from "./TeamPanel";

const threadId = "team-thread-1";
const draft = "Please enable UDP 500 and 4500 to restore the VPN connection.";
const approval = {
  action_type: "crm.create_note",
  ticket_id: "T-1042",
  action_summary: "Add a customer note to ticket T-1042",
  draft,
  supporting_evidence: [{ by: "researcher", text: "The VPN requires UDP 500 and 4500." }],
  thread_id: threadId,
};

function sse(events: Array<[string, unknown]>): Response {
  const body = events
    .map(([event, data]) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`)
    .join("");
  return new Response(body, {
    status: 200,
    headers: { "Content-Type": "text/event-stream" },
  });
}

function pendingStream(): Response {
  return sse([
    ["thread", { thread_id: threadId, resumed: false }],
    ["node", { node: "researcher", keys: ["notes"] }],
    ["note", { by: "researcher", text: "The VPN requires UDP 500 and 4500." }],
    ["interrupt", { thread_id: threadId, payload: approval }],
  ]);
}

function stoppedStream(
  status: "written" | "rejected",
  answer = "Workflow finished.",
): Response {
  return sse([
    ["thread", { thread_id: threadId, resumed: true }],
    [
      "stop",
      {
        reason: status,
        answer,
        tokens: 42,
        hops: 5,
        agent_tokens: { researcher: 8, resolver: 10, writer: 12 },
        agent_runs: { researcher: 1, resolver: 1, writer: 1 },
        status,
      },
    ],
  ]);
}

function jsonResponse(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function renderPanel() {
  return render(
    <AuthProvider>
      <TeamPanel />
    </AuthProvider>,
  );
}

async function startTeam(fetchMock: ReturnType<typeof vi.fn>) {
  renderPanel();
  fireEvent.change(screen.getByRole("textbox", { name: "What should the team investigate?" }), {
    target: { value: "Investigate ticket T-1042 and prepare a customer response." },
  });
  fireEvent.click(screen.getByRole("button", { name: "Start team workflow" }));
  await screen.findByRole("region", { name: "Human approval" });
  expect(fetchMock).toHaveBeenCalledWith(
    expect.stringMatching(/\/team\/stream$/),
    expect.objectContaining({ method: "POST" }),
  );
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  setAccessToken(null);
  window.sessionStorage.clear();
});

describe("TeamPanel", () => {
  it("starts a team workflow and approves the pending draft", async () => {
    setAccessToken("test-token");
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(pendingStream())
      .mockResolvedValueOnce(stoppedStream("written", "Note added to T-1042."));
    vi.stubGlobal("fetch", fetchMock);
    await startTeam(fetchMock);

    fireEvent.click(screen.getByRole("button", { name: "Approve" }));
    expect(await screen.findByRole("heading", { name: "Workflow result" })).toBeInTheDocument();
    expect(screen.getByText("Note added to T-1042.")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      expect.stringMatching(new RegExp(`/team/${threadId}/resume$`)),
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ decision: "approve" }),
        headers: expect.objectContaining({ Authorization: "Bearer test-token" }),
      }),
    );
    expect(screen.getAllByRole("status").some((element) =>
      element.textContent?.includes("Completed"),
    )).toBe(true);
  });

  it("submits an edited customer response for approval", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(pendingStream())
      .mockResolvedValueOnce(stoppedStream("written", "Edited note saved."));
    vi.stubGlobal("fetch", fetchMock);
    await startTeam(fetchMock);

    fireEvent.click(screen.getByRole("button", { name: "Edit & Approve" }));
    fireEvent.change(screen.getByRole("textbox", { name: "Edit customer response" }), {
      target: { value: "Please enable the required VPN ports and reconnect." },
    });
    fireEvent.click(screen.getByRole("button", { name: "Confirm edit & approve" }));

    await screen.findByText("Edited note saved.");
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      expect.stringMatching(/\/resume$/),
      expect.objectContaining({
        body: JSON.stringify({
          decision: "edit_and_approve",
          draft: "Please enable the required VPN ports and reconnect.",
        }),
      }),
    );
  });

  it("submits a rejection with the collected reason and displays the result", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(pendingStream())
      .mockResolvedValueOnce(stoppedStream("rejected", "Nothing was written: rejected."));
    vi.stubGlobal("fetch", fetchMock);
    await startTeam(fetchMock);

    fireEvent.click(screen.getByRole("button", { name: "Reject" }));
    fireEvent.change(screen.getByRole("textbox", { name: "Rejection reason" }), {
      target: { value: "Please verify the proposed fix first." },
    });
    fireEvent.click(screen.getByRole("button", { name: "Confirm rejection" }));

    expect(await screen.findByRole("heading", { name: "Request rejected" })).toBeInTheDocument();
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      expect.stringMatching(/\/resume$/),
      expect.objectContaining({
        body: JSON.stringify({
          decision: "reject",
          reason: "Please verify the proposed fix first.",
        }),
      }),
    );
  });

  it("recovers the pending approval from session thread ID after refresh", async () => {
    window.sessionStorage.setItem("atlas-team-thread-id", threadId);
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(
        jsonResponse({
          thread_id: threadId,
          status: "awaiting_approval",
          notes: [{ by: "resolver", text: "Enable UDP ports 500 and 4500." }],
          answer: null,
          stop_reason: null,
          rejection_reason: null,
          hops: 4,
          tokens: 24,
        }),
      )
      .mockResolvedValueOnce(
        jsonResponse({ thread_id: threadId, status: "awaiting_approval", payload: approval }),
      );
    vi.stubGlobal("fetch", fetchMock);

    renderPanel();

    expect(await screen.findByRole("region", { name: "Human approval" })).toBeInTheDocument();
    expect(screen.getByText("Enable UDP ports 500 and 4500.")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      expect.stringMatching(/\/status$/),
      expect.any(Object),
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      expect.stringMatching(/\/pending$/),
      expect.any(Object),
    );
  });

  it("shows a loading state while the approval is being recovered", async () => {
    window.sessionStorage.setItem("atlas-team-thread-id", threadId);
    let resolveStatus: (response: Response) => void = () => undefined;
    const pendingStatus = new Promise<Response>((resolve) => {
      resolveStatus = resolve;
    });
    const fetchMock = vi.fn()
      .mockReturnValueOnce(pendingStatus)
      .mockResolvedValueOnce(
        jsonResponse({ thread_id: threadId, status: "awaiting_approval", payload: approval }),
      );
    vi.stubGlobal("fetch", fetchMock);
    renderPanel();

    expect(screen.getByRole("status")).toHaveTextContent("Checking workflow status");
    resolveStatus(
      jsonResponse({
        thread_id: threadId,
        status: "awaiting_approval",
        notes: [],
        answer: null,
        stop_reason: null,
        rejection_reason: null,
        hops: 3,
        tokens: 20,
      }),
    );

    expect(await screen.findByRole("region", { name: "Human approval" })).toBeInTheDocument();
  });

  it("looks up backend status after an SSE disconnect instead of assuming failure", async () => {
    const incompleteStream = sse([
      ["thread", { thread_id: threadId, resumed: false }],
      ["note", { by: "researcher", text: "Ticket details retrieved." }],
    ]);
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(incompleteStream)
      .mockResolvedValueOnce(
        jsonResponse({
          thread_id: threadId,
          status: "completed",
          notes: [{ by: "researcher", text: "Ticket details retrieved." }],
          answer: "The ticket investigation is complete.",
          stop_reason: null,
          rejection_reason: null,
          hops: 2,
          tokens: 18,
        }),
      );
    vi.stubGlobal("fetch", fetchMock);

    renderPanel();
    fireEvent.change(screen.getByRole("textbox", { name: "What should the team investigate?" }), {
      target: { value: "Investigate ticket T-1042." },
    });
    fireEvent.click(screen.getByRole("button", { name: "Start team workflow" }));

    expect(await screen.findByText("The ticket investigation is complete.")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenNthCalledWith(2, expect.stringMatching(/\/status$/), expect.any(Object));
    expect(screen.getByRole("status")).toHaveTextContent("Completed");
  });

  it("shows API validation errors and keeps approval actions available", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(pendingStream())
      .mockResolvedValueOnce(
        jsonResponse({ detail: [{ msg: "The edited response is too short." }] }, 422),
      );
    vi.stubGlobal("fetch", fetchMock);
    await startTeam(fetchMock);

    fireEvent.click(screen.getByRole("button", { name: "Approve" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The edited response is too short.",
    );
    expect(screen.getByRole("button", { name: "Approve" })).toBeEnabled();
  });

  it("prevents duplicate approval submissions while the request is in flight", async () => {
    let resolveResume: (response: Response) => void = () => undefined;
    const delayedResume = new Promise<Response>((resolve) => {
      resolveResume = resolve;
    });
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(pendingStream())
      .mockReturnValueOnce(delayedResume);
    vi.stubGlobal("fetch", fetchMock);
    await startTeam(fetchMock);

    const approveButton = screen.getByRole("button", { name: "Approve" });
    fireEvent.click(approveButton);
    fireEvent.click(approveButton);

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Submitting…" }),
      ).toBeDisabled(),
    );
    resolveResume(stoppedStream("written"));
    await screen.findByRole("heading", { name: "Workflow result" });
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("refreshes status when another tab has already handled the approval", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(pendingStream())
      .mockResolvedValueOnce(jsonResponse({ detail: "No approval is pending" }, 409))
      .mockResolvedValueOnce(
        jsonResponse({
          thread_id: threadId,
          status: "rejected",
          notes: [],
          answer: "Nothing was written.",
          stop_reason: "rejected",
          rejection_reason: "Handled elsewhere",
          hops: 5,
          tokens: 40,
        }),
      );
    vi.stubGlobal("fetch", fetchMock);
    await startTeam(fetchMock);

    fireEvent.click(screen.getByRole("button", { name: "Approve" }));

    expect(await screen.findByRole("heading", { name: "Request rejected" })).toBeInTheDocument();
    expect(await screen.findByRole("alert")).toHaveTextContent("handled elsewhere");
  });

  it("signs out and reports expired authentication", async () => {
    setAccessToken("expired-token");
    const fetchMock = vi.fn().mockResolvedValueOnce(jsonResponse({ detail: "Unauthorized" }, 401));
    vi.stubGlobal("fetch", fetchMock);
    window.sessionStorage.setItem("atlas-team-thread-id", threadId);

    renderPanel();

    expect(await screen.findByRole("alert")).toHaveTextContent("session expired");
    expect(screen.getByRole("button", { name: "Check status" })).toBeInTheDocument();
  });
});
