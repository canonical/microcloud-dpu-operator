# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Installation of the lxd-dpu-agent snap."""

import hashlib
import logging
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)

SNAP_NAME = "lxd-dpu-agent"

# Must match the "snap-channel" default in charmcraft.yaml, which a unit test checks.
DEFAULT_CHANNEL = "latest/edge"


class SnapError(Exception):
    """Raised when a snap command fails."""


def _run(cmd: list[str]) -> str:
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, check=True)
    except subprocess.CalledProcessError as exc:
        raise SnapError(
            f"Command {' '.join(cmd)} failed (rc={exc.returncode}): {exc.stderr.strip()}"
        ) from exc

    return result.stdout.strip()


def installed() -> tuple[str, str] | None:
    """Return the installed snap's (revision, tracking channel), or None if absent."""
    result = subprocess.run(
        ["snap", "list", "--unicode=never", SNAP_NAME],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return None

    # Name  Version  Rev  Tracking  Publisher  Notes
    fields = result.stdout.splitlines()[1].split()
    return fields[2], fields[3]


def file_digest(path: Path) -> str:
    """Return the SHA-256 of a local snap file."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def install_file(path: Path) -> None:
    """Install a local snap file, replacing any installed revision."""
    logger.info("Installing %s from %s", SNAP_NAME, path)
    _run(["snap", "install", "--dangerous", str(path)])


def install_channel(channel: str) -> None:
    """Install the snap from a store channel, or move the installed snap to it.

    A locally installed revision (``x<n>``) needs ``--amend`` to go back to the store.
    """
    current = installed()
    if current is None:
        logger.info("Installing %s from %s", SNAP_NAME, channel)
        _run(["snap", "install", SNAP_NAME, "--channel", channel])
        return

    revision, tracking = current
    if revision.startswith("x"):
        logger.info("Replacing the local %s revision with %s", SNAP_NAME, channel)
        _run(["snap", "refresh", "--amend", SNAP_NAME, "--channel", channel])
    elif tracking != channel:
        logger.info("Moving %s from %s to %s", SNAP_NAME, tracking, channel)
        _run(["snap", "refresh", SNAP_NAME, "--channel", channel])


def hold() -> None:
    """Hold automatic refreshes, so the agent only changes when the charm says so."""
    try:
        _run(["snap", "refresh", "--hold", SNAP_NAME])
    except SnapError as exc:
        logger.warning("Cannot hold refreshes for %s: %s", SNAP_NAME, exc)
