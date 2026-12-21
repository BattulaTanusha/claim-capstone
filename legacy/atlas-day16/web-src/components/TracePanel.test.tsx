import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { setAccessToken } from "../auth/token";
import { TracePanel } from "./TracePanel";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  setAccessToken(null);
});

function streamResponse(text: string): Response {
  return new Response(text, {
    status: 200,
    headers: { "Content-Type": "text/event-stream" },
  });
}

function enterGoal(goal = "Find VPN setup") {
  fireEvent.change(screen.getByRole("textbox", { name: "Ask the agent" }), {
    target: { value: goal },
  });
  fireEvent.click(screen.getByRole("button", { name: "Run" }));
}

describe("TracePanel", () => {
  it("renders progressive tool results, sources, and the final summary", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => streamResponse(
      'event: thought\ndata: {"n":1,"text":"Searching published guidance."}\n\n' +
      'event: step\ndata: {"n":1,"tool":"search_kb","args":{"query":"VPN"},"ok":true,"observation":"[1] kb:vpn#1 | VPN setup | Install from Software Center.","ms":8,"tokens":20}\n\n' +
      'event: step\ndata: {"n":2,"tool":"lookup_ticket","args":{"ticket_id":"T-1042"},"ok":false,"observation":"Ticket not found.","ms":2,"tokens":15}\n\n' +
      'event: answer\ndata: {"text":"Install it from Software Center [1]."}\n\n' +
      'event: stop\ndata: {"reason":"final","steps":2,"tokens":40}\n\n',
    )));
    render(<TracePanel />);
    expect(screen.getByText("No agent run yet.")).toBeInTheDocument();
    enterGoal();

    expect(await screen.findByText("Searching published guidance.")).toBeInTheDocument();
    const citationLinks = await screen.findAllByRole("link", { name: "Source 1.1: VPN setup" });
    expect(citationLinks).toHaveLength(2);
    expect(screen.getByText("search kb")).toBeInTheDocument();
    expect(screen.getByText("lookup ticket")).toBeInTheDocument();
    expect(screen.getByText((_, element) => element?.tagName === "SPAN" && element.textContent?.includes("Failed") === true)).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Agent sources" })).toBeInTheDocument();
    expect(citationLinks[0]).toHaveAttribute("href", "#agent-step-1-source-1");
    expect(screen.getByText("Install from Software Center.")).toBeInTheDocument();
    expect(await screen.findByText("Run stopped: final · 2 steps · 40 tokens")).toBeInTheDocument();
  });

  it("keeps streamed steps when the user cancels", async () => {
    const calls: string[] = [];
    let streamSignal: AbortSignal | undefined;
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      calls.push(String(input).endsWith("/agent/cancel") ? "cancel" : "stream");
      if (String(input).endsWith("/agent/cancel")) {
        return new Response(JSON.stringify({ status: "cancelled", resumable: true }), {
          status: 202,
          headers: { "Content-Type": "application/json" },
        });
      }
      streamSignal = init?.signal as AbortSignal | undefined;
      const body = new ReadableStream<Uint8Array>({
        start(controller) {
          controller.enqueue(new TextEncoder().encode(
            'event: step\ndata: {"n":1,"tool":"calculator","args":{"expression":"2+2"},"ok":true,"observation":"4","ms":1,"tokens":4}\n\n',
          ));
          init?.signal?.addEventListener("abort", () => {
            controller.error(new DOMException("Aborted", "AbortError"));
          }, { once: true });
        },
      });
      return new Response(body, { headers: { "Content-Type": "text/event-stream" } });
    }));
    render(<TracePanel />);
    enterGoal("Calculate two plus two");

    expect(await screen.findByText("4", { selector: "p" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Stop" }));
    expect(await screen.findByText("Stopped by you · 1 step")).toBeInTheDocument();
    expect(screen.getByText("calculator")).toBeInTheDocument();
    expect(screen.queryByText(/tokens/)).not.toBeInTheDocument();
    expect(calls).toEqual(["stream", "cancel"]);
    expect(streamSignal?.aborted).toBe(true);
    await waitFor(() => expect(screen.getByRole("button", { name: "Run" })).toBeEnabled());
  });

  it("retains the thread after disconnect and resumes without a goal or duplicate steps", async () => {
    let threadId = "";
    let streamRequests = 0;
    const step = 'event: step\ndata: {"n":1,"tool":"calculator","args":{"expression":"2+2"},"ok":true,"observation":"4","ms":1,"tokens":4}\n\n';
    const fetch = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      const request = JSON.parse(String(init?.body)) as Record<string, string>;
      streamRequests += 1;
      if (streamRequests === 1) {
        expect(request.goal).toBe("Calculate two plus two");
        expect(request.thread_id).toMatch(/^[A-Za-z0-9_-]{1,64}$/);
        threadId = request.thread_id;
        return streamResponse(
          `event: thread\ndata: ${JSON.stringify({ thread_id: threadId, resumed: false })}\n\n` +
          'event: thought\ndata: {"n":1,"text":"Calculating."}\n\n' + step,
        );
      }
      expect(request).toEqual({ thread_id: threadId });
      return streamResponse(
        `event: thread\ndata: ${JSON.stringify({ thread_id: threadId, resumed: true })}\n\n` +
        step +
        'event: answer\ndata: {"text":"The result is 4."}\n\n' +
        'event: stop\ndata: {"reason":"final","steps":1,"tokens":4}\n\n',
      );
    });
    vi.stubGlobal("fetch", fetch);
    render(<TracePanel />);

    enterGoal("Calculate two plus two");
    expect(await screen.findByLabelText("Current agent thread")).toHaveTextContent("Disconnected · checkpoint retained");
    expect(screen.getByLabelText("Current agent thread")).toHaveTextContent(threadId);
    expect(screen.getByRole("button", { name: "Resume" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Resume" }));

    expect(await screen.findByText("The result is 4.")).toBeInTheDocument();
    expect(await screen.findByText("Run stopped: final · 1 step · 4 tokens")).toBeInTheDocument();
    expect(screen.getByRole("list", { name: "Tool trace" }).querySelectorAll("li")).toHaveLength(1);
    expect(screen.getByLabelText("Current agent thread")).toHaveTextContent("Resumed execution");
    expect(fetch).toHaveBeenCalledTimes(2);
  });

  it("marks an explicit interrupt resumable without treating stream completion as final", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => streamResponse(
      'event: thread\ndata: {"thread_id":"paused-thread","resumed":false}\n\n' +
      'event: interrupt\ndata: {"thread_id":"paused-thread","payload":{"reason":"approval"}}\n\n',
    )));
    render(<TracePanel />);
    enterGoal("Check this request");

    expect(await screen.findByLabelText("Current agent thread")).toHaveTextContent("Interrupted · ready to resume");
    expect(screen.getByRole("button", { name: "Resume" })).toBeEnabled();
    expect(screen.queryByText(/Run stopped:/)).not.toBeInTheDocument();
  });

  it("keeps partial tool evidence and displays the repeated-call stop reason", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => streamResponse(
      'event: step\ndata: {"n":1,"tool":"calculator","args":{"expression":"2+2"},"ok":true,"observation":"4","ms":1,"tokens":10}\n\n' +
      'event: answer\ndata: {"text":"I stopped after the same calculation repeated."}\n\n' +
      'event: stop\ndata: {"reason":"repeated_call","steps":3,"tokens":40}\n\n',
    )));
    render(<TracePanel />);
    enterGoal("Calculate the value");

    expect(await screen.findByText("4", { selector: "p" })).toBeInTheDocument();
    expect(await screen.findByText("Run stopped: repeated_call · 3 steps · 40 tokens")).toBeInTheDocument();
    expect(screen.getByText("calculator")).toBeInTheDocument();
  });

  it("shows malformed-stream and connection errors accessibly", async () => {
    const fetch = vi.fn()
      .mockResolvedValueOnce(streamResponse('event: step\ndata: {"tool":"missing fields"}\n\n'))
      .mockRejectedValueOnce(new TypeError("Connection reset."));
    vi.stubGlobal("fetch", fetch);
    render(<TracePanel />);

    enterGoal("Search for VPN");
    expect(await screen.findByRole("alert")).toHaveTextContent("The agent stream contained invalid data.");
    enterGoal("Search for VPN again");
    expect(await screen.findByRole("alert")).toHaveTextContent("Connection reset.");
    expect(fetch).toHaveBeenCalledTimes(2);
  });

  it("reports progressive waiting while the connection is opening", async () => {
    let releaseResponse: (response: Response) => void = () => undefined;
    vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>((resolve) => {
      releaseResponse = resolve;
    })));
    render(<TracePanel />);
    enterGoal("Search for VPN");
    expect(screen.getByRole("status")).toHaveTextContent("Agent executing");

    await act(async () => releaseResponse(streamResponse(
      'event: answer\ndata: {"text":"Found it."}\n\n' +
      'event: stop\ndata: {"reason":"final","steps":0,"tokens":5}\n\n',
    )));
    expect(await screen.findByText("Found it.")).toBeInTheDocument();
  });
});
