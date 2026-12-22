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

## Status: what was tested

This code runs on a private homelab installation against real Prometheus and Alertmanager. The published copy has
every site-specific value removed. Checks run against it:

| Check | Result |
|---|---|
| `ruff check --select F,E9,B .` | clean |
| `pytest` (offline: fake model, no backends, no network) | 135 passed: approval list, guest limits, the approve/decline round trip through `/agui` (CopilotKit and native AG-UI resumes), audit rows, panels refusing guests, the panel Silence button going through the approval card, JSON-only POSTs, host names, Tailscale login mapping, start-up with placeholder tokens, whole-file edits, snapshot checks, the obs-operator sidecar (validation, reload, rollback, log filter) and the generated egress rules |
| UI `eslint`, `tsc --noEmit`, `vitest run` | 0 problems, clean, 35 passed (including the full arguments on the approval card and the same-origin and host-name checks on the UI's routes) |
| UI production build (`next build`) | builds |
| `docker compose config` for `deploy/compose/` (all profiles), `agent/`, `config/kiwifs/`, `config/litellm/`, `obs-operator/stack/` | all parse |
| `sh -n` on every shell script | OK |
| `deploy/gen_tools_doc.py --check-env` (every variable the code reads is documented) | 0 undocumented |

The same checks run in CI (`.github/workflows/ci.yml`), except the compose and shell checks and the UI build. Dependabot
(`.github/dependabot.yml`) opens pull requests for security updates only.

Both images (agent and UI) were also built and started once with a scripted stand-in model and a recording fake
backend, to check the Silence button: the click raised the approval card with nothing sent, a decline sent nothing,
an approval sent one exact-match silence, and `POST /panel/silence` answered 410.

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
```

To run KiwiFS and LiteLLM on the same host as well, first create the KiwiFS directories and `kiwi.env` (`deploy/DEPLOY.md`
step 1, up to "Start"), then fill in `litellm.env` and start both profiles. The agent's `KIWI_KEY` and `LITELLM_KEY` come
from steps 1 and 2 of the same guide.

```sh
cp ../../config/litellm/.env.example litellm.env      # fill in; POSTGRES_PASSWORD also goes in .env
chmod 600 litellm.env
# in agent.env: KIWI_URL=http://kiwifs:3333 and LITELLM_URL=http://litellm:4000/v1
docker compose --profile kb --profile llm up -d --build
docker exec kiwifs-ollama ollama pull nomic-embed-text
docker exec litellm-ollama ollama pull qwen3:8b       # only for the local fallback route
```

Every port is published on `127.0.0.1` only, so open `http://127.0.0.1:8090` on that host, or put `tailscale serve` or
a reverse proxy in front (`deploy/exposure/`). To reach it from other machines directly, set `UI_BIND` (and
`AGENT_BIND` for the agent's port) in `.env` to a private address; anyone who can reach those ports can use the app as
a guest. A public DNS name also has to be listed in `ALLOWED_HOSTS` in `.env`. The UI has no login: it signs you in
only through Tailscale identity (`tailscale serve`, with each full login listed in `TAILSCALE_USER_MAP`) or LAN auto
sign-in; otherwise you are `guest` (knowledge-base tools and service status only, no panels, cannot approve). Bearer
tokens from `AGENT_USERS` (none by default) work on the agent's own port (`:8080`: the classic chat page and the API),
not in the UI. The full guide, including how to create every credential, is `deploy/DEPLOY.md`. The KiwiFS image in
the compose files is a community build from Docker Hub, pinned by digest.

## Security model

The model is treated as untrusted. What it can do is limited by its tools and credentials, not by its prompt:
narrow typed tools (no shell, no file-system tool, no free-form HTTP), an approval card in front of every
state-changing tool, a knowledge-base write key that only reaches a separate drafts space, a budgeted LiteLLM virtual
key, and locked-down containers (non-root, no capabilities, read-only root) with an optional egress allowlist.
Details: `docs/ARCHITECTURE-and-SANDBOXING.md`.

Deployment notes, known limits and what has not been tested: [docs/LIMITS.md](docs/LIMITS.md). Read it before you install.

## Licence

MIT, see `LICENSE`. `ui/` is derived from CopilotKit's Open Intelligent UI (MIT); its upstream notice is kept in
`ui/LICENSE`. See `NOTICE`.
