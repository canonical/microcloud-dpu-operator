# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""The microovn snap on this DPU."""

import logging

import snap

logger = logging.getLogger(__name__)

SNAP_NAME = "microovn"


def installed() -> tuple[str, str] | None:
    """Return the installed microovn snap's (revision, tracking channel), or None if absent."""
    return snap.installed(SNAP_NAME)


def install_channel(channel: str) -> None:
    """Install microovn from ``channel``, or refresh the installed snap to it."""
    snap.install_channel(channel, name=SNAP_NAME)


def hold() -> None:
    """Hold automatic refreshes of microovn, so it only changes when the charm says so."""
    snap.hold(SNAP_NAME)
