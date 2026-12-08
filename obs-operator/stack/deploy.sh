#!/bin/sh
# One-off bootstrap of the monitoring stack repo. Stage /tmp/stack-new with obs-operator/stack/* plus the site's
# prometheus.yml (template config/obs/prometheus.yml.example).
set -e
TS=$(date +%Y%m%dT%H%M%S)
S=/opt/stack; N=/tmp/stack-new
cp -a $S /root/stack-backup-$TS
cp -a /etc/promtail/config.yml /root/stack-backup-$TS/promtail-config.yml.orig
cd $S
if [ ! -d .git ]; then
  git init -q -b main
  cp $N/gitignore .gitignore
  cp /etc/promtail/config.yml promtail-config.yml
  git add -A && git -c user.name=obs-operator -c user.email=obs-operator@mon-host commit -qm "baseline: stack as found $TS (promtail config copied in)"
fi
# promtail config now lives in the repo; /etc path is a symlink
if [ ! -L /etc/promtail/config.yml ]; then
  mv /etc/promtail/config.yml /etc/promtail/config.yml.orig-$TS
  ln -s $S/promtail-config.yml /etc/promtail/config.yml
fi
mkdir -p rules alertmanager backups .staging
cp $N/rules/ops.yml rules/ops.yml
cp $N/alertmanager/alertmanager.yml alertmanager/alertmanager.yml
cp $N/prometheus.yml prometheus.yml.new && cp $N/docker-compose.yml docker-compose.yml.new
chmod 644 rules/ops.yml alertmanager/alertmanager.yml
# validate before touching live files
docker pull -q prom/alertmanager:v0.28.1 >/dev/null
docker run --rm --network none --entrypoint promtool -v $S/prometheus.yml.new:/etc/prometheus/prometheus.yml:ro -v $S/rules:/etc/prometheus/rules:ro prom/prometheus:v3.1.0 check config /etc/prometheus/prometheus.yml
docker run --rm --network none --entrypoint amtool -v $S/alertmanager/alertmanager.yml:/c.yml:ro prom/alertmanager:v0.28.1 check-config /c.yml
docker compose -f docker-compose.yml.new config -q
cat prometheus.yml.new > prometheus.yml && rm prometheus.yml.new
mv docker-compose.yml.new docker-compose.yml
docker compose up -d --no-deps prometheus alertmanager
git add -A && git -c user.name=obs-operator -c user.email=obs-operator@mon-host commit -qm "add alertmanager, rules dir, --web.enable-lifecycle; promtail config into repo"
# sidecar
mkdir -p /opt/obs-operator
cp $N/obs_operator.py /opt/obs-operator/obs_operator.py
cp $N/obs-operator.service /etc/systemd/system/obs-operator.service
systemctl restart promtail
systemctl daemon-reload
echo DEPLOYED $TS
