#!/usr/bin/env python3
"""Generate docs/TOOLS.md from the source code (stdlib ast only; nothing is imported or executed).

Covers: every Strands @tool (name, purpose, args, backend + API paths it calls, read-only vs approval-gated, which
agent endpoint gets it), the agent's HTTP endpoints, the UI's proxy allowlist, slash commands, scheduled checks,
obs-operator endpoints, and every environment variable the code reads.

Usage:
  python3 deploy/gen_tools_doc.py                     # write docs/TOOLS.md from ./agent ./ui ./obs-operator
  python3 deploy/gen_tools_doc.py --stdout            # print instead of writing
  python3 deploy/gen_tools_doc.py --agent DIR --ui DIR --obs DIR   # other source trees with the same layout
  python3 deploy/gen_tools_doc.py --check-env config/agent/agent.env.example
        # exit 1 if an env var read by agent/ is missing from the example file
"""
from __future__ import annotations

import argparse, ast, re, sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

# Which helper call means which backend (helper names are defined in agent/ops_tools.py and app.py).
HELPER_BACKEND = {
    "_g": "Grafana HTTP API (GRAFANA_URL; service-account token, or server-admin basic auth when admin=True)",
    "_w": "Wazuh manager API (WAZUH_API_URL; JWT from WAZUH_API_USER/PASSWORD)",
    "_oper": "obs-operator sidecar",
    "_oper_put": "obs-operator sidecar (OBS_OPERATOR_URL)",
    "_oper_post_json": "obs-operator sidecar",
    "_mlwiki_rpc": "MLWiki MCP server (MLWIKI_URL, JSON-RPC tools/call)",
    "_am_base": "Alertmanager v2 API (Prometheus Alertmanager at ALERTMANAGER_URL, or Grafana's built-in one)",
    "save": "KiwiFS file API, `runs` space (KIWI_URL + KIWI_RUNS_KEY)",
}
NAME_BACKEND = {
    "PROM": "Prometheus HTTP API (PROM_URL)",
    "LOKI": "Loki HTTP API (LOKI_URL)",
    "AM": "Prometheus Alertmanager (ALERTMANAGER_URL)",
    "KB": "KiwiFS REST API (KIWI_URL + KIWI_KEY, read scope)",
    "SERVICES": "HTTP health URLs from SERVICES_JSON",
}


def parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(), filename=str(path))


def is_tool(fn: ast.FunctionDef) -> bool:
    return any((isinstance(d, ast.Name) and d.id == "tool") or (isinstance(d, ast.Attribute) and d.attr == "tool")
               for d in fn.decorator_list)


def split_doc(doc: str) -> tuple[str, dict[str, str]]:
    doc = doc or ""
    head, _, args = doc.partition("Args:")
    purpose = " ".join(head.split())
    out, cur = {}, None
    for line in args.splitlines():
        m = re.match(r"^\s{4,12}([A-Za-z_]\w*):\s*(.*)$", line)
        if m:
            cur = m.group(1)
            out[cur] = m.group(2).strip()
        elif cur and line.strip():
            out[cur] += " " + line.strip()
    return purpose, out


def fn_args(fn: ast.FunctionDef) -> list[tuple[str, str, str]]:
    a = fn.args
    pos = a.args
    defaults = [None] * (len(pos) - len(a.defaults)) + list(a.defaults)
    rows = []
    for arg, d in zip(pos, defaults, strict=False):
        rows.append((arg.arg, ast.unparse(arg.annotation) if arg.annotation else "", "" if d is None else ast.unparse(d)))
    return rows


def calls_in(fn: ast.AST) -> tuple[set[str], set[str], set[str]]:
    """helpers called, module-level URL names referenced, and API path literals."""
    helpers, names, paths = set(), set(), set()
    oper_mon = oper_wazuh = False
    for node in ast.walk(fn):
        if isinstance(node, ast.Call):
            f = node.func
            nm = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""
            if nm in HELPER_BACKEND or nm in ("_http", "_get"):
                helpers.add(nm)
            if nm == "_oper_put":
                paths.add("/config/{kind} (PUT)")
            if nm in ("_oper", "_oper_post_json", "_oper_put"):
                kw = next((k.value for k in node.keywords if k.arg == "wazuh"), None)
                if kw is None or (isinstance(kw, ast.Constant) and kw.value is False):
                    oper_mon = True
                elif isinstance(kw, ast.Constant) and kw.value is True:
                    oper_wazuh = True
                else:  # decided at run time (e.g. by container name): both sidecars
                    oper_mon = oper_wazuh = True
        elif isinstance(node, ast.Name) and node.id in NAME_BACKEND:
            names.add(node.id)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            s = node.value
            m = re.match(r"^(/[A-Za-z0-9_./{}-]*)", s)
            if m and len(m.group(1)) > 1 and not s.startswith("//") and " " not in m.group(1):
                paths.add(m.group(1).rstrip("?"))
        elif isinstance(node, ast.JoinedStr):
            txt = "".join(v.value if isinstance(v, ast.Constant) else "{}" for v in node.values)
            for m in re.finditer(r"(?:\{\}|^)(/[A-Za-z0-9_./{}-]+)", txt):
                p = m.group(1).split("?")[0]
                if len(p) > 1:
                    paths.add(p)
    if oper_wazuh:
        helpers.add("_oper:wazuh")
    if oper_mon:
        helpers.add("_oper:mon")
    paths = {p for p in paths if p not in ("/{}",)}
    clean = set()
    for p in paths:
        if p.endswith("/") and any(q != p and q.startswith(p) for q in paths):
            continue
        if any(q != p and q.endswith(p) and len(q) > len(p) for q in paths):
            continue
        clean.add(p)
    return helpers, names, clean


def backend_text(helpers, names) -> str:
    out = []
    for h in sorted(helpers):
        if h == "_oper:wazuh":
            out.append("obs-operator sidecar on the Wazuh host (WAZUH_OPERATOR_URL)")
        elif h == "_oper:mon":
            out.append("obs-operator sidecar on the Prometheus/Loki/Grafana host (OBS_OPERATOR_URL)")
        elif h in HELPER_BACKEND and h not in ("_oper", "_oper_post_json", "_oper_put"):
            out.append(HELPER_BACKEND[h])
    for n in sorted(names):
        out.append(NAME_BACKEND[n])
    seen, res = set(), []
    for x in out:
        if x not in seen:
            seen.add(x)
            res.append(x)
    return "; ".join(res) or "(none: local)"


def set_literal(mod: ast.Module, name: str) -> set[str]:
    for node in mod.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            v = node.value
            if isinstance(v, (ast.Set, ast.List, ast.Tuple)):
                return {e.value for e in v.elts if isinstance(e, ast.Constant)}
    return set()


def list_names(mod: ast.Module, name: str) -> list[str]:
    for node in mod.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            if isinstance(node.value, ast.List):
                return [e.id for e in node.value.elts if isinstance(e, ast.Name)]
    return []


def collect_tools(agent: Path):
    rows = []
    files = [("ops_tools.py", agent / "ops_tools.py"), ("app.py", agent / "app.py"), ("kb_save.py", agent / "kb_save.py")]
    for label, p in files:
        if not p.exists():
            continue
        for node in ast.walk(parse(p)):
            if isinstance(node, ast.FunctionDef) and is_tool(node):
                purpose, argdoc = split_doc(ast.get_docstring(node) or "")
                helpers, names, paths = calls_in(node)
                if node.name == "kb_save":
                    helpers.add("save")
                    paths.add("/api/kiwi/file")
                rows.append({"name": node.name, "file": f"agent/{label}", "line": node.lineno, "purpose": purpose,
                             "args": [(n, t, d, argdoc.get(n, "")) for n, t, d in fn_args(node)],
                             "backend": backend_text(helpers, names), "paths": sorted(paths)})
    return rows


LABELS: dict[str, str] = {}


def label(root: Path) -> str:
    return LABELS.get(str(root), root.name)


def collect_env(roots: list[Path]) -> dict[str, list[str]]:
    pats = [re.compile(r"""os\.environ(?:\.get)?\s*[\[(]\s*["']([A-Z][A-Z0-9_]*)["']"""),   # may span lines
            re.compile(r"""\bE\(\s*["']([A-Z][A-Z0-9_]*)["']"""),
            re.compile(r"""process\.env\.([A-Z][A-Z0-9_]*)""")]
    found: dict[str, list[str]] = {}
    for root in roots:
        if not root.exists():
            continue
        for p in sorted(root.rglob("*")):
            if p.suffix not in (".py", ".ts", ".tsx") or "node_modules" in p.parts or ".next" in p.parts:
                continue
            text = p.read_text(errors="replace")
            for pat in pats:
                for m in pat.finditer(text):
                    line = text.count("\n", 0, m.start(1)) + 1
                    found.setdefault(m.group(1), []).append(f"{label(root)}/{p.relative_to(root)}:{line}")
    return {k: sorted(set(v), key=lambda s: (s.rsplit(":", 1)[0], int(s.rsplit(":", 1)[1]))) for k, v in sorted(found.items())}


ROUTE_DESC = {
    "/": "classic single-page chat (HTML)", "/health": "liveness + model route name",
    "/whoami": "identity the agent resolved for this request, and whether a valid token was sent", "/status": "probe every SERVICES_JSON URL",
    "/chat": "classic chat turn (read-only tools; guests: GUEST_TOOLS); body {message}",
    "/history": "the caller's classic-chat conversation (last 60 messages)",
    "/alerts/webhook": "Alertmanager webhook receiver (stores alerts for the inbox)",
    "/panel/alerts": "alert inbox: Alertmanager/Grafana firing + Wazuh + webhook history + checks",
    "/panel/audit": "approval audit log (decision, result, undo hint)",
    "/panel/chart": "PromQL range query as chart JSON",
    "/panel/checks": "last results of the scheduled checks", "/panel/checks/run": "run all scheduled checks now",
    "/panel/map": "service map nodes/edges with live probe results (15 s cache)",
    "/panel/silence": "retired (410): the inbox Silence button now asks the assistant, which stops at the approval card",
    "/panel/slash": "slash commands answered without the model",
    "/panel/spend": "LiteLLM virtual-key spend vs budget (/key/info)",
}


def collect_routes(app: Path):
    mod = parse(app)
    rows = []
    for node in ast.walk(mod):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for d in node.decorator_list:
                if isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) and d.func.attr in ("get", "post", "put", "delete") \
                        and isinstance(d.func.value, ast.Name) and d.func.value.id == "app":
                    path = d.args[0].value if d.args and isinstance(d.args[0], ast.Constant) else "?"
                    src = ast.unparse(node).replace("'", '"')
                    auth = []
                    if "Depends(signed_in)" in src or 'user_of(request) == "guest"' in src:
                        auth.append("403 for guests (needs token / Tailscale / LAN identity)")
                    elif '"guest"' in src:
                        auth.append("identity resolved; guests get no stored conversation")
                    if "webhook_authorized" in src:
                        auth.append("Bearer ALERT_WEBHOOK_TOKEN")
                    if not auth and "user_of(request)" in src:
                        auth.append("identity resolved (guest allowed)")
                    params = [a.arg for a in node.args.args if a.arg not in ("request", "user")]
                    doc = (ast.get_docstring(node) or "").split("\n")[0] or ROUTE_DESC.get(path, "")
                    rows.append((d.func.attr.upper(), path, node.name, ", ".join(params), "; ".join(auth) or "none", doc, node.lineno))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "add_strands_fastapi_endpoint":
            path = next((a.value for a in node.args if isinstance(a, ast.Constant) and str(a.value).startswith("/")), "/agui")
            rows.append(("POST", path, "PerUserAgents (ag-ui-strands)", "RunAgentInput (AG-UI)",
                         "identity via agui_identity; guests get GUEST_TOOLS only", "AG-UI stream: text, tool steps, approval interrupts",
                         node.lineno))
    return sorted(rows, key=lambda r: (r[1], r[0]))


def collect_slash(panels: Path):
    mod = parse(panels)
    cmds = []
    for node in ast.walk(mod):
        if isinstance(node, ast.FunctionDef) and node.name == "slash":
            for n in ast.walk(node):
                if isinstance(n, ast.Compare) and isinstance(n.left, ast.Name) and n.left.id == "cmd":
                    for c in n.comparators:
                        if isinstance(c, ast.Constant):
                            cmds.append(c.value)
    help_txt = ""
    for node in mod.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "SLASH_HELP" for t in node.targets):
            help_txt = ast.literal_eval(node.value)
    desc = dict(re.findall(r"`(/\w+)[^`]*`:\s*([^\n]+)", help_txt))
    return [(c, desc.get(c, "")) for c in cmds]


def collect_checks(checks: Path):
    mod = parse(checks)
    consts = {}
    for node in mod.body:
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    try:
                        consts[t.id] = ast.literal_eval(node.value)
                    except Exception:  # noqa: BLE001
                        pass
                elif isinstance(t, ast.Tuple) and isinstance(node.value, ast.Tuple):
                    for tt, vv in zip(t.elts, node.value.elts, strict=False):
                        try:
                            consts[tt.id] = ast.literal_eval(vv)
                        except Exception:  # noqa: BLE001
                            pass
    rows = []
    for node in mod.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "CHECKS" for t in node.targets):
            for k, v in zip(node.value.keys, node.value.values, strict=False):
                fn, every = v.elts
                secs = consts.get(every.id, every.id) if isinstance(every, ast.Name) else ast.literal_eval(every)
                rows.append((k.value, fn.id, {3600: "hourly", 86400: "daily"}.get(secs, f"{secs}s")))
    src_doc = ast.get_docstring(mod) or ""
    return rows, src_doc


def collect_ui_proxy(ui: Path):
    p = ui / "apps/app/src/app/api/agent/[...path]/route.ts"
    if not p.exists():
        return [], []
    t = p.read_text()
    get = re.search(r"GET_ALLOWED = new Set\(\[([^\]]*)\]", t)
    post = re.search(r"POST_ALLOWED = new Set\(\[([^\]]*)\]", t)
    q = lambda m: re.findall(r'"([^"]+)"', m.group(1)) if m else []  # noqa: E731
    return q(get), q(post)


OBS_ROUTE_DESC = {
    "parts == ['health']": ("GET", "/health", "no auth", "liveness: {ok, mode}"),
    "parts == ['status'] and method == 'GET'": ("GET", "/status", "Bearer", "container + systemd service states"),
    "len(parts) == 2 and parts[0] == 'logs' and (method == 'GET')": ("GET", "/logs/{name}?lines=&grep=", "Bearer",
                                                                       "tail docker/journal/ossec.log for an allowlisted name"),
    "len(parts) == 2 and parts[0] == 'restart' and (method == 'POST')": ("POST", "/restart/{name}", "Bearer",
                                                                          "restart an allowlisted container/service"),
    "MODE == 'wazuh' and parts == ['wazuh', 'alerts'] and (method == 'GET')": (
        "GET", "/wazuh/alerts?minutes=&min_level=&agent=&text=&limit=", "Bearer (MODE=wazuh)",
        "recent alerts from the local Wazuh indexer, read-only"),
    "method == 'GET' and sub == ''": ("GET", "/config/{kind}", "Bearer (MODE=mon)", "current file content"),
    "method == 'GET' and sub == 'history'": ("GET", "/config/{kind}/history?n=", "Bearer (MODE=mon)", "git log of that file"),
    "method == 'POST' and sub == 'validate'": ("POST", "/config/{kind}/validate", "Bearer (MODE=mon)",
                                               "validate a candidate body (promtool/amtool/loki/promtail)"),
    "method == 'PUT' and sub == ''": ("PUT", "/config/{kind}?message=", "Bearer (MODE=mon)",
                                      "validate, back up, write, apply, verify, git-commit; auto-rollback on failure"),
    "method == 'POST' and sub == 'rollback'": ("POST", "/config/{kind}/rollback", "Bearer (MODE=mon)",
                                               "restore previous committed version and apply"),
    "method == 'POST' and sub == 'reload'": ("POST", "/config/{kind}/reload", "Bearer (MODE=mon)", "re-apply (reload/restart)"),
}


def collect_obs(obs: Path):
    p = obs / "obs_operator.py"
    if not p.exists():
        return [], {}
    mod = parse(p)
    rows = []
    for node in ast.walk(mod):
        if isinstance(node, ast.FunctionDef) and node.name == "_route":
            for n in ast.walk(node):
                if isinstance(n, ast.If):
                    cond = ast.unparse(n.test).replace('"', "'")
                    if any(k in cond for k in ("parts", "sub ==")) and "not in KINDS" not in cond and "len(parts) >= 2" not in cond:
                        rows.append((cond, n.lineno))
    kinds = {}
    for node in mod.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "KINDS" for t in node.targets):
            for k, v in zip(node.value.keys, node.value.values, strict=False):
                path = next((ast.unparse(vv) for kk, vv in zip(v.keys, v.values, strict=False) if kk.value == "path"), "")
                kinds[k.value] = path.replace("f'{STACK}", "/opt/stack").replace("'", "")
    names = {}
    for nm in ("CONTAINERS", "SERVICES_MON", "SERVICES_WAZUH"):
        names[nm] = sorted(set_literal(mod, nm))
    return rows, {"kinds": kinds, **names}


def md_escape(s: str) -> str:
    return s.replace("|", "\\|").replace("\n", " ")


def render(agent: Path, ui: Path, obs: Path) -> str:
    ops = parse(agent / "ops_tools.py")
    destructive = set_literal(ops, "DESTRUCTIVE")
    tools = collect_tools(agent)
    app_src = (agent / "app.py").read_text()
    chat_excluded = {"grafana_silence_create"} | destructive
    guest_names, guest_mlwiki = set(), False
    for node in ast.walk(parse(agent / "app.py")):
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "GUEST_TOOLS" for t in node.targets):
            for el in node.value.elts:
                if isinstance(el, ast.Name):
                    guest_names.add(el.id)
                elif isinstance(el, ast.Starred) and getattr(el.value, "id", "") == "MLWIKI_TOOLS":
                    guest_mlwiki = True
    out = ["# Tool and endpoint catalog", "",
           "_Generated by `deploy/gen_tools_doc.py` from the source (Python `ast`, nothing executed). "
           "Do not edit by hand: re-run the script after code changes._", "",
           "Sources: `agent/`, `ui/`, `obs-operator/`.", "",
           "## How tools are exposed", "",
           "- **`POST /agui`** (the CopilotKit UI): every tool below for signed-in users. Tools marked **approval** raise an "
           "AG-UI interrupt (`ToolBehavior(interrupt_on_call=True)`) and run only after a signed-in user presses Approve. "
           "Guests (anyone not signed in) get only the tools in the Guest column: the knowledge bases and the up/down "
           "check (`GUEST_TOOLS` in `agent/app.py`), no logs, metrics, alerts, configs or user lists. Every decision and "
           "result goes to the audit log (`/panel/audit`).",
           "- **`POST /chat`** (classic page, e2e test): read-only tools only for signed-in users, the Guest column for "
           "guests. It never gets a DESTRUCTIVE tool (that list includes `kb_save` and `grafana_silence_create`).",
           "- `approval_selftest` is registered only when `OA_APPROVAL_SELFTEST=1` (test runs).",
           "- The agent has no shell, no file system tool and no free-form HTTP tool: each tool calls one fixed backend. "
           "That still allows a lot: the config tools write whole Prometheus/Loki/Promtail/Alertmanager files on the "
           "observability hosts (after approval), and the query tools take any PromQL or LogQL.", "",
           f"**{len(tools)} tools**, {len([t for t in tools if t['name'] in destructive])} approval-gated "
           f"(`DESTRUCTIVE` in `agent/ops_tools.py`).", "",
           "| Tool | Mode | /chat | Guest | Backend | API paths | Purpose |", "|---|---|---|---|---|---|---|"]
    for t in sorted(tools, key=lambda x: (x["file"], x["line"])):
        mode = "**approval**" if t["name"] in destructive else ("read" if t["name"] != "grafana_silence_create" else
                                                                 "write (no approval)")
        if t["name"] == "approval_selftest":
            mode = "**approval** (selftest only)"
        chat = "no" if t["name"] in chat_excluded or t["name"] in ("approval_selftest",) else "yes"
        guest = "yes" if t["name"] in guest_names or (guest_mlwiki and t["name"].startswith("mlwiki_")) else "no"
        out.append(f"| `{t['name']}` | {mode} | {chat} | {guest} | {md_escape(t['backend'])} | "
                   f"{md_escape(', '.join(f'`{p}`' for p in t['paths'][:8]))} | {md_escape(t['purpose'][:220])} |")
    out += ["", "### Tool arguments", ""]
    for t in sorted(tools, key=lambda x: (x["file"], x["line"])):
        out.append(f"#### `{t['name']}`  ({t['file']}:{t['line']})")
        out.append("")
        out.append(t["purpose"] or "(no docstring)")
        out.append("")
        if t["args"]:
            out += ["| Arg | Type | Default | Meaning |", "|---|---|---|---|"]
            for n, ty, d, doc in t["args"]:
                out.append(f"| `{n}` | {md_escape(ty)} | {md_escape(d) or 'required'} | {md_escape(doc)} |")
        else:
            out.append("_No arguments._")
        out.append("")

    out += ["## Agent HTTP endpoints (`agent/app.py`)", "",
            "Every POST must have `Content-Type: application/json` (else 415), so a cross-site page cannot send one "
            "without a CORS preflight, which the agent never grants. Requests for a public host name that is not in "
            "`ALLOWED_HOSTS` get 403 (except `/alerts/webhook`, which has its own token).", "",
            "Identity order (`user_of`): bearer token from `AGENT_USERS` -> `Tailscale-User-Login` header (the full "
            "login, mapped through `TAILSCALE_USER_MAP`; unmapped = guest) -> "
            "`LAN_AUTO_USER` for a client address in `LAN_AUTO_NETS` (X-Forwarded-For honoured only from "
            "`TRUSTED_PROXIES`) -> `guest`.", "",
            "| Method | Path | Handler | Params | Auth | Notes |", "|---|---|---|---|---|---|"]
    for m, p, h, params, auth, doc, ln in collect_routes(agent / "app.py"):
        out.append(f"| {m} | `{p}` | `{h}` (app.py:{ln}) | {md_escape(params)} | {md_escape(auth)} | {md_escape(doc)} |")
    get, post = collect_ui_proxy(ui)
    out += ["", "### UI proxy allowlist (`ui/apps/app/src/app/api/agent/[...path]/route.ts`)", "",
            "The browser never talks to the agent directly. The Next.js server forwards `/api/copilotkit` to `POST /agui` "
            "and only these panel paths via `/api/agent/<path>` (identity headers `Tailscale-User-Login` and "
            "`X-Forwarded-For` are forwarded):", "",
            f"- GET: {', '.join(f'`{x}`' for x in get) or '(not found)'}",
            f"- POST: {', '.join(f'`{x}`' for x in post) or '(not found)'}", "",
            "Every POST to `/api/agent/...` and `/api/copilotkit` must be `Content-Type: application/json` from the same "
            "origin (`Sec-Fetch-Site: same-origin` when the browser sends it, and an `Origin` matching `Host` or "
            "`X-Forwarded-Host`); otherwise 415 or 403 (`ui/apps/app/src/lib/same-origin.ts`).", ""]

    out += ["## Slash commands (`POST /panel/slash`, answered without the model; `agent/panels.py`)", "",
            "| Command | What |", "|---|---|"]
    for c, d in collect_slash(agent / "panels.py"):
        out.append(f"| `{c}` | {md_escape(d)} |")
    out.append("| anything else | help text |")
    rows, doc = collect_checks(agent / "checks.py")
    out += ["", "## Scheduled checks (`agent/checks.py`, no model calls)", "",
            "Run inside the agent by an asyncio loop; results in the Alerts panel (`/panel/alerts` -> `checks`), "
            "`/panel/checks`, re-run with `POST /panel/checks/run`. backup/disk/kiwi read JSON snapshots from "
            "`STATUS_DIR` written by an optional site script (shapes in `agent/checks.py`).", "",
            "| Check | Function | Interval |", "|---|---|---|"]
    for k, fn, every in rows:
        out.append(f"| `{k}` | `{fn}` | {every} |")

    obs_rows, obs_meta = collect_obs(obs)
    out += ["", "## obs-operator sidecar endpoints (`obs-operator/obs_operator.py`)", "",
            "stdlib HTTP server, `BIND`:`PORT` (default 127.0.0.1:9111). Every path except `/health` needs "
            "`Authorization: Bearer $OBS_OPERATOR_TOKEN`. `MODE=mon` on the Prometheus/Loki/Grafana host, `MODE=wazuh` "
            "on the Wazuh host.", "",
            "| Method | Path | Auth | What | Code condition |", "|---|---|---|---|---|"]
    for cond, ln in obs_rows:
        m, p, a, w = OBS_ROUTE_DESC.get(cond, ("?", "?", "?", "see code"))
        out.append(f"| {m} | `{p}` | {a} | {w} | `{md_escape(cond)}` (line {ln}) |")
    if obs_meta:
        out += ["", "Config kinds (MODE=mon): " + ", ".join(f"`{k}` -> `{v}`" for k, v in obs_meta["kinds"].items()) + ".",
                f"Restart/log allowlist: containers {obs_meta['CONTAINERS']}; mon services {obs_meta['SERVICES_MON']}; "
                f"wazuh services {obs_meta['SERVICES_WAZUH']}."]

    env = collect_env([agent, ui, obs])
    out += ["", "## Environment variables read by the code", "",
            "Full descriptions and examples: `config/agent/agent.env.example`, `config/agent/ops.env.example`, "
            "`config/ui/ui.env.example`, `config/obs/*.env.example`.", "",
            "| Variable | Read at |", "|---|---|"]
    for k, locs in env.items():
        out.append(f"| `{k}` | {', '.join(locs[:6])}{' …' if len(locs) > 6 else ''} |")
    out.append("")
    _ = app_src
    return "\n".join(out)


def check_env(agent: Path, ui: Path, obs: Path, examples: list[str]) -> int:
    env = collect_env([agent, ui, obs])
    documented = set()
    for ex in examples:
        for line in Path(ex).read_text().splitlines():
            m = re.match(r"^\s*#?\s*([A-Z][A-Z0-9_]*)=", line)
            if m:
                documented.add(m.group(1))
    ignore = set()  # names that are not runtime config
    missing = sorted(k for k in env if k not in documented and k not in ignore)
    for k in missing:
        print(f"MISSING {k}: {', '.join(env[k])}")
    print(f"{len(env)} variables read, {len(missing)} undocumented")
    return 1 if missing else 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--agent", default=str(REPO / "agent"))
    ap.add_argument("--ui", default=str(REPO / "ui"))
    ap.add_argument("--obs", default=str(REPO / "obs-operator"))
    ap.add_argument("--out", default=str(REPO / "docs/TOOLS.md"))
    ap.add_argument("--stdout", action="store_true")
    ap.add_argument("--check-env", nargs="+", metavar="ENV_EXAMPLE")
    a = ap.parse_args()
    agent, ui, obs = Path(a.agent), Path(a.ui), Path(a.obs)
    LABELS.update({str(agent): "agent", str(ui): "ui", str(obs): "obs-operator"})
    if a.check_env:
        sys.exit(check_env(agent, ui, obs, a.check_env))
    text = render(agent, ui, obs)
    if a.stdout:
        print(text)
    else:
        Path(a.out).write_text(text)
        print(f"wrote {a.out} ({len(text.splitlines())} lines)")


if __name__ == "__main__":
    main()
