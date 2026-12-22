"""Regression tests for the security review: every approval is audited, the panel Silence button goes through the
approval card, state-changing posts refuse cross-site requests, guests see only the knowledge bases, and Tailscale identity needs an explicit mapping."""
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


def _resume(interrupt_id, thread, user):
    from ag_ui.core import RunAgentInput
    run = RunAgentInput(threadId=thread, runId="r", state={}, messages=[], tools=[], context=[], forwardedProps={
        "command": {"resume": {"approved": True}, "interruptEvent": {"interrupts": [{"id": interrupt_id}]}}})
    return [e.payload["approved"] for e in app._resume_entries(run, user)[0]]


def test_another_user_cannot_use_up_a_pending_card():
    panels.record_pending("int-mine", "alice", "th-mine", "prom_reload", {}, "tc-mine")
    assert _resume("int-mine", "th-mine", "bob") == []
    assert _resume("int-mine", "th-other", "alice") == []
    assert _resume("int-mine", "th-mine", "alice") == [True]
    assert _resume("int-mine", "th-mine", "alice") == [], "a card is answered once"


def test_an_old_card_counts_as_a_decline(monkeypatch):
    panels.record_pending("int-old", "alice", "th-old", "prom_reload", {}, "tc-old")
    later = app.time.time() + panels.PENDING_MAX_AGE + 60
    monkeypatch.setattr(app.time, "time", lambda: later)
    assert _resume("int-old", "th-old", "alice") == [False]
    [row] = [r for r in panels.audit_list() if r["thread"] == "th-old"]
    assert row["decision"] == "declined (the card was too old)"


# ---- whole-file changes and new accounts -------------------------------------------------------------------
@pytest.fixture
def sidecar(monkeypatch):
    """A config file of the size the test sets; records what is written back."""
    state = {"file": "", "written": []}

    def oper(method, path, *a, **k):
        assert method == "GET"
        return state["file"]

    def put(req, timeout=0):
        import io
        state["written"].append(req.data.decode())
        return io.BytesIO(b'{"ok": true}')

    monkeypatch.setattr(ops_tools, "OPER", "http://sidecar.invalid")
    monkeypatch.setattr(ops_tools, "_oper", oper)
    monkeypatch.setattr(ops_tools.urllib.request, "urlopen", put)
    return state


def test_a_config_is_read_whole(sidecar):
    sidecar["file"] = "scrape_configs:\n" + "".join(f"  - job_name: job{i}  # {'x' * 50}\n" for i in range(150))
    assert len(sidecar["file"]) > 10000
    assert ops_tools.prom_config_get() == sidecar["file"]
    assert ops_tools.obs_config_get("prometheus") == sidecar["file"]
    assert ops_tools.obs_config_set("prometheus", "a: 1\n", "x").startswith("OK")
    assert sidecar["written"] == ["a: 1\n"]


def test_a_config_too_large_to_show_cannot_be_replaced(sidecar):
    sidecar["file"] = "x" * (ops_tools.EDIT_MAX + 1)
    assert "too large to change from here" in ops_tools.obs_config_get("rules")
    for answer in (ops_tools.obs_config_set("rules", "a: 1\n", "x"), ops_tools.prom_config_set("a: 1\n", "x")):
        assert answer.startswith("error: nothing changed")
    assert sidecar["written"] == []


def test_a_dashboard_too_large_to_show_cannot_be_replaced(monkeypatch):
    size, sent = {"n": ops_tools.EDIT_MAX}, []

    def grafana(method, path, body=None, admin=False):
        if method == "GET":
            if path.endswith("/new"):
                raise ops_tools.OpsError("HTTP 404: Dashboard not found")
            return {"dashboard": {"uid": "big", "title": "x" * size["n"]}, "meta": {}}
        sent.append(body)
        return {"uid": body["dashboard"]["uid"], "version": 1}

    monkeypatch.setattr(ops_tools, "_g", grafana)
    assert "too large to change from here" in ops_tools.grafana_dashboard_get("big", full_json=True)
    assert ops_tools.grafana_dashboard_upsert('{"uid": "big", "title": "small"}').startswith("error: nothing changed")
    assert sent == []
    size["n"] = 20000
    assert "cut at" not in ops_tools.grafana_dashboard_get("big", full_json=True)
    assert ops_tools.grafana_dashboard_upsert('{"uid": "big", "title": "t"}').startswith("saved dashboard")
    assert ops_tools.grafana_dashboard_upsert('{"uid": "new", "title": "t"}').startswith("saved dashboard")


def test_a_new_grafana_password_is_never_returned_or_stored(monkeypatch):
    sent = {}

    def grafana(method, path, body=None, admin=False):
        sent.update(body or {})
        return {"id": 7}

    monkeypatch.setattr(ops_tools, "_g", grafana)
    result = ops_tools.grafana_user_admin("create_user", login="bob")
    assert len(sent["password"]) >= 24 and sent["password"] not in result
    assert "created bob" in result


def test_passwords_in_older_audit_rows_are_removed_at_start():
    panels.audit_add("alice", "th-pw", "grafana_user_admin", {}, "approved", tool_call_id="tc-pw")
    panels.audit_result("tc-pw", "created bob (id=7); one-time password: abc-DEF_123 (ask them to change it)")
    panels.init_db()
    [row] = [r for r in panels.audit_list() if r["thread"] == "th-pw"]
    assert row["result"] == "created bob (id=7); one-time password: [removed] (ask them to change it)"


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
def test_silence_request_refuses_operator_characters(posted, value):
    with pytest.raises(ValueError):
        panels.silence_prompt("grafana", {"alertname": value}, 60)
    assert posted == []


def test_silence_request_is_exact_match_and_short(posted):
    text = panels.silence_prompt("prometheus", {"alertname": "InstanceDown", "instance": "10.0.0.5:9100"}, 10080, "InstanceDown")
    assert "grafana_silence_create" in text
    assert 'matchers "alertname=InstanceDown,instance=10.0.0.5:9100"' in text
    assert f"minutes {panels.PANEL_SILENCE_MAX_MINUTES}" in text and 'alertmanager "prometheus"' in text
    assert posted == [], "building the request sends nothing"


def test_silence_request_refuses_unknown_labels(posted):
    with pytest.raises(ValueError):
        panels.silence_prompt("grafana", {"alertname": "X", "severity": "critical"}, 60)
    assert posted == []


def test_panel_has_no_way_to_silence_without_the_card():
    assert not hasattr(panels, "silence"), "the direct, card-less silence is gone"


def test_alert_items_carry_the_silence_request():
    item = panels._with_silence_prompt(panels._am_item(
        {"labels": {"alertname": "InstanceDown", "instance": "10.0.0.5:9100"}, "fingerprint": "f1"}, "alertmanager"))
    assert "grafana_silence_create" in item["silence_prompt"] and "minutes 60" in item["silence_prompt"]
    odd = panels._with_silence_prompt(panels._am_item({"labels": {"alertname": "a,b"}, "fingerprint": "f2"}, "alertmanager"))
    assert odd["silence_prompt"] is None


def test_silence_button_request_stops_at_the_approval_card(client, posted, monkeypatch):  # noqa: F811
    """The whole path of a click: the button's request reaches the agent, the tool stops at the card, a decline
    sends nothing, an approval sends exactly one exact-match silence, and both decisions are audited."""
    import sys
    prompt = panels.silence_prompt("prometheus", {"alertname": "InstanceDown", "instance": "10.0.0.5:9100"}, 60, "InstanceDown")
    args = {"matchers": "alertname=InstanceDown,instance=10.0.0.5:9100", "minutes": 60,
            "comment": "silenced 60 min from the UI", "alertmanager": "prometheus"}
    # The scripted model can be loaded under two module names, and a user's agent keeps the one it was built with.
    for name in ("tests.test_agui", "test_agui"):
        fake = getattr(sys.modules.get(name), "_Fake", None)
        if fake is not None:
            monkeypatch.setattr(fake, "tool", "grafana_silence_create")
            monkeypatch.setattr(fake, "args", args)
    msgs = [{"id": "m1", "role": "user", "content": prompt}]
    value = _interrupt(_run(client, ALICE, "th-btn", "b1", msgs))
    assert value is not None and value["interrupts"][0]["tool"] == "grafana_silence_create"
    assert posted == [], "nothing is sent before a person decides"

    ev = _run(client, ALICE, "th-btn", "b2", msgs, {"command": {"resume": {"approved": False}, "interruptEvent": value}})
    assert any("denied" in str(r) for r in _results(ev))
    assert posted == [], "a decline sends nothing"

    msgs2 = msgs + [{"id": "m2", "role": "user", "content": prompt}]
    value2 = _interrupt(_run(client, ALICE, "th-btn", "b3", msgs2))
    ev = _run(client, ALICE, "th-btn", "b4", msgs2, {"command": {"resume": {"approved": True}, "interruptEvent": value2}})
    assert any("created silence" in str(r) for r in _results(ev))
    (_, _, body), = posted
    assert all(m["isRegex"] is False and m["isEqual"] is True for m in body["matchers"])
    rows = [r for r in panels.audit_list() if r["thread"] == "th-btn"]
    assert sorted(r["decision"] for r in rows) == ["approved", "declined"]
    assert not any("panel button" in r["decision"] for r in panels.audit_list())


@pytest.mark.parametrize("ctype", [None, "text/plain", "application/x-www-form-urlencoded", "multipart/form-data"])
def test_cross_site_style_posts_are_refused(client, posted, ctype):  # noqa: F811
    headers = {**ALICE, **({"Content-Type": ctype} if ctype else {})}
    body = b'{"alertmanager": "grafana", "matchers": {"alertname": "X"}}'
    resp = client.post("/panel/silence", content=body, headers=headers)
    assert resp.status_code == 415
    assert posted == []


# ---- host names (a page can point its own domain at this address) ------------------------------------------------
# ui/apps/app/src/__tests__/same-origin.test.ts checks the same names for the UI.
LOCAL_HOSTS = ["127.0.0.1:8080", "localhost:8080", "[::1]:8080", "10.0.0.25:8080", "agent:8080", "ops-host:8081",
               "ops-host.tail1234.ts.net:8081", "agent.ops.example.lan", "ops.local", "OPS.HOME.ARPA."]
PUBLIC_HOSTS = ["rebind.example.com:8080", "ts.net.example.com", "10.0.0.25.example.com", ""]


@pytest.mark.parametrize("host", LOCAL_HOSTS)
def test_loopback_tailscale_and_private_names_work_without_settings(client, host):  # noqa: F811
    assert client.get("/whoami", headers={"Host": host}).status_code == 200


@pytest.mark.parametrize("host", PUBLIC_HOSTS)
def test_unlisted_public_names_are_refused(client, monkeypatch, host):  # noqa: F811
    monkeypatch.setattr(app, "LAN_USER", "lan")
    monkeypatch.setattr(app, "LAN_NETS", [app.ipaddress.ip_network("10.0.0.0/24")])
    for path in ("/whoami", "/panel/audit", "/"):
        assert client.get(path, headers={"Host": host}).status_code == 403
    assert client.post("/agui", json={}, headers={"Host": host}).status_code == 403


def test_a_proxy_that_rewrites_host_is_judged_by_x_forwarded_host(client):  # noqa: F811
    headers = {"Host": "127.0.0.1:8080", "X-Forwarded-Host": "rebind.example.com"}
    assert client.get("/whoami", headers=headers).status_code == 403
    assert client.get("/whoami", headers={**headers, "X-Forwarded-Host": "ops.example.lan"}).status_code == 200


def test_listed_public_names_work(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(app, "ALLOWED_HOSTS", ("ops.example.com", ".corp.example.com"))
    seen = {h: client.get("/whoami", headers={"Host": h}).status_code
            for h in ("ops.example.com:443", "a.corp.example.com", "corp.example.com", "notops.example.com")}
    assert seen == {"ops.example.com:443": 200, "a.corp.example.com": 200, "corp.example.com": 403, "notops.example.com": 403}


def test_the_webhook_keeps_working_under_any_name(client, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ALERT_WEBHOOK_TOKEN", "hook")
    headers = {"Host": "agent.example.com:8080", "Authorization": "Bearer hook"}
    assert client.post("/alerts/webhook", json={"alerts": []}, headers=headers).status_code == 200
    assert client.post("/alerts/webhook", json={}, headers={**headers, "Authorization": "Bearer no"}).status_code == 401


def test_old_panel_silence_endpoint_is_retired_and_sends_nothing(client, posted):  # noqa: F811
    resp = client.post("/panel/silence", json={"alertmanager": "grafana", "matchers": {"alertname": "X"}}, headers=ALICE)
    assert resp.status_code == 410
    assert "approval card" in resp.json()["detail"]
    assert posted == []
    assert not [r for r in panels.audit_list() if "panel button" in r["decision"]]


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
