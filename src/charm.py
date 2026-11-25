#!/usr/bin/env python3
# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Charm that runs the LXD DPU agent on a BlueField DPU."""

import logging

import ops

logger = logging.getLogger(__name__)


class MicroCloudDPUCharm(ops.CharmBase):
    """Reconciles the LXD DPU agent on this DPU."""

    def __init__(self, framework: ops.Framework) -> None:
        super().__init__(framework)
        framework.observe(self.on.install, self._reconcile)
        framework.observe(self.on.config_changed, self._reconcile)
        framework.observe(self.on.upgrade_charm, self._reconcile)
        framework.observe(self.on.update_status, self._reconcile)

    def _reconcile(self, _: ops.EventBase) -> None:
        """Bring the unit to its desired state; the single entry point for every hook."""
        self.unit.status = ops.WaitingStatus("not paired with a host")


if __name__ == "__main__":  # pragma: nocover
    ops.main(MicroCloudDPUCharm)
