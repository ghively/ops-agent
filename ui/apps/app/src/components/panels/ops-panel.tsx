"use client";

import { useState } from "react";
import { Icon, type IconName } from "@/components/icons";
import { useSendPrompt } from "@/hooks/use-send-prompt";
import { postPanel, usePanel } from "@/lib/oa-api";
import { ServiceMap } from "./service-map";

interface AlertItem {
  id: string;
  source: "alertmanager" | "grafana" | "webhook" | "wazuh";
  name: string;
  where: string;
  severity: string;
  summary: string;
  since: string;
  count?: number;
  grafana: string | null;
  explain: string;
  silence: { alertmanager: string; matchers: Record<string, string> } | null;
}

interface CheckItem {
  id: string;
  check_name: string;
  title: string;
  state: "OK" | "WARN" | "FAIL";
  reason: string;
  checked_at: string;
  since: string;
}

interface AlertsBody { alerts: AlertItem[]; wazuh_total_24h: number; errors: string[]; checked: string; checks?: CheckItem[] }

const CHECK_TONE = { OK: "done", WARN: "warn", FAIL: "bad" } as const;

/** Scheduled read-only checks (backups, disk, KiwiFS embeddings, TLS expiry), run by the agent without the model. */
function ChecksSection({ items, onRan }: { items: CheckItem[]; onRan: () => void }) {
  const send = useSendPrompt();
  const [running, setRunning] = useState<"idle" | "busy" | string>("idle");
  const bad = items.filter((c) => c.state !== "OK").length;
  const runNow = async () => {
    setRunning("busy");
    try { await postPanel("panel/checks/run", {}); setRunning("idle"); onRan(); }
    catch (e) { setRunning(e instanceof Error ? e.message : "failed"); }
  };
  return (
    <>
      <div className="oa-panel__bar oa-checks__bar">
        <h4 className="oa-panel__subhead">Checks · {bad === 0 ? "all OK" : `${bad} need a look`}</h4>
        <button type="button" className="oa-panel__refresh" onClick={runNow} disabled={running === "busy"}
          aria-label="Run checks now" title="Run the scheduled checks now (read-only)">
          <Icon name="refresh" size={14} />
        </button>
      </div>
      {items.length === 0 && <p className="oa-panel__note">No check results yet (first run about 15 s after the agent starts).</p>}
      <ul className="oa-checks" data-testid="oa-checks">
        {items.map((c) => (
          <li key={c.id} className={`oa-check oa-check--${c.state.toLowerCase()}`} data-testid="oa-check">
            <span className={`media-tone media-tone--${CHECK_TONE[c.state]}`}>{c.state}</span>
            <div className="oa-check__body">
              <p className="oa-check__title">{c.title}</p>
              <p className="oa-check__reason">{c.reason}</p>
              <p className="oa-check__meta">checked {c.checked_at.slice(11, 16)} UTC · {c.state} since {c.since.slice(5, 16).replace("T", " ")}</p>
              {c.state !== "OK" && send && (
                <button type="button" className="oa-check__ask" onClick={() => send(`The scheduled check "${c.title}" says ${c.state}: ${c.reason} What does this mean and what should I do? Check the knowledge base for a runbook.`)}>
                  Explain
                </button>
              )}
            </div>
          </li>
        ))}
      </ul>
      {running !== "idle" && running !== "busy" && <p className="oa-alert__error">{running}</p>}
    </>
  );
}

interface AuditEntry {
  id: number;
  ts: number;
  user: string;
  tool: string;
  args: Record<string, unknown>;
  decision: string;
  result: string | null;
  commit_hash: string | null;
  kind: string | null;
  undo: boolean;
}

const SOURCE_LABEL = { alertmanager: "Prometheus", grafana: "Grafana", webhook: "Alertmanager webhook", wazuh: "Wazuh" } as const;

function AlertRow({ item, onSilenced }: { item: AlertItem; onSilenced: () => void }) {
  const send = useSendPrompt();
  const [silencing, setSilencing] = useState<"idle" | "busy" | "done" | string>("idle");
  const silence = async () => {
    if (!item.silence) return;
    setSilencing("busy");
    try {
      await postPanel("panel/silence", { ...item.silence, minutes: 60, comment: `silenced 1h from the Ops Agent UI (${item.name})` });
      setSilencing("done");
      onSilenced();
    } catch (e) {
      setSilencing(e instanceof Error ? e.message : "failed");
    }
  };
  const tone = item.source === "wazuh" ? (item.severity === "notice" ? "done" : "warn") : item.severity === "critical" ? "bad" : "warn";
  return (
    <li className="oa-alert" data-testid="oa-alert">
      <span className={`media-dot media-dot--${tone}`} aria-hidden="true" />
      <div className="oa-alert__body">
        <p className="oa-alert__name">{item.name}{item.count && item.count > 1 ? <span className="oa-alert__count"> ×{item.count}</span> : null}</p>
        <p className="oa-alert__meta">{SOURCE_LABEL[item.source]}{item.where ? ` · ${item.where}` : ""}{item.since ? ` · ${item.since}` : ""}</p>
        {item.summary && <p className="oa-alert__summary">{item.summary}</p>}
        <div className="oa-alert__actions">
          <button type="button" onClick={() => send?.(item.explain)} disabled={!send}>Explain</button>
          {item.silence && (
            <button type="button" onClick={silence} disabled={silencing === "busy" || silencing === "done"}
              title="Silence for 1 hour (no approval needed)">
              {silencing === "busy" ? "Silencing…" : silencing === "done" ? "Silenced 1h" : "Silence 1h"}
            </button>
          )}
          {item.grafana && <a href={item.grafana} target="_blank" rel="noreferrer">Open in Grafana</a>}
        </div>
        {silencing !== "idle" && silencing !== "busy" && silencing !== "done" && <p className="oa-alert__error">{silencing}</p>}
      </div>
    </li>
  );
}

function AlertsTab() {
  const { data, error, loading, reload } = usePanel<AlertsBody>("panel/alerts", 60_000);
  if (!data) return <p className="oa-panel__note">{error ? `Alerts unavailable: ${error}` : "Loading alerts…"}</p>;
  const firing = data.alerts.filter((a) => a.source !== "wazuh");
  const wazuh = data.alerts.filter((a) => a.source === "wazuh");
  return (
    <div className="oa-panel__section" data-testid="oa-alerts">
      <div className="oa-panel__bar">
        <p>{firing.length === 0 ? "Nothing firing" : `${firing.length} firing`} · Wazuh {data.wazuh_total_24h} (L7+, 24 h)</p>
        <button type="button" className="oa-panel__refresh" onClick={reload} disabled={loading} aria-label="Refresh alerts">
          <Icon name="refresh" size={14} />
        </button>
      </div>
      {firing.length > 0 && <ul className="oa-alerts">{firing.map((a) => <AlertRow key={a.id} item={a} onSilenced={reload} />)}</ul>}
      {firing.length === 0 && <p className="oa-panel__ok"><Icon name="check" size={14} /> No Prometheus, Grafana or webhook alerts firing.</p>}
      {wazuh.length > 0 && (
        <>
          <h4 className="oa-panel__subhead">Wazuh, level 7+ (latest 50, grouped)</h4>
          <ul className="oa-alerts">{wazuh.map((a) => <AlertRow key={a.id} item={a} onSilenced={reload} />)}</ul>
        </>
      )}
      {data.errors.length > 0 && <p className="oa-panel__note">Could not read: {data.errors.join("; ")}</p>}
      <ChecksSection items={data.checks ?? []} onRan={reload} />
    </div>
  );
}

function AuditTab() {
  const send = useSendPrompt();
  const { data, error } = usePanel<{ entries: AuditEntry[] }>("panel/audit", 15_000);
  if (!data) return <p className="oa-panel__note">{error ? `Audit log unavailable: ${error}` : "Loading…"}</p>;
  if (data.entries.length === 0) return <p className="oa-panel__note">No approvals yet. Every Approve / Decline lands here.</p>;
  return (
    <ul className="oa-audit" data-testid="oa-audit">
      {data.entries.map((e) => {
        const tone = e.decision.startsWith("approved") ? "done" : e.decision.startsWith("declined") ? "bad" : "idle";
        const args = JSON.stringify(e.args);
        return (
          <li key={e.id}>
            <div className="oa-audit__head">
              <span className={`media-tone media-tone--${tone}`}>{e.decision}</span>
              <code>{e.tool}</code>
            </div>
            <p className="oa-audit__meta">{e.user} · {new Date(e.ts * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" })}</p>
            {args !== "{}" && <p className="oa-audit__args"><code>{args.length > 160 ? `${args.slice(0, 160)}…` : args}</code></p>}
            {e.result && <p className="oa-audit__result">{e.result.replace(/^"|"$/g, "").slice(0, 220)}</p>}
            {e.commit_hash && (
              <div className="oa-audit__commit">
                <span>commit <code>{e.commit_hash.slice(0, 10)}</code>{e.kind ? ` · ${e.kind}` : ""}</span>
                {e.undo && (
                  <button type="button" disabled={!send} title="Roll this config back (asks for approval first)"
                    onClick={() => send?.(`Undo the ${e.kind} config change (commit ${e.commit_hash?.slice(0, 10)}): call obs_config_rollback with kind="${e.kind}".`)}>
                    Undo
                  </button>
                )}
              </div>
            )}
          </li>
        );
      })}
    </ul>
  );
}

const TABS: { id: "alerts" | "map" | "audit"; label: string; icon: IconName }[] = [
  { id: "alerts", label: "Alerts", icon: "bolt" },
  { id: "map", label: "Services", icon: "diagram" },
  { id: "audit", label: "Approvals", icon: "check" },
];

/** The ops panels beside the chat: alert inbox, live service map, approvals & audit log. */
export function OpsPanel({ onClose }: { onClose?: () => void }) {
  const [tab, setTab] = useState<(typeof TABS)[number]["id"]>("alerts");
  return (
    <aside className="oa-panel" aria-label="Operations panels" data-testid="oa-panel">
      <div className="oa-panel__tabs" role="tablist">
        {TABS.map((t) => (
          <button key={t.id} type="button" role="tab" aria-selected={tab === t.id}
            className={`oa-panel__tab ${tab === t.id ? "oa-panel__tab--on" : ""}`} onClick={() => setTab(t.id)}>
            <Icon name={t.icon} size={14} /> {t.label}
          </button>
        ))}
        {onClose && (
          <button type="button" className="oa-panel__close" onClick={onClose} aria-label="Close panels"><Icon name="x" size={16} /></button>
        )}
      </div>
      <div className="oa-panel__body" role="tabpanel">
        {tab === "alerts" && <AlertsTab />}
        {tab === "map" && <ServiceMap />}
        {tab === "audit" && <AuditTab />}
      </div>
    </aside>
  );
}
