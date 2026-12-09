"""Regression tests for the security review: every approval is audited, the panel Silence button is narrow and
refuses cross-site requests, guests see only the knowledge bases, and Tailscale identity needs an explicit mapping."""
import pytest
from starlette.requests import Request

import app
import ops_tools
import panels
from tests.test_agui import ALICE, _interrupt, _results, _run, client  # noqa: F401  (client is a fixture)


def _native_resume(client, headers, thread, run_id, messages, interrupt_id, approved=True):  # noqa: F811
    body = {"threadId": thread, "runId": run_id, "state": {}, "messages": messages, "tools": [], "context": [],
            "forwardedProps": {},
            "resume": [{"interruptId": interrupt_id, "status": "resolved", "payload": {"approved": approved}}]}
    resp = client.post("/agui", json=body, headers={**headers, "Accept": "text/event-stream"})
    import json
    return [json.loads(line[5:]) for line in resp.text.splitlines() if line.startswith("data:")]


# ---- finding 3: a native AG-UI resume must not skip the audit log -----------------------------------
def test_native_resume_is_audited(client):  # noqa: F811
    msgs = [{"id": "m1", "role": "user", "content": "run the selftest"}]
    value = _interrupt(_run(client, ALICE, "th-native", "n1", msgs))
    ev = _native_resume(client, ALICE, "th-native", "n2", msgs, value["interrupts"][0]["id"])
    assert any("approved ok" in str(r) for r in _results(ev))
    rows = [r for r in app.panels.audit_list() if r["thread"] == "th-native"]
    assert [r["decision"] for r in rows] == ["approved"]
    assert "approved ok" in (rows[0]["result"] or "")


def test_native_resume_of_someone_elses_interrupt_is_dropped(client):  # noqa: F811
    msgs = [{"id": "m1", "role": "user", "content": "run the selftest"}]
    value = _interrupt(_run(client, ALICE, "th-native-x", "x1", msgs))
    ev = _native_resume(client, {}, "th-native-x", "x2", msgs, value["interrupts"][0]["id"])
    assert not any("approved ok" in str(r) for r in _results(ev))
    assert [r for r in app.panels.audit_list() if r["thread"] == "th-native-x"] == []


def test_forged_native_resume_runs_nothing(client):  # noqa: F811
    msgs = [{"id": "m1", "role": "user", "content": "run the selftest"}]
    _run(client, ALICE, "th-forged", "f1", msgs)
    ev = _native_resume(client, ALICE, "th-forged", "f2", msgs, "not-a-pending-interrupt")
    assert not any("approved ok" in str(r) for r in _results(ev))


# ---- finding 1: the panel Silence button ---------------------------------------------------------------
@pytest.fixture
def posted(monkeypatch):
    sent = []

    def fake_base(alertmanager):
        def call(method, path, body=None):
            sent.append((method, path, body))
            return {"silenceID": "s1"}
        return call

    monkeypatch.setattr(ops_tools, "_am_base", fake_base)
    return sent


@pytest.mark.parametrize("value", ["~.*", "=~.*", "!=x", "a,b", ".*\"", " x", "a=b", "x\\y"])
def test_panel_silence_refuses_operator_characters(posted, value):
    with pytest.raises(ValueError):
        panels.silence("alice", "grafana", {"alertname": value}, 60)
    assert posted == []


def test_panel_silence_is_exact_match_and_short(posted):
    text = panels.silence("alice", "prometheus", {"alertname": "InstanceDown", "instance": "10.0.0.5:9100"}, 10080)
    assert text.startswith("created silence")
    (_, _, body), = posted
    assert all(m["isRegex"] is False and m["isEqual"] is True for m in body["matchers"])
    from datetime import datetime
    length = datetime.fromisoformat(body["endsAt"]) - datetime.fromisoformat(body["startsAt"])
    assert length.total_seconds() <= panels.PANEL_SILENCE_MAX_MINUTES * 60
    row = [r for r in panels.audit_list() if r["tool"] == "grafana_silence_create"][0]
    assert row["user"] == "alice" and "panel button" in row["decision"]


def test_panel_silence_refuses_unknown_labels(posted):
    with pytest.raises(ValueError):
        panels.silence("alice", "grafana", {"alertname": "X", "severity": "critical"}, 60)


@pytest.mark.parametrize("ctype", [None, "text/plain", "application/x-www-form-urlencoded", "multipart/form-data"])
def test_cross_site_style_posts_are_refused(client, posted, ctype):  # noqa: F811
    headers = {**ALICE, **({"Content-Type": ctype} if ctype else {})}
    body = b'{"alertmanager": "grafana", "matchers": {"alertname": "X"}}'
    resp = client.post("/panel/silence", content=body, headers=headers)
    assert resp.status_code == 415
    assert posted == []


def test_panel_silence_with_json_works(client, posted):  # noqa: F811
    resp = client.post("/panel/silence", json={"alertmanager": "grafana", "matchers": {"alertname": "X"}}, headers=ALICE)
    assert resp.status_code == 200
    resp = client.post("/panel/silence", json={"alertmanager": "grafana", "matchers": {"alertname": "~.*"}}, headers=ALICE)
    assert resp.status_code == 400
    assert len(posted) == 1


# ---- finding 2: guests get only the knowledge bases and the up/down check ------------------------------------
GUEST_ALLOWED = {"kb_search", "kb_read", "service_status"} | {t.tool_name for t in app.MLWIKI_TOOLS}


def test_guest_agui_tools_are_knowledge_and_status_only():
    tools, behaviours = app.tools_for("guest")
    assert {t.tool_name for t in tools} == GUEST_ALLOWED
    assert behaviours == {}


@pytest.mark.parametrize("name", ["loki_query", "obs_container_logs", "wazuh_alerts", "wazuh_config_get",
                                  "prom_config_get", "grafana_users_list", "prom_query", "obs_config_get"])
def test_guest_cannot_read_logs_configs_or_users(name):
    assert name not in {t.tool_name for t in app.tools_for("guest")[0]}
    assert name not in {t.tool_name for t in app.chat_tools_for("guest")}


def test_signed_in_rest_chat_keeps_read_only_ops():
    names = {t.tool_name for t in app.chat_tools_for("alice")}
    assert "loki_query" in names and not names & app.DESTRUCTIVE


# ---- finding 5: Tailscale identity -----------------------------------------------------------------------------
def _req(login, peer="10.9.0.2"):
    headers = [(b"tailscale-user-login", login.encode())] if login else []
    return Request({"type": "http", "method": "GET", "path": "/", "headers": headers, "client": (peer, 1234),
                    "query_string": b""})


@pytest.fixture
def tailscale(monkeypatch):
    monkeypatch.setattr(app, "TS_HEADER_PEERS", {"10.9.0.2"})
    monkeypatch.setattr(app, "TS_USERS", {"alice@example.com": "alice"})


def test_mapped_full_login_is_a_user(tailscale):
    assert app.user_of(_req("Alice@Example.com")) == "alice"


@pytest.mark.parametrize("login", ["alice@example.org", "bob@example.com", "alice"])
def test_unmapped_login_is_a_guest(tailscale, login):
    assert app.user_of(_req(login)) == "guest"


def test_header_from_another_peer_is_ignored(tailscale):
    assert app.user_of(_req("alice@example.com", peer="10.9.0.99")) == "guest"
