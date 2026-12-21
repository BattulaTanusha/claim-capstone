import createClient from "openapi-fetch";
import type { paths } from "./schema";
import { getAccessToken } from "../auth/token";

const configuredApiUrl = import.meta.env.VITE_API_URL || "/api";
export const API_BASE_URL = new URL(
  configuredApiUrl,
  window.location.origin,
).toString().replace(/\/$/, "");

async function timeoutFetch(request: Request): Promise<Response> {
  const timeoutController = new AbortController();
  const timeoutId = globalThis.setTimeout(
    () =>
      timeoutController.abort(
        new DOMException("The API request timed out.", "TimeoutError"),
      ),
    10_000,
  );
  const signal = AbortSignal.any([request.signal, timeoutController.signal]);

  try {
    const headers = new Headers(request.headers);
    const token = getAccessToken();
    if (token) {
      headers.set("Authorization", `Bearer ${token}`);
    }
    return await fetch(new Request(request, { headers, signal }));
  } catch (error) {
    if (request.signal.aborted) {
      throw new DOMException("The API request was cancelled.", "AbortError");
    }
    if (timeoutController.signal.aborted) {
      throw new DOMException("The API request timed out.", "TimeoutError");
    }
    throw error;
  } finally {
    globalThis.clearTimeout(timeoutId);
  }
}

export const api = createClient<paths>({
  baseUrl: API_BASE_URL,
  fetch: timeoutFetch,
});

export type ApiErrorKind =
  | "client"
  | "server"
  | "network"
  | "timeout"
  | "aborted";

export class ApiError extends Error {
  constructor(
    readonly kind: ApiErrorKind,
    message: string,
    readonly status = 0,
    readonly detail?: unknown,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

type ApiResult<T> = {
  data?: T;
  error?: unknown;
  response: Response;
};

function errorDetail(body: unknown): string | undefined {
  if (typeof body !== "object" || body === null || !("detail" in body)) {
    return undefined;
  }

  const { detail } = body;
  if (typeof detail === "string") {
    return detail;
  }
  if (Array.isArray(detail)) {
    return detail
      .map((item) =>
        typeof item === "object" &&
        item !== null &&
        "msg" in item &&
        typeof item.msg === "string"
          ? item.msg
          : "The request was invalid.",
      )
      .join(" ");
  }
  return undefined;
}

export async function call<T>(request: Promise<ApiResult<T>>): Promise<T> {
  let result: ApiResult<T>;
  try {
    result = await request;
  } catch (error) {
    if (error instanceof ApiError) {
      throw error;
    }
    if (error instanceof DOMException && error.name === "AbortError") {
      throw new ApiError("aborted", "The request was cancelled.");
    }
    if (error instanceof DOMException && error.name === "TimeoutError") {
      throw new ApiError("timeout", "The request timed out.");
    }
    throw new ApiError(
      "network",
      error instanceof Error ? error.message : "The network request failed.",
    );
  }

  if (result.error !== undefined) {
    const body = result.error;
    const message =
      errorDetail(body) ?? `Request failed with status ${result.response.status}.`;
    throw new ApiError(
      result.response.status < 500 ? "client" : "server",
      message,
      result.response.status,
      body,
    );
  }
  if (result.data === undefined) {
    throw new ApiError(
      "network",
      "The server returned an empty response.",
      result.response.status,
    );
  }
  return result.data;
}
