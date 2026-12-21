import type { paths } from "./schema";
import { API_BASE_URL, ApiError, type ApiErrorKind } from "./client";
import { getAccessToken } from "../auth/token";

export type ChatStreamRequest =
  paths["/chat/stream"]["post"]["requestBody"]["content"]["application/json"];
export type ChatSource = { n: number; doc_id: string; title: string; quote: string };
export type AgentTraceEvent =
  | { event: "thread"; data: { thread_id: string; resumed: boolean } }
  | { event: "node"; data: { node: string; keys: string[] } }
  | { event: "thought"; data: { n: number; text: string } }
  | {
      event: "step";
      data: {
        n: number;
        tool: string;
        args: unknown;
        ok: boolean;
        observation: string;
        ms: number;
        tokens: number;
      };
    }
  | { event: "answer"; data: { text: string } }
  | {
      event: "stop";
      data: { reason: string; steps: number; tokens: number };
    }
  | { event: "interrupt"; data: { thread_id: string; payload: unknown } };

export type AgentStreamRequest =
  | { goal: string; thread_id: string }
  | { thread_id: string };

export type TeamApprovalPayload = {
  action_type: string;
  ticket_id: string;
  action_summary: string;
  draft: string;
  supporting_evidence: { by: string; text: string }[];
  thread_id: string;
};

export type TeamNote = { by: string; text: string };

export type TeamWorkflowStatus =
  | "running"
  | "awaiting_approval"
  | "completed"
  | "rejected"
  | "failed"
  | "interrupted";

export type TeamStatusResponse = {
  thread_id: string;
  status: TeamWorkflowStatus;
  notes?: TeamNote[];
  answer?: string | null;
  stop_reason?: string | null;
  rejection_reason?: string | null;
  hops?: number;
  tokens?: number;
};

export type TeamStartRequest = { goal: string; thread_id: string };
export type TeamResumeRequest = {
  thread_id: string;
  decision: "approve" | "edit_and_approve" | "reject";
  draft?: string;
  reason?: string;
};

export type TeamStreamEvent =
  | { event: "thread"; data: { thread_id: string; resumed: boolean } }
  | { event: "node"; data: { node: string; keys: string[] } }
  | { event: "note"; data: TeamNote }
  | { event: "interrupt"; data: { thread_id: string; payload: TeamApprovalPayload } }
  | {
      event: "stop";
      data: {
        reason: string;
        answer: string;
        tokens: number;
        hops: number;
        agent_tokens: Record<string, number>;
        agent_runs: Record<string, number>;
        status: string;
      };
    };

type StreamEvent = {
  event: string;
  data: string;
};

function parseFrame(frame: string): StreamEvent | null {
  let event = "message";
  const data: string[] = [];

  for (const line of frame.split(/\r?\n/)) {
    if (!line || line.startsWith(":")) {
      continue;
    }
    const separator = line.indexOf(":");
    const field = separator < 0 ? line : line.slice(0, separator);
    const value = separator < 0 ? "" : line.slice(separator + 1).replace(/^ /, "");
    if (field === "event") {
      event = value;
    } else if (field === "data") {
      data.push(value);
    }
  }

  return data.length ? { event, data: data.join("\n") } : null;
}

export async function* readSSE(
  body: ReadableStream<Uint8Array>,
  signal: AbortSignal,
): AsyncGenerator<StreamEvent> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let completed = false;
  const cancelReader = () => {
    void reader.cancel(signal.reason).catch(() => undefined);
  };
  signal.addEventListener("abort", cancelReader, { once: true });

  try {
    while (true) {
      if (signal.aborted) {
        throw signal.reason;
      }
      const { done, value } = await reader.read();
      if (done) {
        completed = true;
        buffer += decoder.decode();
        break;
      }

      buffer += decoder.decode(value, { stream: true });
      while (true) {
        const boundary = /\r?\n\r?\n/.exec(buffer);
        if (!boundary || boundary.index === undefined) {
          break;
        }
        const frame = buffer.slice(0, boundary.index);
        buffer = buffer.slice(boundary.index + boundary[0].length);
        const parsed = parseFrame(frame);
        if (parsed) {
          yield parsed;
        }
      }
    }

    const trailing = parseFrame(buffer);
    if (trailing) {
      yield trailing;
    }
  } finally {
    signal.removeEventListener("abort", cancelReader);
    if (!completed) {
      await reader.cancel();
    }
    reader.releaseLock();
  }
}

function abortError(
  callerSignal: AbortSignal,
  timeoutSignal: AbortSignal,
): ApiError | null {
  if (callerSignal.aborted) {
    return new ApiError("aborted", "The request was cancelled.");
  }
  if (timeoutSignal.aborted) {
    return new ApiError("timeout", "The request timed out.");
  }
  return null;
}

function delay(milliseconds: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const timeoutId = window.setTimeout(() => {
      signal.removeEventListener("abort", onAbort);
      resolve();
    }, milliseconds);

    function onAbort() {
      window.clearTimeout(timeoutId);
      reject(signal.reason);
    }

    if (signal.aborted) {
      onAbort();
    } else {
      signal.addEventListener("abort", onAbort, { once: true });
    }
  });
}

async function responseError(response: Response): Promise<ApiError> {
  let detail: unknown;
  try {
    detail = await response.json();
  } catch {
    detail = undefined;
  }
  let message = `Request failed with status ${response.status}.`;
  if (typeof detail === "object" && detail !== null && "detail" in detail) {
    if (typeof detail.detail === "string") {
      message = detail.detail;
    } else if (Array.isArray(detail.detail)) {
      message = detail.detail
        .map((item) => {
          const entry = record(item);
          return entry && typeof entry.msg === "string"
            ? entry.msg
            : "The request was invalid.";
        })
        .join(" ");
    }
  }
  const kind: ApiErrorKind = response.status < 500 ? "client" : "server";
  return new ApiError(kind, message, response.status, detail);
}

export async function createChatSession(signal: AbortSignal): Promise<string> {
  let response: Response;
  try {
    const token = getAccessToken();
    response = await fetch(`${API_BASE_URL.replace(/\/$/, "")}/chat/session`, {
      method: "POST",
      headers: token ? { Authorization: "Bearer " + token } : {},
      signal,
    });
  } catch (error) {
    if (signal.aborted) {
      throw new ApiError("aborted", "The request was cancelled.");
    }
    throw new ApiError(
      "network",
      error instanceof Error ? error.message : "The network request failed.",
    );
  }
  if (!response.ok) {
    throw await responseError(response);
  }
  let payload: unknown;
  try {
    payload = await response.json();
  } catch {
    throw new ApiError("server", "The server returned an invalid session.");
  }
  if (
    typeof payload !== "object" ||
    payload === null ||
    !("session_id" in payload) ||
    typeof payload.session_id !== "string"
  ) {
    throw new ApiError("server", "The server returned an invalid session.");
  }
  return payload.session_id;
}

export async function streamChat(
  request: ChatStreamRequest,
  signal: AbortSignal,
  onToken: (token: string) => void,
  onSources: (sources: ChatSource[]) => void = () => undefined,
): Promise<ChatSource[]> {
  const timeoutController = new AbortController();
  const timeoutId = window.setTimeout(
    () => timeoutController.abort(new DOMException("Request timed out.", "TimeoutError")),
    60_000,
  );
  const combinedSignal = AbortSignal.any([signal, timeoutController.signal]);
  let response: Response | undefined;
  let done = false;
  let citations: ChatSource[] = [];

  try {
    for (let attempt = 0; attempt < 3; attempt += 1) {
      try {
        const headers = new Headers({
          "Content-Type": "application/json",
          Accept: "text/event-stream",
        });
        const token = getAccessToken();
        if (token) {
          headers.set("Authorization", "Bearer " + token);
        }
        response = await fetch(
          `${API_BASE_URL.replace(/\/$/, "")}/chat/stream`,
          {
            method: "POST",
            headers,
            body: JSON.stringify(request),
            signal: combinedSignal,
          },
        );
      } catch (error) {
        const aborted = abortError(signal, timeoutController.signal);
        if (aborted) {
          throw aborted;
        }
        if (attempt === 2) {
          throw new ApiError(
            "network",
            error instanceof Error ? error.message : "The network request failed.",
          );
        }
        await delay(
          Math.min(1000 * 2 ** attempt, 10_000) * (0.5 + Math.random()),
          combinedSignal,
        );
        continue;
      }

      if (response.ok) {
        break;
      }

      const error = await responseError(response);
      if (error.kind !== "server" || attempt === 2) {
        throw error;
      }
      await response.body?.cancel();
      await delay(
        Math.min(1000 * 2 ** attempt, 10_000) * (0.5 + Math.random()),
        combinedSignal,
      );
    }

    if (!response?.ok || !response.body) {
      throw new ApiError("network", "The server returned no answer stream.");
    }

    const contentType = response.headers.get("content-type") ?? "";
    if (!contentType.includes("text/event-stream")) {
      throw new ApiError("server", "The server did not return an event stream.");
    }

    for await (const event of readSSE(response.body, combinedSignal)) {
      if (event.event === "token") {
        let payload: unknown;
        try {
          payload = JSON.parse(event.data);
        } catch {
          throw new ApiError("server", "The answer stream contained invalid data.");
        }
        if (
          typeof payload === "object" &&
          payload !== null &&
          "text" in payload &&
          typeof payload.text === "string"
        ) {
          onToken(payload.text);
        }
      } else if (event.event === "sources") {
        let payload: unknown;
        try {
          payload = JSON.parse(event.data);
        } catch {
          throw new ApiError("server", "The source event contained invalid data.");
        }
        if (
          typeof payload !== "object" ||
          payload === null ||
          !("sources" in payload) ||
          !Array.isArray(payload.sources) ||
          !payload.sources.every(isChatSource)
        ) {
          throw new ApiError("server", "The source event contained invalid data.");
        }
        onSources(payload.sources);
      } else if (event.event === "error") {
        let payload: unknown;
        try {
          payload = JSON.parse(event.data);
        } catch {
          throw new ApiError("server", "The answer stream failed.");
        }
        if (
          typeof payload !== "object" ||
          payload === null ||
          !("message" in payload) ||
          typeof payload.message !== "string"
        ) {
          throw new ApiError("server", "The answer stream failed.");
        }
        const kind =
          "kind" in payload && payload.kind === "timeout" ? "timeout" : "server";
        throw new ApiError(kind, payload.message);
      } else if (event.event === "done") {
        done = true;
        let payload: unknown;
        try {
          payload = JSON.parse(event.data);
        } catch {
          throw new ApiError("server", "The completion event contained invalid data.");
        }
        if (
          typeof payload === "object" &&
          payload !== null &&
          "citations" in payload &&
          Array.isArray(payload.citations) &&
          payload.citations.every(isChatSource)
        ) {
          citations = payload.citations;
        }
      }
    }

    const aborted = abortError(signal, timeoutController.signal);
    if (aborted) {
      throw aborted;
    }
    if (!done) {
      throw new ApiError("network", "The connection closed before the answer completed.");
    }
    return citations;
  } catch (error) {
    const aborted = abortError(signal, timeoutController.signal);
    if (aborted) {
      throw aborted;
    }
    if (error instanceof ApiError) {
      throw error;
    }
    throw new ApiError(
      "network",
      error instanceof Error ? error.message : "The answer stream disconnected.",
    );
  } finally {
    window.clearTimeout(timeoutId);
  }
}

export async function streamAgent(
  request: AgentStreamRequest,
  signal: AbortSignal,
  onEvent: (event: AgentTraceEvent) => void,
): Promise<void> {
  let response: Response;
  try {
    const token = getAccessToken();
    response = await fetch(`${API_BASE_URL.replace(/\/$/, "")}/agent/stream`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "text/event-stream",
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
      body: JSON.stringify(request),
      signal,
    });
  } catch (error) {
    if (signal.aborted) {
      return;
    }
    throw new ApiError(
      "network",
      error instanceof Error ? error.message : "The network request failed.",
    );
  }
  if (!response.ok) {
    throw await responseError(response);
  }
  if (!response.body || !(response.headers.get("content-type") ?? "").includes("text/event-stream")) {
    throw new ApiError("server", "The agent did not return an event stream.");
  }

  let stopped = false;
  let interrupted = false;
  try {
    for await (const event of readSSE(response.body, signal)) {
      if (!["thread", "node", "thought", "step", "answer", "interrupt", "stop"].includes(event.event)) {
        continue;
      }
      let payload: unknown;
      try {
        payload = JSON.parse(event.data);
      } catch {
        throw new ApiError("server", "The agent stream contained invalid data.");
      }
      const traceEvent = parseAgentTraceEvent(event.event, payload);
      if (!traceEvent) {
        throw new ApiError("server", "The agent stream contained invalid data.");
      }
      onEvent(traceEvent);
      if (traceEvent.event === "stop") {
        stopped = true;
        break;
      }
      if (traceEvent.event === "interrupt") {
        interrupted = true;
      }
    }
  } catch (error) {
    if (signal.aborted) {
      return;
    }
    if (error instanceof ApiError) {
      throw error;
    }
    throw new ApiError(
      "network",
      error instanceof Error ? error.message : "The agent stream disconnected.",
    );
  }
  if (!signal.aborted && !stopped && !interrupted) {
    throw new ApiError("network", "The agent stream ended before a stop event.");
  }
}

export async function cancelAgent(
  threadId: string,
): Promise<{ status: "cancelled"; resumable: true }> {
  let response: Response;
  try {
    const token = getAccessToken();
    response = await fetch(`${API_BASE_URL.replace(/\/$/, "")}/agent/cancel`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
      body: JSON.stringify({ thread_id: threadId }),
    });
  } catch (error) {
    throw new ApiError(
      "network",
      error instanceof Error ? error.message : "The cancellation request failed.",
    );
  }
  if (!response.ok) {
    throw await responseError(response);
  }
  let payload: unknown;
  try {
    payload = await response.json();
  } catch {
    throw new ApiError("server", "The cancellation response was invalid.");
  }
  if (
    typeof payload !== "object" || payload === null ||
    !("status" in payload) || payload.status !== "cancelled" ||
    !("resumable" in payload) || payload.resumable !== true
  ) {
    throw new ApiError("server", "The cancellation response was invalid.");
  }
  return { status: "cancelled", resumable: true };
}

export async function streamTeam(
  request: TeamStartRequest | TeamResumeRequest,
  signal: AbortSignal,
  onEvent: (event: TeamStreamEvent) => void,
): Promise<void> {
  const isResume = "decision" in request;
  const path = isResume
    ? `/team/${encodeURIComponent(request.thread_id)}/resume`
    : "/team/stream";
  let response: Response;
  try {
    const token = getAccessToken();
    response = await fetch(`${API_BASE_URL.replace(/\/$/, "")}${path}`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "text/event-stream",
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
      body: JSON.stringify(
        isResume
          ? {
              decision: request.decision,
              ...("draft" in request && request.draft !== undefined
                ? { draft: request.draft }
                : {}),
              ...("reason" in request && request.reason !== undefined
                ? { reason: request.reason }
                : {}),
            }
          : { goal: request.goal, thread_id: request.thread_id },
      ),
      signal,
    });
  } catch (error) {
    if (signal.aborted) {
      throw new ApiError("aborted", "The request was cancelled.");
    }
    throw new ApiError(
      "network",
      error instanceof Error ? error.message : "The team request failed.",
    );
  }
  if (!response.ok) {
    throw await responseError(response);
  }
  if (
    !response.body ||
    !(response.headers.get("content-type") ?? "").includes("text/event-stream")
  ) {
    throw new ApiError("server", "The team did not return an event stream.");
  }

  let terminal = false;
  for await (const event of readSSE(response.body, signal)) {
    if (event.event === "error") {
      const payload = parseJson(event.data, "The team stream failed.");
      const data = record(payload);
      throw new ApiError(
        "server",
        data && typeof data.message === "string"
          ? data.message
          : "The team stream failed.",
      );
    }
    if (!["thread", "node", "note", "interrupt", "stop"].includes(event.event)) {
      continue;
    }
    const parsed = parseTeamEvent(event.event, parseJson(event.data, "The team stream contained invalid data."));
    if (!parsed) {
      throw new ApiError("server", "The team stream contained invalid data.");
    }
    onEvent(parsed);
    if (parsed.event === "interrupt" || parsed.event === "stop") {
      terminal = true;
    }
  }

  if (signal.aborted) {
    throw new ApiError("aborted", "The request was cancelled.");
  }
  if (!terminal) {
    throw new ApiError(
      "network",
      "The team stream disconnected before workflow status was confirmed.",
    );
  }
}

export async function getTeamStatus(
  threadId: string,
  signal?: AbortSignal,
): Promise<TeamStatusResponse> {
  const payload = await teamJson(
    `/team/${encodeURIComponent(threadId)}/status`,
    signal,
  );
  if (!isTeamStatus(payload)) {
    throw new ApiError("server", "The workflow status response was invalid.");
  }
  return payload;
}

export async function getPendingTeamApproval(
  threadId: string,
  signal?: AbortSignal,
): Promise<TeamApprovalPayload> {
  const payload = await teamJson(
    `/team/${encodeURIComponent(threadId)}/pending`,
    signal,
  );
  const data = record(payload);
  if (
    !data ||
    data.status !== "awaiting_approval" ||
    !isApprovalPayload(data.payload)
  ) {
    throw new ApiError("server", "The pending approval response was invalid.");
  }
  return data.payload;
}

async function teamJson(path: string, signal?: AbortSignal): Promise<unknown> {
  let response: Response;
  try {
    const token = getAccessToken();
    response = await fetch(`${API_BASE_URL.replace(/\/$/, "")}${path}`, {
      headers: {
        Accept: "application/json",
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
      signal,
    });
  } catch (error) {
    if (signal?.aborted) {
      throw new ApiError("aborted", "The request was cancelled.");
    }
    throw new ApiError(
      "network",
      error instanceof Error ? error.message : "The status request failed.",
    );
  }
  if (!response.ok) {
    throw await responseError(response);
  }
  try {
    return await response.json();
  } catch {
    throw new ApiError("server", "The server returned invalid workflow data.");
  }
}

function parseJson(raw: string, message: string): unknown {
  try {
    return JSON.parse(raw) as unknown;
  } catch {
    throw new ApiError("server", message);
  }
}

function record(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function numberRecord(value: unknown): Record<string, number> | null {
  const data = record(value);
  if (!data) return null;
  const result: Record<string, number> = {};
  for (const [key, item] of Object.entries(data)) {
    if (typeof item !== "number" || !Number.isFinite(item)) return null;
    result[key] = item;
  }
  return result;
}

function isApprovalPayload(value: unknown): value is TeamApprovalPayload {
  const data = record(value);
  return Boolean(
    data &&
      typeof data.action_type === "string" &&
      typeof data.ticket_id === "string" &&
      typeof data.action_summary === "string" &&
      typeof data.draft === "string" &&
      typeof data.thread_id === "string" &&
      Array.isArray(data.supporting_evidence) &&
      data.supporting_evidence.every((item) => {
        const evidence = record(item);
        return (
          evidence &&
          typeof evidence.by === "string" &&
          typeof evidence.text === "string"
        );
      }),
  );
}

function isTeamStatus(value: unknown): value is TeamStatusResponse {
  const data = record(value);
  return Boolean(
    data &&
      typeof data.thread_id === "string" &&
      [
        "running",
        "awaiting_approval",
        "completed",
        "rejected",
        "failed",
        "interrupted",
      ].includes(String(data.status)) &&
      (data.notes === undefined ||
        (Array.isArray(data.notes) &&
          data.notes.every((item) => {
            const note = record(item);
            return note && typeof note.by === "string" && typeof note.text === "string";
          }))) &&
      (data.answer === undefined ||
        data.answer === null ||
        typeof data.answer === "string") &&
      (data.stop_reason === undefined ||
        data.stop_reason === null ||
        typeof data.stop_reason === "string") &&
      (data.rejection_reason === undefined ||
        data.rejection_reason === null ||
        typeof data.rejection_reason === "string") &&
      (data.hops === undefined || typeof data.hops === "number") &&
      (data.tokens === undefined || typeof data.tokens === "number"),
  );
}

function parseTeamEvent(
  event: string,
  payload: unknown,
): TeamStreamEvent | null {
  const data = record(payload);
  if (!data) return null;
  if (
    event === "thread" &&
    typeof data.thread_id === "string" &&
    typeof data.resumed === "boolean"
  ) {
    return { event, data: { thread_id: data.thread_id, resumed: data.resumed } };
  }
  if (
    event === "node" &&
    typeof data.node === "string" &&
    Array.isArray(data.keys) &&
    data.keys.every((key) => typeof key === "string")
  ) {
    return { event, data: { node: data.node, keys: data.keys } };
  }
  if (
    event === "note" &&
    typeof data.by === "string" &&
    typeof data.text === "string"
  ) {
    return { event, data: { by: data.by, text: data.text } };
  }
  if (
    event === "interrupt" &&
    typeof data.thread_id === "string" &&
    isApprovalPayload(data.payload)
  ) {
    return {
      event,
      data: { thread_id: data.thread_id, payload: data.payload },
    };
  }
  if (
    event === "stop" &&
    typeof data.reason === "string" &&
    typeof data.answer === "string" &&
    typeof data.tokens === "number" &&
    typeof data.hops === "number" &&
    typeof data.status === "string" &&
    numberRecord(data.agent_tokens) &&
    numberRecord(data.agent_runs)
  ) {
    const agentTokens = numberRecord(data.agent_tokens);
    const agentRuns = numberRecord(data.agent_runs);
    if (!agentTokens || !agentRuns) return null;
    return {
      event,
      data: {
        reason: data.reason,
        answer: data.answer,
        tokens: data.tokens,
        hops: data.hops,
        agent_tokens: agentTokens,
        agent_runs: agentRuns,
        status: data.status,
      },
    };
  }
  return null;
}

function parseAgentTraceEvent(
  event: string,
  payload: unknown,
): AgentTraceEvent | null {
  if (typeof payload !== "object" || payload === null || Array.isArray(payload)) {
    return null;
  }
  const data = payload as Record<string, unknown>;
  if (
    event === "thread" && typeof data.thread_id === "string" &&
    /^[A-Za-z0-9_-]{1,64}$/.test(data.thread_id) && typeof data.resumed === "boolean"
  ) {
    return { event, data: { thread_id: data.thread_id, resumed: data.resumed } };
  }
  if (
    event === "node" && typeof data.node === "string" &&
    Array.isArray(data.keys) && data.keys.every((key) => typeof key === "string")
  ) {
    return { event, data: { node: data.node, keys: data.keys } };
  }
  if (
    event === "interrupt" && typeof data.thread_id === "string" &&
    /^[A-Za-z0-9_-]{1,64}$/.test(data.thread_id) && "payload" in data
  ) {
    return { event, data: { thread_id: data.thread_id, payload: data.payload } };
  }
  const isNumber = (value: unknown): value is number =>
    typeof value === "number" && Number.isFinite(value);
  if (event === "thought" && isNumber(data.n) && typeof data.text === "string") {
    return { event, data: { n: data.n, text: data.text } };
  }
  if (
    event === "step" && isNumber(data.n) && typeof data.tool === "string" &&
    "args" in data && typeof data.ok === "boolean" &&
    typeof data.observation === "string" && isNumber(data.ms) && isNumber(data.tokens)
  ) {
    return {
      event,
      data: {
        n: data.n,
        tool: data.tool,
        args: data.args,
        ok: data.ok,
        observation: data.observation,
        ms: data.ms,
        tokens: data.tokens,
      },
    };
  }
  if (event === "answer" && typeof data.text === "string") {
    return { event, data: { text: data.text } };
  }
  if (
    event === "stop" && typeof data.reason === "string" &&
    isNumber(data.steps) && isNumber(data.tokens)
  ) {
    return {
      event,
      data: { reason: data.reason, steps: data.steps, tokens: data.tokens },
    };
  }
  return null;
}

function isChatSource(value: unknown): value is ChatSource {
  return (
    typeof value === "object" &&
    value !== null &&
    "n" in value &&
    typeof value.n === "number" &&
    "doc_id" in value &&
    typeof value.doc_id === "string" &&
    "title" in value &&
    typeof value.title === "string" &&
    "quote" in value &&
    typeof value.quote === "string"
  );
}
