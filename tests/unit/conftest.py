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


class FakeSnaps:
    """Other snaps on the DPU, and the agent's interface connections."""

    def __init__(self):
        self.microovn = False
        # Plug -> connected slots. snapd lists every plug of the agent.
        self.connections: dict[str, set[str]] = {
            plug: set() for plug in (*snap.SYSTEM_PLUGS, *snap.MICROOVN_PLUGS)
        }
        # Plugs connected with ``snap connect``, which snapd notes as manual.
        self.manual: set[str] = set()
        # What snapd answers to an install or refresh without --devmode, if it refuses one.
        self.refusal = ""
        # Plugs snapd refuses to connect.
        self.unconnectable: set[str] = set()

    def list_connections(self, cmd):
        lines = ["Interface  Plug  Slot  Notes"]
        for plug, slots in sorted(self.connections.items()):
            for slot in sorted(slots) or ["-"]:
                notes = "manual" if slots and plug in self.manual else "-"
                lines.append(f"{plug}  lxd-dpu-agent:{plug}  {slot}  {notes}")
        return subprocess.CompletedProcess(cmd, 0, "\n".join(lines) + "\n", "")

    def connect(self, cmd):
        plug = cmd[2].split(":", 1)[1]
        if plug in self.unconnectable:
            raise subprocess.CalledProcessError(1, cmd, output="", stderr="error: cannot connect")
        self.connections[plug].add(cmd[3] if len(cmd) > 3 else f":{plug}")
        self.manual.add(plug)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    def install(self, cmd):
        if self.refusal and "--devmode" not in cmd:
            raise subprocess.CalledProcessError(1, cmd, output="", stderr=self.refusal)
        return subprocess.CompletedProcess(cmd, 0, "", "")


@pytest.fixture
def snaps():
    """The DPU starts out without MicroOVN, and with none of the agent's plugs connected."""
    return FakeSnaps()


@pytest.fixture
def microovn_listed():
    """The microovn snap's rev and tracking channel; empty means not installed."""
    return {}


@pytest.fixture
def snap_commands(config_file, state_file, snaps, microovn_listed):
    """Record snap commands instead of running them; the snap starts out absent.

    ``init --preseed`` saves its preseed as the agent's configuration, and a join
    succeeds and writes the agent's association. A test lists the snap as installed
    by giving ``listed`` its ``rev`` and ``tracking``, and ``notes`` if it has any.
    """
    calls: list[list[str]] = []
    listed: dict[str, str] = {}

    def run(cmd, **kwargs):
        calls.append(cmd)
        if cmd == ["snap", "list", "microovn"]:
            return subprocess.CompletedProcess(
                cmd, 0 if (snaps.microovn or microovn_listed) else 1, "", ""
            )
        if cmd == ["snap", "services", "microovn"]:
            if snaps.microovn or microovn_listed:
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    "Service Startup Current\nmicroovn.daemon enabled active\n",
                    "",
                )
            return subprocess.CompletedProcess(cmd, 1, "", "error: no matching snaps")
        if cmd[:2] == ["snap", "connections"]:
            return snaps.list_connections(cmd)
        if cmd[:2] == ["snap", "connect"]:
            return snaps.connect(cmd)
        if cmd[:3] == ["snap", "install", "microovn"]:
            microovn_listed.update(rev="1234", tracking=cmd[-1])
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[:2] == ["snap", "refresh"] and "microovn" in cmd and "--channel" in cmd:
            microovn_listed.update(rev="1235", tracking=cmd[-1])
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[:2] in (["snap", "install"], ["snap", "refresh"]) and "--hold" not in cmd:
            return snaps.install(cmd)
        if cmd[:2] == ["snap", "list"]:
            target = cmd[-1]
            info = (
                microovn_listed
                or ({"rev": "1234", "tracking": "latest/edge"} if snaps.microovn else {})
                if target == "microovn"
                else listed
            )
            if not info:
                return subprocess.CompletedProcess(cmd, 1, "", "error: no matching snaps")
            line = (
                f"{target}  git-abc1234  {info['rev']}  {info['tracking']}  canonical"
                f"  {info.get('notes', '-')}"
            )
            return subprocess.CompletedProcess(
                cmd, 0, f"Name Version Rev Tracking Publisher Notes\n{line}\n", ""
            )
        if cmd[:5] == ["snap", "run", "lxd-dpu-agent", "init", "--preseed"]:
            config_file.write_text(kwargs["input"])
        if cmd[:4] == ["snap", "run", "lxd-dpu-agent", "join"]:
            state_file.write_text("name: node-1-dpu-0\n")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    with patch("subprocess.run", side_effect=run):
        yield calls, listed
