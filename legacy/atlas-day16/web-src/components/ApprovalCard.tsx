import { useEffect, useState } from "react";
import type {
  TeamApprovalPayload,
  TeamWorkflowStatus,
} from "../api/sse";
import { Button } from "./Button";

export interface ApprovalCardProps {
  approval: TeamApprovalPayload;
  status: TeamWorkflowStatus;
  submitting?: boolean;
  onApprove: () => void;
  onEditApprove: (draft: string) => void;
  onReject: (reason: string) => void;
}

const statusLabels: Record<TeamWorkflowStatus, string> = {
  running: "In progress",
  awaiting_approval: "Awaiting your approval",
  completed: "Completed",
  rejected: "Rejected",
  failed: "Failed",
  interrupted: "Interrupted",
};

export function ApprovalCard({
  approval,
  status,
  submitting = false,
  onApprove,
  onEditApprove,
  onReject,
}: ApprovalCardProps) {
  const [editing, setEditing] = useState(false);
  const [rejecting, setRejecting] = useState(false);
  const [draft, setDraft] = useState(approval.draft);
  const [reason, setReason] = useState("");
  const [formError, setFormError] = useState("");
  const isPending =
    status === "awaiting_approval" || (status === "running" && submitting);

  useEffect(() => {
    setDraft(approval.draft);
    setEditing(false);
    setRejecting(false);
    setReason("");
    setFormError("");
  }, [approval]);

  function submitEdit() {
    const trimmed = draft.trim();
    if (trimmed.length < 10) {
      setFormError("The edited response must be at least 10 characters.");
      return;
    }
    if (trimmed.length > 800) {
      setFormError("The edited response must be 800 characters or fewer.");
      return;
    }
    setFormError("");
    onEditApprove(trimmed);
  }

  function submitRejection() {
    const trimmed = reason.trim();
    if (!trimmed) {
      setFormError("Enter a reason for rejecting this response.");
      return;
    }
    if (trimmed.length > 200) {
      setFormError("The reason must be 200 characters or fewer.");
      return;
    }
    setFormError("");
    onReject(trimmed);
  }

  return (
    <section
      aria-label="Human approval"
      className="space-y-4 rounded-xl border border-atlas-primary/20 bg-atlas-primary-soft/40 p-4 sm:p-5"
    >
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="text-[11px] font-semibold uppercase tracking-wide text-atlas-primary">
            Approval required
          </p>
          <h3 className="mt-1 text-base font-semibold text-atlas-ink">
            Ticket {approval.ticket_id}
          </h3>
        </div>
        <span
          className="rounded-full bg-white px-3 py-1 text-xs font-medium text-atlas-ink"
          role="status"
        >
          {statusLabels[status]}
        </span>
      </header>

      <div>
        <h4 className="text-sm font-semibold text-atlas-ink">Proposed action</h4>
        <p className="mt-1 text-sm text-atlas-muted">{approval.action_summary}</p>
      </div>

      <div>
        <h4 className="text-sm font-semibold text-atlas-ink">Supporting evidence</h4>
        {approval.supporting_evidence.length ? (
          <ul className="mt-2 space-y-2">
            {approval.supporting_evidence.map((item, index) => (
              <li
                className="rounded-lg border border-atlas-line bg-white p-3"
                key={`${item.by}-${index}`}
              >
                <span className="text-[11px] font-semibold capitalize text-atlas-primary">
                  {item.by}
                </span>
                <p className="mt-1 whitespace-pre-wrap text-xs leading-5 text-atlas-muted">
                  {item.text}
                </p>
              </li>
            ))}
          </ul>
        ) : (
          <p className="mt-1 text-xs text-atlas-muted">No supporting evidence was provided.</p>
        )}
      </div>

      <div>
        <h4 className="text-sm font-semibold text-atlas-ink">
          Proposed customer response
        </h4>
        {editing && isPending ? (
          <label className="mt-2 block">
            <span className="sr-only">Edit customer response</span>
            <textarea
              aria-label="Edit customer response"
              className="min-h-32 w-full resize-y rounded-lg border border-atlas-line bg-white p-3 text-sm text-atlas-ink outline-none focus:border-atlas-primary/50 focus:ring-2 focus:ring-atlas-primary/10"
              disabled={submitting}
              maxLength={800}
              onChange={(event) => setDraft(event.target.value)}
              value={draft}
            />
            <span className="mt-1 block text-right text-[11px] text-atlas-muted">
              {draft.length}/800
            </span>
          </label>
        ) : (
          <p className="mt-2 whitespace-pre-wrap rounded-lg border border-atlas-line bg-white p-3 text-sm leading-6 text-atlas-ink">
            {draft}
          </p>
        )}
      </div>

      {rejecting && isPending && (
        <label className="block">
          <span className="mb-1 block text-sm font-medium text-atlas-ink">
            Rejection reason
          </span>
          <textarea
            aria-label="Rejection reason"
            className="min-h-20 w-full resize-y rounded-lg border border-atlas-line bg-white p-3 text-sm outline-none focus:border-atlas-primary/50 focus:ring-2 focus:ring-atlas-primary/10"
            disabled={submitting}
            maxLength={200}
            onChange={(event) => setReason(event.target.value)}
            value={reason}
          />
        </label>
      )}

      {formError && (
        <p className="text-xs text-atlas-red" role="alert">
          {formError}
        </p>
      )}

      {isPending && (
        <div className="flex flex-wrap gap-2 border-t border-atlas-primary/10 pt-4">
          {editing ? (
            <>
              <Button
                disabled={submitting}
                onClick={submitEdit}
                type="button"
              >
                {submitting ? "Submitting…" : "Confirm edit & approve"}
              </Button>
              <Button
                disabled={submitting}
                onClick={() => {
                  setEditing(false);
                  setFormError("");
                }}
                type="button"
                variant="secondary"
              >
                Cancel edit
              </Button>
            </>
          ) : rejecting ? (
            <>
              <Button
                disabled={submitting}
                onClick={submitRejection}
                type="button"
                variant="secondary"
              >
                {submitting ? "Submitting…" : "Confirm rejection"}
              </Button>
              <Button
                disabled={submitting}
                onClick={() => {
                  setRejecting(false);
                  setFormError("");
                }}
                type="button"
                variant="ghost"
              >
                Cancel
              </Button>
            </>
          ) : (
            <>
              <Button disabled={submitting} onClick={onApprove} type="button">
                {submitting ? "Submitting…" : "Approve"}
              </Button>
              <Button
                disabled={submitting}
                onClick={() => {
                  setEditing(true);
                  setRejecting(false);
                  setFormError("");
                }}
                type="button"
                variant="secondary"
              >
                Edit &amp; Approve
              </Button>
              <Button
                disabled={submitting}
                onClick={() => {
                  setRejecting(true);
                  setEditing(false);
                  setFormError("");
                }}
                type="button"
                variant="ghost"
              >
                Reject
              </Button>
            </>
          )}
        </div>
      )}
    </section>
  );
}
