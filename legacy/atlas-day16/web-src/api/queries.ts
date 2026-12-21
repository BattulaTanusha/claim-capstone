import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, call } from "./client";

export const DOCUMENTS_QUERY_KEY = ["documents"] as const;

export function useDocuments() {
  return useQuery({
    queryKey: DOCUMENTS_QUERY_KEY,
    queryFn: ({ signal }) =>
      call(
        api.GET("/documents", {
          params: { query: { limit: 100 } },
          signal,
        }),
      ),
  });
}

export function useIngestDocuments() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () =>
      call(
        api.POST("/ingest", {
          body: { endpoints: ["/tickets"] },
        }),
      ),
    onSuccess: async () => {
      await queryClient.invalidateQueries({
        queryKey: DOCUMENTS_QUERY_KEY,
      });
    },
  });
}
