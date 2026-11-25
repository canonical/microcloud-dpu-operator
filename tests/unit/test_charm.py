# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

from ops import testing

from charm import MicroCloudDPUCharm


def test_install_waits_for_pairing():
    ctx = testing.Context(MicroCloudDPUCharm)

    state = ctx.run(ctx.on.install(), testing.State())

    assert state.unit_status == testing.WaitingStatus("not paired with a host")
