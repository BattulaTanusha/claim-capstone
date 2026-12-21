import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { DocumentsPanel } from "./DocumentsPanel";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function renderPanel() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <DocumentsPanel />
    </QueryClientProvider>,
  );
}

describe("DocumentsPanel", () => {
  it("loads documents from the API and invalidates the cache after ingestion", async () => {
    let listRequests = 0;
    const fetch = vi.fn(async (request: Request) => {
      const url = new URL(request.url);
      if (url.pathname === "/api/documents") {
        listRequests += 1;
        return Response.json({
          items: [
            {
              id: "ticket:42",
              source: "csv",
              kind: "ticket",
              title: "VPN guide",
              text: "Reset the VPN profile.",
              created_at: null,
              metadata: {},
            },
          ],
          total: 1,
          limit: 100,
          offset: 0,
        });
      }
      if (url.pathname === "/api/ingest") {
        return Response.json({
          records_stored: 1,
          rejected: [],
          duplicate_ids: 0,
          reject_rate: 0,
          complete: true,
          retries: 0,
          failed_pages: {},
          quality_gate_passed: true,
        });
      }
      return Response.json({ detail: "Not found." }, { status: 404 });
    });
    vi.stubGlobal("fetch", fetch);
    renderPanel();

    expect(await screen.findByText("VPN guide")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Ingest tickets" }));

    expect(
      await screen.findByText("Ingestion complete: 1 records stored."),
    ).toBeInTheDocument();
    await waitFor(() => expect(listRequests).toBe(2));
    const ingestRequest = fetch.mock.calls.find(
      ([request]) => new URL(request.url).pathname === "/api/ingest",
    )?.[0];
    expect(ingestRequest?.method).toBe("POST");
    expect(await ingestRequest?.json()).toEqual({ endpoints: ["/tickets"] });
  });

  it("shows a clear error and permits retry when the document list fails", async () => {
    const fetch = vi.fn(async (_request: Request) =>
      Response.json({ detail: "Upstream is offline." }, { status: 503 }),
    );
    vi.stubGlobal("fetch", fetch);
    renderPanel();

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The API is unavailable (503): Upstream is offline.",
    );
    fireEvent.click(screen.getByRole("button", { name: "Retry loading" }));
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(2));
  });

  it("offers ingestion when no tickets are loaded", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_request: Request) =>
        Response.json({ items: [], total: 0, limit: 100, offset: 0 }),
      ),
    );
    renderPanel();

    expect(await screen.findByText("No tickets loaded")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Ingest tickets" })).toBeEnabled();
  });

  it("surfaces ingestion errors without hiding the cached document state", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (request: Request) => {
        if (new URL(request.url).pathname === "/api/ingest") {
          return Response.json(
            { detail: "The upstream service rejected the request." },
            { status: 502 },
          );
        }
        return Response.json({ items: [], total: 0, limit: 100, offset: 0 });
      }),
    );
    renderPanel();

    expect(await screen.findByText("No tickets loaded")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Ingest tickets" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The API is unavailable (502): The upstream service rejected the request.",
    );
  });
});
