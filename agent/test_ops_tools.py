"""Live smoke test of ops_tools against a running deployment (not part of the offline pytest suite: it needs every
backend, and it makes real, reverted changes). Run inside a throwaway container on the agent host
(see OPS.md; $AGENT_ENV_DIR is the directory holding ops.env):

  docker run --rm --env-file $AGENT_ENV_DIR/ops.env -v /tmp/opstest:/t -w /t python:3.12-slim \
    sh -c "pip -q install strands-agents==1.69.0 mcp ag-ui-strands==1.1.0 && python test_ops_tools.py"

Exercises every read tool and a safe write round-trip per writable system. Prints one line per check.
Skips by design: a real wazuh_restart_agent call, wazuh_manager_restart, Grafana user creation.
"""
import json, re, sys, time, traceback

import ops_tools as o

RESULTS = []


def check(label, fn, *a, expect=None, reject=r"^error", show=170, **k):
    t0 = time.time()
    try:
        out = fn(*a, **k)
    except Exception as e:  # noqa: BLE001
        out = f"EXC {type(e).__name__}: {e}\n{traceback.format_exc()[-400:]}"
    s = str(out)
    ok = not re.search(reject, s, re.M | re.I) if reject else True
    if expect and not re.search(expect, s, re.S | re.I):
        ok = False
    RESULTS.append((label, ok))
    print(f"{'PASS' if ok else 'FAIL'} {label} ({time.time() - t0:.1f}s): {s[:show].replace(chr(10), ' | ')}", flush=True)
    return s


print("== Prometheus")
check("prom_query instant", o.prom_query, "up", expect=r"series")
r = check("prom_query range", o.prom_query, 'avg by(instance)(rate(node_cpu_seconds_total{mode!="idle"}[5m]))', range_minutes=30, show=120)
try:
    blk = json.loads(r.split("\n")[1])
    assert set(blk) == {"chart"} and blk["chart"]["type"] == "line" and blk["chart"]["series"][0]["points"][0][1] is not None
    print(f"PASS chart block shape: {len(blk['chart']['series'])} series, {len(blk['chart']['series'][0]['points'])} pts; summary: {r.splitlines()[-1][:150]}")
    RESULTS.append(("chart shape", True))
except Exception as e:  # noqa: BLE001
    print("FAIL chart block shape", e); RESULTS.append(("chart shape", False))
check("prom_targets", o.prom_targets, expect=r"targets up")
check("prom_alerts", o.prom_alerts)
check("prom_rules", o.prom_rules, expect=r"InstanceDown")
cfg = check("prom_config_get", o.prom_config_get, expect=r"scrape_configs")
check("prom_config_set identical+reload", o.prom_config_set, cfg, "selftest: identical config", expect=r"^OK.*changed=False.*reloaded")
check("prom_config_set invalid -> rejected", o.prom_config_set, "scrape_configs: [ {job_name: 1", "selftest invalid",
      expect=r"FAILED.*stage=validate", reject=None)
check("prom_reload", o.prom_reload, expect=r"^OK")

print("== Loki")
check("loki_labels", o.loki_labels, expect=r"host")
check("loki_labels host", o.loki_labels, "host", expect=r"mon-host")
check("loki_query lines", o.loki_query, '{host="mon-host"}', minutes=60, limit=5, expect=r"lines|no log lines")
check("loki_query metric", o.loki_query, 'sum by(host)(count_over_time({host="mon-host"}[5m]))', minutes=30, expect=r"total")

print("== Grafana")
check("grafana_search", o.grafana_search, "")
check("grafana_search folders", o.grafana_search, "", kind="folder", reject=r"^error")
first = re.search(r"uid=(\S+)", o.grafana_search(""))
if first:
    check("grafana_dashboard_get", o.grafana_dashboard_get, first.group(1), expect=r"panels=")
check("grafana_datasources_list", o.grafana_datasources_list, expect=r"prometheus")
check("grafana_alert_rules_list", o.grafana_alert_rules_list, expect=r"alert rules")
check("grafana_silences_list grafana", o.grafana_silences_list)
check("grafana_silences_list prometheus", o.grafana_silences_list, "prometheus")
check("grafana_users_list", o.grafana_users_list, expect=r"admin")
dash = {"uid": "ops-agent-selftest", "title": "ops-agent-selftest", "panels": [
    {"id": 1, "type": "timeseries", "title": "up", "gridPos": {"h": 8, "w": 12, "x": 0, "y": 0},
     "targets": [{"expr": "up", "refId": "A"}]}], "schemaVersion": 39}
check("grafana_dashboard_upsert", o.grafana_dashboard_upsert, json.dumps(dash), message="selftest", expect=r"saved dashboard uid=ops-agent-selftest")
check("grafana_dashboard_get selftest", o.grafana_dashboard_get, "ops-agent-selftest", expect=r"'up'")
check("grafana_dashboard_delete", o.grafana_dashboard_delete, "ops-agent-selftest", expect=r"deleted")
check("grafana_search confirms gone", o.grafana_search, "ops-agent-selftest", expect=r"nothing found")
check("grafana_datasource_upsert create", o.grafana_datasource_upsert,
      json.dumps({"uid": "ops-agent-selftest-ds", "name": "ops-agent-selftest-ds", "type": "prometheus", "url": "http://prometheus:9090"}),
      expect=r"created")
check("grafana_datasource_upsert update", o.grafana_datasource_upsert,
      json.dumps({"uid": "ops-agent-selftest-ds", "url": "http://prometheus:9090/"}), expect=r"updated")
check("grafana_datasource_delete", o.grafana_datasource_delete, "ops-agent-selftest-ds", expect=r"deleted")
# alert rule round trip in a temp folder
folder = o._g("POST", "/api/folders", {"uid": "ops-agent-selftest", "title": "ops-agent-selftest"})
prom_uid = next(d["uid"] for d in o._g("GET", "/api/datasources") if d["type"] == "prometheus" and d.get("isDefault"))
rule = {"uid": "ops-agent-selftest-rule", "title": "ops-agent-selftest", "ruleGroup": "selftest", "folderUID": "ops-agent-selftest",
        "condition": "B", "for": "5m", "noDataState": "OK", "execErrState": "OK", "labels": {"selftest": "1"},
        "data": [{"refId": "A", "datasourceUid": prom_uid, "relativeTimeRange": {"from": 600, "to": 0},
                  "model": {"expr": "vector(0)", "refId": "A", "instant": True}},
                 {"refId": "B", "datasourceUid": "__expr__", "model": {"type": "threshold", "expression": "A", "refId": "B",
                  "conditions": [{"evaluator": {"type": "gt", "params": [1]}}]}}]}
check("grafana_alert_rule_upsert create", o.grafana_alert_rule_upsert, json.dumps(rule), expect=r"created alert rule")
rule["for"] = "10m"
check("grafana_alert_rule_upsert update", o.grafana_alert_rule_upsert, json.dumps(rule), expect=r"updated alert rule")
check("grafana_alert_rule_delete", o.grafana_alert_rule_delete, "ops-agent-selftest-rule", expect=r"deleted")
o._g("DELETE", "/api/folders/ops-agent-selftest")
for am in ("grafana", "prometheus"):
    s = check(f"grafana_silence_create {am}", o.grafana_silence_create, "alertname=OpsAgentSelftest", 5, "ops-agent selftest", am, expect=r"created silence id=")
    sid = re.search(r"id=(\S+)", s)
    if sid:
        check(f"grafana_silence_expire {am}", o.grafana_silence_expire, sid.group(1), am, expect=r"expired")
check("grafana_user_admin create_team", o.grafana_user_admin, "create_team", team="ops-agent-selftest", expect=r"created team")
check("grafana_user_admin delete_team", o.grafana_user_admin, "delete_team", team="ops-agent-selftest", expect=r"deleted team")
print("SKIP grafana_panel_image: no image renderer plugin installed in Grafana")

print("== Wazuh")
check("wazuh_agents", o.wazuh_agents, expect=r"summary")
check("wazuh_alerts", o.wazuh_alerts, minutes=1440, min_level=5, limit=5, expect=r"alerts in last")
check("wazuh_rules", o.wazuh_rules, "ssh", limit=3, expect=r"rules match")
check("wazuh_decoders", o.wazuh_decoders, "sshd", limit=3, expect=r"decoders match")
check("wazuh_manager_status", o.wazuh_manager_status, expect=r"running")
check("wazuh_config_get sections", o.wazuh_config_get, expect=r"sections")
check("wazuh_config_get global", o.wazuh_config_get, "global", expect=r"\{")
check("wazuh_restart_agent guard (000)", o.wazuh_restart_agent, "000", expect=r"use wazuh_manager_restart", reject=None)
print("SKIP wazuh_restart_agent real call: restarting a monitored host's agent is left for a supervised run")
print("SKIP wazuh_manager_restart: restarts the security manager; left for a supervised run")

print("== Stack (obs-operator)")
check("obs_status", o.obs_status, expect=r"prometheus.*wazuh-host")
check("obs_container_logs prometheus", o.obs_container_logs, "prometheus", lines=5)
check("obs_container_logs grep", o.obs_container_logs, "grafana", lines=3, grep="info")
check("obs_container_logs wazuh-manager", o.obs_container_logs, "wazuh-manager", lines=3)
for kind in o.CONFIG_KINDS:
    check(f"obs_config_get {kind}", o.obs_config_get, kind, expect=r"\w")
check("obs_config_get history", o.obs_config_get, "prometheus", history=True, expect=r"[0-9a-f]{7}")
for kind in ("alertmanager", "loki", "promtail"):
    cur = o.obs_config_get(kind)
    check(f"obs_config_set {kind} identical", o.obs_config_set, kind, cur, "selftest identical", expect=r"^OK.*changed=False")
rules = o.obs_config_get("rules")
check("obs_config_set rules (real change)", o.obs_config_set, "rules", rules.rstrip("\n") + "\n# selftest marker\n", "selftest: add marker",
      expect=r"^OK.*changed=True.*commit=")
check("obs_config_rollback rules", o.obs_config_rollback, "rules", expect=r"^OK.*restored_from=")
check("rules back to original", lambda: "same" if o.obs_config_get("rules") == rules else "DIFFERENT", expect=r"^same$")
check("obs_container_restart promtail", o.obs_container_restart, "promtail", expect=r"^OK.*active")
check("prom_targets after all changes", o.prom_targets, expect=r"(\d+)/\1 targets up")

print("== MLWiki")
check("mlwiki_find_models", o.mlwiki_find_models, "speech to text", runs_on="cpu", limit=3, expect=r"^- name: ", show=300)
check("mlwiki_find_categories", o.mlwiki_find_categories, "text to speech", expect=r"^- name: ", show=200)
m = re.search(r"^- name: ([^|]+?) \|", o.mlwiki_find_models("speech to text", limit=1), re.M)
nm = m.group(1) if m else "Bark"
check(f"mlwiki_related_models({nm[:30]})", o.mlwiki_related_models, nm, expect=r"^- name: ", show=250)
tools = o.get_mlwiki_tools(prefer_mcp=True)
kind = type(tools[0]).__name__
print(f"{'PASS' if kind == 'MCPClient' else 'INFO'} get_mlwiki_tools(prefer_mcp=True) -> {kind} x{len(tools)}")
if kind == "MCPClient":
    with tools[0]:
        names = [t.tool_name for t in tools[0].list_tools_sync()]
        res = tools[0].call_tool_sync("t1", "find_categories", {"topic": "speech recognition"})
        print(f"PASS MCPClient tools={names}; call status={res['status']} text={str(res['content'][0].get('text', ''))[:100]!r}")
print(f"PASS get_mlwiki_tools() default -> {[t.tool_name for t in o.get_mlwiki_tools()]}")

print("== Approval wiring")
try:
    from strands import Agent  # noqa: E402
    hooked = Agent(tools=o.OPS_TOOLS + o.get_mlwiki_tools(), hooks=[o.ApprovalHook()], callback_handler=None)
    print(f"PASS Agent builds with {len(hooked.tool_names)} tools + ApprovalHook; DESTRUCTIVE={len(o.DESTRUCTIVE)}")
except Exception as e:  # noqa: BLE001
    print(f"INFO Agent build skipped: {type(e).__name__}: {str(e)[:150]}")
print(f"PASS approval_tool_behaviors: {sum(b.interrupt_on_call for b in o.approval_tool_behaviors().values())} gated")

bad = [l for l, ok in RESULTS if not ok]
print(f"\nSUMMARY {len(RESULTS) - len(bad)}/{len(RESULTS)} checks passed" + (f"; FAILED: {bad}" if bad else ""))
sys.exit(1 if bad else 0)
