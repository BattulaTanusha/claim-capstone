import { useDocuments, useIngestDocuments } from "../api/queries";
import { ApiError } from "../api/client";
import { Badge } from "./Badge";
import { Button } from "./Button";
import { EmptyState } from "./EmptyState";
import { Skeleton } from "./Skeleton";

function requestMessage(error: Error): string {
  if (error instanceof ApiError) {
    if (error.kind === "client") {
      return `The API rejected the request${error.status ? ` (${error.status})` : ""}: ${error.message}`;
    }
    if (error.kind === "server") {
      return `The API is unavailable${error.status ? ` (${error.status})` : ""}: ${error.message}`;
    }
    return error.message;
  }
  return error.message;
}

export function DocumentsPanel() {
  const documentsQuery = useDocuments();
  const ingestMutation = useIngestDocuments();
  const tickets =
    documentsQuery.data?.items.filter((document) => document.kind === "ticket") ??
    [];

  return (
    <>
      {documentsQuery.isPending ? (
        <div aria-label="Loading documents">
          <Skeleton lines={4} />
        </div>
      ) : documentsQuery.isError ? (
        <div className="space-y-3" role="alert">
          <p className="text-xs text-atlas-red">
            {requestMessage(documentsQuery.error)}
          </p>
          {!(
            documentsQuery.error instanceof ApiError &&
            documentsQuery.error.kind === "client"
          ) && (
            <Button
              onClick={() => void documentsQuery.refetch()}
              size="sm"
              variant="secondary"
            >
              Retry loading
            </Button>
          )}
        </div>
      ) : tickets.length === 0 ? (
        <EmptyState
          description="Ingest the configured ticket source to add support tickets here."
          title="No tickets loaded"
        />
      ) : (
        <div className="-mt-1 divide-y divide-atlas-line">
          {tickets.slice(0, 5).map((ticket) => (
            <article className="py-4 first:pt-2 last:pb-1" key={ticket.id}>
              <div className="flex items-center justify-between gap-3">
                <span className="text-[10px] font-semibold text-atlas-muted">
                  {ticket.id}
                </span>
                <Badge variant="primary">{ticket.source}</Badge>
              </div>
              <h3 className="mt-2 text-xs font-bold leading-5 text-atlas-ink">
                {ticket.title}
              </h3>
              <p className="mt-1.5 line-clamp-2 text-[10px] text-atlas-muted">
                {ticket.text}
              </p>
            </article>
          ))}
        </div>
      )}

      <div className="mt-4 border-t border-atlas-line pt-4">
        <div className="flex items-center justify-between gap-3">
          <span className="text-[10px] text-atlas-muted">
            {documentsQuery.data
              ? `${documentsQuery.data.total} cached documents · fresh for 30s`
              : "Ingest the configured upstream ticket source"}
          </span>
          <Button
            disabled={ingestMutation.isPending}
            onClick={() => ingestMutation.mutate()}
            size="sm"
            variant="secondary"
          >
            {ingestMutation.isPending ? "Ingesting…" : "Ingest tickets"}
          </Button>
        </div>
        {documentsQuery.isFetching && !documentsQuery.isPending && (
          <p className="mt-2 text-[10px] text-atlas-muted" role="status">
            Refreshing cached documents…
          </p>
        )}
        {ingestMutation.isError && (
          <p className="mt-2 text-xs text-atlas-red" role="alert">
            {requestMessage(ingestMutation.error)}
          </p>
        )}
        {ingestMutation.isSuccess && (
          <p className="mt-2 text-xs text-atlas-green" role="status">
            Ingestion complete: {ingestMutation.data.records_stored} records
            stored.
          </p>
        )}
      </div>
    </>
  );
}
