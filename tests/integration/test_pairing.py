# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Pairing DPUs with a MicroCloud host over the lxd_dpu relation.

One MicroCloud unit stands in for the host and two machines stand in for its
DPUs, renamed <host>-dpu-0 and <host>-dpu-1 so the default host-pattern
matches. The tests share one model and run in file order.
"""

from __future__ import annotations

import json
from pathlib import Path

import jubilant
import pytest

from tests.integration.helpers import (
    DEPLOY_TIMEOUT,
    DPU_APP,
    HOST_APP,
    LXD_ONLY_CONFIG,
    can_connect,
    constituents,
    exec_unit,
    host_databag,
    hostname,
    listen_address,
    rename_machine,
    sideload_lxd,
    units,
    wait_for,
)

HOST_UNIT = f"{HOST_APP}/0"


def dpu_names(juju: jubilant.Juju) -> dict[str, str]:
    """Map each DPU unit to its constituent name, its hostname."""
    return {unit: hostname(juju, unit) for unit in units(juju.status(), DPU_APP)}


def wait_paired(juju: jubilant.Juju, count: int) -> None:
    """Wait until ``count`` DPU units are paired and the host reports no DPU problem."""

    def ready(status: jubilant.Status) -> bool:
        dpus = status.apps.get(DPU_APP)
        host = status.apps[HOST_APP].units.get(HOST_UNIT)
        return (
            dpus is not None
            and len(dpus.units) == count
            and all(
                unit.workload_status.current == "active"
                and unit.workload_status.message.startswith("paired with ")
                for unit in dpus.units.values()
            )
            and host is not None
            and host.workload_status.current == "active"
            and "DPU" not in host.workload_status.message
        )

    wait_for(juju, ready, apps=(HOST_APP, DPU_APP))


def wait_constituents(juju: jubilant.Juju, expected: set[str], *, reachable: bool) -> None:
    """Wait until LXD lists exactly ``expected``, each trusted and, if asked, reachable."""

    def ready(_: jubilant.Status) -> bool:
        current = constituents(juju, HOST_UNIT)
        return set(current) == expected and all(
            item["state"]["trusted"] and (item["state"]["reachable"] or not reachable)
            for item in current.values()
        )

    wait_for(juju, ready, apps=(HOST_APP, DPU_APP))


@pytest.mark.juju_setup
def test_deploy(
    juju: jubilant.Juju,
    charm_path: Path,
    microcloud_charm_path: Path,
    agent_snap: Path,
    lxd_channel: str,
    lxd_binaries: Path | None,
    base: str,
) -> None:
    """A one-unit MicroCloud forms its cluster; the DPUs wait for the relation."""
    juju.deploy(
        microcloud_charm_path,
        app=HOST_APP,
        base=base,
        config={**LXD_ONLY_CONFIG, "snap-channel-lxd": lxd_channel},
    )
    wait_for(
        juju,
        lambda status: jubilant.all_active(status, HOST_APP),
        apps=(HOST_APP,),
        timeout=DEPLOY_TIMEOUT,
    )
    if lxd_binaries is not None:
        sideload_lxd(juju, HOST_UNIT, lxd_binaries)
    api = json.loads(exec_unit(juju, HOST_UNIT, "lxc query /1.0"))
    assert "cluster_constituents" in api["api_extensions"], (
        "MicroCloud's LXD has no constituents API"
    )
    host = hostname(juju, HOST_UNIT)

    before = set(juju.status().machines)
    juju.add_machine(base=base, num_machines=2)
    status = wait_for(
        juju,
        lambda status: (
            all(
                machine.machine_status.current == "running"
                for name, machine in status.machines.items()
                if name not in before
            )
            and len(status.machines) == len(before) + 2
        ),
        apps=(HOST_APP,),
    )
    machines = sorted(set(status.machines) - before, key=int)
    for index, machine in enumerate(machines):
        rename_machine(juju, machine, f"{host}-dpu-{index}")

    juju.deploy(
        charm_path,
        app=DPU_APP,
        base=base,
        num_units=2,
        to=machines,
        resources={"lxd-dpu-agent": str(agent_snap)},
    )
    wait_for(
        juju,
        lambda status: (
            jubilant.all_blocked(status, DPU_APP)
            and all(
                unit.workload_status.message == "needs host relation"
                for unit in status.apps[DPU_APP].units.values()
            )
        ),
        apps=(DPU_APP,),
        timeout=DEPLOY_TIMEOUT,
    )


def test_relate_pairs_both_dpus(juju: jubilant.Juju) -> None:
    """Relating pairs each DPU, and LXD trusts and reaches both."""
    juju.integrate(f"{DPU_APP}:host", f"{HOST_APP}:dpus")
    wait_paired(juju, 2)

    host = hostname(juju, HOST_UNIT)
    for unit in units(juju.status(), DPU_APP):
        message = juju.status().apps[DPU_APP].units[unit].workload_status.message
        # Notes on how the agent snap is installed may follow the pairing.
        assert message.split(";")[0] == f"paired with {host}"

    wait_constituents(juju, set(dpu_names(juju).values()), reachable=True)
    for item in constituents(juju, HOST_UNIT).values():
        assert item["type"] == "dpu", item
        assert item["member"] == host, item


def test_tokens_are_dropped_once_trusted(juju: jubilant.Juju) -> None:
    """The host stops listing a DPU's token once LXD trusts it.

    The host drops a token in the first hook that finds the DPU both joined and
    trusted. LXD can trust it after the host's last relation hook, so this waits
    for the next one, at worst the next update-status.
    """
    data = host_databag(juju)
    assert data is not None, f"{DPU_APP} lists no {HOST_UNIT} on the host relation"
    assert data.get("member"), f"{HOST_UNIT} publishes no member: {data}"

    def dropped(_: jubilant.Status) -> bool:
        data = host_databag(juju)
        return data is not None and not json.loads(data.get("tokens") or "{}")

    wait_for(juju, dropped, apps=(HOST_APP, DPU_APP))


def test_only_the_host_reaches_the_agent(juju: jubilant.Juju) -> None:
    """The agent port accepts the host and drops other peers on the same network."""
    dpu0, dpu1 = units(juju.status(), DPU_APP)
    address, port = listen_address(juju, dpu0)

    assert can_connect(juju, HOST_UNIT, address, port)
    assert not can_connect(juju, dpu1, address, port)


def test_refresh_pairing_after_removal_in_lxd(juju: jubilant.Juju) -> None:
    """A constituent removed in LXD is reported, and refresh-pairing pairs it again."""
    dpu0 = units(juju.status(), DPU_APP)[0]
    name = hostname(juju, dpu0)
    exec_unit(juju, HOST_UNIT, f"lxc query -X DELETE /1.0/cluster/constituents/{name}")

    wait_for(
        juju,
        lambda status: (
            f"DPU {name} not in LXD; run refresh-pairing on {dpu0}"
            in status.apps[HOST_APP].units[HOST_UNIT].workload_status.message
        ),
        apps=(HOST_APP, DPU_APP),
    )

    juju.run(dpu0, "refresh-pairing")
    wait_paired(juju, 2)
    wait_constituents(juju, set(dpu_names(juju).values()), reachable=True)


def test_removing_a_dpu_removes_its_constituent(juju: jubilant.Juju) -> None:
    """Removing a DPU unit removes its constituent and leaves the other paired."""
    names = dpu_names(juju)
    dpu0, dpu1 = sorted(names)

    juju.remove_unit(dpu1)
    wait_for(
        juju,
        lambda status: dpu1 not in status.apps[DPU_APP].units,
        apps=(HOST_APP, DPU_APP),
    )
    wait_constituents(juju, {names[dpu0]}, reachable=True)
    wait_paired(juju, 1)


def test_removing_the_relation_unpairs(juju: jubilant.Juju) -> None:
    """Removing the relation removes every constituent and unpairs the agent."""
    dpu0 = units(juju.status(), DPU_APP)[0]
    juju.remove_relation(f"{DPU_APP}:host", f"{HOST_APP}:dpus")

    wait_for(
        juju,
        lambda status: (
            status.apps[DPU_APP].units[dpu0].workload_status.message == "needs host relation"
        ),
        apps=(HOST_APP, DPU_APP),
    )
    wait_constituents(juju, set(), reachable=False)

    state = exec_unit(
        juju, dpu0, "test -e /var/snap/lxd-dpu-agent/common/state.yaml && echo yes || echo no"
    )
    assert state.strip() == "no"
    table = exec_unit(
        juju, dpu0, "nft list table inet lxd-dpu-agent >/dev/null 2>&1 && echo yes || echo no"
    )
    assert table.strip() == "no"
