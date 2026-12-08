"use client";

import { useEffect, useState } from "react";
import { ServiceTiles, type ServiceRow } from "@/components/generative-ui/oa-cards/service-status";

/** Empty-chat home: live service tiles straight from the agent's /status (model-free, read-only). */
export function OpsHome() {
  const [rows, setRows] = useState<ServiceRow[] | null>(null);
  const [error, setError] = useState(false);
  useEffect(() => {
    let alive = true;
    fetch("/api/agent/status", { cache: "no-store" })
      .then((response) => (response.ok ? response.json() : Promise.reject(new Error(String(response.status)))))
      .then((body: { services?: { name: string; up: boolean; detail: string }[] }) => {
        if (!alive) return;
        setRows((body.services || []).map((s) => ({
          name: s.name,
          state: s.up ? "up" : s.detail.startsWith("answering") ? "warn" : s.detail.startsWith("DOWN") ? "down" : "unknown",
          detail: s.detail.replace(/^up\s*/, "").replace(/^\((.*)\)$/, "$1"),
        })));
      })
      .catch(() => alive && setError(true));
    return () => { alive = false; };
  }, []);
  if (error) return <p className="oa-home__note">Live status is unavailable right now.</p>;
  if (!rows) return <p className="oa-home__note">Checking services…</p>;
  return (
    <div className="oa-home">
      <ServiceTiles rows={rows} title="Right now" />
    </div>
  );
}
