/**
 * Recent chats, kept in this browser only (localStorage). Nothing is sent
 * anywhere. Every access is guarded: private windows and blocked storage just
 * mean no history.
 */
export interface SavedChat {
  id: string;
  title: string;
  updatedAt: number;
  messages: unknown[];
}

const KEY = "ops-ui:chats";
export const MAX_CHATS = 20;
const MAX_CHAT_BYTES = 400_000;

function read(): SavedChat[] {
  try {
    const raw = window.localStorage.getItem(KEY);
    const list = raw ? JSON.parse(raw) : [];
    return Array.isArray(list)
      ? list.filter((c) => c && typeof c.id === "string" && Array.isArray(c.messages))
      : [];
  } catch {
    return [];
  }
}

function write(list: SavedChat[]): void {
  try {
    window.localStorage.setItem(KEY, JSON.stringify(list));
  } catch {
    // storage full or blocked: drop the oldest half and try once more
    try {
      window.localStorage.setItem(KEY, JSON.stringify(list.slice(0, Math.ceil(list.length / 2))));
    } catch {
      // give up quietly; history is a convenience
    }
  }
}

export function loadChats(): SavedChat[] {
  return read().sort((a, b) => b.updatedAt - a.updatedAt);
}

export function saveChat(chat: SavedChat): void {
  if (!chat.id || chat.messages.length === 0) return;
  if (JSON.stringify(chat.messages).length > MAX_CHAT_BYTES) return;
  const others = read().filter((c) => c.id !== chat.id);
  write([chat, ...others].sort((a, b) => b.updatedAt - a.updatedAt).slice(0, MAX_CHATS));
}

export function removeChat(id: string): void {
  write(read().filter((c) => c.id !== id));
}

/** The first thing the user asked, shortened, as the chat's name. */
export function chatTitle(messages: unknown[]): string {
  for (const message of messages) {
    const m = message as { role?: string; content?: unknown };
    if (m?.role === "user" && typeof m.content === "string" && m.content.trim()) {
      const text = m.content.trim().replace(/\s+/g, " ");
      return text.length > 60 ? `${text.slice(0, 57)}…` : text;
    }
  }
  return "Chat";
}

/** "Just now", "5 min ago", "Yesterday", or a date. */
export function whenLabel(time: number, now = Date.now()): string {
  const minutes = Math.round((now - time) / 60_000);
  if (minutes < 1) return "Just now";
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return hours === 1 ? "1 hour ago" : `${hours} hours ago`;
  if (hours < 48) return "Yesterday";
  return new Date(time).toLocaleDateString(undefined, { month: "short", day: "numeric" });
}
