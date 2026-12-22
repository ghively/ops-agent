#!/bin/sh
# Build the UI image on this workstation, ship agent + UI + site config to the agent host and restart its compose
# stack (agent/docker-compose.yml).
#
# Usage: agent/deploy.sh <site-dir> [selftest]
#   <site-dir>  directory with the site's deploy config (start from a copy of config/site.example/):
#     deploy.env     DEPLOY_SSH  command that runs a shell command on the target host as root (e.g. "ssh root@agent-host",
#                                or a wrapper script; relative paths are resolved from the repo root)
#                    DEPLOY_CT   Proxmox CT id of the agent host (files go through pct push/exec); empty = DEPLOY_SSH
#                                already lands on the agent host
#                    DEPLOY_DIR  directory on the agent host holding agent.env, ops.env, services.yaml, status/, app/
#     compose.env    installed as app/.env (compose variables: AGENT_ENV_DIR (= DEPLOY_DIR), AGENT_IP, UI_IP, ...)
#     services.yaml  service map (installed as DEPLOY_DIR/services.yaml; start from config/agent/services.yaml.example)
#     egress.env     optional: egress allowlist values (installed as /etc/default/ops-agent-egress + the unit)
#   selftest    register approval_selftest for a test run; omit in production.
# agent.env / ops.env hold the secrets: create them once on the host (mode 600) from config/agent/*.example;
# this script never touches them.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/.." && pwd)
SITE=${1:?usage: deploy.sh <site-dir> [selftest]   (e.g. config/mysite)}
[ -d "$SITE" ] || SITE="$REPO/$SITE"
SITE=$(cd "$SITE" && pwd)
SELF=0; [ "${2:-}" = selftest ] && SELF=1
for f in deploy.env compose.env services.yaml; do
  [ -f "$SITE/$f" ] || { echo "deploy.sh: $SITE/$f missing" >&2; exit 1; }
done
# shellcheck disable=SC1091
. "$SITE/deploy.env"
set -a; # shellcheck disable=SC1091
. "$SITE/compose.env"; set +a
: "${DEPLOY_SSH:?DEPLOY_SSH not set in deploy.env}" "${DEPLOY_DIR:?DEPLOY_DIR not set in deploy.env}"
DEPLOY_CT=${DEPLOY_CT:-}
[ "${AGENT_ENV_DIR:-}" = "$DEPLOY_DIR" ] || { echo "deploy.sh: compose.env AGENT_ENV_DIR must equal DEPLOY_DIR ($DEPLOY_DIR)" >&2; exit 1; }
case "$DEPLOY_SSH" in /*) ;; *) [ -e "$REPO/${DEPLOY_SSH%% *}" ] && DEPLOY_SSH="$REPO/$DEPLOY_SSH" ;; esac
UI_DIR="$REPO/ui"
# where the agent port is published on the host (compose AGENT_BIND)
case "${AGENT_BIND:-}" in ""|0.0.0.0) HEALTH_HOST=127.0.0.1 ;; *) HEALTH_HOST=$AGENT_BIND ;; esac
UI_IMAGE=${UI_IMAGE:-ops-agent-ui:local}

PAY=$(mktemp -d "${TMPDIR:-/tmp}/oa-deploy.XXXXXX")
trap 'rm -rf "$PAY"' EXIT
echo "building $UI_IMAGE (NEXT_PUBLIC_KIWI_URL=${NEXT_PUBLIC_KIWI_URL:-<unset>})"
(cd "$UI_DIR" && docker build -q --build-arg "NEXT_PUBLIC_KIWI_URL=${NEXT_PUBLIC_KIWI_URL:-}" -t "$UI_IMAGE" . >/dev/null &&
  docker save "$UI_IMAGE" | gzip -1 > "$PAY/ui-image.tar.gz")
(cd "$HERE" && tar czf "$PAY/agent.tgz" app.py panels.py ops_tools.py kb_save.py checks.py requirements.txt \
  docker-compose.yml Dockerfile index.html egress)
(cd "$UI_DIR" && tar czf "$PAY/ui.tgz" --exclude=node_modules --exclude=.next --exclude=.turbo .)
mkdir -p "$PAY/site"
cp "$SITE/compose.env" "$SITE/services.yaml" "$PAY/site/"
[ -f "$SITE/egress.env" ] && cp "$SITE/egress.env" "$PAY/site/"
cat > "$PAY/run.sh" <<RUN
set -e
D='$DEPLOY_DIR'
cd "\$(dirname "\$0")"
mkdir -p "\$D/app" "\$D/status"
tar xzf agent.tgz -C "\$D/app"
install -m 644 site/compose.env "\$D/app/.env"
install -m 644 site/services.yaml "\$D/services.yaml"
if [ -f site/egress.env ]; then
  install -m 644 site/egress.env /etc/default/ops-agent-egress
  install -m 755 "\$D/app/egress/ops-agent-egress.sh" /usr/local/sbin/ops-agent-egress.sh
  install -m 644 "\$D/app/egress/ops-agent-egress.service" /etc/systemd/system/ops-agent-egress.service
  systemctl daemon-reload && systemctl enable -q ops-agent-egress.service
fi
rm -rf "\$D/ui" && mkdir -p "\$D/ui" && tar xzf ui.tgz -C "\$D/ui"
gunzip -c ui-image.tar.gz | docker load -q
cd "\$D/app"
docker compose build -q agent
OA_APPROVAL_SELFTEST=$SELF docker compose up -d --remove-orphans
[ -f /etc/default/ops-agent-egress ] && systemctl restart ops-agent-egress.service
sleep 12
docker ps --format '{{.Names}} {{.Status}}'
curl -fsS "http://${HEALTH_HOST}:${AGENT_PORT:-8080}/health" || { echo "deploy.sh: the agent does not answer /health; see: docker logs ${AGENT_CONTAINER:-ops-agent}" >&2; exit 1; }
echo
RUN
echo "shipping to ${DEPLOY_CT:+CT $DEPLOY_CT via }$DEPLOY_SSH:$DEPLOY_DIR"
# One uncompressed outer tar (the image inside is already gzipped).
if [ -n "$DEPLOY_CT" ]; then
  tar cf - -C "$PAY" . | $DEPLOY_SSH "cat > /tmp/oa-deploy.tar && pct push $DEPLOY_CT /tmp/oa-deploy.tar /tmp/oa-deploy.tar && rm /tmp/oa-deploy.tar && pct exec $DEPLOY_CT -- sh -c 'rm -rf /tmp/oa-deploy && mkdir -p /tmp/oa-deploy && tar xf /tmp/oa-deploy.tar -C /tmp/oa-deploy && rm /tmp/oa-deploy.tar && sh /tmp/oa-deploy/run.sh; rc=\$?; rm -rf /tmp/oa-deploy; exit \$rc'"
else
  tar cf - -C "$PAY" . | $DEPLOY_SSH "rm -rf /tmp/oa-deploy && mkdir -p /tmp/oa-deploy && tar xf - -C /tmp/oa-deploy && sh /tmp/oa-deploy/run.sh; rc=\$?; rm -rf /tmp/oa-deploy; exit \$rc"
fi
