import { afterEach, describe, expect, it, vi } from "vitest";
import { setAccessToken } from "../auth/token";
import { api, call } from "./client";

afterEach(() => {
  setAccessToken(null);
  vi.unstubAllGlobals();
});

describe("API bearer token forwarding", () => {
  it("adds the current bearer token to API requests", async () => {
    setAccessToken("team-token");
    const fetch = vi.fn(async (_request: Request) =>
      new Response(
        JSON.stringify({ items: [], total: 0, limit: 100, offset: 0 }),
        { headers: { "Content-Type": "application/json" } },
      ),
    );
    vi.stubGlobal("fetch", fetch);

    await call(api.GET("/documents", { params: { query: { limit: 100 } } }));

    expect(fetch).toHaveBeenCalledOnce();
    expect(fetch.mock.calls[0][0].headers.get("Authorization")).toBe(
      "Bearer team-token",
    );
  });

  it("does not send an authorization header without a signed-in token", async () => {
    const fetch = vi.fn(async (_request: Request) =>
      new Response(
        JSON.stringify({ items: [], total: 0, limit: 100, offset: 0 }),
        { headers: { "Content-Type": "application/json" } },
      ),
    );
    vi.stubGlobal("fetch", fetch);

    await call(api.GET("/documents", { params: { query: { limit: 100 } } }));

    expect(fetch.mock.calls[0][0].headers.has("Authorization")).toBe(false);
  });
});

describe("API response handling", () => {
  it("maps validation detail arrays to readable client errors", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_request: Request) =>
        Response.json(
          { detail: [{ msg: "message is too short" }, { type: "missing" }] },
          { status: 422 },
        ),
      ),
    );

    await expect(
      call(api.GET("/documents", { params: { query: { limit: 100 } } })),
    ).rejects.toMatchObject({
      kind: "client",
      status: 422,
      message: "message is too short The request was invalid.",
    });
  });

  it("reports server errors and empty responses explicitly", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_request: Request) =>
        Response.json({ detail: "Service unavailable." }, { status: 503 }),
      ),
    );
    await expect(
      call(api.GET("/documents", { params: { query: { limit: 100 } } })),
    ).rejects.toMatchObject({ kind: "server", status: 503 });

    vi.stubGlobal(
      "fetch",
      vi.fn(async (_request: Request) => new Response(null, { status: 204 })),
    );
    await expect(
      call(api.GET("/documents", { params: { query: { limit: 100 } } })),
    ).rejects.toMatchObject({ kind: "network", message: "The server returned an empty response." });
  });

  it.each([
    ["AbortError", "aborted"],
    ["TimeoutError", "timeout"],
  ] as const)("maps a %s from fetch to the %s request state", async (name, kind) => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_request: Request) => {
        throw new DOMException("Request ended.", name);
      }),
    );

    await expect(
      call(api.GET("/documents", { params: { query: { limit: 100 } } })),
    ).rejects.toMatchObject({ kind });
  });
});
