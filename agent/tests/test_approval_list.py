"""The approval list: every tool that changes something must stop for a human Approve, and guests must not get it."""
import ast
import json
import re
from pathlib import Path

import pytest
from strands import Agent
from strands.models import Model

import ops_tools as o

AGENT_DIR = Path(o.__file__).parent

# Written out by hand on purpose: adding a tool that changes state must be a visible change to this list.
EXPECTED_GATED = {
    "prom_config_set", "prom_reload",
    "obs_config_set", "obs_config_rollback", "obs_container_restart",
    "grafana_dashboard_upsert", "grafana_dashboard_delete",
    "grafana_datasource_upsert", "grafana_datasource_delete",
    "grafana_alert_rule_upsert", "grafana_alert_rule_delete",
    "grafana_silence_create", "grafana_silence_expire",
    "grafana_user_admin",
    "wazuh_restart_agent", "wazuh_manager_restart",
    "kb_save",
}

MUTATING_METHODS = {"POST", "PUT", "DELETE", "PATCH"}
MUTATING_HELPERS = {"_oper_put", "_oper_post_json", "post_silence"}


def _mutating_tools_in_source() -> set[str]:
    """Tools in ops_tools.py whose body sends a POST/PUT/DELETE/PATCH or calls a write helper."""
    tree = ast.parse((AGENT_DIR / "ops_tools.py").read_text())
    found = set()
    for fn in tree.body:
        if not isinstance(fn, ast.FunctionDef):
            continue
        if not any(isinstance(d, ast.Name) and d.id == "tool" for d in fn.decorator_list):
            continue
        for node in ast.walk(fn):
            if isinstance(node, ast.Constant) and node.value in MUTATING_METHODS:
                found.add(fn.name)
            if isinstance(node, ast.Name) and node.id in MUTATING_HELPERS:
                found.add(fn.name)
    return found


def test_destructive_list_is_exactly_the_expected_set():
    assert o.DESTRUCTIVE == EXPECTED_GATED


def test_alert_silence_creation_needs_approval():
    assert "grafana_silence_create" in o.DESTRUCTIVE


def test_every_tool_that_writes_to_a_backend_is_gated():
    writers = _mutating_tools_in_source()
    assert writers, "the source scan found no writing tools; the scan itself is broken"
    assert writers - o.DESTRUCTIVE == set()


def test_no_read_only_tool_is_gated_by_mistake():
    ops_names = {t.tool_name for t in o.OPS_TOOLS}
    assert (o.DESTRUCTIVE & ops_names) == _mutating_tools_in_source()


def test_approval_behaviours_interrupt_every_gated_tool():
    behaviours = o.approval_tool_behaviors()
    assert set(behaviours) == o.DESTRUCTIVE
    assert all(b.interrupt_on_call for b in behaviours.values())


def test_every_gated_tool_has_a_plain_english_line_on_the_card():
    card = AGENT_DIR.parent / "ui/apps/app/src/components/generative-ui/approval-text.ts"
    what = card.read_text().split("const WHAT", 1)[1].split("\n};", 1)[0]
    described = set(re.findall(r"^  (\w+): \(", what, re.M))
    assert o.DESTRUCTIVE - described == set()


class _CallOnce(Model):
    """A fake model: first turn calls one tool, second turn repeats the tool result as text."""

    def __init__(self, name):
        self.name, self.turn = name, 0

    def update_config(self, **k):
        pass

    def get_config(self):
        return {}

    async def structured_output(self, *a, **k):
        raise NotImplementedError

    async def stream(self, messages, tool_specs=None, system_prompt=None, **k):
        self.turn += 1
        yield {"messageStart": {"role": "assistant"}}
        if self.turn == 1:
            yield {"contentBlockStart": {"start": {"toolUse": {"toolUseId": "t1", "name": self.name}}}}
            yield {"contentBlockDelta": {"delta": {"toolUse": {"input": "{}"}}}}
            yield {"contentBlockStop": {}}
            yield {"messageStop": {"stopReason": "tool_use"}}
        else:
            result = messages[-1]["content"][0].get("toolResult", {})
            yield {"contentBlockDelta": {"delta": {"text": json.dumps(result.get("content"))}}}
            yield {"contentBlockStop": {}}
            yield {"messageStop": {"stopReason": "end_turn"}}


@pytest.mark.parametrize("name", sorted(o.DESTRUCTIVE - o.APP_TOOLS))
def test_hook_stops_each_gated_tool_and_decline_runs_nothing(name, no_backend):
    agent = Agent(model=_CallOnce(name), tools=o.OPS_TOOLS, hooks=[o.ApprovalHook()], callback_handler=None)
    first = agent("do it")
    assert first.stop_reason == "interrupt"
    assert [i.reason["tool_name"] for i in first.interrupts] == [name]
    after = agent([{"interruptResponse": {"interruptId": first.interrupts[0].id, "response": {"approved": False}}}])
    assert f"User declined '{name}'" in str(after)
    assert no_backend == []


def test_hook_does_not_stop_a_read_only_tool(no_backend):
    agent = Agent(model=_CallOnce("prom_alerts"), tools=o.OPS_TOOLS, hooks=[o.ApprovalHook()], callback_handler=None)
    result = agent("show alerts")
    assert result.stop_reason == "end_turn"
    assert not result.interrupts
    assert len(no_backend) == 1  # it did try to read, which is fine for a read-only tool
