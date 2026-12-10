# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import subprocess
from unittest.mock import patch

import ovn_peers


def test_next_turn_is_empty_without_a_target():
    assert ovn_peers.next_turn("microcloud-dpu/1", "", {"microcloud-dpu/1": "a"}) == ""


def test_next_turn_picks_the_lowest_unit_behind():
    channels = {"microcloud-dpu/10": "old", "microcloud-dpu/2": "old", "microcloud-dpu/0": "new"}

    assert ovn_peers.next_turn("", "new", channels) == "microcloud-dpu/2"


def test_next_turn_keeps_the_current_unit_until_it_is_done():
    channels = {"microcloud-dpu/1": "old", "microcloud-dpu/3": "old"}

    assert ovn_peers.next_turn("microcloud-dpu/3", "new", channels) == "microcloud-dpu/3"


def test_next_turn_moves_on_when_the_current_unit_is_done_or_gone():
    channels = {"microcloud-dpu/1": "new", "microcloud-dpu/3": "old"}

    assert ovn_peers.next_turn("microcloud-dpu/1", "new", channels) == "microcloud-dpu/3"
    assert ovn_peers.next_turn("microcloud-dpu/7", "new", channels) == "microcloud-dpu/3"


def test_next_turn_is_empty_once_every_unit_is_on_the_target():
    channels = {"microcloud-dpu/0": "new", "microcloud-dpu/1": "new"}

    assert ovn_peers.next_turn("microcloud-dpu/1", "new", channels) == ""


def test_next_turn_counts_a_unit_without_the_snap_as_behind():
    assert ovn_peers.next_turn("", "new", {"microcloud-dpu/0": ""}) == "microcloud-dpu/0"


def test_channel_of():
    assert ovn_peers.channel_of(None) == ""
    assert ovn_peers.channel_of(("x3", "-")) == "-"
    assert ovn_peers.channel_of(("1234", "latest/edge")) == "latest/edge"


def _goal_state(stdout, returncode=0):
    return subprocess.CompletedProcess([], returncode, stdout, "")


def test_goal_state_units_lists_the_units():
    out = '{"units": {"microcloud-dpu/0": {"status": "active"}}, "relations": {}}'
    with patch("subprocess.run", return_value=_goal_state(out)):
        assert ovn_peers.goal_state_units() == {"microcloud-dpu/0"}


def test_goal_state_units_is_none_when_it_cannot_be_read():
    with patch("subprocess.run", side_effect=FileNotFoundError("goal-state")):
        assert ovn_peers.goal_state_units() is None
    with patch("subprocess.run", return_value=_goal_state("not json")):
        assert ovn_peers.goal_state_units() is None
