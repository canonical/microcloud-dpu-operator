# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import subprocess
from unittest.mock import patch

import pytest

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


@pytest.fixture
def snap_commands(config_file):
    """Record snap commands instead of running them; the snap starts out absent.

    ``init --preseed`` saves its preseed as the agent's configuration.
    """
    calls: list[list[str]] = []
    listed: dict[str, str] = {}

    def run(cmd, **kwargs):
        calls.append(cmd)
        if cmd[:2] == ["snap", "list"]:
            if not listed:
                return subprocess.CompletedProcess(cmd, 1, "", "error: no matching snaps")
            line = (
                f"lxd-dpu-agent  git-abc1234  {listed['rev']}  {listed['tracking']}  canonical  -"
            )
            return subprocess.CompletedProcess(
                cmd, 0, f"Name Version Rev Tracking Publisher Notes\n{line}\n", ""
            )
        if cmd[:5] == ["snap", "run", "lxd-dpu-agent", "init", "--preseed"]:
            config_file.write_text(kwargs["input"])
        return subprocess.CompletedProcess(cmd, 0, "", "")

    with patch("subprocess.run", side_effect=run):
        yield calls, listed
