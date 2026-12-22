"""Observability operator tools for the Strands agent (Prometheus, Loki, Alertmanager, Grafana,
Wazuh, stack containers) plus MLWiki knowledge tools.

Configuration comes from env (see OPS.md and config/agent/ops.env.example; usually an ops.env next to agent.env).
A backend whose URL is not set makes its tools return "error: ... not configured".
Every tool returns a short string. Tools in DESTRUCTIVE change config or state and must be gated by
the approve/decline card (see approval_tool_behaviors() / ApprovalHook and OPS.md).

Exports: OPS_TOOLS, DESTRUCTIVE, get_mlwiki_tools(), approval_tool_behaviors(), ApprovalHook.
"""
from __future__ import annotations

import base64, json, os, re, ssl, statistics, threading, time, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timezone

from strands import tool

E = os.environ.get
# Backend URLs: no defaults (an unset backend fails soft with "not configured" instead of calling another site).
PROM = E("PROM_URL", "").rstrip("/")
LOKI = E("LOKI_URL", "").rstrip("/")
AM = E("ALERTMANAGER_URL", "").rstrip("/")
GRAFANA = E("GRAFANA_URL", "").rstrip("/")
OPER = E("OBS_OPERATOR_URL", "").rstrip("/")
WOPER = E("WAZUH_OPERATOR_URL", "").rstrip("/")
WAZUH = E("WAZUH_API_URL", "").rstrip("/")
MLWIKI = E("MLWIKI_URL", "")
GRAFANA_USER_EMAIL_DOMAIN = E("GRAFANA_USER_EMAIL_DOMAIN", "") or "localhost"  # create_user without an email
CHART_FENCE = E("CHART_FENCE", "json")  # language tag of the fenced chart block the UI renders

CONFIG_KINDS = ("prometheus", "rules", "alertmanager", "loki", "promtail")
MON_NAMES = {"prometheus", "loki", "grafana", "alertmanager", "promtail", "node-exporter", "obs-operator"}
WAZUH_NAMES = {"wazuh-manager", "wazuh-indexer", "wazuh-dashboard", "filebeat"}

# Tools that change configuration or state. Each one needs approval via the approve/decline card.
# Silences are here too: a silence hides alerts, and the model reads text an attacker can influence (logs, alerts).
# agent/tests/test_approval_list.py fails if a tool that writes to a backend is missing from this set.
DESTRUCTIVE = {
    "prom_config_set", "prom_reload", "obs_config_set", "obs_config_rollback", "obs_container_restart",
    "grafana_dashboard_upsert", "grafana_dashboard_delete", "grafana_datasource_upsert",
    "grafana_datasource_delete", "grafana_alert_rule_upsert", "grafana_alert_rule_delete",
    "grafana_silence_create", "grafana_silence_expire", "grafana_user_admin",
    "wazuh_restart_agent", "wazuh_manager_restart",
    "kb_save",  # defined in app.py (writes a draft page to the KiwiFS `runs` space); gated like the rest
}


# ------------------------------------------------------------------ helpers
class OpsError(Exception):
    pass


def _http(method, url, body=None, headers=None, timeout=30, ctx=None, raw=False):
    """Return parsed JSON (or text if raw / not JSON). Raises OpsError with a short message."""
    h = dict(headers or {})
    data = None
    if body is not None:
        if isinstance(body, (dict, list)):
            data = json.dumps(body).encode()
            h.setdefault("Content-Type", "application/json")
        else:
            data = body.encode() if isinstance(body, str) else body
    if not url.startswith(("http://", "https://")):
        raise OpsError("backend URL not configured (set the matching *_URL in ops.env; see config/agent/ops.env.example)")
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
            txt = r.read().decode(errors="replace")
    except urllib.error.HTTPError as e:
        msg = e.read().decode(errors="replace")
        try:
            j = json.loads(msg)
            msg = j.get("message") or j.get("error") or j.get("detail") or j.get("title") or msg
        except Exception:  # noqa: BLE001
            pass
        raise OpsError(f"HTTP {e.code}: {str(msg)[:400]}") from None
    except Exception as e:  # noqa: BLE001
        raise OpsError(f"{type(e).__name__}: {str(e)[:300]}") from None
    if raw:
        return txt
    try:
        return json.loads(txt) if txt.strip() else {}
    except ValueError:
        return txt


def _safe(fn):
    """Decorator: turn exceptions into a one-line error string the model can read."""
    def wrap(*a, **k):
        try:
            return fn(*a, **k)
        except OpsError as e:
            return f"error: {e}"
        except Exception as e:  # noqa: BLE001
            return f"error: {type(e).__name__}: {str(e)[:300]}"
    wrap.__name__, wrap.__doc__, wrap.__wrapped__ = fn.__name__, fn.__doc__, fn
    wrap.__annotations__ = getattr(fn, "__annotations__", {})
    import inspect
    wrap.__signature__ = inspect.signature(fn)
    return wrap


def _cut(s, n=3000):
    s = str(s)
    return s if len(s) <= n else s[:n] + f"\n...[truncated {len(s) - n} chars]"


EDIT_MAX = 60000  # characters: the largest config file or dashboard the agent shows whole


def _editable(text):
    """A file the model may change and send back. It must see all of it: what a cut copy leaves out, a write deletes.
    A longer one is shown cut, for questions only; _check_editable refuses to replace it."""
    text = str(text)
    if len(text) <= EDIT_MAX:
        return text
    return text[:EDIT_MAX] + f"\n...[cut at {EDIT_MAX} of {len(text)} characters: too large to change from here, edit it on the host]"


def _check_editable(current, what):
    if len(str(current)) > EDIT_MAX:
        raise OpsError(f"nothing changed: {what} is {len(str(current))} characters, more than the {EDIT_MAX} this agent can "
                       "show whole; change it on the host")


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    if f != f:
        return "NaN"
    a = abs(f)
    for div, suf in ((1e12, "T"), (1e9, "G"), (1e6, "M"), (1e3, "k")):
        if a >= div * 10:
            return f"{f / div:.3g}{suf}"
    return f"{f:.4g}"


def _labels(m, drop=("__name__",)):
    items = [(k, v) for k, v in m.items() if k not in drop]
    if not items:
        return m.get("__name__", "{}")
    if len(items) == 1:
        return items[0][1]
    return ",".join(f"{k}={v}" for k, v in items)


def _oper(method, path, body=None, wazuh=False, timeout=180, raw=False):
    base, tok = (WOPER, E("WAZUH_OPERATOR_TOKEN", "")) if wazuh else (OPER, E("OBS_OPERATOR_TOKEN", ""))
    if not tok:
        raise OpsError("operator token not configured (OBS_OPERATOR_TOKEN / WAZUH_OPERATOR_TOKEN)")
    h = {"Authorization": f"Bearer {tok}"}
    if isinstance(body, str):
        h["Content-Type"] = "text/plain"
    return _http(method, base + path, body, h, timeout, raw=raw)


def _oper_result(r):
    if isinstance(r, dict):
        bits = [("OK" if r.get("ok") else "FAILED")]
        for k in ("changed", "stage", "commit", "restored_from", "auto_rollback"):
            if k in r:
                bits.append(f"{k}={r[k]}")
        for k in ("apply", "detail", "rollback_detail"):
            if r.get(k):
                bits.append(f"{k}: {str(r[k]).strip()[-500:]}")
        return " | ".join(bits)
    return _cut(r, 1500)


def _oper_put(kind, text, message):
    """PUT config; sidecar returns 4xx/5xx with JSON detail, so surface that instead of a bare HTTP code."""
    tok = E("OBS_OPERATOR_TOKEN", "")
    if not OPER:
        raise OpsError("OBS_OPERATOR_URL not configured")
    _check_editable(_oper("GET", f"/config/{kind}", raw=True), f"the {kind} config")
    url = f"{OPER}/config/{kind}?" + urllib.parse.urlencode({"message": message or "via ops-agent"})
    req = urllib.request.Request(url, text.encode(), {"Authorization": f"Bearer {tok}", "Content-Type": "text/plain"}, method="PUT")
    try:
        with urllib.request.urlopen(req, timeout=240) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read())
        except Exception:  # noqa: BLE001
            return {"ok": False, "detail": f"HTTP {e.code}"}


def _oper_post_json(path, wazuh=False):
    base, tok = (WOPER, E("WAZUH_OPERATOR_TOKEN", "")) if wazuh else (OPER, E("OBS_OPERATOR_TOKEN", ""))
    if not base:
        raise OpsError("WAZUH_OPERATOR_URL / OBS_OPERATOR_URL not configured")
    req = urllib.request.Request(base + path, b"", {"Authorization": f"Bearer {tok}"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=240) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read())
        except Exception:  # noqa: BLE001
            return {"ok": False, "detail": f"HTTP {e.code}"}


# ------------------------------------------------------------------ Prometheus
@tool
@_safe
def prom_query(query: str, range_minutes: int = 0, step_seconds: int = 0) -> str:
    """Run a PromQL query against Prometheus (read-only).

    range_minutes=0 gives the current value of each series. range_minutes>0 gives a time series and
    returns a line-chart JSON block (the UI draws it) plus a one-line summary.

    Args:
        query: PromQL expression, e.g. 'up', 'rate(node_cpu_seconds_total{mode!="idle"}[5m])',
            '100 - avg by(instance)(rate(node_cpu_seconds_total{mode="idle"}[5m]))*100'.
        range_minutes: 0 for an instant query; otherwise how many minutes back to chart (max 10080).
        step_seconds: resolution for range queries; 0 picks about 60 points automatically.
    """
    if range_minutes <= 0:
        d = _http("GET", f"{PROM}/api/v1/query?" + urllib.parse.urlencode({"query": query}))["data"]
        res = d["result"]
        if d["resultType"] == "scalar":
            return f"{query} = {_num(res[1])}"
        if not res:
            return f"no series for {query}"
        lines = [f"{_labels(s['metric'])} = {_num(s['value'][1])}" for s in res[:25]]
        more = f"\n(+{len(res) - 25} more series)" if len(res) > 25 else ""
        return f"{len(res)} series:\n" + "\n".join(lines) + more
    range_minutes = min(range_minutes, 10080)
    end = time.time()
    start = end - range_minutes * 60
    step = step_seconds or max(15, int(range_minutes * 60 / 60))
    d = _http("GET", f"{PROM}/api/v1/query_range?" + urllib.parse.urlencode(
        {"query": query, "start": start, "end": end, "step": step}))["data"]["result"]
    if not d:
        return f"no data for {query} over {range_minutes}m"
    d = sorted(d, key=lambda s: -float(s["values"][-1][1]) if s["values"][-1][1] not in ("NaN", "+Inf", "-Inf") else 0)
    series, stats = [], []
    for s in d[:8]:
        pts = [[int(t), round(float(v), 4)] for t, v in s["values"] if v not in ("NaN", "+Inf", "-Inf")]
        name = _labels(s["metric"])
        series.append({"name": name, "points": pts})
        vals = [p[1] for p in pts] or [0]
        stats.append(f"{name}: last {_num(vals[-1])}, min {_num(min(vals))}, max {_num(max(vals))}, avg {_num(statistics.fmean(vals))}")
    chart = {"chart": {"type": "line", "title": query[:120], "series": series}}
    extra = f" (showing 8 of {len(d)})" if len(d) > 8 else ""
    summary = f"{len(d)} series over {range_minutes}m{extra}. " + "; ".join(stats[:3])
    return f"```{CHART_FENCE}\n{json.dumps(chart, separators=(',', ':'))}\n```\n{summary}"


@tool
@_safe
def prom_targets() -> str:
    """List Prometheus scrape targets and whether each is up or down (read-only)."""
    t = _http("GET", f"{PROM}/api/v1/targets?state=active")["data"]["activeTargets"]
    down = [x for x in t if x["health"] != "up"]
    by_job = {}
    for x in t:
        by_job.setdefault(x["labels"].get("job", "?"), []).append(x)
    out = [f"{len(t) - len(down)}/{len(t)} targets up."]
    for job, xs in sorted(by_job.items()):
        out.append(f"{job}: " + ", ".join(f"{x['labels'].get('instance')}={x['health']}" for x in xs))
    for x in down:
        out.append(f"DOWN {x['labels'].get('job')}/{x['labels'].get('instance')}: {x.get('lastError', '')[:150]}")
    return "\n".join(out)


@tool
@_safe
def prom_alerts() -> str:
    """List Prometheus alerts that are currently firing or pending (read-only)."""
    a = _http("GET", f"{PROM}/api/v1/alerts")["data"]["alerts"]
    if not a:
        return "no firing or pending Prometheus alerts"
    return "\n".join(f"{x['state'].upper()} {x['labels'].get('alertname')} {_labels({k: v for k, v in x['labels'].items() if k != 'alertname'})}"
                     f" since {x.get('activeAt', '')[:19]}: {x.get('annotations', {}).get('summary', '')[:120]}" for x in a[:30])


@tool
@_safe
def prom_rules() -> str:
    """List Prometheus alerting/recording rules with their state and health (read-only).
    To change rules use obs_config_set(kind="rules")."""
    g = _http("GET", f"{PROM}/api/v1/rules")["data"]["groups"]
    if not g:
        return "no rule groups loaded"
    out = []
    for grp in g:
        out.append(f"group {grp['name']} ({grp['file'].rsplit('/', 1)[-1]}, every {grp.get('interval')}s):")
        for r in grp["rules"]:
            out.append(f"  {r['type']} {r['name']} state={r.get('state', '-')} health={r['health']} expr={r['query'][:100]}"
                       + (f" error={r['lastError'][:100]}" if r.get("lastError") else ""))
    return _cut("\n".join(out))


@tool
@_safe
def prom_config_get() -> str:
    """Show the current prometheus.yml (scrape jobs, targets, alerting) from the monitoring host (read-only)."""
    return _editable(_oper("GET", "/config/prometheus", raw=True))


@tool
@_safe
def prom_config_set(config_yaml: str, message: str) -> str:
    """REPLACE prometheus.yml with new content (needs approval). The full file is validated with promtool,
    backed up, written, Prometheus is reloaded and checked; on failure the old file is restored
    automatically. Every change is a git commit on the monitoring host. Always prom_config_get first and send the
    complete edited file, never a fragment.

    Args:
        config_yaml: the complete new prometheus.yml text.
        message: short description of the change for the git log, e.g. "add scrape job for kiwifs".
    """
    return _oper_result(_oper_put("prometheus", config_yaml, message))


@tool
@_safe
def prom_reload() -> str:
    """Ask Prometheus to reload its config and rules from disk, then confirm the reload succeeded (needs approval)."""
    return _oper_result(_oper_post_json("/config/prometheus/reload"))


# ------------------------------------------------------------------ Loki
@tool
@_safe
def loki_query(logql: str, minutes: int = 60, limit: int = 30) -> str:
    """Search logs in Loki with LogQL, newest first (read-only).

    Args:
        logql: LogQL, e.g. '{host="mon-host"} |= "error"', '{unit="ssh.service"}', '{job="varlogs"} |~ "(?i)fail"'.
            Metric queries like 'sum(count_over_time({host="mon-host"}[5m]))' also work.
        minutes: how far back to search (max 10080).
        limit: max log lines to return (max 100).
    """
    minutes, limit = min(max(minutes, 1), 10080), min(max(limit, 1), 100)
    end = time.time_ns()
    q = {"query": logql, "start": end - minutes * 60 * 10**9, "end": end, "limit": limit, "direction": "backward"}
    d = _http("GET", f"{LOKI}/loki/api/v1/query_range?" + urllib.parse.urlencode(q), timeout=60)["data"]
    if d["resultType"] == "matrix":
        out = []
        for s in d["result"][:10]:
            vals = [float(v) for _, v in s["values"]]
            out.append(f"{_labels(s['metric'])}: total {_num(sum(vals))}, max {_num(max(vals))}, last {_num(vals[-1])}")
        return "\n".join(out) or "no data"
    rows = []
    for s in d["result"]:
        lab = s["stream"]
        tag = lab.get("host", "") + ("/" + (lab.get("unit") or lab.get("filename") or lab.get("job", "")))
        for ts, line in s["values"]:
            rows.append((int(ts), tag, line))
    rows.sort(reverse=True)
    if not rows:
        return f"no log lines for {logql} in last {minutes}m"
    out = [f"{datetime.fromtimestamp(t / 1e9, timezone.utc).strftime('%m-%d %H:%M:%S')}Z {tag} {line[:220]}" for t, tag, line in rows[:limit]]
    return _cut(f"{len(rows)} lines (newest first):\n" + "\n".join(out), 6000)


@tool
@_safe
def loki_labels(label: str = "") -> str:
    """List Loki label names, or the values of one label, seen in the last 6 hours (read-only).

    Args:
        label: empty to list label names; or a label name such as "host", "unit", "job" to list its values.
    """
    start = time.time_ns() - 6 * 3600 * 10**9
    path = f"/loki/api/v1/label/{urllib.parse.quote(label)}/values" if label else "/loki/api/v1/labels"
    d = _http("GET", f"{LOKI}{path}?start={start}").get("data") or []
    return f"{label or 'labels'} ({len(d)}): " + ", ".join(d[:80])


# ------------------------------------------------------------------ Grafana
def _g(method, path, body=None, admin=False):
    if admin:
        auth = base64.b64encode(f"{E('GRAFANA_ADMIN_USER', '')}:{E('GRAFANA_ADMIN_PASSWORD', '')}".encode()).decode()
        h = {"Authorization": f"Basic {auth}"}
    else:
        h = {"Authorization": f"Bearer {E('GRAFANA_TOKEN', '')}"}
    if path.startswith("/api/v1/provisioning"):
        h["X-Disable-Provenance"] = "true"  # keep agent-made rules editable in the Grafana UI
    return _http(method, GRAFANA + path, body, h)


def _jsonarg(s, what):
    if isinstance(s, (dict, list)):
        return s
    try:
        return json.loads(s)
    except ValueError as e:
        raise OpsError(f"{what} is not valid JSON: {e}") from None


@tool
@_safe
def grafana_search(query: str = "", kind: str = "dashboard") -> str:
    """Find Grafana dashboards or folders by title (read-only).

    Args:
        query: words in the title; empty lists all.
        kind: "dashboard" or "folder".
    """
    t = "dash-folder" if kind.startswith("folder") else "dash-db"
    r = _g("GET", "/api/search?" + urllib.parse.urlencode({"query": query, "type": t, "limit": 50}))
    if not r:
        return "nothing found"
    return "\n".join(f"uid={x['uid']} title={x['title']!r}" + (f" folder={x.get('folderTitle')!r}" if x.get("folderTitle") else "")
                     + (f" tags={x['tags']}" if x.get("tags") else "") for x in r)


@tool
@_safe
def grafana_dashboard_get(uid: str, full_json: bool = False) -> str:
    """Show one Grafana dashboard: its panels and their queries, or the full JSON (read-only).

    Args:
        uid: dashboard uid from grafana_search.
        full_json: true to return the dashboard JSON for editing (cut, and not editable, above 60000 characters).
    """
    r = _g("GET", f"/api/dashboards/uid/{urllib.parse.quote(uid)}")
    d = r["dashboard"]
    if full_json:
        return _editable(json.dumps(d, separators=(",", ":")))
    out = [f"{d.get('title')!r} uid={d.get('uid')} version={d.get('version')} folder={r['meta'].get('folderTitle')!r} panels={len(d.get('panels', []))}"]

    def walk(ps):
        for p in ps:
            if p.get("type") == "row":
                out.append(f"row {p.get('title')!r}")
                walk(p.get("panels", []))
                continue
            exprs = [t.get("expr") or t.get("query") or "" for t in p.get("targets", [])]
            out.append(f"  [{p.get('id')}] {p.get('type')} {p.get('title')!r}: " + " | ".join(e[:90] for e in exprs if e))
    walk(d.get("panels", []))
    return _cut("\n".join(out))


@tool
@_safe
def grafana_dashboard_upsert(dashboard_json: str, folder_uid: str = "", message: str = "") -> str:
    """Create or overwrite a Grafana dashboard from JSON (needs approval).

    Args:
        dashboard_json: dashboard model JSON (with "title", "panels", optional "uid"). To edit an existing one,
            fetch it with grafana_dashboard_get(full_json=true), change it, keep its uid.
        folder_uid: target folder uid; empty = General.
        message: version note shown in dashboard history.
    """
    d = _jsonarg(dashboard_json, "dashboard_json")
    if "dashboard" in d and isinstance(d["dashboard"], dict):
        d = d["dashboard"]
    d.pop("id", None)
    if d.get("uid"):
        try:
            current = _g("GET", f"/api/dashboards/uid/{urllib.parse.quote(d['uid'])}")["dashboard"]
        except OpsError as e:
            if "HTTP 404" not in str(e):
                raise
        else:
            _check_editable(json.dumps(current, separators=(",", ":")), "this dashboard")
    body = {"dashboard": d, "overwrite": True, "message": message or "via ops-agent"}
    if folder_uid:
        body["folderUid"] = folder_uid
    r = _g("POST", "/api/dashboards/db", body)
    return f"saved dashboard uid={r.get('uid')} version={r.get('version')} url={GRAFANA}{r.get('url', '')}"


@tool
@_safe
def grafana_dashboard_delete(uid: str) -> str:
    """Delete a Grafana dashboard by uid (needs approval).

    Args:
        uid: dashboard uid from grafana_search.
    """
    r = _g("DELETE", f"/api/dashboards/uid/{urllib.parse.quote(uid)}")
    return f"deleted: {r.get('title', uid)}"


@tool
@_safe
def grafana_datasources_list() -> str:
    """List Grafana data sources (name, uid, type, url, default) (read-only)."""
    r = _g("GET", "/api/datasources")
    return "\n".join(f"uid={x['uid']} name={x['name']!r} type={x['type']} url={x.get('url')}" + (" DEFAULT" if x.get("isDefault") else "") for x in r) or "none"


@tool
@_safe
def grafana_datasource_upsert(datasource_json: str) -> str:
    """Add a Grafana data source, or update it if the given uid exists (needs approval).

    Args:
        datasource_json: JSON like {"name":"Prom2","type":"prometheus","url":"http://host:9090","access":"proxy"};
            include "uid" to update an existing data source (unspecified fields are kept).
    """
    d = _jsonarg(datasource_json, "datasource_json")
    uid = d.get("uid")
    if uid:
        try:
            cur = _g("GET", f"/api/datasources/uid/{urllib.parse.quote(uid)}")
        except OpsError:
            cur = None
        if cur:
            cur.update(d)
            r = _g("PUT", f"/api/datasources/uid/{urllib.parse.quote(uid)}", cur)
            return f"updated data source {r.get('name')!r} uid={uid}"
    r = _g("POST", "/api/datasources", {"access": "proxy", **d})
    ds = r.get("datasource", {})
    return f"created data source {ds.get('name')!r} uid={ds.get('uid')}"


@tool
@_safe
def grafana_datasource_delete(uid: str) -> str:
    """Delete a Grafana data source by uid (needs approval). Dashboards using it will break.

    Args:
        uid: data source uid from grafana_datasources_list.
    """
    r = _g("DELETE", f"/api/datasources/uid/{urllib.parse.quote(uid)}")
    return r.get("message", "deleted") if isinstance(r, dict) else str(r)[:200]


@tool
@_safe
def grafana_alert_rules_list() -> str:
    """List Grafana-managed alert rules (uid, title, folder, group, condition) and contact points (read-only)."""
    r = _g("GET", "/api/v1/provisioning/alert-rules")
    out = [f"{len(r)} Grafana alert rules:"] + [
        f"uid={x['uid']} {x['title']!r} folder={x.get('folderUID')} group={x.get('ruleGroup')} for={x.get('for')} paused={x.get('isPaused')}"
        for x in r[:40]]
    try:
        cps = _g("GET", "/api/v1/provisioning/contact-points")
        out.append("contact points: " + ", ".join(f"{c['name']}({c['type']})" for c in cps))
    except OpsError:
        pass
    return _cut("\n".join(out))


@tool
@_safe
def grafana_alert_rule_upsert(rule_json: str) -> str:
    """Create a Grafana alert rule, or replace it when its uid exists (needs approval).
    Uses the unified-alerting provisioning API; rules stay editable in the UI.

    Args:
        rule_json: provisioning rule JSON with title, ruleGroup, folderUID, condition, data[], for, labels,
            annotations; include "uid" to replace an existing rule.
    """
    d = _jsonarg(rule_json, "rule_json")
    uid = d.get("uid")
    if uid:
        try:
            _g("GET", f"/api/v1/provisioning/alert-rules/{urllib.parse.quote(uid)}")
            r = _g("PUT", f"/api/v1/provisioning/alert-rules/{urllib.parse.quote(uid)}", d)
            return f"updated alert rule uid={r.get('uid')} {r.get('title')!r}"
        except OpsError as e:
            if "404" not in str(e):
                raise
    r = _g("POST", "/api/v1/provisioning/alert-rules", d)
    return f"created alert rule uid={r.get('uid')} {r.get('title')!r}"


@tool
@_safe
def grafana_alert_rule_delete(uid: str) -> str:
    """Delete a Grafana alert rule by uid (needs approval).

    Args:
        uid: rule uid from grafana_alert_rules_list.
    """
    _g("DELETE", f"/api/v1/provisioning/alert-rules/{urllib.parse.quote(uid)}")
    return f"deleted alert rule {uid}"


def _am_base(alertmanager):
    if alertmanager.startswith("prom"):
        return lambda m, p, b=None: _http(m, f"{AM}/api/v2{p}", b)
    return lambda m, p, b=None: _g(m, f"/api/alertmanager/grafana/api/v2{p}", b)


@tool
@_safe
def grafana_silences_list(alertmanager: str = "grafana") -> str:
    """List active and pending alert silences (read-only).

    Args:
        alertmanager: "grafana" (Grafana-managed alerts) or "prometheus" (Prometheus rule alerts).
    """
    s = _am_base(alertmanager)("GET", "/silences")
    s = [x for x in s if x["status"]["state"] != "expired"]
    if not s:
        return f"no active silences in {alertmanager} alertmanager"
    return "\n".join(f"id={x['id']} {x['status']['state']} until {x['endsAt'][:16]} by {x.get('createdBy')}: "
                     + ",".join(f"{m['name']}{'=~' if m.get('isRegex') else '='}{m['value']}" for m in x["matchers"])
                     + f" ({x.get('comment', '')[:80]})" for x in s)


@tool
@_safe
def grafana_silence_create(matchers: str, minutes: int, comment: str, alertmanager: str = "grafana") -> str:
    """Silence alerts for a while (needs approval).

    Args:
        matchers: comma-separated label matchers, e.g. "alertname=InstanceDown,instance=10.0.0.5:9100"
            (use =~ for a regex, e.g. "instance=~10.0.0.*").
        minutes: silence length in minutes (max 10080).
        comment: why the silence exists.
        alertmanager: "grafana" or "prometheus".
    """
    ms = []
    for part in [p.strip() for p in matchers.split(",") if p.strip()]:
        m = re.match(r"^([A-Za-z_][\w]*)\s*(=~|!=|!~|=)\s*(.+)$", part)
        if not m:
            raise OpsError(f"bad matcher {part!r}; use name=value")
        op = m.group(2)
        ms.append({"name": m.group(1), "value": m.group(3).strip().strip('"'), "isRegex": "~" in op, "isEqual": not op.startswith("!")})
    return post_silence(ms, min(max(minutes, 1), 10080), comment, alertmanager)


def post_silence(ms, minutes, comment, alertmanager):
    """Create a silence from already-built Alertmanager matchers. Only grafana_silence_create calls it, after a
    person approved on the card; the alert panel's Silence button sends that same request (panels.silence_prompt)."""
    if not ms:
        raise OpsError("at least one matcher is required")
    now = datetime.now(timezone.utc)
    end = datetime.fromtimestamp(now.timestamp() + minutes * 60, timezone.utc)
    r = _am_base(alertmanager)("POST", "/silences", {"matchers": ms, "startsAt": now.isoformat(), "endsAt": end.isoformat(),
                                                     "createdBy": "ops-agent", "comment": comment})
    return f"created silence id={r.get('silenceID') or r.get('id')} until {end.isoformat()[:16]}Z in {alertmanager} alertmanager"


@tool
@_safe
def grafana_silence_expire(silence_id: str, alertmanager: str = "grafana") -> str:
    """End (expire) a silence now so its alerts notify again (needs approval).

    Args:
        silence_id: id from grafana_silences_list.
        alertmanager: "grafana" or "prometheus".
    """
    path = f"/silence/{urllib.parse.quote(silence_id)}"
    _am_base(alertmanager)("DELETE", path)
    return f"expired silence {silence_id} in {alertmanager} alertmanager"


@tool
@_safe
def grafana_users_list() -> str:
    """List Grafana users with org role and server-admin flag, plus teams (read-only)."""
    u = _g("GET", "/api/org/users")
    out = [f"{x['login']} ({x.get('email')}) role={x['role']}" + (" DISABLED" if x.get("isDisabled") else "") for x in u]
    try:
        sa = {x["login"] for x in _g("GET", "/api/users?perpage=200", admin=True) if x.get("isAdmin")}
        out = [o + (" server-admin" if o.split(" ")[0] in sa else "") for o in out]
    except OpsError:
        pass
    t = _g("GET", "/api/teams/search?perpage=100").get("teams", [])
    out.append("teams: " + (", ".join(f"{x['name']}(id={x['id']}, {x['memberCount']} members)" for x in t) or "none"))
    return "\n".join(out)


@tool
@_safe
def grafana_user_admin(action: str, login: str = "", role: str = "", team: str = "", email: str = "") -> str:
    """Administer Grafana users and teams (needs approval).

    Args:
        action: one of "set_role" (login+role), "create_user" (login, optional email/role; the
            password is not shown, a Grafana admin sets one afterwards), "delete_user" (login), "disable_user" (login),
            "enable_user" (login), "create_team" (team), "delete_team" (team),
            "add_to_team" (login+team), "remove_from_team" (login+team).
        login: Grafana user login.
        role: "Viewer", "Editor" or "Admin".
        team: team name.
        email: email for create_user.
    """
    def uid_of(lg):
        return _g("GET", f"/api/users/lookup?loginOrEmail={urllib.parse.quote(lg)}", admin=True)["id"]

    def team_of(name):
        ts = _g("GET", f"/api/teams/search?name={urllib.parse.quote(name)}").get("teams", [])
        if not ts:
            raise OpsError(f"no team named {name!r}")
        return ts[0]["id"]

    if action == "set_role":
        _g("PATCH", f"/api/org/users/{uid_of(login)}", {"role": role})
        return f"{login} is now {role}"
    if action == "create_user":
        import secrets
        pw = secrets.token_urlsafe(24)  # never returned: a tool result goes to the model, the session file and the audit log
        r = _g("POST", "/api/admin/users", {"login": login, "name": login, "email": email or f"{login}@{GRAFANA_USER_EMAIL_DOMAIN}", "password": pw}, admin=True)
        if role:
            _g("PATCH", f"/api/org/users/{r['id']}", {"role": role})
        return (f"created {login} (id={r['id']}, role={role or 'Viewer'}). Its password is random and not shown: a Grafana "
                f"server admin sets the first one in Grafana under Administration, Users, {login}")
    if action == "delete_user":
        _g("DELETE", f"/api/admin/users/{uid_of(login)}", admin=True)
        return f"deleted {login}"
    if action in ("disable_user", "enable_user"):
        _g("POST", f"/api/admin/users/{uid_of(login)}/{action.split('_')[0]}", admin=True)
        return f"{action.split('_')[0]}d {login}"
    if action == "create_team":
        r = _g("POST", "/api/teams", {"name": team})
        return f"created team {team} id={r.get('teamId')}"
    if action == "delete_team":
        _g("DELETE", f"/api/teams/{team_of(team)}")
        return f"deleted team {team}"
    if action == "add_to_team":
        _g("POST", f"/api/teams/{team_of(team)}/members", {"userId": uid_of(login)})
        return f"added {login} to {team}"
    if action == "remove_from_team":
        _g("DELETE", f"/api/teams/{team_of(team)}/members/{uid_of(login)}")
        return f"removed {login} from {team}"
    return "error: unknown action"


# ------------------------------------------------------------------ Wazuh
_wz = {"tok": None, "exp": 0.0, "ctx": None}
_wz_lock = threading.Lock()


def _wctx():
    if _wz["ctx"] is None:
        pem = base64.b64decode(E("WAZUH_API_CERT_B64", "")).decode() if E("WAZUH_API_CERT_B64") else None
        ctx = ssl.create_default_context(cadata=pem) if pem else ssl.create_default_context()
        # With a pinned self-signed manager cert (cadata) the CN need not match the address, so skip the name
        # check. Without a pinned cert keep the full check: system CAs plus hostname.
        ctx.check_hostname = not pem
        _wz["ctx"] = ctx
    return _wz["ctx"]


def _w(method, path, body=None):
    with _wz_lock:
        if not _wz["tok"] or time.time() > _wz["exp"]:
            auth = base64.b64encode(f"{E('WAZUH_API_USER', '')}:{E('WAZUH_API_PASSWORD', '')}".encode()).decode()
            r = _http("POST", f"{WAZUH}/security/user/authenticate", b"", {"Authorization": f"Basic {auth}"}, ctx=_wctx())
            _wz["tok"], _wz["exp"] = r["data"]["token"], time.time() + 600
        tok = _wz["tok"]
    r = _http(method, WAZUH + path, body, {"Authorization": f"Bearer {tok}"}, ctx=_wctx(), timeout=60)
    if isinstance(r, dict) and r.get("error") not in (0, None) and r.get("data", {}).get("failed_items"):
        fi = r["data"]["failed_items"][0]
        raise OpsError(f"wazuh: {fi.get('error', {}).get('message', fi)}")
    return r


@tool
@_safe
def wazuh_agents(status: str = "", name: str = "") -> str:
    """List Wazuh agents with status, IP, version and last keep-alive, plus a status summary (read-only).

    Args:
        status: optional filter: "active", "disconnected", "pending" or "never_connected".
        name: optional substring of the agent name.
    """
    q = {"limit": 100, "select": "id,name,ip,status,version,lastKeepAlive,os.name"}
    if status:
        q["status"] = status
    if name:
        q["search"] = name
    items = _w("GET", "/agents?" + urllib.parse.urlencode(q))["data"]["affected_items"]
    summ = _w("GET", "/agents/summary/status")["data"]
    conn = summ.get("connection", summ)
    head = "summary: " + ", ".join(f"{k}={v}" for k, v in conn.items() if isinstance(v, int))
    rows = [f"{a['id']} {a.get('name')} {a.get('ip')} {a.get('status')} {a.get('version', '')} os={a.get('os', {}).get('name', '')} keepalive={str(a.get('lastKeepAlive', ''))[:19]}" for a in items]
    return head + "\n" + "\n".join(rows)


@tool
@_safe
def wazuh_alerts(minutes: int = 60, min_level: int = 0, agent: str = "", text: str = "", limit: int = 15) -> str:
    """Recent Wazuh security alerts, newest first, with counts by level and top rules (read-only).

    Args:
        minutes: how far back (max 43200).
        min_level: only alerts with rule level >= this (0-15; 7+ is notable, 10+ is serious).
        agent: optional agent name, e.g. "wazuh-host".
        text: optional words to match in the rule description or log.
        limit: max alerts listed (max 50).
    """
    q = {"minutes": min(max(minutes, 1), 43200), "min_level": min_level, "limit": min(max(limit, 1), 50)}
    if agent:
        q["agent"] = agent
    if text:
        q["text"] = text
    r = _oper("GET", "/wazuh/alerts?" + urllib.parse.urlencode(q), wazuh=True, timeout=60)
    out = [f"{r['total']} alerts in last {q['minutes']}m (level>={min_level}). by level: "
           + ", ".join(f"L{k}={v}" for k, v in sorted(r["by_level"].items(), key=lambda kv: -int(kv[0])))]
    if r["top_rules"]:
        out.append("top: " + "; ".join(f"{k} x{v}" for k, v in r["top_rules"].items()))
    out += [f"{a['ts']} L{a['level']} rule {a['rule']} {a['agent']}: {a['desc']}" for a in r["alerts"]]
    return "\n".join(out)


@tool
@_safe
def wazuh_rules(search: str = "", level: str = "", rule_ids: str = "", limit: int = 15) -> str:
    """Look up Wazuh detection rules (read-only).

    Args:
        search: words to find in the rule description, e.g. "ssh brute force".
        level: optional level or range, e.g. "10" or "10-15".
        rule_ids: optional comma-separated rule ids, e.g. "5710,5712".
        limit: max rules (max 50).
    """
    q = {"limit": min(max(limit, 1), 50), "select": "id,level,description,groups,filename"}
    if search:
        q["search"] = search
    if level:
        q["level"] = level
    if rule_ids:
        q["rule_ids"] = rule_ids
    d = _w("GET", "/rules?" + urllib.parse.urlencode(q))["data"]
    rows = [f"{r['id']} L{r['level']} {r['description'][:110]} [{','.join(r.get('groups', [])[:3])}] ({r.get('filename')})" for r in d["affected_items"]]
    return f"{d['total_affected_items']} rules match; showing {len(rows)}:\n" + "\n".join(rows)


@tool
@_safe
def wazuh_decoders(search: str = "", limit: int = 15) -> str:
    """Look up Wazuh log decoders (read-only).

    Args:
        search: words to match, e.g. "sshd" or "nginx".
        limit: max decoders (max 50).
    """
    q = {"limit": min(max(limit, 1), 50)}
    if search:
        q["search"] = search
    d = _w("GET", "/decoders?" + urllib.parse.urlencode(q))["data"]
    rows = [f"{x['name']} (parent={x.get('details', {}).get('parent', '-')}, file={x.get('filename')}, pos={x.get('position')})" for x in d["affected_items"]]
    return f"{d['total_affected_items']} decoders match; showing {len(rows)}:\n" + "\n".join(rows)


@tool
@_safe
def wazuh_manager_status() -> str:
    """Wazuh manager version and whether each manager daemon is running (read-only)."""
    info = _w("GET", "/manager/info")["data"]["affected_items"][0]
    st = _w("GET", "/manager/status")["data"]["affected_items"][0]
    running = [k for k, v in st.items() if v == "running"]
    other = {k: v for k, v in st.items() if v != "running"}
    return (f"Wazuh {info.get('version')} ({info.get('type')}). running: {', '.join(running)}."
            + (f" not running: {', '.join(f'{k}={v}' for k, v in other.items())}" if other else ""))


@tool
@_safe
def wazuh_config_get(section: str = "", field: str = "") -> str:
    """Read the Wazuh manager configuration (ossec.conf) as JSON (read-only).

    Args:
        section: optional section, e.g. "global", "alerts", "syscheck", "rootcheck", "vulnerability-detection",
            "active-response", "remote", "auth", "ruleset". Empty returns the section list.
        field: optional field inside the section.
    """
    q = {"raw": "false"}
    if section:
        q["section"] = section
    if field:
        q["field"] = field
    d = _w("GET", "/manager/configuration?" + urllib.parse.urlencode(q))["data"]["affected_items"][0]
    if not section:
        return "sections: " + ", ".join(d.keys())
    return _cut(json.dumps(d, separators=(",", ":")), 4000)


@tool
@_safe
def wazuh_restart_agent(agent_id: str) -> str:
    """Restart one Wazuh agent remotely (needs approval).

    Args:
        agent_id: three-digit agent id from wazuh_agents, e.g. "001". The manager itself is "000" (use wazuh_manager_restart).
    """
    if agent_id.strip() in ("000", "0"):
        return "error: 000 is the manager; use wazuh_manager_restart"
    r = _w("PUT", f"/agents/{urllib.parse.quote(agent_id)}/restart")
    return r.get("message", "restart requested")


@tool
@_safe
def wazuh_manager_restart() -> str:
    """Restart the Wazuh manager (all wazuh daemons) on the Wazuh host (needs approval). Config is checked first."""
    chk = _w("GET", "/manager/configuration/validation")["data"]["affected_items"][0]
    if chk.get("status") != "OK":
        return f"error: config validation failed, not restarting: {str(chk)[:400]}"
    r = _w("PUT", "/manager/restart")
    return r.get("message", "restart requested")


# ------------------------------------------------------------------ stack (via obs-operator sidecars)
@tool
@_safe
def obs_status() -> str:
    """State of every observability container and service on the monitoring host and the Wazuh host (read-only)."""
    a = _oper("GET", "/status", timeout=30)
    out = ["mon-host: " + "; ".join(f"{k}: {v}" for k, v in a.items())]
    try:
        b = _oper("GET", "/status", wazuh=True, timeout=30)
        out.append("wazuh-host: " + "; ".join(f"{k}: {v}" for k, v in b.items()))
    except OpsError as e:
        out.append(f"wazuh-host: error {e}")
    return "\n".join(out)


@tool
@_safe
def obs_container_logs(name: str, lines: int = 40, grep: str = "") -> str:
    """Tail the logs of one observability container or service (read-only).

    Args:
        name: one of prometheus, loki, grafana, alertmanager, promtail, node-exporter, obs-operator (mon-host) or
            wazuh-manager, wazuh-indexer, wazuh-dashboard, filebeat (wazuh-host).
        lines: number of lines (max 200).
        grep: optional case-insensitive regex to filter lines, e.g. "error|warn".
    """
    lines = min(max(lines, 1), 200)
    wz = name in WAZUH_NAMES
    q = urllib.parse.urlencode({"lines": lines, "grep": grep})
    out = _oper("GET", f"/logs/{urllib.parse.quote(name)}?{q}", wazuh=wz, timeout=60, raw=True)
    return _cut(out or "(no matching lines)", 6000)


@tool
@_safe
def obs_container_restart(name: str) -> str:
    """Restart one observability container or service and report its new state (needs approval).

    Args:
        name: one of prometheus, loki, grafana, alertmanager, promtail, node-exporter, obs-operator (mon-host) or
            wazuh-manager, wazuh-indexer, wazuh-dashboard, filebeat (wazuh-host).
    """
    if name not in MON_NAMES | WAZUH_NAMES:
        return f"error: unknown name; allowed: {', '.join(sorted(MON_NAMES | WAZUH_NAMES))}"
    return _oper_result(_oper_post_json(f"/restart/{urllib.parse.quote(name)}", wazuh=name in WAZUH_NAMES))


@tool
@_safe
def obs_config_get(kind: str, history: bool = False) -> str:
    """Show a config file of the monitoring stack, or its change history (read-only).

    Args:
        kind: "prometheus" (prometheus.yml), "rules" (Prometheus alert rules), "alertmanager", "loki" or "promtail".
        history: true to list recent git commits for that file instead of its content.
    """
    if kind not in CONFIG_KINDS:
        return f"error: kind must be one of {', '.join(CONFIG_KINDS)}"
    if history:
        return _oper("GET", f"/config/{kind}/history", raw=True) or "no history"
    return _editable(_oper("GET", f"/config/{kind}", raw=True))


@tool
@_safe
def obs_config_set(kind: str, config_yaml: str, message: str) -> str:
    """REPLACE a config file of the monitoring stack (needs approval). It is validated (promtool / amtool /
    loki -verify-config / promtail -check-syntax), backed up, applied (reload or restart), verified, and
    git-committed; if apply fails the previous file is restored automatically. Send the complete file.

    Args:
        kind: "prometheus", "rules", "alertmanager", "loki" or "promtail".
        config_yaml: the complete new file content (get the current one with obs_config_get first).
        message: short description for the git log.
    """
    if kind not in CONFIG_KINDS:
        return f"error: kind must be one of {', '.join(CONFIG_KINDS)}"
    return _oper_result(_oper_put(kind, config_yaml, message))


@tool
@_safe
def obs_config_rollback(kind: str) -> str:
    """Restore the previous committed version of a stack config file and apply it (needs approval).

    Args:
        kind: "prometheus", "rules", "alertmanager", "loki" or "promtail".
    """
    if kind not in CONFIG_KINDS:
        return f"error: kind must be one of {', '.join(CONFIG_KINDS)}"
    return _oper_result(_oper_post_json(f"/config/{kind}/rollback"))


# ------------------------------------------------------------------ MLWiki
def _mlwiki_rpc(name, args):
    h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}

    def call(method, params, i):
        body = {"jsonrpc": "2.0", "id": i, "method": method, "params": params}
        txt = _http("POST", MLWIKI, body, h, timeout=90, raw=True)
        for line in txt.splitlines():
            if line.startswith("data:"):
                txt = line[5:]
        return json.loads(txt)
    call("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "ops-agent", "version": "1"}}, 1)
    r = call("tools/call", {"name": name, "arguments": args}, 2)
    if "error" in r:
        raise OpsError(f"mlwiki: {r['error'].get('message')}")
    return "\n".join(_compact_entry(c.get("text", "")) for c in r["result"].get("content", []))


def _compact_entry(txt):
    """MLWiki returns one pretty-printed JSON object per content item; flatten to dense lines."""
    try:
        d = json.loads(txt)
    except ValueError:
        return txt.strip()
    if not isinstance(d, dict):
        return json.dumps(d, separators=(",", ":"))[:1500]
    if "error" in d and len(d) == 1:
        return f"error: {d['error']}"
    if isinstance(d.get("entry"), dict):  # related_models: {entry, same_category[], same_maker[]}
        out = [_flat(d["entry"])]
        for k, v in d.items():
            if k != "entry" and isinstance(v, list):
                out.append(f"  {k}: " + "; ".join(_brief(x) for x in v[:10]))
        return "\n".join(out)
    return _flat(d)


def _brief(x):
    if not isinstance(x, dict):
        return str(x)
    extra = ", ".join(str(x[k]) + ("GB" if k == "footprint_gb" else "") for k in ("category", "footprint_gb", "licence") if x.get(k) not in (None, ""))
    return f"{x.get('name')} ({extra})" if extra else str(x.get("name"))


def _flat(d):
    parts = []
    for k, v in d.items():
        if k == "links" and isinstance(v, dict):
            v = " ".join(map(str, v.values()))
        elif isinstance(v, list):
            v = ", ".join(_brief(x) for x in v[:12])
        elif isinstance(v, dict):
            v = _brief(v) if "name" in v else json.dumps(v, separators=(",", ":"))[:300]
        parts.append(f"{k}: {str(v)[:260]}")
    return "- " + " | ".join(parts)


@tool
@_safe
def mlwiki_find_models(task: str, runs_on: str = "", max_memory_gb: float = 0, limit: int = 8) -> str:
    """Ask MLWiki (the ML model/method encyclopedia) which models or methods fit a job.

    Args:
        task: the job in plain words, e.g. "speech to text for meetings" or "small vision model for OCR".
        runs_on: optional hardware: cpu, nvidia, amd, apple, phone, browser, mcu or npu.
        max_memory_gb: optional memory budget in GB (0 = no limit).
        limit: number of results (max 20).
    """
    args = {"task": task, "limit": min(max(limit, 1), 20)}
    if runs_on:
        args["runs_on"] = runs_on
    if max_memory_gb:
        args["max_memory_gb"] = max_memory_gb
    return _cut(_mlwiki_rpc("find_models", args), 5000)


@tool
@_safe
def mlwiki_related_models(name: str) -> str:
    """MLWiki details for one model/method by exact name, plus related entries (same category, same maker).

    Args:
        name: exact entry name as returned by mlwiki_find_models.
    """
    return _cut(_mlwiki_rpc("related_models", {"name": name}), 5000)


@tool
@_safe
def mlwiki_find_categories(topic: str) -> str:
    """MLWiki: which ML categories cover a topic, where each stands today and what is still missing.

    Args:
        topic: a topic in plain words, e.g. "text to speech" or "time series forecasting".
    """
    return _cut(_mlwiki_rpc("find_categories", {"topic": topic}), 5000)


MLWIKI_TOOLS = [mlwiki_find_models, mlwiki_related_models, mlwiki_find_categories]


def get_mlwiki_tools(prefer_mcp: bool = False):
    """Return MLWiki tools for Agent(tools=...).

    Default: three @tool wrappers over raw stateless JSON-RPC (compact output, no background thread).
    prefer_mcp=True: a Strands MCPClient (streamable HTTP) as a ToolProvider; Agent manages its lifecycle.
    Falls back to the wrappers if the MCP client cannot list tools. No MLWIKI_URL: no MLWiki tools at all.
    """
    if not MLWIKI:
        return []
    if prefer_mcp:
        try:
            try:
                from mcp.client.streamable_http import streamable_http_client as streamablehttp_client  # mcp>=2
            except ImportError:
                from mcp.client.streamable_http import streamablehttp_client  # mcp 1.x
            from strands.tools.mcp import MCPClient
            client = MCPClient(lambda: streamablehttp_client(MLWIKI), prefix="mlwiki")
            with client:
                if client.list_tools_sync():
                    return [client]
        except Exception:  # noqa: BLE001
            pass
    return list(MLWIKI_TOOLS)


# ------------------------------------------------------------------ approval wiring
def approval_tool_behaviors(extra=None):
    """tool_behaviors for ag_ui_strands.StrandsAgentConfig: every DESTRUCTIVE tool raises the AG-UI
    approve/decline interrupt before it runs; only {"approved": true} lets it run."""
    from ag_ui_strands import ToolBehavior
    out = {n: ToolBehavior(interrupt_on_call=True) for n in DESTRUCTIVE}
    out.update(extra or {})
    return out


class ApprovalHook:
    """Plain-Strands (non-AG-UI) fallback: Agent(hooks=[ApprovalHook()]). Raises a native interrupt named
    "ag_ui:tool_call:<tool>" for DESTRUCTIVE tools; resume with {"approved": true} to run, anything else
    cancels. Do NOT combine with approval_tool_behaviors() (that would ask twice)."""

    def register_hooks(self, registry, **_):
        from strands.hooks.events import BeforeToolCallEvent
        registry.add_callback(BeforeToolCallEvent, self._check)

    def _check(self, event):
        name = event.tool_use.get("name", "")
        if name not in DESTRUCTIVE:
            return
        resp = event.interrupt(f"ag_ui:tool_call:{name}", reason={
            "tool_name": name, "tool_input": event.tool_use.get("input", {}), "tool_use_id": event.tool_use.get("toolUseId")})
        if not (isinstance(resp, dict) and resp.get("approved") is True):
            event.cancel_tool = f"User declined '{name}'."


OPS_TOOLS = [
    prom_query, prom_targets, prom_alerts, prom_rules, prom_config_get, prom_config_set, prom_reload,
    loki_query, loki_labels,
    grafana_search, grafana_dashboard_get, grafana_dashboard_upsert, grafana_dashboard_delete,
    grafana_datasources_list, grafana_datasource_upsert, grafana_datasource_delete,
    grafana_alert_rules_list, grafana_alert_rule_upsert, grafana_alert_rule_delete,
    grafana_silences_list, grafana_silence_create, grafana_silence_expire,
    grafana_users_list, grafana_user_admin,
    wazuh_agents, wazuh_alerts, wazuh_rules, wazuh_decoders, wazuh_manager_status, wazuh_config_get,
    wazuh_restart_agent, wazuh_manager_restart,
    obs_status, obs_container_logs, obs_container_restart, obs_config_get, obs_config_set, obs_config_rollback,
]

APP_TOOLS = {"kb_save"}  # destructive tools defined outside this module (app.py / kb_save.py)
assert DESTRUCTIVE <= {t.tool_name for t in OPS_TOOLS} | APP_TOOLS, "DESTRUCTIVE names must match tool names"
