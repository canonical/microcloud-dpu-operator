# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import pytest

import ovn_peer_secrets


def test_peer_cannot_decrypt_another_units_secret(tmp_path, monkeypatch):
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
