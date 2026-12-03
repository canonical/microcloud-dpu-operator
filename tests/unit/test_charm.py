# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import ipaddress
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


def _internal(address="fd2b:5d1a:7c93::15"):
    prefix = 64 if ":" in address else 24
    subnet = ipaddress.ip_interface(f"{address}/{prefix}").network
    return testing.Network(
        "microcloud-internal",
        bind_addresses=[testing.BindAddress([testing.Address(address, cidr=str(subnet))])],
    )


def _install(**kwargs):
    kwargs.setdefault("networks", {_internal()})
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


PRESEED = ["snap", "run", "lxd-dpu-agent", "init", "--preseed"]


def test_install_sets_the_listen_address_from_the_binding(snap_commands, placeholder):
    calls, _ = snap_commands

    _install(config={"agent-port": 9443}, resources={placeholder})

    assert PRESEED in calls
    assert snap.listen_address() == "[fd2b:5d1a:7c93::15]:9443"


def test_ipv4_gives_an_unbracketed_address(snap_commands, placeholder):
    _install(networks={_internal("10.0.0.5")}, resources={placeholder})

    assert snap.listen_address() == "10.0.0.5:8443"


def test_an_unchanged_listen_address_is_not_set_again(snap_commands, placeholder, config_file):
    calls, _ = snap_commands
    config_file.write_text('config:\n  core.https_address: "[fd2b:5d1a:7c93::15]:8443"\n')

    _install(resources={placeholder})

    assert PRESEED not in calls


def test_an_invalid_port_blocks(snap_commands, placeholder):
    state = _install(config={"agent-port": 0}, resources={placeholder})

    assert state.unit_status == testing.BlockedStatus(
        "invalid agent address: 0 is not a valid port"
    )
