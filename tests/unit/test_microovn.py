# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import microovn


def test_installed_lists_the_microovn_snap(snap_commands, microovn_listed):
    calls, _ = snap_commands
    microovn_listed.update(rev="1234", tracking="latest/edge")

    assert microovn.installed() == ("1234", "latest/edge")
    assert calls[-1] == ["snap", "list", "--unicode=never", "microovn"]


def test_installed_is_none_without_the_snap(snap_commands):
    assert microovn.installed() is None


def test_connect_agent_connects_each_plug_to_its_slot(snap_commands):
    calls, _ = snap_commands

    assert microovn.connect_agent() is True

    assert [c for c in calls if c[:2] == ["snap", "connect"]] == [
        ["snap", "connect", "lxd-dpu-agent:ovn-certificates", "microovn:ovn-certificates"],
        ["snap", "connect", "lxd-dpu-agent:ovn-chassis", "microovn:ovn-chassis"],
        ["snap", "connect", "lxd-dpu-agent:ovn-env", "microovn:ovn-env"],
    ]


def test_connect_agent_connects_only_the_missing_plugs(snap_commands, agent_plugs):
    calls, _ = snap_commands
    agent_plugs.update({"ovn-certificates", "ovn-env"})

    assert microovn.connect_agent() is True

    assert [c for c in calls if c[:2] == ["snap", "connect"]] == [
        ["snap", "connect", "lxd-dpu-agent:ovn-chassis", "microovn:ovn-chassis"],
    ]


def test_connect_agent_does_nothing_when_all_are_connected(snap_commands, agent_plugs):
    calls, _ = snap_commands
    agent_plugs.update(microovn.AGENT_PLUGS)

    assert microovn.connect_agent() is False

    assert not any(c[:2] == ["snap", "connect"] for c in calls)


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
