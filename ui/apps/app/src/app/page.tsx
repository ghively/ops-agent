"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { SlashContext, OpsChatView } from "@/components/chat/oa-chat-view";
import { OpsPanel } from "@/components/panels/ops-panel";
import { ModelMeter } from "@/components/panels/model-meter";
import { postPanel } from "@/lib/oa-api";
import { newId } from "@/lib/ids";
import { ReaderScrollView } from "@/components/chat/reader-scroll-view";
import { OpsAssistantMessage } from "@/components/chat/oa-assistant-message";
import { OpsSuggestionPill } from "@/components/chat/oa-suggestion-pill";
import { OpsHome } from "@/components/oa-home";
import { Icon } from "@/components/icons";
import { HistoryPanel } from "@/components/chat/history-panel";
import { VoiceButton } from "@/components/chat/voice-button";
import { useChatThread } from "@/components/chat/chat-thread";
import { SendPromptProvider } from "@/hooks/use-send-prompt";
import { chatTitle, saveChat } from "@/lib/chat-history";
import { CopilotChat, useAgent, useCopilotKit } from "@copilotkit/react-core/v2";
import { useApproval, useExampleSuggestions, useOpsToolCards } from "@/hooks";

const SLASH = /^\/(status|alerts|logs|backup|help)\b/i;

export default function HomePage() {
  useOpsToolCards();
  useExampleSuggestions();
  useApproval();
  const { agent } = useAgent();
  const thread = useChatThread();
  const [historyOpen, setHistoryOpen] = useState(false);
  const [panelOpen, setPanelOpen] = useState(false);
  const [user, setUser] = useState<string | null>(null);
  const { copilotkit } = useCopilotKit();
  const [error, setError] = useState<string | null>(null);
  const [retrying, setRetrying] = useState(false);
  const retryingRef = useRef(false);
  const chatRoot = useRef<HTMLDivElement>(null);
  const latestQuestion = agent.messages.filter((message) => message.role === "user").at(-1)?.id;

  // Move only when a question is submitted. Streamed text and growing visuals
  // must never take scroll ownership from the reader.
  useEffect(() => {
    if (!latestQuestion || !chatRoot.current) return;
    const root = chatRoot.current;
    const revealQuestion = () => {
      const question = Array.from(root.querySelectorAll<HTMLElement>('[data-testid="copilot-user-message"]'))
        .find((element) => element.dataset.messageId === latestQuestion);
      if (!question) return false;
      question.scrollIntoView?.({ block: "start", behavior: "instant" });
      return true;
    };
    if (revealQuestion()) return;
    const observer = new MutationObserver(() => {
      if (revealQuestion()) observer.disconnect();
    });
    observer.observe(root, { childList: true, subtree: true });
    return () => observer.disconnect();
  }, [latestQuestion]);

  useEffect(() => {
    const subscription = agent.subscribe({
      onRunInitialized: () => setError(null),
      onRunFinishedEvent: () => setError(null),
    });
    return () => subscription.unsubscribe();
  }, [agent]);

  // Who the agent sees (Tailscale identity; "guest" on the LAN).
  useEffect(() => {
    fetch("/api/agent/whoami", { cache: "no-store" })
      .then((response) => (response.ok ? response.json() : null))
      .then((body) => body?.user && setUser(String(body.user)))
      .catch(() => {});
  }, []);

  // Cards and the voice button send follow-ups as if the user typed them.
  const send = useCallback(async (text: string) => {
    if (agent.isRunning || retryingRef.current || !text.trim()) return;
    setPanelOpen(false);
    agent.addMessage({ id: newId("msg"), role: "user", content: text.trim() });
    try {
      await copilotkit.runAgent({ agent });
    } catch {
      setError("The agent is unavailable. Check that ops-agent is running, then retry.");
    }
  }, [agent, copilotkit]);

  // Slash commands are answered by the agent server's model-free /panel/slash and shown as chat messages.
  // Their ids start with "slash-" so the assistant message hides Save to KB on them.
  const slash = useCallback((raw: string) => {
    const text = raw.trim();
    if (!SLASH.test(text)) return false;
    if (agent.isRunning) return true;
    agent.addMessage({ id: newId("msg"), role: "user", content: text });
    postPanel<{ markdown: string }>("panel/slash", { message: text })
      .then((body) => agent.addMessage({ id: `slash-${newId("msg")}`, role: "assistant", content: body.markdown }))
      .catch((e) => agent.addMessage({ id: `slash-${newId("msg")}`, role: "assistant", content: `Slash command failed: ${e instanceof Error ? e.message : e}` }));
    return true;
  }, [agent]);

  // A reopened chat: put its messages back once the fresh agent is ready.
  const { restore, clearRestore, threadId } = thread;
  useEffect(() => {
    if (!restore) return;
    agent.setMessages(restore as typeof agent.messages);
    clearRestore();
  }, [restore, clearRestore, agent]);

  // Keep this chat in the browser's recent list after each finished answer.
  const messageCount = agent.messages.length;
  useEffect(() => {
    if (agent.isRunning || restore) return;
    const messages = agent.messages;
    if (!messages.some((message) => message.role === "user")) return;
    saveChat({ id: threadId, title: chatTitle(messages), updatedAt: Date.now(), messages: JSON.parse(JSON.stringify(messages)) });
  }, [messageCount, agent.isRunning, agent, threadId, restore]);

  const retry = async () => {
    if (retryingRef.current || agent.isRunning) return;
    retryingRef.current = true;
    setRetrying(true);
    setError(null);
    try {
      await copilotkit.runAgent({ agent });
    } catch {
      setError("The agent is unavailable. Check that ops-agent is running, then retry.");
    } finally {
      retryingRef.current = false;
      setRetrying(false);
    }
  };

  return (
    <div className={`chat-app ${agent.messages.length === 0 ? "chat-app--home" : ""}`}>
      <a className="chat-skip" href="#main-content">
        Skip to chat
      </a>
      <header className="chat-header">
        <span className="chat-name">
          <span className="chat-mark" aria-hidden="true"><Icon name="server" size={12} /></span>Ops Agent
          {user && <span className="chat-user" title="Who the agent sees (Tailscale identity)">{user}</span>}
        </span>
        <nav aria-label="Main navigation">
          <ModelMeter />
          <button type="button" className="chat-icon-button oa-panel-toggle" onClick={() => setPanelOpen(true)} aria-label="Alerts, services and approvals" title="Alerts, services and approvals">
            <Icon name="panel" size={16} />
          </button>
          <VoiceButton onText={send} disabled={agent.isRunning || retrying} />
          <button type="button" className="chat-icon-button" onClick={() => setHistoryOpen(true)} aria-label="Recent chats" title="Recent chats">
            <Icon name="history" size={16} />
          </button>
          <button type="button" className="chat-labeled" onClick={thread.startNew} disabled={agent.isRunning || retrying} aria-label="New chat">
            <Icon name="plus" size={15} /><span>New chat</span>
          </button>
        </nav>
      </header>
      {historyOpen && (
        <HistoryPanel
          currentId={threadId}
          onClose={() => setHistoryOpen(false)}
          onOpen={(chat) => {
            setHistoryOpen(false);
            if (chat.id !== threadId) thread.open(chat);
          }}
        />
      )}
      <SendPromptProvider value={send}>
      <div className="oa-body">
      <main id="main-content" className="chat-main" data-running={agent.isRunning ? "true" : "false"}>
        {error && (
          <div className="chat-error" role="alert">
            <p>{error}</p>
            <button type="button" onClick={retry} disabled={retrying || agent.isRunning}>
              Retry answer
            </button>
          </div>
        )}
        <SlashContext.Provider value={slash}>
          <div className="chat-content" ref={chatRoot}>
            <CopilotChat
              chatView={OpsChatView}
              autoScroll={false}
              scrollView={ReaderScrollView}
              suggestionView={{ suggestion: OpsSuggestionPill }}
              messageView={{ assistantMessage: OpsAssistantMessage }}
              onError={() => setError("Something interrupted the answer. Try again or send another message.")}
              labels={{
                welcomeMessageText: "What do you need?",
                chatInputPlaceholder: "Ask about your services or runbooks… (/status /alerts /logs /backup)",
                chatDisclaimerText: "Answers come from the knowledge base and live checks. Changes wait for your Approve.",
              }}
            />
          </div>
        </SlashContext.Provider>
        {agent.messages.length === 0 && <OpsHome />}
      </main>
      <div className={`oa-panel-wrap ${panelOpen ? "oa-panel-wrap--open" : ""}`}>
        <OpsPanel onClose={() => setPanelOpen(false)} />
      </div>
      </div>
      </SendPromptProvider>
    </div>
  );
}
