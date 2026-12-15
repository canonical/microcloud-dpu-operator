# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""The agent's listen address, from the microcloud-internal binding."""

import ipaddress
import logging

import ops

logger = logging.getLogger(__name__)

BINDING = "microcloud-internal"
OVN_UNDERLAY = "ovn-underlay"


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
