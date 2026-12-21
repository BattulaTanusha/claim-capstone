import { QueryClient } from "@tanstack/react-query";
import { ApiError } from "./client";

export const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 30_000,
      retry: (failureCount, error) =>
        !(error instanceof ApiError && ["client", "aborted"].includes(error.kind)) &&
        failureCount < 3,
      retryDelay: (attempt) =>
        Math.min(1000 * 2 ** attempt, 10_000) * (0.5 + Math.random()),
    },
    mutations: { retry: false },
  },
});
