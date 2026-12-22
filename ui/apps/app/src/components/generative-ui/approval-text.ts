/** What the approval card says: a plain-English line per tool, and every argument in full. No React here. */

const text = (value: unknown, fallback = "") => (value === undefined || value === null || value === "" ? fallback : String(value));
/** The model wrote this message, so the card says so instead of presenting it as a fact about the change. */
const note = (a: Record<string, unknown>) => `Assistant's note: "${text(a.message, "none")}".`;

/** One line for each destructive tool. agent/tests/test_approval_list.py fails if a gated tool has none. */
const WHAT: Record<string, (a: Record<string, unknown>) => string> = {
  prom_reload: () => "Reload Prometheus config and rules from disk.",
  prom_config_set: (a) => `Replace the whole of prometheus.yml. ${note(a)}`,
  obs_config_set: (a) => `Replace the whole ${text(a.kind)} config file. ${note(a)}`,
  obs_config_rollback: (a) => `Roll the ${text(a.kind)} config back to its previous committed version.`,
  obs_container_restart: (a) => `Restart ${text(a.name)}.`,
  grafana_dashboard_upsert: () => "Create or replace a Grafana dashboard.",
  grafana_dashboard_delete: (a) => `Delete Grafana dashboard ${text(a.uid)}.`,
  grafana_datasource_upsert: () => "Create or replace a Grafana data source.",
  grafana_datasource_delete: (a) => `Delete Grafana data source ${text(a.uid)}.`,
  grafana_alert_rule_upsert: () => "Create or replace a Grafana alert rule.",
  grafana_alert_rule_delete: (a) => `Delete Grafana alert rule ${text(a.uid)}.`,
  grafana_silence_create: (a) =>
    `Silence every ${text(a.alertmanager, "grafana")} alert that matches ${text(a.matchers, "(no matchers)")} for ${text(a.minutes)} minutes.`,
  grafana_silence_expire: (a) => `End silence ${text(a.silence_id)} now.`,
  grafana_user_admin: (a) =>
    `Grafana user admin: ${[text(a.action), ...["login", "role", "team", "email"].filter((k) => text(a[k])).map((k) => `${k} ${text(a[k])}`)].join(", ")}.`,
  wazuh_restart_agent: (a) => `Restart Wazuh agent ${text(a.agent_id)}.`,
  wazuh_manager_restart: () => "Restart the Wazuh manager.",
  kb_save: (a) => `Save "${text(a.title, "untitled")}" as a draft ${text(a.kind, "note")} in the knowledge base's agent space (runs/agent/…). The curated knowledge base is not touched.`,
  approval_selftest: () => "Approval self-test: changes nothing, only answers 'approved ok'.",
};

export function describeAction(tool = "", args: Record<string, unknown> = {}): string {
  return visible(WHAT[tool]?.(args) ?? `Run ${tool}.`);
}

/** Characters that render as nothing or reorder the text around them are written out, so none can hide a value. */
const INVISIBLE = new RegExp("[\\p{Cc}\\p{Cf}\\p{Zl}\\p{Zp}]", "gu");
function visible(raw: string): string {
  return raw.replace(INVISIBLE, (c) =>
    c === "\n" || c === "\t" ? c : `\\u{${c.codePointAt(0)!.toString(16)}}`);
}

export interface ExactArg {
  name: string;
  value: string;
  /** "150 lines, 10,907 characters" for a value too long to see at a glance, else "". */
  size: string;
}

/** Every argument, never shortened: strings as they are (a config file stays readable), anything else as JSON. */
export function exactArgs(args: Record<string, unknown> = {}): ExactArg[] {
  return Object.entries(args ?? {}).map(([name, raw]) => {
    const value = visible(typeof raw === "string" ? raw : JSON.stringify(raw, null, 2));
    const lines = value.replace(/\n$/, "").split("\n").length;
    const size = value.length > 200 || lines > 5 ? `${lines.toLocaleString("en")} lines, ${value.length.toLocaleString("en")} characters` : "";
    return { name: visible(name), value, size };
  });
}
