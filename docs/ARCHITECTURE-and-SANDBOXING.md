# Architecture and sandboxing

ops-agent is a knowledge and operations assistant for a small self-hosted setup run by a few trusted people. It
answers questions from a KiwiFS knowledge base, checks live service health, operates the observability stack
(Prometheus, Loki, Grafana, Alertmanager, Wazuh) behind an approval card, and runs scheduled read-only checks.

## Architecture

```mermaid
flowchart LR
  U[Browser] -->|tailscale serve or reverse proxy| UI[UI container<br/>Next.js + CopilotKit]
  UI -->|AG-UI, server-side only| A[Agent container<br/>Strands Agents + FastAPI]
  A -->|read-only key| K[KiwiFS knowledge base]
  A -->|write key, runs space only| R[KiwiFS runs space<br/>draft pages from Save to KB]
  A -->|virtual key with budget| L[LiteLLM gateway]
  L --> C[cloud model route]
  L -.fallback.-> Q[local model on CPU]
  A -->|HTTP health checks| S[services on the service map]
  A -->|bearer token| O[obs-operator sidecars<br/>Prometheus, Loki, Grafana,<br/>Alertmanager, Wazuh]
  A -->|MCP, optional| M[MLWiki]
  HC[optional status script] -->|status JSON, read-only mount| A
  AM[Alertmanager] -->|webhook, bearer token| A
```

| Piece | Value |
|---|---|
| Framework | Strands Agents SDK 1.69 (Apache-2.0) with ag-ui-strands, served by FastAPI |
| API | `GET /` classic chat page, `POST /agui` (AG-UI), `POST /chat` (read-only tools), panel APIs, `POST /alerts/webhook`; full list in `docs/TOOLS.md` |
| Model | a LiteLLM route (`AGENT_MODEL`); the example config uses a cheap cloud model with a stronger cloud fallback and a local CPU model as the last fallback |
| Tools | `kb_search` (semantic endpoint first, then keyword, deduped), `kb_read`, `service_status`, `kb_save`, the observability tools (`agent/OPS.md`) and optional MLWiki tools |
| Memory | per-user conversation history (Strands FileSessionManager) in a Docker volume |
| Identity | 1) bearer token, 2) `Tailscale-User-Login` header, honoured only from the `tailscale serve` host or the UI container, full login mapped through `TAILSCALE_USER_MAP` (unmapped = guest), 3) optional LAN auto sign-in, 4) `guest` (knowledge-base tools and `service_status` only). Details in `deploy/exposure/README.md` |
| Scheduled checks | model-free loop in the agent: optional backup / disk / embedding-coverage / off-box snapshots, TLS expiry; shown in the Alerts panel |

## How the agent is sandboxed

The model is treated as untrusted: what it can do is limited by its credentials, its tool list and its network
position, not by its instructions. The controls below are in the code and the compose files; the "Tested" column says
how far that has been checked in this repository.

| Layer | Control | Tested |
|---|---|---|
| Container | agent (uid 1000) and UI (uid 1001) non-root, `cap_drop: ALL`, `no-new-privileges`, read-only root filesystem + tmpfs, memory and pid limits | compose files only; not checked by CI |
| Egress | optional allowlists in `DOCKER-USER` and `INPUT` (`agent/egress/`): the agent reaches only its compose peers and listed ip:ports, on the Docker host too, the UI only the agent's API | the generated rules (`agent/tests/test_egress.py`); not with real container traffic |
| Knowledge | read key (scope read) for search and read; a separate write key bound to the `runs` space for `kb_save`, so the curated space cannot be written by the agent | depends on KiwiFS key scopes (`config/kiwifs/config.toml`); `deploy/DEPLOY.md` step 1 has the manual checks |
| Model gateway | LiteLLM virtual key limited to the agent's routes with a monthly budget; the master key stays off the agent host | manual checks in `deploy/DEPLOY.md` step 2 |
| Tools | each tool calls one fixed backend; there is no shell tool, no file-system tool and no free-form HTTP tool | by construction; `docs/TOOLS.md` is generated from the code |
| Human approval | 17 tools (config changes, reloads, restarts, deletes, user admin, Wazuh restarts, creating or ending a silence, saving to the KB) raise an AG-UI interrupt and run only after a signed-in user presses Approve; guests get none of them; `/chat` gets none of them; every decision and result is written to an audit log, including approvals sent as a native AG-UI `resume`. The alert panel's Silence button uses the same card (see known limit 10) | offline pytest suite (`agent/tests/`, in CI) |
| Guests | anyone not signed in gets only `kb_search`, `kb_read`, `service_status` and the MLWiki tools: no logs, metrics, Wazuh alerts, configs or user lists, no panels | offline pytest suite |
| Cross-site requests | the agent answers 415 to any POST that is not `application/json`; the UI refuses state-changing requests that are not JSON or not from its own origin, so a web page a signed-in person visits cannot act as them. Both refuse a public host name that is not in `ALLOWED_HOSTS`, so a domain pointed at the UI's address does not count as its own origin | pytest and vitest |
| Published ports | every compose file binds its ports to `127.0.0.1` unless you set `*_BIND` (`OBS_BIND` for the observability stack) to a private address | `docker compose config` only |
| Observability writes | changes go through the obs-operator sidecar: validated (`promtool`, `amtool`, `loki -verify-config`, `promtail -check-syntax`), backed up, git-committed and rolled back automatically if the reload fails | `agent/test_ops_tools.py` against a live stack only; not in CI |
| Rendering | model-written SVG is sanitised with DOMPurify's SVG profile and shown only through an `<img>` data URL; Mermaid renders client-side | UI unit tests (vitest, in CI) |
| Secrets | mode-600 env files on the hosts; nothing secret in the repo | templates use `CHANGE_ME` placeholders |

## Known security limits

These are real and not fixed in this code. Read them before you deploy.

1. **LAN auto sign-in can approve changes.** If you set `LAN_AUTO_NETS` and `LAN_AUTO_USER`, everyone on those
   networks is a full user who can approve config changes, restarts and user admin. It is off by default; only turn
   it on for a network where every device is trusted.
2. **Prompt injection is contained only by the approval card.** The model reads text an attacker may influence: log
   lines (Loki), Wazuh alert text, knowledge-base pages. Every state-changing tool stops for approval and the card
   shows every argument in full, but a person still has to read them before pressing Approve. It shows the new file, not
   a comparison with the current one.
3. **Approved config changes are powerful.** The config tools write whole Prometheus / Loki / Promtail /
   Alertmanager files. An approved Promtail config could ship any file on the monitoring host into Loki, where
   `loki_query` can read it. The sidecar does not restrict `__path__`.
4. **The query tools take arbitrary PromQL and LogQL**, and `/panel/chart` runs any PromQL for a signed-in user.
5. **obs-operator runs as root and speaks plain HTTP.** The systemd unit has no `User=` and no hardening options,
   it drives the host's `docker` CLI (root-equivalent), and the bearer token travels unencrypted. Bind it to a
   private address, firewall it, or put it behind TLS / a VPN.
6. **The `tailscale serve` host (or your reverse proxy) is a trust root.** Anyone with a shell on it can send any
   `Tailscale-User-Login` header and become any user.
7. **The classic page keeps its bearer token in `localStorage`.**
8. **The UI wrapper `ops-server.cjs` patches `http.Server.prototype.emit`** to learn the real TCP peer. It
   depends on Node and Next.js internals, so check it after every upgrade (`GET /whoami` through the UI).
9. **Sessions and the audit log are plain files** in a Docker volume (sqlite + JSON); anyone with access to the agent
   host can read every conversation. The audit log keeps the full arguments of each call and shows them to every
   signed-in user, so a password inside a data source's JSON ends up there.
10. **The alert panel's Silence button uses the approval card, through the model.** The click sends the assistant a
   ready-made request (exact matches on `alertname` / `instance` / `job` only, one hour); the assistant calls
   `grafana_silence_create`, which stops at the card. Nothing in the panel code posts a silence. If the model does
   not call the tool, nothing is silenced.
11. **Prometheus and Alertmanager have no authentication.** Prometheus runs with `--web.enable-lifecycle` (obs-operator
   reloads it through `POST /-/reload`) and Alertmanager's API creates silences. Anyone who can reach ports 9090 or
   9093 can reload Prometheus or silence alerts without any approval. `obs-operator/stack/docker-compose.yml` binds
   them to `127.0.0.1` by default; if you set `OBS_BIND` to a private address so the agent can reach them, firewall
   it to the agent and promtail hosts.
