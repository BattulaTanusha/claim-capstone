import { afterEach, describe, expect, it, vi } from "vitest";
import { setAccessToken } from "../auth/token";
import { cancelAgent, createChatSession, readSSE, streamAgent, streamChat } from "./sse";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  setAccessToken(null);
});

function streamResponse(text: string): Response {
  const bytes = new TextEncoder().encode(text);
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      controller.enqueue(bytes.slice(0, 17));
      controller.enqueue(bytes.slice(17));
      controller.close();
    },
  });
  return new Response(body, {
    headers: { "Content-Type": "text/event-stream" },
  });
}

describe("readSSE", () => {
  it("buffers partial frames and yields named events", async () => {
    const response = streamResponse(
      'event: token\r\ndata: {"text":"first"}\r\n\r\nevent: token\r\ndata: {"text":"second"}\r\n\r\n',
    );
    const events = [];
    for await (const event of readSSE(
      response.body as ReadableStream<Uint8Array>,
      new AbortController().signal,
    )) {
      events.push(event);
    }

    expect(events).toEqual([
      { event: "token", data: '{"text":"first"}' },
      { event: "token", data: '{"text":"second"}' },
    ]);
  });

  it("joins multiple data lines and parses a trailing event at stream completion", async () => {
    const response = streamResponse(
      'event: note\ndata: first line\ndata: second line\n\nevent: trailing\ndata: complete',
    );
    const events = [];
    for await (const event of readSSE(
      response.body as ReadableStream<Uint8Array>,
      new AbortController().signal,
    )) {
      events.push(event);
    }
    expect(events).toEqual([
      { event: "note", data: "first line\nsecond line" },
      { event: "trailing", data: "complete" },
    ]);
  });

  it("releases a stalled reader when the request is aborted", async () => {
    const response = new Response(new ReadableStream<Uint8Array>());
    const controller = new AbortController();
    const iterator = readSSE(
      response.body as ReadableStream<Uint8Array>,
      controller.signal,
    );
    const pending = iterator.next();
    controller.abort();

    await expect(pending).resolves.toEqual({ done: true, value: undefined });
  });
});

describe("streamChat", () => {
  it("renders tokens from an SSE response and requires a done event", async () => {
    setAccessToken("stream-token");
    const sources = [
      { n: 1, doc_id: "kb:vpn", title: "VPN", quote: "Use the VPN profile." },
    ];
    const fetch = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      expect(new Headers(init?.headers).get("Authorization")).toBe(
        "Bearer stream-token",
      );
      return streamResponse(
        'event: status\ndata: {"status":"started"}\n\n' +
          `event: sources\ndata: ${JSON.stringify({ sources })}\n\n` +
          'event: token\ndata: {"text":"Hello "}\n\n' +
          'event: token\ndata: {"text":"Atlas"}\n\n' +
          `event: done\ndata: ${JSON.stringify({ status: "complete", citations: sources })}\n\n`,
      );
    });
    vi.stubGlobal(
      "fetch",
      fetch,
    );
    const tokens: string[] = [];
    const receivedSources: typeof sources = [];

    const citations = await streamChat(
      { message: "Say hello to the support team", session_id: "session-uuid" },
      new AbortController().signal,
      (token) => tokens.push(token),
      (items) => receivedSources.push(...items),
    );

    expect(tokens).toEqual(["Hello ", "Atlas"]);
    expect(receivedSources).toEqual(sources);
    expect(citations).toEqual(sources);
    expect(fetch).toHaveBeenCalledOnce();
  });

  it("creates an authenticated chat session", async () => {
    setAccessToken("stream-token");
    const fetch = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      expect(init?.method).toBe("POST");
      expect(new Headers(init?.headers).get("Authorization")).toMatch(/^Bearer /);
      return new Response(JSON.stringify({ session_id: "session-uuid" }), {
        status: 201,
        headers: { "Content-Type": "application/json" },
      });
    });
    vi.stubGlobal("fetch", fetch);

    await expect(createChatSession(new AbortController().signal)).resolves.toBe(
      "session-uuid",
    );
    expect(fetch).toHaveBeenCalledWith(
      expect.stringMatching(/\/chat\/session$/),
      expect.any(Object),
    );
  });

  it("does not retry 4xx responses", async () => {
    const fetch = vi.fn(async () =>
      new Response(JSON.stringify({ detail: "Invalid message." }), {
        status: 422,
        headers: { "Content-Type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetch);

    await expect(
      streamChat(
        { message: "Invalid input", session_id: "session-uuid" },
        new AbortController().signal,
        () => undefined,
      ),
    ).rejects.toMatchObject({
      kind: "client",
      status: 422,
      message: "Invalid message.",
    });
    expect(fetch).toHaveBeenCalledOnce();
  });

  it("reports a dropped stream that never sends done", async () => {
    const fetch = vi.fn(async () =>
      streamResponse('event: token\ndata: {"text":"Partial answer"}\n\n'),
    );
    vi.stubGlobal("fetch", fetch);
    const tokens: string[] = [];

    await expect(
      streamChat(
        { message: "Explain the VPN issue", session_id: "session-uuid" },
        new AbortController().signal,
        (token) => tokens.push(token),
      ),
    ).rejects.toMatchObject({
      kind: "network",
      message: "The connection closed before the answer completed.",
    });

    expect(tokens).toEqual(["Partial answer"]);
    expect(fetch).toHaveBeenCalledOnce();
  });

  it("rejects malformed JSON in a token frame without retrying", async () => {
    const fetch = vi.fn(async () =>
      streamResponse(
        "event: token\ndata: {not-json}\n\nevent: done\ndata: {}\n\n",
      ),
    );
    vi.stubGlobal("fetch", fetch);

    await expect(
      streamChat(
        { message: "Explain the VPN issue", session_id: "session-uuid" },
        new AbortController().signal,
        () => undefined,
      ),
    ).rejects.toMatchObject({
      kind: "server",
      message: "The answer stream contained invalid data.",
    });
    expect(fetch).toHaveBeenCalledOnce();
  });

  it("keeps tokens received before a network interruption", async () => {
    const fetch = vi.fn(async () => {
      let tokenSent = false;
      const body = new ReadableStream<Uint8Array>({
        pull(controller) {
          if (!tokenSent) {
            tokenSent = true;
            controller.enqueue(
              new TextEncoder().encode(
                'event: token\ndata: {"text":"Partial answer"}\n\n',
              ),
            );
          } else {
            controller.error(new TypeError("Connection reset."));
          }
        },
      });
      return new Response(body, {
        headers: { "Content-Type": "text/event-stream" },
      });
    });
    vi.stubGlobal("fetch", fetch);
    const tokens: string[] = [];

    await expect(
      streamChat(
        { message: "Explain the VPN issue", session_id: "session-uuid" },
        new AbortController().signal,
        (token) => tokens.push(token),
      ),
    ).rejects.toMatchObject({ kind: "network" });

    expect(tokens).toEqual(["Partial answer"]);
    expect(fetch).toHaveBeenCalledOnce();
  });
});

describe("streamAgent", () => {
  it("posts an authenticated new thread and dispatches graph and trace events", async () => {
    setAccessToken("agent-token");
    const fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      expect(String(input)).toMatch(/\/agent\/stream$/);
      expect(init?.method).toBe("POST");
      expect(JSON.parse(String(init?.body))).toEqual({
        goal: "Find the VPN setup",
        thread_id: "agent-thread-1",
      });
      expect(new Headers(init?.headers).get("Authorization")).toBe("Bearer agent-token");
      return streamResponse(
        'event: thread\ndata: {"thread_id":"agent-thread-1","resumed":false}\n\n' +
          'event: node\ndata: {"node":"agent","keys":["messages"]}\n\n' +
        'event: thought\ndata: {"n":1,"text":"Searching the knowledge base."}\n\n' +
          'event: step\ndata: {"n":1,"tool":"search_kb","args":{"query":"VPN"},"ok":true,"observation":"[1] kb:vpn | VPN setup | Install the client.","ms":4,"tokens":20}\n\n' +
          'event: answer\ndata: {"text":"Install the client [1]."}\n\n' +
          'event: stop\ndata: {"reason":"final","steps":1,"tokens":30}\n\n',
      );
    });
    vi.stubGlobal("fetch", fetch);
    const events: unknown[] = [];

    await streamAgent(
      { goal: "Find the VPN setup", thread_id: "agent-thread-1" },
      new AbortController().signal,
      (event) => events.push(event),
    );

    expect(events.map((event) => (event as { event: string }).event)).toEqual([
      "thread", "node", "thought", "step", "answer", "stop",
    ]);
    expect(fetch).toHaveBeenCalledOnce();
  });

  it("rejects malformed or incomplete event data", async () => {
    const fetch = vi.fn(async () => streamResponse(
      'event: step\ndata: {"n":1,"tool":"search_kb"}\n\n',
    ));
    vi.stubGlobal("fetch", fetch);

    await expect(
      streamAgent({ goal: "Find a source", thread_id: "resume-test" }, new AbortController().signal, () => undefined),
    ).rejects.toMatchObject({ kind: "server", message: "The agent stream contained invalid data." });
  });

  it("requires a stop event unless the request is aborted", async () => {
    const fetch = vi.fn(async () => streamResponse(
      'event: answer\ndata: {"text":"Partial answer"}\n\n',
    ));
    vi.stubGlobal("fetch", fetch);

    await expect(
      streamAgent({ goal: "Find a source", thread_id: "resume-test" }, new AbortController().signal, () => undefined),
    ).rejects.toMatchObject({ kind: "network", message: "The agent stream ended before a stop event." });
  });

  it("surfaces connection failures as network errors", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => { throw new TypeError("Connection reset."); }));

    await expect(
      streamAgent({ goal: "Find a source", thread_id: "resume-test" }, new AbortController().signal, () => undefined),
    ).rejects.toMatchObject({ kind: "network", message: "Connection reset." });
  });

  it("posts only the existing thread ID when resuming and accepts interruption", async () => {
    const fetch = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      expect(JSON.parse(String(init?.body))).toEqual({ thread_id: "resume-test" });
      return streamResponse(
        'event: thread\ndata: {"thread_id":"resume-test","resumed":true}\n\n' +
          'event: interrupt\ndata: {"thread_id":"resume-test","payload":{"reason":"paused"}}\n\n',
      );
    });
    vi.stubGlobal("fetch", fetch);
    const events: unknown[] = [];

    await streamAgent({ thread_id: "resume-test" }, new AbortController().signal, (event) => events.push(event));

    expect(events.map((event) => (event as { event: string }).event)).toEqual(["thread", "interrupt"]);
    expect(fetch).toHaveBeenCalledOnce();
  });

  it("sends authenticated backend cancellation with the thread ID", async () => {
    setAccessToken("agent-token");
    const fetch = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      expect(String(_input)).toMatch(/\/agent\/cancel$/);
      expect(init?.method).toBe("POST");
      expect(JSON.parse(String(init?.body))).toEqual({ thread_id: "resume-test" });
      expect(new Headers(init?.headers).get("Authorization")).toBe("Bearer agent-token");
      return new Response(JSON.stringify({ thread_id: "resume-test", status: "cancelled", resumable: true }), {
        status: 202,
        headers: { "Content-Type": "application/json" },
      });
    });
    vi.stubGlobal("fetch", fetch);

    await expect(cancelAgent("resume-test")).resolves.toEqual({ status: "cancelled", resumable: true });
    expect(fetch).toHaveBeenCalledOnce();
  });
});
