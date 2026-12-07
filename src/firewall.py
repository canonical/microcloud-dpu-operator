# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""The nftables filter that keeps the agent port closed to all but the host.

The charm owns one table and replaces it whole, so it never touches rules
anything else on the DPU has set.
"""

import ipaddress
import logging
import os
import shutil
import subprocess

logger = logging.getLogger(__name__)

TABLE = "lxd-dpu-agent"


class FirewallError(Exception):
    """Raised when nftables cannot be installed or changed."""


def _run(cmd: list[str], stdin: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, input=stdin, capture_output=True, text=True, check=False)


def ruleset(port: int, source: ipaddress.IPv4Address | ipaddress.IPv6Address) -> str:
    """Return the table: accept TCP to the agent port from the host only, drop the rest.

    Other traffic is left to whatever else filters the DPU.
    """
    family = "ip6" if source.version == 6 else "ip"
    return (
        f"table inet {TABLE} {{\n"
        f"  chain input {{\n"
        f"    type filter hook input priority filter; policy accept;\n"
        f"    tcp dport {port} {family} saddr {source} accept\n"
        f"    tcp dport {port} drop\n"
        f"  }}\n"
        f"}}\n"
    )


def _has_nft() -> bool:
    return shutil.which("nft") is not None


def _ensure_nft() -> None:
    if _has_nft():
        return

    logger.info("Installing nftables")
    env = {**os.environ, "DEBIAN_FRONTEND": "noninteractive"}
    result = subprocess.run(
        ["apt-get", "install", "-y", "--no-install-recommends", "nftables"],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    if result.returncode != 0:
        raise FirewallError(f"cannot install nftables: {result.stderr.strip()}")


def apply(port: int, source: ipaddress.IPv4Address | ipaddress.IPv6Address) -> None:
    """Replace the charm's table in one transaction, so the port is never left open."""
    _ensure_nft()
    # Adding the table first makes the delete succeed when it does not exist yet.
    script = f"table inet {TABLE}\ndelete table inet {TABLE}\n" + ruleset(port, source)
    result = _run(["nft", "-f", "-"], stdin=script)
    if result.returncode != 0:
        raise FirewallError(f"cannot apply the agent filter: {result.stderr.strip()}")


def remove() -> None:
    """Delete the charm's table, if nftables and the table exist."""
    if not _has_nft():
        return

    result = _run(["nft", "delete", "table", "inet", TABLE])
    if result.returncode != 0 and "No such file or directory" not in result.stderr:
        raise FirewallError(f"cannot remove the agent filter: {result.stderr.strip()}")
