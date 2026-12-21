import type { HTMLAttributes } from "react";
import type { Citation } from "../api/ask";

export type MessageRole = "assistant" | "user";

export interface MessageBubbleProps extends HTMLAttributes<HTMLDivElement> {
  role: MessageRole;
  content: string;
  timestamp: string;
  citations?: Citation[];
  messageId?: string;
}

export function MessageBubble({
  role,
  content,
  timestamp,
  citations = [],
  messageId = "message",
  className = "",
  ...props
}: MessageBubbleProps) {
  const isAssistant = role === "assistant";

  return (
    <div
      className={`flex gap-3 ${isAssistant ? "" : "flex-row-reverse"} ${className}`}
      {...props}
    >
      <div
        aria-hidden="true"
        className={`flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-xs font-bold ${isAssistant ? "bg-atlas-primary-soft text-atlas-primary" : "bg-atlas-ink text-white"}`}
      >
        {isAssistant ? "A" : "Y"}
      </div>
      <div className={`max-w-[85%] ${isAssistant ? "" : "text-right"}`}>
        <div className="mb-1.5 flex items-center gap-2 text-[11px]">
          <span className="font-bold text-atlas-ink">
            {isAssistant ? "Atlas Copilot" : "You"}
          </span>
          <time className="text-atlas-muted">{timestamp}</time>
        </div>
        <p
          className={`rounded-2xl px-4 py-3 text-sm leading-6 ${isAssistant ? "rounded-tl-md bg-atlas-canvas text-atlas-ink" : "rounded-tr-md bg-atlas-primary text-white"}`}
        >
          {content.split(/(\[\d+\])/g).map((part, index) => {
            const match = /^\[(\d+)\]$/.exec(part);
            const citation = match && citations.find((item) => item.n === Number(match[1]));
            return citation ? <a className="font-semibold underline" href={`#${messageId}-source-${citation.n}`}
              aria-label={`Source ${citation.n}: ${citation.title}`} key={index}>{part}</a> : part;
          })}
        </p>
        {citations.length > 0 && (
          <section aria-label="Sources" className="mt-3 space-y-3 text-left text-xs text-atlas-muted">
            <h3 className="font-semibold text-atlas-ink">Sources</h3>
            {citations.map((citation) => (
              <div id={`${messageId}-source-${citation.n}`} key={citation.n} tabIndex={-1}>
                <p className="font-semibold text-atlas-ink">[{citation.n}] {citation.title}</p>
                <p className="whitespace-pre-wrap">{citation.quote}</p>
                <p>{citation.doc_id}</p>
              </div>
            ))}
          </section>
        )}
      </div>
    </div>
  );
}
