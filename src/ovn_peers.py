# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""The ovn peer relation, which lets one unit at a time refresh microovn.

Unit databag:

- ``microovn-channel``: the channel this unit's microovn tracks, or ``-`` for a
  local revision; absent without the snap.

App databag, written by the leader:

- ``refresh``: the unit whose turn it is to refresh microovn.
"""

import json
import logging
import subprocess

import ops

logger = logging.getLogger(__name__)

RELATION = "ovn"
CHANNEL_KEY = "microovn-channel"
REFRESH_KEY = "refresh"


def goal_state_units() -> set[str] | None:
    """Return the units of this application that Juju still has, or None.

    Juju 4.0.16 keeps a removed unit in the peer relation of the units left
    behind, and runs no relation-departed hook for it there; goal-state
    drops it. None when goal-state cannot be read.
    """
    try:
        result = subprocess.run(
            ["goal-state", "--format=json"],
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        )
        units = json.loads(result.stdout).get("units")
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError, AttributeError) as exc:
        logger.warning("Cannot read goal-state: %s", exc)
        return None
    return set(units) if isinstance(units, dict) else None


def _set(data: ops.RelationDataContent, key: str, value: str | None) -> None:
    """Write ``key``, or remove it for None or "", writing only on change."""
    if not value:
        data.pop(key, None)
    elif data.get(key) != value:
        data[key] = value


def channel_of(installed: tuple[str, str] | None) -> str:
    """Return the channel a ``(revision, tracking)`` snap tracks: ``-`` if local, "" if absent."""
    if installed is None:
        return ""
    revision, tracking = installed
    return "-" if revision.startswith("x") else tracking


def publish_channel(rel: ops.Relation, unit: ops.Unit, channel: str) -> None:
    """Publish the channel this unit's microovn tracks."""
    _set(rel.data[unit], CHANNEL_KEY, channel)


def turn(rel: ops.Relation, app: ops.Application) -> str:
    """Return the unit whose turn it is to refresh microovn, or ""."""
    return rel.data[app].get(REFRESH_KEY, "")


def _unit_number(name: str) -> int:
    return int(name.rsplit("/", 1)[1])


def next_turn(current: str, target: str, channels: dict[str, str]) -> str:
    """Return the unit to refresh to ``target`` next, keeping ``current`` until it is done.

    ``channels`` maps each unit to its published channel. A unit without the
    snap is behind too: it installs on its turn.
    """
    if not target:
        return ""

    behind = sorted((u for u, ch in channels.items() if ch != target), key=_unit_number)
    if current in behind:
        return current
    return behind[0] if behind else ""


def lead(rel: ops.Relation, app: ops.Application, unit: ops.Unit, target: str) -> None:
    """Leader: give the refresh turn to the next unit whose microovn is behind ``target``."""
    channels = {unit.name: rel.data[unit].get(CHANNEL_KEY, "")}
    channels.update({u.name: rel.data[u].get(CHANNEL_KEY, "") for u in rel.units})

    present = goal_state_units()
    if present is not None:
        channels = {u: ch for u, ch in channels.items() if u in present or u == unit.name}

    _set(rel.data[app], REFRESH_KEY, next_turn(turn(rel, app), target, channels))
