"use client";

import { Icon } from "@/components/icons";
import { useSendPrompt } from "@/hooks/use-send-prompt";

export interface ToolStepProps {
  name: string;
  status: string;
  result?: unknown;
  /** Extra text after the label once done, e.g. "6 pages". */
  note?: string;
}

/** Plain-English labels for the agent's tools: [while running, when done]. */
const LABELS: Record<string, [string, string]> = {
  kb_search: ["Searching the knowledge base", "Searched the knowledge base"],
  kb_read: ["Reading the page", "Read the page"],
  service_status: ["Checking services", "Checked services"],
  prom_query: ["Querying Prometheus", "Queried Prometheus"],
  prom_targets: ["Checking scrape targets", "Checked scrape targets"],
  prom_alerts: ["Checking Prometheus alerts", "Checked Prometheus alerts"],
  prom_rules: ["Reading alert rules", "Read alert rules"],
  prom_config_get: ["Reading prometheus.yml", "Read prometheus.yml"],
  prom_config_set: ["Changing prometheus.yml", "Changed prometheus.yml"],
  prom_reload: ["Reloading Prometheus", "Reloaded Prometheus"],
  loki_query: ["Searching logs", "Searched logs"],
  loki_labels: ["Listing log labels", "Listed log labels"],
  grafana_search: ["Searching Grafana", "Searched Grafana"],
  grafana_dashboard_get: ["Reading the dashboard", "Read the dashboard"],
  grafana_alert_rules_list: ["Listing Grafana alert rules", "Listed Grafana alert rules"],
  grafana_silences_list: ["Listing silences", "Listed silences"],
  grafana_silence_create: ["Creating a silence", "Created a silence"],
  wazuh_alerts: ["Checking Wazuh alerts", "Checked Wazuh alerts"],
  wazuh_agents: ["Checking Wazuh agents", "Checked Wazuh agents"],
  wazuh_manager_status: ["Checking the Wazuh manager", "Checked the Wazuh manager"],
  obs_status: ["Checking the observability stack", "Checked the observability stack"],
  obs_container_logs: ["Reading service logs", "Read service logs"],
  obs_config_get: ["Reading the config", "Read the config"],
  obs_config_set: ["Changing the config", "Changed the config"],
  obs_config_rollback: ["Rolling the config back", "Rolled the config back"],
  obs_container_restart: ["Restarting the service", "Restarted the service"],
  mlwiki_find_models: ["Searching MLWiki", "Searched MLWiki"],
  mlwiki_related_models: ["Looking up related models", "Looked up related models"],
  mlwiki_find_categories: ["Browsing MLWiki categories", "Browsed MLWiki categories"],
  approval_selftest: ["Running the approval self-test", "Ran the approval self-test"],
};

/** A destructive tool the user declined (ag-ui-strands cancels it with this text). */
export function denied(result: unknown): boolean {
  return typeof result === "string" && /user denied approval|user declined/i.test(result);
}

export function toolLabel(name: string, done: boolean): string {
  const known = LABELS[name];
  if (known) return known[done ? 1 : 0];
  const words = name.replace(/([a-z])([A-Z])/g, "$1 $2").replace(/[_-]+/g, " ").trim().toLowerCase();
  const text = words ? words[0].toUpperCase() + words.slice(1) : "Working";
  return done ? text : `${text}…`;
}

/** A tool that failed says so in its result text. */
export function failed(result: unknown): boolean {
  if (typeof result !== "string") return false;
  const text = result.trimStart().toLowerCase();
  return text.startsWith("error") || text.startsWith("❌");
}

/** Re-ask the user's latest question. */
function useRetry(): (() => void) | null {
  const send = useSendPrompt();
  if (!send) return null;
  return () => {
    const questions = Array.from(document.querySelectorAll<HTMLElement>('[data-testid="copilot-user-message"]'));
    const last = questions.at(-1)?.textContent?.trim();
    if (last) send(last);
  };
}

/** One live step line: spinner while the tool runs, a check when it is done. (the upstream UI's ToolReasoning.) */
export function ToolStep({ name, status, result, note }: ToolStepProps) {
  const done = status === "complete";
  const retry = useRetry();
  if (done && denied(result)) {
    return (
      <div className="tool-step tool-step--declined" role="status">
        <span className="tool-step__icon" aria-hidden="true"><Icon name="x" size={11} strokeWidth={2.5} /></span>
        <span>{toolLabel(name, false).replace(/…$/, "")}: declined, nothing changed</span>
      </div>
    );
  }
  if (done && failed(result)) {
    return (
      <div className="tool-step tool-step--failed" role="status">
        <span className="tool-step__icon" aria-hidden="true"><Icon name="x" size={11} strokeWidth={2.5} /></span>
        <span>{toolLabel(name, false).replace(/…$/, "")} failed</span>
        {retry && <button type="button" className="tool-step__retry" onClick={retry}>Try again</button>}
      </div>
    );
  }
  return (
    <div className={`tool-step ${done ? "tool-step--done" : ""}`} role="status">
      {done ? (
        <span className="tool-step__icon" aria-hidden="true"><Icon name="check" size={11} strokeWidth={2.5} /></span>
      ) : (
        <span className="tool-step__spinner" aria-hidden="true" />
      )}
      <span>{toolLabel(name, done)}{done && note ? <span className="tool-step__note"> · {note}</span> : null}</span>
    </div>
  );
}
