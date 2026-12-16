#!/usr/bin/env python3
# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Charm that runs the LXD DPU agent on a BlueField DPU."""

import logging
import socket
from pathlib import Path

import ops

import agent
import firewall
import microovn
import network
import ovn_cluster
import ovn_peers
import relation
import snap

logger = logging.getLogger(__name__)

# How a note added to a paired unit's status weighs on it, least first.
_SEVERITY = (ops.ActiveStatus, ops.WaitingStatus, ops.BlockedStatus)


class MicroCloudDPUCharm(ops.CharmBase):
    """Reconciles the LXD DPU agent on this DPU."""

    _stored = ops.StoredState()

    def __init__(self, framework: ops.Framework) -> None:
        super().__init__(framework)
        self._queued = ""
        self._stuck_refresh = ""
        # restart_pending: the charm connected a plug the running agent has not restarted for.
        self._stored.set_default(
            resource_digest="", owner="", paired_address="", restart_pending=False
        )
        # What does not stop pairing and is reported with it in the unit's status.
        self._notes: list[tuple[type[ops.StatusBase], str]] = []
        framework.observe(self.on.install, self._reconcile)
        # nftables tables do not survive a reboot; start puts the filter back.
        framework.observe(self.on.start, self._reconcile)
        framework.observe(self.on.config_changed, self._reconcile)
        framework.observe(self.on.upgrade_charm, self._reconcile)
        framework.observe(self.on.update_status, self._reconcile)
        framework.observe(self.on[relation.RELATION].relation_created, self._reconcile)
        framework.observe(self.on[relation.RELATION].relation_joined, self._reconcile)
        framework.observe(self.on[relation.RELATION].relation_changed, self._reconcile)
        framework.observe(self.on[relation.RELATION].relation_departed, self._on_host_departed)
        framework.observe(self.on[relation.RELATION].relation_broken, self._reconcile)
        framework.observe(self.on.secret_changed, self._reconcile)
        framework.observe(self.on.secret_expired, self._on_secret_expired)
        framework.observe(self.on.secret_remove, self._on_secret_remove)
        framework.observe(self.on.leader_elected, self._reconcile)
        framework.observe(self.on[ovn_peers.RELATION].relation_created, self._reconcile)
        framework.observe(self.on[ovn_peers.RELATION].relation_joined, self._reconcile)
        framework.observe(self.on[ovn_peers.RELATION].relation_changed, self._reconcile)
        framework.observe(self.on[ovn_peers.RELATION].relation_departed, self._reconcile)
        framework.observe(self.on.refresh_pairing_action, self._on_refresh_pairing)
        framework.observe(self.on.skip_microovn_refresh_action, self._on_skip_microovn_refresh)

    def _snap_resource(self) -> Path | None:
        """Return the attached lxd-dpu-agent snap, or None when none or an empty file is attached."""
        try:
            path = self.model.resources.fetch(snap.SNAP_NAME)
        except (ops.ModelError, NameError):
            return None

        return path if path.stat().st_size > 0 else None

    def _install_snap(self) -> None:
        """Install the agent snap from the resource if one is attached, else from the channel."""
        devmode = bool(self.config.get("snap-allow-devmode"))
        resource = self._snap_resource()
        if resource is not None:
            digest = snap.file_digest(resource)
            if digest != self._stored.resource_digest or snap.installed() is None:
                snap.install_file(resource, devmode)
                self._stored.resource_digest = digest
        else:
            channel = str(self.config.get("snap-channel") or snap.DEFAULT_CHANNEL)
            snap.install_channel(channel, devmode)
            self._stored.resource_digest = ""

        snap.hold()

    def _microovn(self, rel: ops.Relation | None) -> ops.StatusBase | None:
        """Install microovn, and refresh it on this unit's turn; return a status if not ready.

        Installing is immediate, as there is nothing to disrupt. A refresh restarts
        MicroOVN's switch and BIRD, so the leader lets one unit at a time refresh
        and only hands off the turn once the refreshed unit is serving again.
        """
        self._queued = ""
        self._stuck_refresh = ""
        channel = ovn_peers.channel_name(str(self.config.get("microovn-channel") or ""))
        clustering = bool(self.config.get("ovn-cluster"))
        try:
            if channel and microovn.installed() is None:
                microovn.install_channel(channel)
        except snap.SnapError as exc:
            logger.error("Cannot install MicroOVN: %s", exc)
            return ops.BlockedStatus(f"cannot install {microovn.SNAP_NAME}; see juju debug-log")

        current = ovn_peers.channel_of(microovn.installed())
        refreshed = False
        if channel and current not in ("", channel):
            if rel is not None and ovn_peers.turn(rel, self.app) == self.unit.name:
                self.unit.status = ops.MaintenanceStatus("refreshing MicroOVN")
                try:
                    microovn.install_channel(channel)
                except snap.SnapError as exc:
                    logger.error("Cannot refresh MicroOVN: %s", exc)
                    ovn_peers.publish_refresh_error(rel, self.unit, str(exc))
                    if self.unit.is_leader():
                        ovn_peers.lead(rel, self.app, self.unit, channel)
                    return ops.BlockedStatus(
                        f"cannot refresh {microovn.SNAP_NAME}; see juju debug-log"
                    )
                current = ovn_peers.channel_of(microovn.installed())
                refreshed = True
            else:
                self._queued = f"MicroOVN refresh to {channel} queued"

        if current and (channel or clustering) and not microovn.hold() and clustering:
            return ops.BlockedStatus("cannot hold MicroOVN refreshes; see juju debug-log")

        if rel is not None:
            holding_turn = (
                bool(channel)
                and current == channel
                and ovn_peers.turn(rel, self.app) == self.unit.name
                and (refreshed or rel.data[self.unit].get(ovn_peers.CHANNEL_KEY) != channel)
            )
            if holding_turn:
                data = rel.data[self.unit]
                is_member = data.get("member") == "true"
                is_central = "central" in data.get("services", "").split(",")
                if not microovn.ready(member=is_member, central=is_central):
                    ovn_peers.publish_refresh_error(rel, self.unit, "")
                    return ops.MaintenanceStatus("waiting for refreshed MicroOVN to be ready")
            ovn_peers.publish_refresh_error(rel, self.unit, "")
            ovn_peers.publish_channel(rel, self.unit, current)
            if self.unit.is_leader():
                ovn_peers.lead(rel, self.app, self.unit, channel)
                self._stuck_refresh = ovn_peers.stuck_refresh(rel, self.app, self.unit)

        return None

    def _on_secret_expired(self, event: ops.SecretExpiredEvent) -> None:
        peer = self.model.get_relation(ovn_peers.RELATION)
        if peer is not None:
            ovn_cluster.Cluster(self, peer).expired(event.secret)
        self._reconcile(event)

    def _on_secret_remove(self, event: ops.SecretRemoveEvent) -> None:
        event.remove_revision()

    def _on_host_departed(self, event: ops.RelationDepartedEvent) -> None:
        """Unpair when the owning MicroCloud unit leaves: LXD drops its constituents with it."""
        departing = event.departing_unit
        if departing is not None and departing.name == self._stored.owner and not self._unpair():
            return

        self._reconcile(event)

    def _on_refresh_pairing(self, event: ops.ActionEvent) -> None:
        """Forget the host, so the owning MicroCloud unit issues a new token."""
        if not self._unpair():
            event.fail("cannot unpair; see juju debug-log")
            return

        self._reconcile(event)
        event.set_results({"status": self.unit.status.message})

    def _on_skip_microovn_refresh(self, event: ops.ActionEvent) -> None:
        """Leader: bypass a stuck unit for the current microovn-channel refresh."""
        if not self.unit.is_leader():
            event.fail("run this action on the leader unit")
            return
        peer = self.model.get_relation(ovn_peers.RELATION)
        if peer is None:
            event.fail("no ovn peer relation")
            return
        channel = ovn_peers.channel_name(str(self.config.get("microovn-channel") or ""))
        if not channel:
            event.fail("microovn-channel is not set")
            return
        target_unit = str(event.params.get("unit") or "").strip()
        skipped = ovn_peers.skip_refresh(peer, self.app, self.unit, channel, target_unit)
        if not skipped:
            message = (
                f"unknown unit {target_unit}"
                if target_unit
                else "no MicroOVN refresh turn to skip"
            )
            event.fail(message)
            return
        self._reconcile(event)
        event.set_results({"skipped": skipped, "next": ovn_peers.turn(peer, self.app)})

    def _unpair(self) -> bool:
        """Undo the pairing and the filter; return False and block if that fails."""
        try:
            if agent.paired():
                agent.unpair()
            firewall.remove()
        except (agent.AgentError, firewall.FirewallError) as exc:
            logger.error("Cannot unpair: %s", exc)
            self.unit.status = ops.BlockedStatus("cannot unpair; see juju debug-log")
            return False

        self._stored.owner = ""
        self._stored.paired_address = ""
        return True

    def _reconcile(self, event: ops.EventBase) -> None:
        """Bring the unit to its desired state; the single entry point for every hook."""
        self._notes = []
        try:
            self._install_snap()
        except snap.SnapError as exc:
            logger.error("Cannot install the agent snap: %s", exc)
            self.unit.status = ops.BlockedStatus(
                f"cannot install {snap.SNAP_NAME}; see juju debug-log"
            )
            return

        peer = (
            None
            if isinstance(event, ops.InstallEvent)
            else self.model.get_relation(ovn_peers.RELATION)
        )
        microovn_status = self._microovn(peer)

        self._connect_plugs(microovn.installed() is not None)
        self._note_snap()

        outcome = ovn_cluster.Outcome()
        if microovn_status is None:
            if peer is not None:
                outcome = ovn_cluster.Cluster(self, peer).reconcile(
                    microovn.installed() is not None
                )
            elif self.config.get("ovn-cluster") and microovn.installed() is None:
                outcome = ovn_cluster.Outcome(
                    ops.BlockedStatus("microovn not installed; set microovn-channel")
                )

        self._reconcile_pairing(outcome.local_member)
        if microovn_status is not None:
            self.unit.status = microovn_status
        elif outcome.status is not None:
            self.unit.status = outcome.status
        elif outcome.notes:
            status = self.unit.status
            self.unit.status = type(status)("; ".join((status.message, *outcome.notes)))

        if self._stuck_refresh and microovn_status is None:
            note = f"MicroOVN refresh stuck on {self._stuck_refresh}; run skip-microovn-refresh"
            self.unit.status = ops.BlockedStatus(f"{self.unit.status.message}; {note}")

    def _reconcile_pairing(self, ovn_member: bool) -> None:
        dpu_agent_network = str(self.config.get("dpu-agent-network", ""))
        try:
            address = network.agent_address(self.model, dpu_agent_network)
        except ValueError as exc:
            self.unit.status = ops.BlockedStatus(f"invalid dpu-agent-network: {exc}")
            return
        except network.NetworkError as exc:
            self.unit.status = ops.BlockedStatus(str(exc))
            return

        if address is None:
            self.unit.status = ops.WaitingStatus(f"no address on the {network.BINDING} binding")
            return

        port = int(self.config.get("agent-port", 8443))
        try:
            listen = network.listen_address(address, port)
        except ValueError as exc:
            self.unit.status = ops.BlockedStatus(f"invalid agent address: {exc}")
            return

        try:
            if snap.listen_address() != listen:
                snap.configure(listen)
        except snap.SnapError as exc:
            logger.error("Cannot configure the agent: %s", exc)
            self.unit.status = ops.BlockedStatus(
                f"cannot configure {snap.SNAP_NAME}; see juju debug-log"
            )
            return

        self._pair(listen, port, ovn_member)

        # Appended rather than set, so the pairing status stays visible.
        if self._queued and isinstance(self.unit.status, ops.ActiveStatus):
            self.unit.status = ops.ActiveStatus(f"{self.unit.status.message}; {self._queued}")

    def _connect_plugs(self, microovn: bool) -> None:
        """Keep the agent's plugs connected, and restart a running agent that gained one.

        The charm remembers a connection until the agent restarts for it: snapd keeps
        the connection, so a later hook finds nothing to connect, and only the charm
        knows the running agent predates it. A stopped agent sees every connection
        when it starts. A failure does not stop pairing; it shows in the status once
        the DPU is paired, and every later hook tries again.
        """
        try:
            for plug, slot in snap.missing_plugs(microovn):
                snap.connect(plug, slot)
                # Kept if a later plug fails, so the agent restarts once that one connects.
                self._stored.restart_pending = True
            if self._stored.restart_pending and agent.active():
                agent.restart()
            self._stored.restart_pending = False
        except (snap.SnapError, agent.AgentError) as exc:
            logger.error("Cannot connect the agent's interfaces: %s", exc)
            self._notes.append(
                (ops.BlockedStatus, "cannot connect the agent's interfaces; see juju debug-log")
            )

    def _note_snap(self) -> None:
        """Note what is provisional in how the agent snap is installed.

        A snap in devmode runs outside snapd's confinement. A snap from the
        store has manually connected interfaces when the store did not have
        snapd connect them, so this charm did.
        """
        try:
            if snap.devmode():
                self._notes.append((ops.ActiveStatus, "agent snap in devmode"))
            if snap.from_store() and snap.manual_plugs():
                self._notes.append((ops.ActiveStatus, "interfaces connected manually"))
        except snap.SnapError as exc:
            logger.warning("Cannot read how the agent snap is installed: %s", exc)

    def _pair(self, listen: str, port: int, ovn_member: bool) -> None:
        """Publish this DPU to its host, and report how far pairing has got."""
        rel = self.model.get_relation(relation.RELATION)
        if rel is None:
            # Also on relation-broken, where ops no longer lists the relation.
            if not self._unpair():
                return
            self.unit.status = ops.BlockedStatus(f"needs {relation.RELATION} relation")
            return

        # The constituent name is the short hostname: MAAS may hand out an FQDN.
        name = socket.gethostname().split(".", 1)[0]
        try:
            host = relation.derive_host(name, str(self.config.get("host-pattern", "")))
        except ValueError as exc:
            self.unit.status = ops.BlockedStatus(str(exc))
            return

        if host is None:
            self.unit.status = ops.BlockedStatus(f"cannot derive host from {name}")
            return

        # LXD keeps the address the agent joined with, so a new one needs a new pairing.
        if agent.paired() and self._stored.paired_address not in ("", listen):
            logger.info("Agent address moved from %s to %s", self._stored.paired_address, listen)
            if not self._unpair():
                return

        relation.publish(
            rel, self.unit, name=name, host=host, address=listen, joined=agent.paired()
        )

        owner = relation.find_host(rel, host)
        if owner is None:
            self.unit.status = ops.WaitingStatus(f"no microcloud unit for host {host}")
            return

        self._stored.owner = owner.unit.name

        if owner.dpu_agent_address is None:
            self.unit.status = ops.WaitingStatus(f"host {host} has no DPU agent address")
            return

        # Before the join: LXD connects back to the agent while it joins.
        try:
            firewall.apply(port, owner.dpu_agent_address)
        except firewall.FirewallError as exc:
            logger.error("%s", exc)
            self.unit.status = ops.BlockedStatus(
                "cannot filter the agent port; see juju debug-log"
            )
            return

        if not agent.paired():
            if self.config.get("ovn-cluster") and (
                not ovn_member or not microovn.integration_bridge_ready()
            ):
                self.unit.status = ops.WaitingStatus(
                    "waiting for MicroOVN membership and br-int before pairing"
                )
                return

            token = self._token(owner)
            if token is None:
                self.unit.status = ops.WaitingStatus("waiting for join token")
                return

            try:
                agent.join(token)
            except agent.AgentError as exc:
                # Every hook retries with the same token; only a refusal needs the operator.
                logger.error("Cannot join %s: %s", host, exc)
                retry = isinstance(exc, agent.JoinRetryError)
                status = ops.WaitingStatus if retry else ops.BlockedStatus
                self.unit.status = status(f"cannot join {host}: {exc}")
                return

            relation.publish(rel, self.unit, name=name, host=host, address=listen, joined=True)

        self._stored.paired_address = listen

        try:
            agent.start()
        except agent.AgentError as exc:
            logger.error("%s", exc)
            self.unit.status = ops.BlockedStatus(f"{exc}; see juju debug-log")
            return

        status, message = ops.ActiveStatus, f"paired with {host}"
        for kind, note in self._notes:
            message += f"; {note}"
            status = max(status, kind, key=_SEVERITY.index)
        self.unit.status = status(message)

    def _token(self, owner: relation.Host) -> str | None:
        """Return the join token the owning host shared with this unit, if any.

        The token stays in memory: it goes to the agent as an argument, never to disk.
        """
        secret_id = owner.tokens.get(self.unit.name)
        if not secret_id:
            return None

        try:
            secret = self.model.get_secret(id=secret_id)
            token = secret.get_content(refresh=True).get("token", "")
        except ops.ModelError as exc:  # Includes SecretNotFoundError.
            logger.info("Join token %s is not readable yet: %s", secret_id, exc)
            return None

        return token or None


if __name__ == "__main__":  # pragma: nocover
    ops.main(MicroCloudDPUCharm)
