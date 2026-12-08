# config/: templates for every service ops-agent talks to

Secrets are `${VAR}` / `os.environ/VAR` references or `CHANGE_ME` placeholders, and addresses are placeholders
(`10.0.0.x` for your LAN, `172.31.0.x` for the compose network, `*.example.lan` for names). Copy each `*.example`
to its real name, fill it in and `chmod 600` anything that holds a secret. Nothing here holds a real credential.

| Path | Typical location | Service |
|---|---|---|
| `agent/agent.env.example` | `<AGENT_ENV_DIR>/agent.env` | agent core: KiwiFS, LiteLLM, users, identity, service map, links, presentation |
| `agent/services.yaml.example` | `<AGENT_ENV_DIR>/services.yaml` | service map: nodes, health probes, layout, edges |
| `agent/ops.env.example` | `<AGENT_ENV_DIR>/ops.env` | observability endpoints + tokens |
| `ui/ui.env.example` | compose env of the `ui` service | Next.js UI |
| `site.example/` | copy to `config/<site>/` | values for `agent/deploy.sh`: how to reach the host, compose variables, egress allowlist |
| `litellm/config.yaml` | the LiteLLM host | routes agent-default / agent-strong / ops-reasoning + fallbacks |
| `litellm/docker-compose.yml`, `litellm/.env.example` | the LiteLLM host | LiteLLM + Postgres + Redis + Ollama |
| `kiwifs/config.toml` | `<knowledge root>/.kiwi/config.toml` | KiwiFS: vector search, spaces, per-space keys, schema enforcement |
| `kiwifs/kiwi.env.example` | `${KIWI_DATA}/secrets/kiwi.env` | KiwiFS keys referenced by config.toml |
| `kiwifs/docker-compose.yml`, `kiwifs/.env.example`, `kiwifs/gitconfig.example` | the KiwiFS host | KiwiFS + nomic-embed-text Ollama (+ optional events sidecar) |
| `kiwifs/kiwi/` | `<knowledge root>/.kiwi/` | schemas, views, workflows, SCHEMA.md |
| `kiwifs/events/kiwi-events.py` | next to the KiwiFS compose file | optional webhook/SSE event recorder |
| `obs/` | `/opt/stack/` and `/etc/` on the observability hosts | Alertmanager webhook receiver, Loki + Promtail config, unit files, obs-operator env for both modes |
| `mlwiki/README.md` | | optional MLWiki MCP server |

The observability compose file, baseline rules, a baseline Alertmanager config, the obs-operator unit and its
bootstrap script live in `obs-operator/stack/`. `config/obs/` adds the webhook receiver, `loki-config.yml`,
`promtail-config.yml`, the node-exporter/promtail units and env examples for both sidecar modes.

Order and commands: `deploy/DEPLOY.md`.
