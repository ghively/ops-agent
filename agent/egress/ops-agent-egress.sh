#!/bin/sh
# Egress allowlists for the agent and UI containers (fixed IPs on the compose network AGENT_NET_SUBNET).
# The agent only talks to the platform's own services on the LAN; the LiteLLM gateway makes the internet calls.
# The UI only talks to the agent (its CopilotKit runtime and /api/agent proxy call the agent server-side; the browser
# never reaches the agent). Everything else from either container is rejected (fast fail, not a silent drop).
# Inbound requests and their replies are untouched (RELATED,ESTABLISHED returns first). Idempotent: rebuilds the
# OA-AGENT-EGRESS / OA-UI-EGRESS chains and their DOCKER-USER jumps. Run by ops-agent-egress.service after
# docker.service (and again by deploy.sh after `compose up`).
#
# Site values come from $EGRESS_ENV_FILE (default /etc/default/ops-agent-egress; deploy.sh installs <site>/egress.env
# there, example: config/site.example/egress.env):
#   AGENT_IP=172.31.0.10              same as compose AGENT_IP
#   AGENT_NET_SUBNET=172.31.0.0/24     same as compose AGENT_NET_SUBNET (the agent may reach its compose peers)
#   EGRESS_ALLOW="10.0.0.10:9090,3100 10.0.0.20:3333"   ip:port[,port...] entries the agent may reach
#   UI_IP=172.31.0.20                  optional, same as compose UI_IP; unset = UI not restricted (its chain removed)
#   EGRESS_ALLOW_UI="172.31.0.10:8080" ip:port[,port...] entries the UI may reach (required when UI_IP is set)
set -eu
EGRESS_ENV_FILE=${EGRESS_ENV_FILE:-/etc/default/ops-agent-egress}
# shellcheck disable=SC1090
[ -r "$EGRESS_ENV_FILE" ] && . "$EGRESS_ENV_FILE"
AGENT=${AGENT_IP:?AGENT_IP not set (see $EGRESS_ENV_FILE)}
NET=${AGENT_NET_SUBNET:?AGENT_NET_SUBNET not set (see $EGRESS_ENV_FILE)}
ALLOW=${EGRESS_ALLOW:?EGRESS_ALLOW not set (see $EGRESS_ENV_FILE)}
UI=${UI_IP:-}
[ -z "$UI" ] || : "${EGRESS_ALLOW_UI:?EGRESS_ALLOW_UI not set but UI_IP is (see $EGRESS_ENV_FILE)}"
# wait for Docker to create DOCKER-USER (it does on start)
for i in $(seq 1 30); do iptables -nL DOCKER-USER >/dev/null 2>&1 && break; sleep 2; done

# remove every DOCKER-USER jump to chain $1, whatever its source
unjump() {
  iptables -S DOCKER-USER | grep -- "-j $1\$" | sed 's/^-A /-D /' | while read -r rule; do
    # shellcheck disable=SC2086
    iptables $rule
  done
}

# chain <name> <source-ip> <allow-entries> [subnet the source may reach freely]
chain() {
  name=$1 src=$2 allow=$3 subnet=${4:-}
  iptables -N "$name" 2>/dev/null || iptables -F "$name"
  iptables -A "$name" -m conntrack --ctstate RELATED,ESTABLISHED -j RETURN
  [ -z "$subnet" ] || iptables -A "$name" -d "$subnet" -j RETURN
  for entry in $allow; do
    ip=${entry%%:*}; ports=${entry#*:}
    iptables -A "$name" -d "$ip" -p tcp -m multiport --dports "$ports" -j RETURN
  done
  iptables -A "$name" -p tcp -j REJECT --reject-with tcp-reset
  iptables -A "$name" -j REJECT --reject-with icmp-port-unreachable
  unjump "$name"
  iptables -I DOCKER-USER 1 -s "$src" -j "$name"
  echo "$name: egress allowlist for $src applied ($(iptables -S "$name" | grep -c RETURN) allow rules)"
}

chain OA-AGENT-EGRESS "$AGENT" "$ALLOW" "$NET"
if [ -n "$UI" ]; then
  chain OA-UI-EGRESS "$UI" "$EGRESS_ALLOW_UI"
elif iptables -nL OA-UI-EGRESS >/dev/null 2>&1; then
  unjump OA-UI-EGRESS
  iptables -F OA-UI-EGRESS
  iptables -X OA-UI-EGRESS
  echo "OA-UI-EGRESS removed (UI_IP not set)"
fi
