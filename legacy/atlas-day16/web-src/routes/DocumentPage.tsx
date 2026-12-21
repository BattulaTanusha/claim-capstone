import { Link, useParams } from "react-router-dom";
import { useDocuments } from "../api/queries";
import { ApiError } from "../api/client";
import { Badge } from "../components/Badge";
import { Button } from "../components/Button";
import { Skeleton } from "../components/Skeleton";
import { RoutePage } from "./RoutePage";

export default function DocumentPage() {
  const { docId = "" } = useParams();
  const query = useDocuments();
  const document = query.data?.items.find((item) => item.id === docId);
  const title = document?.title ?? (query.isSuccess ? "Document not found" : "Document");

  return (
    <RoutePage
      description="Full details from the Atlas support knowledge base."
      title={title}
    >
      {query.isPending ? (
        <div aria-label="Loading document">
          <Skeleton lines={5} />
        </div>
      ) : query.isError ? (
        <div className="space-y-3" role="alert">
          <p className="text-sm text-atlas-red">
            {query.error instanceof ApiError
              ? query.error.message
              : "Could not load this document."}
          </p>
          <Button onClick={() => void query.refetch()} variant="secondary">
            Retry loading
          </Button>
        </div>
      ) : document ? (
        <article className="rounded-2xl border border-atlas-line bg-white p-6 shadow-sm">
          <div className="flex flex-wrap items-center gap-3">
            <Badge variant="primary">{document.kind}</Badge>
            <span className="text-xs text-atlas-muted">{document.id}</span>
            <span className="text-xs text-atlas-muted">{document.source}</span>
          </div>
          <p className="mt-5 whitespace-pre-wrap text-sm leading-7 text-atlas-ink">
            {document.text}
          </p>
        </article>
      ) : (
        <p className="text-sm text-atlas-muted">
          This document is not available in the current collection.
        </p>
      )}
      <Link
        className="mt-6 inline-flex rounded-lg border border-atlas-line bg-white px-3 py-2 text-sm font-semibold text-atlas-ink hover:bg-atlas-canvas"
        to="/documents"
      >
        Back to documents
      </Link>
    </RoutePage>
  );
}
