# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""The agent's listen address and MicroOVN binding addresses."""

import ipaddress
import json
import logging
import subprocess

import ops

logger = logging.getLogger(__name__)

BINDING = "microcloud-internal"
OVN_UNDERLAY = "ovn-underlay"


class NetworkError(Exception):
    """Raised when the DPU's interface addresses cannot be read or used."""


def _interface_links(version: int) -> list[dict]:
    """Read global IPv4 or IPv6 addresses from iproute2."""
    flag = "-4" if version == 4 else "-6"
    command = ("ip", "-json", flag, "address", "show", "scope", "global")
    try:
        stdout = subprocess.run(
            command, capture_output=True, check=True, text=True, timeout=30
        ).stdout
    except subprocess.CalledProcessError as exc:
        raise NetworkError(f"{' '.join(command)}: {exc.stderr.strip()}") from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise NetworkError(f"{' '.join(command)}: {exc}") from exc
    try:
        return json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise NetworkError(f"ip address show: {exc}") from exc


def parse_cidr(raw: str) -> ipaddress.IPv4Network | ipaddress.IPv6Network:
    """Parse a strict IPv4 or IPv6 CIDR subnet, rejecting bare IPs and host bits."""
    text = raw.strip()
    if "/" not in text:
        raise ValueError(f"{text!r} is not a valid IPv4 or IPv6 CIDR")
    try:
        return ipaddress.ip_network(text, strict=True)
    except ValueError as exc:
        raise ValueError(f"{text!r} is not a valid IPv4 or IPv6 CIDR") from exc


def select_interface_address(
    network: ipaddress.IPv4Network | ipaddress.IPv6Network,
) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    """Select exactly one global address in ``network`` on any DPU interface."""
    family = "inet" if network.version == 4 else "inet6"
    found: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for link in _interface_links(network.version):
        ifname = link.get("ifname", "")
        for info in link.get("addr_info", []):
            if info.get("family") != family or info.get("scope") != "global":
                continue
            address = ipaddress.ip_address(info["local"])
            if address in network:
                if info.get("tentative") or info.get("dadfailed"):
                    raise NetworkError(f"{address} on {ifname} is not ready")
                found.append(address)
    if len(found) != 1:
        raise NetworkError(
            f"Expected one global address in {network} on a DPU interface, found {len(found)}"
        )
    return found[0]


def agent_address(
    model: ops.Model, cidr: str = ""
) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Return the agent's listen IP from ``dpu-agent-network`` or ``microcloud-internal``."""
    if cidr.strip():
        return select_interface_address(parse_cidr(cidr))
    return internal_address(model)


def internal_address(model: ops.Model) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Return this unit's address on the microcloud-internal binding, or None if Juju has none."""
    return _binding_address(model, BINDING)


def encap_address(model: ops.Model) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Return this unit's Geneve tunnel endpoint address from the ovn-underlay binding."""
    return _binding_address(model, OVN_UNDERLAY)


def _binding_address(
    model: ops.Model, name: str
) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        binding = model.get_binding(name)
        network = binding.network if binding else None
    except ops.ModelError as exc:
        logger.warning("No network for the %s binding: %s", name, exc)
        return None

    if network is None or network.bind_address is None:
        return None

    return network.bind_address


def listen_address(address: ipaddress.IPv4Address | ipaddress.IPv6Address, port: int) -> str:
    """Return the agent's ``host:port`` listen address, bracketing IPv6.

    The agent rejects wildcard addresses, so this does too.
    """
    if address.is_unspecified:
        raise ValueError(f"{address} is a wildcard address")

    if not 0 < port < 65536:
        raise ValueError(f"{port} is not a valid port")

    host = f"[{address}]" if address.version == 6 else str(address)
    return f"{host}:{port}"
