# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import subprocess
from unittest.mock import patch

import pytest


@pytest.fixture
def snap_commands():
    """Record snap commands instead of running them; the snap starts out absent."""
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
        return subprocess.CompletedProcess(cmd, 0, "", "")

    with patch("subprocess.run", side_effect=run):
        yield calls, listed
