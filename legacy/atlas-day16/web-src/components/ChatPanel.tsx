import { useEffect, useRef, useState, type FormEvent } from "react";
import { useChat, type MessageSender } from "../hooks/useChat";
import { Button } from "./Button";
import { Icon } from "./Icon";
import { MessageBubble } from "./MessageBubble";
import { TracePanel } from "./TracePanel";
import { TeamPanel } from "./TeamPanel";

const suggestions = [
  "How do I set up the VPN?",
  "How do I reset my password?",
  "How do I submit an expense claim?",
];

function validateMessage(message: string): string {
  const length = message.trim().length;
  if (length === 0) {
    return "Enter a message before sending.";
  }
  if (length < 3) {
    return "Your message must be at least 3 characters.";
  }
  if (length > 500) {
    return "Your message must be 500 characters or fewer.";
  }
  return "";
}

export interface ChatPanelProps {
  sender?: MessageSender;
}

export function ChatPanel({ sender }: ChatPanelProps) {
  const {
    messages,
    isLoading,
    error,
    streamStatus,
    firstTokenMs,
    canRetry,
    sendMessage,
    stopMessage,
    retryLast,
  } = useChat(sender);
  const [draft, setDraft] = useState("");
  const [touched, setTouched] = useState(false);
  const [agentMode, setAgentMode] = useState(false);
  const [agentRunning, setAgentRunning] = useState(false);
  const [teamMode, setTeamMode] = useState(false);
  const [teamRunning, setTeamRunning] = useState(false);
  const conversationRef = useRef<HTMLDivElement>(null);
  const shouldFollowConversation = useRef(true);
  const validationError = validateMessage(draft);
  const visibleValidationError = touched ? validationError : "";

  useEffect(() => {
    const conversation = conversationRef.current;
    if (conversation && shouldFollowConversation.current) {
      conversation.scrollTop = conversation.scrollHeight;
    }
  }, [messages]);

  useEffect(() => {
    if (!isLoading) {
      return;
    }

    function stopOnEscape(event: KeyboardEvent) {
      if (event.key === "Escape") {
        stopMessage();
      }
    }

    document.addEventListener("keydown", stopOnEscape);
    return () => document.removeEventListener("keydown", stopOnEscape);
  }, [isLoading, stopMessage]);

  function handleConversationScroll() {
    const conversation = conversationRef.current;
    if (conversation) {
      shouldFollowConversation.current =
        conversation.scrollHeight -
          conversation.scrollTop -
          conversation.clientHeight <=
        48;
    }
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setTouched(true);
    if (isLoading || validationError) {
      return;
    }

    if (await sendMessage(draft)) {
      setDraft("");
      setTouched(false);
    }
  }

  async function handleRetry() {
    if (await retryLast()) {
      setDraft("");
      setTouched(false);
    }
  }

  function chooseSuggestion(suggestion: string) {
    setDraft(suggestion);
    setTouched(false);
    document.getElementById("copilot-prompt")?.focus();
  }

  return (
    <div className="space-y-5">
      <div aria-label="Chat mode" className="inline-flex rounded-lg border border-atlas-line p-1" role="group">
        <button aria-pressed={!agentMode && !teamMode} className={`rounded-md px-3 py-1.5 text-xs font-medium disabled:opacity-50 ${agentMode || teamMode ? "text-atlas-muted" : "bg-atlas-canvas text-atlas-ink"}`} disabled={isLoading || agentRunning || teamRunning} onClick={() => { setAgentMode(false); setTeamMode(false); }} type="button">Chat</button>
        <button aria-pressed={teamMode} className={`rounded-md px-3 py-1.5 text-xs font-medium disabled:opacity-50 ${teamMode ? "bg-atlas-canvas text-atlas-ink" : "text-atlas-muted"}`} disabled={isLoading || agentRunning || teamRunning} onClick={() => { setAgentMode(false); setTeamMode(true); }} type="button">Team</button>
        <button aria-pressed={agentMode} className={`rounded-md px-3 py-1.5 text-xs font-medium disabled:opacity-50 ${agentMode ? "bg-atlas-canvas text-atlas-ink" : "text-atlas-muted"}`} disabled={isLoading || agentRunning || teamRunning} onClick={() => { setAgentMode(true); setTeamMode(false); }} type="button">Agent trace</button>
      </div>
      {teamMode ? <TeamPanel onRunningChange={setTeamRunning} /> : agentMode ? <TracePanel onRunningChange={setAgentRunning} /> : <div className="space-y-5">
      <div
        aria-label="Conversation"
        aria-busy={isLoading}
        className="max-h-96 space-y-5 overflow-y-auto"
        onScroll={handleConversationScroll}
        ref={conversationRef}
        role="region"
      >
        {messages.map((message) => (
          <MessageBubble
            citations={message.citations}
            content={message.content}
            key={message.id}
            messageId={message.id}
            role={message.role}
            timestamp={
              message.status === "sending"
                ? "Working..."
                : message.status === "stopped"
                  ? "Stopped"
                  : message.status === "error"
                    ? "Interrupted"
                    : message.timestamp
            }
          />
        ))}
      </div>

      <div className="flex items-center justify-between gap-3">
        <p className="text-xs text-atlas-muted" role="status">
          {isLoading
            ? streamStatus === "waiting"
              ? "Finding sources…"
              : "Answer received"
            : streamStatus === "complete"
              ? `Answer complete · ${firstTokenMs ?? "—"} ms`
              : streamStatus === "stopped"
                ? "Stopped · partial answer kept"
                : ""}
        </p>
        {isLoading && (
          <Button
            aria-keyshortcuts="Escape"
            onClick={stopMessage}
            size="sm"
            type="button"
            variant="secondary"
          >
            Stop
          </Button>
        )}
      </div>
      {error && (
        <div
          className="flex items-center justify-between gap-3 rounded-lg bg-atlas-rose px-3 py-2 text-xs text-atlas-red"
          role="alert"
        >
          <p>
            Could not complete the answer. Your draft and partial response are
            kept. {error}
          </p>
          {canRetry && (
            <Button
              className="shrink-0"
              onClick={() => void handleRetry()}
              size="sm"
              type="button"
              variant="secondary"
            >
              Retry
            </Button>
          )}
        </div>
      )}

      {canRetry && !error && !isLoading && (
        <Button
          onClick={() => void handleRetry()}
          size="sm"
          type="button"
          variant="secondary"
        >
          Retry
        </Button>
      )}

      <div>
        <p className="mb-2.5 text-[11px] font-semibold text-atlas-muted">
          TRY ASKING
        </p>
        <div className="flex flex-wrap gap-2">
          {suggestions.map((suggestion) => (
            <button
              className="rounded-full border border-atlas-line px-3 py-2 text-left text-[11px] font-medium text-atlas-muted transition hover:border-atlas-primary/30 hover:bg-atlas-primary-soft hover:text-atlas-primary disabled:opacity-50"
              disabled={isLoading}
              key={suggestion}
              onClick={() => chooseSuggestion(suggestion)}
              type="button"
            >
              {suggestion}
            </button>
          ))}
        </div>
      </div>

      <form
        className="flex items-center gap-2 rounded-xl border border-atlas-line bg-white p-2 pl-4 transition focus-within:border-atlas-primary/50 focus-within:ring-2 focus-within:ring-atlas-primary/10"
        noValidate
        onSubmit={handleSubmit}
      >
        <label className="sr-only" htmlFor="copilot-prompt">
          Ask Atlas a question
        </label>
        <input
          aria-describedby={
            visibleValidationError ? "copilot-prompt-error" : undefined
          }
          aria-invalid={Boolean(visibleValidationError)}
          className="min-w-0 flex-1 bg-transparent py-2 text-sm text-atlas-ink outline-none placeholder:text-atlas-muted/70"
          disabled={isLoading}
          id="copilot-prompt"
          maxLength={500}
          onBlur={() => setTouched(true)}
          onChange={(event) => setDraft(event.target.value)}
          placeholder="Ask anything about your support team..."
          value={draft}
        />
        <Button
          aria-label="Send message"
          className="h-9 min-h-9 w-9 rounded-lg !p-0"
          disabled={isLoading || !draft.trim()}
          size="sm"
          type="submit"
        >
          <Icon name="arrow-up" size={16} />
        </Button>
      </form>
      {visibleValidationError && (
        <p className="-mt-3 text-xs text-atlas-red" id="copilot-prompt-error" role="alert">
          {visibleValidationError}
        </p>
      )}
      <p className="text-center text-[10px] text-atlas-muted">
        Atlas can make mistakes. Check important information.
      </p>
      </div>}
    </div>
  );
}
