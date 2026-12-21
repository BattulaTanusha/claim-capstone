import { describe, expect, it, vi } from "vitest";
import { ApiError } from "./client";
import { queryClient } from "./queryClient";

describe("query client defaults", () => {
  it("bounds and classifies retries while keeping mutations non-retriable", () => {
    const options = queryClient.getDefaultOptions();
    const retry = options.queries?.retry;
    const retryDelay = options.queries?.retryDelay;
    vi.spyOn(Math, "random").mockReturnValue(0);

    expect(options.queries?.staleTime).toBe(30_000);
    expect(typeof retry).toBe("function");
    if (typeof retry !== "function" || typeof retryDelay !== "function") {
      throw new Error("Query retry policies must be functions.");
    }

    expect(retry(0, new ApiError("client", "Invalid request."))).toBe(false);
    expect(retry(0, new ApiError("aborted", "Cancelled."))).toBe(false);
    expect(retry(0, new ApiError("network", "Offline."))).toBe(true);
    expect(retry(3, new ApiError("network", "Offline."))).toBe(false);
    expect(retryDelay(0, new Error("Offline."))).toBe(500);
    expect(retryDelay(5, new Error("Offline."))).toBe(5_000);
    expect(options.mutations?.retry).toBe(false);
    vi.restoreAllMocks();
  });
});
