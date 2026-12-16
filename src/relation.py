# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""The lxd_dpu interface: the databags this DPU and its host exchange.

Pairing uses unit databags. The DPU application also publishes
``ovn-northbound``, ``ovn-southbound`` and ``ovn-client``. The latter
identifies an app-owned Juju secret containing the OVN client credentials.

DPU unit databag:

- ``name``: constituent name, the DPU's hostname.
- ``host``: owning member, from ``host-pattern``.
- ``address``: the agent's listen address.
- ``joined``: ``"true"`` once ``join`` has succeeded; absent otherwise.

MicroCloud unit databag:

- ``member``: the unit's LXD member name.
- ``dpu-agent-address`` (or ``cluster-address``): the host IP that LXD gives
  the agent to join and the only source the agent accepts.
- ``tokens``: JSON object mapping each DPU unit it owns to a Juju secret ID.
"""

import ipaddress
import json
import logging
import re
from dataclasses import dataclass, field

import ops

logger = logging.getLogger(__name__)

RELATION = "host"
OVN_CLIENT_LABEL = "lxd-dpu-ovn-client"
OVN_CREDENTIAL_FIELDS = ("ca-cert", "client-cert", "client-key")


@dataclass(frozen=True)
class Host:
    """A MicroCloud unit, as its databag describes it."""

    unit: ops.Unit
    member: str
    dpu_agent_address: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
    tokens: dict[str, str] = field(default_factory=dict)


def derive_host(hostname: str, pattern: str) -> str | None:
    """Return the owning member's name from the DPU's hostname, or None if it doesn't match.

    Raises ValueError when the pattern is not a regular expression with a ``host`` group.
    """
    try:
        compiled = re.compile(pattern)
    except re.error as exc:
        raise ValueError(f"invalid host-pattern: {exc}") from exc

    if "host" not in compiled.groupindex:
        raise ValueError("host-pattern has no (?P<host>...) group")

    match = compiled.fullmatch(hostname)
    if match is None or not match.group("host"):
        return None

    return match.group("host")


def _host(unit: ops.Unit, data: ops.RelationDataContent) -> Host | None:
    member = data.get("member", "")
    if not member:
        return None

    dpu_agent_address = None
    address_key = "dpu-agent-address" if "dpu-agent-address" in data else "cluster-address"
    if data.get(address_key):
        try:
            dpu_agent_address = ipaddress.ip_address(data[address_key])
        except ValueError:
            logger.warning("%s published an invalid %s: %r", unit, address_key, data[address_key])

    tokens: dict[str, str] = {}
    if data.get("tokens"):
        try:
            parsed = json.loads(data["tokens"])
        except json.JSONDecodeError:
            logger.warning("%s published invalid tokens: %r", unit, data["tokens"])
        else:
            if isinstance(parsed, dict):
                tokens = {str(k): str(v) for k, v in parsed.items()}

    return Host(unit=unit, member=member, dpu_agent_address=dpu_agent_address, tokens=tokens)


def find_host(relation: ops.Relation, member: str) -> Host | None:
    """Return the related MicroCloud unit whose LXD member is ``member``, if any."""
    for unit in sorted(relation.units, key=lambda u: u.name):
        host = _host(unit, relation.data[unit])
        if host is not None and host.member == member:
            return host

    return None


def publish(
    relation: ops.Relation, unit: ops.Unit, *, name: str, host: str, address: str, joined: bool
) -> None:
    """Write this DPU's databag, changing only what differs."""
    data = relation.data[unit]
    wanted = {"name": name, "host": host, "address": address, "joined": "true" if joined else ""}
    for key, value in wanted.items():
        if data.get(key, "") != value:
            if value:
                data[key] = value
            else:
                del data[key]


def publish_ovn(
    charm: ops.CharmBase, northbound: str, southbound: str, credentials: dict[str, str]
) -> None:
    """Share OVN access with MicroCloud, keeping the key in an application secret."""
    rel = charm.model.get_relation(RELATION)
    if rel is None or not northbound or not southbound:
        return

    content = {field: credentials.get(field, "") for field in OVN_CREDENTIAL_FIELDS}
    if not all(content.values()):
        return

    try:
        secret = charm.model.get_secret(label=OVN_CLIENT_LABEL)
    except ops.SecretNotFoundError:
        secret = charm.app.add_secret(content, label=OVN_CLIENT_LABEL)
    else:
        if secret.peek_content() != content:
            secret.set_content(content)

    data = rel.data[charm.app]
    wanted = {
        "ovn-northbound": northbound,
        "ovn-southbound": southbound,
        "ovn-client": secret.id or secret.get_info().id,
    }
    if data.get("ovn-client") != wanted["ovn-client"]:
        secret.grant(rel)
    for key, value in wanted.items():
        if data.get(key) != value:
            data[key] = value
