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


def _installs(calls):
    return [c for c in calls if c[1] in ("install", "refresh")]


def test_a_snap_from_the_store_is_installed_in_devmode_when_asked(snap_commands):
    calls, _ = snap_commands

    snap.install_channel("latest/edge", devmode=True)

    assert _installs(calls) == [
        ["snap", "install", "lxd-dpu-agent", "--channel", "latest/edge", "--devmode"],
    ]


def test_a_snap_file_is_installed_in_devmode_when_asked(snap_commands):
    calls, _ = snap_commands

    snap.install_file(Path("/tmp/x.snap"), devmode=True)

    assert _installs(calls) == [["snap", "install", "--dangerous", "/tmp/x.snap", "--devmode"]]


@pytest.mark.parametrize(
    "listed_as, refresh",
    [
        ({"rev": "12", "tracking": "latest/beta"}, ["snap", "refresh", "lxd-dpu-agent"]),
        ({"rev": "x1", "tracking": "-"}, ["snap", "refresh", "--amend", "lxd-dpu-agent"]),
    ],
)
def test_a_move_to_a_channel_refreshes_in_devmode_when_asked(snap_commands, listed_as, refresh):
    calls, listed = snap_commands
    listed.update(listed_as)

    snap.install_channel("latest/edge", devmode=True)

    assert _installs(calls) == [[*refresh, "--channel", "latest/edge", "--devmode"]]


def test_devmode_is_not_asked_for_by_default(snap_commands):
    calls, listed = snap_commands

    snap.install_channel("latest/edge")
    snap.install_file(Path("/tmp/x.snap"))
    listed.update(rev="x1", tracking="-")
    snap.install_channel("latest/edge")

    assert not any("--devmode" in c for c in calls)


def test_a_devmode_revision_is_not_installed_unasked(snap_commands, snaps):
    calls, _ = snap_commands
    snaps.refusal = 'error: snap "lxd-dpu-agent" requires devmode or confinement override'

    with pytest.raises(snap.SnapError, match="requires devmode"):
        snap.install_channel("latest/edge")

    assert _installs(calls) == [["snap", "install", "lxd-dpu-agent", "--channel", "latest/edge"]]


@pytest.mark.parametrize(
    "notes, expected",
    [("-", False), ("held", False), ("devmode", True), ("devmode,held", True)],
)
def test_devmode_is_read_from_the_snaps_notes(snap_commands, notes, expected):
    _, listed = snap_commands
    listed.update(rev="12", tracking="latest/edge", notes=notes)

    assert snap.devmode() is expected


def test_an_absent_snap_is_neither_in_devmode_nor_from_the_store(snap_commands):
    assert not snap.devmode()
    assert not snap.from_store()


@pytest.mark.parametrize("rev, expected", [("12", True), ("x3", False)])
def test_a_local_revision_is_not_from_the_store(snap_commands, rev, expected):
    _, listed = snap_commands
    listed.update(rev=rev, tracking="latest/edge" if expected else "-")

    assert snap.from_store() is expected


def test_listen_address_reads_the_agent_config(config_file):
    config_file.write_text('config:\n  core.https_address: "[fd2b:5d1a:7c93::15]:8443"\n')

    assert snap.listen_address() == "[fd2b:5d1a:7c93::15]:8443"


@pytest.mark.parametrize("content", [None, "", "config: [", "config: none\n", "- a\n"])
def test_listen_address_is_empty_without_a_valid_config(config_file, content):
    if content is not None:
        config_file.write_text(content)

    assert snap.listen_address() == ""


def test_configure_passes_a_preseed_on_stdin():
    with patch("subprocess.run") as run:
        snap.configure("10.0.0.5:8443")

    cmd = run.call_args.args[0]
    assert cmd == ["snap", "run", "lxd-dpu-agent", "init", "--preseed"]
    assert yaml.safe_load(run.call_args.kwargs["input"]) == {
        "config": {"core.https_address": "10.0.0.5:8443"}
    }


def test_connections_lists_the_slots_of_each_plug():
    output = (
        "Interface             Plug                           Slot                  Notes\n"
        "content[ovn-chassis]  lxd-dpu-agent:ovn-chassis      microovn:ovn-chassis  manual\n"
        "content[ovn-env]      lxd-dpu-agent:ovn-env          -                     -\n"
        "network-control       lxd-dpu-agent:network-control  :network-control      manual\n"
        "network               microovn:network               :network              -\n"
    )
    with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, output, "")):
        assert snap.connections() == {
            "ovn-chassis": {"microovn:ovn-chassis"},
            "ovn-env": set(),
            "network-control": {":network-control"},
        }


def test_manual_plugs_are_those_snapd_did_not_connect_itself():
    output = (
        "Interface             Plug                           Slot                  Notes\n"
        "content[ovn-chassis]  lxd-dpu-agent:ovn-chassis      microovn:ovn-chassis  manual\n"
        "content[ovn-env]      lxd-dpu-agent:ovn-env          microovn:ovn-env      -\n"
        "network               lxd-dpu-agent:network          :network              -\n"
        "network-control       lxd-dpu-agent:network-control  :network-control      manual\n"
        "system-observe        lxd-dpu-agent:system-observe   -                     -\n"
        "network-control       microovn:network-control       :network-control      manual\n"
    )
    with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, output, "")):
        assert snap.manual_plugs() == {"ovn-chassis", "network-control"}


def test_a_content_plug_connected_elsewhere_is_missing(snap_commands, snaps):
    snaps.connections["ovn-env"] = {"other:ovn-env"}
    for plug in snap.SYSTEM_PLUGS:
        snaps.connections[plug] = {f":{plug}"}

    assert snap.missing_plugs(microovn=True) == [
        ("ovn-chassis", "microovn:ovn-chassis"),
        ("ovn-certificates", "microovn:ovn-certificates"),
        ("ovn-env", "microovn:ovn-env"),
    ]


def test_connected_plugs_are_not_missing(snap_commands, snaps):
    for plug in snap.SYSTEM_PLUGS:
        snaps.connections[plug] = {f":{plug}"}

    assert snap.missing_plugs(microovn=False) == []


def test_connect_names_the_slot_of_a_content_plug_only(snap_commands):
    calls, _ = snap_commands

    snap.connect("network-control", None)
    snap.connect("ovn-env", "microovn:ovn-env")

    assert calls == [
        ["snap", "connect", "lxd-dpu-agent:network-control"],
        ["snap", "connect", "lxd-dpu-agent:ovn-env", "microovn:ovn-env"],
    ]


def test_hold_leaves_a_held_snap_alone(snap_commands, microovn_listed):
    calls, _ = snap_commands
    microovn_listed.update(rev="1234", tracking="latest/edge", notes="held")

    snap.hold("microovn")

    assert ["snap", "refresh", "--hold", "microovn"] not in calls


def test_held_reads_the_notes(snap_commands, microovn_listed):
    assert snap.held("microovn") is False

    microovn_listed.update(rev="1234", tracking="latest/edge", notes="-")
    assert snap.held("microovn") is False

    microovn_listed.update(notes="classic,held")
    assert snap.held("microovn") is True
