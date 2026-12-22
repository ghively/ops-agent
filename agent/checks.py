"""Scheduled read-only checks for the alert inbox (no model calls).

A small asyncio loop inside the agent (started on app startup) runs each check on its schedule and upserts one row
per item into sqlite `checks` (deduped by id; `changed` moves only when the state changes). The Alerts panel shows
them as a "Checks" section (`/panel/alerts` -> "checks"); `/panel/checks` lists them, `POST /panel/checks/run`
re-runs them now.

Sources:
- backup, disk, kiwi: optional JSON snapshots that a site script (not part of this repo) writes into a directory
  bind-mounted read-only at STATUS_DIR. The agent itself needs no hypervisor access. A missing file means the check
  is not configured (no item); an unreadable or stale file (older than STALE_AFTER) reports FAIL. Shapes:
    backup.json  {generated, jobs: [...], backup_storages: [...],
                  guests: [{vmid, last_task: {status, starttime, endtime}, newest_archive: "YYYY-mm-dd HH:MM:SS"}]}
    disk.json    {generated, cts: [{vmid, name, used_gb, size_gb, used_pct, thin_alloc_pct?}],
                  thin_pools: [{pool, data_pct, meta_pct, size_gb}]}
    kiwi.json    {generated, notes, embedded, missing, coverage_pct, missing_by_folder: [[folder, n]],
                  missing_sample, error?}
  The field names follow Proxmox VE (vmid, vzdump tasks, LVM thin pools); any hypervisor can fill them.
- tls: a TLS handshake from this container to each TLS_ENDPOINTS entry (certificate not verified: the point is
  to read its expiry date). Empty TLS_ENDPOINTS = no TLS check.
- offbox: optional offbox.json in the same status directory (off-site copy of the backups, written by a site script;
  shape: generated, set, prepared_at, prepared_bytes, prepared_archives, last_run, ok, bytes, archives, guests,
  duration_s, mb_s, nas_sets, nas_free_bytes, pruned, error, stale). No file = not configured (no check item).
"""
import asyncio, json, os, socket, ssl, threading, time
from datetime import datetime, timezone

import panels

STATUS_DIR = os.environ.get("STATUS_DIR", "/status")
TLS_ENDPOINTS = [e.strip() for e in os.environ.get("TLS_ENDPOINTS", "").split(",") if e.strip()]  # name=host:port,...
HOURLY, DAILY = 3600, 86400
STALE_AFTER = 3 * 3600          # a status file older than this means the host cron stopped
DISK_WARN, DISK_FAIL = 80, 90   # percent used
BACKUP_WARN_H = 36              # newest good backup older than this -> WARN
TLS_WARN_D, TLS_FAIL_D = 30, 7
KIWI_WARN, KIWI_FAIL = 99.0, 95.0
_lock = threading.Lock()


def init_db():
    with panels._lock, panels._db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS checks(id TEXT PRIMARY KEY, check_name TEXT, title TEXT, state TEXT,"
                  " reason TEXT, value TEXT, checked REAL, changed REAL)")


def _upsert(items, check_name):
    now = time.time()
    with panels._lock, panels._db() as c:
        ids = []
        for it in items:
            ids.append(it["id"])
            old = c.execute("SELECT state, changed FROM checks WHERE id=?", (it["id"],)).fetchone()
            changed = old["changed"] if old and old["state"] == it["state"] else now
            c.execute("INSERT OR REPLACE INTO checks VALUES(?,?,?,?,?,?,?,?)",
                      (it["id"], check_name, it["title"], it["state"], it["reason"], json.dumps(it.get("value")), now, changed))
        # Items that no longer exist (e.g. a guest was removed) disappear instead of going stale.
        c.execute(f"DELETE FROM checks WHERE check_name=? AND id NOT IN ({','.join('?' * len(ids)) or 'NULL'})", (check_name, *ids))


def _load(name):
    p = os.path.join(STATUS_DIR, f"{name}.json")
    with open(p) as f:
        data = json.load(f)
    age = time.time() - data.get("generated", os.path.getmtime(p))
    return data, age


def _ago(ts):
    h = (time.time() - ts) / 3600
    return f"{h:.0f} h ago" if h < 48 else f"{h / 24:.0f} days ago"


def _configured(name):
    return os.path.exists(os.path.join(STATUS_DIR, f"{name}.json"))


def _stale(item_id, title, name, err):
    return [{"id": item_id, "title": title, "state": "FAIL", "reason": f"no usable {name}.json from the status script: {err}"}]


# ------------------------------------------------------------------------------------------------ checks
def check_backup():
    if not _configured("backup"):
        return []  # not configured: no item
    try:
        b, age = _load("backup")
    except Exception as e:  # noqa: BLE001
        return _stale("backup", "Backups", "backup", e)
    if age > STALE_AFTER:
        return _stale("backup", "Backups", "backup", f"snapshot is {age / 3600:.1f} h old")
    guests, jobs = b.get("guests", []), b.get("jobs", [])
    good = {}
    for g in guests:
        t = g.get("last_task") or {}
        ts = (t.get("endtime") or t.get("starttime")) if t.get("status") == "OK" else None
        if g.get("newest_archive"):
            try:
                ats = datetime.strptime(g["newest_archive"], "%Y-%m-%d %H:%M:%S").timestamp()
                ts = max(ts or 0, ats)
            except ValueError:
                pass
        good[g["vmid"]] = ts
    never = sorted(v for v, ts in good.items() if not ts)
    old = sorted(v for v, ts in good.items() if ts and time.time() - ts > BACKUP_WARN_H * 3600)
    value = {"jobs": len(jobs), "guests": len(guests), "never": never, "old": old,
             "storages": b.get("backup_storages", [])}
    if not jobs and len(never) == len(guests):
        state, reason = "FAIL", (f"No vzdump backup jobs exist and none of the {len(guests)} guests has a backup "
                                 f"(no vzdump task, no archive on {', '.join(value['storages']) or 'any storage'}).")
    elif not guests:
        state, reason = "FAIL", f"{len(jobs)} job(s), but the snapshot lists no guests."
    elif never:
        state, reason = "FAIL", f"{len(jobs)} job(s); never backed up: {', '.join(map(str, never))}."
    elif old:
        state, reason = "WARN", f"{len(jobs)} job(s); newest backup older than {BACKUP_WARN_H} h: {', '.join(map(str, old))}."
    else:
        state, reason = "OK", f"{len(jobs)} job(s); every guest backed up, oldest latest backup {_ago(min(good.values()))}."
    return [{"id": "backup", "title": "Backups", "state": state, "reason": reason, "value": value}]


def check_kiwi():
    if not _configured("kiwi"):
        return []  # not configured: no item
    try:
        k, age = _load("kiwi")
    except Exception as e:  # noqa: BLE001
        return _stale("kiwi", "KiwiFS embeddings", "kiwi", e)
    if age > STALE_AFTER:
        return _stale("kiwi", "KiwiFS embeddings", "kiwi", f"snapshot is {age / 3600:.1f} h old")
    if k.get("error"):
        return [{"id": "kiwi", "title": "KiwiFS embeddings", "state": "FAIL", "reason": k["error"][:200]}]
    pct = k["coverage_pct"]
    state = "OK" if pct >= KIWI_WARN else "WARN" if pct >= KIWI_FAIL else "FAIL"
    folders = ", ".join(f"{f} {n}" for f, n in k.get("missing_by_folder", [])[:3])
    reason = (f"{k['embedded']}/{k['notes']} notes have vectors ({pct}%)"
              + (f"; {k['missing']} only findable by keyword ({folders})." if k["missing"] else "."))
    return [{"id": "kiwi", "title": "KiwiFS embeddings", "state": state, "reason": reason,
             "value": {k2: k.get(k2) for k2 in ("notes", "embedded", "missing", "coverage_pct", "missing_sample")}}]


def check_disk():
    if not _configured("disk"):
        return []  # not configured: no item
    try:
        d, age = _load("disk")
    except Exception as e:  # noqa: BLE001
        return _stale("disk", "Disk", "disk", e)
    if age > STALE_AFTER:
        return _stale("disk", "Disk", "disk", f"snapshot is {age / 3600:.1f} h old")
    out = []
    for ct in d.get("cts", []):
        pct = ct.get("used_pct")
        if pct is None:
            continue
        state = "FAIL" if pct >= DISK_FAIL else "WARN" if pct >= DISK_WARN else "OK"
        reason = f"{ct['used_gb']} of {ct['size_gb']} GB used ({pct}%)"
        thin = ct.get("thin_alloc_pct")
        if thin is not None and thin - pct > 30:
            reason += f"; thin volume {thin}% allocated (deleted blocks not trimmed; an fstrim returns them)"
        out.append({"id": f"disk:{ct['vmid']}", "title": f"Disk {ct['vmid']} {ct['name']}", "state": state,
                    "reason": reason, "value": ct})
    for p in d.get("thin_pools", []):
        worst = max(p["data_pct"], p["meta_pct"])
        state = "FAIL" if worst >= DISK_FAIL else "WARN" if worst >= DISK_WARN else "OK"
        out.append({"id": f"pool:{p['pool']}", "title": f"Thin pool {p['pool']}", "state": state,
                    "reason": f"data {p['data_pct']}%, metadata {p['meta_pct']}% of {p['size_gb']} GB", "value": p})
    return out or _stale("disk", "Disk", "disk", "no CTs in snapshot")


def _gb(n):
    return f"{(n or 0) / 1e9:.1f} GB" if (n or 0) < 1e12 else f"{n / 1e12:.2f} TB"


def offbox_status():
    """(state, reason, value) of the off-box copy, or None when no offbox.json exists (not configured)."""
    p = os.path.join(STATUS_DIR, "offbox.json")
    if not os.path.exists(p):
        return None
    try:
        o, age = _load("offbox")
    except Exception as e:  # noqa: BLE001
        return "FAIL", f"unreadable offbox.json: {e}", None
    value = {k: o.get(k) for k in ("set", "last_run", "ok", "bytes", "archives", "guests", "nas_sets",
                                   "nas_free_bytes", "error", "stale")}
    copied = (f"set {o.get('set') or '?'}, {_gb(o.get('bytes'))} in {o.get('archives') or 0} archive(s)"
              + (f", pulled {_ago(o['last_run'])}" if o.get("last_run") else ""))
    nas = f"NAS keeps {len(o.get('nas_sets') or [])} set(s) ({', '.join(o.get('nas_sets') or []) or 'none'}), {_gb(o.get('nas_free_bytes'))} free"
    if not o.get("ok"):
        return "FAIL", f"Off-box copy not verified: {o.get('error') or 'no successful pull of the current set'} ({copied}; {nas}).", value
    if o.get("stale"):
        return "WARN", f"Off-box copy is stale (no recent verified pull{'' if o.get('last_run') else ', never pulled'}): {copied}; {nas}.", value
    if age > STALE_AFTER:
        return "WARN", f"offbox.json is {age / 3600:.1f} h old (status script stopped?); last known: {copied}; {nas}.", value
    return "OK", f"Verified {copied}; {nas}.", value


def check_offbox():
    st = offbox_status()
    if st is None:
        return []  # not configured: no item (generic deploys)
    state, reason, value = st
    return [{"id": "offbox", "title": "Off-box backup copy", "state": state, "reason": reason, "value": value}]


def _cert_not_after(host, port):
    ctx = ssl.create_default_context()
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE  # reading the expiry, not trusting the peer
    with socket.create_connection((host, port), timeout=6) as s, ctx.wrap_socket(s, server_hostname=host) as t:
        der = t.getpeercert(binary_form=True)
    from cryptography import x509
    cert = x509.load_der_x509_certificate(der)
    return cert.not_valid_after_utc, cert.subject.rfc4514_string()


def check_tls():
    out = []
    for entry in TLS_ENDPOINTS:
        name, _, hp = entry.partition("=")
        host, _, port = hp.rpartition(":")
        item = {"id": f"tls:{name}", "title": f"TLS {name} ({host}:{port})"}
        try:
            not_after, subject = _cert_not_after(host, int(port))
            days = (not_after - datetime.now(timezone.utc)).days
            state = "FAIL" if days < TLS_FAIL_D else "WARN" if days < TLS_WARN_D else "OK"
            item.update(state=state, reason=f"certificate {subject[:60]} expires {not_after:%Y-%m-%d} ({days} days)",
                        value={"not_after": not_after.isoformat(), "days": days})
        except Exception as e:  # noqa: BLE001
            item.update(state="FAIL", reason=f"no TLS handshake: {type(e).__name__}: {str(e)[:100]}")
        out.append(item)
    return out


CHECKS = {"backup": (check_backup, HOURLY), "kiwi": (check_kiwi, HOURLY), "disk": (check_disk, HOURLY),
          "offbox": (check_offbox, HOURLY), "tls": (check_tls, DAILY)}


def run(names=None):
    with _lock:
        for name in names or CHECKS:
            fn, _ = CHECKS[name]
            try:
                items = fn()
            except Exception as e:  # noqa: BLE001
                items = [{"id": name, "title": name, "state": "FAIL", "reason": f"check crashed: {type(e).__name__}: {e}"}]
            _upsert(items, name)


def listing():
    with panels._lock, panels._db() as c:
        rows = [dict(r) for r in c.execute("SELECT * FROM checks")]
    order = {"FAIL": 0, "WARN": 1, "OK": 2}
    for r in rows:
        r["value"] = json.loads(r["value"] or "null")
        r["checked_at"] = datetime.fromtimestamp(r["checked"], timezone.utc).isoformat()[:19] + "Z"
        r["since"] = datetime.fromtimestamp(r["changed"], timezone.utc).isoformat()[:19] + "Z"
    return sorted(rows, key=lambda r: (order.get(r["state"], 3), r["id"]))


async def scheduler():
    """Runs forever: each check at startup (after a short delay), then on its own interval."""
    last = {}
    await asyncio.sleep(15)
    while True:
        due = [n for n, (_, every) in CHECKS.items() if time.time() - last.get(n, 0) >= every]
        for n in due:
            try:
                await asyncio.to_thread(run, [n])
                last[n] = time.time()
            except Exception as e:  # noqa: BLE001  (a locked database, say: this check runs again next minute)
                print(f"scheduled check {n} not stored: {type(e).__name__}: {e}", flush=True)
        await asyncio.sleep(60)
