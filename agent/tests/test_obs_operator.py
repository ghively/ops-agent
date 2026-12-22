"""The obs-operator sidecar against a throwaway git repo: no Docker, no systemd, no Prometheus."""
import importlib.util
import subprocess
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parents[2] / "obs-operator/obs_operator.py"


def _load(monkeypatch, tmp_path, **env):
    monkeypatch.setenv("OBS_OPERATOR_TOKEN", "test-sidecar-token")
    monkeypatch.delenv("OBS_BIND", raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    spec = importlib.util.spec_from_file_location("obs_operator_under_test", SOURCE)
    op = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(op)
    op.STACK, op.STAGING, op.BACKUPS = str(tmp_path), f"{tmp_path}/.staging", f"{tmp_path}/backups"
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    for kind in op.KINDS.values():
        kind["path"] = f"{tmp_path}/{Path(kind['path']).name}"
        kind["validate"] = lambda cand: (0, "ok")
    return op


@pytest.fixture
def op(monkeypatch, tmp_path):
    op = _load(monkeypatch, tmp_path)
    for kind in op.KINDS.values():
        kind["apply"] = lambda: (True, "applied")
    return op


def _live(op, kind="prometheus"):
    return Path(op.KINDS[kind]["path"]).read_text()


# ---- where the stack listens ---------------------------------------------------------------------------
@pytest.mark.parametrize("bind,host", [("", "127.0.0.1"), ("0.0.0.0", "127.0.0.1"), ("10.0.0.10", "10.0.0.10")])
def test_changes_are_applied_at_the_address_the_stack_is_published_on(monkeypatch, tmp_path, bind, host):
    op = _load(monkeypatch, tmp_path, OBS_BIND=bind)
    asked = []
    monkeypatch.setattr(op, "http", lambda url, *a, **k: (asked.append(url), (200, ""))[1])
    monkeypatch.setattr(op, "sh", lambda cmd, *a, **k: (0, ""))
    for kind in ("prometheus", "rules", "alertmanager", "loki"):
        assert op.set_config(kind, "a: 1\n", "x")[1]["ok"]
    assert asked == [f"http://{host}:9090/-/reload"] * 2 + [f"http://{host}:9093/-/reload", f"http://{host}:3100/ready"]


# ---- reload result ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("status,ok", [(200, True), (500, False), (0, False)])
def test_prometheus_reload_is_judged_by_its_own_answer(monkeypatch, tmp_path, status, ok):
    op = _load(monkeypatch, tmp_path)
    # Any follow-up query answers "no data", as on a Prometheus that does not scrape itself.
    monkeypatch.setattr(op, "http", lambda url, *a, **k: (status, "why") if url.endswith("/-/reload")
                        else (200, '{"data": {"result": []}}'))
    code, res = op.set_config("prometheus", "a: 1\n", "x")
    assert (code == 200, res["ok"]) == (ok, ok)
    assert _live(op) == ("a: 1\n" if ok else "")


def test_a_step_that_times_out_restores_the_old_file(op, monkeypatch):
    op.set_config("loki", "old: 1\n", "old")
    op.KINDS["loki"]["apply"] = lambda: (op.sh(["sleep", "5"], timeout=0.1)[0] == 0, "x")
    code, res = op.set_config("loki", "new: 1\n", "new")
    assert code == 500 and res["stage"] == "apply"
    assert _live(op, "loki") == "old: 1\n"


# ---- overlapping requests ----------------------------------------------------------------------------------
def test_overlapping_changes_are_each_validated_with_their_own_file(op):
    def check(cand):
        time.sleep(0.2)
        return (1, "bad") if "INVALID" in Path(cand).read_text() else (0, "ok")

    op.KINDS["prometheus"]["validate"] = check
    done = {}

    def change(text):
        done[text] = op.set_config("prometheus", text, text.strip())[1]["ok"]

    first, second = (threading.Thread(target=change, args=(t,)) for t in ("INVALID\n", "good\n"))
    first.start()
    time.sleep(0.05)
    second.start()
    first.join()
    second.join()
    assert done == {"INVALID\n": False, "good\n": True}
    assert _live(op) == "good\n"
    assert "INVALID" not in op.history("prometheus")
    assert list(Path(op.STAGING).iterdir()) == []


# ---- rollback --------------------------------------------------------------------------------------------------
def test_each_rollback_goes_one_version_further_back(op):
    for v in ("v1", "v2", "v3"):
        op.set_config("prometheus", f"{v}: 1\n", v)
    seen = []
    for _ in range(3):
        code, _res = op.rollback("prometheus")
        seen.append((code, _live(op).strip()))
    assert seen == [(200, "v2: 1"), (200, "v1: 1"), (409, "v1: 1")]


def test_a_change_after_a_rollback_rolls_back_to_the_restored_version(op):
    for v in ("v1", "v2", "v3"):
        op.set_config("prometheus", f"{v}: 1\n", v)
    op.rollback("prometheus")
    op.set_config("prometheus", "v4: 1\n", "v4")
    op.rollback("prometheus")
    assert _live(op) == "v2: 1\n"


def test_rollback_restores_the_file_byte_for_byte(op):
    text = "  a: 1\n  b: 2\n\n"
    op.set_config("prometheus", text, "indented")
    op.set_config("prometheus", "c: 1\n", "next")
    op.rollback("prometheus")
    assert _live(op) == text


# ---- log filter --------------------------------------------------------------------------------------------------
@pytest.fixture
def served(op, monkeypatch):
    monkeypatch.setattr(op, "sh", lambda cmd, *a, **k: (0, "level=ERROR disk\nlevel=info fine\n" + "a" * 40 + "!"))
    server = ThreadingHTTPServer(("127.0.0.1", 0), op.H)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def get(path):
        req = urllib.request.Request(f"http://127.0.0.1:{server.server_port}{path}",
                                     headers={"Authorization": "Bearer test-sidecar-token"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    yield get
    server.shutdown()
    server.server_close()


def test_log_filter_is_a_case_insensitive_regex(served):
    assert served("/logs/prometheus?grep=error%7Cwarn") == (200, "level=ERROR disk")
    assert served("/logs/prometheus?grep=nothing-here") == (200, "")
    code, body = served("/logs/prometheus?grep=%28")
    assert code == 400 and "bad grep pattern" in body


def test_a_slow_log_filter_is_stopped_and_does_not_block_the_sidecar(served):
    out = {}
    slow = threading.Thread(target=lambda: out.update(slow=served("/logs/prometheus?grep=%28a%2B%29%2B%24")))
    start = time.monotonic()
    slow.start()
    time.sleep(0.5)
    asked = time.monotonic()
    assert served("/health")[0] == 200
    assert time.monotonic() - asked < 1
    slow.join()
    assert time.monotonic() - start < 10
    assert out["slow"][0] == 400 and "took longer" in out["slow"][1]
