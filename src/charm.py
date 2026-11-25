#!/usr/bin/env python3
# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Charm that runs the LXD DPU agent on a BlueField DPU."""

import logging
import socket
from pathlib import Path

import ops

import network
import relation
import snap

logger = logging.getLogger(__name__)


class MicroCloudDPUCharm(ops.CharmBase):
    """Reconciles the LXD DPU agent on this DPU."""

    _stored = ops.StoredState()

    def __init__(self, framework: ops.Framework) -> None:
        super().__init__(framework)
        self._stored.set_default(resource_digest="")
        framework.observe(self.on.install, self._reconcile)
        framework.observe(self.on.config_changed, self._reconcile)
        framework.observe(self.on.upgrade_charm, self._reconcile)
        framework.observe(self.on.update_status, self._reconcile)
        framework.observe(self.on[relation.RELATION].relation_joined, self._reconcile)
        framework.observe(self.on[relation.RELATION].relation_changed, self._reconcile)
        framework.observe(self.on[relation.RELATION].relation_departed, self._reconcile)
        framework.observe(self.on[relation.RELATION].relation_broken, self._reconcile)

    def _snap_resource(self) -> Path | None:
        """Return the attached lxd-dpu-agent snap, or None when none or an empty file is attached."""
        try:
            path = self.model.resources.fetch(snap.SNAP_NAME)
        except (ops.ModelError, NameError):
            return None

        return path if path.stat().st_size > 0 else None

    def _install_snap(self) -> None:
        """Install the agent snap from the resource if one is attached, else from the channel."""
        resource = self._snap_resource()
        if resource is not None:
            digest = snap.file_digest(resource)
            if digest != self._stored.resource_digest or snap.installed() is None:
                snap.install_file(resource)
                self._stored.resource_digest = digest
        else:
            channel = str(self.config.get("snap-channel") or snap.DEFAULT_CHANNEL)
            snap.install_channel(channel)
            self._stored.resource_digest = ""

        snap.hold()

    def _reconcile(self, _: ops.EventBase) -> None:
        """Bring the unit to its desired state; the single entry point for every hook."""
        try:
            self._install_snap()
        except snap.SnapError as exc:
            logger.error("Cannot install the agent snap: %s", exc)
            self.unit.status = ops.BlockedStatus(
                f"cannot install {snap.SNAP_NAME}; see juju debug-log"
            )
            return

        address = network.internal_address(self.model)
        if address is None:
            self.unit.status = ops.WaitingStatus(f"no address on the {network.BINDING} binding")
            return

        try:
            listen = network.listen_address(address, int(self.config.get("agent-port", 8443)))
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

        self._pair(listen)

    def _pair(self, listen: str) -> None:
        """Publish this DPU to its host, and report how far pairing has got."""
        rel = self.model.get_relation(relation.RELATION)
        if rel is None:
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

        relation.publish(rel, self.unit, name=name, host=host, address=listen, joined=False)

        owner = relation.find_host(rel, host)
        if owner is None:
            self.unit.status = ops.WaitingStatus(f"no microcloud unit for host {host}")
            return

        self.unit.status = ops.WaitingStatus("waiting for join token")


if __name__ == "__main__":  # pragma: nocover
    ops.main(MicroCloudDPUCharm)
