"use client";

import { ToolStep, failed } from "@/components/tool-rendering";
import type { ToolCardProps } from "./registry";

export interface ServiceRow {
  name: string;
  state: "up" | "warn" | "down" | "unknown";
  detail: string;
}

/** Parse service_status's lines: "kiwifs: up (HTTP 200, 12 ms)", "x: answering but HTTP 503", "y: DOWN (...)". */
export function parseServiceLines(text: string | undefined): ServiceRow[] {
  return (text || "").split("\n").map((line) => line.trim()).filter(Boolean).map((line) => {
    const at = line.indexOf(": ");
    const name = at > 0 ? line.slice(0, at) : line;
    const rest = at > 0 ? line.slice(at + 2) : "";
    const state: ServiceRow["state"] = rest.startsWith("up") ? "up"
      : rest.startsWith("answering") ? "warn"
      : rest.startsWith("DOWN") ? "down" : "unknown";
    return { name, state, detail: rest.replace(/^up\s*/, "").replace(/^\((.*)\)$/, "$1") };
  });
}

const TONE = { up: "done", warn: "warn", down: "bad", unknown: "idle" } as const;
const LABEL = { up: "Up", warn: "Degraded", down: "Down", unknown: "Unknown" } as const;

/** Status tiles, one per service. */
export function ServiceTiles({ rows, title = "Services" }: { rows: ServiceRow[]; title?: string }) {
  const down = rows.filter((row) => row.state !== "up").length;
  return (
    <section className="media-card oa-status" aria-label={title} data-testid="oa-status">
      <header className="media-card__head">
        <h3>{title}</h3>
        <p>{rows.length === 0 ? "" : down === 0 ? `All ${rows.length} up` : `${down} of ${rows.length} need a look`}</p>
      </header>
      {rows.length === 0 ? (
        <p className="media-card__empty">No services reported.</p>
      ) : (
        <ul className="media-health oa-status__grid">
          {rows.map((row) => (
            <li key={row.name}>
              <span className={`media-dot media-dot--${TONE[row.state]}`} aria-hidden="true" />
              <div className="media-health__body">
                <p className="media-health__name">{row.name}</p>
                <p className="media-health__detail">{row.detail || "\u00a0"}</p>
              </div>
              <span className={`media-tone media-tone--${TONE[row.state]}`}>{LABEL[row.state]}</span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

/** Card for the service_status tool: the step while it runs, tiles from its real result after. */
export function ServiceStatusCard({ name, status, result }: ToolCardProps) {
  if (status !== "complete" || failed(result)) return <ToolStep name={name} status={status} result={result} />;
  return (
    <div className="oa-toolcard">
      <ToolStep name={name} status={status} result={result} />
      <ServiceTiles rows={parseServiceLines(result)} />
    </div>
  );
}
