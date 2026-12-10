# ops-agent: scope, limits and what has not been tested

Moved out of the README so it can stay short. Nothing here is hidden: this is the full list.

## Publication status

This code ran on one private installation. For publication it was cleaned of every site-specific value, identifiers
were renamed and a few behaviours changed (for example, the snapshot checks are now off when their file is missing).
**This published version has not been deployed end to end.** What has been run against it:

## Dependency audit

| `pnpm audit --prod` | 0 critical, 1 high (see "Known limits") |

## Not tested

Not tested here: any live backend (KiwiFS, LiteLLM, Prometheus, Loki,
Grafana, Wazuh), the obs-operator sidecar, the egress allowlist script, `agent/deploy.sh`, the identity header rules,
and the end-to-end and live smoke tests (`agent/e2e.sh`, `agent/test_ops_tools.py`), which need a running deployment.
Expect to fix things on a first install.

## Known limits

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

