import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { TeamApprovalPayload } from "../api/sse";
import { ApprovalCard } from "./ApprovalCard";

const approval: TeamApprovalPayload = {
  action_type: "crm.create_note",
  ticket_id: "T-1042",
  action_summary: "Add a customer note to ticket T-1042",
  draft: "Please enable UDP 500 and 4500 to restore the VPN connection.",
  supporting_evidence: [
    { by: "researcher", text: "The VPN requires UDP 500 and 4500." },
  ],
  thread_id: "approval-thread",
};

afterEach(cleanup);

function renderCard(overrides: Partial<React.ComponentProps<typeof ApprovalCard>> = {}) {
  const onApprove = vi.fn();
  const onEditApprove = vi.fn();
  const onReject = vi.fn();
  render(
    <ApprovalCard
      approval={approval}
      onApprove={onApprove}
      onEditApprove={onEditApprove}
      onReject={onReject}
      status="awaiting_approval"
      {...overrides}
    />,
  );
  return { onApprove, onEditApprove, onReject };
}

describe("ApprovalCard", () => {
  it("shows ticket, action, evidence, draft, status and approve action", () => {
    const { onApprove } = renderCard();

    expect(screen.getByText("Ticket T-1042")).toBeInTheDocument();
    expect(screen.getByText("Add a customer note to ticket T-1042")).toBeInTheDocument();
    expect(screen.getByText("The VPN requires UDP 500 and 4500.")).toBeInTheDocument();
    expect(screen.getByText(approval.draft)).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Awaiting your approval");
    fireEvent.click(screen.getByRole("button", { name: "Approve" }));
    expect(onApprove).toHaveBeenCalledOnce();
  });

  it("prefills the edit form and submits the edited draft", () => {
    const { onEditApprove } = renderCard();

    fireEvent.click(screen.getByRole("button", { name: "Edit & Approve" }));
    const textbox = screen.getByRole("textbox", { name: "Edit customer response" });
    expect(textbox).toHaveValue(approval.draft);
    fireEvent.change(textbox, {
      target: { value: "Please enable the required VPN ports and reconnect." },
    });
    fireEvent.click(screen.getByRole("button", { name: "Confirm edit & approve" }));

    expect(onEditApprove).toHaveBeenCalledWith(
      "Please enable the required VPN ports and reconnect.",
    );
  });

  it("collects a rejection reason and prevents empty rejection", () => {
    const { onReject } = renderCard();

    fireEvent.click(screen.getByRole("button", { name: "Reject" }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm rejection" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Enter a reason");
    expect(onReject).not.toHaveBeenCalled();

    fireEvent.change(screen.getByRole("textbox", { name: "Rejection reason" }), {
      target: { value: "Please verify the proposed fix first." },
    });
    fireEvent.click(screen.getByRole("button", { name: "Confirm rejection" }));
    expect(onReject).toHaveBeenCalledWith("Please verify the proposed fix first.");
  });

  it("disables all approval actions while submitting and shows final status", () => {
    renderCard({ submitting: true });

    expect(screen.getByRole("button", { name: "Submitting…" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Edit & Approve" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Reject" })).toBeDisabled();
  });
});
