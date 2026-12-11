# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Targeted OVN peer secrets on Juju controllers with implicit peer access."""

import base64
import binascii
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

import ops

DIRECTORY = Path("/var/lib/microcloud-dpu/ovn-peer")
# Juju 4.0.16 added support for secret grants on peer relations. Older versions
# already let peer units read secrets, so restrict the plaintext with CMS.
PEER_GRANT_VERSION = "4.0.16"


class PeerSecretError(Exception):
    """The charm could not encrypt or decrypt an OVN peer secret."""


def _openssl(*args: str, data: bytes = b"") -> bytes:
    try:
        result = subprocess.run(
            ["openssl", *args], input=data, capture_output=True, check=True, timeout=30
        )
    except (OSError, subprocess.SubprocessError) as exc:
        # Keep key and payload material out of status and logs.
        raise PeerSecretError("OpenSSL could not process an OVN peer secret") from exc
    return result.stdout


def certificate() -> str:
    """Return this unit's stable recipient certificate, generating it on first use."""
    key = DIRECTORY / "key.pem"
    cert = DIRECTORY / "recipient.pem"
    try:
        DIRECTORY.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not key.is_file() or not cert.is_file():
            with TemporaryDirectory(dir=DIRECTORY) as staging:
                new_key = Path(staging) / key.name
                new_cert = Path(staging) / cert.name
                _openssl(
                    "req",
                    "-x509",
                    "-newkey",
                    "rsa:2048",
                    "-nodes",
                    "-subj",
                    "/CN=microcloud-dpu-peer",
                    "-days",
                    "3650",
                    "-keyout",
                    str(new_key),
                    "-out",
                    str(new_cert),
                )
                os.replace(new_key, key)
                os.replace(new_cert, cert)
        return cert.read_text()
    except OSError as exc:
        raise PeerSecretError("Cannot load this unit's OVN peer certificate") from exc


def seal(recipient: str, plaintext: str) -> str:
    """Encrypt an OVN peer payload for the unit presenting this public certificate."""
    try:
        with TemporaryDirectory() as staging:
            cert = Path(staging) / "recipient.pem"
            cert.write_text(recipient)
            encrypted = _openssl(
                "cms",
                "-encrypt",
                "-aes-256-gcm",
                "-binary",
                "-outform",
                "DER",
                str(cert),
                data=plaintext.encode(),
            )
    except OSError as exc:
        raise PeerSecretError("Cannot load the recipient's OVN peer certificate") from exc
    return base64.b64encode(encrypted).decode("ascii")


def open_secret(payload: str) -> str:
    """Decrypt an OVN peer payload addressed to this unit."""
    try:
        return _openssl(
            "cms",
            "-decrypt",
            "-binary",
            "-inform",
            "DER",
            "-inkey",
            str(DIRECTORY / "key.pem"),
            data=base64.b64decode(payload, validate=True),
        ).decode()
    except (binascii.Error, UnicodeError) as exc:
        raise PeerSecretError("Cannot decode the OVN peer payload") from exc


def grant(
    charm: ops.CharmBase, secret: ops.Secret, relation: ops.Relation, unit: ops.Unit
) -> None:
    """Grant an encrypted secret exclusively to its recipient where supported."""
    if charm.model.juju_version >= PEER_GRANT_VERSION:
        secret.grant(relation, unit=unit)
