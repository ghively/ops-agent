"use client";

import { usePanel } from "@/lib/oa-api";

interface SpendBody {
  available: boolean;
  today?: number;
  month?: number;
  last_model?: string;
  last_route?: string;
  last_at?: string;
  route?: string;
  scope?: string;
  budget?: number;
  budget_reset_at?: string;
  key_alias?: string;
  error?: string;
}

function money(value?: number) {
  return value === undefined ? "?" : value < 1 ? `$${value.toFixed(3)}` : `$${value.toFixed(2)}`;
}

/** Header: which model served the latest answer and what the agent's own LiteLLM key has spent this budget period. */
export function ModelMeter() {
  const { data } = usePanel<SpendBody>("panel/spend", 60_000);
  if (!data) return null;
  const model = data.last_model?.split("/").slice(-1)[0];
  if (!data.available) {
    return <span className="oa-meter" title={data.error || "LiteLLM spend API unavailable"}>spend unavailable</span>;
  }
  return (
    <span className="oa-meter" data-testid="oa-meter"
      title={`Latest model: ${data.last_model ?? "? (none since the agent started)"} via route ${data.last_route ?? data.route ?? "?"} at ${data.last_at ?? "?"}. ${data.scope ?? "agent spend"}; budget resets ${data.budget_reset_at?.slice(0, 10) ?? "?"}.`}>
      {model && <span className="oa-meter__model">{model}</span>}
      <span className="oa-meter__spend">agent spend {money(data.month)}{data.budget ? ` / $${data.budget}` : ""} month</span>
    </span>
  );
}
