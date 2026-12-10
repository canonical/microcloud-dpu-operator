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

# The agent's plugs that snapd does not connect itself. It manages the DPU's
# links with network-control and reads their state with system-observe.
SYSTEM_PLUGS = ("network-control", "system-observe")

# The agent's content plugs, each connected to the MicroOVN slot of the same
# name: the OVS and OVN sockets it drives, the certificates and the environment.
MICROOVN_SNAP = "microovn"
MICROOVN_PLUGS = ("ovn-chassis", "ovn-certificates", "ovn-env")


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


def _mode(devmode: bool) -> list[str]:
    """Return the flag that has snapd install or refresh a snap in devmode, if asked for."""
    return ["--devmode"] if devmode else []


def microovn_installed() -> bool:
    """Return whether the MicroOVN snap is installed on the DPU."""
    result = subprocess.run(
        ["snap", "list", MICROOVN_SNAP], capture_output=True, text=True, check=False
    )
    return result.returncode == 0


def _listed(name: str = SNAP_NAME) -> list[str] | None:
    """Return what snapd lists for the installed snap, or None if it is absent."""
    result = subprocess.run(
        ["snap", "list", "--unicode=never", name],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return None

    # Name  Version  Rev  Tracking  Publisher  Notes
    return result.stdout.splitlines()[1].split()


def installed(name: str = SNAP_NAME) -> tuple[str, str] | None:
    """Return the installed snap's (revision, tracking channel), or None if absent."""
    fields = _listed(name)
    return None if fields is None else (fields[2], fields[3])


def from_store() -> bool:
    """Return whether the installed snap came from the store, not from a local file."""
    fields = _listed()
    return fields is not None and not fields[2].startswith("x")


def devmode() -> bool:
    """Return whether the installed snap runs in devmode, outside snapd's confinement."""
    fields = _listed()
    return fields is not None and "devmode" in fields[-1].split(",")


def file_digest(path: Path) -> str:
    """Return the SHA-256 of a local snap file."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def install_file(path: Path, devmode: bool = False) -> None:
    """Install a local snap file, replacing any installed revision.

    With ``devmode`` snapd is told ``--devmode``. It then runs the snap outside its
    confinement, and it installs a revision whose confinement is devmode no other way.
    """
    logger.info("Installing %s from %s", SNAP_NAME, path)
    _run(["snap", "install", "--dangerous", str(path), *_mode(devmode)])


def install_channel(channel: str, devmode: bool = False, name: str = SNAP_NAME) -> None:
    """Install the snap from a store channel, or move the installed snap to it.

    A locally installed revision (``x<n>``) needs ``--amend`` to go back to the store.
    ``devmode`` is as for install_file.
    """
    current = installed(name)
    if current is None:
        logger.info("Installing %s from %s", name, channel)
        _run(["snap", "install", name, "--channel", channel, *_mode(devmode)])
        return

    revision, tracking = current
    if revision.startswith("x"):
        logger.info("Replacing the local %s revision with %s", name, channel)
        cmd = ["snap", "refresh", "--amend", name, "--channel", channel]
        _run([*cmd, *_mode(devmode)])
    elif tracking != channel:
        logger.info("Moving %s from %s to %s", name, tracking, channel)
        _run(["snap", "refresh", name, "--channel", channel, *_mode(devmode)])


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


def _plug_rows() -> list[tuple[str, str, str]]:
    """Return (plug, slot, notes) as snapd lists the agent's plugs, one row a connection."""
    output = _run(["snap", "connections", SNAP_NAME])
    rows = []
    # Interface  Plug  Slot  Notes, with "-" for a plug that is not connected.
    for line in output.splitlines()[1:]:
        fields = line.split()
        if len(fields) < 3 or not fields[1].startswith(f"{SNAP_NAME}:"):
            continue
        rows.append((fields[1].split(":", 1)[1], fields[2], fields[3] if len(fields) > 3 else "-"))

    return rows


def connections() -> dict[str, set[str]]:
    """Return each of the agent's plugs and the slots it is connected to."""
    plugs: dict[str, set[str]] = {}
    for plug, slot, _ in _plug_rows():
        slots = plugs.setdefault(plug, set())
        if slot != "-":
            slots.add(slot)

    return plugs


def manual_plugs() -> set[str]:
    """Return the agent's plugs connected by hand: by ``snap connect``, not by snapd itself."""
    return {plug for plug, _, notes in _plug_rows() if "manual" in notes.split(",")}


def missing_plugs(microovn: bool) -> list[tuple[str, str | None]]:
    """Return the agent's plugs to connect, each with the slot to connect it to.

    Those are its system plugs, and its content plugs if MicroOVN is installed,
    that snapd lists as not connected. A system plug takes snapd's slot (None).
    """
    wanted = [(plug, None) for plug in SYSTEM_PLUGS]
    if microovn:
        wanted += [(plug, f"{MICROOVN_SNAP}:{plug}") for plug in MICROOVN_PLUGS]

    current = connections()
    missing = []
    for plug, slot in wanted:
        # A system plug may be connected to any slot; a content plug only to MicroOVN's.
        slots = current.get(plug, set())
        if slot not in slots and not (slot is None and slots):
            missing.append((plug, slot))

    return missing


def connect(plug: str, slot: str | None) -> None:
    """Connect one of the agent's plugs, to snapd's slot when slot is None."""
    logger.info("Connecting %s:%s", SNAP_NAME, plug)
    _run(["snap", "connect", f"{SNAP_NAME}:{plug}", *([slot] if slot else [])])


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


def hold(name: str = SNAP_NAME) -> None:
    """Hold automatic refreshes, so the snap only changes when the charm says so.

    A held snap is left alone: each hold is a snapd change.
    """
    if held(name):
        return

    try:
        _run(["snap", "refresh", "--hold", name])
    except SnapError as exc:
        logger.warning("Cannot hold refreshes for %s: %s", name, exc)
