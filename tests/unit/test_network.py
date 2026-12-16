# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import ipaddress
from unittest.mock import MagicMock, patch

import pytest

import network


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("10.0.0.5", "10.0.0.5:8443"),
        ("fd2b:5d1a:7c93::15", "[fd2b:5d1a:7c93::15]:8443"),
    ],
)
def test_listen_address_brackets_ipv6(address, expected):
    assert network.listen_address(ipaddress.ip_address(address), 8443) == expected


@pytest.mark.parametrize("address", ["0.0.0.0", "::"])
def test_listen_address_rejects_wildcards(address):
    with pytest.raises(ValueError, match="wildcard"):
        network.listen_address(ipaddress.ip_address(address), 8443)


@pytest.mark.parametrize("port", [0, 65536])
def test_listen_address_rejects_bad_ports(port):
    with pytest.raises(ValueError, match="port"):
        network.listen_address(ipaddress.ip_address("10.0.0.5"), port)


@pytest.mark.parametrize(
    "raw",
    ["10.22.2.15", "10.22.2.15/24", "fd2b:5d1a:7c93::1/64", "not-a-cidr", ""],
)
def test_parse_cidr_rejects_invalid_values(raw):
    with pytest.raises(ValueError, match="CIDR"):
        network.parse_cidr(raw)


def test_agent_address_uses_dpu_agent_network_ipv4():
    model = MagicMock()
    links = [
        {
            "ifname": "lo",
            "addr_info": [
                {"family": "inet", "scope": "host", "local": "127.0.0.1", "prefixlen": 8}
            ],
        },
        {
            "ifname": "oob_net0",
            "addr_info": [
                {"family": "inet", "scope": "global", "local": "10.22.2.15", "prefixlen": 24},
                {"family": "inet", "scope": "global", "local": "192.0.2.5", "prefixlen": 24},
            ],
        },
    ]
    with patch.object(network, "_interface_links", return_value=links) as mock_links:
        address = network.agent_address(model, "10.22.2.0/24")
    mock_links.assert_called_once_with(4)
    assert address == ipaddress.ip_address("10.22.2.15")
    model.get_binding.assert_not_called()


def test_agent_address_accepts_global_address_on_loopback():
    model = MagicMock()
    links = [
        {
            "ifname": "lo",
            "addr_info": [
                {"family": "inet6", "scope": "host", "local": "::1", "prefixlen": 128},
                {
                    "family": "inet6",
                    "scope": "global",
                    "local": "fd2b:5d1a:7c93::15",
                    "prefixlen": 128,
                },
            ],
        }
    ]
    with patch.object(network, "_interface_links", return_value=links) as mock_links:
        address = network.agent_address(model, "fd2b:5d1a:7c93::/64")
    mock_links.assert_called_once_with(6)
    assert address == ipaddress.ip_address("fd2b:5d1a:7c93::15")


def test_agent_address_uses_dpu_agent_network_ipv6():
    model = MagicMock()
    links = [
        {
            "ifname": "oob_net0",
            "addr_info": [
                {
                    "family": "inet6",
                    "scope": "global",
                    "local": "fd2b:5d1a:7c93::15",
                    "prefixlen": 64,
                },
                {"family": "inet6", "scope": "link", "local": "fe80::1", "prefixlen": 64},
            ],
        }
    ]
    with patch.object(network, "_interface_links", return_value=links) as mock_links:
        address = network.agent_address(model, "fd2b:5d1a:7c93::/64")
    mock_links.assert_called_once_with(6)
    assert address == ipaddress.ip_address("fd2b:5d1a:7c93::15")


def test_agent_address_rejects_missing_ambiguous_or_tentative_matches():
    model = MagicMock()
    with (
        patch.object(network, "_interface_links", return_value=[]),
        pytest.raises(network.NetworkError, match="found 0"),
    ):
        network.agent_address(model, "10.22.2.0/24")

    ambiguous = [
        {
            "ifname": "oob_net0",
            "addr_info": [
                {"family": "inet", "scope": "global", "local": "10.22.2.15", "prefixlen": 24},
                {"family": "inet", "scope": "global", "local": "10.22.2.16", "prefixlen": 24},
            ],
        }
    ]
    with (
        patch.object(network, "_interface_links", return_value=ambiguous),
        pytest.raises(network.NetworkError, match="found 2"),
    ):
        network.agent_address(model, "10.22.2.0/24")

    tentative = [
        {
            "ifname": "oob_net0",
            "addr_info": [
                {
                    "family": "inet6",
                    "scope": "global",
                    "local": "fd2b:5d1a:7c93::15",
                    "prefixlen": 64,
                    "tentative": True,
                }
            ],
        }
    ]
    with (
        patch.object(network, "_interface_links", return_value=tentative),
        pytest.raises(network.NetworkError, match="not ready"),
    ):
        network.agent_address(model, "fd2b:5d1a:7c93::/64")


def test_agent_address_falls_back_to_microcloud_internal_when_unset():
    model = MagicMock()
    model.get_binding.return_value.network.bind_address = ipaddress.ip_address(
        "fd2b:5d1a:7c93::15"
    )
    with patch.object(network, "_interface_links") as mock_links:
        address = network.agent_address(model, "")
    mock_links.assert_not_called()
    assert address == ipaddress.ip_address("fd2b:5d1a:7c93::15")
    model.get_binding.assert_called_once_with(network.BINDING)
