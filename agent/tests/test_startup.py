"""The agent and the sidecar must not start with a published template value as a token, and must start with a filled-in one."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]


def _template(*names) -> dict[str, str]:
    env = {}
    for name in names:
        for line in (REPO / "config" / name).read_text().splitlines():
            if line and not line.startswith("#") and "=" in line:
                key, _, value = line.partition("=")
                env[key] = value
    return env


def _start(cwd, module, tmp_path, **env):
    base = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "PYTHONPATH", "PYTHONDONTWRITEBYTECODE")}
    return subprocess.run([sys.executable, "-c", f"import {module}"], cwd=REPO / cwd, capture_output=True, text=True,
                          timeout=120, env={**base, "SESSION_DIR": str(tmp_path), **env})


def _agent_env(tmp_path, **changes):
    env = _template("agent/agent.env.example", "agent/ops.env.example")
    return {**env, "SESSION_DIR": str(tmp_path), "SERVICE_MAP_FILE": "", **changes}


def test_agent_starts_from_the_templates_with_no_token_users(tmp_path):
    env = _agent_env(tmp_path)
    assert env["AGENT_USERS"] == "" and env["ALERT_WEBHOOK_TOKEN"] == ""
    done = _start("agent", "app", tmp_path, **env)
    assert done.returncode == 0, done.stderr


def test_agent_starts_with_real_tokens(tmp_path):
    done = _start("agent", "app", tmp_path, **_agent_env(tmp_path, AGENT_USERS="alice:x9Kq,bob:7fTz", ALERT_WEBHOOK_TOKEN="a1b2"))
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize("change", [{"AGENT_USERS": "alice:CHANGE_ME_token1"}, {"AGENT_USERS": "alice:x9Kq,bob:CHANGE_ME_token2"},
                                    {"ALERT_WEBHOOK_TOKEN": "CHANGE_ME"}])
def test_agent_refuses_placeholder_tokens(tmp_path, change):
    done = _start("agent", "app", tmp_path, **_agent_env(tmp_path, **change))
    assert done.returncode == 1
    assert next(iter(change)) in done.stderr and "placeholder" in done.stderr


@pytest.mark.parametrize("name", ["mon", "wazuh"])
def test_sidecar_refuses_its_template_and_starts_with_a_real_token(tmp_path, name):
    env = _template(f"obs/obs-operator.{name}.env.example")
    for token in (env["OBS_OPERATOR_TOKEN"], "", " "):
        done = _start("obs-operator", "obs_operator", tmp_path, **{**env, "OBS_OPERATOR_TOKEN": token})
        assert done.returncode == 1 and "OBS_OPERATOR_TOKEN" in done.stderr
    done = _start("obs-operator", "obs_operator", tmp_path, **{**env, "OBS_OPERATOR_TOKEN": "x9Kq"})
    assert done.returncode == 0, done.stderr
