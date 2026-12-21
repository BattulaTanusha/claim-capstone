import { API_BASE_URL, ApiError } from "./client";
import { getAccessToken } from "../auth/token";

export type Citation = { n: number; doc_id: string; title: string; quote: string };
export type AskResponse = { answer: string; found: boolean; citations: Citation[]; prompt_id: string | null };
export type ChatTurn = { role: "user" | "assistant"; content: string };

export async function askAtlas(
  question: string,
  signal: AbortSignal,
  history: ChatTurn[] = [],
): Promise<AskResponse> {
  let response: Response;
  try {
    const token = getAccessToken();
    response = await fetch(`${API_BASE_URL}/ask`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}) },
      body: JSON.stringify({ question, ...(history.length ? { history } : {}) }),
      signal,
    });
  } catch (error) {
    if (signal.aborted) throw new ApiError("aborted", "The request was cancelled.");
    throw new ApiError("network", error instanceof Error ? error.message : "Network request failed.");
  }
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new ApiError(response.status < 500 ? "client" : "server",
      typeof body?.detail === "string" ? body.detail : `Request failed with status ${response.status}.`,
      response.status);
  }
  return response.json() as Promise<AskResponse>;
}