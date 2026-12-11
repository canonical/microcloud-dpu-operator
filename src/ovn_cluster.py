# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Reconcile MicroOVN cluster membership, Raft state and peer secrets."""

import contextlib
import datetime
import hashlib
import json
import logging
import os
import socket
import uuid
from dataclasses import dataclass

import ops

import agent
import microovn
import network
import ovn_peer_secrets
import ovn_peers
import relation
import snap

logger = logging.getLogger(__name__)


class ClusterIdentityError(Exception):
    """The local MicroOVN cluster does not belong to this application."""


_JOIN_LABEL = "microovn-join-token"
_ACCESS_LABEL = "microovn-driver-access"
_REQUIRED = {"chassis", "switch"}


def choose_central(
    hosts: dict[str, str],
    current: set[str],
    orphans: set[str] | None = None,
    *,
    zones: dict[str, str] | None = None,
) -> set[str]:
    """Choose one placement change, preferring distinct known zones and hosts."""
    orphans = orphans or set()
    zones = zones or {}
    candidates = {name for name, host in hosts.items() if host and name not in orphans}
    current = current & hosts.keys()
    eligible = candidates | (current & orphans)
    target = 3 if len(eligible) >= 3 else 1

    def placement(members: set[str]) -> tuple[int, int, int]:
        known_hosts = [hosts[name] for name in members if hosts[name]]
        known_zones = {zones[name] for name in members if hosts[name] and zones.get(name)}
        # A single reported zone tells us nothing about spread.
        return len(known_hosts), max(0, len(known_zones) - 1), len(set(known_hosts))

    removable = current - orphans
    if len(current) > target and removable:
        return max((current - {name} for name in sorted(removable, reverse=True)), key=placement)

    additions = sorted(candidates - current)
    if len(current) < target and additions:
        return max((current | {name} for name in additions), key=placement)

    # Stage a replacement before the old central member can be removed from Raft.
    best = placement(current)
    replacement = ""
    for candidate in additions:
        for old in removable:
            score = placement(current - {old} | {candidate})
            if score > best:
                best, replacement = score, candidate
    return current | {replacement} if replacement else current


@dataclass
class Outcome:
    """The cluster status to display with the DPU pairing status."""

    status: ops.StatusBase | None = None
    notes: tuple[str, ...] = ()
    local_member: bool = False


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
        present = ovn_peers.goal_state_units()
        self.present = set(self.units) if present is None else present | {self.unit.name}
        self.registry = ovn_peers._json(self.app, "members", {})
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
        """Publish the local name, host, availability zone and binding addresses."""
        name = socket.gethostname().split(".", 1)[0]
        try:
            host = relation.derive_host(name, str(self.charm.config.get("host-pattern", "")))
        except ValueError:
            host = None
        address = network.internal_address(self.charm.model)
        encap = network.encap_address(self.charm.model)
        ovn_peers._set(self.data, "name", name)
        ovn_peers._set(self.data, "host", host)
        ovn_peers._set(self.data, "zone", os.environ.get("JUJU_AVAILABILITY_ZONE", "").strip())
        ovn_peers._set(
            self.data, "address", str(address) if address and not address.is_unspecified else ""
        )
        ovn_peers._set(
            self.data, "encap", str(encap) if encap and not encap.is_unspecified else ""
        )

    def _record_local_member(self, live: dict[str, str]) -> bool:
        name = self.data["name"]
        if name not in live:
            return False
        local_id = microovn.cluster_id()
        expected_id = self.app.get("cluster-id", "")
        if expected_id:
            if not local_id or local_id != expected_id:
                raise ClusterIdentityError("MicroOVN belongs to a different cluster")
        elif self.data.get("member") != "true" and self.app.get("bootstrap") != self.unit.name:
            raise ClusterIdentityError("MicroOVN is already initialized")
        services = microovn.services(name)
        if not services >= _REQUIRED:
            return False

        ovn_peers._set(self.data, "member", "true")
        ovn_peers._set(self.data, "services", ",".join(sorted(services)))
        ovn_peers._set(self.data, "cluster-id", local_id)
        if not self.data.get("agent-restarted"):
            # A unit that has yet to pair starts the agent with the new files anyway.
            if agent.active():
                agent.restart()
            ovn_peers._set(self.data, "agent-restarted", "true")
        return True

    def _plan(self, live: dict[str, str]) -> None:
        """The leader persists membership history and picks the next cluster operation."""
        ovn_peers._set(self.app, "leader", self.unit.name)
        members = self.members
        bootstrap = self.app.get("bootstrap")
        if members:
            ovn_peers._set(self.app, "bootstrapped", "true")
            if not self.app.get("cluster-id"):
                ordered = [bootstrap] if bootstrap in members else []
                ordered.extend(sorted(members.keys() - set(ordered), key=ovn_peers._unit_number))
                for unit in ordered:
                    cid = members[unit].get("cluster-id")
                    if cid:
                        ovn_peers._set(self.app, "cluster-id", cid)
                        break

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
            else min(members, key=ovn_peers._unit_number, default="")
        )
        if self.driver != driver or (driver and not self.generation):
            ovn_peers._set(
                self.app,
                "abandoned-join",
                self.app.get("join-name") or self.app.get("abandoned-join"),
            )
            ovn_peers._set(self.app, "driver", driver)
            ovn_peers._set(self.app, "driver-generation", uuid.uuid4().hex)
        driver_data = self.bag(driver) if driver else self.data
        retired = ovn_peers._json(driver_data, "retired", [])
        for unit in self.departed.keys() & set(retired):
            self.registry.pop(unit, None)
            self.departed.pop(unit, None)
        self._enroll()
        ovn_peers._write(self.app, "members", self.registry)
        request = ovn_peers._json(driver_data, "join", {})
        joining = request.get("unit")
        if (
            request.get("generation") == self.generation
            and joining in self.present
            and joining not in members
        ):
            ovn_peers._set(self.app, "joining", joining)
            ovn_peers._set(self.app, "join-name", request.get("name"))
        else:
            ovn_peers._set(self.app, "joining", None)
            ovn_peers._set(self.app, "join-name", None)
        if driver_data.get("token-generation") == self.generation:
            ovn_peers._set(self.app, "abandoned-join", None)

        if not self.enabled:
            return

        joined = [entry for entry in self.registry.values() if entry.get("services")]
        hosts = {entry["name"]: entry["host"] for entry in joined}
        zones = {entry["name"]: entry.get("zone", "") for entry in joined}
        orphans = {entry["name"] for unit, entry in self.registry.items() if unit in self.departed}
        actual = {
            entry["name"]
            for entry in self.registry.values()
            if "central" in entry.get("services", "").split(",")
        }
        if driver == self.unit.name and live:
            services = microovn.assigned_services()
            actual = {name for name, roles in services.items() if "central" in roles}
        desired = set(ovn_peers._json(self.app, "central", [])) & hosts.keys()
        if desired != actual and (desired - actual) & orphans:
            desired = actual
        if not desired or desired == actual:
            desired = choose_central(hosts, actual, orphans, zones=zones)
        ovn_peers._write(self.app, "central", sorted(desired))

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
            bootstrap = (
                self.unit.name
                if self.unit.name in ready
                else min(ready, key=ovn_peers._unit_number)
            )
            ovn_peers._set(self.app, "bootstrap", bootstrap)

    def _enroll(self) -> None:
        """Keep durable identities even for units that may have joined before publishing."""
        enrolled_names = {entry["name"]: unit for unit, entry in self.registry.items()}
        for unit in sorted(self.units.keys() & self.present, key=ovn_peers._unit_number):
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
                "zone": data.get("zone", ""),
                "services": data.get("services", "") if data.get("member") == "true" else "",
            }
            enrolled_names[name] = unit

    def _remove_owned_secret(self, label: str) -> None:
        with contextlib.suppress(ops.SecretNotFoundError):
            self.charm.model.get_secret(label=label).remove_all_revisions()

    def expired(self, secret: ops.Secret) -> None:
        """Forget an expired token and let the driver retry the join."""
        current = ovn_peers._json(self.data, "join", {})
        if secret.id == current.get("secret") or (secret.label or "").startswith(
            _JOIN_LABEL + "-"
        ):
            secret.remove_all_revisions()
            if secret.id == current.get("secret"):
                ovn_peers._set(self.data, "join", None)

    def _discard_token(self, request: dict[str, str], *, revoke: bool = True) -> None:
        if not request:
            return
        if revoke:
            microovn.revoke_token(request["name"])
        with contextlib.suppress(ops.SecretNotFoundError):
            self.charm.model.get_secret(id=request["secret"]).remove_all_revisions()

    def _refresh_request(self, live: dict[str, str]) -> None:
        """Issue at most one unit-targeted token for a DPU that is ready to join."""
        request = ovn_peers._json(self.data, "join", {})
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
                    secret = self.charm.model.get_secret(id=request["secret"])
                    secret.get_info()
                except ops.SecretNotFoundError:
                    pass
                else:
                    secret.grant(self.rel, unit=self.units[pending])
                    return
            self._discard_token(request)
            ovn_peers._set(self.data, "join", None)

        # The previous driver may have had a valid token out at election time.
        if self.data.get("token-generation") != self.generation:
            abandoned = {
                ovn_peers._json(self.bag(unit), "join", {}).get("name")
                for unit in self.units
                if unit != self.unit.name
            }
            abandoned.add(self.app.get("abandoned-join"))
            for name in sorted(name for name in abandoned if name):
                microovn.revoke_token(name)
            ovn_peers._set(self.data, "token-generation", self.generation)

        candidates = sorted(
            self.enrolled.keys() & self.units.keys() & self.present - members.keys(),
            key=ovn_peers._unit_number,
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
            label = f"{_JOIN_LABEL}-{ovn_peers._unit_number(unit)}"
            try:
                secret = self.charm.model.get_secret(label=label)
            except ops.SecretNotFoundError:
                secret = self.unit.add_secret(content, label=label, expire=expiry)
            else:
                secret.set_content(content)
                secret.set_info(expire=expiry)
            secret.grant(self.rel, unit=self.units[unit])
            ovn_peers._write(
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
        request = ovn_peers._json(self.bag(self.driver), "join", {})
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
        worker = min(running_central, key=ovn_peers._unit_number, default="")
        cleaned = ovn_peers._json(self.bag(worker), "raft-cleaned", []) if worker else []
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

        ovn_peers._write(self.data, "orphans", sorted(orphans))
        ovn_peers._write(self.data, "retired", sorted(retired))
        ovn_peers._write(self.data, "raft-cleanup", cleanup)
        ovn_peers._set(self.data, "raft-worker", worker if cleanup else "")
        return not cleanup

    def _raft(self) -> None:
        """A central member reports committed addresses, OVN DB health, and local kicks."""
        if "central" not in self.data.get("services", "").split(","):
            ovn_peers._set(self.data, "raft", None)
            ovn_peers._set(self.data, "raft-cleaned", None)
            ovn_peers._set(self.data, "ovn-db-impaired", None)
            return
        impaired = sorted(db for db in microovn.DATABASES if not microovn.raft_healthy(db))
        ovn_peers._set(self.data, "ovn-db-impaired", ",".join(impaired))
        if self.driver not in self.units:
            return
        driver_data = self.bag(self.driver)
        cleanup = (
            ovn_peers._json(driver_data, "raft-cleanup", {})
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
        ovn_peers._write(self.data, "raft", stable)
        ovn_peers._write(self.data, "raft-cleaned", sorted(confirmed))

    def _impaired_ovn_dbs(self) -> list[str]:
        """Return OVN database names lacking Raft quorum on this unit or (for leader) central."""
        impaired: set[str] = set()
        if "central" in self.data.get("services", "").split(","):
            impaired.update(db for db in self.data.get("ovn-db-impaired", "").split(",") if db)
        if self.leader:
            for member in self.members.values():
                if "central" in member.get("services", "").split(","):
                    impaired.update(
                        db for db in member.get("ovn-db-impaired", "").split(",") if db
                    )
        return sorted(impaired)

    def _ovn_dbs_verified_healthy(self) -> bool:
        """Return whether at least one central member reports healthy OVN databases."""
        if "central" in self.data.get("services", "").split(","):
            return not self.data.get("ovn-db-impaired")
        if self.leader:
            central = [
                member
                for member in self.members.values()
                if "central" in member.get("services", "").split(",")
            ]
            return bool(central) and all(not m.get("ovn-db-impaired") for m in central)
        return False

    def _set_central(self, live: dict[str, str]) -> None:
        desired = set(ovn_peers._json(self.app, "central", [])) & live.keys()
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
            if (raft := ovn_peers._json(member, "raft", {}))
        ):
            microovn.set_central(remove, enabled=False)

    def _publish_access(self) -> None:
        if self.driver == self.unit.name:
            access = microovn.access()
            if not access:
                return
            if self.leader:
                self._remove_owned_secret(_ACCESS_LABEL)
                ovn_peers._set(self.data, "access-secret", None)
                ovn_peers._set(self.data, "access-digest", None)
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
                if digest != self.data.get("access-digest"):
                    secret.set_content({"sealed": ovn_peer_secrets.seal(cert, plaintext)})
            secret.grant(self.rel, unit=self.units[target])
            ovn_peers._set(self.data, "access-secret", secret.id or secret.get_info().id)
            ovn_peers._set(self.data, "access-recipient", target)
            ovn_peers._set(self.data, "access-generation", self.generation)
            ovn_peers._set(self.data, "access-digest", digest)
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
                ops.ModelError,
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
            for name in ovn_peers._json(self.bag(self.driver), "orphans", []):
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
        if live:
            return Outcome(ops.BlockedStatus("MicroOVN is already initialized"))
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

    def _observe_live(self) -> tuple[dict[str, str], bool]:
        try:
            return microovn.members(), False
        except microovn.Starting:
            return {}, False
        except microovn.MicroOVNError as exc:
            if self.data.get("member") == "true":
                logger.warning("Cannot reach MicroOVN control plane: %s", exc)
                return {}, True
            raise

    def _clear_stale_driver_state(self) -> None:
        request = ovn_peers._json(self.data, "join", {})
        if request:
            self._discard_token(request, revoke=False)
            new_driver_rotated = (
                not self.driver
                or self.app.get("abandoned-join") == request.get("name")
                or (
                    self.driver in self.units
                    and self.bag(self.driver).get("token-generation") == self.generation
                )
            )
            if new_driver_rotated:
                ovn_peers._set(self.data, "join", None)
        self._remove_owned_secret(_ACCESS_LABEL)
        ovn_peers._set(self.data, "access-secret", None)
        ovn_peers._set(self.data, "access-digest", None)

    def _drive_cluster(self, live: dict[str, str], control_plane_error: bool) -> bool:
        driving = self.driver == self.unit.name and bool(live)
        departures_clean = False
        try:
            departures_clean = self._departures(live) if driving else False
        except microovn.MicroOVNError as exc:
            if self.data.get("member") == "true":
                logger.warning("Cannot manage MicroOVN membership: %s", exc)
                control_plane_error = True
            else:
                raise

        self._raft()
        try:
            if driving and not self.enabled:
                self._discard_token(ovn_peers._json(self.data, "join", {}))
                ovn_peers._set(self.data, "join", None)
            elif departures_clean:
                self._refresh_request(live)
                self._set_central(live)
            self._publish_access()
        except microovn.MicroOVNError as exc:
            if self.data.get("member") == "true":
                logger.warning("Cannot manage MicroOVN membership: %s", exc)
                control_plane_error = True
            else:
                raise
        return control_plane_error

    def _status_outcome(self, control_plane_error: bool, local_member: bool) -> Outcome:
        impaired = self._impaired_ovn_dbs()
        if impaired:
            return Outcome(
                ops.BlockedStatus(
                    f"OVN database access impaired ({', '.join(impaired)} no quorum)"
                ),
                notes=self._notes(),
                local_member=local_member,
            )
        if control_plane_error:
            detail = (
                "cannot manage MicroOVN membership; OVN databases healthy"
                if self._ovn_dbs_verified_healthy()
                else "cannot manage MicroOVN membership"
            )
            return Outcome(
                ops.WaitingStatus(detail), notes=self._notes(), local_member=local_member
            )
        return Outcome(notes=self._notes(), local_member=local_member)

    def reconcile(self, installed: bool) -> Outcome:
        """Observe local state, then reconcile this unit's current cluster duties."""
        self.publish_identity()
        if not self.enabled and not self.app.get("bootstrapped") and not self.data.get("member"):
            ovn_peers._set(self.data, "ready", None)
            return Outcome()
        # Only a marker read at hook entry is durable across an interrupted hook.
        bootstrap = self.app.get("bootstrap")
        try:
            ovn_peers._set(self.data, "recipient", ovn_peer_secrets.certificate())
            if not installed:
                ovn_peers._set(self.data, "ready", None)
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
            live, control_plane_error = self._observe_live()
            local_member = self._record_local_member(live)
            ovn_peers._set(self.data, "ready", "true" if local_member or not live else None)
            if self.leader:
                self._plan(live if local_member else {})

            if self.driver != self.unit.name:
                self._clear_stale_driver_state()

            if self.enabled and not local_member and not control_plane_error:
                if self.data.get("member") and not live:
                    return Outcome(ops.MaintenanceStatus("waiting for MicroOVN to start"))
                outcome = self._join(live, bootstrap)
                if outcome:
                    if self.leader and self.driver != self.unit.name:
                        self._publish_access()
                    return outcome
                local_member = True
                live = microovn.members()
                if self.leader:
                    self._plan(live)

            control_plane_error = self._drive_cluster(live, control_plane_error)
            return self._status_outcome(control_plane_error, local_member)
        except ClusterIdentityError as exc:
            ovn_peers._set(self.data, "ready", None)
            logger.warning("MicroOVN cluster identity mismatch: %s", exc)
            return Outcome(ops.BlockedStatus(str(exc)))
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


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()
