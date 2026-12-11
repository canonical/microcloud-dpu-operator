# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Coordinate rolling MicroOVN refreshes and shared helpers over the ovn peer relation."""

import datetime
import json
import logging
import subprocess

import ops

logger = logging.getLogger(__name__)

RELATION = "ovn"
CHANNEL_KEY = "microovn-channel"
REFRESH_KEY = "refresh"
REFRESH_TARGET_KEY = "refresh-target"
REFRESH_STARTED_KEY = "refresh-started"
REFRESH_SKIPPED_KEY = "refresh-skipped"
REFRESH_ERROR_KEY = "refresh-error"
REFRESH_TIMEOUT = datetime.timedelta(minutes=15)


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


def channel_name(channel: str) -> str:
    """Canonicalize snap channel shorthand before comparing it to snap list tracking."""
    channel = channel.strip()
    if not channel:
        return ""
    component, separator, _ = channel.partition("/")
    if component in {"stable", "candidate", "beta", "edge"}:
        return f"latest/{channel}"
    return channel if separator else f"{channel}/stable"


def channel_of(installed: tuple[str, str] | None) -> str:
    """Return the channel a ``(revision, tracking)`` snap tracks: ``-`` if local, "" if absent."""
    if installed is None:
        return ""
    revision, tracking = installed
    return "-" if revision.startswith("x") else channel_name(tracking)


def publish_channel(rel: ops.Relation, unit: ops.Unit, channel: str) -> None:
    """Publish the channel this unit's microovn tracks."""
    _set(rel.data[unit], CHANNEL_KEY, channel)


def publish_refresh_error(rel: ops.Relation, unit: ops.Unit, error: str) -> None:
    """Publish or clear a MicroOVN refresh failure on this unit."""
    _set(rel.data[unit], REFRESH_ERROR_KEY, error)


def turn(rel: ops.Relation, app: ops.Application) -> str:
    """Return the unit whose turn it is to refresh microovn, or ""."""
    return rel.data[app].get(REFRESH_KEY, "")


def _unit_number(name: str) -> int:
    return int(name.rsplit("/", 1)[1])


def next_turn(
    current: str,
    target: str,
    channels: dict[str, str],
    central: set[str] | None = None,
    skipped: set[str] | None = None,
) -> str:
    """Return the unit to refresh to ``target`` next, keeping ``current`` until it is done.

    ``channels`` maps each unit to its published channel. A unit without the
    snap is behind too: it installs on its turn. Units in ``skipped`` were
    explicitly bypassed by an operator for ``target``.
    """
    if not target:
        return ""

    central = central or set()
    skipped = skipped or set()
    behind = sorted(
        (u for u, ch in channels.items() if ch != target and u not in skipped),
        key=lambda name: (name in central, _unit_number(name)),
    )
    if current in behind:
        return current
    return behind[0] if behind else ""


def _skipped_for(rel: ops.Relation, app: ops.Application, target: str) -> set[str]:
    if not target or rel.data[app].get(REFRESH_TARGET_KEY) != target:
        return set()
    return set(_json(rel.data[app], REFRESH_SKIPPED_KEY, []))


def lead(rel: ops.Relation, app: ops.Application, unit: ops.Unit, target: str) -> None:
    """Leader: give the refresh turn to the next unit whose microovn is behind ``target``."""
    app_data = rel.data[app]
    if app_data.get(REFRESH_TARGET_KEY, "") != target:
        _set(app_data, REFRESH_TARGET_KEY, target)
        _set(app_data, REFRESH_SKIPPED_KEY, None)
        _set(app_data, REFRESH_STARTED_KEY, None)

    channels = {unit.name: rel.data[unit].get(CHANNEL_KEY, "")}
    channels.update({u.name: rel.data[u].get(CHANNEL_KEY, "") for u in rel.units})

    present = goal_state_units()
    if present is not None:
        channels = {u: ch for u, ch in channels.items() if u in present or u == unit.name}

    central = set(_json(app_data, "central", []))
    central_units = {
        u.name
        for u in rel.units | {unit}
        if rel.data[u].get("name") in central
        or "central" in rel.data[u].get("services", "").split(",")
    }
    previous = turn(rel, app)
    skipped = _skipped_for(rel, app, target)
    chosen = next_turn(previous, target, channels, central_units, skipped)
    _set(app_data, REFRESH_KEY, chosen)
    if chosen != previous:
        _set(
            app_data,
            REFRESH_STARTED_KEY,
            datetime.datetime.now(datetime.UTC).isoformat() if chosen else None,
        )
    elif chosen and not app_data.get(REFRESH_STARTED_KEY):
        _set(app_data, REFRESH_STARTED_KEY, datetime.datetime.now(datetime.UTC).isoformat())


def skip_refresh(
    rel: ops.Relation, app: ops.Application, unit: ops.Unit, target: str, target_unit: str = ""
) -> str:
    """Leader: skip a stuck unit for ``target`` and advance the refresh turn."""
    known = {u.name for u in rel.units | {unit}}
    if target_unit and target_unit not in known:
        return ""
    chosen = target_unit or turn(rel, app)
    if not target or not chosen:
        return ""
    app_data = rel.data[app]
    if app_data.get(REFRESH_TARGET_KEY, "") != target:
        _set(app_data, REFRESH_TARGET_KEY, target)
        _set(app_data, REFRESH_SKIPPED_KEY, None)
    skipped = _skipped_for(rel, app, target) | {chosen}
    _write(app_data, REFRESH_SKIPPED_KEY, sorted(skipped))
    lead(rel, app, unit, target)
    return chosen


def stuck_refresh(rel: ops.Relation, app: ops.Application, unit: ops.Unit) -> str:
    """Return the unit holding a stuck refresh turn, or ""."""
    current = turn(rel, app)
    if not current:
        return ""
    units = {u.name: u for u in rel.units | {unit}}
    if current in units and rel.data[units[current]].get(REFRESH_ERROR_KEY):
        return current
    started_raw = rel.data[app].get(REFRESH_STARTED_KEY, "")
    if started_raw:
        try:
            started = datetime.datetime.fromisoformat(started_raw)
        except ValueError:
            return ""
        if started.tzinfo is not None and (
            datetime.datetime.now(datetime.UTC) - started >= REFRESH_TIMEOUT
        ):
            return current
    return ""


def _json(data: ops.RelationDataContent, key: str, default):
    try:
        value = json.loads(data.get(key, ""))
        return value if isinstance(value, type(default)) else default
    except ValueError:
        return default


def _write(data: ops.RelationDataContent, key: str, value) -> None:
    _set(data, key, json.dumps(value, sort_keys=True) if value else None)
