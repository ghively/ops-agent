"use client";

import { useState } from "react";
import { useSendPrompt } from "@/hooks/use-send-prompt";
import { usePanel } from "@/lib/oa-api";

type NodeId = number | string;

interface MapNode {
  id: NodeId;
  label: string;
  self: boolean;
  pos: [number, number] | null;
  name: string;
  role: string;
  state: "up" | "warn" | "down";
  checks: { name: string; ok: boolean; detail: string }[];
  alerts: string[];
  grafana: string | null;
  prompt: string;
}

interface MapBody { nodes: MapNode[]; edges: [NodeId, NodeId, string][]; checked: string }

/**
 * Layout (viewBox 340 x 300) from the agent's service map (SERVICE_MAP_FILE): a node's `pos` when the site set one,
 * otherwise the agent in the middle and the other nodes evenly on a ring around it.
 */
export function layout(nodes: Pick<MapNode, "id" | "self" | "pos">[]): Map<string, [number, number]> {
  const out = new Map<string, [number, number]>();
  const ring = nodes.filter((n) => !n.pos && !n.self);
  nodes.forEach((n) => {
    if (n.pos) out.set(String(n.id), n.pos);
    else if (n.self) out.set(String(n.id), [170, 150]);
  });
  ring.forEach((n, i) => {
    const a = -Math.PI / 2 + (2 * Math.PI * i) / Math.max(ring.length, 1);
    out.set(String(n.id), [Math.round(170 + 120 * Math.cos(a)), Math.round(150 + 115 * Math.sin(a))]);
  });
  return out;
}
const COLOR = { up: "#3ecf8e", warn: "#f2b33d", down: "#ff6b6b" } as const;

/** Live map of the platform's hosts/services, coloured by health; click a node to ask the agent about it. */
export function ServiceMap() {
  const send = useSendPrompt();
  const { data, error } = usePanel<MapBody>("panel/map", 30_000);
  const [selected, setSelected] = useState<string | null>(null);
  if (!data) return <p className="oa-panel__note">{error ? `Service map unavailable: ${error}` : "Checking services…"}</p>;
  const byId = new Map(data.nodes.map((n) => [String(n.id), n]));
  const POS = layout(data.nodes);
  const current = selected ? byId.get(selected) : null;
  return (
    <div className="oa-panel__section" data-testid="oa-map">
      <svg className="oa-map" viewBox="-10 0 360 300" role="img" aria-label="Service map">
        {data.edges.map(([a, b, label]) => {
          const [x1, y1] = POS.get(String(a)) ?? [0, 0];
          const [x2, y2] = POS.get(String(b)) ?? [0, 0];
          return <line key={`${a}-${b}-${label}`} x1={x1} y1={y1} x2={x2} y2={y2} className="oa-map__edge"><title>{label}</title></line>;
        })}
        {data.nodes.map((n) => {
          const key = String(n.id);
          const [x, y] = POS.get(key) ?? [0, 0];
          return (
            <g key={key} className={`oa-map__node ${selected === key ? "oa-map__node--on" : ""}`} transform={`translate(${x} ${y})`}
              role="button" tabIndex={0} aria-label={`${n.label} ${n.name}: ${n.state}`} data-self={n.self ? "true" : undefined}
              onClick={() => setSelected(key)} onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && setSelected(key)}>
              <circle r={n.self ? 22 : 17} fill="var(--media-surface-2)" stroke={COLOR[n.state]} strokeWidth={3} />
              <text y={4} textAnchor="middle" className="oa-map__id">{String(n.id).slice(0, 4)}</text>
              <text y={n.self ? 36 : 31} textAnchor="middle" className="oa-map__label">{n.name}</text>
            </g>
          );
        })}
      </svg>
      <p className="oa-map__legend">
        <span><i style={{ background: COLOR.up }} /> up</span><span><i style={{ background: COLOR.warn }} /> check</span>
        <span><i style={{ background: COLOR.down }} /> down</span><span className="oa-map__checked">checked {data.checked.slice(11, 16)}Z</span>
      </p>
      {current ? (
        <div className="oa-map__detail" data-testid="oa-map-detail">
          <p className="oa-map__title">{current.label} · {current.name}</p>
          <p className="oa-map__role">{current.role}</p>
          <ul>
            {current.checks.map((c) => (
              <li key={c.name}><span className={`media-dot media-dot--${c.ok ? "done" : "bad"}`} aria-hidden="true" /> {c.name}: {c.detail}</li>
            ))}
            {current.alerts.map((a) => <li key={a}><span className="media-dot media-dot--warn" aria-hidden="true" /> firing: {a}</li>)}
          </ul>
          <div className="oa-alert__actions">
            <button type="button" onClick={() => send?.(current.prompt)} disabled={!send}>Ask about it</button>
            {current.grafana && <a href={current.grafana} target="_blank" rel="noreferrer">Dashboard</a>}
          </div>
        </div>
      ) : (
        <p className="oa-panel__note">Click a node for its checks, logs and dashboard.</p>
      )}
    </div>
  );
}
