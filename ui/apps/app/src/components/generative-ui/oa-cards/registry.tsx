"use client";

import type { ComponentType } from "react";
import { ToolStep } from "@/components/tool-rendering";
import { ChartCard, parseChart } from "@/components/generative-ui/charts/chart-card";
import { ServiceStatusCard } from "./service-status";
import { KbPageCard, KbSearchCard } from "./kb-cards";

/** What every tool card gets: CopilotKit's tool-call render props. */
export interface ToolCardProps {
  name: string;
  status: "inProgress" | "executing" | "complete";
  parameters: Record<string, unknown>;
  result?: string;
}

/**
 * Generative cards for the agent's backend tools, by tool name (the upstream UI's registration-by-name pattern).
 * To add a card for a new tool: write a component taking ToolCardProps and add `tool_name: Component`
 * here. Tools without an entry get the live step line; any tool whose result is
 * {"chart": {...}} JSON gets a chart card automatically.
 */
export const TOOL_CARDS: Record<string, ComponentType<ToolCardProps>> = {
  service_status: ServiceStatusCard,
  kb_read: KbPageCard,
  kb_search: KbSearchCard,
};

/**
 * ag-ui-strands sends a tool's result JSON-encoded: a Python str arrives as "\"text\\n...\"", a list of
 * content blocks as [{"text": ...}]. Cards want the plain text the tool returned.
 */
export function resultText(result: unknown): string | undefined {
  if (result === undefined || result === null) return undefined;
  if (typeof result !== "string") return JSON.stringify(result);
  const text = result.trim();
  if (text.startsWith('"') || text.startsWith("[")) {
    try {
      const value = JSON.parse(text);
      if (typeof value === "string") return value;
      if (Array.isArray(value)) {
        const joined = value.map((block) => (block && typeof block.text === "string" ? block.text : "")).join("");
        if (joined) return joined;
      }
    } catch {
      // not JSON: use as is
    }
  }
  return result;
}

/** The single wildcard renderer: registered card, else chart-shaped result, else the step line. */
export function renderToolCall(props: { name: string; status: string; parameters: unknown; result?: string }) {
  const card: ToolCardProps = {
    name: props.name,
    status: (props.status as ToolCardProps["status"]) ?? "inProgress",
    parameters: (props.parameters && typeof props.parameters === "object" ? props.parameters : {}) as Record<string, unknown>,
    result: resultText(props.result),
  };
  const Card = TOOL_CARDS[card.name];
  if (Card) return <Card {...card} />;
  const chart = card.status === "complete" ? parseChart(card.result) : null;
  const minutes = Number(card.parameters.range_minutes ?? 0);
  if (chart && card.name === "prom_query" && typeof card.parameters.query === "string" && minutes > 0) {
    // A Prometheus range chart: the card can re-run the same query every 30 s (/api/agent/panel/chart).
    chart.live = { query: card.parameters.query, minutes, step: Number(card.parameters.step_seconds ?? 0) };
  }
  if (chart) {
    return (
      <div className="oa-toolcard">
        <ToolStep name={card.name} status={card.status} result={card.result} />
        <ChartCard spec={chart} />
      </div>
    );
  }
  return <ToolStep name={card.name} status={card.status} result={card.result} />;
}
