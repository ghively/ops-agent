"use client";

import { useCallback, useEffect, useRef, useState } from "react";

/** GET a model-free agent panel endpoint through /api/agent, optionally re-polling. */
export function usePanel<T>(path: string, everyMs = 0) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const alive = useRef(true);
  const load = useCallback(async () => {
    setLoading(true);
    try {
      const response = await fetch(`/api/agent/${path}`, { cache: "no-store" });
      const body = await response.json();
      if (!alive.current) return;
      if (!response.ok) throw new Error(body?.detail || body?.error || `HTTP ${response.status}`);
      setData(body as T);
      setError(null);
    } catch (e) {
      if (alive.current) setError(e instanceof Error ? e.message : "unavailable");
    } finally {
      if (alive.current) setLoading(false);
    }
  }, [path]);
  useEffect(() => {
    alive.current = true;
    const first = window.setTimeout(load, 0);  // not synchronously in the effect body (react-hooks/set-state-in-effect)
    const timer = everyMs ? window.setInterval(() => document.visibilityState === "visible" && load(), everyMs) : 0;
    return () => { alive.current = false; window.clearTimeout(first); if (timer) window.clearInterval(timer); };
  }, [load, everyMs]);
  return { data, error, loading, reload: load };
}

export async function postPanel<T>(path: string, body: unknown): Promise<T> {
  const response = await fetch(`/api/agent/${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data?.detail || data?.error || `HTTP ${response.status}`);
  return data as T;
}

/** Browser-reachable KiwiFS URL, inlined at build time (ui/Dockerfile ARG NEXT_PUBLIC_KIWI_URL). Empty = no KB links. */
export const KIWI_PUBLIC = (process.env.NEXT_PUBLIC_KIWI_URL || "").replace(/\/+$/, "");

/** KiwiFS web UI link for a knowledge base page path, or null when NEXT_PUBLIC_KIWI_URL was not set at build. */
export function kiwiPageUrl(path: string): string | null {
  if (!KIWI_PUBLIC) return null;
  return `${KIWI_PUBLIC}/page/${path.split("/").map(encodeURIComponent).join("/")}`;
}
