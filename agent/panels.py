"""Model-free APIs behind the UI panels.

- Approvals & audit log (sqlite in the sessions volume): every approve/decline of a destructive tool, with
  user, time, tool, args, result and, for config changes, the obs-operator git commit.
- Alert inbox: live Alertmanager + Grafana alerts, alerts received on the Alertmanager webhook, and recent
  Wazuh alerts (level >= 7), each with an Explain prompt, a silence target and a Grafana link.
- Service map: health of the hosts/services listed in SERVICE_MAP_FILE (or SERVICE_MAP_JSON) from their health
  endpoints, obs-operator /status and firing alerts. Layout and edges come from the same file.
- LiteLLM spend today / this month and the model that served the latest request.
- Live chart data for prom_query range charts, slash commands, and the Alertmanager webhook receiver.
Nothing here calls the model. Secrets come from the environment and are never returned.
"""
import hmac, json, os, re, sqlite3, threading, time, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import ops_tools as o

E = os.environ.get
DB_PATH = os.path.join(E("SESSION_DIR", "/data/sessions"), "audit.db")
ASSISTANT_NAME = E("ASSISTANT_NAME", "") or "Ops"
# Browser-reachable links. Empty = no link is drawn (nothing points at another site's hosts).
GRAFANA_PUBLIC = E("GRAFANA_PUBLIC_URL", "").rstrip("/")
KIWI_PUBLIC = E("KIWI_PUBLIC_URL", "").rstrip("/")
NODE_DASH = E("GRAFANA_NODE_DASHBOARD", "")  # uid of "Node Exporter Full" (grafana.com 1860) after import
SELF_IP = E("AGENT_LAN_IP", "")
# /backup slash command: Loki stream selector for the hypervisor's backup logs and the KB runbook page.
BACKUP_LOKI_SELECTOR = E("BACKUP_LOKI_SELECTOR", "")
BACKUP_RUNBOOK_PATH = E("BACKUP_RUNBOOK_PATH", "")
BACKUP_NOTE = E("BACKUP_NOTE", "")  # optional sentence shown before the runbook link (e.g. where the KB is mirrored)
_lock = threading.Lock()

# ---------------------------------------------------------------- audit store
def _db():
    c = sqlite3.connect(DB_PATH, timeout=10)
    c.row_factory = sqlite3.Row
    return c


def init_db():
    with _lock, _db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, ts REAL, user TEXT, thread TEXT, tool TEXT,
          args TEXT, decision TEXT, result TEXT, commit_hash TEXT, kind TEXT, tool_call_id TEXT, interrupt_id TEXT);
        CREATE TABLE IF NOT EXISTS pending(interrupt_id TEXT PRIMARY KEY, ts REAL, user TEXT, thread TEXT,
          tool TEXT, args TEXT, tool_call_id TEXT);
        CREATE TABLE IF NOT EXISTS webhook_alerts(fingerprint TEXT PRIMARY KEY, status TEXT, labels TEXT,
          annotations TEXT, starts_at TEXT, ends_at TEXT, received REAL);
        """)
        # Results stored before create_user stopped returning the first password.
        for row in c.execute("SELECT id, result FROM audit WHERE result LIKE '%one-time password: %'").fetchall():
            c.execute("UPDATE audit SET result=? WHERE id=?",
                      (re.sub(r"(one-time password: )\S+", r"\1[removed]", row["result"]), row["id"]))


CONFIG_KIND_OF_TOOL = {"prom_config_set": "prometheus", "prom_reload": "prometheus"}


def record_pending(interrupt_id, user, thread, tool, args, tool_call_id):
    with _lock, _db() as c:
        c.execute("INSERT OR REPLACE INTO pending VALUES(?,?,?,?,?,?,?)",
                  (interrupt_id, time.time(), user, thread, tool, json.dumps(args or {}), tool_call_id))


PENDING_MAX_AGE = 86400  # seconds: an approval on an older card counts as a decline


def take_pending(interrupt_id, user, thread):
    """The pending card with this id, once, and only for the user and thread it was shown in."""
    with _lock, _db() as c:
        row = c.execute("SELECT * FROM pending WHERE interrupt_id=? AND user=? AND thread=?",
                        (interrupt_id, user, thread)).fetchone()
        if row:
            c.execute("DELETE FROM pending WHERE interrupt_id=?", (interrupt_id,))
        return dict(row) if row else None


def audit_add(user, thread, tool, args, decision, tool_call_id=None, interrupt_id=None, result=None):
    a = args if isinstance(args, dict) else json.loads(args or "{}")
    kind = a.get("kind") if isinstance(a.get("kind"), str) else CONFIG_KIND_OF_TOOL.get(tool)
    with _lock, _db() as c:
        cur = c.execute("INSERT INTO audit(ts,user,thread,tool,args,decision,result,kind,tool_call_id,interrupt_id)"
                        " VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (time.time(), user, thread, tool, json.dumps(a), decision, result, kind, tool_call_id, interrupt_id))
        return cur.lastrowid


def audit_result(tool_call_id, text):
    commit = re.search(r"commit=([0-9a-f]{6,40})", text or "")
    with _lock, _db() as c:
        c.execute("UPDATE audit SET result=?, commit_hash=? WHERE tool_call_id=? AND result IS NULL",
                  ((text or "")[:2000], commit.group(1) if commit else None, tool_call_id))


def audit_list(limit=60):
    with _lock, _db() as c:
        rows = [dict(r) for r in c.execute("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,))]
    latest_commit = {}
    for r in rows:  # newest first: Undo only on the newest committed change of each config kind
        r["args"] = json.loads(r["args"] or "{}")
        r["undo"] = bool(r["commit_hash"] and r["kind"] and r["kind"] not in latest_commit
                         and r["tool"] != "obs_config_rollback" and r["decision"] == "approved")
        if r["commit_hash"] and r["kind"]:
            latest_commit.setdefault(r["kind"], r["id"])
    return rows


# ---------------------------------------------------------------- alert inbox
def _since(ts):
    return (ts or "")[:19].replace("T", " ")


def _grafana_link_for(labels):
    if not GRAFANA_PUBLIC:
        return None
    inst = labels.get("instance", "")
    if NODE_DASH and re.match(r"^[\d.]+:9100$", inst):
        return f"{GRAFANA_PUBLIC}/d/{NODE_DASH}?var-instance={urllib.parse.quote(inst)}"
    return f"{GRAFANA_PUBLIC}/alerting/list?search={urllib.parse.quote(labels.get('alertname', ''))}"


def _am_item(a, source):
    lab, ann = a.get("labels", {}), a.get("annotations", {})
    name = lab.get("alertname", "alert")
    where = lab.get("instance") or lab.get("job") or lab.get("host") or ""
    matchers = {k: lab[k] for k in ("alertname", "instance", "job") if lab.get(k)}
    return {
        "id": f"{source}:{a.get('fingerprint', name + where)}", "source": source, "name": name, "where": where,
        "severity": lab.get("severity", "warning"), "summary": ann.get("summary") or ann.get("description") or "",
        "since": _since(a.get("startsAt")), "grafana": _grafana_link_for(lab),
        "silence": {"alertmanager": "grafana" if source == "grafana" else "prometheus", "matchers": matchers},
        "explain": f"Explain the firing alert {name}{' on ' + where if where else ''} ({source}). Find the runbook for it in "
                   f"the knowledge base and pull the last hour of Loki logs for that host, then tell me what to check.",
    }


def alerts():
    out, errors = [], []
    live = set()
    try:
        # All alerts Alertmanager knows (incl. silenced), so webhook copies of silenced alerts stay hidden.
        for a in o._http("GET", f"{o.AM}/api/v2/alerts?active=true&silenced=true&inhibited=true", timeout=10):
            live.add(a.get("fingerprint"))
            if a.get("status", {}).get("state") == "active":
                out.append(_am_item(a, "alertmanager"))
    except Exception as e:  # noqa: BLE001
        errors.append(f"alertmanager: {e}")
    try:
        for a in o._g("GET", "/api/alertmanager/grafana/api/v2/alerts?active=true&silenced=false&inhibited=false"):
            out.append(_am_item(a, "grafana"))
    except Exception as e:  # noqa: BLE001
        errors.append(f"grafana: {e}")
    cutoff = time.time() - 86400
    with _lock, _db() as c:
        hooks = [dict(r) for r in c.execute("SELECT * FROM webhook_alerts WHERE status='firing' AND received>?", (cutoff,))]
    for h in hooks:
        if h["fingerprint"] in live:
            continue
        item = _am_item({"labels": json.loads(h["labels"]), "annotations": json.loads(h["annotations"]),
                         "startsAt": h["starts_at"], "fingerprint": h["fingerprint"]}, "webhook")
        item["silence"]["alertmanager"] = "prometheus"
        out.append(item)
    wazuh_total = 0
    try:
        r = o._oper("GET", "/wazuh/alerts?" + urllib.parse.urlencode({"minutes": 1440, "min_level": 7, "limit": 50}),
                    wazuh=True, timeout=30)
        wazuh_total = r.get("total", 0)
        groups = {}
        for a in r.get("alerts", []):
            key = (a.get("rule"), a.get("agent"))
            g = groups.setdefault(key, {**a, "count": 0})
            g["count"] += 1
        for (rule, agent), a in sorted(groups.items(), key=lambda kv: (-int(kv[1].get("level", 0)), kv[1].get("ts", "")), reverse=False):
            out.append({
                "id": f"wazuh:{rule}:{agent}", "source": "wazuh", "name": a.get("desc", f"rule {rule}"), "where": agent,
                "severity": "critical" if int(a.get("level", 0)) >= 12 else "high" if int(a.get("level", 0)) >= 10 else "notice",
                "summary": f"Wazuh rule {rule}, level {a.get('level')}, seen {a['count']}x in the latest 50", "since": _since(a.get("ts")),
                "count": a["count"], "level": a.get("level"), "grafana": f"{GRAFANA_PUBLIC}/explore" if GRAFANA_PUBLIC else None,
                "silence": None,
                "explain": f"Explain the Wazuh alert '{a.get('desc')}' (rule {rule}, level {a.get('level')}) on {agent}. "
                           f"Check recent wazuh_alerts for it, find any runbook in the knowledge base and pull the last hour "
                           f"of Loki logs for {agent}, then tell me whether it needs action.",
            })
    except Exception as e:  # noqa: BLE001
        errors.append(f"wazuh: {e}")
    out = [_with_silence_prompt(item) for item in out]
    return {"alerts": out, "wazuh_total_24h": wazuh_total, "errors": errors, "grafana": GRAFANA_PUBLIC,
            "checked": datetime.now(timezone.utc).isoformat()[:19] + "Z"}


# The alert panel's Silence button goes through the same approval card as every other state-changing action.
# The click sends the assistant a ready-made request (silence_prompt below); the assistant calls
# grafana_silence_create, which always stops at the Approve / Decline card, and the decision and its result
# land in the audit log like any other. Nothing here posts a silence. The request stays narrow: exact-match
# matchers only (operator characters in a value are refused, never read as =~ / != / !~) and at most
# PANEL_SILENCE_MAX_MINUTES long.
PANEL_SILENCE_MAX_MINUTES = 240
_MATCHER_VALUE = re.compile(r'^[^=~!,"\\\s][^=~!,"\\\x00-\x1f]*$')


def silence_prompt(alertmanager, matchers, minutes=60, name=""):
    """The chat request the Silence button sends. Raises ValueError for anything but a narrow, exact-match silence."""
    if alertmanager not in ("grafana", "prometheus"):
        raise ValueError("alertmanager must be grafana or prometheus")
    clean = {}
    for k, v in (matchers or {}).items():
        if k not in ("alertname", "instance", "job"):
            raise ValueError(f"unsupported matcher {k!r}; use alertname, instance or job")
        if not isinstance(v, str) or not _MATCHER_VALUE.match(v) or len(v) > 200:
            raise ValueError(f"matcher {k} must be a plain value (no = ~ ! , quotes or backslashes)")
        clean[k] = v
    if "alertname" not in clean:
        raise ValueError("an alertname matcher is required")
    minutes = min(max(int(minutes or 60), 5), PANEL_SILENCE_MAX_MINUTES)
    spec = ",".join(f"{k}={v}" for k, v in clean.items())
    return (f"Silence the alert {name or clean['alertname']} for {minutes} minutes. Call grafana_silence_create with "
            f"exactly these arguments and nothing else: matchers \"{spec}\", minutes {minutes}, "
            f"comment \"silenced {minutes} min from the {ASSISTANT_NAME} UI ({name or clean['alertname']})\", "
            f"alertmanager \"{alertmanager}\". I will approve or decline on the card.")


def _with_silence_prompt(item):
    """Attach the Silence button's request to an alert item, or None when it cannot be silenced narrowly."""
    target = item.get("silence")
    try:
        item["silence_prompt"] = silence_prompt(target["alertmanager"], target["matchers"], 60, item.get("name", "")) if target else None
    except ValueError:
        item["silence_prompt"] = None
    return item


def webhook_store(payload):
    n = 0
    with _lock, _db() as c:
        for a in payload.get("alerts", []):
            fp = a.get("fingerprint") or json.dumps(a.get("labels", {}), sort_keys=True)
            c.execute("INSERT OR REPLACE INTO webhook_alerts VALUES(?,?,?,?,?,?,?)",
                      (fp, a.get("status", "firing"), json.dumps(a.get("labels", {})), json.dumps(a.get("annotations", {})),
                       a.get("startsAt", ""), a.get("endsAt", ""), time.time()))
            n += 1
    return n


def webhook_authorized(header):
    token = os.environ.get("ALERT_WEBHOOK_TOKEN", "")
    given = (header or "").removeprefix("Bearer ").strip()
    return bool(token) and hmac.compare_digest(given.encode(), token.encode())


# ---------------------------------------------------------------- service map
# The map is site configuration: SERVICE_MAP_FILE (YAML or JSON; config/agent/services.yaml.example) or
# SERVICE_MAP_JSON (same structure inline). Structure:
#   agent_node: <id of the node that is this agent>          (AGENT_NODE_ID overrides; default "agent")
#   nodes: [{id, name, role, label?, ip?, probes: {name: url}, node?: "ip:9100", logs?: <Loki host>,
#            obs?: mon|wazuh (attach that obs-operator sidecar's /status), pos?: [x, y] (UI viewBox 340x300)}]
#   edges: [[from_id, to_id, "label"], ...]                  (SERVICE_MAP_EDGES_JSON overrides)
# Without any map the panel shows only the agent itself.
def _read_map_source():
    path, inline = E("SERVICE_MAP_FILE", ""), E("SERVICE_MAP_JSON", "")
    if path:
        try:
            with open(path) as f:
                text = f.read()
        except OSError as e:
            print(f"service map: cannot read SERVICE_MAP_FILE={path}: {e}; showing the agent only", flush=True)
            return {}
        if path.endswith((".yaml", ".yml")):
            import yaml  # PyYAML ships with the agent image (strands/mcp dependency)
            return yaml.safe_load(text) or {}
        return json.loads(text or "{}")
    return json.loads(inline) if inline else {}


def load_service_map():
    raw = _read_map_source()
    nodes = raw if isinstance(raw, list) else list(raw.get("nodes") or [])
    edges = [] if isinstance(raw, list) else list(raw.get("edges") or [])
    if E("SERVICE_MAP_EDGES_JSON"):
        edges = json.loads(E("SERVICE_MAP_EDGES_JSON"))
    agent_id = E("AGENT_NODE_ID") or (None if isinstance(raw, list) else raw.get("agent_node")) or "agent"
    out = []
    for n in nodes:
        n = {**n, "probes": dict(n.get("probes") or {})}
        n.setdefault("name", str(n["id"]))
        n.setdefault("role", "")
        n["self"] = str(n["id"]) == str(agent_id)
        if n["self"]:
            n["ip"] = n.get("ip") or SELF_IP
        out.append(n)
    if not any(n["self"] for n in out):
        out.insert(0, {"id": agent_id, "name": "agent", "role": f"{ASSISTANT_NAME} agent + UI", "ip": SELF_IP,
                       "probes": {}, "self": True})
    ids = {str(n["id"]) for n in out}
    edges = [list(e[:3]) for e in edges if len(e) >= 2 and str(e[0]) in ids and str(e[1]) in ids]
    return out, edges


CTS, EDGES = load_service_map()
_map_cache = {"t": 0, "v": None}


def probes():
    """name -> health URL of every probe in the service map (service_status falls back to this)."""
    return {name: url for ct in CTS for name, url in ct["probes"].items()}


def _probe(url):
    t = time.time()
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            return {"ok": True, "detail": f"HTTP {r.status}, {int((time.time() - t) * 1000)} ms"}
    except urllib.error.HTTPError as e:
        return {"ok": False, "detail": f"HTTP {e.code}"}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "detail": type(e).__name__}


def _label(ct):
    return str(ct.get("label") or ct["id"])


def _title(n):
    return n["name"] if n["label"] == n["name"] else f"{n['label']} {n['name']}"


def service_map():
    if _map_cache["v"] and time.time() - _map_cache["t"] < 15:
        return _map_cache["v"]
    jobs = [(str(ct["id"]), n, u) for ct in CTS for n, u in ct["probes"].items()]
    with ThreadPoolExecutor(8) as ex:
        results = dict(zip([(i, n) for i, n, _ in jobs], ex.map(lambda j: _probe(j[2]), jobs), strict=False))
    obs = {}
    for mode in sorted({ct.get("obs") for ct in CTS if ct.get("obs") in ("mon", "wazuh")}):
        try:
            obs[mode] = o._oper("GET", "/status", wazuh=mode == "wazuh", timeout=10)
        except Exception as e:  # noqa: BLE001
            obs[mode] = {"error": str(e)[:120]}
    firing = []
    if o.AM:
        try:
            firing = o._http("GET", f"{o.AM}/api/v2/alerts?active=true&silenced=false", timeout=8)
        except Exception:  # noqa: BLE001
            pass
    nodes = []
    for ct in CTS:
        checks = [{"name": n, **results[(str(ct["id"]), n)]} for n in ct["probes"]]
        if ct["self"]:
            checks = [{"name": "agent", "ok": True, "detail": "answering (this request)"}]
        if ct.get("obs") in obs:
            for svc, state in obs[ct["obs"]].items():
                if any(c["name"] == svc for c in checks):
                    continue  # already probed over HTTP
                ok = isinstance(state, str) and (state.startswith("Up") or state == "active")
                checks.append({"name": svc, "ok": ok, "detail": str(state)[:60]})
        alerts_here = [a["labels"].get("alertname") for a in firing
                       if ct.get("ip") and ct["ip"] in a.get("labels", {}).get("instance", "")]
        bad = [c for c in checks if not c["ok"]]
        state = "down" if checks and len(bad) == len(checks) else "warn" if bad or alerts_here else "up"
        grafana = (f"{GRAFANA_PUBLIC}/d/{NODE_DASH}?var-instance={urllib.parse.quote(ct['node'])}"
                   if ct.get("node") and GRAFANA_PUBLIC and NODE_DASH else None)
        nodes.append({"id": ct["id"], "label": _label(ct), "name": ct["name"], "role": ct["role"], "self": ct["self"],
                      "pos": ct.get("pos"), "state": state, "checks": checks, "alerts": alerts_here, "grafana": grafana,
                      "prompt": f"Tell me about {ct['name']} ({_label(ct)}, {ct['role']}): is it healthy right now, what do "
                                f"its recent logs show{' (Loki host ' + ct['logs'] + ')' if ct.get('logs') else ''}, and "
                                f"which Grafana dashboard covers it?"})
    v = {"nodes": nodes, "edges": EDGES, "checked": datetime.now(timezone.utc).isoformat()[:19] + "Z"}
    _map_cache.update(t=time.time(), v=v)
    return v


# ---------------------------------------------------------------- LiteLLM spend + model
# The agent's LiteLLM key is meant to be a virtual key limited to its routes (agent-default / agent-strong /
# ops-reasoning) with a monthly budget. Virtual keys cannot read /spend/logs, so spend comes from /key/info (this key only, current
# budget period = calendar month) and the serving model from the response headers app.TrackingOpenAIModel notes.
_spend_cache = {"t": 0, "v": None}
_last_model = {}


def note_model(name, group, key_spend=None):
    _last_model.update(model=name, route=group, at=datetime.now(timezone.utc).isoformat()[:19] + "Z")
    try:
        _last_model["key_spend"] = float(key_spend)
    except (TypeError, ValueError):
        pass


def spend(gateway, key):
    if not (_spend_cache["v"] and time.time() - _spend_cache["t"] < 60):
        base = gateway.removesuffix("/").removesuffix("/v1")
        v = {"available": False}
        try:
            info = o._http("GET", f"{base}/key/info", headers={"Authorization": f"Bearer {key}"}, timeout=20).get("info", {})
            v.update(available=True, month=round(float(info.get("spend") or 0), 4), budget=info.get("max_budget"),
                     budget_reset_at=info.get("budget_reset_at"), key_alias=info.get("key_alias"),
                     models=info.get("models"), scope=f"agent spend (LiteLLM key {info.get('key_alias') or '?'}, this budget period)")
        except Exception as e:  # noqa: BLE001
            v["error"] = str(e)[:200]
        _spend_cache.update(t=time.time(), v=v)
    v = dict(_spend_cache["v"])
    if _last_model:
        v.update(last_model=_last_model.get("model"), last_route=_last_model.get("route"), last_at=_last_model.get("at"))
    return v


# ---------------------------------------------------------------- live chart data
def chart(query, minutes, step=0):
    text = o.prom_query(query=query, range_minutes=min(max(int(minutes), 5), 10080), step_seconds=int(step or 0))
    m = re.search(r"\{\"chart\".*\}", text)
    if not m:
        return {"error": text[:300]}
    spec = json.loads(m.group(0))
    spec["chart"]["live"] = {"query": query, "minutes": int(minutes), "step": int(step or 0)}
    return spec


# ---------------------------------------------------------------- slash commands
SLASH_HELP = ("**Slash commands** (answered without the model):\n"
              "- `/status`: every service on the service map\n- `/alerts`: what is firing now\n"
              "- `/logs <service>`: recent log lines (e.g. `/logs prometheus`, `/logs wazuh-host`)\n"
              "- `/backup`: the backup check, recent backup log lines and the backup runbook")


def _md_table(rows, head):
    return "| " + " | ".join(head) + " |\n|" + "---|" * len(head) + "\n" + "\n".join("| " + " | ".join(r) + " |" for r in rows)


def slash(text, service_status=None):
    parts = text.strip().split(maxsplit=1)
    cmd, arg = parts[0].lower(), (parts[1].strip() if len(parts) > 1 else "")
    if cmd == "/status":
        m = service_map()
        rows = [[_title(n), {"up": "🟢 up", "warn": "🟡 check", "down": "🔴 down"}[n["state"]],
                 "; ".join(f"{c['name']} {'ok' if c['ok'] else c['detail']}" for c in n["checks"])[:160] or "-"] for n in m["nodes"]]
        bad = [n["name"] for n in m["nodes"] if n["state"] != "up"]
        head = "Everything answers its health checks." if not bad else f"Needs a look: {', '.join(bad)}."
        return f"{head}\n\n" + _md_table(rows, ["Node", "State", "Checks"]) + f"\n\n_Checked {m['checked']}_"
    if cmd == "/alerts":
        a = alerts()
        firing = [x for x in a["alerts"] if x["source"] != "wazuh"]
        waz = [x for x in a["alerts"] if x["source"] == "wazuh"]
        out = [f"**{len(firing)} firing** (Alertmanager + Grafana + webhook)."]
        out += [f"- **{x['name']}** {x['where']} ({x['source']}, since {x['since']}) {x['summary']}" for x in firing[:15]]
        out.append(f"\n**Wazuh:** {a['wazuh_total_24h']} alerts at level 7+ in the last 24 h"
                   + (": " + "; ".join(f"{x['name']} on {x['where']} ×{x['count']}" for x in waz[:5]) if waz else "."))
        if a["errors"]:
            out.append("\n_Could not read: " + "; ".join(a["errors"]) + "_")
        import checks  # lazy: checks imports panels
        bad = [c for c in checks.listing() if c["state"] != "OK"]
        out.append(f"\n**Scheduled checks:** {len(bad)} not OK" + ("." if not bad else ":"))
        out += [f"- {c['state']} **{c['title']}**: {c['reason']}" for c in bad[:8]]
        return "\n".join(out)
    if cmd == "/logs":
        if not arg:
            return "Usage: `/logs <service>`, e.g. `/logs prometheus`, `/logs wazuh-manager`, `/logs mon-host`."
        name = arg.split()[0]
        if name in o.MON_NAMES | o.WAZUH_NAMES:
            body = o.obs_container_logs(name=name, lines=25)
        else:
            hosts = o.loki_labels(label="host")
            known = [h.strip() for h in hosts.split(":", 1)[-1].split(",")]
            if name not in known:
                return (f"No logs are collected for `{name}`. Loki has hosts: {', '.join(known)}; containers: "
                        f"{', '.join(sorted(o.MON_NAMES | o.WAZUH_NAMES))}.")
            body = o.loki_query(logql=f'{{host="{name}"}}', minutes=60, limit=25)
        return f"**Logs: {name}** (newest first)\n\n```text\n{body}\n```"
    if cmd == "/backup":
        import checks  # lazy: checks imports panels
        b = next((c for c in checks.listing() if c["id"] == "backup"), None)
        out = [f"**Backup check** ({b['state']}, checked {b['checked_at']}): {b['reason']}" if b else ""]
        ob = checks.offbox_status()
        out.append(f"**Off-box copy** ({ob[0]}): {ob[1]}" if ob else "**Off-box copy:** not configured (no offbox.json).")
        if BACKUP_LOKI_SELECTOR:
            body = o.loki_query(logql=BACKUP_LOKI_SELECTOR + ' |~ "(?i)vzdump|backup job|INFO: Finished Backup|ERROR: Backup"',
                                minutes=10080, limit=15)
            out.append(f"**Backup log lines** from the last 7 days (Loki, `{BACKUP_LOKI_SELECTOR}`):\n\n```text\n{body}\n```")
        else:
            out.append("_No backup log stream configured (BACKUP_LOKI_SELECTOR)._")
        if BACKUP_RUNBOOK_PATH:
            page = BACKUP_RUNBOOK_PATH
            link = f"[{page}]({KIWI_PUBLIC}/page/{urllib.parse.quote(page)})" if KIWI_PUBLIC else page
            out.append(f"{BACKUP_NOTE + ' ' if BACKUP_NOTE else ''}How to check and restore: {link}.")
        elif BACKUP_NOTE:
            out.append(BACKUP_NOTE)
        return "\n\n".join(x for x in out if x)
    return SLASH_HELP
