import { useState } from "react";
import {
  cleanup,
  fireEvent,
  render,
  screen,
} from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Badge } from "./Badge";
import { Button } from "./Button";
import { Card } from "./Card";
import { EmptyState } from "./EmptyState";
import { MessageBubble } from "./MessageBubble";
import { Modal } from "./Modal";
import { Skeleton } from "./Skeleton";
import { Toast } from "./Toast";

afterEach(cleanup);

describe("shared components", () => {
  it("renders button children and preserves native disabled behavior", () => {
    render(
      <Button disabled variant="secondary">
        Save changes
      </Button>,
    );

    expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
  });

  it("renders semantic badge content and optional status dot", () => {
    render(
      <Badge dot variant="success">
        Resolved
      </Badge>,
    );

    expect(screen.getByText("Resolved")).toBeInTheDocument();
    expect(screen.getByText("Resolved").querySelector("span")).toHaveAttribute(
      "aria-hidden",
      "true",
    );
  });

  it("composes a card with its heading and content", () => {
    render(
      <Card title="Ticket summary" description="Updated just now">
        All systems operational
      </Card>,
    );

    expect(
      screen.getByRole("heading", { name: "Ticket summary" }),
    ).toBeInTheDocument();
    expect(screen.getByText("All systems operational")).toBeInTheDocument();
  });

  it("labels assistant and user messages and shows their timestamps", () => {
    render(
      <>
        <MessageBubble
          content="Here is the answer."
          role="assistant"
          timestamp="10:42 AM"
        />
        <MessageBubble content="Thanks!" role="user" timestamp="10:43 AM" />
      </>,
    );

    expect(screen.getByText("Atlas Copilot")).toBeInTheDocument();
    expect(screen.getByText("You")).toBeInTheDocument();
    expect(screen.getByText("10:42 AM")).toBeInTheDocument();
    expect(screen.getByText("Thanks!")).toBeInTheDocument();
  });

  it("keeps skeleton placeholders out of the accessibility tree", () => {
    const { container } = render(<Skeleton lines={3} />);

    expect(container.firstElementChild).toHaveAttribute("aria-hidden", "true");
    expect(container.firstElementChild?.children).toHaveLength(3);
  });

  it("announces toast content and calls the optional dismiss handler", () => {
    const onDismiss = vi.fn();
    render(
      <Toast
        message="Conversation created"
        onDismiss={onDismiss}
        variant="success"
      />,
    );

    expect(screen.getByRole("status")).toHaveTextContent(
      "Conversation created",
    );
    fireEvent.click(screen.getByRole("button", { name: "Dismiss notification" }));
    expect(onDismiss).toHaveBeenCalledOnce();
  });

  it("only renders an open modal and closes it with Escape", () => {
    const onClose = vi.fn();
    const { rerender } = render(
      <Modal onClose={onClose} open={false} title="Create a conversation">
        Form content
      </Modal>,
    );

    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    rerender(
      <Modal
        description="Start something new"
        onClose={onClose}
        open
        title="Create a conversation"
      >
        Form content
      </Modal>,
    );

    expect(screen.getByRole("dialog")).toHaveAccessibleDescription(
      "Start something new",
    );
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onClose).toHaveBeenCalledOnce();
  });

  it("traps modal focus and restores focus to the opener on close", () => {
    function DialogHarness() {
      const [open, setOpen] = useState(false);
      return (
        <>
          <button onClick={() => setOpen(true)} type="button">
            Open dialog
          </button>
          {open && (
            <Modal
              onClose={() => setOpen(false)}
              open
              title="Focusable dialog"
            >
              <button type="button">Dialog action</button>
            </Modal>
          )}
        </>
      );
    }

    render(<DialogHarness />);
    const opener = screen.getByRole("button", { name: "Open dialog" });
    opener.focus();
    fireEvent.click(opener);
    expect(screen.getByRole("button", { name: "Close dialog" })).toHaveFocus();

    fireEvent.keyDown(document, { key: "Tab", shiftKey: true });
    expect(screen.getByRole("button", { name: "Dialog action" })).toHaveFocus();
    fireEvent.click(screen.getByRole("button", { name: "Close dialog" }));

    expect(opener).toHaveFocus();
  });

  it("renders an empty state and its optional action", () => {
    render(
      <EmptyState
        action={<button type="button">View tickets</button>}
        description="Try broadening your search."
        title="No tickets found"
      />,
    );

    expect(
      screen.getByRole("heading", { name: "No tickets found" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "View tickets" })).toBeVisible();
  });
});
