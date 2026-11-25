# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

import snap


def test_default_channel_matches_charmcraft_yaml():
    charmcraft = yaml.safe_load((Path(__file__).parents[2] / "charmcraft.yaml").read_text())

    assert charmcraft["config"]["options"]["snap-channel"]["default"] == snap.DEFAULT_CHANNEL


def test_install_channel_installs_an_absent_snap(snap_commands):
    calls, _ = snap_commands

    snap.install_channel("latest/edge")

    assert calls[-1] == ["snap", "install", "lxd-dpu-agent", "--channel", "latest/edge"]


def test_install_channel_leaves_a_snap_on_its_channel_alone(snap_commands):
    calls, listed = snap_commands
    listed.update(rev="12", tracking="latest/edge")

    snap.install_channel("latest/edge")

    assert [c for c in calls if c[1] in ("install", "refresh")] == []


def test_install_channel_moves_a_snap_to_a_new_channel(snap_commands):
    calls, listed = snap_commands
    listed.update(rev="12", tracking="latest/edge")

    snap.install_channel("latest/beta")

    assert calls[-1] == ["snap", "refresh", "lxd-dpu-agent", "--channel", "latest/beta"]


def test_install_channel_amends_a_local_revision(snap_commands):
    calls, listed = snap_commands
    listed.update(rev="x3", tracking="-")

    snap.install_channel("latest/edge")

    assert calls[-1] == ["snap", "refresh", "--amend", "lxd-dpu-agent", "--channel", "latest/edge"]


def test_a_failed_command_raises_snap_error():
    failure = subprocess.CalledProcessError(1, ["snap"], stderr="boom")

    with patch("subprocess.run", side_effect=failure), pytest.raises(snap.SnapError, match="boom"):
        snap.install_file(Path("/tmp/x.snap"))
