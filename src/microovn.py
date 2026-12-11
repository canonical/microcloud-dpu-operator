# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""The microovn snap on this DPU."""

import csv
import datetime
import hashlib
import http.client
import json
import logging
import re
import socket
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import yaml

import snap

logger = logging.getLogger(__name__)

SNAP_NAME = "microovn"
COMMON = Path("/var/snap/microovn/common")


def installed() -> tuple[str, str] | None:
    """Return the installed microovn snap's (revision, tracking channel), or None if absent."""
    return snap.installed(SNAP_NAME)


def install_channel(channel: str) -> None:
    """Install microovn from ``channel``, or refresh the installed snap to it."""
    snap.install_channel(channel, name=SNAP_NAME)


def hold() -> bool:
    """Return whether automatic refreshes of MicroOVN are held."""
    return snap.hold(SNAP_NAME)


class MicroOVNError(Exception):
    """A MicroOVN reconciliation operation failed."""


class Starting(MicroOVNError):
    """The MicroOVN database has not started yet."""


# Use snap run as the snap's command directory need not be on the hook PATH.
def _run(*args: str, app: str = SNAP_NAME, stdin: str | None = None) -> str:
    try:
        result = subprocess.run(
            ["snap", "run", app, *args],
            input=stdin,
            capture_output=True,
            text=True,
            check=False,
            timeout=90,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise MicroOVNError(f"{app} {args[0]} could not complete") from exc

    if result.returncode:
        # Keep preseed/token contents out of hook output, even if a future CLI echoes them.
        if stdin and any(line.startswith("token:") for line in stdin.splitlines()):
            detail = result.stderr.lower()
            if "database is still starting" in detail or "not yet initialized" in detail:
                raise Starting("MicroOVN database is still starting")
            raise MicroOVNError("MicroOVN rejected the join preseed")

        detail = result.stderr.strip().splitlines()
        message = detail[-1].removeprefix("Error: ") if detail else f"exit {result.returncode}"
        if (
            "database is still starting" in message.lower()
            or "not yet initialized" in message.lower()
        ):
            raise Starting(message)
        raise MicroOVNError(message)
    return result.stdout.strip()


def prepare_daemon() -> None:
    """Enable the daemon and give it access to DPU device information."""
    if "hardware-observe" not in snap.connected_plugs(SNAP_NAME):
        snap.connect("hardware-observe", ":hardware-observe", name=SNAP_NAME)
    if not any(
        fields[:3] == ["microovn.daemon", "enabled", "active"] for fields in _snap_services()
    ):
        snap.start("microovn.daemon")


def running_services() -> set[str]:
    """Return the names of the MicroOVN snap's active services."""
    return {
        fields[0].removeprefix(f"{SNAP_NAME}.")
        for fields in _snap_services()
        if fields[2] == "active"
    }


def _snap_services() -> list[list[str]]:
    return [
        fields
        for line in snap.services(SNAP_NAME).splitlines()[1:]
        if len(fields := line.split()) >= 3
    ]


def init(name: str, address: str, encap: str, *, token: str = "") -> None:
    """Bootstrap or join with explicitly chosen services and encapsulation."""
    services = "chassis,switch" if token else "central,chassis,switch"
    preseed = {
        "mode": "join" if token else "bootstrap",
        "name": name,
        "address": address,
        "services": services,
        "custom_encapsulation_ip": encap,
    }
    if token:
        preseed["token"] = token

    for attempt in range(3):
        try:
            _run("init", stdin=yaml.safe_dump(preseed))
        except Starting:
            if attempt == 2:
                raise
            time.sleep(2)
        else:
            return


def members() -> dict[str, str]:
    """Read the cluster member names and their MicroOVN addresses."""
    result = _run("cluster", "list", "--format", "csv")
    return {row[0]: row[1] for row in csv.reader(result.splitlines()) if len(row) >= 2}


def assigned_services() -> dict[str, set[str]]:
    """Read assigned roles for all members in MicroOVN's deployment summary."""
    assignments = {}
    lines = _run("status").splitlines()
    for member_line, service_line in zip(lines, lines[1:]):
        if member_line.startswith("- ") and service_line.strip().startswith("Services:"):
            name = member_line.removeprefix("- ").split(" (", 1)[0]
            assignments[name] = set(service_line.split(":", 1)[1].replace(" ", "").split(",")) - {
                ""
            }
    return assignments


def services(name: str) -> set[str]:
    """Read the member's assigned services and check its chassis and switch are active."""
    return assigned_services().get(name, set()).intersection(running_services() | {"central"})


def integration_bridge_ready() -> bool:
    """Return whether the local OVS instance has the OVN integration bridge."""
    try:
        _run("--timeout=5", "br-exists", "br-int", app="microovn.ovs-vsctl")
    except MicroOVNError:
        return False
    return True


def cluster_endpoint(address: str) -> str:
    """Format the cluster listener address for a unit awaiting initialization."""
    host = f"[{address}]" if ":" in address else address
    return f"{host}:6686"


def member_reachable(endpoint: str) -> bool:
    """Check MicroOVN's cluster listener, not just the machine's address."""
    host, _, port = endpoint.rpartition(":")
    try:
        with socket.create_connection((host.strip("[]"), int(port)), timeout=3):
            return True
    except OSError:
        return False


def remove_member(name: str) -> None:
    """Force-remove a member whose MicroOVN listener is unreachable."""
    _run("cluster", "remove", name, "--force")


def set_central(name: str, *, enabled: bool) -> None:
    """Add or remove central. MicroOVN protects the last central member."""
    _run("enable" if enabled else "disable", "central", "--node", name)


def _token_api(method: str, name: str = "") -> object:
    path = "/core/control/tokens"
    if name:
        path += "/" + quote(name, safe="")
    connection = http.client.HTTPConnection("control.socket", timeout=30)
    sock = socket.socket(socket.AF_UNIX)
    sock.settimeout(30)
    try:
        with sock:
            sock.connect(str(COMMON / "state/control.socket"))
            connection.sock = sock
            connection.request(method, path)
            response = connection.getresponse()
            body = response.read()
            if method == "DELETE" and response.status == 404:
                return None
            if response.status >= 400:
                raise MicroOVNError(f"MicroOVN token API returned HTTP {response.status}")
            return json.loads(body)["metadata"]
    except (OSError, http.client.HTTPException, ValueError, KeyError) as exc:
        raise MicroOVNError("Cannot read MicroOVN token API") from exc
    finally:
        connection.close()


def revoke_token(name: str) -> None:
    """Revoke a pending join token, if it still exists."""
    _token_api("DELETE", name)


def issue_token(name: str) -> tuple[str, datetime.datetime]:
    """Create one token and look up its expiry in the MicroOVN token API."""
    token = _run("cluster", "add", name)
    records = _token_api("GET")
    if isinstance(records, list):
        for record in records:
            if record["name"] == name:
                expiry = datetime.datetime.fromisoformat(
                    record["expires_at"].replace("Z", "+00:00")
                )
                return token, expiry
    raise MicroOVNError("The new MicroOVN join token has no expiry")


@dataclass(frozen=True)
class RaftServer:
    """One stable member of a Northbound or Southbound Raft cluster."""

    id: str
    address: str
    stable: bool


DATABASES = {"nb": "OVN_Northbound", "sb": "OVN_Southbound"}


def _appctl(database: str, operation: str, *args: str) -> str:
    return _run(
        "-t",
        str(COMMON / f"run/ovn/ovn{database}_db.ctl"),
        operation,
        DATABASES[database],
        *args,
        app="microovn.ovn-appctl",
    )


def raft_servers(database: str) -> list[RaftServer]:
    """Read stable server IDs and host addresses from appctl's Servers section."""
    status = _appctl(database, "cluster/status")
    _, marker, servers = status.partition("Servers:\n")
    if not marker:
        raise MicroOVNError("MicroOVN did not report Raft servers")
    members = []
    for line in servers.splitlines():
        #     8d59 (full-uuid at ssl:[fd00::1]:port) (self)
        match = re.match(r"^\s+\S+ \(([\da-f-]+) at (?:ssl|tcp):([^ )]+)\)(.*)$", line)
        if match:
            server_id, endpoint, flags = match.groups()
            address = endpoint.rsplit(":", 1)[0].strip("[]")
            stable = not flags.removeprefix(" (self)").startswith(
                (" (adding", " (removing", " (catching")
            )
            members.append(RaftServer(server_id, address, stable))
    if not members:
        raise MicroOVNError("MicroOVN reported no Raft servers")
    return members


def raft_healthy(database: str) -> bool:
    """Return whether this central member's OVN Raft database has an elected leader."""
    try:
        status = _appctl(database, "cluster/status")
    except MicroOVNError:
        return False
    header, marker, _ = status.partition("Servers:\n")
    if not marker:
        return False
    fields: dict[str, str] = {}
    for line in header.splitlines():
        key, sep, value = line.partition(":")
        if sep:
            fields[key.strip()] = value.strip()
    if fields.get("Status") != "cluster member":
        return False
    leader = fields.get("Leader", "")
    return bool(leader) and leader.lower() != "unknown"


def kick_raft_server(database: str, server_id: str) -> None:
    """Drop a dead server from one Raft cluster by ID."""
    _appctl(database, "cluster/kick", server_id)


def cluster_id() -> str | None:
    """Return the SHA-256 fingerprint of this member's MicroOVN cluster CA, or None."""
    try:
        pem = (COMMON / "data/pki/cacert.pem").read_text().strip()
    except OSError:
        return None
    return hashlib.sha256(pem.encode()).hexdigest() if pem else None


def ready(*, member: bool, central: bool) -> bool:
    """Return whether MicroOVN on this unit is serving again after a refresh."""
    try:
        active = running_services()
    except snap.SnapError:
        return False
    if "daemon" not in active:
        return False
    if member:
        if not {"chassis", "switch"} <= active:
            return False
        try:
            if not members():
                return False
        except MicroOVNError:
            return False
    return not central or all(raft_healthy(db) for db in DATABASES)


def access() -> tuple[str, str, dict[str, str]] | None:
    """Read both connections and the associated client PKI, without logging any of it."""
    data = COMMON / "data"
    try:
        env = {}
        for line in (data / "env/ovn.env").read_text().splitlines():
            key, _, value = line.partition("=")
            if key in ("OVN_NB_CONNECT", "OVN_SB_CONNECT"):
                env[key] = value.strip().strip('"')
        credentials = {
            key: (data / "pki" / filename).read_text()
            for key, filename in {
                "ca-cert": "cacert.pem",
                "client-cert": "client-cert.pem",
                "client-key": "client-privkey.pem",
            }.items()
        }
        northbound = env["OVN_NB_CONNECT"]
        southbound = env["OVN_SB_CONNECT"]
    except (OSError, KeyError):
        return None
    if not northbound or not southbound or not all(credentials.values()):
        return None
    return northbound, southbound, credentials
