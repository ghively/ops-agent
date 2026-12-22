"""The egress script with stand-in iptables commands: what it would load, and that a bad entry loads nothing."""
import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "egress/ops-agent-egress.sh"


@pytest.fixture
def egress(tmp_path):
    bin_dir, log, loaded = tmp_path / "bin", tmp_path / "calls", tmp_path / "loaded"
    bin_dir.mkdir()
    for name, body in {"iptables": f'echo "$*" >> {log}', "iptables-restore": f"cat > {loaded}"}.items():
        (bin_dir / name).write_text(f"#!/bin/sh\n{body}\n")
        (bin_dir / name).chmod(0o755)

    def run(**values):
        (tmp_path / "env").write_text("".join(f'{k}="{v}"\n' for k, v in values.items()))
        env = dict(os.environ, EGRESS_ENV_FILE=str(tmp_path / "env"))
        env["PATH"] = f"{bin_dir}:{env['PATH']}"
        done = subprocess.run(["sh", str(SCRIPT)], capture_output=True, text=True, timeout=30, env=env)
        calls = log.read_text().splitlines() if log.exists() else []
        return done, calls, loaded.read_text().splitlines() if loaded.exists() else None
    return run


BASE = {"AGENT_IP": "172.31.0.10", "AGENT_NET_SUBNET": "172.31.0.0/24"}


def test_rules_are_loaded_in_one_transaction_and_cover_the_docker_host(egress):
    done, calls, rules = egress(**BASE, EGRESS_ALLOW="10.0.0.20:3333 10.0.0.10:9090,3100")
    assert done.returncode == 0, done.stderr
    assert all(c.startswith(("-S ", "-nL ")) for c in calls), "iptables itself is only read from"
    assert (rules[0], rules[-1], rules.count("COMMIT")) == ("*filter", "COMMIT", 1)
    assert "-I DOCKER-USER 1 -s 172.31.0.10 -j OA-AGENT-EGRESS" in rules
    assert "-I INPUT 1 -s 172.31.0.10 -j OA-AGENT-HOST" in rules
    host = [r for r in rules if r.startswith("-A OA-AGENT-HOST")]
    assert host[-2:] == ["-A OA-AGENT-HOST -p tcp -j REJECT --reject-with tcp-reset",
                         "-A OA-AGENT-HOST -j REJECT --reject-with icmp-port-unreachable"]
    assert not any("172.31.0.0/24" in r for r in host), "the bridge gateway is the Docker host, not a compose peer"
    assert "-A OA-AGENT-HOST -d 10.0.0.10 -p tcp -m multiport --dports 9090,3100 -j RETURN" in host


@pytest.mark.parametrize("bad", ["10.0.0.20", "10.0.0.20:", ":3333", "10.0.0.20:http", "10.0.0.20:80;x"])
def test_a_bad_entry_changes_nothing(egress, bad):
    done, calls, rules = egress(**BASE, EGRESS_ALLOW=f"10.0.0.10:9090 {bad}")
    assert done.returncode != 0 and bad in done.stderr
    assert calls == [] and rules is None


def test_a_bad_ui_entry_changes_nothing_either(egress):
    done, calls, rules = egress(**BASE, EGRESS_ALLOW="10.0.0.10:9090", UI_IP="172.31.0.20", EGRESS_ALLOW_UI="172.31.0.10")
    assert done.returncode != 0 and calls == [] and rules is None
