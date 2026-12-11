# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Juju integration tests for MicroOVN on VM-backed DPUs.

The four-DPU scenarios share a model. After losing b-dpu-0, the suite adds
b-dpu-1 to restore three hosts before later failure scenarios. The two-unit
scenario uses a separate model. Set --ovn-underlay-space to exercise a second
network when the test cloud exposes one.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from ipaddress import ip_address
from pathlib import Path

import jubilant
import pytest
from pytest_jubilant import JujuFactory

from tests.integration.helpers import (
    DPU_APP,
    HOST_APP,
    LXD_ONLY_CONFIG,
    constituents,
    sideload_lxd,
)
from tests.integration.ovn_helpers import (
    DATABASES,
    HOST_PROBE_SUCCESS,
    HOST_UNIT,
    Database,
    Member,
    command,
    host_probe,
    keep_machine,
    member_list,
    prepare_machines,
    raft,
    services,
    wait_probe,
)

logger = logging.getLogger(__name__)

INITIAL_NAMES = ("a-dpu-0", "a-dpu-1", "b-dpu-0", "c-dpu-0")


def active_snap_services(output: str) -> set[str]:
    """Return snap services whose current status is active."""
    return {
        fields[0]
        for line in output.splitlines()[1:]
        if len(fields := line.split()) >= 3 and fields[2] == "active"
    }


@dataclass
class Cluster:
    """Track the Juju machine placements separately from MicroOVN membership."""

    juju: jubilant.Juju
    app: str
    base: str
    machines: dict[str, str]

    def units(self, status: jubilant.Status) -> dict[str, str]:
        names = {machine: name for name, machine in self.machines.items()}
        return {
            names[unit.machine]: unit_name
            for unit_name, unit in status.apps[self.app].units.items()
            if unit.machine in names
        }

    def leader(self, status: jubilant.Status) -> str:
        return next(
            (name for name, unit in status.apps[self.app].units.items() if unit.leader), ""
        )

    def members(self, status: jubilant.Status) -> list[Member]:
        return member_list(self.juju, self.leader(status))

    def remove(self, name: str, *, machine: bool) -> None:
        unit = self.units(self.juju.status()).get(name)
        if unit is not None:
            if not machine:
                # Juju 4 removes the machine along with its last unit.
                keep_machine(self.juju, self.machines[name], self.base)
            self.juju.remove_unit(unit)
            # Juju can report the departing agent as lost before deleting it.
            wait_probe(
                self.juju,
                lambda state: unit not in state.apps[self.app].units,
                (),
            )
        if machine:
            machine_id = self.machines.pop(name)
            state = self.juju.status().machines.get(machine_id)
            if state is not None and state.machine_status.life != "dying":
                try:
                    self.juju.cli("remove-machine", "--no-prompt", machine_id)
                except jubilant.CLIError:
                    if machine_id in self.juju.status().machines:
                        raise
            wait_probe(self.juju, lambda state: machine_id not in state.machines, (self.app,))

    def add(self, name: str) -> None:
        machines = prepare_machines(self.juju, (name,), self.base)
        self.machines.update(machines)
        self.juju.add_unit(self.app, to=machines[name])

    def wait_members(
        self, expected: set[str], *, central_count: int, central_hosts: set[str] | None = None
    ) -> tuple[jubilant.Status, set[str]]:
        central: set[str] = set()

        def converged(status: jubilant.Status) -> bool:
            if not self.leader(status):
                return False
            members = self.members(status)
            if len(members) != len(expected) or {member.name for member in members} != expected:
                return False
            if any(member.status != "ONLINE" for member in members):
                return False
            allocations = services(self.juju, self.leader(status))
            if any(not {"chassis", "switch"} <= allocations.get(name, set()) for name in expected):
                return False
            central.clear()
            central.update(name for name, roles in allocations.items() if "central" in roles)
            if len(central) != central_count:
                return False
            if central_hosts is not None:
                hosts = {name.rsplit("-dpu-", 1)[0] for name in central}
                if hosts != central_hosts:
                    return False
            # Read Raft even during the placement check, so a transient service
            # allocation cannot pass before its new servers actually join.
            live_central = central & self.units(status).keys()
            if not live_central:
                return False
            database_state = raft(self.juju, self.units(status)[min(live_central)])
            return all(
                db.in_sync
                and set(db.servers.values())
                == {
                    f"ssl:{member.address.rsplit(':', 1)[0]}:{DATABASES[kind][1]}"
                    for member in members
                    if member.name in central
                }
                for kind, db in database_state.items()
            )

        status = wait_probe(self.juju, converged, (self.app,))
        logger.info(
            "MicroOVN members %s and central members %s", sorted(expected), sorted(central)
        )
        return status, central


def deploy_dpus(
    juju: jubilant.Juju,
    charm: Path,
    agent: Path,
    names: tuple[str, ...],
    base: str,
    channel: str,
    underlay_space: str,
) -> Cluster:
    machines = prepare_machines(juju, names, base)
    juju.deploy(
        charm,
        app=DPU_APP,
        base=base,
        num_units=len(machines),
        to=list(machines.values()),
        resources={"lxd-dpu-agent": str(agent)},
        bind={"ovn-underlay": underlay_space} if underlay_space else None,
        config={"ovn-cluster": True, "microovn-channel": channel},
    )
    return Cluster(juju, DPU_APP, base, machines)


@pytest.fixture(scope="module")
def cluster(
    juju: jubilant.Juju,
    charm_path: Path,
    agent_snap: Path,
    base: str,
    microovn_channel: str,
    ovn_underlay_space: str,
) -> Cluster:
    deployed = deploy_dpus(
        juju, charm_path, agent_snap, INITIAL_NAMES, base, microovn_channel, ovn_underlay_space
    )
    deployed.wait_members(set(INITIAL_NAMES), central_count=3, central_hosts={"a", "b", "c"})
    return deployed


@pytest.fixture(scope="module")
def related(
    cluster: Cluster,
    microcloud_charm_path: Path,
    lxd_channel: str,
    lxd_binaries: Path | None,
) -> Cluster:
    juju = cluster.juju
    host = prepare_machines(juju, ("a",), cluster.base)["a"]
    juju.deploy(
        microcloud_charm_path,
        app=HOST_APP,
        base=cluster.base,
        to=host,
        config={**LXD_ONLY_CONFIG, "orchestrator": False, "snap-channel-lxd": lxd_channel},
    )
    juju.integrate(f"{DPU_APP}:host", f"{HOST_APP}:dpus")
    juju.config(HOST_APP, {"orchestrator": True})
    wait_probe(juju, lambda status: jubilant.all_active(status, HOST_APP), (DPU_APP, HOST_APP))
    if lxd_binaries is not None:
        sideload_lxd(juju, HOST_UNIT, lxd_binaries)
    # Select only non-secret fields. Once configured, /1.0 also carries the
    # OVN PKI, so do not return that API response to the test runner.
    api = command(
        juju,
        HOST_UNIT,
        """python3 -c 'import json, subprocess; a = json.loads(subprocess.check_output(
        ["lxc", "query", "/1.0"], stderr=subprocess.DEVNULL));
        print(json.dumps({"constituents": "cluster_constituents" in a["api_extensions"],
        "version": a["environment"]["server_version"]}))'""",
    )
    info = json.loads(api)
    assert info["constituents"], "MicroCloud's LXD has no constituents API"
    logger.info("MicroCloud LXD version %s (%s)", info["version"], lxd_channel)
    return cluster


def test_four_members_place_central_across_three_hosts(
    cluster: Cluster, ovn_underlay_space: str
) -> None:
    """Form the cluster without MicroCloud and compare each chassis to its Juju binding."""
    state = cluster.juju.status()
    assert HOST_APP not in state.apps
    dpus = cluster.units(state)
    assert set(dpus) == set(INITIAL_NAMES)

    def services_running(_: jubilant.Status) -> bool:
        return all(
            {"microovn.chassis", "microovn.switch"}
            <= active_snap_services(
                command(cluster.juju, unit, "snap services microovn.chassis microovn.switch")
            )
            for unit in dpus.values()
        )

    wait_probe(cluster.juju, services_running, (DPU_APP,))
    logger.info("All four DPUs run the MicroOVN chassis and switch services")
    logger.info("Juju version %s", cluster.juju.cli("version", include_model=False).strip())
    for name, unit in dpus.items():
        binding = command(cluster.juju, unit, "network-get ovn-underlay --bind-address")
        encap = command(
            cluster.juju,
            unit,
            "microovn.ovs-vsctl get Open_vSwitch . external_ids:ovn-encap-ip",
        ).strip('"')
        assert ip_address(binding) == ip_address(encap), (
            f"{name} OVS encap IP differs from the ovn-underlay binding"
        )
        if ovn_underlay_space:
            internal = command(
                cluster.juju, unit, "network-get microcloud-internal --bind-address"
            )
            assert ip_address(binding) != ip_address(internal), (
                f"{name} underlay and internal bindings resolve to the same address"
            )
        logger.info("%s encapsulation address %s", name, encap)
    logger.info(
        "DPU snap revisions\n%s",
        command(cluster.juju, cluster.leader(state), "snap list microovn lxd-dpu-agent"),
    )


def test_microcloud_uses_dpu_ovn_access(related: Cluster) -> None:
    """Verify LXD trusts its DPUs and can access Northbound with the relation certificate."""

    def paired(_: jubilant.Status) -> bool:
        current = constituents(related.juju, HOST_UNIT)
        return set(current) == {"a-dpu-0", "a-dpu-1"} and all(
            entry["type"] == "dpu"
            and entry["member"] == "a"
            and entry["state"]["trusted"]
            and entry["state"]["reachable"]
            for entry in current.values()
        )

    def access(_: jubilant.Status) -> bool:
        result = host_probe(related.juju)
        logger.info("OVN access from MicroCloud: %s", result)
        return result in HOST_PROBE_SUCCESS

    wait_probe(related.juju, paired, (DPU_APP, HOST_APP))
    logger.info("LXD reports a-dpu-0 and a-dpu-1 trusted and reachable on member a")
    wait_probe(related.juju, access, (DPU_APP, HOST_APP))


def test_dead_central_is_replaced_and_kicked_from_both_databases(related: Cluster) -> None:
    """Lose host b, verify both Raft memberships and watch the relation update."""
    cluster = related
    juju = cluster.juju
    state = juju.status()
    before_members = cluster.members(state)
    members = {member.name for member in before_members}
    name = "b-dpu-0"
    before = raft(juju, cluster.machines[name], machine=True)

    def read_endpoints() -> set[str]:
        values = host_probe(juju, "endpoints").split(",")
        return set(values) if all(value.startswith("ssl:") for value in values) else set()

    allocations = services(juju, cluster.leader(state))
    endpoints_before = {
        f"ssl:{member.address.rsplit(':', 1)[0]}:6641"
        for member in before_members
        if "central" in allocations[member.name]
    }
    assert len(endpoints_before) == 3 and "central" in allocations[name]
    wait_probe(juju, lambda _: read_endpoints() == endpoints_before, (DPU_APP, HOST_APP))
    cluster.remove(name, machine=True)
    state, central = cluster.wait_members(
        members - {name}, central_count=3, central_hosts={"a", "c"}
    )
    after = raft(juju, cluster.units(state)[min(central)])
    for db in before:
        assert before[db].cluster_id == after[db].cluster_id
        assert before[db].server_id not in after[db].servers
        logger.info(
            "Dead central server removed from %s; current servers %s",
            db,
            sorted(after[db].servers),
        )

    # Northbound must describe the three surviving central services, and the old
    # b endpoint must disappear. Compare sets because ordering is immaterial.
    expected = {
        f"ssl:{member.address.rsplit(':', 1)[0]}:6641"
        for member in cluster.members(state)
        if member.name in central
    }
    assert expected != endpoints_before
    wait_probe(juju, lambda _: read_endpoints() == expected, (DPU_APP, HOST_APP))
    logger.info(
        "Published Northbound changed from %s to %s", sorted(endpoints_before), sorted(expected)
    )

    # Restore a third host so later scenarios do not remove both replicas of a host.
    cluster.add("b-dpu-1")
    cluster.wait_members(
        (members - {name}) | {"b-dpu-1"}, central_count=3, central_hosts={"a", "b", "c"}
    )


def test_running_orphan_keeps_its_switch(cluster: Cluster) -> None:
    """Removing only a unit preserves the MicroOVN member and the running switch."""
    juju = cluster.juju
    state = juju.status()
    members = {member.name for member in cluster.members(state)}
    allocations = services(juju, cluster.leader(state))
    name = next(
        name for name in sorted(cluster.units(state)) if "central" not in allocations[name]
    )
    machine = cluster.machines[name]
    query = "microovn.ovs-vsctl get Open_vSwitch . external_ids:system-id"
    service_id = "systemctl show -p InvocationID --value snap.microovn.switch.service"
    unit = cluster.units(state)[name]
    system_id = command(juju, unit, query)
    invocation_id = command(juju, unit, service_id)
    assert invocation_id, f"{name} has no running switch invocation"
    cluster.remove(name, machine=False)
    state, _ = cluster.wait_members(members, central_count=3, central_hosts={"a", "b", "c"})
    assert machine in state.machines

    def reports_orphan(status: jubilant.Status) -> bool:
        leader = cluster.leader(status)
        return bool(leader) and (
            f"MicroOVN member {name} has no unit"
            in status.apps[DPU_APP].units[leader].workload_status.message
        )

    wait_probe(juju, reports_orphan, (DPU_APP,))
    assert (
        juju.exec(f"sudo timeout 60 {query}", machine=machine, wait=75).stdout.strip() == system_id
    )
    switch = juju.exec("sudo snap services microovn.switch", machine=machine, wait=75).stdout
    assert "microovn.switch" in active_snap_services(switch)
    assert (
        juju.exec(f"sudo {service_id}", machine=machine, wait=75).stdout.strip() == invocation_id
    ), f"{name} restarted its switch during unit removal"
    logger.info("%s switch remained active while the DPU leader reported its missing unit", name)


def test_same_name_replacement_joins_once(cluster: Cluster) -> None:
    """Replace c-dpu-0 with a fresh machine and verify a single current identity."""
    juju = cluster.juju
    name = "c-dpu-0"
    before = {member.name: member for member in cluster.members(juju.status())}
    cluster.remove(name, machine=True)
    cluster.add(name)

    def fresh(status: jubilant.Status) -> bool:
        matches = [member for member in cluster.members(status) if member.name == name]
        return len(matches) == 1 and matches[0].fingerprint != before[name].fingerprint

    wait_probe(juju, fresh, (DPU_APP,))
    cluster.wait_members(set(before), central_count=3, central_hosts={"a", "b", "c"})
    logger.info("Replacement %s appears once with a new member fingerprint", name)


def test_rebooted_central_rejoins_original_raft_clusters(cluster: Cluster) -> None:
    """Require the same server and cluster identities after a central DPU reboots."""
    juju = cluster.juju
    state = juju.status()
    allocations = services(juju, cluster.leader(state))
    unit = next(
        unit for name, unit in cluster.units(state).items() if "central" in allocations[name]
    )
    members = {member.name for member in cluster.members(state)}
    before: dict[str, Database] = raft(juju, unit)
    boot_command = "cat /proc/sys/kernel/random/boot_id"
    original_boot = command(juju, unit, boot_command)
    command(juju, unit, "systemd-run --on-active=3s --unit=dpu-ovn-test-reboot systemctl reboot")

    def rebooted(status: jubilant.Status) -> bool:
        if status.apps[DPU_APP].units[unit].juju_status.current != "idle":
            return False
        return command(juju, unit, boot_command) != original_boot and all(
            database.in_sync for database in raft(juju, unit).values()
        )

    wait_probe(juju, rebooted, (DPU_APP,))
    after = raft(juju, unit)
    for db in before:
        assert (after[db].cluster_id, after[db].server_id, after[db].servers) == (
            before[db].cluster_id,
            before[db].server_id,
            before[db].servers,
        )
    cluster.wait_members(members, central_count=3, central_hosts={"a", "b", "c"})
    logger.info("%s rebooted and rejoined both original Raft groups", unit)


def test_new_leader_admits_a_fifth_member(cluster: Cluster) -> None:
    """Keep the former leader's machine, elect a leader, then grow the same cluster."""
    juju = cluster.juju
    state = juju.status()
    old_leader = cluster.leader(state)
    members = {member.name for member in cluster.members(state)}
    allocations = services(juju, old_leader)
    units = cluster.units(state)
    name = next(name for name, unit in units.items() if unit == old_leader)
    reporter = next(
        unit
        for member, unit in units.items()
        if unit != old_leader and "central" in allocations[member]
    )
    old_identity = {kind: db.cluster_id for kind, db in raft(juju, reporter).items()}

    cluster.remove(name, machine=False)
    wait_probe(juju, lambda state: cluster.leader(state) not in ("", old_leader), (DPU_APP,))
    cluster.add("d-dpu-0")
    final, _ = cluster.wait_members(members | {"d-dpu-0"}, central_count=3)
    assert {kind: db.cluster_id for kind, db in raft(juju, reporter).items()} == old_identity
    logger.info(
        "Juju leadership moved from %s to %s and d-dpu-0 joined", old_leader, cluster.leader(final)
    )


def test_two_members_use_one_central(
    juju_factory: JujuFactory,
    charm_path: Path,
    agent_snap: Path,
    base: str,
    microovn_channel: str,
    ovn_underlay_space: str,
) -> None:
    juju = juju_factory.get_juju("two-dpus")
    names = ("x-dpu-0", "y-dpu-0")
    cluster = deploy_dpus(
        juju, charm_path, agent_snap, names, base, microovn_channel, ovn_underlay_space
    )
    cluster.wait_members(set(names), central_count=1)
