"use client";

import { useEffect, useRef, useState } from "react";
import { Icon } from "@/components/icons";
import { loadChats, removeChat, whenLabel, type SavedChat } from "@/lib/chat-history";

/** Recent chats in this browser. Pick one to pick up where you left off. */
export function HistoryPanel({ currentId, onOpen, onClose }: {
  currentId: string;
  onOpen: (chat: SavedChat) => void;
  onClose: () => void;
}) {
  // The panel only mounts in the browser, on open, so read storage up front.
  const [chats, setChats] = useState<SavedChat[]>(loadChats);
  const panel = useRef<HTMLDivElement>(null);

  useEffect(() => {
    panel.current?.focus();
    const onKey = (event: KeyboardEvent) => event.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  return (
    <div className="history-backdrop" onClick={onClose}>
      <div
        ref={panel}
        className="history-panel"
        role="dialog"
        aria-modal="true"
        aria-label="Recent chats"
        tabIndex={-1}
        onClick={(event) => event.stopPropagation()}
      >
        <header>
          <h2>Recent chats</h2>
          <button type="button" className="history-close" onClick={onClose} aria-label="Close">
            <Icon name="x" size={16} />
          </button>
        </header>
        {chats.length === 0 ? (
          <p className="history-empty">Your chats will show up here. They stay in this browser.</p>
        ) : (
          <ul>
            {chats.map((chat) => (
              <li key={chat.id} className={chat.id === currentId ? "is-current" : undefined}>
                <button type="button" className="history-open" onClick={() => onOpen(chat)}>
                  <span className="history-title">{chat.title}</span>
                  <span className="history-when">{chat.id === currentId ? "Open now" : whenLabel(chat.updatedAt)}</span>
                </button>
                <button
                  type="button"
                  className="history-remove"
                  aria-label={`Delete ${chat.title}`}
                  onClick={() => {
                    removeChat(chat.id);
                    setChats(loadChats());
                  }}
                >
                  <Icon name="x" size={14} />
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
