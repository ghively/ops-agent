"""Scheduled checks: snapshot checks are optional, and a present snapshot is read as documented in checks.py."""
import asyncio
import json
import os
import sqlite3
import time

import checks


def test_missing_snapshots_mean_not_configured(tmp_path, monkeypatch):
    monkeypatch.setattr(checks, "STATUS_DIR", str(tmp_path))
    assert checks.check_backup() == []
    assert checks.check_disk() == []
    assert checks.check_kiwi() == []
    assert checks.check_offbox() == []


def test_disk_snapshot_is_read(tmp_path, monkeypatch):
    monkeypatch.setattr(checks, "STATUS_DIR", str(tmp_path))
    (tmp_path / "disk.json").write_text(json.dumps({
        "generated": time.time(),
        "cts": [{"vmid": 101, "name": "web", "used_gb": 9.5, "size_gb": 10, "used_pct": 95}],
        "thin_pools": [{"pool": "data", "data_pct": 10, "meta_pct": 5, "size_gb": 100}],
    }))
    items = {i["id"]: i for i in checks.check_disk()}
    assert items["disk:101"]["state"] == "FAIL"
    assert items["pool:data"]["state"] == "OK"


def test_stale_snapshot_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(checks, "STATUS_DIR", str(tmp_path))
    p = tmp_path / "kiwi.json"
    p.write_text(json.dumps({"generated": time.time() - 4 * 3600, "notes": 1, "embedded": 1, "missing": 0,
                             "coverage_pct": 100.0}))
    os.utime(p)
    [item] = checks.check_kiwi()
    assert item["state"] == "FAIL" and "old" in item["reason"]


def test_backup_snapshot_without_guests_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(checks, "STATUS_DIR", str(tmp_path))
    (tmp_path / "backup.json").write_text(json.dumps({"generated": time.time(), "jobs": [{"id": 1}], "guests": []}))
    [item] = checks.check_backup()
    assert item["state"] == "FAIL" and "no guests" in item["reason"]


def test_scheduler_survives_a_database_error_and_tries_again(monkeypatch):
    runs = []

    def run(names):
        runs.append(names[0])
        if len(runs) == 1:
            raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(checks, "run", run)
    monkeypatch.setattr(checks, "CHECKS", {"disk": (None, 3600), "tls": (None, 3600)})
    real_sleep = asyncio.sleep

    async def few_minutes():
        monkeypatch.setattr(checks.asyncio, "sleep", lambda _s: real_sleep(0.01))
        task = asyncio.create_task(checks.scheduler())
        await real_sleep(0.3)
        assert not task.done()
        task.cancel()

    asyncio.run(few_minutes())
    assert runs == ["disk", "tls", "disk"], "the failed check runs again, the stored one waits for its interval"
