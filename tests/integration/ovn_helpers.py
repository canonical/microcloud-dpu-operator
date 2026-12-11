# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""MicroOVN integration probes. OVN client material stays on the MicroCloud unit."""

from __future__ import annotations

import csv
import logging
import re
import shlex
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZipInfo

import jubilant
import yaml

from tests.integration.helpers import DEPLOY_TIMEOUT, DPU_APP, HOST_APP, rename_machine, wait_for

logger = logging.getLogger(__name__)

HOST_UNIT = f"{HOST_APP}/0"
ANCHOR_APP = "ovn-test-anchor"
DATABASES = {"nb": ("OVN_Northbound", 6643), "sb": ("OVN_Southbound", 6644)}
RUNTIME = "/var/snap/microovn/common/run/ovn"
VM_CONSTRAINTS = {"virt-type": "virtual-machine", "mem": "2G"}

# Read a consistent view of membership without exporting the JSON API's member
# objects. Some MicroCluster releases include a secret field in those objects.
MEMBERS_COMMAND = "microovn cluster list --format=csv"

HOST_PROBE_SUCCESS = {
    "LXD OVN keys and authenticated Northbound OVSDB verified",
    "LXD OVN keys including Southbound and authenticated Northbound OVSDB verified",
}


@dataclass(frozen=True)
class Member:
    """The MicroCluster entry for one MicroOVN member."""

    name: str
    address: str
    fingerprint: str
    status: str


@dataclass(frozen=True)
class Database:
    """The identity and server table from an OVN database's Raft status."""

    cluster_id: str
    server_id: str
    servers: dict[str, str]
    in_sync: bool


def prepare_machines(juju: jubilant.Juju, names: tuple[str, ...], base: str) -> dict[str, str]:
    """Allocate and name one Juju-managed VM for each DPU or host."""
    machines = {}
    for name in names:
        before = set(juju.status().machines)
        # Waiting for the guest before allocating the next VM limits concurrent
        # disk image copies on nested LXD.
        juju.add_machine(base=base, constraints=VM_CONSTRAINTS)

        def running(status: jubilant.Status) -> bool:
            new = set(status.machines) - before
            return (
                len(new) == 1
                and status.machines[next(iter(new))].machine_status.current == "running"
            )

        status = wait_for(juju, running, apps=(), timeout=DEPLOY_TIMEOUT)
        (machine,) = status.machines.keys() - before
        rename_machine(juju, machine, name)
        machines[name] = machine
    return machines


def keep_machine(juju: jubilant.Juju, machine: str, base: str) -> None:
    """Keep the VM managed by Juju after deleting its DPU unit."""
    if ANCHOR_APP in juju.status().apps:
        juju.add_unit(ANCHOR_APP, to=machine)
    else:
        with TemporaryDirectory() as directory:
            path = Path(directory) / f"{ANCHOR_APP}.charm"
            dispatch = ZipInfo("dispatch")
            dispatch.external_attr = 0o100755 << 16
            with ZipFile(path, "w") as archive:
                archive.writestr(
                    "metadata.yaml",
                    f"name: {ANCHOR_APP}\nsummary: Keep a scenario VM\n"
                    "description: An inert unit for testing MicroOVN departures.\n",
                )
                archive.writestr(
                    "manifest.yaml",
                    yaml.safe_dump(
                        {
                            "bases": [
                                {
                                    "name": "ubuntu",
                                    "channel": base.removeprefix("ubuntu@"),
                                    "architectures": ["amd64", "arm64"],
                                }
                            ]
                        }
                    ),
                )
                archive.writestr(dispatch, "#!/bin/sh\nstatus-set active\n")
            juju.deploy(path, app=ANCHOR_APP, base=base, to=machine)

    def anchored(status: jubilant.Status) -> bool:
        return ANCHOR_APP in status.apps and any(
            unit.machine == machine and unit.workload_status.current == "active"
            for unit in status.apps[ANCHOR_APP].units.values()
        )

    wait_probe(juju, anchored, (ANCHOR_APP,))


def command(juju: jubilant.Juju, unit: str, cmd: str) -> str:
    """Read from a live unit while bounding each Juju task."""
    return juju.exec(f"timeout 60 {cmd}", unit=unit, wait=75).stdout.strip()


def member_list(juju: jubilant.Juju, unit: str) -> list[Member]:
    """Read live MicroCluster membership, keeping duplicate rows visible."""
    rows = csv.reader(command(juju, unit, MEMBERS_COMMAND).splitlines())
    return [
        Member(name, address, fingerprint, status)
        for name, address, _role, fingerprint, status in rows
    ]


def services(juju: jubilant.Juju, unit: str) -> dict[str, set[str]]:
    """Read MicroOVN's central, chassis and switch allocations."""
    raw = command(juju, unit, "microovn status")
    allocations = re.findall(r"^- (\S+) \([^)]+\)\n\s+Services: ([^\n]*)", raw, re.MULTILINE)
    return {name: set(roles.split(", ")) for name, roles in allocations}


def raft(juju: jubilant.Juju, target: str, *, machine: bool = False) -> dict[str, Database]:
    """Read both Raft databases, including on machines that have no charm unit."""
    databases = {}
    for short, (name, _) in DATABASES.items():
        probe = f"microovn.ovn-appctl -t {RUNTIME}/ovn{short}_db.ctl cluster/status {name}"
        if machine:
            raw = juju.exec(f"sudo timeout 60 {probe}", machine=target, wait=75).stdout.strip()
        else:
            raw = command(juju, target, probe)
        header, _, servers = raw.partition("\nServers:")
        match_cluster = re.search(r"^Cluster ID: (.+)$", header, re.MULTILINE)
        match_server = re.search(r"^Server ID: ([a-f0-9]+)", header, re.MULTILINE)
        assert match_cluster and match_server, f"{name} did not report Raft identity"
        databases[short] = Database(
            cluster_id=match_cluster[1],
            server_id=match_server[1],
            servers=dict(re.findall(r"^\s+\S+ \(([a-f0-9]+) at (\S+)\)", servers, re.MULTILINE)),
            in_sync=(
                "Status: cluster member" in header
                and "Entries not yet applied: 0" in header
                and "Entries not yet committed: 0" in header
            ),
        )
    return databases


def host_probe(juju: jubilant.Juju, mode: str = "verify") -> str:
    """Return a sanitized OVN data and TLS result from MicroCloud."""
    # Juju exec provides the unit context and its relation secret grant.
    source = Path(__file__).with_name("ovn_access_probe.py").read_text()
    return command(juju, HOST_UNIT, shlex.join(("python3", "-c", source, DPU_APP, mode)))


def wait_probe(
    juju: jubilant.Juju, probe: Callable[[jubilant.Status], bool], apps: Iterable[str]
) -> jubilant.Status:
    """Allow OVN and Juju to settle while preserving unexpected failures."""

    def ready(status: jubilant.Status) -> bool:
        try:
            return probe(status)
        except (jubilant.TaskError, TimeoutError) as exc:
            logger.debug("OVN probe is not ready (%s)", type(exc).__name__)
            return False

    return wait_for(juju, ready, apps=tuple(apps), timeout=DEPLOY_TIMEOUT)
