#!/bin/sh
# Egress allowlists for the agent and UI containers (fixed IPs on the compose network AGENT_NET_SUBNET).
# The agent only talks to the platform's own services on the LAN; the LiteLLM gateway makes the internet calls.
# The UI only talks to the agent (its CopilotKit runtime and /api/agent proxy call the agent server-side; the browser
# never reaches the agent). Everything else from either container is rejected (fast fail, not a silent drop).
# Inbound requests and their replies are untouched (RELATED,ESTABLISHED returns first). Two chains per container:
# OA-*-EGRESS (jump in DOCKER-USER) for traffic that leaves the Docker host and OA-*-HOST (jump in INPUT) for the Docker
# host itself, its bridge gateway address included. A service on this host that the container needs must be listed too.
# Idempotent. All rules are loaded in one iptables-restore transaction: if any entry is wrong, the rules that were there
# stay as they were and the script fails. On a first run that means no allowlist, so check that the unit is active. Run
# by ops-agent-egress.service after docker.service (and again by deploy.sh after `compose up`).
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

# check_entries <variable-name> <allow-entries>: ip:port[,port...]
check_entries() {
  for entry in $2; do
    case "$entry" in
      ?*:*[!0-9,:]*|?*:|:*) ;;
      ?*:?*) continue ;;
    esac
    echo "ops-agent-egress: $1 entry '$entry' is not ip:port[,port...]; rules left unchanged" >&2
    exit 1
  done
}
check_entries EGRESS_ALLOW "$ALLOW"
[ -z "$UI" ] || check_entries EGRESS_ALLOW_UI "$EGRESS_ALLOW_UI"

# wait for Docker to create DOCKER-USER (it does on start)
for i in $(seq 1 30); do iptables -nL DOCKER-USER >/dev/null 2>&1 && break; sleep 2; done

# The functions below print iptables-restore lines; nothing changes until all of them are loaded together.

# delete every jump from chain $1 to chain $2, whatever its source
unjump() {
  iptables -S "$1" | grep -- "-j $2\$" | sed 's/^-A /-D /' || true
}

# chain <name> <parent-chain> <source-ip> <allow-entries> [subnet the source may reach freely]
chain() {
  echo ":$1 - [0:0]"  # creates the chain, or empties it
  echo "-A $1 -m conntrack --ctstate RELATED,ESTABLISHED -j RETURN"
  [ -z "${5:-}" ] || echo "-A $1 -d $5 -j RETURN"
  for entry in $4; do
    echo "-A $1 -d ${entry%%:*} -p tcp -m multiport --dports ${entry#*:} -j RETURN"
  done
  echo "-A $1 -p tcp -j REJECT --reject-with tcp-reset"
  echo "-A $1 -j REJECT --reject-with icmp-port-unreachable"
  unjump "$2" "$1"
  echo "-I $2 1 -s $3 -j $1"
}

# remove <name> <parent-chain>
remove() {
  iptables -nL "$1" >/dev/null 2>&1 || return 0
  unjump "$2" "$1"
  echo "-F $1"
  echo "-X $1"
}

RULES=$(
  echo "*filter"
  chain OA-AGENT-EGRESS DOCKER-USER "$AGENT" "$ALLOW" "$NET"
  chain OA-AGENT-HOST INPUT "$AGENT" "$ALLOW"
  if [ -n "$UI" ]; then
    chain OA-UI-EGRESS DOCKER-USER "$UI" "$EGRESS_ALLOW_UI"
    chain OA-UI-HOST INPUT "$UI" "$EGRESS_ALLOW_UI"
  else
    remove OA-UI-EGRESS DOCKER-USER
    remove OA-UI-HOST INPUT
  fi
  echo "COMMIT"
)
printf '%s\n' "$RULES" | iptables-restore --noflush
echo "egress allowlist applied for the agent ($AGENT)${UI:+ and the UI ($UI)}"
