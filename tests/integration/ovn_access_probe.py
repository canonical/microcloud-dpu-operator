# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Probe the relation from the MicroCloud unit without printing credentials."""

import ipaddress
import json
import socket
import ssl
import subprocess
import sys
import tempfile
from pathlib import Path


def read(*command: str):
    return json.loads(
        subprocess.check_output(command, stderr=subprocess.DEVNULL, timeout=15, text=True)
    )


def endpoint(value: str) -> tuple[str, int]:
    scheme, rest = value.split(":", 1)
    address, port = rest.rsplit(":", 1)
    if scheme != "ssl":
        raise ValueError("unexpected scheme")
    return str(ipaddress.ip_address(address.strip("[]"))), int(port)


def check(app: str, mode: str) -> str:
    """Return a result without moving the secret out of the host unit."""
    try:
        (relation,) = read("relation-ids", "dpus", "--format=json")
        data = read("relation-get", "--format=json", "-r", relation, "--app", "-", app)
    except (subprocess.SubprocessError, ValueError):
        return "relation is unavailable"

    fields = {"ca-cert": "ca_cert", "client-cert": "client_cert", "client-key": "client_key"}
    if data.keys() & fields.keys() or any("PRIVATE KEY" in value for value in data.values()):
        return "credential material in application data"
    try:
        northbound = data["ovn-northbound"]
        southbound = data["ovn-southbound"]
        addresses = [endpoint(value) for value in northbound.split(",")]
        for value in southbound.split(","):
            endpoint(value)
        secret_id = data["ovn-client"]
        if not secret_id.startswith("secret:"):
            return "invalid client secret reference"
    except (KeyError, ValueError):
        return "OVN access data is incomplete or invalid"

    if mode == "endpoints":
        return northbound

    try:
        # Peek tests the grant without changing the revision followed by the charm.
        secret = read("secret-get", "--peek", "--format=json", secret_id)
        server = read("lxc", "query", "/1.0")
        config = server["config"]
        has_southbound = "network_ovn_southbound_connection" in server["api_extensions"]
    except (subprocess.SubprocessError, ValueError, KeyError):
        return "client secret or LXD config is unavailable"

    if config.get("network.ovn.northbound_connection") != northbound or any(
        not secret.get(field) or config.get("network.ovn." + key) != secret[field]
        for field, key in fields.items()
    ):
        return "LXD keys do not match OVN application and secret data"
    if has_southbound and config.get("network.ovn.southbound_connection") != southbound:
        return "LXD Southbound configuration does not match OVN application data"

    try:
        context = ssl.create_default_context(cadata=secret["ca-cert"])
        # The OVN certificate identifies the service, not every IP it listens on.
        context.check_hostname = False
        with tempfile.TemporaryDirectory(dir="/dev/shm") as directory:
            cert, key = Path(directory) / "cert.pem", Path(directory) / "key.pem"
            cert.write_text(secret["client-cert"])
            key.write_text(secret["client-key"])
            context.load_cert_chain(cert, key)
        for address, port in addresses:
            with (
                socket.create_connection((address, port), timeout=5) as raw,
                context.wrap_socket(raw) as tls,
            ):
                # An OVSDB response proves the database accepted the client
                # certificate even when TLS 1.3 reports acceptance later.
                tls.sendall(b'{"method":"list_dbs","params":[],"id":1}')
                response = b""
                for _ in range(16):
                    chunk = tls.recv(4096)
                    if not chunk:
                        return "Northbound OVSDB closed the connection"
                    response += chunk
                    try:
                        result = json.loads(response)
                    except ValueError:
                        continue
                    if result.get("id") != 1 or "OVN_Northbound" not in (
                        result.get("result") or []
                    ):
                        return "Northbound OVSDB returned an unexpected response"
                    break
                else:
                    return "Northbound OVSDB response exceeded the probe limit"
    except (OSError, ValueError):
        return "Northbound TLS or OVSDB connection failed"
    if has_southbound:
        return "LXD OVN keys including Southbound and authenticated Northbound OVSDB verified"
    return "LXD OVN keys and authenticated Northbound OVSDB verified"


if __name__ == "__main__":
    print(check(*sys.argv[1:]))
