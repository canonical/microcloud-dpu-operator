# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""The microovn snap on this DPU, and the agent's connections to it."""

import logging

import snap

logger = logging.getLogger(__name__)

SNAP_NAME = "microovn"

# The agent's content plugs, each connected to the microovn slot of the same name.
AGENT_PLUGS = ("ovn-certificates", "ovn-chassis", "ovn-env")


def installed() -> tuple[str, str] | None:
    """Return the installed microovn snap's (revision, tracking channel), or None if absent."""
    return snap.installed(SNAP_NAME)


def install_channel(channel: str) -> None:
    """Install microovn from ``channel``, or refresh the installed snap to it."""
    snap.install_channel(channel, SNAP_NAME)


def hold() -> None:
    """Hold automatic refreshes of microovn, so it only changes when the charm says so."""
    snap.hold(SNAP_NAME)


def connect_agent() -> bool:
    """Connect the agent's MicroOVN plugs that are not connected yet; True if any was."""
    connected = snap.connected_plugs()
    missing = [plug for plug in AGENT_PLUGS if plug not in connected]
    for plug in missing:
        snap.connect(f"{snap.SNAP_NAME}:{plug}", f"{SNAP_NAME}:{plug}")
    return bool(missing)
