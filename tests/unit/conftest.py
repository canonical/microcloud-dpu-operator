# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import subprocess
from unittest.mock import patch

import pytest

import agent
import firewall
import snap


@pytest.fixture(autouse=True)
def config_file(tmp_path):
    """Keep the agent's configuration in a temporary directory."""
    path = tmp_path / "config.yaml"
    with patch.object(snap, "CONFIG_FILE", path):
        yield path


@pytest.fixture(autouse=True)
def hostname():
    """Name the DPU as the simulator does: <host>-dpu-<n>."""
    with patch("socket.gethostname", return_value="node-1-dpu-0") as mock:
        yield mock


@pytest.fixture(autouse=True)
def nft():
    """Have nftables installed."""
    with patch.object(firewall, "_has_nft", return_value=True) as mock:
        yield mock


@pytest.fixture(autouse=True)
def state_file(tmp_path):
    """Keep the agent's association in a temporary directory."""
    path = tmp_path / "state.yaml"
    with patch.object(agent, "STATE_FILE", path):
        yield path


@pytest.fixture
def microovn_listed():
    """The microovn snap's revision and tracking channel; it starts out absent."""
    return {}


@pytest.fixture
def agent_plugs():
    """The agent's connected plugs, which ``snap connect`` adds to."""
    return set()


@pytest.fixture
def snap_commands(config_file, state_file, microovn_listed, agent_plugs):
    """Record snap commands instead of running them; the snaps start out absent.

    ``init --preseed`` saves its preseed as the agent's configuration, and a join
    succeeds and writes the agent's association.
    """
    calls: list[list[str]] = []
    listed: dict[str, str] = {}

    def run(cmd, **kwargs):
        calls.append(cmd)
        if cmd[:2] == ["snap", "list"]:
            name = cmd[-1]
            snap = microovn_listed if name == "microovn" else listed
            if not snap:
                return subprocess.CompletedProcess(cmd, 1, "", "error: no matching snaps")
            notes = snap.get("notes", "-")
            line = f"{name}  git-abc1234  {snap['rev']}  {snap['tracking']}  canonical  {notes}"
            return subprocess.CompletedProcess(
                cmd, 0, f"Name Version Rev Tracking Publisher Notes\n{line}\n", ""
            )
        if cmd[:3] == ["snap", "connections", "lxd-dpu-agent"]:
            lines = ["Interface Plug Slot Notes"]
            for plug in ("ovn-certificates", "ovn-chassis", "ovn-env"):
                slot = f"microovn:{plug}" if plug in agent_plugs else "-"
                lines.append(f"content lxd-dpu-agent:{plug} {slot} -")
            lines.append("network lxd-dpu-agent:network :network -")
            return subprocess.CompletedProcess(cmd, 0, "\n".join(lines) + "\n", "")
        if cmd[:3] == ["snap", "install", "microovn"]:
            microovn_listed.update(rev="1234", tracking=cmd[-1])
        if cmd[:2] == ["snap", "refresh"] and "microovn" in cmd and "--channel" in cmd:
            microovn_listed.update(rev="1235", tracking=cmd[-1])
        if cmd[:2] == ["snap", "connect"]:
            agent_plugs.add(cmd[2].split(":", 1)[1])
        if cmd[:5] == ["snap", "run", "lxd-dpu-agent", "init", "--preseed"]:
            config_file.write_text(kwargs["input"])
        if cmd[:4] == ["snap", "run", "lxd-dpu-agent", "join"]:
            state_file.write_text("name: node-1-dpu-0\n")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    with patch("subprocess.run", side_effect=run):
        yield calls, listed
