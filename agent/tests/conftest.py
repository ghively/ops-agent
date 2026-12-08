"""Offline test setup: fake config, temp storage, and no real backend calls.

Every backend URL is left unset, so a tool that ran by mistake would fail with "not configured" rather than reach a
host. The `no_backend` fixture also records any outgoing request, so a test can assert that nothing ran.
"""
import os
import sys
import tempfile

_TMP = tempfile.mkdtemp(prefix="ops-agent-test-")
os.environ.update({
    "SESSION_DIR": _TMP,
    "STATUS_DIR": _TMP,
    "OA_APPROVAL_SELFTEST": "1",
    "AGENT_USERS": "alice:test-token-alice",
    "KIWI_URL": "http://kiwi.invalid",
    "KIWI_KEY": "x",
    "LITELLM_URL": "http://gateway.invalid/v1",
    "LITELLM_KEY": "x",
    "SERVICES_JSON": '{"none": "http://none.invalid"}',
})
for var in ("PROM_URL", "LOKI_URL", "ALERTMANAGER_URL", "GRAFANA_URL", "OBS_OPERATOR_URL", "WAZUH_OPERATOR_URL",
            "WAZUH_API_URL", "MLWIKI_URL", "LAN_AUTO_USER", "LAN_AUTO_NETS", "TS_HEADER_PEERS", "TRUSTED_PROXIES"):
    os.environ.pop(var, None)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402


@pytest.fixture
def no_backend(monkeypatch):
    """Record every request a tool tries to send, and refuse it."""
    import urllib.request

    import ops_tools

    calls = []

    def refuse(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError(f"a backend call was attempted: {args[:2]}")

    monkeypatch.setattr(ops_tools, "_http", refuse)
    monkeypatch.setattr(ops_tools, "_oper_put", refuse)
    monkeypatch.setattr(ops_tools, "_oper_post_json", refuse)
    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    return calls
