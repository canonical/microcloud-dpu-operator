# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import ipaddress
from unittest.mock import Mock

import ops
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
    assert host.dpu_agent_address == ipaddress.ip_address("fd2b:5d1a:7c93::10")
    assert host.tokens == {"microcloud-dpu/0": "secret:abc"}


def test_find_host_prefers_dpu_agent_address_over_cluster_address():
    unit = _Unit("microcloud/0")
    rel = _Relation(
        {
            unit: {
                "member": "node-1",
                "cluster-address": "fd2b:5d1a:7c93:101::10",
                "dpu-agent-address": "10.22.2.10",
            }
        }
    )

    host = relation.find_host(rel, "node-1")

    assert host is not None
    assert host.dpu_agent_address == ipaddress.ip_address("10.22.2.10")


def test_find_host_does_not_fall_back_when_dpu_agent_address_is_invalid():
    unit = _Unit("microcloud/0")
    rel = _Relation(
        {
            unit: {
                "member": "node-1",
                "cluster-address": "fd2b:5d1a:7c93:101::10",
                "dpu-agent-address": "not-an-ip",
            }
        }
    )

    host = relation.find_host(rel, "node-1")

    assert host is not None
    assert host.dpu_agent_address is None


def test_find_host_tolerates_bad_fields():
    unit = _Unit("microcloud/0")
    rel = _Relation({unit: {"member": "node-1", "cluster-address": "nope", "tokens": "{"}})

    host = relation.find_host(rel, "node-1")

    assert host is not None
    assert host.dpu_agent_address is None
    assert host.tokens == {}


def test_find_host_skips_units_without_a_member():
    rel = _Relation({_Unit("microcloud/0"): {}, _Unit("microcloud/1"): {"member": "node-2"}})

    assert relation.find_host(rel, "node-1") is None


@pytest.fixture
def ovn_publication():
    app = Mock()
    rel = Mock(data={app: {}})
    model = Mock()
    model.get_relation.return_value = rel
    charm = Mock(app=app, model=model)
    credentials = {
        "ca-cert": "cluster-ca",
        "client-cert": "member-certificate",
        "client-key": "member-private-key",
    }
    return charm, rel, credentials


def test_publish_ovn_grants_an_app_secret_and_keeps_credentials_out_of_databag(ovn_publication):
    charm, rel, credentials = ovn_publication
    charm.model.get_secret.side_effect = ops.SecretNotFoundError()
    secret = charm.app.add_secret.return_value
    secret.id = "secret:test"

    relation.publish_ovn(charm, "ssl:[fd42::1]:6641", "ssl:[fd42::1]:6642", credentials)

    charm.app.add_secret.assert_called_once_with(credentials, label=relation.OVN_CLIENT_LABEL)
    secret.grant.assert_called_once_with(rel)
    assert rel.data[charm.app] == {
        "ovn-northbound": "ssl:[fd42::1]:6641",
        "ovn-southbound": "ssl:[fd42::1]:6642",
        "ovn-client": "secret:test",
    }


def test_publish_ovn_rotates_content_and_updates_endpoints_in_place(ovn_publication):
    charm, rel, credentials = ovn_publication
    secret = charm.model.get_secret.return_value
    secret.id = "secret:test"
    rel.data[charm.app]["ovn-client"] = secret.id
    secret.peek_content.return_value = credentials
    rotated = credentials | {"client-cert": "new-certificate"}

    relation.publish_ovn(charm, "ssl:10.0.0.2:6641", "ssl:10.0.0.2:6642", rotated)

    secret.set_content.assert_called_once_with(rotated)
    charm.app.add_secret.assert_not_called()
    secret.grant.assert_not_called()
    assert rel.data[charm.app]["ovn-client"] == secret.id
    assert rel.data[charm.app]["ovn-northbound"] == "ssl:10.0.0.2:6641"


def test_publish_ovn_waits_for_complete_credentials(ovn_publication):
    charm, rel, credentials = ovn_publication
    credentials.pop("client-key")

    relation.publish_ovn(charm, "ssl:10.0.0.2:6641", "ssl:10.0.0.2:6642", credentials)

    charm.model.get_secret.assert_not_called()
    assert rel.data[charm.app] == {}
