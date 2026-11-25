# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import ipaddress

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
