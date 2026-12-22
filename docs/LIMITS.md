# ops-agent: scope, limits and what has not been tested

Moved out of the README so it can stay short. Nothing here is hidden: this is the full list.

## Publication status

This code ran on one private installation. For publication it was cleaned of every site-specific value, identifiers
were renamed and a few behaviours changed (for example, the snapshot checks are now off when their file is missing).
**This published version has not been deployed end to end.** What has been run against it is the table in the
[README](../README.md#status-what-was-tested).

## Dependency audit

Not part of CI. Run it with `cd ui && pnpm audit --prod`. "Known limits" below lists the security updates that cannot be
taken yet.

## Not tested

Not tested here: any live backend (KiwiFS, LiteLLM, Prometheus, Loki,
Grafana, Wazuh), the obs-operator sidecar with real Docker and systemd (its logic has offline tests), the egress
allowlist with real container traffic, `agent/deploy.sh` against a real host, the UI's identity header rules, and the
end-to-end and live smoke tests (`agent/e2e.sh`, `agent/test_ops_tools.py`), which need a running deployment.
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
  text; a person still has to read the arguments on the card before approving. The card shows a new config file in full,
  not a comparison with the current one.
- **Approved config changes are powerful**: the config tools write whole Prometheus / Loki / Promtail / Alertmanager
  files, and an approved Promtail config could ship any host file into Loki. The query tools accept any PromQL/LogQL.
- **obs-operator runs as root, drives the host's Docker, and speaks plain HTTP** with a bearer token. Keep it on a
  private network or behind TLS.
- **The `tailscale serve` host or reverse proxy is a trust root**: anyone with a shell there can claim any user.
- The classic page stores its token in `localStorage`; conversations and the audit log are plain files on the agent
  host. The audit log keeps the full arguments of each call and shows them to every signed-in user, so a password inside
  a data source's JSON ends up there.
- **Three UI security updates cannot be taken yet**, because the packages that use them ask for an older version:
  zod 4 (CopilotKit needs zod 3), katex 0.18 (streamdown, mermaid and CopilotKit ask for 0.16) and @hono/node-server 2
  (`@copilotkit/runtime` asks for 1.x).
