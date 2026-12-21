import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuthProvider } from "./auth/AuthContext";
import { setAccessToken } from "./auth/token";
import { AppRoutes } from "./router";
import { MemoryRouter } from "react-router-dom";

afterEach(() => {
  cleanup();
  setAccessToken(null);
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function renderRoutes(path: string) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <MemoryRouter initialEntries={[path]}>
      <QueryClientProvider client={queryClient}>
        <AuthProvider>
          <AppRoutes />
        </AuthProvider>
      </QueryClientProvider>
    </MemoryRouter>,
  );
}

describe("application routes", () => {
  it("redirects protected chat to login and returns after bearer sign-in", async () => {
    renderRoutes("/chat");

    expect(
      await screen.findByRole("heading", { name: "Sign in to Atlas" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Conversation" })).toBeNull();

    fireEvent.change(screen.getByLabelText("Bearer token"), {
      target: { value: "Bearer team-token" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Continue to chat" }));

    expect(
      await screen.findByRole("heading", { name: "Atlas chat" }),
    ).toBeInTheDocument();
    await waitFor(() =>
      expect(
        screen.getByRole("region", { name: "Conversation" }),
      ).toBeInTheDocument(),
    );
  });

  it("rejects an empty bearer token without leaving the sign-in page", async () => {
    renderRoutes("/chat");
    fireEvent.click(
      await screen.findByRole("button", { name: "Continue to chat" }),
    );

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Enter your bearer token to continue.",
    );
    expect(screen.getByRole("heading", { name: "Sign in to Atlas" })).toBeInTheDocument();
  });

  it("lists documents and opens a deep-linked document", async () => {
    const fetch = vi.fn(async (_request: Request) =>
      new Response(
        JSON.stringify({
          items: [
            {
              id: "doc-1",
              source: "markdown",
              kind: "document",
              title: "SSO recovery guide",
              text: "Reset the identity provider connection.",
              created_at: null,
              metadata: {},
            },
          ],
          total: 1,
          limit: 100,
          offset: 0,
        }),
        { headers: { "Content-Type": "application/json" } },
      ),
    );
    vi.stubGlobal("fetch", fetch);
    renderRoutes("/documents");

    fireEvent.click(await screen.findByRole("link", { name: "SSO recovery guide" }));

    expect(
      await screen.findByRole("heading", {
        level: 1,
        name: "SSO recovery guide",
      }),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Reset the identity provider connection."),
    ).toBeInTheDocument();
  });

  it("opens the dashboard chat through the protected route", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_request: Request) =>
        new Response(
          JSON.stringify({ items: [], total: 0, limit: 100, offset: 0 }),
          { headers: { "Content-Type": "application/json" } },
        ),
      ),
    );
    renderRoutes("/");

    expect(
      await screen.findByRole(
        "heading",
        { name: /Good morning, Alex/ },
        { timeout: 10_000 },
      ),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Start a conversation" }));
    expect(
      screen.getByRole("dialog", { name: "New conversation" }),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Ask Atlas" }));

    expect(
      await screen.findByRole("heading", { name: "Sign in to Atlas" }),
    ).toBeInTheDocument();
  });

  it("renders a not-found page for unknown paths", async () => {
    renderRoutes("/not-a-route");

    expect(
      await screen.findByRole("heading", { name: "Page not found" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: "Return to overview" }),
    ).toHaveAttribute("href", "/");
  });
});
