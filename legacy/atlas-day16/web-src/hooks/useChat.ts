import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError } from "../api/client";
import {
  createChatSession,
  streamChat,
  type ChatSource,
} from "../api/sse";

export type ChatMessage = {
  id: string;
  role: "assistant" | "user";
  content: string;
  timestamp: string;
  status: "sending" | "sent" | "error" | "stopped";
  citations?: ChatSource[];
};

export type MessageSender = (
  content: string,
  signal: AbortSignal,
  onToken: (token: string) => void,
  onSources: (sources: ChatSource[]) => void,
  sessionId: string | null,
  onSessionId: (sessionId: string) => void,
) => Promise<void | ChatSource[]>;

const welcomeMessage: ChatMessage = {
  id: "welcome",
  role: "assistant",
  content:
    "Ask me a question about the support knowledge base.",
  timestamp: "Just now",
  status: "sent",
};

function formatTime(): string {
  return new Intl.DateTimeFormat("en-US", {
    hour: "numeric",
    minute: "2-digit",
  }).format(new Date());
}

export const sendAtlasMessage: MessageSender = async (
  content,
  signal,
  onToken,
  onSources,
  currentSessionId,
  onSessionId,
) => {
  let sessionId = currentSessionId;
  if (!sessionId) {
    sessionId = await createChatSession(signal);
    onSessionId(sessionId);
  }
  return streamChat(
    { message: content, session_id: sessionId },
    signal,
    onToken,
    onSources,
  );
};

function formatError(error: unknown): string {
  if (error instanceof ApiError) {
    switch (error.kind) {
      case "client":
        return `Request rejected${error.status ? ` (${error.status})` : ""}: ${error.message}`;
      case "server":
        return `Atlas service error${error.status ? ` (${error.status})` : ""}: ${error.message}`;
      case "timeout":
        return error.message;
      case "network":
        return `Network error: ${error.message}`;
      case "aborted":
        return "The request was cancelled.";
    }
  }
  return error instanceof Error ? error.message : "The answer stream failed.";
}

type ActiveRequest = {
  controller: AbortController;
  content: string;
  userMessageId: string;
  assistantMessageId: string;
};

export function useChat(sender: MessageSender = sendAtlasMessage) {
  const [messages, setMessages] = useState<ChatMessage[]>([welcomeMessage]);
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [streamStatus, setStreamStatus] = useState<
    "idle" | "waiting" | "streaming" | "complete" | "stopped"
  >("idle");
  const [firstTokenMs, setFirstTokenMs] = useState<number | null>(null);
  const activeRequest = useRef<ActiveRequest | null>(null);
  const failedRequest = useRef<ActiveRequest | null>(null);
  const sessionId = useRef<string | null>(null);
  const nextMessageId = useRef(0);

  useEffect(
    () => () => {
      activeRequest.current?.controller.abort();
      activeRequest.current = null;
    },
    [],
  );

  const sendMessage = useCallback(
    async (content: string): Promise<boolean> => {
      const trimmedContent = content.trim();
      if (!trimmedContent || activeRequest.current) {
        return false;
      }

      const controller = new AbortController();
      const request: ActiveRequest = {
        controller,
        content: trimmedContent,
        userMessageId: `user-${++nextMessageId.current}`,
        assistantMessageId: `assistant-${++nextMessageId.current}`,
      };
      activeRequest.current = request;
      failedRequest.current = null;
      setMessages((current) => [
        ...current,
        {
          id: request.userMessageId,
          role: "user",
          content: trimmedContent,
          timestamp: formatTime(),
          status: "sending",
        },
        {
          id: request.assistantMessageId,
          role: "assistant",
          content: "",
          timestamp: formatTime(),
          status: "sending",
        },
      ]);
      setIsLoading(true);
      setError(null);
      setStreamStatus("waiting");
      setFirstTokenMs(null);
      const startedAt = performance.now();
      let receivedToken = false;

      try {
        const citations = await sender(trimmedContent, controller.signal, (token) => {
          if (!receivedToken) {
            receivedToken = true;
            setFirstTokenMs(Math.round(performance.now() - startedAt));
            setStreamStatus("streaming");
          }
          setMessages((current) =>
            current.map((message) =>
              message.id === request.assistantMessageId
                ? { ...message, content: message.content + token }
                : message,
            ),
          );
        }, (sources) => {
          setMessages((current) =>
            current.map((message) =>
              message.id === request.assistantMessageId
                ? { ...message, citations: sources }
                : message,
            ),
          );
        }, sessionId.current, (nextSessionId) => {
          sessionId.current = nextSessionId;
        });
        if (controller.signal.aborted) {
          return false;
        }

        setMessages((current) =>
          current.map((message) =>
            message.id === request.userMessageId ||
            message.id === request.assistantMessageId
                ? { ...message, status: "sent" as const,
                  ...(message.id === request.assistantMessageId && citations ? { citations } : {}) }
              : message,
          ),
        );
        setStreamStatus("complete");
        return true;
      } catch (sendError) {
        if (controller.signal.aborted) {
          return false;
        }

        failedRequest.current =
          sendError instanceof ApiError && sendError.kind === "client"
            ? null
            : request;
        setMessages((current) =>
          current.flatMap((message) => {
            if (
              !receivedToken &&
              (message.id === request.userMessageId ||
                message.id === request.assistantMessageId)
            ) {
              return [];
            }
            if (
              message.id === request.userMessageId ||
              message.id === request.assistantMessageId
            ) {
              return [
                {
                  ...message,
                  status:
                    message.id === request.assistantMessageId
                      ? ("error" as const)
                      : ("sent" as const),
                },
              ];
            }
            return [message];
          }),
        );
        setError(formatError(sendError));
        setStreamStatus("idle");
        return false;
      } finally {
        if (activeRequest.current === request) {
          activeRequest.current = null;
        }
        if (!controller.signal.aborted) {
          setIsLoading(false);
        }
      }
    },
    [sender],
  );

  const stopMessage = useCallback(() => {
    const request = activeRequest.current;
    if (!request) {
      return;
    }
    failedRequest.current = request;
    request.controller.abort();
    activeRequest.current = null;
    setMessages((current) =>
      current.map((message) =>
        message.id === request.userMessageId ||
        message.id === request.assistantMessageId
          ? {
              ...message,
              status:
                message.id === request.assistantMessageId
                  ? ("stopped" as const)
                  : ("sent" as const),
            }
          : message,
      ),
    );
    setError(null);
    setIsLoading(false);
    setStreamStatus("stopped");
  }, []);

  const retryLast = useCallback(async () => {
    const request = failedRequest.current;
    if (!request || activeRequest.current) {
      return false;
    }
    setMessages((current) =>
      current.filter(
        (message) =>
          message.id !== request.userMessageId &&
          message.id !== request.assistantMessageId,
      ),
    );
    failedRequest.current = null;
    return sendMessage(request.content);
  }, [sendMessage]);

  return {
    messages,
    isLoading,
    error,
    streamStatus,
    firstTokenMs,
    canRetry: failedRequest.current !== null,
    sendMessage,
    stopMessage,
    retryLast,
  };
}
