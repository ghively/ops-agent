#!/usr/bin/env python3
"""obs-operator: tiny host-side operator API for the observability hosts (stdlib only).

MODE=mon   (monitoring host):  config get/validate/set/rollback/history for prometheus, rules,
                              alertmanager, loki, promtail; reloads; restarts; logs; container list.
MODE=wazuh (Wazuh host): recent Wazuh alerts from the local indexer (read-only), service logs.

Every request except GET /health needs `Authorization: Bearer $OBS_OPERATOR_TOKEN`.
Every config change is validated first, backed up, applied, verified, and git-committed in
/opt/stack; if apply/verify fails the previous content is restored and re-applied automatically.
"""
import base64, functools, hmac, json, os, re, ssl, subprocess, sys, tempfile, threading, time, urllib.parse, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODE = os.environ.get("MODE", "mon")
TOKEN = os.environ.get("OBS_OPERATOR_TOKEN", "")
if not TOKEN.strip() or "CHANGE_ME" in TOKEN:
    raise SystemExit("obs-operator: set OBS_OPERATOR_TOKEN in /etc/obs-operator.env to a random value "
                     "(openssl rand -base64 32); it is empty or still the template placeholder")
BIND = os.environ.get("BIND", "127.0.0.1")
PORT = int(os.environ.get("PORT", "9111"))
# Address the stack's ports are published on: the same OBS_BIND as in /opt/stack/.env (0.0.0.0 includes 127.0.0.1).
OBS_ADDR = os.environ.get("OBS_BIND", "").strip().replace("0.0.0.0", "127.0.0.1") or "127.0.0.1"
STACK = "/opt/stack"
STAGING = f"{STACK}/.staging"
BACKUPS = f"{STACK}/backups"
PROM_IMG = "prom/prometheus:v3.1.0"
AM_IMG = "prom/alertmanager:v0.28.1"
LOKI_IMG = "grafana/loki:3.4.2"
MAX_OUT = 12000
GREP_TIMEOUT = 2  # seconds
_change_lock = threading.RLock()  # one config change, reload or restart at a time (the server is threaded)

CONTAINERS = {"prometheus", "loki", "grafana", "alertmanager"}
SERVICES_MON = {"promtail", "node-exporter", "obs-operator"}
SERVICES_WAZUH = {"wazuh-manager", "wazuh-indexer", "wazuh-dashboard", "filebeat", "node-exporter", "obs-operator"}


def sh(cmd, timeout=120, input=None):
    try:
        p = subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=True, text=True, timeout=timeout, input=input)
    except subprocess.TimeoutExpired:
        return 124, f"timed out after {timeout} s"  # a failed step, so set_config still restores the old file
    return p.returncode, (p.stdout + p.stderr).strip()


def http(url, method="GET", data=None, timeout=15):
    req = urllib.request.Request(url, data=data, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode(errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(errors="replace")
    except Exception as e:  # noqa: BLE001
        return 0, str(e)


# ---------------------------------------------------------------- config kinds (mon)
def _prom_reload():
    # Prometheus answers when the reload is done: 200 = the new config is live, 500 = it was rejected (with the reason).
    code, body = http(f"http://{OBS_ADDR}:9090/-/reload", "POST", timeout=60)
    return code == 200, "prometheus reloaded" if code == 200 else f"prometheus reload HTTP {code}: {body[:400]}"


def _am_reload():
    code, body = http(f"http://{OBS_ADDR}:9093/-/reload", "POST")
    return code == 200, f"alertmanager reload HTTP {code} {body[:200]}"


def _wait_http(url, secs=90):
    t0 = time.time()
    while time.time() - t0 < secs:
        code, body = http(url, timeout=5)
        if code == 200:
            return True, f"ready after {int(time.time() - t0)}s"
        time.sleep(3)
    return False, f"not ready after {secs}s ({url})"


def _loki_apply():
    rc, out = sh(["docker", "restart", "loki"], 120)
    if rc:
        return False, out[-400:]
    return _wait_http(f"http://{OBS_ADDR}:3100/ready", 120)


def _promtail_apply():
    rc, out = sh(["systemctl", "restart", "promtail"], 60)
    if rc:
        return False, out[-400:]
    return _wait_http("http://127.0.0.1:9080/ready", 60)


def _v_prom(cand):
    return sh(["docker", "run", "--rm", "--network", "none", "--entrypoint", "promtool",
               "-v", f"{cand}:/etc/prometheus/prometheus.yml:ro", "-v", f"{STACK}/rules:/etc/prometheus/rules:ro",
               PROM_IMG, "check", "config", "/etc/prometheus/prometheus.yml"])


def _v_rules(cand):
    return sh(["docker", "run", "--rm", "--network", "none", "--entrypoint", "promtool",
               "-v", f"{cand}:/r.yml:ro", PROM_IMG, "check", "rules", "/r.yml"])


def _v_am(cand):
    return sh(["docker", "run", "--rm", "--network", "none", "--entrypoint", "amtool",
               "-v", f"{cand}:/c.yml:ro", AM_IMG, "check-config", "/c.yml"])


def _v_loki(cand):
    return sh(["docker", "run", "--rm", "--network", "none", "-v", f"{cand}:/etc/loki/local-config.yaml:ro",
               LOKI_IMG, "-config.file=/etc/loki/local-config.yaml", "-verify-config"])


def _v_promtail(cand):
    return sh(["/usr/local/bin/promtail", f"-config.file={cand}", "-check-syntax"])


KINDS = {
    "prometheus": {"path": f"{STACK}/prometheus.yml", "validate": _v_prom, "apply": _prom_reload},
    "rules": {"path": f"{STACK}/rules/ops.yml", "validate": _v_rules, "apply": _prom_reload},
    "alertmanager": {"path": f"{STACK}/alertmanager/alertmanager.yml", "validate": _v_am, "apply": _am_reload},
    "loki": {"path": f"{STACK}/loki-config.yml", "validate": _v_loki, "apply": _loki_apply},
    "promtail": {"path": f"{STACK}/promtail-config.yml", "validate": _v_promtail, "apply": _promtail_apply},
}


def git(*args, timeout=30):
    return sh(["git", "-C", STACK, "-c", "user.name=obs-operator", "-c", "user.email=obs-operator@mon-host", *args], timeout)


def _write_inplace(path, text):
    # In place (same inode): Docker single-file bind mounts keep seeing the file.
    with open(path, "r+" if os.path.exists(path) else "w") as f:
        f.seek(0)
        f.write(text)
        f.truncate()


def validate(kind, text):
    os.makedirs(STAGING, exist_ok=True)
    fd, cand = tempfile.mkstemp(prefix=f"{kind}-", suffix=".yml", dir=STAGING)  # own file: requests can overlap
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.chmod(cand, 0o644)
        rc, out = KINDS[kind]["validate"](cand)
    finally:
        os.unlink(cand)
    return rc == 0, out[-1500:]


def _one_at_a_time(fn):
    @functools.wraps(fn)
    def wrap(*a, **k):
        with _change_lock:
            return fn(*a, **k)
    return wrap


@_one_at_a_time
def reload(kind):
    return KINDS[kind]["apply"]()


@_one_at_a_time
def set_config(kind, text, message):
    k = KINDS[kind]
    ok, vout = validate(kind, text)
    if not ok:
        return 400, {"ok": False, "stage": "validate", "detail": vout}
    old = open(k["path"]).read() if os.path.exists(k["path"]) else ""
    if old == text:
        if kind in ("loki", "promtail"):  # applying means a restart; nothing to do for identical content
            return 200, {"ok": True, "changed": False, "validate": vout, "apply": "unchanged; no restart needed"}
        aok, aout = k["apply"]()
        return (200 if aok else 500), {"ok": aok, "changed": False, "validate": vout, "apply": aout}
    os.makedirs(BACKUPS, exist_ok=True)
    bak = f"{BACKUPS}/{kind}-{time.strftime('%Y%m%dT%H%M%S')}.yml"
    with open(bak, "w") as f:
        f.write(old)
    _write_inplace(k["path"], text)
    aok, aout = k["apply"]()
    if not aok:
        _write_inplace(k["path"], old)
        rok, rout = k["apply"]()
        return 500, {"ok": False, "stage": "apply", "detail": aout, "auto_rollback": rok, "rollback_detail": rout}
    rel = os.path.relpath(k["path"], STACK)
    git("add", rel)
    rc, gout = git("commit", "-m", f"{kind}: {message or 'update via obs-operator'}")
    return 200, {"ok": True, "changed": True, "validate": vout, "apply": aout, "backup": bak,
                 "commit": git("rev-parse", "--short", "HEAD")[1] if rc == 0 else gout[-200:]}


def _previous_version(kind, rel):
    """Hash of the version before the live one. A rollback commit stands for the version it restored, so a second
    rollback goes one version further back instead of returning to the one just rolled back."""
    rc, out = git("log", "--format=%h %s", "--", rel)
    if rc or not out:
        return None
    log = [line.partition(" ")[::2] for line in out.splitlines()]
    blob = lambda h: git("rev-parse", f"{h}:{rel}")[1]  # noqa: E731
    i = 0
    while m := re.fullmatch(rf"{kind}: rollback to ([0-9a-f]+)", log[i][1]):
        restored = next((n for n in range(i + 1, len(log)) if log[n][0] == m[1]), None)
        if restored is None or blob(log[restored][0]) != blob(log[i][0]):
            break
        i = restored
    return log[i + 1][0] if i + 1 < len(log) else None


@_one_at_a_time
def rollback(kind):
    rel = os.path.relpath(KINDS[kind]["path"], STACK)
    target = _previous_version(kind, rel)
    if not target:
        return 409, {"ok": False, "detail": f"no previous committed version of {rel}"}
    # Not through sh(): it strips the text, and leading spaces matter in YAML.
    p = subprocess.run(["git", "-C", STACK, "show", f"{target}:{rel}"], capture_output=True, text=True, timeout=30)
    if p.returncode:
        return 500, {"ok": False, "detail": p.stderr[-300:]}
    code, res = set_config(kind, p.stdout, f"rollback to {target}")
    res["restored_from"] = target
    return code, res


def history(kind, n=10):
    rel = os.path.relpath(KINDS[kind]["path"], STACK)
    rc, out = git("log", f"-n{n}", "--format=%h %ci %s", "--", rel)
    return out


# ---------------------------------------------------------------- generic ops
@_one_at_a_time
def restart(name):
    if MODE == "mon" and name in CONTAINERS:
        rc, out = sh(["docker", "restart", name], 120)
        return rc == 0, out[-300:] or f"{name} restarted"
    allowed = SERVICES_MON if MODE == "mon" else SERVICES_WAZUH
    if name in allowed:
        if name == "obs-operator":
            sh(["systemd-run", "--on-active=2", "systemctl", "restart", "obs-operator"])
            return True, "obs-operator restart scheduled in 2s"
        rc, out = sh(["systemctl", "restart", name], 300)
        _, st = sh(["systemctl", "is-active", name])
        return rc == 0 and st == "active", f"{name}: {st} {out[-200:]}"
    return False, f"unknown name {name}; allowed: {sorted((CONTAINERS | SERVICES_MON) if MODE == 'mon' else SERVICES_WAZUH)}"


def _grep(pattern, rows):
    """Case-insensitive regex filter in a child process, so a slow pattern is killed instead of blocking the sidecar."""
    code = "import re,sys; rx=re.compile(sys.argv[1],re.I); print(*filter(rx.search,sys.stdin.read().split('\\n')),sep='\\n')"
    try:
        p = subprocess.run([sys.executable, "-I", "-c", code, pattern], input="\n".join(rows), capture_output=True,
                           text=True, timeout=GREP_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise ValueError(f"grep pattern took longer than {GREP_TIMEOUT} s; use a simpler one") from None
    if p.returncode:
        raise ValueError(f"bad grep pattern: {p.stderr.strip().splitlines()[-1][:200]}")
    return p.stdout.splitlines()


def logs(name, lines=50, grep=""):
    lines = max(1, min(int(lines), 500))
    if MODE == "mon" and name in CONTAINERS:
        rc, out = sh(["docker", "logs", "--tail", str(lines * (5 if grep else 1)), name], 30)
    elif MODE == "wazuh" and name == "wazuh-manager":
        rc, out = sh(["tail", "-n", str(lines * (5 if grep else 1)), "/var/ossec/logs/ossec.log"])
    elif name in (SERVICES_MON if MODE == "mon" else SERVICES_WAZUH):
        rc, out = sh(["journalctl", "-u", name, "-n", str(lines * (5 if grep else 1)), "--no-pager", "-o", "short-iso"], 30)
    else:
        return None
    rows = out.splitlines()
    if grep:
        rows = _grep(grep, rows)
    return "\n".join(r[:400] for r in rows[-lines:])[-MAX_OUT:]


def status():
    out = {}
    if MODE == "mon":
        rc, ps = sh(["docker", "ps", "-a", "--format", "{{.Names}}\t{{.Status}}\t{{.Image}}"])
        for line in ps.splitlines():
            n, s, img = (line.split("\t") + ["", ""])[:3]
            out[n] = f"{s} ({img})"
    for svc in (SERVICES_MON if MODE == "mon" else SERVICES_WAZUH):
        out[svc] = sh(["systemctl", "is-active", svc])[1]
    return out


# ---------------------------------------------------------------- wazuh indexer (read-only)
def _indexer(path, body):
    # Verify against the Wazuh install's own root CA; hostname check off because we dial 127.0.0.1.
    ctx = ssl.create_default_context(cafile=os.environ.get("INDEXER_CA", "/etc/wazuh-indexer/certs/root-ca.pem"))
    ctx.check_hostname = False
    auth = base64.b64encode(f"{os.environ['INDEXER_USER']}:{os.environ['INDEXER_PASSWORD']}".encode()).decode()
    req = urllib.request.Request(f"https://127.0.0.1:9200{path}", json.dumps(body).encode(),
                                 {"Content-Type": "application/json", "Authorization": f"Basic {auth}"})
    with urllib.request.urlopen(req, timeout=30, context=ctx) as r:
        return json.load(r)


def wazuh_alerts(q):
    minutes = int(q.get("minutes", 60))
    min_level = int(q.get("min_level", 0))
    limit = max(1, min(int(q.get("limit", 20)), 100))
    must = [{"range": {"timestamp": {"gte": f"now-{minutes}m"}}}, {"range": {"rule.level": {"gte": min_level}}}]
    if q.get("agent"):
        must.append({"match": {"agent.name": q["agent"]}})
    if q.get("text"):
        must.append({"simple_query_string": {"query": q["text"], "fields": ["rule.description", "full_log"]}})
    body = {"size": limit, "sort": [{"timestamp": "desc"}], "query": {"bool": {"must": must}},
            "_source": ["timestamp", "agent.name", "rule.level", "rule.id", "rule.description", "location"],
            "aggs": {"levels": {"terms": {"field": "rule.level", "size": 20}},
                     "rules": {"terms": {"field": "rule.description", "size": 5}}},
            "track_total_hits": True}
    r = _indexer("/wazuh-alerts-*/_search", body)
    hits = [h["_source"] for h in r["hits"]["hits"]]
    return {"total": r["hits"]["total"]["value"],
            "by_level": {str(b["key"]): b["doc_count"] for b in r["aggregations"]["levels"]["buckets"]},
            "top_rules": {b["key"]: b["doc_count"] for b in r["aggregations"]["rules"]["buckets"]},
            "alerts": [{"ts": h.get("timestamp", "")[:19], "agent": h.get("agent", {}).get("name"),
                        "level": h.get("rule", {}).get("level"), "rule": h.get("rule", {}).get("id"),
                        "desc": h.get("rule", {}).get("description", "")[:160]} for h in hits]}


# ---------------------------------------------------------------- HTTP
class H(BaseHTTPRequestHandler):
    server_version = "obs-operator/1"

    def log_message(self, fmt, *a):
        sys.stderr.write("%s %s\n" % (self.address_string(), fmt % a))

    def _send(self, code, obj):
        body = (obj if isinstance(obj, str) else json.dumps(obj)).encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8" if isinstance(obj, str) else "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _auth(self):
        h = self.headers.get("Authorization", "")
        return hmac.compare_digest(h.encode(), f"Bearer {TOKEN}".encode())

    def _route(self, method):
        u = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        parts = [p for p in u.path.split("/") if p]
        if parts == ["health"]:
            return self._send(200, {"ok": True, "mode": MODE})
        if not self._auth():
            return self._send(401, {"error": "unauthorized"})
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n).decode() if n else ""
        try:
            if parts == ["status"] and method == "GET":
                return self._send(200, status())
            if len(parts) == 2 and parts[0] == "logs" and method == "GET":
                try:
                    out = logs(parts[1], q.get("lines", 50), q.get("grep", ""))
                except ValueError as e:
                    return self._send(400, {"error": str(e)})
                return self._send(404, {"error": "unknown log source"}) if out is None else self._send(200, out)
            if len(parts) == 2 and parts[0] == "restart" and method == "POST":
                ok, msg = restart(parts[1])
                return self._send(200 if ok else 400, {"ok": ok, "detail": msg})
            if MODE == "wazuh" and parts == ["wazuh", "alerts"] and method == "GET":
                return self._send(200, wazuh_alerts(q))
            if MODE == "mon" and len(parts) >= 2 and parts[0] == "config":
                kind = parts[1]
                if kind not in KINDS:
                    return self._send(404, {"error": f"unknown kind; one of {sorted(KINDS)}"})
                sub = parts[2] if len(parts) > 2 else ""
                if method == "GET" and sub == "":
                    p = KINDS[kind]["path"]
                    return self._send(200, open(p).read() if os.path.exists(p) else "")
                if method == "GET" and sub == "history":
                    return self._send(200, history(kind, int(q.get("n", 10))))
                if method == "POST" and sub == "validate":
                    ok, out = validate(kind, body)
                    return self._send(200 if ok else 400, {"ok": ok, "detail": out})
                if method == "PUT" and sub == "":
                    if not body.strip():
                        return self._send(400, {"error": "empty body"})
                    code, res = set_config(kind, body, q.get("message", ""))
                    return self._send(code, res)
                if method == "POST" and sub == "rollback":
                    code, res = rollback(kind)
                    return self._send(code, res)
                if method == "POST" and sub == "reload":
                    ok, out = reload(kind)
                    return self._send(200 if ok else 500, {"ok": ok, "detail": out})
            return self._send(404, {"error": "no such endpoint"})
        except Exception as e:  # noqa: BLE001
            return self._send(500, {"error": f"{type(e).__name__}: {e}"[:500]})

    def do_GET(self):
        self._route("GET")

    def do_POST(self):
        self._route("POST")

    def do_PUT(self):
        self._route("PUT")


if __name__ == "__main__":
    ThreadingHTTPServer((BIND, PORT), H).serve_forever()
