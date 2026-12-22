"""ops-agent: a Strands Agents knowledge & platform assistant for a small self-hosted setup.

- Model: a LiteLLM gateway (LITELLM_URL), route AGENT_MODEL (default `agent-default`; which model serves it and the
  fallbacks are LiteLLM configuration, see config/litellm/config.yaml).
- Knowledge: KiwiFS (KIWI_URL) with a read-only key. Search = semantic first, then keyword.
- Live state: read-only HTTP health checks (SERVICES_JSON, else every probe on the service map).
- Observability operator (ops_tools.py, see OPS.md): Prometheus, Loki, Grafana, Alertmanager, Wazuh and the
  obs-operator sidecars; MLWiki (MLWIKI_URL, optional) for ML/model questions. The DESTRUCTIVE tools (see
  ops_tools.py) exist only on the AG-UI endpoint for signed-in users, where each one pauses for the user's
  Approve/Decline card (native Strands interrupt). The REST /chat endpoint gets read-only tools only; guests get
  only the knowledge-base tools and service_status (GUEST_TOOLS).
- Per-user conversation memory via Strands FileSessionManager. Identity: token, else Tailscale login, else guest.
- Model-free panel APIs (panels.py): alert inbox, approvals & audit log, service map, spend, live charts,
  slash commands, Alertmanager webhook receiver.
"""
import asyncio, contextlib, contextvars, hashlib, hmac, ipaddress, json, os, re, threading, time, urllib.parse, urllib.request
from pathlib import Path

from ag_ui.core import CustomEvent, EventType, ResumeEntry
from ag_ui_strands import StrandsAgent, StrandsAgentConfig, ToolBehavior, add_strands_fastapi_endpoint
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse

import checks
import panels
from kb_save import make_kb_save
from ops_tools import DESTRUCTIVE, OPS_TOOLS, approval_tool_behaviors, get_mlwiki_tools
from pydantic import BaseModel
from strands import Agent, tool
from strands.models.openai import OpenAIModel
from strands.session.file_session_manager import FileSessionManager

REQUIRED = ("KIWI_URL", "KIWI_KEY", "LITELLM_URL", "LITELLM_KEY")
_missing = [v for v in REQUIRED if not os.environ.get(v)]
if _missing:
    raise SystemExit(f"ops-agent: missing required environment: {', '.join(_missing)} "
                     "(see config/agent/agent.env.example)")
# Values that let a caller in must never be the published template text. Backend keys are not checked: a wrong one
# only makes that backend fail.
_placeholders = [v for v in ("AGENT_USERS", "ALERT_WEBHOOK_TOKEN") if "CHANGE_ME" in os.environ.get(v, "")]
if _placeholders:
    raise SystemExit(f"ops-agent: {', '.join(_placeholders)} still holds a CHANGE_ME placeholder. Set a random token "
                     "or leave it empty (see config/agent/agent.env.example and ops.env.example)")
KB = os.environ["KIWI_URL"].rstrip("/")
KB_KEY = os.environ["KIWI_KEY"]
GATEWAY = os.environ["LITELLM_URL"]
GATEWAY_KEY = os.environ["LITELLM_KEY"]
MODEL = os.environ.get("AGENT_MODEL", "agent-default")
SESSIONS = os.environ.get("SESSION_DIR", "/data/sessions")
USERS = {tok: name for name, tok in (u.split(":", 1) for u in os.environ.get("AGENT_USERS", "").split(",") if ":" in u)}
SERVICES = json.loads(os.environ.get("SERVICES_JSON") or "{}") or panels.probes()
NAME = panels.ASSISTANT_NAME

SYSTEM = f"""You are the {NAME} knowledge and platform assistant for a small homelab shared by its owners.
How to answer:
- For questions about {NAME}, its services, runbooks, lessons, skills, tools or past decisions: call kb_search,
  then kb_read the most relevant page, then answer in 1-4 plain sentences using only what the page says.
  Name the page you used. If the pages do not answer it, say so instead of guessing.
- For questions about YOU, the assistant (how to use you, what you can do, slash commands, the Approve/Decline
  card, panels, Save to KB, sign-in, which model you use, cost, safety, backups, how you were built): call
  kb_search with words from the question plus "Ops Agent" and read any pages about the assistant (for example
  under ops-agent/). Answer from those pages; if there are none, say what you can from these instructions.
- For ML models, model families or what model runs on what hardware: use the mlwiki_ tools (MLWiki), not the KB.
- For "is X up / healthy / running" questions: call service_status (and obs_status for the observability stack).
- For metrics, logs, dashboards and alerts: prom_query (range_minutes>0 draws a chart), loki_query or
  obs_container_logs, grafana_search (never guess dashboard uids), prom_alerts, wazuh_alerts (7+ is notable).
- Anything practical (how to do something, limits, sizes, settings, tools, apps, chat platforms, past fixes)
  may be in the KB's skills and lessons: kb_search first, even if you think you know the answer.
- Answer directly, without tools, only for small talk or definitions everyone knows (e.g. acronyms). When you
  answer without tools, just answer the question: do not mention or cite the knowledge base, its pages or any
  {NAME} service (you have not read or checked them for this answer).
- Never invent tool output, commands, numbers or file paths."""


def _get(url, headers=None, timeout=60):
    return urllib.request.urlopen(urllib.request.Request(url, headers=headers or {}), timeout=timeout)


@tool
def kb_search(query: str) -> str:
    """Search the knowledge base. Returns up to 6 matching page paths with a snippet.

    Args:
        query: 3-6 keywords describing what you are looking for.
    """
    h = {"Authorization": f"Bearer {KB_KEY}"}
    rows, seen = [], set()
    try:
        req = urllib.request.Request(f"{KB}/api/kiwi/search/semantic", json.dumps({"query": query, "topK": 8}).encode(),
                                     {**h, "Content-Type": "application/json"})
        sem = json.load(urllib.request.urlopen(req, timeout=120)).get("results") or []
    except Exception:
        sem = []
    try:
        kw = json.load(_get(f"{KB}/api/kiwi/search?" + urllib.parse.urlencode({"q": query, "limit": 5}), h)).get("results") or []
    except Exception:
        kw = []
    for x in sem + kw:
        p = x.get("path")
        if not p or p in seen:
            continue
        seen.add(p)
        rows.append(f"- {p}: " + re.sub(r"</?mark>|\s+", " ", x.get("snippet") or x.get("text") or "")[:200])
        if len(rows) == 6:
            break
    return "\n".join(rows) or "no results"


@tool
def kb_read(path: str) -> str:
    """Read one knowledge base page by its path (as returned by kb_search).

    Args:
        path: page path, for example "03-Operations/Runbook - Restore.md".
    """
    try:
        txt = _get(f"{KB}/api/kiwi/file?" + urllib.parse.urlencode({"path": path}),
                   {"Authorization": f"Bearer {KB_KEY}"}).read().decode()
    except Exception as e:
        return f"error reading {path}: {e}"
    return re.sub(r"(?s)^---\n.*?\n---\n", "", txt)[:6000]


@tool
def service_status(service: str = "all") -> str:
    """Check whether the platform's services answer their health endpoints right now (read-only).

    Args:
        service: one service name, or "all".
    """
    names = list(SERVICES) if service == "all" else [service]
    out = []
    for n in names:
        url = SERVICES.get(n)
        if not url:
            out.append(f"{n}: unknown service (known: {', '.join(SERVICES)})")
            continue
        t = time.time()
        try:
            code = _get(url, timeout=10).status
            out.append(f"{n}: up (HTTP {code}, {int((time.time()-t)*1000)} ms)")
        except urllib.error.HTTPError as e:
            out.append(f"{n}: answering but HTTP {e.code}")
        except Exception as e:
            out.append(f"{n}: DOWN ({type(e).__name__})")
    return "\n".join(out)


class TrackingOpenAIModel(OpenAIModel):
    """OpenAIModel that notes which model LiteLLM actually served (x-litellm-model-name / -model-group response
    headers) for the header meter. The agent's LiteLLM key is a virtual key that cannot read /spend/logs, so this is
    how the UI still shows the serving model. A fresh httpx client per request (Strands builds a fresh AsyncOpenAI per
    request and closes it), so no client crosses event loops."""

    def _resolve_client_args(self):
        import httpx

        async def capture(response):
            h = response.headers
            if h.get("x-litellm-model-name"):
                panels.note_model(h.get("x-litellm-model-name"), h.get("x-litellm-model-group"), h.get("x-litellm-key-spend"))

        return {**super()._resolve_client_args(),
                "http_client": httpx.AsyncClient(event_hooks={"response": [capture]},
                                                 timeout=httpx.Timeout(600, connect=10))}


model = TrackingOpenAIModel(client_args={"api_key": GATEWAY_KEY, "base_url": GATEWAY}, model_id=MODEL,
                            params={"temperature": 0, "max_tokens": int(os.environ.get("AGENT_MAX_TOKENS", "2000")),
                                    # optional extra request params, JSON (e.g. {"extra_body": {"reasoning": {...}}})
                                    **json.loads(os.environ.get("AGENT_MODEL_PARAMS_JSON") or "{}")})
locks: dict[str, threading.Lock] = {}
app = FastAPI(title=f"{NAME} agent")


@app.middleware("http")
async def refuse_other_sites(request: Request, call_next):
    """Every POST must say Content-Type: application/json. A web page on another site can send a "simple" cross-site
    POST (text/plain, form data or no Content-Type) without asking first; a JSON one needs a CORS preflight, which
    this app never grants. So a page a signed-in person happens to visit cannot drive the API with their identity
    (LAN auto sign-in, for example). The host name must also be one this app answers to (see host_allowed)."""
    from fastapi.responses import JSONResponse
    names = [request.headers.get("host") or ""]
    names += [n for n in (request.headers.get("x-forwarded-host") or "").split(",") if n.strip()]
    # The webhook has its own token, and Alertmanager may post to any name the owner gave this host.
    if request.url.path != "/alerts/webhook" and not all(map(host_allowed, names)):
        return JSONResponse({"detail": "this host name is not in ALLOWED_HOSTS"}, status_code=403)
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        ctype = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            return JSONResponse({"detail": "Content-Type must be application/json"}, status_code=415)
    return await call_next(request)
panels.init_db()
checks.init_db()


@app.on_event("startup")
async def start_checks():
    # Scheduled read-only checks into the alert inbox (checks.py): no model calls.
    app.state.checks_task = asyncio.create_task(checks.scheduler())

# Read-only tools for signed-in users on the REST /chat endpoint (it has no approval UI): no DESTRUCTIVE tool.
READ_ONLY_OPS = [t for t in OPS_TOOLS if t.tool_name not in DESTRUCTIVE]
MLWIKI_TOOLS = get_mlwiki_tools()
CHAT_TOOLS = [kb_search, kb_read, service_status, *READ_ONLY_OPS, *MLWIKI_TOOLS]
# Guests (anyone not signed in) get only the knowledge bases and the up/down check the home page already shows to
# everyone: no logs, metrics, Wazuh alerts, configs or user lists, which can hold secrets and internal details.
GUEST_TOOLS = [kb_search, kb_read, service_status, *MLWIKI_TOOLS]

def _csv(name: str) -> list[str]:
    return [x.strip() for x in os.environ.get(name, "").split(",") if x.strip()]


# Host names this app answers to. A page on another site can point its own domain at this address (DNS rebinding) and
# would then count as "same origin", so a name from public DNS must be listed in ALLOWED_HOSTS ("ops.example.com", or
# ".example.com" for every name below it). Always accepted: IP addresses, names without a dot (localhost, container
# names, MagicDNS short names) and suffixes that no outsider can register or point elsewhere.
# ui/apps/app/src/lib/allowed-host.ts is the same rule for the UI.
ALLOWED_HOSTS = tuple(h.lower() for h in _csv("ALLOWED_HOSTS"))
LOCAL_SUFFIXES = (".localhost", ".local", ".localdomain", ".lan", ".home", ".home.arpa", ".internal", ".ts.net",
                  ".test", ".example", ".invalid")


def host_allowed(host: str) -> bool:
    name = re.sub(r":\d+$", "", host.strip().lower()).rstrip(".")
    if re.fullmatch(r"[a-z0-9_-]+", name) or _ip(name) is not None or name.endswith(LOCAL_SUFFIXES):
        return True
    return bool(name) and any(name == h or (h.startswith(".") and name.endswith(h)) for h in ALLOWED_HOSTS)


# Identity (no login screen). All of it is site configuration; every default is "off" (guest), never a site value.
# TAILSCALE_USER_MAP: full Tailscale login -> user name ("alice@example.com=alice,bob@example.org=bob"). The whole
# login is matched, so alice@x and alice@y are different people. Unmapped logins are guests. See
# config/agent/agent.env.example.
TS_USERS = {k.strip().lower(): v.strip() for k, _, v in (p.partition("=") for p in _csv("TAILSCALE_USER_MAP")) if k and v}
# LAN auto sign-in: a request with no token and no honoured Tailscale header whose real client address is in
# LAN_AUTO_NETS is LAN_AUTO_USER. Real client = walk X-Forwarded-For from the right, but only across hops that are
# TRUSTED_PROXIES: the UI container (it forwards the browser's address) and the host running `tailscale serve`
# (it sets X-Forwarded-For to the tailnet client's 100.x address). Tailnet clients without a Tailscale header
# (tagged/shared devices) stay "guest". Empty LAN_AUTO_USER or LAN_AUTO_NETS = no LAN auto sign-in.
TRUSTED_PROXIES = set(_csv("TRUSTED_PROXIES"))
LAN_NETS = [ipaddress.ip_network(n) for n in _csv("LAN_AUTO_NETS")]
LAN_USER = os.environ.get("LAN_AUTO_USER", "").strip()
# Tailscale's address ranges: the RFC 6598 shared address space 100.64/10 (0x64400000/10) and its IPv6 prefix.
TAILNET_NETS = [ipaddress.ip_network((0x64400000, 10)), ipaddress.ip_network("fd7a:115c:a1e0::/48")]
# Tailscale-User-Login is honoured only when the TCP peer is in TS_HEADER_PEERS: the host that runs `tailscale serve`
# (it strips any client-sent copy and sets its own) and the UI container (which forwards it only when its own peer
# was that host, see TAILSCALE_SERVE_HOSTS in the UI). From any other peer the header is ignored, so it cannot be
# forged. Empty = the header is never honoured.
TS_HEADER_PEERS = set(_csv("TS_HEADER_PEERS"))


def _ip(text: str):
    try:
        ip = ipaddress.ip_address(text.strip().strip("[]"))
        return ip.ipv4_mapped or ip if ip.version == 6 else ip
    except ValueError:
        return None


def client_ip(request: Request):
    """The real client address: the TCP peer, or, while the peer is a trusted proxy, the next X-Forwarded-For hop."""
    hops = [h for h in (request.headers.get("x-forwarded-for") or "").split(",") if h.strip()]
    ip = _ip(request.client.host if request.client else "")
    while ip is not None and str(ip) in TRUSTED_PROXIES and hops:
        ip = _ip(hops.pop())
    return ip


def token_user(request: Request) -> str | None:
    """The user whose AGENT_USERS token this request carries, else None."""
    tok = (request.headers.get("authorization") or "").removeprefix("Bearer ").strip()
    return next((name for known, name in USERS.items() if tok and hmac.compare_digest(tok.encode(), known.encode())), None)


def user_of(request: Request) -> str:
    """No login. Identity: 1) a valid bearer token (AGENT_USERS), 2) the Tailscale-User-Login header that
    `tailscale serve` adds, mapped through TAILSCALE_USER_MAP (unmapped = guest), only from a TS_HEADER_PEERS peer,
    3) LAN_AUTO_USER
    for a client address in LAN_AUTO_NETS, 4) 'guest' (incl. tailnet clients without a Tailscale header)."""
    if name := token_user(request):
        return name
    peer = _ip(request.client.host if request.client else "")
    login = (request.headers.get("tailscale-user-login") or "").strip().lower()
    if login and peer is not None and str(peer) in TS_HEADER_PEERS:
        return TS_USERS.get(login, "guest")  # only mapped logins are users
    ip = client_ip(request)
    if ip is None or any(ip in n for n in TAILNET_NETS):
        return "guest"
    return LAN_USER if LAN_USER and any(ip in n for n in LAN_NETS) else "guest"


class Ask(BaseModel):
    message: str


# ---- AG-UI endpoint for the UI (CopilotKit front end, see ui/) -------------------------
# POST /agui speaks AG-UI via the official ag-ui-strands adapter: streamed text, live tool steps, per-thread
# Strands agents. Each user gets their own StrandsAgent (a thread id can never cross users); each thread
# persists in the sessions volume as session_ui-<user>.<thread>.
#
# Approval: every DESTRUCTIVE tool has ToolBehavior(interrupt_on_call=True), so ag-ui-strands raises a native
# Strands interrupt before it runs and ends the run with RUN_FINISHED outcome=interrupt. The tool runs only if
# the next run resumes that interrupt with {"approved": true}; anything else cancels it ("User denied").
# CopilotKit's useInterrupt (the front end's approval card) speaks the older convention: a CUSTOM event named
# "on_interrupt" before the run ends, answered by forwardedProps.command.resume. PerUserAgents bridges the two
# and writes every decision and its result to the audit log. Guests get no tool that needs approval (tools_for).
UI_SYSTEM = SYSTEM + """
- Tools that change things (config set/rollback, reloads, restarts, deletes, user admin) stop for the user's
  Approve/Decline card automatically. Call them directly with the exact arguments; never ask for approval in
  text. Read the current config before any *_set and send the complete file. If a tool result says the user
  denied it, say plainly that nothing was changed. Silences (grafana_silence_create) need approval too.
- When the user asks to save, keep or remember an answer, lesson or runbook, call kb_save with the text unchanged
  (it goes to the agent's own `runs` space as a draft, after the user approves). Report the saved path.
- prom_query range charts are drawn from the tool result automatically: do not repeat the chart JSON.""" + (f"""
- Link Grafana dashboards as [title]({panels.GRAFANA_PUBLIC}/d/<uid>).""" if panels.GRAFANA_PUBLIC else "") + """
- This chat renders Markdown. When a picture explains better than text (how services connect, a flow, a
  sequence), add a ```mermaid diagram or a small ```svg sketch; use tables for comparisons. Never invent data.
- Mermaid must parse: `flowchart LR`, short ids, plain labels like A[KiwiFS] or B[LiteLLM gateway];
  no quotes, parentheses, slashes, colons or line breaks inside labels; edge text as A -->|HTTPS| B."""
_ui_user: contextvars.ContextVar[str] = contextvars.ContextVar("oa_ui_user", default="guest")
SELFTEST = os.environ.get("OA_APPROVAL_SELFTEST") == "1"   # approval-card test runs only; off in production


@tool
def approval_selftest(note: str = "") -> str:
    """Harmless test of the approval card (needs approval): changes nothing, only answers 'approved ok'.

    Args:
        note: any short text.
    """
    return "approved ok"


async def agui_identity(request: Request) -> None:
    # Runs as a FastAPI dependency in the request task, before the stream starts.
    _ui_user.set(user_of(request))


def _safe_id(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "", text or "")[:80] or "default"


def _session_id(user: str, thread: str) -> str:
    # The dot never appears in either part, so user "ann" + thread "b-1" and user "ann-b" + thread "1" stay apart. A user
    # name that _safe_id had to change gets a hash, so "a b" and "ab" stay apart too.
    name = _safe_id(user)
    if name != user:
        name += "." + hashlib.sha256(user.encode()).hexdigest()[:12]
    return f"ui-{name}.{_safe_id(thread)}"


def _resume_entries(input_data, user: str):
    """The only way an interrupt is answered. Reads either forwardedProps.command.resume (CopilotKit useInterrupt) or
    a native AG-UI RunAgentInput.resume, checks each interrupt against the pending table (same user, same thread),
    writes the decision to the audit log, and returns the ResumeEntry list that replaces whatever the client sent.
    A resume entry that is not audited here is dropped, so no approval can reach a tool without an audit row."""
    command = (input_data.forwarded_props or {}).get("command") if isinstance(input_data.forwarded_props, dict) else None
    if isinstance(command, dict) and "resume" in command:
        answer = command.get("resume")
        approved = isinstance(answer, dict) and answer.get("approved") is True
        event = command.get("interruptEvent") or {}
        answers = [(i.get("id"), approved) for i in (event.get("interrupts") or []) if isinstance(i, dict) and i.get("id")]
    else:
        answers = [(e.interrupt_id, e.status == "resolved" and isinstance(e.payload, dict)
                    and e.payload.get("approved") is True) for e in (input_data.resume or [])]
    entries, watch = [], []
    for interrupt_id, approved in answers:
        pending = panels.take_pending(interrupt_id, user, input_data.thread_id)
        if not pending:
            continue  # unknown, already answered or someone else's interrupt: never answered from here
        expired = time.time() - pending["ts"] > panels.PENDING_MAX_AGE
        ok = approved and user != "guest" and not expired
        decision = ("approved" if ok else "declined" if not approved else
                    "declined (guests cannot approve)" if user == "guest" else "declined (the card was too old)")
        panels.audit_add(user, pending["thread"], pending["tool"], pending["args"], decision,
                         tool_call_id=pending["tool_call_id"], interrupt_id=interrupt_id)
        watch.append(pending["tool_call_id"])
        entries.append(ResumeEntry(interrupt_id=interrupt_id, status="resolved", payload={"approved": ok}))
    return entries, watch


def tools_for(user: str):
    """(tools, tool_behaviors) for a user's AG-UI agent. Guests get GUEST_TOOLS and nothing to approve: an
    approval card they cannot answer would be useless, and a prompt-injected tool call must have no tool to reach."""
    if user == "guest":
        return list(GUEST_TOOLS), {}
    tools = [kb_search, kb_read, service_status, make_kb_save(user), *OPS_TOOLS, *MLWIKI_TOOLS] + (
        [approval_selftest] if SELFTEST else [])
    behaviors = approval_tool_behaviors(
        extra={"approval_selftest": ToolBehavior(interrupt_on_call=True)} if SELFTEST else None)
    return tools, behaviors


class PerUserAgents:
    """Routes each AG-UI run to the caller's own StrandsAgent and bridges approvals (see above)."""

    def __init__(self) -> None:
        self._by_user: dict[str, StrandsAgent] = {}

    def _for(self, user: str) -> StrandsAgent:
        if user not in self._by_user:
            tools, behaviors = tools_for(user)
            template = Agent(model=model, system_prompt=UI_SYSTEM, tools=tools, callback_handler=None)
            config = StrandsAgentConfig(
                session_manager_provider=lambda inp, u=user: FileSessionManager(
                    session_id=_session_id(u, inp.thread_id), storage_dir=SESSIONS),
                tool_behaviors=behaviors)
            self._by_user[user] = StrandsAgent(template, name="oa", description=f"{NAME} knowledge and platform agent",
                                               config=config)
        return self._by_user[user]

    def run(self, input_data, **kwargs):
        user = _ui_user.get()  # read in the request context, before the stream task starts
        entries, watch = _resume_entries(input_data, user)
        # Always replace the client's resume: only entries that _resume_entries checked and audited reach the agent.
        input_data = input_data.model_copy(update={"resume": entries or None})
        return self._stream(user, input_data, set(watch), kwargs)

    async def _stream(self, user, input_data, watch, kwargs):
        async for event in self._for(user).run(input_data, **kwargs):
            kind = getattr(event, "type", None)
            if kind == EventType.TOOL_CALL_RESULT and event.tool_call_id in watch:
                text = event.content if isinstance(event.content, str) else json.dumps(event.content)
                try:  # ag-ui-strands JSON-encodes a tool's string result
                    text = json.loads(text) if text.startswith('"') else text
                except ValueError:
                    pass
                panels.audit_result(event.tool_call_id, str(text))
            outcome = getattr(event, "outcome", None) if kind == EventType.RUN_FINISHED else None
            if outcome is not None and getattr(outcome, "type", None) == "interrupt":
                items = []
                for it in outcome.interrupts:
                    meta = it.metadata or {}
                    panels.record_pending(it.id, user, input_data.thread_id, meta.get("tool_name"), meta.get("tool_input"),
                                          it.tool_call_id)
                    items.append({"id": it.id, "toolCallId": it.tool_call_id, "tool": meta.get("tool_name"),
                                  "args": meta.get("tool_input") or {}, "message": it.message})
                yield CustomEvent(type=EventType.CUSTOM, name="on_interrupt",
                                  value={"interrupts": items, "user": user, "canApprove": user != "guest"})
            yield event


add_strands_fastapi_endpoint(app, PerUserAgents(), "/agui", auth=agui_identity)


@app.get("/whoami")
def whoami(request: Request):
    ip = client_ip(request)
    return {"user": user_of(request), "client": str(ip) if ip else None, "token": token_user(request) is not None}


@app.get("/health")
def health():
    return {"ok": True, "model": MODEL}


@app.get("/")
def page():
    return FileResponse(Path(__file__).with_name("index.html"))


@app.get("/status")
def status():
    # Open to guests on purpose: the empty-chat home shows service up/down tiles to everyone.
    rows = []
    for line in service_status("all").splitlines():
        name, _, rest = line.partition(": ")
        rows.append({"name": name, "up": rest.startswith("up"), "detail": rest})
    return {"services": rows}


# ---- panels (model-free) ---------------------------------------------------------------------------
def signed_in(request: Request) -> str:
    """Dependency: the caller's user name; 403 for guests. The UI forwards the same identity headers it uses for
    /agui, so anyone who can approve changes can also read the panels."""
    user = user_of(request)
    if user == "guest":
        raise HTTPException(403, "needs a signed-in user (token, Tailscale or LAN identity)")
    return user


@app.get("/panel/alerts", dependencies=[Depends(signed_in)])
def panel_alerts():
    return {**panels.alerts(), "checks": checks.listing()}


@app.get("/panel/checks", dependencies=[Depends(signed_in)])
def panel_checks():
    return {"checks": checks.listing()}


@app.post("/panel/checks/run", dependencies=[Depends(signed_in)])
def panel_checks_run():
    checks.run()
    return {"checks": checks.listing()}


class Silence(BaseModel):
    alertmanager: str
    matchers: dict[str, str]
    minutes: int = 60
    comment: str = ""


@app.post("/panel/silence")
def panel_silence(body: Silence, user: str = Depends(signed_in)):
    """Retired: the panel's Silence button no longer posts a silence. It asks the assistant, which calls
    grafana_silence_create and stops at the approval card (panels.silence_prompt). Nothing is sent to a backend."""
    raise HTTPException(410, "the Silence button now goes through the approval card: ask the assistant to silence "
                             "the alert and approve it on the card")


@app.get("/panel/audit", dependencies=[Depends(signed_in)])
def panel_audit():
    return {"entries": panels.audit_list()}


@app.get("/panel/map", dependencies=[Depends(signed_in)])
def panel_map():
    return panels.service_map()


@app.get("/panel/spend", dependencies=[Depends(signed_in)])
def panel_spend():
    return {**panels.spend(GATEWAY, GATEWAY_KEY), "route": MODEL}


@app.get("/panel/chart", dependencies=[Depends(signed_in)])
def panel_chart(query: str, minutes: int = 60, step: int = 0):
    return panels.chart(query, minutes, step)


@app.post("/panel/slash", dependencies=[Depends(signed_in)])
def panel_slash(body: Ask):
    return {"markdown": panels.slash(body.message, service_status)}


@app.post("/alerts/webhook")
async def alerts_webhook(request: Request):
    if not panels.webhook_authorized(request.headers.get("authorization")):
        raise HTTPException(401, "bad token")
    return {"ok": True, "stored": panels.webhook_store(await request.json())}


# ---- REST chat (classic page, e2e test): read-only tools only -----------------------------------
def chat_tools_for(user: str):
    return list(GUEST_TOOLS) if user == "guest" else CHAT_TOOLS


@app.get("/history")
def history(request: Request):
    user = user_of(request)
    if user == "guest":
        return {"user": user, "messages": []}  # guests have no stored conversation (see /chat)
    with locks.setdefault(user, threading.Lock()):
        agent = Agent(model=model, system_prompt=SYSTEM, tools=CHAT_TOOLS,
                      session_manager=FileSessionManager(session_id=user, storage_dir=SESSIONS),
                      callback_handler=None)
        out = []
        for m in agent.messages:
            text = "".join(c.get("text", "") for c in m["content"]).strip()
            if text:
                out.append({"role": m["role"], "text": text})
    return {"user": user, "messages": out[-60:]}


@app.post("/chat")
def chat(body: Ask, request: Request):
    user = user_of(request)
    # Guests all resolve to "guest", so a shared session would let one guest read another's conversation.
    # Each guest request gets a throwaway in-memory conversation instead.
    with locks.setdefault(user, threading.Lock()) if user != "guest" else contextlib.nullcontext():
        session = (FileSessionManager(session_id=user, storage_dir=SESSIONS) if user != "guest" else None)
        agent = Agent(model=model, system_prompt=SYSTEM, tools=chat_tools_for(user), session_manager=session,
                      callback_handler=None)
        t = time.time()
        result = agent(body.message)
        # From this run's metrics: counting new messages breaks once the sliding window trims history.
        tools = [name for name, tm in result.metrics.tool_metrics.items() for _ in range(tm.call_count)]
    return {"user": user, "answer": str(result).strip(), "tools": tools, "seconds": round(time.time() - t, 1)}
