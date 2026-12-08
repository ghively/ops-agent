"use client";

import { useEffect, useState } from "react";
import {
  Area, AreaChart, Bar, BarChart, CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from "recharts";
import { z } from "zod";
import { CHART_COLORS } from "./config";

/**
 * {"chart": {"type": "line"|"bar"|"area", "title": "...", "unit": "ms",
 *            "series": [{"name": "...", "points": [[x, y], ...]}]}}
 * x is a unix time (seconds or milliseconds), an ISO date, or any label.
 */
export const ChartSpec = z.object({
  type: z.enum(["line", "bar", "area"]).default("line"),
  title: z.string().optional(),
  unit: z.string().optional(),
  series: z.array(z.object({
    name: z.string(),
    points: z.array(z.tuple([z.union([z.number(), z.string()]), z.number().nullable()])),
  })).min(1),
  /** Set when the chart came from a Prometheus range query: the card can re-run it every 30 s. */
  live: z.object({ query: z.string(), minutes: z.number(), step: z.number().optional() }).optional(),
});
export type ChartSpec = z.infer<typeof ChartSpec>;

/** Find a chart spec in a tool result or fence body (a JSON string or object), else null. */
export function parseChart(value: unknown): ChartSpec | null {
  let body = value;
  if (typeof body === "string") {
    let text = body.trim();
    if (!text.startsWith("{")) {
      // prom_query returns a fenced block (```chart / ```json) followed by a one-line summary.
      const fenced = text.match(/```(?:chart|json)\s*\n(\{[\s\S]*?\})\s*\n```/);
      if (!fenced) return null;
      text = fenced[1];
    }
    try { body = JSON.parse(text); } catch { return null; }
  }
  if (!body || typeof body !== "object") return null;
  const raw = "chart" in body ? (body as { chart: unknown }).chart : body;
  const parsed = ChartSpec.safeParse(raw);
  return parsed.success ? parsed.data : null;
}

function isTime(x: number | string): boolean {
  return typeof x === "number" ? x > 1e9 : /^\d{4}-\d{2}-\d{2}/.test(x);
}

function toMs(x: number | string): number {
  if (typeof x === "string") return Date.parse(x);
  return x > 1e12 ? x : x * 1000;
}

/** Merge every series into one row per x so recharts can draw them together. */
export function chartRows(spec: ChartSpec): { rows: Record<string, number | string | null>[]; time: boolean } {
  const time = spec.series.every((s) => s.points.every(([x]) => isTime(x)));
  const byX = new Map<string, Record<string, number | string | null>>();
  for (const series of spec.series) {
    for (const [x, y] of series.points) {
      const key = time ? String(toMs(x)) : String(x);
      const row = byX.get(key) ?? { x: time ? toMs(x) : x };
      row[series.name] = y;
      byX.set(key, row);
    }
  }
  const rows = [...byX.values()];
  if (time) rows.sort((a, b) => Number(a.x) - Number(b.x));
  return { rows, time };
}

function formatTime(ms: number, spanMs: number): string {
  const date = new Date(ms);
  return spanMs > 2 * 86_400_000
    ? date.toLocaleDateString([], { month: "short", day: "numeric" })
    : date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

const REFRESH_MS = 30_000;

/** Re-run a live chart's Prometheus query every 30 s while the card is on screen and the tab is visible. */
function useLiveChart(initial: ChartSpec, enabled: boolean) {
  const [spec, setSpec] = useState(initial);
  const [updated, setUpdated] = useState<Date | null>(null);
  const [error, setError] = useState(false);
  useEffect(() => {
    if (!enabled || !initial.live) return;
    const live = initial.live;
    let stopped = false;
    const tick = async () => {
      if (document.visibilityState !== "visible") return;
      try {
        const q = new URLSearchParams({ query: live.query, minutes: String(live.minutes), step: String(live.step ?? 0) });
        const response = await fetch(`/api/agent/panel/chart?${q}`, { cache: "no-store" });
        const next = parseChart(await response.json());
        if (!stopped && next) { setSpec({ ...next, live, title: initial.title }); setUpdated(new Date()); setError(false); }
      } catch {
        if (!stopped) setError(true);
      }
    };
    const timer = window.setInterval(tick, REFRESH_MS);
    return () => { stopped = true; window.clearInterval(timer); };
  }, [enabled, initial]);
  return { spec, updated, error };
}

/** A chart card from a JSON series, drawn with recharts (the chart library the upstream UI already ships). */
export function ChartCard({ spec: initial }: { spec: ChartSpec }) {
  const [live, setLive] = useState(Boolean(initial.live));
  const { spec, updated, error } = useLiveChart(initial, live);
  const { rows, time } = chartRows(spec);
  const span = time && rows.length > 1 ? Number(rows.at(-1)!.x) - Number(rows[0].x) : 0;
  const tick = (value: number | string) => (time ? formatTime(Number(value), span) : String(value));
  const Chart = spec.type === "bar" ? BarChart : spec.type === "area" ? AreaChart : LineChart;
  return (
    <section className="media-card oa-chart" aria-label={spec.title || "Chart"} data-testid="oa-chart">
      <header className="media-card__head">
        <h3>{spec.title || "Chart"}</h3>
        {spec.unit && <p>{spec.unit}</p>}
        {initial.live && (
          <button type="button" className={`oa-live ${live ? "oa-live--on" : ""}`} onClick={() => setLive(!live)}
            aria-pressed={live} title="Re-run the Prometheus query every 30 seconds">
            <span className="oa-live__dot" aria-hidden="true" />
            {live ? (error ? "Live · retrying" : updated ? `Live · ${updated.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })}` : "Live · 30 s") : "Paused"}
          </button>
        )}
      </header>
      <div className="oa-chart__plot">
        <ResponsiveContainer width="100%" height={260}>
          <Chart data={rows} margin={{ top: 8, right: 16, bottom: 4, left: 0 }}>
            <CartesianGrid stroke="rgba(255,255,255,0.06)" vertical={false} />
            <XAxis dataKey="x" tickFormatter={tick} stroke="var(--text-tertiary)" tick={{ fontSize: 12 }} minTickGap={24} />
            <YAxis stroke="var(--text-tertiary)" tick={{ fontSize: 12 }} width={48} />
            <Tooltip
              labelFormatter={(value) => tick(value as number | string)}
              contentStyle={{ background: "var(--media-surface-2)", border: "1px solid var(--media-line)", borderRadius: 10 }}
            />
            {spec.series.length > 1 && <Legend />}
            {spec.series.map((series, index) => {
              const color = CHART_COLORS[index % CHART_COLORS.length];
              if (spec.type === "bar") return <Bar key={series.name} dataKey={series.name} fill={color} radius={[4, 4, 0, 0]} isAnimationActive={false} />;
              if (spec.type === "area") return <Area key={series.name} dataKey={series.name} stroke={color} fill={color} fillOpacity={0.18} connectNulls isAnimationActive={false} />;
              return <Line key={series.name} dataKey={series.name} stroke={color} strokeWidth={2} dot={false} connectNulls isAnimationActive={false} />;
            })}
          </Chart>
        </ResponsiveContainer>
      </div>
    </section>
  );
}

/** A ```chart fence: the same JSON, drawn once it is complete. */
export function ChartFence({ code }: { code: string }) {
  const spec = parseChart(code);
  if (!spec) return <div className="oa-visual oa-visual--pending">Drawing chart…</div>;
  return <ChartCard spec={spec} />;
}
