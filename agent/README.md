# ops-agent: the agent

Knowledge, platform and observability assistant built on the open-source **Strands Agents SDK** (Apache-2.0),
served with FastAPI. Front end: `../ui`. Ops tools: see `OPS.md`.

## Configuration

Nothing site-specific is in the code: every address, user map and link comes from the environment
(`config/agent/agent.env.example`, `ops.env.example`), the service map file (`config/agent/services.yaml.example`) and
the compose variables. Required: `KIWI_URL`, `KIWI_KEY`, `LITELLM_URL`, `LITELLM_KEY` (the agent exits with a clear
message without them); everything else is off when unset. It also refuses to start while `AGENT_USERS` or
`ALERT_WEBHOOK_TOKEN` still holds a `CHANGE_ME` placeholder; the obs-operator sidecar does the same for its token.

| Container | Port | What |
|---|---|---|
| `ops-agent-ui` | 8090 → 3000 | the CopilotKit UI: chat + Alerts / Services / Approvals panels |
| `ops-agent` | 8080 | a small classic chat page (`index.html`) + the agent API |

## Identity
No login screen (`app.user_of`), in this order (all variables in agent.env; every default is off = guest):
1. a valid bearer token (`AGENT_USERS`);
2. the `Tailscale-User-Login` header that `tailscale serve` adds, **only** when the TCP peer is in `TS_HEADER_PEERS`
   (the serve host and the UI container); from any other peer the header is ignored. The full login is looked up in
   `TAILSCALE_USER_MAP` (`alice@example.com=alice`); an unmapped login is a guest;
3. **LAN auto sign-in**: no token, no header and a real client address in `LAN_AUTO_NETS` → `LAN_AUTO_USER`;
4. otherwise `guest` (also tailnet clients without a Tailscale header). Guests get only `kb_search`, `kb_read`,
   `service_status` and the MLWiki tools (`GUEST_TOOLS`: no logs, metrics, Wazuh alerts, configs or user lists), no
   panels except `/status`. Their `/chat` requests are not stored; a guest chat in the UI is stored under its own random
   thread id, like any other.

Real client address: the TCP peer, or, while the peer is a trusted proxy (`TRUSTED_PROXIES`: the UI container and the
host running `tailscale serve` / a reverse proxy), the next `X-Forwarded-For` hop from the right. The UI runs
`apps/app/ops-server.cjs` (wraps Next's standalone `server.js`), which stamps every request with its real TCP peer
(`X-Oa-Peer`, client copies overwritten). The UI forwards `Tailscale-User-Login` and the incoming `X-Forwarded-For`
only when that peer is a serve host (`TAILSCALE_SERVE_HOSTS` on the UI container; empty = never), and always appends
the peer. `GET /whoami` returns `{user, client, token}` (`token`: a valid bearer token was sent). The header and proxy rules have no automated tests; check them with
`/whoami` from each kind of client after you set them up.

## Model, knowledge, tools
- Model: a LiteLLM gateway route (`AGENT_MODEL`, default `agent-default`; see `config/litellm/config.yaml` for the
  example routes and fallbacks). `AGENT_MODEL_PARAMS_JSON` adds request parameters, e.g. to turn reasoning off.
- Knowledge: KiwiFS with a read-scoped key. Search = semantic first, then keyword.
- Tools: `kb_search`, `kb_read`, `service_status`, `kb_save` (UI only, approval-gated, see below), all `OPS_TOOLS`
  (Prometheus, Loki, Grafana, Alertmanager, Wazuh, obs-operator sidecars) and the optional MLWiki tools.
- **Save to KB**: `kb_save(title, body, kind=lesson|runbook|note)` (`kb_save.py`) writes a draft page to the KiwiFS
  **`runs` space** at `agent/<kind>s/<date>-<slug>.md`. Its key `KIWI_RUNS_KEY` has write scope on that space only,
  so the curated KB cannot be written. The UI puts a **Save to KB** button on every answer; it asks the agent to save
  that answer, which goes through the approval card.
- **Approval**: the DESTRUCTIVE tools (`ops_tools.DESTRUCTIVE`: 16 ops tools, including `grafana_silence_create`, plus
  `kb_save`) exist only on `POST /agui`, and only for signed-in users. Each has `ToolBehavior(interrupt_on_call=True)`:
  ag-ui-strands pauses the run before the tool runs; the agent forwards that as CopilotKit's `on_interrupt` event (the
  Approve/Decline card); the next run resumes with `{approved: true|false}`. Decline = the tool is cancelled. Only the
  user who got the card can answer it, once; an approval on a card older than 24 hours counts as a decline. Every
  decision and its result go to the audit log.
- `POST /chat` (classic page, e2e) has **read-only tools only**, and guests get only `GUEST_TOOLS` there too. Each
  guest request to it starts fresh. The page has a Sign in button for a token from `AGENT_USERS`.
- Every approval is audited: `_resume_entries` builds the resume for both CopilotKit's `forwardedProps.command.resume`
  and a native AG-UI `resume`, checks each interrupt against the pending table (same user and thread) and writes the
  audit row; any resume entry it did not check is dropped.
- Every POST needs `Content-Type: application/json` (415 otherwise), so a page on another site cannot drive the API
  with a visitor's identity without a CORS preflight, which the agent never grants. Requests for a public host name that
  is not in `ALLOWED_HOSTS` get 403 (details: `deploy/exposure/README.md`).
- **Scheduled checks** (`checks.py`, asyncio loop in the agent, no model calls): optional backup / disk / KiwiFS
  coverage / off-box snapshots read from `STATUS_DIR` (hourly; you supply the files, shapes in `checks.py`) and TLS
  expiry of `TLS_ENDPOINTS` (daily). Results are deduped OK/WARN/FAIL items in sqlite, shown in the Alerts panel and
  in `/alerts` + `/backup`.
- Memory: Strands FileSessionManager in the `sessions` volume.

## Endpoints
`/` classic page · `/health` · `/whoami` · `/status` · `/history` · `POST /chat` · `POST /agui` (AG-UI SSE) ·
model-free panel APIs (`panels.py`, signed-in users only): `/panel/alerts`, `POST /panel/silence` (retired, answers 410: the inbox's
Silence button now sends the assistant an exact-match request, and `grafana_silence_create` stops at the approval card), `/panel/audit`, `/panel/map`, `/panel/spend`, `/panel/chart?query=&minutes=`,
`POST /panel/slash`, `/panel/checks`, `POST /panel/checks/run` · `POST /alerts/webhook` (Alertmanager receiver, bearer
`ALERT_WEBHOOK_TOKEN`). Full list: `docs/TOOLS.md`.

- Audit log + webhook alerts: sqlite `/data/sessions/audit.db` (sessions volume).
- Model key: use a LiteLLM **virtual key** limited to the agent's routes with a budget, never the master key. The
  header meter shows "agent spend" from `/key/info` and the serving model from LiteLLM's `x-litellm-model-name`
  response header (`TrackingOpenAIModel`).

## Secrets
`agent.env` (KB read key, LiteLLM virtual key, users) and `ops.env` (observability tokens, `ALERT_WEBHOOK_TOKEN`,
`KIWI_RUNS_KEY`) live in `AGENT_ENV_DIR` on the agent host, mode 600, loaded via compose `env_file`. Never in git.

## Container lockdown and egress
- Both containers (see `docker-compose.yml`): `cap_drop: [ALL]`, `no-new-privileges`, `read_only: true` root with
  tmpfs for scratch, non-root (agent uid 1000, ui uid 1001), `pids_limit: 256`, `mem_limit` 1 GiB / 768 MiB,
  healthchecks, fixed IPs on the compose network.
- Optional egress allowlist: `egress/ops-agent-egress.sh` (systemd `ops-agent-egress.service`, run after docker and by
  deploy.sh) puts an `OA-AGENT-EGRESS` chain in `DOCKER-USER` for the agent's IP: established traffic and the compose
  subnet, then only TCP to the listed ip:ports; everything else is rejected. An `OA-AGENT-HOST` chain in `INPUT` does the
  same for the Docker host itself, so a service on that host (obs-operator, for example) must be listed too. With `UI_IP`
  + `EGRESS_ALLOW_UI` the matching `OA-UI-*` chains limit the UI to the agent's API (the CopilotKit runtime and
  `/api/agent` call the agent server-side). All rules are loaded at once: a bad entry makes the script fail and leaves the
  old rules in place, which on a first run means no allowlist. `tests/test_egress.py` checks the generated rules, not
  real container traffic.

## Deploy and test
- Single host: `deploy/compose/` (see `deploy/DEPLOY.md`).
- `agent/deploy.sh config/<site>` (from a workstation, repo root): builds the UI image, ships agent + UI + site config
  (`compose.env` → `app/.env`, `services.yaml`, `egress.env` → `/etc/default/ops-agent-egress`) to the agent host and
  runs `docker compose up -d`. Never touches agent.env / ops.env. Start from `config/site.example/`.
  `agent/deploy.sh config/<site> selftest` registers the harmless `approval_selftest` tool (approval-card test runs
  only; never leave it on).
- `tests/` (`pytest` from the repo root, run in CI): offline, fake model, no network. The approval list (every tool
  that writes needs approval), guest limits, the approval bridge through `/agui` (decline → cancelled, approve → runs,
  audit rows, native AG-UI resumes audited too), panels refusing guests, the panel Silence button's limits, JSON-only
  POSTs, host names, Tailscale login mapping, start-up checks, the sidecar's logic and the generated egress rules.
- `e2e.sh`: a few questions through `/chat` against a running deployment (edit them for your KB).
- `test_ops_tools.py`: live smoke test of every ops tool against a running deployment (see its header; it makes real,
  reverted changes).
