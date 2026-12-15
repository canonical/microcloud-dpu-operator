# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import subprocess
from unittest.mock import patch

import pytest
import yaml

import microovn
import snap


def test_installed_lists_the_microovn_snap(snap_commands, microovn_listed):
    calls, _ = snap_commands
    microovn_listed.update(rev="1234", tracking="latest/edge")

    assert microovn.installed() == ("1234", "latest/edge")
    assert calls[-1] == ["snap", "list", "--unicode=never", "microovn"]


def test_installed_is_none_without_the_snap(snap_commands):
    assert microovn.installed() is None


def test_install_channel_installs_microovn(snap_commands):
    calls, _ = snap_commands

    microovn.install_channel("latest/edge")

    assert calls[-1] == ["snap", "install", "microovn", "--channel", "latest/edge"]


def test_install_channel_refreshes_an_installed_microovn(snap_commands, microovn_listed):
    calls, _ = snap_commands
    microovn_listed.update(rev="1234", tracking="latest/edge")

    microovn.install_channel("26.03/stable")

    assert calls[-1] == ["snap", "refresh", "microovn", "--channel", "26.03/stable"]


def test_hold_holds_microovn(snap_commands):
    calls, _ = snap_commands

    microovn.hold()

    assert calls[-1] == ["snap", "refresh", "--hold", "microovn"]


@pytest.mark.parametrize("token", ["", "opaque-test-token"])
def test_init_uses_stdin_preseed_with_explicit_roles_and_underlay(token):
    with patch("microovn.subprocess.run") as run:
        run.return_value = subprocess.CompletedProcess([], 0, "", "")
        microovn.init("node-1-dpu-0", "fd00::1", "fd01::1", token=token)

    assert run.call_args.args[0] == ["snap", "run", "microovn", "init"]
    expected = {
        "mode": "join" if token else "bootstrap",
        "name": "node-1-dpu-0",
        "address": "fd00::1",
        "custom_encapsulation_ip": "fd01::1",
        "services": "chassis,switch" if token else "central,chassis,switch",
    }
    if token:
        expected["token"] = token
    assert yaml.safe_load(run.call_args.kwargs["input"]) == expected


def test_init_retries_starting_and_keeps_token_out_of_errors():
    token = "opaque-test-token"
    starting = subprocess.CompletedProcess([], 1, "", "Error: Database is still starting")
    rejected = subprocess.CompletedProcess([], 1, "", f"Error: bad token: {token}")
    with (
        patch("microovn.subprocess.run", side_effect=[starting, rejected]) as run,
        patch("microovn.time.sleep") as sleep,
        pytest.raises(microovn.MicroOVNError, match="rejected the join preseed") as error,
    ):
        microovn.init("node-1-dpu-0", "fd00::1", "fd01::1", token=token)

    assert run.call_count == 2
    sleep.assert_called_once()
    assert token not in str(error.value)


def test_disabling_central_does_not_override_last_member_protection():
    with patch("microovn._run") as run:
        microovn.set_central("a-dpu-0", enabled=False)

    run.assert_called_once_with("disable", "central", "--node", "a-dpu-0")


@pytest.mark.parametrize("returncode", [0, 2])
def test_integration_bridge_ready_checks_local_ovs(returncode):
    with patch("microovn.subprocess.run") as run:
        run.return_value = subprocess.CompletedProcess([], returncode, "", "")
        assert microovn.integration_bridge_ready() == (returncode == 0)

    assert run.call_args.args[0] == [
        "snap",
        "run",
        "microovn.ovs-vsctl",
        "--timeout=5",
        "br-exists",
        "br-int",
    ]


def test_raft_status_uses_servers_section_and_retains_unstable_entries():
    status = """Address: ssl:[fd00::1]:6643
Adding server 3333 (33333333-3333-3333-3333-333333333333 at ssl:[fd00::3]:6643) (adding: catchup)
Servers:
    1111 (11111111-1111-1111-1111-111111111111 at ssl:[fd00::1]:6643) (self) next_index=10
    2222 (22222222-2222-2222-2222-222222222222 at ssl:192.0.2.2:6643) (removing)
"""
    with patch("microovn._appctl", return_value=status):
        servers = microovn.raft_servers("nb")

    assert servers == [
        microovn.RaftServer("11111111-1111-1111-1111-111111111111", "fd00::1", True),
        microovn.RaftServer("22222222-2222-2222-2222-222222222222", "192.0.2.2", False),
    ]


def test_prepare_daemon_enables_an_active_but_disabled_daemon():
    with (
        patch.object(snap, "connected_plugs", return_value={"hardware-observe"}),
        patch.object(
            snap,
            "services",
            return_value="Service Startup Current\nmicroovn.daemon disabled active",
        ),
        patch.object(snap, "start") as start,
    ):
        microovn.prepare_daemon()

    start.assert_called_once_with("microovn.daemon")


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("Status: cluster member\nLeader: self\nServers:\n    1111 ...\n", True),
        ("Status: cluster member\nLeader: 2222\nServers:\n    1111 ...\n", True),
        ("Status: cluster member\nLeader: unknown\nServers:\n    1111 ...\n", False),
        ("Status: disconnected from the cluster\nLeader: unknown\nServers:\n", False),
    ],
)
def test_raft_healthy_requires_cluster_member_with_elected_leader(status, expected):
    with patch("microovn._appctl", return_value=status):
        assert microovn.raft_healthy("nb") is expected


def test_raft_healthy_returns_false_on_appctl_error():
    with patch("microovn._appctl", side_effect=microovn.MicroOVNError("down")):
        assert microovn.raft_healthy("sb") is False


def test_cluster_id_hashes_ca_certificate(tmp_path):
    with patch.object(microovn, "COMMON", tmp_path):
        assert microovn.cluster_id() is None
        pki = tmp_path / "data/pki"
        pki.mkdir(parents=True)
        (pki / "cacert.pem").write_text(
            "-----BEGIN CERTIFICATE-----\nabc\n-----END CERTIFICATE-----\n"
        )
        first = microovn.cluster_id()
        assert first is not None and len(first) == 64
        assert microovn.cluster_id() == first


def test_ready_checks_daemon_member_services_and_central_raft():
    with (
        patch.object(microovn, "running_services", return_value={"daemon", "chassis", "switch"}),
        patch.object(microovn, "members", return_value={"node-1-dpu-0": "[fd00::1]:6686"}),
        patch.object(microovn, "raft_healthy", return_value=True),
    ):
        assert microovn.ready(member=True, central=True) is True

    with patch.object(microovn, "running_services", return_value={"daemon"}):
        assert microovn.ready(member=False, central=False) is True
        assert microovn.ready(member=True, central=False) is False

    with (
        patch.object(microovn, "running_services", return_value={"daemon", "chassis", "switch"}),
        patch.object(microovn, "members", return_value={"node-1-dpu-0": "[fd00::1]:6686"}),
        patch.object(microovn, "raft_healthy", side_effect=[True, False]),
    ):
        assert microovn.ready(member=True, central=True) is False
