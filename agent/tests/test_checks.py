"""Scheduled checks: snapshot checks are optional, and a present snapshot is read as documented in checks.py."""
import json
import os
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
