"use client";

import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from "react";
import type { SavedChat } from "@/lib/chat-history";

import { newId as makeId } from "@/lib/ids";

const newId = () => makeId("chat");

interface ChatThread {
  threadId: string;
  /** Messages to put back into the agent after a saved chat is reopened. */
  restore: unknown[] | null;
  clearRestore: () => void;
  startNew: () => void;
  open: (chat: SavedChat) => void;
}

const ChatThreadContext = createContext<ChatThread | null>(null);

/** Which conversation is on screen. Reopening a saved chat reuses its id. */
export function ChatThreadProvider({ children, onReset }: { children: ReactNode; onReset: () => void }) {
  const [threadId, setThreadId] = useState(newId);
  const [restore, setRestore] = useState<unknown[] | null>(null);
  const startNew = useCallback(() => {
    setThreadId(newId());
    setRestore(null);
    onReset();
  }, [onReset]);
  const open = useCallback((chat: SavedChat) => {
    setThreadId(chat.id);
    setRestore(chat.messages);
    onReset();
  }, [onReset]);
  const value = useMemo(
    () => ({ threadId, restore, clearRestore: () => setRestore(null), startNew, open }),
    [threadId, restore, startNew, open],
  );
  return <ChatThreadContext.Provider value={value}>{children}</ChatThreadContext.Provider>;
}

export function useChatThread(): ChatThread {
  const value = useContext(ChatThreadContext);
  if (!value) throw new Error("useChatThread must be used inside ChatThreadProvider");
  return value;
}
