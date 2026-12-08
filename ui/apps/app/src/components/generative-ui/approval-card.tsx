"use client";

import { useState } from "react";
import { Icon } from "@/components/icons";

export interface ApprovalRequest {
  id: string;
  toolCallId?: string;
  tool?: string;
  args?: Record<string, unknown>;
  message?: string;
}

export interface ApprovalCardProps {
  interrupts: ApprovalRequest[];
  canApprove: boolean;
  onAnswer: (approved: boolean) => void;
}

/** Plain-English line for each destructive tool, so the card says what will happen before the details. */
const WHAT: Record<string, (a: Record<string, unknown>) => string> = {
  prom_reload: () => "Reload Prometheus config and rules from disk.",
  prom_config_set: (a) => `Replace prometheus.yml (${String(a.message ?? "no message")}).`,
  obs_config_set: (a) => `Replace the ${String(a.kind)} config (${String(a.message ?? "no message")}). Validated, applied and git-committed.`,
  obs_config_rollback: (a) => `Roll the ${String(a.kind)} config back to its previous committed version.`,
  obs_container_restart: (a) => `Restart ${String(a.name)}.`,
  grafana_dashboard_upsert: () => "Create or replace a Grafana dashboard.",
  grafana_dashboard_delete: (a) => `Delete Grafana dashboard ${String(a.uid)}.`,
  grafana_datasource_upsert: () => "Create or replace a Grafana data source.",
  grafana_datasource_delete: (a) => `Delete Grafana data source ${String(a.uid)}.`,
  grafana_alert_rule_upsert: () => "Create or replace a Grafana alert rule.",
  grafana_alert_rule_delete: (a) => `Delete Grafana alert rule ${String(a.uid)}.`,
  grafana_silence_expire: (a) => `End silence ${String(a.silence_id)} now.`,
  grafana_user_admin: (a) => `Grafana user admin: ${String(a.action)} ${String(a.login ?? "")}.`,
  wazuh_restart_agent: (a) => `Restart Wazuh agent ${String(a.agent_id)}.`,
  wazuh_manager_restart: () => "Restart the Wazuh manager.",
  kb_save: (a) => `Save "${String(a.title ?? "untitled")}" as a draft ${String(a.kind ?? "note")} in the knowledge base's agent space (runs/agent/…). The curated knowledge base is not touched.`,
  approval_selftest: () => "Approval self-test: changes nothing, only answers 'approved ok'.",
};

export function describeAction(tool = "", args: Record<string, unknown> = {}): string {
  return WHAT[tool]?.(args) ?? `Run ${tool}.`;
}

function shortArgs(args: Record<string, unknown> = {}): string {
  const text = JSON.stringify(args, (_key, value) =>
    typeof value === "string" && value.length > 600 ? `${value.slice(0, 600)}… (${value.length} chars)` : value, 2);
  return text === "{}" ? "(no arguments)" : text;
}

/**
 * the upstream UI's approve/decline card, driven by the agent's native interrupt: the run is paused on the server and
 * the tool has not run. Approve resumes it with {approved: true}; Decline cancels the tool.
 */
export function ApprovalCard({ interrupts, canApprove, onAnswer }: ApprovalCardProps) {
  const [answer, setAnswer] = useState<"approved" | "declined" | null>(null);
  const answerWith = (approved: boolean) => {
    if (answer) return;
    setAnswer(approved ? "approved" : "declined");
    onAnswer(approved);
  };
  return (
    <div className="media-approval oa-approval" role="group" aria-label="Approve action" data-testid="oa-approval">
      <div className="media-approval__body">
        <p className={`media-approval__eyebrow${answer ? ` media-approval__eyebrow--${answer}` : ""}`}>
          {answer === "approved" ? "Approved" : answer === "declined" ? "Declined" : "Needs your OK · nothing has run yet"}
        </p>
        {interrupts.map((item) => (
          <div key={item.id} className="oa-approval__item">
            <p className="media-approval__title oa-approval__tool">{item.tool}</p>
            <p className="media-approval__summary">{describeAction(item.tool, item.args)}</p>
            <details className="media-approval__details">
              <summary>Exact action</summary>
              <pre>{shortArgs(item.args)}</pre>
            </details>
          </div>
        ))}
        {answer === "approved" && (
          <p className="media-approval__result media-approval__result--yes" role="status">
            <Icon name="check" size={15} strokeWidth={2.25} /> Approved. Running it now.
          </p>
        )}
        {answer === "declined" && (
          <p className="media-approval__result media-approval__result--no" role="status">
            <Icon name="x" size={14} strokeWidth={2.25} /> Declined. Nothing was changed.
          </p>
        )}
        {!canApprove && !answer && (
          <p className="media-approval__result">Only signed-in users can approve. Sign in (token, Tailscale or LAN identity) to approve.</p>
        )}
        {!answer && (
          <div className="media-approval__actions">
            <button type="button" className="media-approval__yes" onClick={() => answerWith(true)} disabled={!canApprove}>
              Approve
            </button>
            <button type="button" className="media-approval__no" onClick={() => answerWith(false)}>Decline</button>
          </div>
        )}
      </div>
    </div>
  );
}
