# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Reconcile cluster membership and serialise MicroOVN changes over the ovn peer relation."""

import contextlib
import datetime
import hashlib
import json
import logging
import socket
import subprocess
import uuid
from collections import Counter
from dataclasses import dataclass

import ops

import agent
import microovn
import network
import ovn_peer_secrets
import relation
import snap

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


def turn(rel: ops.Relation, app: ops.Application) -> str:
    """Return the unit whose turn it is to refresh microovn, or ""."""
    return rel.data[app].get(REFRESH_KEY, "")


def _unit_number(name: str) -> int:
    return int(name.rsplit("/", 1)[1])


def next_turn(
    current: str, target: str, channels: dict[str, str], central: set[str] | None = None
) -> str:
    """Return the unit to refresh to ``target`` next, keeping ``current`` until it is done.

    ``channels`` maps each unit to its published channel. A unit without the
    snap is behind too: it installs on its turn.
    """
    if not target:
        return ""

    central = central or set()
    behind = sorted(
        (u for u, ch in channels.items() if ch != target),
        key=lambda name: (name in central, _unit_number(name)),
    )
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

    central = set(_json(rel.data[app], "central", []))
    central_units = {
        unit.name
        for unit in rel.units | {unit}
        if rel.data[unit].get("name") in central
        or "central" in rel.data[unit].get("services", "").split(",")
    }
    _set(rel.data[app], REFRESH_KEY, next_turn(turn(rel, app), target, channels, central_units))


_JOIN_LABEL = "microovn-join-token"
_ACCESS_LABEL = "microovn-driver-access"
_REQUIRED = {"chassis", "switch"}


def _json(data: ops.RelationDataContent, key: str, default):
    try:
        value = json.loads(data.get(key, ""))
        return value if isinstance(value, type(default)) else default
    except ValueError:
        return default


def _write(data: ops.RelationDataContent, key: str, value) -> None:
    _set(data, key, json.dumps(value, sort_keys=True) if value else None)


def choose_central(
    hosts: dict[str, str], current: set[str], orphans: set[str] | None = None
) -> set[str]:
    """Choose one placement change using stable assignments and known hosts."""
    orphans = orphans or set()
    candidates = {name: host for name, host in hosts.items() if host and name not in orphans}
    current = current & hosts.keys()
    eligible = candidates.keys() | (current & orphans)
    target = 3 if len(eligible) >= 3 else 1
    counts = Counter(hosts[name] for name in current)

    additions = sorted(candidates.keys() - current, key=lambda name: (counts[hosts[name]], name))
    if len(current) > target:
        removable = current - orphans
        if removable and len(current) > 1:
            worst_host = max(
                removable, key=lambda name: (not hosts[name], counts[hosts[name]], name)
            )
            return current - {worst_host}

    if additions and (len(current) < target or any(not hosts[name] for name in current)):
        return current | {additions[0]}

    if (
        len(current) == target
        and additions
        and counts[hosts[additions[0]]] == 0
        and max(counts.values(), default=0) > 1
    ):
        return current | {additions[0]}
    return current


@dataclass
class Outcome:
    """The cluster status to display with the DPU pairing status."""

    status: ops.StatusBase | None = None
    notes: tuple[str, ...] = ()


class Cluster:
    """One reconciliation of the MicroOVN topology and its peer secrets."""

    def __init__(self, charm: ops.CharmBase, rel: ops.Relation) -> None:
        self.charm = charm
        self.rel = rel
        self.unit = charm.unit
        self.data = rel.data[self.unit]
        self.app = rel.data[charm.app]
        self.enabled = bool(charm.config.get("ovn-cluster"))
        self.leader = self.unit.is_leader()
        self.units = {unit.name: unit for unit in rel.units | {self.unit}}
        present = goal_state_units()
        self.present = set(self.units) if present is None else present | {self.unit.name}
        self.registry = _json(self.app, "members", {})
        # Hook writes are committed together, so token issuance can rely only on
        # the names already enrolled when the hook started.
        self.enrolled = {
            unit: (entry["name"], entry["address"]) for unit, entry in self.registry.items()
        }
        # When goal-state fails, do not infer a departure from absent databags.
        self.departed = (
            {unit: entry for unit, entry in self.registry.items() if unit not in self.present}
            if present is not None
            else {}
        )

    def bag(self, unit: str) -> ops.RelationDataContent:
        """Return a known unit's peer databag."""
        return self.rel.data[self.units[unit]]

    @property
    def members(self) -> dict[str, ops.RelationDataContent]:
        """Get peer members that Juju still intends to run."""
        return {
            unit: self.bag(unit)
            for unit in self.units.keys() & self.present
            if self.bag(unit).get("member") == "true"
        }

    @property
    def driver(self) -> str:
        """Return the unit authorised to change the MicroOVN cluster."""
        return self.app.get("driver", "")

    @property
    def generation(self) -> str:
        """Return the epoch of the current driver assignment."""
        return self.app.get("driver-generation", "")

    def publish_identity(self) -> None:
        """Publish the short local name, host pairing and both binding addresses."""
        name = socket.gethostname().split(".", 1)[0]
        try:
            host = relation.derive_host(name, str(self.charm.config.get("host-pattern", "")))
        except ValueError:
            host = None
        address = network.internal_address(self.charm.model)
        encap = network.encap_address(self.charm.model)
        _set(self.data, "name", name)
        _set(self.data, "host", host)
        _set(self.data, "address", str(address) if address and not address.is_unspecified else "")
        _set(self.data, "encap", str(encap) if encap and not encap.is_unspecified else "")

    def _record_local_member(self, live: dict[str, str]) -> bool:
        name = self.data["name"]
        if name not in live:
            return False
        services = microovn.services(name)
        if not services >= _REQUIRED:
            return False

        _set(self.data, "member", "true")
        _set(self.data, "services", ",".join(sorted(services)))
        if not self.data.get("agent-restarted"):
            # A unit that has yet to pair starts the agent with the new files anyway.
            if agent.active():
                agent.restart()
            _set(self.data, "agent-restarted", "true")
        return True

    def _plan(self, live: dict[str, str]) -> None:
        """The leader persists membership history and picks the next cluster operation."""
        _set(self.app, "leader", self.unit.name)
        members = self.members
        bootstrap = self.app.get("bootstrap")
        if members:
            _set(self.app, "bootstrapped", "true")

        if (
            self.enabled
            and not members
            and not self.app.get("bootstrapped")
            and (not bootstrap or bootstrap not in self.present)
        ):
            self._select_bootstrap(bootstrap)

        driver = (
            self.unit.name
            if self.unit.name in members
            else min(members, key=_unit_number, default="")
        )
        if self.driver != driver or (driver and not self.generation):
            _set(
                self.app,
                "abandoned-join",
                self.app.get("join-name") or self.app.get("abandoned-join"),
            )
            _set(self.app, "driver", driver)
            _set(self.app, "driver-generation", uuid.uuid4().hex)
        driver_data = self.bag(driver) if driver else self.data
        retired = _json(driver_data, "retired", [])
        for unit in self.departed.keys() & set(retired):
            self.registry.pop(unit, None)
            self.departed.pop(unit, None)
        self._enroll()
        _write(self.app, "members", self.registry)
        request = _json(driver_data, "join", {})
        joining = request.get("unit")
        if (
            request.get("generation") == self.generation
            and joining in self.present
            and joining not in members
        ):
            _set(self.app, "joining", joining)
            _set(self.app, "join-name", request.get("name"))
        else:
            _set(self.app, "joining", None)
            _set(self.app, "join-name", None)
        if driver_data.get("token-generation") == self.generation:
            _set(self.app, "abandoned-join", None)

        if not self.enabled:
            return

        hosts = {
            entry["name"]: entry["host"]
            for entry in self.registry.values()
            if entry.get("services")
        }
        orphans = {entry["name"] for unit, entry in self.registry.items() if unit in self.departed}
        actual = {
            entry["name"]
            for entry in self.registry.values()
            if "central" in entry.get("services", "").split(",")
        }
        if driver == self.unit.name and live:
            services = microovn.assigned_services()
            actual = {name for name, roles in services.items() if "central" in roles}
        desired = set(_json(self.app, "central", [])) & hosts.keys()
        if desired != actual and (desired - actual) & orphans:
            desired = actual
        if not desired or desired == actual:
            desired = choose_central(hosts, actual, orphans)
        _write(self.app, "central", sorted(desired))

    def _select_bootstrap(self, previous: str | None) -> None:
        # A departed bootstrap unit might have initialized MicroOVN before it
        # could publish membership. Preserve it while its cluster port answers.
        previous_entry = self.registry.get(previous) if previous else None
        if (
            previous_entry
            and previous_entry.get("address")
            and microovn.member_reachable(microovn.cluster_endpoint(previous_entry["address"]))
        ):
            return

        ready = [
            unit
            for unit in self.units.keys() & self.present
            if all(self.bag(unit).get(key) for key in ("host", "address", "encap", "ready"))
        ]
        if ready:
            bootstrap = self.unit.name if self.unit.name in ready else min(ready, key=_unit_number)
            _set(self.app, "bootstrap", bootstrap)

    def _enroll(self) -> None:
        """Keep durable identities even for units that may have joined before publishing."""
        enrolled_names = {entry["name"]: unit for unit, entry in self.registry.items()}
        for unit in sorted(self.units.keys() & self.present, key=_unit_number):
            data = self.bag(unit)
            name, address = data.get("name"), data.get("address")
            if not name or not address:
                continue
            if not data.get("ready") and data.get("member") != "true":
                continue
            if enrolled_names.get(name, unit) != unit:
                continue
            self.registry[unit] = {
                "name": name,
                "address": address,
                "host": data.get("host", ""),
                "services": data.get("services", "") if data.get("member") == "true" else "",
            }
            enrolled_names[name] = unit

    def _remove_owned_secret(self, label: str) -> None:
        with contextlib.suppress(ops.SecretNotFoundError):
            self.charm.model.get_secret(label=label).remove_all_revisions()

    def expired(self, secret: ops.Secret) -> None:
        """Forget an expired token and let the driver retry the join."""
        current = _json(self.data, "join", {})
        if secret.id == current.get("secret") or (secret.label or "").startswith(
            _JOIN_LABEL + "-"
        ):
            secret.remove_all_revisions()
            if secret.id == current.get("secret"):
                _set(self.data, "join", None)

    def _discard_token(self, request: dict[str, str], *, revoke: bool = True) -> None:
        if not request:
            return
        if revoke:
            microovn.revoke_token(request["name"])
        with contextlib.suppress(ops.SecretNotFoundError):
            self.charm.model.get_secret(id=request["secret"]).remove_all_revisions()

    def _refresh_request(self, live: dict[str, str]) -> None:
        """Issue at most one unit-targeted token for a DPU that is ready to join."""
        request = _json(self.data, "join", {})
        members = self.members
        pending = request.get("unit", "")
        if pending:
            cert = self.bag(pending).get("recipient", "") if pending in self.units else ""
            if (
                pending in self.present
                and pending not in members
                and pending in self.units
                and request.get("name") == self.bag(pending).get("name")
                and request.get("address") == self.bag(pending).get("address")
                and self._matching_request(request, cert)
            ):
                try:
                    self.charm.model.get_secret(id=request["secret"]).get_info()
                except ops.SecretNotFoundError:
                    pass
                else:
                    return
            self._discard_token(request)
            _set(self.data, "join", None)

        # The previous driver may have had a valid token out at election time.
        if self.data.get("token-generation") != self.generation:
            abandoned = {
                _json(self.bag(unit), "join", {}).get("name")
                for unit in self.units
                if unit != self.unit.name
            }
            abandoned.add(self.app.get("abandoned-join"))
            for name in sorted(name for name in abandoned if name):
                microovn.revoke_token(name)
            _set(self.data, "token-generation", self.generation)

        candidates = sorted(
            self.enrolled.keys() & self.units.keys() & self.present - members.keys(),
            key=_unit_number,
        )
        for unit in candidates:
            data = self.bag(unit)
            if not all(
                data.get(key) for key in ("name", "address", "encap", "ready", "recipient")
            ):
                continue
            name = data["name"]
            if self.enrolled[unit] != (name, data["address"]):
                continue
            if name in live or name in {entry["name"] for entry in self.departed.values()}:
                continue
            microovn.revoke_token(name)
            token, expiry = microovn.issue_token(name)
            content = {"sealed": ovn_peer_secrets.seal(data["recipient"], token)}
            label = f"{_JOIN_LABEL}-{_unit_number(unit)}"
            try:
                secret = self.charm.model.get_secret(label=label)
            except ops.SecretNotFoundError:
                secret = self.unit.add_secret(content, label=label, expire=expiry)
            else:
                secret.set_content(content)
                secret.set_info(expire=expiry)
            ovn_peer_secrets.grant(self.charm, secret, self.rel, self.units[unit])
            _write(
                self.data,
                "join",
                {
                    "unit": unit,
                    "name": name,
                    "address": data["address"],
                    "secret": secret.id or secret.get_info().id,
                    "generation": self.generation,
                    "expiry": expiry.isoformat(),
                    "recipient": _digest(data["recipient"]),
                },
            )
            return

    def _matching_request(self, request: dict[str, str], certificate: str) -> bool:
        if request.get("generation") != self.generation:
            return False
        if not certificate or request.get("recipient") != _digest(certificate):
            return False
        try:
            expiry = datetime.datetime.fromisoformat(request["expiry"])
        except (KeyError, ValueError):
            return False
        return expiry.tzinfo is not None and datetime.datetime.now(datetime.UTC) < expiry

    def _read_token(self) -> str:
        if self.driver not in self.units:
            return ""
        request = _json(self.bag(self.driver), "join", {})
        if (
            request.get("unit") != self.unit.name
            or request.get("name") != self.data["name"]
            or request.get("address") != self.data.get("address")
        ):
            return ""
        if not self._matching_request(request, self.data.get("recipient", "")):
            return ""
        try:
            secret = self.charm.model.get_secret(id=request["secret"])
            return ovn_peer_secrets.open_secret(secret.get_content(refresh=True)["sealed"])
        except (ops.ModelError, ovn_peer_secrets.PeerSecretError, KeyError):
            return ""

    def _departures(self, live: dict[str, str]) -> bool:
        """Remove unreachable departures and return whether Raft cleanup is done."""
        orphans, retired = [], []
        cleanup: dict[str, str] = {}
        running_central = [
            unit
            for unit, member in self.members.items()
            if member["name"] in live and "central" in member.get("services", "").split(",")
        ]
        worker = min(running_central, key=_unit_number, default="")
        cleaned = _json(self.bag(worker), "raft-cleaned", []) if worker else []
        for unit, entry in self.departed.items():
            name = entry["name"]
            endpoint = live.get(name)
            if endpoint and microovn.member_reachable(endpoint):
                orphans.append(name)
                continue
            if endpoint:
                microovn.remove_member(name)
                del live[name]
            microovn.revoke_token(name)
            if unit in cleaned:
                retired.append(unit)
            else:
                cleanup[unit] = entry["address"]

        _write(self.data, "orphans", sorted(orphans))
        _write(self.data, "retired", sorted(retired))
        _write(self.data, "raft-cleanup", cleanup)
        _set(self.data, "raft-worker", worker if cleanup else "")
        return not cleanup

    def _raft(self) -> None:
        """A central member reports committed addresses and performs any required local kicks."""
        if "central" not in self.data.get("services", "").split(","):
            _set(self.data, "raft", None)
            _set(self.data, "raft-cleaned", None)
            return
        if self.driver not in self.units:
            return
        driver_data = self.bag(self.driver)
        cleanup = (
            _json(driver_data, "raft-cleanup", {})
            if driver_data.get("raft-worker") == self.unit.name
            else {}
        )
        confirmed = set(cleanup)
        stable = {}
        for db in microovn.DATABASES:
            try:
                servers = microovn.raft_servers(db)
                for unit, address in cleanup.items():
                    for server in servers:
                        if server.address == address:
                            confirmed.discard(unit)
                            microovn.kick_raft_server(db, server.id)
                stable[db] = sorted(server.address for server in servers if server.stable)
            except microovn.MicroOVNError as exc:
                logger.warning("Cannot reconcile %s Raft members: %s", db, exc)
                confirmed.clear()
        _write(self.data, "raft", stable)
        _write(self.data, "raft-cleaned", sorted(confirmed))

    def _set_central(self, live: dict[str, str]) -> None:
        desired = set(_json(self.app, "central", [])) & live.keys()
        actual = {
            name for name, roles in microovn.assigned_services().items() if "central" in roles
        }
        additions = desired - actual
        if additions:
            microovn.set_central(min(additions), enabled=True)
            return

        # Do not stop a central service until both DBs have committed its replacements.
        removals = actual - desired
        if not desired or not removals:
            return
        orphans = {entry["name"] for entry in self.departed.values()}
        remove = min(removals - orphans, default="")
        # Wait for each desired replacement to belong to both Raft clusters.
        addresses = {live[name].rsplit(":", 1)[0].strip("[]") for name in desired}
        if remove and any(
            all(addresses <= set(raft.get(db, [])) for db in microovn.DATABASES)
            for member in self.members.values()
            if (raft := _json(member, "raft", {}))
        ):
            microovn.set_central(remove, enabled=False)

    def _publish_access(self) -> None:
        if self.driver == self.unit.name:
            access = microovn.access()
            if not access:
                return
            if self.leader:
                self._remove_owned_secret(_ACCESS_LABEL)
                _set(self.data, "access-secret", None)
                _set(self.data, "access-digest", None)
                relation.publish_ovn(self.charm, *access)
                return
            target = self.app.get("leader", "")
            if target not in self.units:
                return
            cert = self.bag(target).get("recipient")
            if not cert:
                return
            plaintext = json.dumps(access, sort_keys=True)
            digest = _digest(self.generation + cert + plaintext)
            try:
                secret = self.charm.model.get_secret(label=_ACCESS_LABEL)
            except ops.SecretNotFoundError:
                content = {"sealed": ovn_peer_secrets.seal(cert, plaintext)}
                secret = self.unit.add_secret(content, label=_ACCESS_LABEL)
            else:
                if digest == self.data.get("access-digest"):
                    return
                secret.set_content({"sealed": ovn_peer_secrets.seal(cert, plaintext)})
            ovn_peer_secrets.grant(self.charm, secret, self.rel, self.units[target])
            _set(self.data, "access-secret", secret.id or secret.get_info().id)
            _set(self.data, "access-recipient", target)
            _set(self.data, "access-generation", self.generation)
            _set(self.data, "access-digest", digest)
        elif self.leader and self.driver in self.units:
            source = self.bag(self.driver)
            if (
                source.get("access-recipient") != self.unit.name
                or source.get("access-generation") != self.generation
            ):
                return
            try:
                secret = self.charm.model.get_secret(id=source["access-secret"])
                data = ovn_peer_secrets.open_secret(secret.get_content(refresh=True)["sealed"])
                northbound, southbound, credentials = json.loads(data)
            except (
                ops.SecretNotFoundError,
                ovn_peer_secrets.PeerSecretError,
                KeyError,
                ValueError,
            ):
                return
            relation.publish_ovn(self.charm, northbound, southbound, credentials)

    def _notes(self) -> tuple[str, ...]:
        notes = []
        if self.data.get("member") == "true":
            if not self.enabled:
                notes.append("MicroOVN clustering off, cluster left running")
            elif not self.data.get("host"):
                notes.append("MicroOVN chassis only, no host")
            else:
                notes.append(f"MicroOVN {self.data['services']}")
        if self.leader and self.driver in self.units:
            hosts = {
                entry["host"]
                for entry in self.registry.values()
                if entry["host"] and "central" in entry.get("services", "").split(",")
            }
            if self.enabled and len(hosts) < 3:
                notes.append(f"MicroOVN central on {len(hosts)} hosts")
            for name in _json(self.bag(self.driver), "orphans", []):
                notes.append(f"MicroOVN member {name} has no unit")
        return tuple(notes)

    def _join(self, live: dict[str, str], bootstrap: str | None) -> Outcome | None:
        if not self.data.get("encap"):
            return Outcome(ops.BlockedStatus("no ovn-underlay address"))
        if not self.data.get("address"):
            return Outcome(ops.WaitingStatus("no address on the microcloud-internal binding"))

        bootstrap_here = bootstrap == self.unit.name
        if bootstrap_here and (
            not self.data.get("host")
            or self.enrolled.get(self.unit.name) != (self.data["name"], self.data["address"])
        ):
            return Outcome(ops.WaitingStatus("waiting for MicroOVN bootstrap identity"))
        action = "bootstrap" if bootstrap_here else "join"
        name = self.data["name"]
        if name in live:
            return Outcome(
                ops.BlockedStatus(
                    f"cannot {action} MicroOVN: chassis or switch missing; see juju debug-log"
                )
            )
        token = "" if bootstrap_here else self._read_token()
        if not bootstrap_here and not token:
            return Outcome(ops.WaitingStatus("waiting for MicroOVN join token"))

        try:
            microovn.init(name, self.data["address"], self.data["encap"], token=token)
            if not self._record_local_member(microovn.members()):
                raise microovn.MicroOVNError(
                    "cluster member or its chassis and switch are missing"
                )
        except microovn.Starting:
            return Outcome(ops.MaintenanceStatus("waiting for MicroOVN to start"))
        except microovn.MicroOVNError as exc:
            logger.warning("Cannot %s MicroOVN: %s", action, exc)
            return Outcome(
                ops.BlockedStatus(f"cannot {action} MicroOVN: {exc}; see juju debug-log")
            )
        return None

    def reconcile(self, installed: bool) -> Outcome:
        """Observe local state, then reconcile this unit's current cluster duties."""
        self.publish_identity()
        if not self.enabled and not self.app.get("bootstrapped") and not self.data.get("member"):
            _set(self.data, "ready", None)
            return Outcome()
        # Only a marker read at hook entry is durable across an interrupted hook.
        bootstrap = self.app.get("bootstrap")
        try:
            _set(self.data, "recipient", ovn_peer_secrets.certificate())
            if not installed:
                _set(self.data, "ready", None)
                if self.leader:
                    self._plan({})
                    if self.driver != self.unit.name:
                        self._publish_access()
                if self.enabled:
                    return Outcome(
                        ops.BlockedStatus("microovn not installed; set microovn-channel")
                    )
                return Outcome(notes=self._notes())

            if self.enabled:
                microovn.prepare_daemon()
            _set(self.data, "ready", "true")
            try:
                live = microovn.members()
            except microovn.Starting:
                live = {}

            local_member = self._record_local_member(live)
            if self.leader:
                self._plan(live if local_member else {})

            if self.driver != self.unit.name:
                self._discard_token(_json(self.data, "join", {}), revoke=False)
                self._remove_owned_secret(_ACCESS_LABEL)
                _set(self.data, "access-secret", None)
                _set(self.data, "access-digest", None)

            if self.enabled and not local_member:
                if self.data.get("member") and not live:
                    return Outcome(ops.MaintenanceStatus("waiting for MicroOVN to start"))
                outcome = self._join(live, bootstrap)
                if outcome:
                    if self.leader and self.driver != self.unit.name:
                        self._publish_access()
                    return outcome
                live = microovn.members()
                if self.leader:
                    self._plan(live)

            driving = self.driver == self.unit.name and bool(live)
            departures_clean = self._departures(live) if driving else False
            self._raft()
            if driving and not self.enabled:
                self._discard_token(_json(self.data, "join", {}))
                _set(self.data, "join", None)
            elif departures_clean:
                self._refresh_request(live)
                self._set_central(live)
            self._publish_access()
        except microovn.Starting:
            return Outcome(ops.MaintenanceStatus("waiting for MicroOVN to start"))
        except (
            agent.AgentError,
            microovn.MicroOVNError,
            ops.ModelError,
            ovn_peer_secrets.PeerSecretError,
            snap.SnapError,
        ) as exc:
            logger.warning("Cannot reconcile MicroOVN: %s", exc)
            return Outcome(ops.BlockedStatus("cannot reconcile MicroOVN; see juju debug-log"))
        return Outcome(notes=self._notes())


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()
