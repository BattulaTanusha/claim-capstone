import { Link, useSearchParams } from "react-router-dom";
import { useDocuments } from "../api/queries";
import { Badge } from "../components/Badge";
import { Button } from "../components/Button";
import { EmptyState } from "../components/EmptyState";
import { Skeleton } from "../components/Skeleton";
import { RoutePage } from "./RoutePage";

function errorText(error: Error): string {
  return `Could not load documents: ${error.message}`;
}

export default function DocumentsPage() {
  const [searchParams] = useSearchParams();
  const kind = searchParams.get("kind");
  const query = useDocuments();
  const documents =
    query.data?.items.filter((document) => !kind || document.kind === kind) ??
    [];

  return (
    <RoutePage
      description="Browse support tickets and knowledge documents."
      title="Documents"
    >
      {query.isPending ? (
        <div aria-label="Loading documents">
          <Skeleton lines={5} />
        </div>
      ) : query.isError ? (
        <div className="space-y-3" role="alert">
          <p className="text-sm text-atlas-red">{errorText(query.error)}</p>
          <Button onClick={() => void query.refetch()} variant="secondary">
            Retry loading
          </Button>
        </div>
      ) : documents.length === 0 ? (
        <EmptyState
          description="Try another filter or ingest the configured ticket source."
          title="No documents found"
        />
      ) : (
        <section aria-label="Document list" className="grid gap-3">
          {documents.map((document) => (
            <article
              className="rounded-2xl border border-atlas-line bg-white p-5 shadow-sm"
              key={document.id}
            >
              <div className="flex flex-wrap items-center justify-between gap-3">
                <Badge variant="primary">{document.kind}</Badge>
                <span className="text-xs text-atlas-muted">{document.id}</span>
              </div>
              <h2 className="mt-3 text-base font-semibold">
                <Link
                  className="text-atlas-ink hover:text-atlas-primary focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-atlas-primary"
                  to={`/documents/${encodeURIComponent(document.id)}`}
                >
                  {document.title}
                </Link>
              </h2>
              <p className="mt-2 line-clamp-3 text-sm leading-6 text-atlas-muted">
                {document.text}
              </p>
            </article>
          ))}
        </section>
      )}
    </RoutePage>
  );
}
