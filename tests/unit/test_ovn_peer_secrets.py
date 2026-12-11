# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

from unittest.mock import Mock

import ops
import pytest

import ovn_peer_secrets


def test_older_peer_read_access_cannot_decrypt_another_units_secret(tmp_path, monkeypatch):
    first = tmp_path / "first"
    another = tmp_path / "another"
    monkeypatch.setattr(ovn_peer_secrets, "DIRECTORY", first)
    cert = ovn_peer_secrets.certificate()
    assert cert == ovn_peer_secrets.certificate()
    sealed = ovn_peer_secrets.seal(cert, "sensitive-test-token")
    assert ovn_peer_secrets.open_secret(sealed) == "sensitive-test-token"

    monkeypatch.setattr(ovn_peer_secrets, "DIRECTORY", another)
    ovn_peer_secrets.certificate()
    with pytest.raises(ovn_peer_secrets.PeerSecretError):
        ovn_peer_secrets.open_secret(sealed)


@pytest.mark.parametrize("version, supports_grant", [("3.6.19", False), ("4.0.17", True)])
def test_peer_secret_grants_are_targeted_where_supported(version, supports_grant):
    charm = Mock()
    charm.model.juju_version = ops.JujuVersion(version)
    secret, relation, unit = Mock(), Mock(), Mock()
    ovn_peer_secrets.grant(charm, secret, relation, unit)

    if supports_grant:
        secret.grant.assert_called_once_with(relation, unit=unit)
    else:
        secret.grant.assert_not_called()
