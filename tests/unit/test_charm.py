# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

from unittest.mock import patch

import pytest
from ops import testing

import snap
from charm import MicroCloudDPUCharm


@pytest.fixture
def placeholder(tmp_path):
    """An empty lxd-dpu-agent resource, as a Charmhub deployment attaches."""
    empty = tmp_path / "placeholder.snap"
    empty.write_bytes(b"")
    return testing.Resource(name="lxd-dpu-agent", path=empty)


def _install(**kwargs):
    ctx = testing.Context(MicroCloudDPUCharm)
    return ctx.run(ctx.on.install(), testing.State(**kwargs))


def test_install_uses_the_channel_and_holds_refreshes(snap_commands, placeholder):
    calls, _ = snap_commands

    state = _install(config={"snap-channel": "latest/beta"}, resources={placeholder})

    assert ["snap", "install", "lxd-dpu-agent", "--channel", "latest/beta"] in calls
    assert ["snap", "refresh", "--hold", "lxd-dpu-agent"] in calls
    assert state.unit_status == testing.WaitingStatus("not paired with a host")


def test_an_empty_resource_falls_back_to_the_channel(snap_commands, placeholder):
    calls, _ = snap_commands

    _install(resources={placeholder})

    assert ["snap", "install", "lxd-dpu-agent", "--channel", "latest/edge"] in calls


def test_install_prefers_an_attached_snap(snap_commands, tmp_path):
    calls, _ = snap_commands
    local = tmp_path / "lxd-dpu-agent.snap"
    local.write_bytes(b"snap")

    _install(resources={testing.Resource(name="lxd-dpu-agent", path=local)})

    assert ["snap", "install", "--dangerous", str(local)] in calls
    assert not any(c[:2] == ["snap", "install"] and "--channel" in c for c in calls)


def test_a_failed_install_blocks(placeholder):
    with patch.object(snap, "install_channel", side_effect=snap.SnapError("boom")):
        state = _install(resources={placeholder})

    assert state.unit_status == testing.BlockedStatus(
        "cannot install lxd-dpu-agent; see juju debug-log"
    )
