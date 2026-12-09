#!/bin/sh
# Expose ops-agent on the tailnet with `tailscale serve` (run as root on the host that runs tailscaled;
# on Proxmox that is the hypervisor, proxying to the CT's LAN address). Tailnet only (no funnel).
# `tailscale serve` adds Tailscale-User-Login / -Name / -Profile-Pic headers for tailnet users; the UI forwards
# Tailscale-User-Login to the agent, which maps it to a user (TAILSCALE_USER_MAP in agent.env).
# The compose files publish the UI and agent on 127.0.0.1 by default: on this same host use AGENT_HOST=127.0.0.1
# (the containers then see this host as the compose network gateway, e.g. 172.31.0.1); from another host set
# UI_BIND / AGENT_BIND in the compose .env to the agent host's private address.
# Then set this host's address (as the containers see it) in:
#   compose .env TAILSCALE_SERVE_HOSTS  (the UI forwards identity headers only from it)
#   agent.env    TS_HEADER_PEERS        (with the UI container IP: the agent honours the header only from them)
#   agent.env    TRUSTED_PROXIES        (X-Forwarded-For carries the client's 100.x address)
#   AGENT_HOST=10.0.0.25 GRAFANA_HOST=10.0.0.10 sh tailscale-serve.sh
set -eu
AGENT_HOST=${AGENT_HOST:?LAN address of the agent/UI host}
GRAFANA_HOST=${GRAFANA_HOST:-}
UI_PORT=${UI_PORT:-8090}
AGENT_PORT=${AGENT_PORT:-8080}
tailscale serve --bg --http 8080 "http://$AGENT_HOST:$UI_PORT"       # CopilotKit UI      -> http://<tailnet name of this host>:8080
tailscale serve --bg --http 8081 "http://$AGENT_HOST:$AGENT_PORT"    # classic chat page  -> :8081
if [ -n "$GRAFANA_HOST" ]; then
  tailscale serve --bg --http 3001 "http://$GRAFANA_HOST:3000"       # Grafana links      -> :3001 (GRAFANA_PUBLIC_URL)
fi
tailscale serve status
# Optional HTTPS: `tailscale serve --bg --https 443 http://$AGENT_HOST:$UI_PORT` (needs MagicDNS + HTTPS certs enabled).
