"use client";

import { createContext, useContext, useState, type ReactNode } from "react";

/**
 * Chat session state shared by the page and the chat view: the composer draft and a session counter
 * that remounts CopilotKit for a new chat. (The upstream bring-your-own-key dialog is gone: the model keys
 * live on the agent and identity comes from the agent's sign-in rules.)
 */
type ChatSessionValue = {
  session: number;
  newChat: () => void;
  draft: string;
  setDraft: (value: string) => void;
};

const ChatSessionContext = createContext<ChatSessionValue | null>(null);

export function ChatSessionProvider({ children }: { children: ReactNode }) {
  const [session, setSession] = useState(0);
  const [draft, setDraft] = useState("");
  const newChat = () => { setDraft(""); setSession((value) => value + 1); };
  return (
    <ChatSessionContext.Provider value={{ session, newChat, draft, setDraft }}>
      {children}
    </ChatSessionContext.Provider>
  );
}

export function useChatSession() {
  const value = useContext(ChatSessionContext);
  if (!value) throw new Error("ChatSessionProvider is required");
  return value;
}
