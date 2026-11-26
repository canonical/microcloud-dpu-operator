# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Helpers for the integration tests."""

from __future__ import annotations

import json
import pathlib
import shlex
from typing import Any

import jubilant
import yaml

DPU_APP = "microcloud-dpu"
HOST_APP = "microcloud"

# Written by `lxd-dpu-agent init`; holds the address the agent serves on.
AGENT_CONFIG = "/var/snap/lxd-dpu-agent/common/config.yaml"

# Forming the MicroCloud cluster installs three snaps; pairing installs one more.
DEPLOY_TIMEOUT = 30 * 60
PAIR_TIMEOUT = 15 * 60

# MicroCloud with LXD only. MicroCeph and MicroOVN need disks and kernel modules.
LXD_ONLY_CONFIG = {
    "orchestrator": "true",
    "snap-channel-microceph": "",
    "snap-channel-microovn": "",
}


# The binaries --lxd-binaries must hold. The client matters too:
# the microcloud charm issues tokens with `lxc cluster constituent add`.
LXD_BINARIES = ("lxd", "lxc")

# Unpack the installed LXD snap, put the new files in, and run it with
# `snap try`. The daemon runs sbin/lxd; bin/lxd is the snap's wrapper, which
# sets the library path, so it stays. A shared library goes in lib/, which is
# on that path: a build from LXD's Makefile links its own dqlite, whose soname
# can differ from the snap's. A tried snap has no store assertion, so it loses
# the store's `lxc` alias; the microcloud charm runs `lxc`. The hold keeps a
# refresh from replacing the tried snap.
SIDELOAD_LXD = """
set -eu
command -v unsquashfs >/dev/null || DEBIAN_FRONTEND=noninteractive apt-get install -y squashfs-tools
rev="$(readlink /snap/lxd/current)"
rm -rf /root/lxd-snap
unsquashfs -q -d /root/lxd-snap "/var/lib/snapd/snaps/lxd_${rev}.snap"
cd /tmp/lxd-sideload
install -m 0755 lxd /root/lxd-snap/sbin/lxd
install -m 0755 lxc /root/lxd-snap/bin/lxc
for lib in *.so*; do
    [ -e "$lib" ] && install -m 0644 "$lib" "/root/lxd-snap/lib/$lib"
done
cd /
rm -rf /tmp/lxd-sideload
snap try /root/lxd-snap
snap alias lxd.lxc lxc
snap refresh --hold lxd
lxd waitready --timeout=300
"""


def sideload_lxd(juju: jubilant.Juju, unit: str, binaries: pathlib.Path) -> None:
    """Run ``unit``'s LXD snap with the lxd, lxc and libraries in ``binaries``.

    Only call it once MicroCloud has formed its cluster: before that, the
    microcloud charm refreshes LXD to its channel, which drops the tried snap.
    """
    exec_unit(juju, unit, "install -d -o ubuntu /tmp/lxd-sideload")
    for path in sorted(binaries.iterdir()):
        if path.is_file():
            juju.scp(path, f"{unit}:/tmp/lxd-sideload/{path.name}", host_key_checks=False)
    exec_unit(juju, unit, f"bash -c {shlex.quote(SIDELOAD_LXD)}")


def exec_unit(juju: jubilant.Juju, unit: str, command: str) -> str:
    """Run ``command`` on ``unit`` as root and return its stdout."""
    return juju.exec(command, unit=unit).stdout


def hostname(juju: jubilant.Juju, unit: str) -> str:
    """Return the short hostname of ``unit``'s machine."""
    return exec_unit(juju, unit, "hostname -s").strip()


def rename_machine(juju: jubilant.Juju, machine: str, name: str) -> None:
    """Give ``machine`` the hostname a DPU of its host would have.

    It writes the name directly: `hostnamectl` goes through polkit, which
    refuses a `juju exec` on a fresh machine.
    """
    quoted = shlex.quote(name)
    script = (
        f"echo {quoted} > /etc/hostname && hostname {quoted}"
        f" && echo '127.0.1.1 '{quoted} >> /etc/hosts"
    )
    juju.exec(
        f"sudo sh -c {shlex.quote(script)}",
        machine=machine,
    )


def host_databag(juju: jubilant.Juju, unit: str = f"{HOST_APP}/0") -> dict[str, str] | None:
    """Return what ``unit`` publishes on the dpus relation, as a DPU unit sees it.

    `juju show-unit` on the host itself can report its own databag as null, so
    this reads it from the other side of the relation. Returns None when the
    DPU doesn't list ``unit`` as related, so a caller can't mistake a missing
    host for one that publishes nothing.
    """
    dpu = units(juju.status(), DPU_APP)[0]
    output = juju.cli("show-unit", dpu, "--format=json", "--endpoint=host")
    for relation in json.loads(output)[dpu].get("relation-info") or []:
        related = (relation.get("related-units") or {}).get(unit)
        if related is not None:
            return related.get("data") or {}
    return None


def units(status: jubilant.Status, app: str) -> list[str]:
    return sorted(status.apps[app].units) if app in status.apps else []


def constituents(juju: jubilant.Juju, host_unit: str) -> dict[str, dict[str, Any]]:
    """Map each LXD constituent's name to its details, as LXD reports them."""
    output = exec_unit(juju, host_unit, "lxc query '/1.0/cluster/constituents?recursion=1'")
    return {item["name"]: item for item in json.loads(output) or []}


def listen_address(juju: jubilant.Juju, unit: str) -> tuple[str, int]:
    """Return the address and port the agent on ``unit`` serves on."""
    config = yaml.safe_load(exec_unit(juju, unit, f"cat {AGENT_CONFIG}"))
    value = config["config"]["core.https_address"]
    address, port = value.rsplit(":", 1)
    return address.strip("[]"), int(port)


def can_connect(juju: jubilant.Juju, unit: str, address: str, port: int) -> bool:
    """Return whether ``unit`` completes a TCP handshake with ``address`` within 5 seconds."""
    target = shlex.quote(f"/dev/tcp/{address}/{port}")
    output = exec_unit(
        juju, unit, f"timeout 5 bash -c 'exec 3<>'{target} && echo open || echo closed"
    )
    return output.strip() == "open"


def wait_for(
    juju: jubilant.Juju, ready: Any, *, apps: tuple[str, ...], timeout: float = PAIR_TIMEOUT
) -> jubilant.Status:
    """Wait for ``ready``, failing early on a hook error or a lost agent."""

    def failed(status: jubilant.Status) -> bool:
        lost = any(
            unit.juju_status.current == "lost"
            for app in apps
            if app in status.apps
            for unit in status.apps[app].units.values()
        )
        return lost or jubilant.any_error(status, *apps)

    return juju.wait(ready, error=failed, timeout=timeout, delay=5)
