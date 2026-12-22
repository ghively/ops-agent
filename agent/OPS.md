# Observability operator tools (`ops_tools.py`)

`ops_tools.py` gives the agent Strands `@tool`s for Prometheus, Loki, Alertmanager, Grafana, Wazuh and two
small sidecars (obs-operator, see `../obs-operator/`), plus three MLWiki lookup tools. Every backend is optional:
a backend whose URL is not set makes its tools return `error: ... not configured`.

## Pieces

| Piece | Where | What |
|---|---|---|
| `ops_tools.py` | this directory (copied into the agent image) | the tools; `OPS_TOOLS`, `DESTRUCTIVE`, `get_mlwiki_tools()`, `approval_tool_behaviors()`, `ApprovalHook` |
| obs-operator (mon) | the monitoring host, systemd `obs-operator`, code `/opt/obs-operator/obs_operator.py`, env `/etc/obs-operator.env` (600) | config get/validate/set/rollback/history, reloads, restarts, logs, status |
| obs-operator (wazuh) | the Wazuh host, same layout, `MODE=wazuh` | Wazuh alerts from the local indexer (read-only indexer user), service logs/restarts |

The sidecar is a stdlib-Python systemd service instead of a Docker container: it has to run `systemctl`
for promtail / node-exporter / Wazuh services (host systemd units), use the host `docker` CLI and `git`;
a container would need the Docker socket plus host PID/systemd access. It binds to one address and needs a bearer
token on everything except `GET /health`. See "Known security limits" in `docs/ARCHITECTURE-and-SANDBOXING.md` (it runs
as root and speaks plain HTTP).

## Credentials (names only)

All of these live in `ops.env` next to `agent.env` (mode 600; template `config/agent/ops.env.example`).

| Variable | What |
|---|---|
| `PROM_URL`, `LOKI_URL`, `ALERTMANAGER_URL`, `GRAFANA_URL`, `OBS_OPERATOR_URL`, `WAZUH_OPERATOR_URL`, `WAZUH_API_URL`, `MLWIKI_URL` | endpoints (not secret) |
| `OBS_OPERATOR_TOKEN` | bearer for the monitoring-host sidecar |
| `WAZUH_OPERATOR_TOKEN` | bearer for the Wazuh-host sidecar |
| `GRAFANA_TOKEN` | token of a Grafana service account for the agent (org role Admin) |
| `GRAFANA_ADMIN_USER`, `GRAFANA_ADMIN_PASSWORD` | optional Grafana server-admin user, used only for `/api/admin/*` user management, which service accounts cannot do |
| `WAZUH_API_USER`, `WAZUH_API_PASSWORD` | a Wazuh API user for the agent |
| `WAZUH_API_CERT_B64` | the Wazuh API's self-signed server certificate, pinned for TLS verification |
| `KIWI_RUNS_KEY` | KiwiFS key with write scope on the `runs` space only (used by `kb_save`) |

Prometheus, Loki and Alertmanager are assumed to have no auth and to be reachable only on a private network.

## Tools

Read-only (no approval):

| Tool | Does |
|---|---|
| `prom_query(query, range_minutes=0, step_seconds=0)` | instant values; with `range_minutes>0` returns a fenced chart block `{"chart":{"type":"line","title":…,"series":[{"name":…,"points":[[unix_s,value],…]}]}}` (≤8 series, ~60 pts) + 1-line last/min/max/avg summary. Fence tag = env `CHART_FENCE` (default `json`). |
| `prom_targets`, `prom_alerts`, `prom_rules`, `prom_config_get` | scrape health, firing/pending alerts, rule groups, prometheus.yml |
| `loki_query(logql, minutes=60, limit=30)`, `loki_labels(label="")` | newest-first log lines (or metric-query totals); label names/values |
| `grafana_search`, `grafana_dashboard_get(uid, full_json=False)`, `grafana_datasources_list`, `grafana_alert_rules_list`, `grafana_silences_list(alertmanager)`, `grafana_users_list` | Grafana reads; `alertmanager` = `grafana` or `prometheus` |
| `wazuh_agents`, `wazuh_alerts(minutes, min_level, agent, text, limit)`, `wazuh_rules`, `wazuh_decoders`, `wazuh_manager_status`, `wazuh_config_get(section, field)` | Wazuh reads (alerts come from the indexer via the Wazuh-host sidecar) |
| `obs_status`, `obs_container_logs(name, lines, grep)`, `obs_config_get(kind, history=False)` | container/service state on both hosts, log tails, config files + git history |
| `mlwiki_find_models`, `mlwiki_related_models`, `mlwiki_find_categories` | an optional MLWiki MCP server over stateless JSON-RPC, output flattened to one line per entry |

Destructive: in `DESTRUCTIVE`, each needs approval (these 16 plus `kb_save`, which lives in `kb_save.py`):
`prom_config_set`, `prom_reload`, `obs_config_set`, `obs_config_rollback`, `obs_container_restart`,
`grafana_dashboard_upsert`, `grafana_dashboard_delete`, `grafana_datasource_upsert`, `grafana_datasource_delete`,
`grafana_alert_rule_upsert`, `grafana_alert_rule_delete`, `grafana_silence_create`, `grafana_silence_expire`,
`grafana_user_admin`, `wazuh_restart_agent`, `wazuh_manager_restart`. `agent/tests/test_approval_list.py` fails if a
tool that writes to a backend is missing from this set. Guests get none of the ops tools, only the knowledge-base
tools and `service_status` (`GUEST_TOOLS` in `app.py`).

The config tools and `grafana_dashboard_upsert` replace whole files, so the matching read tools return the whole file. Above
60,000 characters they return a cut copy, and the agent refuses to replace that file or dashboard. The model must also be
able to write the file back in one answer: raise `AGENT_MAX_TOKENS` for larger ones.

`grafana_user_admin` `create_user` sets a random password that nobody sees. A Grafana server admin then sets the user's
first password in Grafana.

Config kinds for `obs_config_*`: `prometheus`, `rules` (`/opt/stack/rules/ops.yml`), `alertmanager`, `loki`, `promtail`.

Not built: `grafana_panel_image` (needs Grafana's image-renderer plugin); Wazuh active response (it can block IPs or
kill processes on agents, left out on purpose); Grafana contact points and notification policies are read-only.

## Approval wiring (app.py)

ag-ui-strands has the approval card built in: a server tool with `ToolBehavior(interrupt_on_call=True)` raises a
native Strands interrupt named `ag_ui:tool_call:<tool>` before it runs; only the response `{"approved": true}` lets
it run, anything else cancels the tool with "User denied approval".

```python
from ops_tools import OPS_TOOLS, get_mlwiki_tools, approval_tool_behaviors
agent = Agent(..., tools=[kb_search, kb_read, service_status, *OPS_TOOLS, *get_mlwiki_tools()])
config = StrandsAgentConfig(..., tool_behaviors=approval_tool_behaviors())  # merge any existing behaviors via extra={...}
```

Without AG-UI (CLI/tests) use `Agent(..., hooks=[ApprovalHook()])` instead: same interrupt name and response
contract. Use one or the other, never both (it would ask twice). `tests/test_approval_list.py` (offline, fake model)
checks every gated tool: the call stops with interrupt `ag_ui:tool_call:<tool>`, and resuming with
`{"approved": false}` returns "User declined '<tool>'." without any backend request. Calling the Python functions
directly bypasses approval, so only the agent should hold them.

`get_mlwiki_tools(prefer_mcp=True)` returns a Strands `MCPClient` (streamable HTTP) that the Agent manages itself; the
default returns three compact wrappers. Their names collide (`mlwiki_*`), so use only one form.

## Sidecar endpoints (mon mode; wazuh mode has `/health`, `/status`, `/logs/{name}`, `/restart/{name}`, `/wazuh/alerts`)

| Method + path | Does |
|---|---|
| `GET /health` | no auth |
| `GET /status` | docker containers + systemd services |
| `GET /config/{kind}` · `GET /config/{kind}/history?n=10` | file content · git log for that file |
| `POST /config/{kind}/validate` (body = YAML) | promtool / amtool / `loki -verify-config` / `promtail -check-syntax`, in throwaway containers |
| `PUT /config/{kind}?message=` (body = full YAML) | validate → backup to `/opt/stack/backups/` → write in place (same inode, so single-file bind mounts see it) → reload/restart → verify → `git commit`; on failure restore old content + re-apply (`auto_rollback`) |
| `POST /config/{kind}/rollback` | re-apply the previous git version of that file through the same pipeline; a second rollback goes one version further back |
| `POST /config/{kind}/reload` | Prometheus/Alertmanager `/-/reload` (at `OBS_BIND`; the answer to the reload request decides: 200 = live, anything else = failed); Loki = container restart + `/ready`; promtail = systemctl restart + `/ready` |
| `POST /restart/{name}` | allowlist: prometheus, loki, grafana, alertmanager (docker); promtail, node-exporter, obs-operator (systemd) |
| `GET /logs/{name}?lines=&grep=` | docker logs / journalctl; `grep` is a case-insensitive regex, stopped after 2 s |

Changes, reloads and restarts run one at a time, so overlapping requests wait for each other.

`obs-operator/stack/deploy.sh` is a one-off bootstrap that turns an existing `/opt/stack` compose directory into a
git repo, adds Alertmanager and a rules directory, and installs the sidecar. Read it before running it: it assumes
that layout.

## Rollback

- One config file: agent `obs_config_rollback(kind)` (approval) or
  `curl -X POST -H "Authorization: Bearer $OBS_OPERATOR_TOKEN" http://<mon-host>:9111/config/<kind>/rollback`.
  By hand on the monitoring host: `cd /opt/stack && git log -- <file>`, `git show <hash>:<file> > /tmp/x && cat /tmp/x > <file>` (in place), then reload.
- Remove the sidecars: `systemctl disable --now obs-operator` on each host, then delete the Grafana service account,
  the Wazuh API user and `ops.env`.

## Live smoke test (needs a running deployment)

```sh
# on the agent host, with ops_tools.py, test_ops_tools.py and requirements.txt copied to /tmp/opstest:
docker run --rm --env-file "$AGENT_ENV_DIR/ops.env" -v /tmp/opstest:/t -w /t python:3.12-slim \
  sh -c "pip -q install -r requirements.txt && python test_ops_tools.py"
```
Each run makes two real commits on `rules` (marker + rollback) and restarts promtail; everything else it creates is
deleted again. It is not part of CI.
