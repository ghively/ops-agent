"use client";

import { CopilotKit } from "@copilotkit/react-core";
import { CopilotChatConfigurationProvider } from "@copilotkit/react-core/v2";
import { ChatSessionProvider, useChatSession } from "@/components/chat/chat-session";
import { ChatThreadProvider, useChatThread } from "@/components/chat/chat-thread";
import { ThemeProvider } from "@/hooks/use-theme";

export function Providers({ children }: { children: React.ReactNode }) {
  return (
    <ThemeProvider>
      <ChatSessionProvider>
        <ThreadProviders>
          <ChatProviders>{children}</ChatProviders>
        </ThreadProviders>
      </ChatSessionProvider>
    </ThemeProvider>
  );
}

function ThreadProviders({ children }: { children: React.ReactNode }) {
  const { newChat } = useChatSession();
  return <ChatThreadProvider onReset={newChat}>{children}</ChatThreadProvider>;
}

function ChatProviders({ children }: { children: React.ReactNode }) {
  const { session } = useChatSession();
  const { threadId } = useChatThread();
  return (
    <CopilotKit key={session} runtimeUrl="/api/copilotkit" showDevConsole={false} enableInspector={false}>
      <CopilotChatConfigurationProvider threadId={threadId}>
        {children}
      </CopilotChatConfigurationProvider>
    </CopilotKit>
  );
}
