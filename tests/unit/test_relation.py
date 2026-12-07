# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import ipaddress

import pytest

import relation


@pytest.mark.parametrize(
    ("hostname", "host"),
    [
        ("node-1-dpu-0", "node-1"),
        ("rack-a-node-12-dpu-1", "rack-a-node-12"),
        ("node-1", None),
        ("-dpu-0", None),
        ("node-1-dpu-x", None),
    ],
)
def test_derive_host_uses_the_default_pattern(hostname, host):
    assert relation.derive_host(hostname, r"^(?P<host>.+)-dpu-[0-9]+$") == host


def test_derive_host_matches_the_whole_hostname():
    assert relation.derive_host("node-1-dpu-0-spare", r"(?P<host>.+)-dpu-[0-9]+") is None


def test_derive_host_rejects_an_invalid_pattern():
    with pytest.raises(ValueError, match="invalid host-pattern"):
        relation.derive_host("node-1-dpu-0", "(?P<host>")


class _Unit:
    def __init__(self, name):
        self.name = name


class _Relation:
    def __init__(self, data):
        self.units = set(data)
        self.data = data


def test_find_host_parses_the_databag():
    unit = _Unit("microcloud/0")
    rel = _Relation(
        {
            unit: {
                "member": "node-1",
                "cluster-address": "fd2b:5d1a:7c93::10",
                "tokens": '{"microcloud-dpu/0": "secret:abc"}',
            }
        }
    )

    host = relation.find_host(rel, "node-1")

    assert host is not None
    assert host.unit is unit
    assert host.cluster_address == ipaddress.ip_address("fd2b:5d1a:7c93::10")
    assert host.tokens == {"microcloud-dpu/0": "secret:abc"}


def test_find_host_tolerates_bad_fields():
    unit = _Unit("microcloud/0")
    rel = _Relation({unit: {"member": "node-1", "cluster-address": "nope", "tokens": "{"}})

    host = relation.find_host(rel, "node-1")

    assert host is not None
    assert host.cluster_address is None
    assert host.tokens == {}


def test_find_host_skips_units_without_a_member():
    rel = _Relation({_Unit("microcloud/0"): {}, _Unit("microcloud/1"): {"member": "node-2"}})

    assert relation.find_host(rel, "node-1") is None
