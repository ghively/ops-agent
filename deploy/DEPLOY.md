# Deploying ops-agent on a new host (from zero)

This guide builds the whole platform the agent needs, in dependency order, on Linux hosts with Docker. You can
put everything on one host (`deploy/compose/`) or spread it over several VMs/containers. Every credential the agent
uses is created here; nothing secret is stored in this repo.

All addresses below are placeholders (`10.0.0.x`). This guide was written from one working installation; it has not
been re-run from scratch on a clean machine, so expect to adapt a step here and there.

```
browser ──tailscale serve / Caddy──▶ ui (Next.js, :8090) ──AG-UI──▶ agent (FastAPI + Strands, :8080)
                                                                   │
           KiwiFS :3333 ◀── read key / runs key ───────────────────┤
           LiteLLM :4000 ◀── virtual key (agent-default…) ─────────┤──▶ OpenRouter (internet) / local Ollama
           Prometheus :9090, Loki :3100, Alertmanager :9093, Grafana :3000 ◀──┤
           obs-operator :9111 (mon)  ── validated config changes, restarts, logs
           Wazuh API :55000 + obs-operator :9111 (wazuh) ── alerts, rules, agents
           MLWiki MCP :8765 (optional)
           Alertmanager ──webhook (Bearer)──▶ agent /alerts/webhook
```

## 0. Prerequisites

| Need | Version tested | Notes |
|---|---|---|
| Linux + Docker Engine + Compose v2 | Ubuntu 24.04, docker.io 29.1, compose 2.40 | one host is enough (`deploy/compose/`) |
| CPU/RAM | agent 1 GB, UI 768 MB, KiwiFS ~2 GB + embedder, LiteLLM + qwen3:8b ~8 GB, Wazuh 6 GB | the local `ops-reasoning` model and Wazuh are the heavy parts; both optional |
| Python 3 on the obs hosts | 3.12 | obs-operator is stdlib-only |
| git | any | `/opt/stack` on the obs host is a git repo (config history + rollback) |
| OpenRouter account | - | API key for `agent-default` / `agent-strong` (or change the routes to another provider) |
| Tailscale (optional) | - | `tailscale serve` gives identity headers; otherwise Caddy + tokens / LAN auto sign-in |

Checkout:

```sh
git clone https://github.com/<you>/ops-agent.git && cd ops-agent
```

Pick addresses now (DHCP reservations). Each compose file publishes its ports on one address, `127.0.0.1` unless you set
its `*_BIND`. The commands below use these example addresses; use `127.0.0.1` where you keep the default. This guide uses:

| Role | Example |
|---|---|
| obs host (Prometheus/Loki/Grafana/Alertmanager + obs-operator mon) | 10.0.0.10 |
| Wazuh host (+ obs-operator wazuh) | 10.0.0.11 |
| KiwiFS | 10.0.0.20 |
| LiteLLM | 10.0.0.23 |
| agent + UI | 10.0.0.25 |
| host running `tailscale serve` / Caddy | 10.0.0.2 |
| MLWiki (optional) | 10.0.0.30 |

Secret hygiene used throughout: generate secrets on the target host, write them with `umask 077`, never pass them on
a command line that is logged, never paste them into chat or git. `openssl rand -hex 24` is fine for every token.

---

## 1. KiwiFS (knowledge base)

On the KiwiFS host:

```sh
sudo mkdir -p /srv/kiwifs/{compose,joint/.kiwi,runs,secrets} && sudo chmod 700 /srv/kiwifs/secrets
sudo cp config/kiwifs/docker-compose.yml config/kiwifs/.env.example /srv/kiwifs/compose/
sudo cp -r config/kiwifs/events /srv/kiwifs/compose/            # optional events sidecar
sudo mv /srv/kiwifs/compose/.env.example /srv/kiwifs/compose/.env   # KIWI_BIND: this host's private address if the agent runs elsewhere
sudo cp -r config/kiwifs/kiwi/{schemas,views,workflows,SCHEMA.md} /srv/kiwifs/joint/.kiwi/
sudo install -m 600 config/kiwifs/config.toml /srv/kiwifs/joint/.kiwi/config.toml
```

**Credentials: KiwiFS keys.** Create `kiwi.env` with fresh keys (all six; unused ones may stay but must be set):

```sh
sudo sh -c 'umask 077; for v in OA_KIWI_ADMIN OA_KIWI_ALICE_JOINT OA_KIWI_BOB_JOINT OA_KIWI_RUNS OA_KIWI_AGENT OA_KIWI_AGENT_RUNS; do
  printf "%s=kfs_%s\n" $v "$(openssl rand -hex 24)"; done > /srv/kiwifs/secrets/kiwi.env;
  printf "KIWI_WEBHOOK_SECRET=%s\n" "$(openssl rand -hex 24)" >> /srv/kiwifs/secrets/kiwi.env'
```

- `OA_KIWI_AGENT` (scope read, default space) becomes the agent's `KIWI_KEY`.
- `OA_KIWI_AGENT_RUNS` (scope write, space `runs`) becomes the agent's `KIWI_RUNS_KEY`.
- Add or rotate keys later by editing `config.toml` + `kiwi.env` **with the kiwifs container stopped**, then
  `docker compose up -d kiwifs` (an env_file change needs a recreate). Never run `kiwifs token create` on a
  populated install.

Git backup (optional): either delete the `[backup]` section from `config.toml`, or point `remote` at a git
repo and create `secrets/gitconfig` (from `config/kiwifs/gitconfig.example`) and `secrets/git-credentials`
(mode 600, `http://USER:TOKEN@host:3000`). The compose file mounts both files, so create them (empty is fine) even
without backup: `sudo touch /srv/kiwifs/secrets/{gitconfig,git-credentials}`.

The knowledge root must be a git repo: `sudo git -C /srv/kiwifs/joint init -b main` (KiwiFS versions with git).

Start and pull the embedding model:

```sh
cd /srv/kiwifs/compose && sudo docker compose up -d          # add --profile events for the event recorder
sudo docker exec kiwifs-ollama ollama pull nomic-embed-text
```

Verify:

```sh
curl -s -o /dev/null -w '%{http_code}\n' http://10.0.0.20:3333/readyz                                     # 200
set -a; . /srv/kiwifs/secrets/kiwi.env; set +a
curl -s -o /dev/null -w 'read %{http_code}\n'  -H "Authorization: Bearer $OA_KIWI_AGENT" 'http://10.0.0.20:3333/api/kiwi/search?q=test'   # 200
curl -s -o /dev/null -w 'write %{http_code}\n' -X PUT -H "Authorization: Bearer $OA_KIWI_AGENT" -H 'Content-Type: text/markdown' \
  --data-binary x 'http://10.0.0.20:3333/api/kiwi/file?path=_scope-test.md'                               # 401/403 (read key cannot write)
curl -s -o /dev/null -w 'runs %{http_code}\n'  -X PUT -H "Authorization: Bearer $OA_KIWI_AGENT_RUNS" -H 'X-Kiwi-Space: runs' \
  -H 'Content-Type: text/markdown' --data-binary $'---\ntype: note\ntitle: t\nstatus: draft\n---\nx\n' \
  'http://10.0.0.20:3333/api/kiwi/file?path=agent/notes/_scope-test.md'                                   # 200/201
```

Load your knowledge pages into
`/srv/kiwifs/joint` (markdown with frontmatter; `type` must satisfy `.kiwi/schemas` when it names a schema) or via
the API with the admin key. The agent works on an empty KB; it will just say it found nothing.

## 2. LiteLLM (model gateway)

On the LiteLLM host:

```sh
sudo mkdir -p /srv/litellm && sudo cp config/litellm/{config.yaml,docker-compose.yml} /srv/litellm/
sudo install -m 600 config/litellm/.env.example /srv/litellm/.env && sudoedit /srv/litellm/.env
```

Every compose file in this repo publishes its ports on `127.0.0.1` unless told otherwise. When the agent runs on
another host, set `LITELLM_BIND` (here) and `KIWI_BIND` (step 1) to this host's private address, never `0.0.0.0` on a
host with a public interface.

**Credentials.**

- `LITELLM_MASTER_KEY`: `printf 'sk-%s\n' "$(openssl rand -hex 24)"`. Admin only.
- `POSTGRES_PASSWORD`: `openssl rand -hex 24`; use the same value inside `DATABASE_URL`.
- `OPENROUTER_API_KEY`: create at https://openrouter.ai/keys, set a credit limit on it. To avoid typing it into a
  shell history, paste it into `sudoedit` directly.

```sh
cd /srv/litellm && sudo docker compose up -d
sudo docker exec litellm-ollama ollama pull qwen3:8b       # ops-reasoning (local fallback); qwen2.5:3b / qwen2.5vl:3b optional
curl -s http://10.0.0.23:4000/health/liveliness                                                  # "I'm alive!"
```

**Credential: the agent's virtual key + budget** (the agent must not hold the master key):

```sh
set -a; . /srv/litellm/.env; set +a
curl -s -H "Authorization: Bearer $LITELLM_MASTER_KEY" -H 'Content-Type: application/json' \
  -d '{"key_alias":"ops-agent","models":["agent-default","agent-strong","ops-reasoning"],"max_budget":10,"budget_duration":"1mo"}' \
  http://10.0.0.23:4000/key/generate > /root/agent-key.json && chmod 600 /root/agent-key.json
python3 -c 'import json;d=json.load(open("/root/agent-key.json"));print({k:d.get(k) for k in ("key_alias","models","max_budget","budget_duration")})'
# the "key" field of /root/agent-key.json is the agent's LITELLM_KEY; move it into agent.env (step 5), then rm the file
```

Verify with the virtual key (prints HTTP codes only):
`agent-default` -> 200, a route outside its list (e.g. `ops-fast`) -> 401, `GET /key/info` -> 200 with
`key_alias=ops-agent`. Example:

```sh
K=$(python3 -c 'import json;print(json.load(open("/root/agent-key.json"))["key"])')
curl -s -o /dev/null -w 'agent-default %{http_code}\n' -H "Authorization: Bearer $K" -H 'Content-Type: application/json' \
  -d '{"model":"agent-default","messages":[{"role":"user","content":"pong?"}],"max_tokens":20}' http://10.0.0.23:4000/v1/chat/completions
curl -s -o /dev/null -w 'ops-fast %{http_code}\n' -H "Authorization: Bearer $K" -H 'Content-Type: application/json' \
  -d '{"model":"ops-fast","messages":[{"role":"user","content":"x"}]}' http://10.0.0.23:4000/v1/chat/completions
curl -s -o /dev/null -w 'key/info %{http_code}\n' -H "Authorization: Bearer $K" http://10.0.0.23:4000/key/info
```

## 3. Observability stack (Prometheus, Loki, Grafana, Alertmanager)

On the obs host. Compose file, rules and baseline configs are in `obs-operator/stack/`; the webhook receiver,
Loki/Promtail configs and units are in `config/obs/`.

```sh
sudo mkdir -p /opt/stack/{rules,alertmanager,backups,.staging}
cd /opt/stack
sudo cp ~/ops-agent/obs-operator/stack/docker-compose.yml .
sudo cp ~/ops-agent/obs-operator/stack/gitignore .gitignore && echo alertmanager/webhook_token | sudo tee -a .gitignore
sudo cp ~/ops-agent/obs-operator/stack/rules/ops.yml rules/ops.yml      # file name is fixed in obs_operator.py
sudo cp ~/ops-agent/config/obs/prometheus.yml.example prometheus.yml && sudoedit prometheus.yml   # your node targets
sudo cp ~/ops-agent/config/obs/alertmanager.yml alertmanager/alertmanager.yml && sudoedit alertmanager/alertmanager.yml  # AGENT_HOST
sudo cp ~/ops-agent/config/obs/loki-config.yml ~/ops-agent/config/obs/promtail-config.yml .
sudo sh -c 'umask 077; openssl rand -base64 24 > grafana_admin_pw.txt'          # Grafana 'admin' password (compose secret)
echo OBS_BIND=10.0.0.10 | sudo tee .env   # this host's private address: the agent and remote promtails connect to it
sudo sed -i 's|http://localhost:3100|http://10.0.0.10:3100|' promtail-config.yml    # Loki listens on OBS_BIND only
```

The stack's ports bind to `OBS_BIND` (default `127.0.0.1`) and to nothing else, so everything that connects to them, on
this host too, must use that address: the promtail config above and the sidecar's `OBS_BIND` in step 4a.

Prometheus (`--web.enable-lifecycle`) and Alertmanager have no authentication: anyone who reaches 9090 or 9093 can
reload Prometheus or create silences without the agent's approval card. Use a private address and firewall those ports
to the agent host and the promtail hosts.

**Credential: Alertmanager webhook token** (shared with the agent as `ALERT_WEBHOOK_TOKEN`):

```sh
sudo sh -c 'umask 077; openssl rand -hex 20 | tr -d "\n" > /opt/stack/alertmanager/webhook_token'
sudo chown nobody:nogroup /opt/stack/alertmanager/webhook_token && sudo chmod 400 /opt/stack/alertmanager/webhook_token
```

Host services (systemd, not containers): node-exporter 1.9.1 and promtail 3.4.2.

```sh
# node_exporter: download the linux-amd64 tarball from github.com/prometheus/node_exporter/releases, then
sudo install -m 755 node_exporter-1.9.1.linux-amd64/node_exporter /usr/local/bin/node_exporter
sudo useradd -r -s /usr/sbin/nologin nodeusr
sudo cp ~/ops-agent/config/obs/node-exporter.service /etc/systemd/system/
# promtail: download promtail-linux-amd64.zip (v3.4.2) from github.com/grafana/loki/releases
sudo install -m 755 promtail-linux-amd64 /usr/local/bin/promtail
sudo mkdir -p /etc/promtail /var/lib/promtail && sudo ln -sf /opt/stack/promtail-config.yml /etc/promtail/config.yml
sudo cp ~/ops-agent/config/obs/promtail.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now node-exporter promtail
```

Validate, start and put the stack under git (obs-operator commits every later change here):

```sh
cd /opt/stack
sudo docker run --rm --network none --entrypoint promtool -v $PWD/prometheus.yml:/etc/prometheus/prometheus.yml:ro \
  -v $PWD/rules:/etc/prometheus/rules:ro prom/prometheus:v3.1.0 check config /etc/prometheus/prometheus.yml
sudo docker run --rm --network none --entrypoint amtool -v $PWD/alertmanager/alertmanager.yml:/c.yml:ro prom/alertmanager:v0.28.1 check-config /c.yml
sudo docker pull -q grafana/loki:3.4.2                     # obs-operator validates with these exact image tags
sudo docker compose up -d
sudo git init -q -b main && sudo git add -A && sudo git -c user.name=obs-operator -c user.email=obs-operator@obs commit -qm baseline
```

Verify: `curl -s 10.0.0.10:9090/-/ready`, `curl -s 10.0.0.10:3100/ready`, `curl -s 10.0.0.10:9093/-/ready`,
`curl -s 10.0.0.10:3000/api/health` (all 200), and `curl -s '10.0.0.10:9090/api/v1/targets' | grep -c '"health":"up"'`.

Grafana setup (UI as `admin` with the password in `grafana_admin_pw.txt`, or API): add data sources Prometheus
`http://prometheus:9090` and Loki `http://loki:3100`; import dashboard **1860 "Node Exporter Full"** and put its uid in the agent's
`GRAFANA_NODE_DASHBOARD` (empty = no per-node dashboard links).

**Credentials: Grafana service account + server-admin user:**

```sh
A="admin:$(sudo cat /opt/stack/grafana_admin_pw.txt)"; G=http://10.0.0.10:3000
SA=$(curl -s -u "$A" -H 'Content-Type: application/json' -d '{"name":"ops-agent","role":"Admin"}' $G/api/serviceaccounts | python3 -c 'import json,sys;print(json.load(sys.stdin)["id"])')
curl -s -u "$A" -H 'Content-Type: application/json' -d '{"name":"ops-agent-1"}' $G/api/serviceaccounts/$SA/tokens \
  | python3 -c 'import json,sys;print("GRAFANA_TOKEN="+json.load(sys.stdin)["key"])' | sudo sh -c 'umask 077; cat >> /root/ops.env.part'
PW="Pw9.$(openssl rand -hex 16)"
UID_=$(curl -s -u "$A" -H 'Content-Type: application/json' \
  -d "{\"name\":\"ops-agent-admin\",\"login\":\"ops-agent-admin\",\"email\":\"ops-agent-admin@obs.local\",\"password\":\"$PW\"}" \
  $G/api/admin/users | python3 -c 'import json,sys;print(json.load(sys.stdin)["id"])')
curl -s -u "$A" -X PUT -H 'Content-Type: application/json' -d '{"isGrafanaAdmin":true}' $G/api/admin/users/$UID_/permissions
curl -s -u "$A" -X PATCH -H 'Content-Type: application/json' -d '{"role":"Admin"}' $G/api/org/users/$UID_
printf 'GRAFANA_ADMIN_USER=ops-agent-admin\nGRAFANA_ADMIN_PASSWORD=%s\n' "$PW" | sudo sh -c 'umask 077; cat >> /root/ops.env.part'; unset PW
```

The service account (org Admin) covers dashboards, data sources, alert rules, silences and teams; the server-admin
user is used only for `/api/admin/users*` (create/delete/disable users), which service accounts cannot do.
`/root/ops.env.part` is a staging file: move its lines into the agent's `ops.env` in step 5 and delete it.

## 4. obs-operator sidecars (+ Wazuh)

### 4a. MODE=mon on the obs host

```sh
sudo mkdir -p /opt/obs-operator && sudo cp ~/ops-agent/obs-operator/obs_operator.py /opt/obs-operator/
sudo cp ~/ops-agent/obs-operator/stack/obs-operator.service /etc/systemd/system/
sudo install -m 600 ~/ops-agent/config/obs/obs-operator.mon.env.example /etc/obs-operator.env
T=$(openssl rand -base64 32); sudo sed -i "s|^BIND=.*|BIND=10.0.0.10|; s|^OBS_BIND=.*|OBS_BIND=10.0.0.10|; s|^OBS_OPERATOR_TOKEN=.*|OBS_OPERATOR_TOKEN=$T|" /etc/obs-operator.env
printf 'OBS_OPERATOR_TOKEN=%s\n' "$T" | sudo sh -c 'umask 077; cat >> /root/ops.env.part'; unset T
sudo systemctl daemon-reload && sudo systemctl enable --now obs-operator
```

Verify (token read from the env file, not typed):

```sh
curl -s http://10.0.0.10:9111/health                                                    # {"ok": true, "mode": "mon"}
sudo sh -c '. /etc/obs-operator.env; curl -s -H "Authorization: Bearer $OBS_OPERATOR_TOKEN" http://$BIND:9111/status'
sudo sh -c '. /etc/obs-operator.env; curl -s -H "Authorization: Bearer $OBS_OPERATOR_TOKEN" http://$BIND:9111/config/rules/history'
curl -s -o /dev/null -w '%{http_code}\n' http://10.0.0.10:9111/status                   # 401 without token
```

### 4b. Wazuh (optional) + MODE=wazuh sidecar

On the Wazuh host (tested with the Wazuh 4.9.2 all-in-one install):

```sh
curl -sO https://packages.wazuh.com/4.9/wazuh-install.sh && sudo bash ./wazuh-install.sh -a
# OpenSearch/indexer needs vm.max_map_count >= 262144 (set it on the hypervisor/host kernel if inside LXC)
curl -sL https://github.com/prometheus/node_exporter/releases/download/v1.9.1/node_exporter-1.9.1.linux-amd64.tar.gz | tar xz
sudo install -m 755 node_exporter-1.9.1.linux-amd64/node_exporter /usr/local/bin/ && sudo cp ~/ops-agent/config/obs/node-exporter.service /etc/systemd/system/
sudo useradd -r -s /usr/sbin/nologin nodeusr                         # or drop the User= line from the unit
sudo systemctl daemon-reload && sudo systemctl enable --now node-exporter
```

The installer leaves all generated passwords in `/root/wazuh-install-files.tar` (`wazuh-passwords.txt`).

Sidecar:

```sh
sudo mkdir -p /opt/obs-operator && sudo cp ~/ops-agent/obs-operator/obs_operator.py /opt/obs-operator/
sudo cp ~/ops-agent/obs-operator/stack/obs-operator.service /etc/systemd/system/
sudo install -m 600 ~/ops-agent/config/obs/obs-operator.wazuh.env.example /etc/obs-operator.env
sudoedit /etc/obs-operator.env    # BIND=10.0.0.11, OBS_OPERATOR_TOKEN=<openssl rand -base64 32>, INDEXER_PASSWORD=<readall from wazuh-passwords.txt>
sudo systemctl daemon-reload && sudo systemctl enable --now obs-operator
sudo sh -c '. /etc/obs-operator.env; echo WAZUH_OPERATOR_TOKEN=$OBS_OPERATOR_TOKEN' | sudo sh -c 'umask 077; cat >> /root/ops.env.part'
```

**Credentials: Wazuh API user + role:**

```sh
sudo python3 - <<'PY' | sudo sh -c 'umask 077; cat >> /root/ops.env.part'
import base64, json, re, secrets, ssl, tarfile, urllib.request
t = tarfile.open('/root/wazuh-install-files.tar').extractfile('wazuh-install-files/wazuh-passwords.txt').read().decode()
pw = re.search(r"api_username: 'wazuh'\s*\n\s*api_password: '([^']*)'", t).group(1)
CRT = '/var/ossec/api/configuration/ssl/server.crt'
ctx = ssl.create_default_context(cafile=CRT); ctx.check_hostname = False   # pin the self-signed API cert (CN is not 127.0.0.1)
B = 'https://127.0.0.1:55000'
def w(m, p, b=None, auth=None):
    r = urllib.request.Request(B + p, json.dumps(b).encode() if b is not None else None,
                               {'Content-Type': 'application/json', 'Authorization': auth or f'Bearer {jwt}'}, method=m)
    return json.load(urllib.request.urlopen(r, timeout=30, context=ctx))
jwt = w('POST', '/security/user/authenticate', auth='Basic ' + base64.b64encode(f'wazuh:{pw}'.encode()).decode())['data']['token']
upw = 'Pw9.' + secrets.token_urlsafe(20) + 'x-Q'          # Wazuh requires upper, lower, digit and symbol
uid = w('POST', '/security/users', {'username': 'ops-agent', 'password': upw})['data']['affected_items'][0]['id']
rid = next(r['id'] for r in w('GET', '/security/roles?search=administrator')['data']['affected_items'] if r['name'] == 'administrator')
w('POST', f'/security/users/{uid}/roles?role_ids={rid}')
print('WAZUH_API_USER=ops-agent'); print(f'WAZUH_API_PASSWORD={upw}')
print('WAZUH_API_CERT_B64=' + base64.b64encode(open(CRT, 'rb').read()).decode())
PY
```

`administrator` is the simple choice (it allows the approval-gated `wazuh_restart_agent` / `wazuh_manager_restart`).
For a narrower role, create one with policies for `agent:read`, `rules:read`, `decoders:read`, `manager:read`,
`agent:restart`, `manager:restart` and bind that instead.

Verify: `curl -s http://10.0.0.11:9111/health` -> `{"ok": true, "mode": "wazuh"}`; with the token,
`/wazuh/alerts?minutes=60` returns JSON with `total`, `by_level`, `alerts`.

Without Wazuh: skip 4b, leave `WAZUH_*` empty; Wazuh tools and the Wazuh part of the alert inbox return errors.

## 5. The agent

### Env files

Collect: `KIWI_KEY` (= `OA_KIWI_AGENT`), `KIWI_RUNS_KEY` (= `OA_KIWI_AGENT_RUNS`), `LITELLM_KEY` (virtual key,
step 2), `/root/ops.env.part` lines from the obs/Wazuh hosts (steps 3-4), and the webhook token from
`/opt/stack/alertmanager/webhook_token` as `ALERT_WEBHOOK_TOKEN`. Copy secrets host-to-host over ssh pipes
(`ssh obs 'sudo cat /root/ops.env.part' | ssh agent 'sudo sh -c "umask 077; cat >> /srv/ops-agent/ops.env"'`), never
via chat or command-line arguments. Delete the staging files afterwards.

`AGENT_ENV_DIR` below is any directory on the agent host (e.g. `/srv/ops-agent`):

```sh
D=/srv/ops-agent                                    # your AGENT_ENV_DIR
sudo mkdir -p $D/status
sudo install -m 600 config/agent/agent.env.example $D/agent.env && sudoedit $D/agent.env
sudo install -m 600 config/agent/ops.env.example   $D/ops.env   && sudoedit $D/ops.env
sudo install -m 644 config/agent/services.yaml.example $D/services.yaml && sudoedit $D/services.yaml
```

The service map (`services.yaml`: nodes, health probes, layout, edges) drives the Services panel, `/status` and
alert-to-node matching.

**Credential: per-user chat tokens** (`AGENT_USERS=name:token,...`; tokens are only needed for API/scripts, the UI
uses Tailscale or LAN identity): `python3 -c 'import secrets;print(secrets.token_urlsafe(24))'` per user.

Every variable, its meaning and which service it points at: `config/agent/*.env.example`. Check nothing is missing:

```sh
python3 deploy/gen_tools_doc.py --check-env config/agent/agent.env.example config/agent/ops.env.example \
  config/ui/ui.env.example config/obs/obs-operator.mon.env.example config/obs/obs-operator.wazuh.env.example
```

### Run (choose one)

**A. Single host / any Docker host** (recommended for a new site):

```sh
cd deploy/compose && cp .env.example .env && sudoedit .env    # AGENT_ENV_DIR=$D, AGENT_STATUS_DIR=$D/status, SERVICE_MAP_FILE=$D/services.yaml
#   AGENT_BIND / UI_BIND: 127.0.0.1 (default) when tailscale serve or the proxy runs on this host; this host's private
#   address (10.0.0.25 below) when it, Alertmanager's webhook or the checks below come from another host
docker compose up -d --build                                  # agent + ui
# or with KiwiFS and LiteLLM on the same box (steps for litellm.env and the internal URLs: README quick start):
#   docker compose --profile kb --profile llm up -d --build
```

**B. Workstation-driven deploy into an LXC/VM**: copy `config/site.example/` to `config/<site>/` and fill in
`deploy.env` (`DEPLOY_SSH` = command giving a root shell on the target or its Proxmox host, `DEPLOY_CT` = CT id or
empty, `DEPLOY_DIR` = `AGENT_ENV_DIR`), `compose.env` (variables of `agent/docker-compose.yml`: container names, ports,
fixed IPs, `NEXT_PUBLIC_KIWI_URL`, `TAILSCALE_SERVE_HOSTS`), `services.yaml` and optionally `egress.env` (egress
allowlists for `agent/egress/`: `EGRESS_ALLOW="ip:port[,port] ..."` for the agent, optional `UI_IP` +
`EGRESS_ALLOW_UI="<agent-ip>:8080"` for the UI). Then `agent/deploy.sh config/<site>` builds the UI
image locally and ships agent + UI + site files; agent.env/ops.env are never touched. `DEPLOY_SSH` should use key-based
SSH with host-key checking on.

Verify:

```sh
curl -s http://10.0.0.25:8080/health                         # {"ok": true, "model": "agent-default"}
curl -s http://10.0.0.25:8080/status                         # each SERVICES_JSON entry "up"
curl -s http://10.0.0.25:8080/whoami                         # your identity as the agent sees it
# /panel/* need a signed-in user: a LAN auto-user address, or a token from AGENT_USERS (guests get 403)
T="Authorization: Bearer <your AGENT_USERS token>"
curl -s -H "$T" http://10.0.0.25:8080/panel/spend        # available=true, key_alias ops-agent, budget
curl -s -H "$T" http://10.0.0.25:8080/panel/map | python3 -m json.tool | head -40
sudo env D=$D sh -c '. "$D/ops.env"; curl -s -X POST -H "Authorization: Bearer $ALERT_WEBHOOK_TOKEN" -H "Content-Type: application/json" \
  -d "{\"alerts\":[]}" http://10.0.0.25:8080/alerts/webhook'   # {"ok": true, "stored": 0}
curl -s -o /dev/null -w '%{http_code}\n' -X POST -H "Content-Type: application/json" -d '{}' http://10.0.0.25:8080/alerts/webhook   # 401
curl -s -o /dev/null -w '%{http_code}\n' -X POST -H "$T" -d '{}' http://10.0.0.25:8080/panel/checks/run   # 415: POSTs must be JSON
```

Offline tests (no network, fake model) from a checkout with the Python deps installed:
`pip install -r agent/requirements.txt pytest httpx && pytest` (repo root; `agent/tests/`, also run in CI). They check
that every tool that writes to a backend needs approval, that guests get only the knowledge-base and status tools,
the approval round trip through `/agui` (also a native AG-UI resume is audited), that panels refuse guests, the panel
Silence button's limits, JSON-only POSTs, host names, the Tailscale login mapping, the obs-operator sidecar's logic and the
generated egress rules.

## 6. UI

Built and started by the compose file above (`ui/Dockerfile`, Next.js standalone, port 3000 -> host 8090). It only
needs `OA_AGENT_URL` (server side). `NEXT_PUBLIC_KIWI_URL` is baked in at build time (see `config/ui/ui.env.example`).

Verify: `curl -s http://10.0.0.25:8090/api/health` (200) and `curl -s http://10.0.0.25:8090/api/agent/whoami`.

## 7. Exposure: tailscale serve or a reverse proxy

`deploy/exposure/`: `tailscale-serve.sh` (UI on :8080, classic page on :8081, Grafana on :3001,
tailnet only) or `Caddyfile`. Identity rules and header notes: `deploy/exposure/README.md`. After exposure:

- put the proxy host's address (as the agent sees it) in `TRUSTED_PROXIES` and `TS_HEADER_PEERS`, the UI container
  IP too, and in compose `TAILSCALE_SERVE_HOSTS` (for a proxy on the same host: the compose network gateway, e.g.
  `172.31.0.1`); map each full tailnet login with `TAILSCALE_USER_MAP` (`alice@example.com=alice`; unmapped logins
  are guests);
- if browsers use a public DNS name for the UI or the agent's port, list it in `ALLOWED_HOSTS` in the compose `.env`
  (`*.ts.net`, `*.lan` and similar private names, and IP addresses need nothing);
- set `GRAFANA_PUBLIC_URL` / `KIWI_PUBLIC_URL` to the URLs browsers use;
- open the UI from a tailnet device: header shows your mapped user; Approve buttons are enabled.

## 8. Status snapshots (optional)

The backup / disk / KiwiFS-coverage / off-box checks read JSON files from the agent's `status/` directory
(`STATUS_DIR`). No script that writes them ships with this repo: write your own (for example an hourly cron on the
hypervisor) using the shapes documented at the top of `agent/checks.py`. Without the files those checks are simply
not shown; the TLS check works anyway.

## 9. Final end-to-end

1. `curl -s http://10.0.0.25:8080/health` and `/status` are green; `/panel/alerts` returns `errors: []`
   (or only errors for backends you skipped).
2. In the UI ask: "Is everything up right now?" (service_status + obs_status), "Show CPU of all nodes for the last
   hour" (prom_query renders a chart), "Any Wazuh alerts level 7+ today?".
3. Approval path: ask "Reload Prometheus". An Approve/Decline card appears; **Decline** -> the answer says nothing
   changed and `/panel/audit` shows `declined`; repeat and **Approve** -> `prom_reload` returns `OK` and the audit
   row has the result. For a config change, `obs_config_set` adds a git commit on the obs host and the audit row
   offers Undo (rollback).
4. Alert path: `curl -s -X POST -H 'Content-Type: application/json' 10.0.0.10:9093/api/v2/alerts -d '[{"labels":{"alertname":"E2ETest","severity":"warning"}}]'`
   -> within ~1 min the alert appears in the UI inbox (Alertmanager -> webhook); silence it from the inbox.
5. KB path: ask a question your KB answers (cites a page); ask "save that as a lesson" -> approve -> page appears
   in the `runs` space under `agent/lessons/`.
6. Knowledge regression: `agent/e2e.sh` asks a few questions through `/chat` (edit them for your KB). Live tool
   test: `agent/test_ops_tools.py` (see its header) exercises every read tool and safe write round-trips.

## Credentials checklist

| Credential | Created in | Stored | Agent variable |
|---|---|---|---|
| KiwiFS admin + per-space keys | step 1 | KiwiFS `secrets/kiwi.env` | - |
| KiwiFS agent read key (`ops-agent`, read, default) | step 1 | kiwi.env `OA_KIWI_AGENT` | `KIWI_KEY` |
| KiwiFS agent runs key (`ops-agent-runs`, write, runs) | step 1 | kiwi.env `OA_KIWI_AGENT_RUNS` | `KIWI_RUNS_KEY` |
| LiteLLM master key | step 2 | LiteLLM `.env` | - (never on the agent host) |
| OpenRouter API key | step 2 | LiteLLM `.env` | - |
| LiteLLM virtual key `ops-agent` (monthly budget, 3 routes) | step 2 | agent.env | `LITELLM_KEY` |
| Grafana admin password | step 3 | `/opt/stack/grafana_admin_pw.txt` | - |
| Grafana service account `ops-agent` token (org Admin) | step 3 | ops.env | `GRAFANA_TOKEN` |
| Grafana server-admin user `ops-agent-admin` | step 3 | ops.env | `GRAFANA_ADMIN_USER`, `GRAFANA_ADMIN_PASSWORD` |
| Alertmanager webhook token | step 3 | `/opt/stack/alertmanager/webhook_token` + ops.env | `ALERT_WEBHOOK_TOKEN` |
| obs-operator (mon) token | step 4a | `/etc/obs-operator.env` + ops.env | `OBS_OPERATOR_TOKEN` |
| obs-operator (wazuh) token | step 4b | `/etc/obs-operator.env` + ops.env | `WAZUH_OPERATOR_TOKEN` |
| Wazuh indexer `readall` password | Wazuh installer | wazuh sidecar env | - |
| Wazuh API user `ops-agent` + cert | step 4b | ops.env | `WAZUH_API_USER`, `WAZUH_API_PASSWORD`, `WAZUH_API_CERT_B64` |
| Chat tokens | step 5 | agent.env | `AGENT_USERS` |

Optional: keep a copy of each env file in a secrets store.

## Site-specific values

None in code. Every site value is configuration: agent.env / ops.env (identity, backends, links, `/backup`,
presentation), `services.yaml` (service map), compose `.env` (ports, fixed IPs, UI build arg, serve hosts) and
`egress.env`.
