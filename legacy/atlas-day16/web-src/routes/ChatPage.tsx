import { ChatPanel } from "../components/ChatPanel";
import { RoutePage } from "./RoutePage";

export default function ChatPage() {
  return (
    <RoutePage
      description="Ask questions about your support team's knowledge base."
      title="Atlas chat"
    >
      <section
        aria-label="Chat"
        className="max-w-3xl rounded-2xl border border-atlas-line bg-white p-5 shadow-sm sm:p-7"
      >
        <ChatPanel />
      </section>
    </RoutePage>
  );
}
