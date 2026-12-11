# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Installation of the lxd-dpu-agent snap."""

import hashlib
import logging
import subprocess
from pathlib import Path

import yaml

logger = logging.getLogger(__name__)

SNAP_NAME = "lxd-dpu-agent"

# Must match the "snap-channel" default in charmcraft.yaml, which a unit test checks.
DEFAULT_CHANNEL = "latest/edge"

# The agent's configuration: `lxd-dpu-agent init` writes it, `join` and the service read it.
CONFIG_FILE = Path(f"/var/snap/{SNAP_NAME}/common/config.yaml")
LISTEN_ADDRESS_KEY = "core.https_address"


class SnapError(Exception):
    """Raised when a snap command fails."""


def _run(cmd: list[str], stdin: str | None = None) -> str:
    try:
        result = subprocess.run(cmd, input=stdin, capture_output=True, text=True, check=True)
    except subprocess.CalledProcessError as exc:
        raise SnapError(
            f"Command {' '.join(cmd)} failed (rc={exc.returncode}): {exc.stderr.strip()}"
        ) from exc

    return result.stdout.strip()


def installed(name: str = SNAP_NAME) -> tuple[str, str] | None:
    """Return the installed snap's (revision, tracking channel), or None if absent."""
    result = subprocess.run(
        ["snap", "list", "--unicode=never", name],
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


def install_channel(channel: str, name: str = SNAP_NAME) -> None:
    """Install the snap from a store channel, or move the installed snap to it.

    A locally installed revision (``x<n>``) needs ``--amend`` to go back to the store.
    """
    current = installed(name)
    if current is None:
        logger.info("Installing %s from %s", name, channel)
        _run(["snap", "install", name, "--channel", channel])
        return

    revision, tracking = current
    if revision.startswith("x"):
        logger.info("Replacing the local %s revision with %s", name, channel)
        _run(["snap", "refresh", "--amend", name, "--channel", channel])
    elif tracking != channel:
        logger.info("Moving %s from %s to %s", name, tracking, channel)
        _run(["snap", "refresh", name, "--channel", channel])


def listen_address() -> str:
    """Return the address the agent is configured to listen on, or "" if it has none."""
    try:
        config = yaml.safe_load(CONFIG_FILE.read_text())
    except (OSError, yaml.YAMLError):
        return ""
    section = config.get("config") if isinstance(config, dict) else None
    return str(section.get(LISTEN_ADDRESS_KEY, "")) if isinstance(section, dict) else ""


def configure(address: str) -> None:
    """Set the agent's listen address with ``lxd-dpu-agent init --preseed``."""
    preseed = yaml.safe_dump({"config": {LISTEN_ADDRESS_KEY: address}})
    _run(["snap", "run", SNAP_NAME, "init", "--preseed"], stdin=preseed)


def held(name: str = SNAP_NAME) -> bool:
    """Return whether the snap's automatic refreshes are held."""
    result = subprocess.run(
        ["snap", "list", "--unicode=never", name],
        capture_output=True,
        text=True,
        check=False,
    )
    lines = result.stdout.splitlines()
    if result.returncode != 0 or len(lines) < 2:
        return False

    # Name  Version  Rev  Tracking  Publisher  Notes; Notes is comma-separated.
    fields = lines[1].split()
    return len(fields) >= 6 and "held" in fields[5].split(",")


def hold(name: str = SNAP_NAME) -> bool:
    """Hold automatic refreshes, so the snap only changes when the charm says so.

    A held snap is left alone: each hold is a snapd change.
    """
    if held(name):
        return True

    try:
        _run(["snap", "refresh", "--hold", name])
    except SnapError as exc:
        logger.warning("Cannot hold refreshes for %s: %s", name, exc)
        return False

    return True


def connected_plugs(name: str = SNAP_NAME) -> set[str]:
    """Return the names of the snap's plugs that are connected to a slot."""
    output = _run(["snap", "connections", name])

    # Interface  Plug  Slot  Notes; an unconnected plug has "-" as its slot.
    plugs = set()
    for line in output.splitlines()[1:]:
        fields = line.split()
        if len(fields) >= 3 and fields[1].startswith(f"{name}:") and fields[2] != "-":
            plugs.add(fields[1].split(":", 1)[1])
    return plugs


def connect(plug: str, slot: str) -> None:
    """Connect ``plug`` (``snap:plug``) to ``slot`` (``snap:slot``)."""
    logger.info("Connecting %s to %s", plug, slot)
    _run(["snap", "connect", plug, slot])


def services(name: str) -> str:
    """List a snap's services."""
    return _run(["snap", "services", name])


def start(service: str) -> None:
    """Enable and start a snap service."""
    _run(["snap", "start", "--enable", service])
