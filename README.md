# ops-agent

A self-hosted knowledge and operations assistant for a small homelab or team. A **Strands Agents** backend
(FastAPI) answers questions from a **KiwiFS** knowledge base, checks service health, and operates a
**Prometheus / Loki / Grafana / Alertmanager / Wazuh** stack. A **CopilotKit / AG-UI** web front end shows the
answers, live tool steps, charts and diagrams, and an alert / services / approvals side panel.

Every tool the agent can call that changes something (config changes, reloads, restarts, deletes, user admin, alert
silences, saving to the knowledge base) pauses the run and shows an Approve / Decline card; it runs only after a
signed-in person approves. The alert panel's Silence button uses the same card: the click asks the assistant for
the silence, and the card decides. Guests get only the knowledge-base tools (KiwiFS and the optional MLWiki)
and the service up/down check. Every decision is written to an audit log.

## Status: what was and was not tested

This code ran on one private installation. For publication it was cleaned of every site-specific value, identifiers
were renamed and a few behaviours changed (for example, the snapshot checks are now off when their file is missing).
**This published version has not been deployed end to end.** What has been run against it:

| Check | Result |
|---|---|
| `ruff check --select F,E9,B .` | clean |
| `pytest` (offline: fake model, no backends, no network) | 78 passed: approval list, guest limits, the approve/decline round trip through `/agui` (CopilotKit and native AG-UI resumes), audit rows, panels refusing guests, the panel Silence button going through the approval card, JSON-only POSTs, Tailscale login mapping, snapshot checks |
| UI `eslint`, `tsc --noEmit`, `vitest run` | 0 problems, clean, 27 passed (including the same-origin check on the UI's POST routes) |
| UI production build (`next build`) | builds |
| `pnpm audit --prod` | 0 critical, 1 high (see "Known limits") |
| `docker compose config` for `deploy/compose/` (all profiles), `agent/`, `config/kiwifs/`, `config/litellm/`, `obs-operator/stack/` | all parse |
| `sh -n` on every shell script | OK |
| `deploy/gen_tools_doc.py --check-env` (every variable the code reads is documented) | 0 undocumented |

The same checks run in CI (`.github/workflows/ci.yml`), except the compose and shell checks, the UI build and the
audit. Dependabot (`.github/dependabot.yml`) opens weekly update pull requests for the UI, the agent, the Dockerfiles
and the workflow actions.

Both images (agent and UI) were also built and started once with a scripted stand-in model and a recording fake
backend, to check the Silence button: the click raised the approval card with nothing sent, a decline sent nothing,
an approval sent one exact-match silence, and `POST /panel/silence` answered 410.

Not tested here: any live backend (KiwiFS, LiteLLM, Prometheus, Loki,
Grafana, Wazuh), the obs-operator sidecar, the egress allowlist script, `agent/deploy.sh`, the identity header rules,
and the end-to-end and live smoke tests (`agent/e2e.sh`, `agent/test_ops_tools.py`), which need a running deployment.
Expect to fix things on a first install.

## How it fits together

```
browser ──tailscale serve / reverse proxy──▶ ui (Next.js, :8090) ──AG-UI──▶ agent (FastAPI + Strands, :8080)
                                                                               │
          KiwiFS :3333 ◀── read key / runs-space write key ────────────────────┤
          LiteLLM :4000 ◀── virtual key with a budget ─────────────────────────┤──▶ cloud model / local Ollama
          Prometheus, Loki, Alertmanager, Grafana ◀────────────────────────────┤
          obs-operator sidecars (:9111) ── validated, git-versioned config changes, restarts, logs
          Wazuh API (optional), MLWiki MCP server (optional)
          Alertmanager ──webhook──▶ agent /alerts/webhook
```

Only KiwiFS and LiteLLM are required. Every other backend is optional: its tools answer "not configured" when its URL
is unset.

## Layout

| Path | What |
|---|---|
| `agent/` | the agent: `app.py` (AG-UI endpoint, `/chat`, identity, panels routes), `ops_tools.py` (observability + MLWiki tools, the `DESTRUCTIVE` set), `panels.py` (alert inbox, audit log, service map, spend, charts, slash commands), `checks.py` (scheduled read-only checks), `kb_save.py`, `index.html` (a small classic chat page), Dockerfile, compose file, egress script, `tests/` |
| `ui/` | Next.js + CopilotKit front end (pnpm/turbo), derived from CopilotKit's Open Intelligent UI (see `ui/README.md`) |
| `obs-operator/` | stdlib-Python sidecar (systemd) for the observability hosts, plus a compose file, baseline rules and Alertmanager config for the stack |
| `config/` | templates for every dependency and every variable the code reads; `config/site.example/` for `agent/deploy.sh` |
| `deploy/` | `DEPLOY.md` (step-by-step guide), `compose/` (single-host compose), `exposure/` (`tailscale serve`, Caddy), `gen_tools_doc.py` |
| `docs/` | `ARCHITECTURE-and-SANDBOXING.md`, `TOOLS.md` (every tool, endpoint and variable, generated from the code) |

## Quick start (single Docker host)

```sh
cd deploy/compose
cp .env.example .env
cp ../../config/agent/agent.env.example agent.env     # set KIWI_URL, KIWI_KEY, LITELLM_URL, LITELLM_KEY at least
cp ../../config/agent/ops.env.example ops.env         # observability endpoints; leave unused ones empty
cp ../../config/agent/services.yaml.example services.yaml
chmod 600 agent.env ops.env
docker compose up -d --build                          # agent + UI; KiwiFS and LiteLLM elsewhere
# or everything on this host: docker compose --profile kb --profile llm up -d --build
```

Every port is published on `127.0.0.1` only, so open `http://127.0.0.1:8090` on that host, or put `tailscale serve`
or a reverse proxy in front (`deploy/exposure/`). To reach it from other machines directly, set `UI_BIND` (and
`AGENT_BIND` for the agent's port) in `.env` to a private address; anyone who can reach those ports can use the app as
a guest. The UI has no login: it signs you in only through Tailscale identity (`tailscale serve`, with each full login
listed in `TAILSCALE_USER_MAP`) or LAN auto sign-in; otherwise you are `guest` (knowledge-base tools and service
status only, no panels, cannot approve). Bearer tokens from `AGENT_USERS` work on the agent's own port (`:8080`: the
classic chat page and the API), not in the UI. The full guide, including how to create every credential, is `deploy/DEPLOY.md`. The KiwiFS image in the compose files is a community build from Docker Hub, pinned by digest.

## Security model and known limits

The model is treated as untrusted. What it can do is limited by its tools and credentials, not by its prompt:
narrow typed tools (no shell, no file-system tool, no free-form HTTP), an approval card in front of every
state-changing tool, a knowledge-base write key that only reaches a separate drafts space, a budgeted LiteLLM virtual
key, and locked-down containers (non-root, no capabilities, read-only root) with an optional egress allowlist.
Details: `docs/ARCHITECTURE-and-SANDBOXING.md`.

Known limits, not fixed in this code:

- **LAN auto sign-in can approve changes.** It is off by default; if you turn it on, everyone on those networks is a
  full user.
- **The alert panel's Silence button depends on the model to raise the card.** The click sends the assistant a
  ready-made request for an exact-match, one-hour silence; the assistant calls `grafana_silence_create`, which always
  stops at the approval card. If the model answers without calling the tool, nothing is silenced.
- **Prometheus and Alertmanager have no authentication.** Anyone who can reach ports 9090 / 9093 of the observability
  stack can reload Prometheus (`--web.enable-lifecycle`) or create silences, bypassing the approval card entirely.
  `obs-operator/stack/docker-compose.yml` binds them to `127.0.0.1` unless you set `OBS_BIND`; if you do, use a private
  address and firewall it to the agent and promtail hosts.
- **Prompt injection is contained only by the approval card.** Logs, Wazuh alerts and KB pages can carry attacker
  text; a person still has to read the arguments on the card before approving.
- **Approved config changes are powerful**: the config tools write whole Prometheus / Loki / Promtail / Alertmanager
  files, and an approved Promtail config could ship any host file into Loki. The query tools accept any PromQL/LogQL.
- **obs-operator runs as root, drives the host's Docker, and speaks plain HTTP** with a bearer token. Keep it on a
  private network or behind TLS.
- **The `tailscale serve` host or reverse proxy is a trust root**: anyone with a shell there can claim any user.
- The classic page stores its token in `localStorage`; conversations and the audit log are plain files on the agent
  host.
- **One high advisory remains in `pnpm audit --prod`:** zod 3 (memory use when validating oversized constrained
  collections) is fixed only in zod 4, and CopilotKit's AG-UI packages require zod 3.

## Licence

MIT, see `LICENSE`. `ui/` is derived from CopilotKit's Open Intelligent UI (MIT); its upstream notice is kept in
`ui/LICENSE`. See `NOTICE`.
