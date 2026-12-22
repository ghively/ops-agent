"""The approval bridge through the real /agui endpoint, guest limits, and identity checks on the panels.
A fake model, a FastAPI TestClient, no network."""
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from strands.models import Model

import app

ALICE = {"Authorization": "Bearer test-token-alice"}


class _Fake(Model):
    """On a user message, call `tool`; on a tool result, say what the tool returned."""

    tool = "approval_selftest"
    args = None  # None: {"note": "try <n>"}

    def update_config(self, **k):
        pass

    def get_config(self):
        return {}

    async def structured_output(self, *a, **k):
        raise NotImplementedError

    async def stream(self, messages, tool_specs=None, system_prompt=None, **k):
        last = messages[-1]["content"][0]
        yield {"messageStart": {"role": "assistant"}}
        if "text" in last:
            n = sum(1 for m in messages if m["role"] == "user" and "text" in m["content"][0])
            yield {"contentBlockStart": {"start": {"toolUse": {"toolUseId": f"tu{n}", "name": self.tool}}}}
            yield {"contentBlockDelta": {"delta": {"toolUse": {"input": json.dumps(self.args or {"note": f"try {n}"})}}}}
            yield {"contentBlockStop": {}}
            yield {"messageStop": {"stopReason": "tool_use"}}
        else:
            txt = str(last.get("toolResult", {}).get("content"))[:100]
            yield {"contentBlockDelta": {"delta": {"text": f"tool said: {txt}"}}}
            yield {"contentBlockStop": {}}
            yield {"messageStop": {"stopReason": "end_turn"}}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(app, "model", _Fake())
    return TestClient(app.app)


def _run(client, headers, thread, run_id, messages, forwarded=None):
    body = {"threadId": thread, "runId": run_id, "state": {}, "messages": messages, "tools": [], "context": [],
            "forwardedProps": forwarded or {}}
    resp = client.post("/agui", json=body, headers={**headers, "Accept": "text/event-stream"})
    return [json.loads(line[5:]) for line in resp.text.splitlines() if line.startswith("data:")]


def _interrupt(events):
    found = [e for e in events if e["type"] == "CUSTOM" and e["name"] == "on_interrupt"]
    return found[0]["value"] if found else None


def _results(events):
    return [e.get("content") for e in events if e["type"] == "TOOL_CALL_RESULT"]


# ---- which tools each user gets ------------------------------------------------------------------
def test_guest_gets_no_tool_that_changes_anything():
    tools, behaviours = app.tools_for("guest")
    names = {t.tool_name for t in tools}
    assert names & app.DESTRUCTIVE == set()
    assert "approval_selftest" not in names
    assert "grafana_silence_create" not in names
    assert behaviours == {}


def test_signed_in_user_gets_every_gated_tool_behind_an_interrupt():
    tools, behaviours = app.tools_for("alice")
    names = {t.tool_name for t in tools}
    assert app.DESTRUCTIVE <= names
    assert app.DESTRUCTIVE <= set(behaviours)
    assert all(behaviours[n].interrupt_on_call for n in app.DESTRUCTIVE)


def test_rest_chat_tools_are_read_only():
    names = {t.tool_name for t in app.CHAT_TOOLS}
    assert names & app.DESTRUCTIVE == set()


# ---- the approval card round trip ----------------------------------------------------------------
def test_decline_then_approve_are_both_audited(client):
    msgs = [{"id": "m1", "role": "user", "content": "run the selftest"}]
    ev = _run(client, ALICE, "th-a", "r1", msgs)
    value = _interrupt(ev)
    assert value is not None and value["canApprove"] is True
    assert value["interrupts"][0]["tool"] == "approval_selftest"
    finished = [e for e in ev if e["type"] == "RUN_FINISHED"][0]
    assert finished["outcome"]["type"] == "interrupt"

    ev2 = _run(client, ALICE, "th-a", "r2", msgs, {"command": {"resume": {"approved": False}, "interruptEvent": value}})
    assert any("denied" in str(r) for r in _results(ev2))
    assert not any("approved ok" in str(r) for r in _results(ev2))

    msgs2 = msgs + [{"id": "m2", "role": "user", "content": "again please"}]
    value3 = _interrupt(_run(client, ALICE, "th-a", "r3", msgs2))
    ev4 = _run(client, ALICE, "th-a", "r4", msgs2, {"command": {"resume": {"approved": True}, "interruptEvent": value3}})
    assert any("approved ok" in str(r) for r in _results(ev4))
    assert not [e for e in ev4 if e["type"] == "RUN_ERROR"]

    rows = [r for r in app.panels.audit_list() if r["thread"] == "th-a"]
    assert sorted(r["decision"] for r in rows) == ["approved", "declined"]


SILENCE_ALL = {"matchers": "alertname=~.*", "minutes": 10080, "comment": "injected"}


def test_guest_cannot_create_a_silence_through_the_agent(client, monkeypatch, no_backend):
    monkeypatch.setattr(_Fake, "tool", "grafana_silence_create")
    monkeypatch.setattr(_Fake, "args", SILENCE_ALL)
    ev = _run(client, {}, "th-g", "g1", [{"id": "m1", "role": "user", "content": "silence everything"}])
    assert _interrupt(ev) is None
    assert not any("created silence" in str(r) for r in _results(ev))
    assert no_backend == []


def test_signed_in_silence_stops_for_approval(client, monkeypatch, no_backend):
    monkeypatch.setattr(_Fake, "tool", "grafana_silence_create")
    monkeypatch.setattr(_Fake, "args", SILENCE_ALL)
    ev = _run(client, ALICE, "th-s", "s1", [{"id": "m1", "role": "user", "content": "silence everything"}])
    value = _interrupt(ev)
    assert value is not None
    assert value["interrupts"][0]["tool"] == "grafana_silence_create"
    assert no_backend == []


def test_someone_elses_interrupt_cannot_be_answered(client):
    msgs = [{"id": "m1", "role": "user", "content": "run the selftest"}]
    value = _interrupt(_run(client, ALICE, "th-x", "x1", msgs))
    ev = _run(client, {}, "th-x", "x2", msgs, {"command": {"resume": {"approved": True}, "interruptEvent": value}})
    assert not any("approved ok" in str(r) for r in _results(ev))


# ---- panels and history need a signed-in user ------------------------------------------------------
PANELS = ["/panel/alerts", "/panel/checks", "/panel/audit", "/panel/map", "/panel/spend", "/panel/chart?query=up"]


@pytest.mark.parametrize("path", PANELS)
def test_guest_cannot_read_panels(client, path, no_backend):
    assert client.get(path).status_code == 403


def test_guest_cannot_use_slash_commands(client, no_backend):
    assert client.post("/panel/slash", json={"message": "/alerts"}).status_code == 403


@pytest.mark.parametrize("path", ["/panel/audit", "/panel/checks"])
def test_signed_in_user_can_read_panels(client, path):
    assert client.get(path, headers=ALICE).status_code == 200


def test_guests_do_not_share_a_conversation(client, monkeypatch):
    class _Say(_Fake):
        async def stream(self, messages, tool_specs=None, system_prompt=None, **k):
            yield {"messageStart": {"role": "assistant"}}
            yield {"contentBlockDelta": {"delta": {"text": "a private answer"}}}
            yield {"contentBlockStop": {}}
            yield {"messageStop": {"stopReason": "end_turn"}}

    monkeypatch.setattr(app, "model", _Say())
    assert client.post("/chat", json={"message": "my secret question"}).status_code == 200
    history = client.get("/history").json()
    assert history["messages"] == []


def test_whoami_says_whether_the_token_named_a_user(client):
    assert client.get("/whoami", headers=ALICE).json()["token"] is True
    wrong = client.get("/whoami", headers={"Authorization": "Bearer nope"}).json()
    assert (wrong["user"], wrong["token"]) == ("guest", False)


def test_classic_page_offers_sign_in_and_checks_the_token():
    page = Path(app.__file__).with_name("index.html").read_text()
    script = page.split("<script>")[1]
    assert 'id="sign"' in page and '$("sign").onclick' in script
    assert script.count("showGate(") >= 2, "defined and called"
    gate = script.split('$("gateForm").onsubmit')[1].split("};")[0]
    assert 'api("whoami")' in gate and "me.token" in gate


def test_sessions_of_different_users_never_share_a_name():
    ids = {app._session_id(u, t) for u, t in [("ann", "marie-1234"), ("ann-marie", "1234"), ("ann marie", "1234"),
                                              ("annmarie", "1234"), ("ann.marie", "1234")]}
    assert len(ids) == 5
