# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import ipaddress
import json
from unittest.mock import patch

import pytest
from ops import testing

import agent
import firewall
import microovn
import ovn_peers
import snap
from charm import MicroCloudDPUCharm


@pytest.fixture
def placeholder(tmp_path):
    """An empty lxd-dpu-agent resource, as a Charmhub deployment attaches."""
    empty = tmp_path / "placeholder.snap"
    empty.write_bytes(b"")
    return testing.Resource(name="lxd-dpu-agent", path=empty)


def _internal(address="fd2b:5d1a:7c93::15"):
    prefix = 64 if ":" in address else 24
    subnet = ipaddress.ip_interface(f"{address}/{prefix}").network
    return testing.Network(
        "microcloud-internal",
        bind_addresses=[testing.BindAddress([testing.Address(address, cidr=str(subnet))])],
    )


def _install(**kwargs):
    kwargs.setdefault("networks", {_internal()})
    ctx = testing.Context(MicroCloudDPUCharm)
    return ctx.run(ctx.on.install(), testing.State(**kwargs))


def test_install_uses_the_channel_and_holds_refreshes(snap_commands, placeholder):
    calls, _ = snap_commands

    state = _install(config={"snap-channel": "latest/beta"}, resources={placeholder})

    assert ["snap", "install", "lxd-dpu-agent", "--channel", "latest/beta"] in calls
    assert ["snap", "refresh", "--hold", "lxd-dpu-agent"] in calls
    assert state.unit_status == testing.BlockedStatus("needs host relation")


def test_an_empty_resource_falls_back_to_the_channel(snap_commands, placeholder):
    calls, _ = snap_commands

    _install(resources={placeholder})

    assert ["snap", "install", "lxd-dpu-agent", "--channel", "latest/edge"] in calls


def test_install_prefers_an_attached_snap(snap_commands, tmp_path):
    calls, _ = snap_commands
    local = tmp_path / "lxd-dpu-agent.snap"
    local.write_bytes(b"snap")

    _install(resources={testing.Resource(name="lxd-dpu-agent", path=local)})

    assert ["snap", "install", "--dangerous", str(local)] in calls
    assert not any(c[:2] == ["snap", "install"] and "--channel" in c for c in calls)


def test_a_failed_install_blocks(placeholder):
    with patch.object(snap, "install_channel", side_effect=snap.SnapError("boom")):
        state = _install(resources={placeholder})

    assert state.unit_status == testing.BlockedStatus(
        "cannot install lxd-dpu-agent; see juju debug-log"
    )


PRESEED = ["snap", "run", "lxd-dpu-agent", "init", "--preseed"]


def test_install_sets_the_listen_address_from_the_binding(snap_commands, placeholder):
    calls, _ = snap_commands

    _install(config={"agent-port": 9443}, resources={placeholder})

    assert PRESEED in calls
    assert snap.listen_address() == "[fd2b:5d1a:7c93::15]:9443"


def test_ipv4_gives_an_unbracketed_address(snap_commands, placeholder):
    _install(networks={_internal("10.0.0.5")}, resources={placeholder})

    assert snap.listen_address() == "10.0.0.5:8443"


def test_an_unchanged_listen_address_is_not_set_again(snap_commands, placeholder, config_file):
    calls, _ = snap_commands
    config_file.write_text('config:\n  core.https_address: "[fd2b:5d1a:7c93::15]:8443"\n')

    _install(resources={placeholder})

    assert PRESEED not in calls


def test_an_invalid_port_blocks(snap_commands, placeholder):
    state = _install(config={"agent-port": 0}, resources={placeholder})

    assert state.unit_status == testing.BlockedStatus(
        "invalid agent address: 0 is not a valid port"
    )


def _host(member="node-1", **extra):
    return {"member": member, "cluster-address": "fd2b:5d1a:7c93::10", **extra}


def _relate(remote=None, local=None, **kwargs):
    remote = {0: _host()} if remote is None else remote
    rel = testing.Relation("host", remote_units_data=remote, local_unit_data=local or {})
    kwargs.setdefault("networks", {_internal()})
    ctx = testing.Context(MicroCloudDPUCharm)
    state = ctx.run(ctx.on.relation_changed(rel), testing.State(relations={rel}, **kwargs))
    return state, state.get_relation(rel.id)


def _token_secret(token="eyJ0b2tlbiI6dHJ1ZX0="):
    return testing.Secret(tracked_content={"token": token}, label="lxd-dpu-token-node-1-dpu-0")


def _offered(secret):
    return {0: _host(tokens=json.dumps({"microcloud-dpu/0": secret.id}))}


def test_the_dpu_publishes_its_name_host_and_address(snap_commands, placeholder):
    _, rel = _relate(resources={placeholder})

    assert rel.local_unit_data["name"] == "node-1-dpu-0"
    assert rel.local_unit_data["host"] == "node-1"
    assert rel.local_unit_data["address"] == "[fd2b:5d1a:7c93::15]:8443"
    assert "joined" not in rel.local_unit_data


def test_a_short_hostname_is_used_for_an_fqdn(snap_commands, placeholder, hostname):
    hostname.return_value = "node-1-dpu-0.maas"

    _, rel = _relate(resources={placeholder})

    assert rel.local_unit_data["name"] == "node-1-dpu-0"


def test_a_hostname_outside_the_pattern_blocks(snap_commands, placeholder, hostname):
    hostname.return_value = "bf3-01"

    state, rel = _relate(resources={placeholder})

    assert state.unit_status == testing.BlockedStatus("cannot derive host from bf3-01")
    assert "name" not in rel.local_unit_data


def test_a_custom_pattern_derives_the_host(snap_commands, placeholder, hostname):
    hostname.return_value = "bf3-node-7"

    _, rel = _relate(
        config={"host-pattern": r"bf3-(?P<host>node-[0-9]+)"},
        remote={0: _host("node-7")},
        resources={placeholder},
    )

    assert rel.local_unit_data["host"] == "node-7"


def test_a_pattern_without_a_host_group_blocks(snap_commands, placeholder):
    state, _ = _relate(config={"host-pattern": "dpu"}, resources={placeholder})

    assert state.unit_status == testing.BlockedStatus("host-pattern has no (?P<host>...) group")


def test_waits_for_the_owning_host(snap_commands, placeholder):
    state, _ = _relate(remote={0: _host("node-2")}, resources={placeholder})

    assert state.unit_status == testing.WaitingStatus("no microcloud unit for host node-1")


def test_waits_for_a_token_from_the_owning_host(snap_commands, placeholder):
    state, _ = _relate(resources={placeholder})

    assert state.unit_status == testing.WaitingStatus("waiting for join token")


def test_the_dpu_joins_with_the_token_and_starts_the_agent(snap_commands, placeholder):
    calls, _ = snap_commands
    secret = _token_secret()

    state, rel = _relate(remote=_offered(secret), secrets={secret}, resources={placeholder})

    join = ["snap", "run", "lxd-dpu-agent", "join", "eyJ0b2tlbiI6dHJ1ZX0="]
    assert ["snap", "stop", "lxd-dpu-agent"] in calls
    assert calls.index(["snap", "stop", "lxd-dpu-agent"]) < calls.index(join)
    assert calls[-1] == ["snap", "start", "--enable", "lxd-dpu-agent"]
    assert rel.local_unit_data["joined"] == "true"
    assert state.unit_status == testing.ActiveStatus("paired with node-1")


def test_a_paired_dpu_does_not_join_again(snap_commands, placeholder, state_file):
    calls, _ = snap_commands
    state_file.write_text("name: node-1-dpu-0\n")
    secret = _token_secret()

    state, rel = _relate(remote=_offered(secret), secrets={secret}, resources={placeholder})

    assert not any(c[:4] == ["snap", "run", "lxd-dpu-agent", "join"] for c in calls)
    assert ["snap", "start", "--enable", "lxd-dpu-agent"] in calls
    assert rel.local_unit_data["joined"] == "true"
    assert state.unit_status == testing.ActiveStatus("paired with node-1")


def test_a_token_for_another_unit_is_ignored(snap_commands, placeholder):
    secret = _token_secret()
    remote = {0: _host(tokens=json.dumps({"microcloud-dpu/1": secret.id}))}

    state, _ = _relate(remote=remote, secrets={secret}, resources={placeholder})

    assert state.unit_status == testing.WaitingStatus("waiting for join token")


def test_an_unreadable_token_waits(snap_commands, placeholder):
    remote = {0: _host(tokens=json.dumps({"microcloud-dpu/0": "secret:missing"}))}

    state, _ = _relate(remote=remote, resources={placeholder})

    assert state.unit_status == testing.WaitingStatus("waiting for join token")


def test_a_failed_join_blocks_without_the_token(snap_commands, placeholder):
    secret = _token_secret()
    error = agent.AgentError("LXD rejected the join: Forbidden: token expired")

    with patch.object(agent, "join", side_effect=error):
        state, rel = _relate(remote=_offered(secret), secrets={secret}, resources={placeholder})

    assert state.unit_status == testing.BlockedStatus(
        "cannot join node-1: LXD rejected the join: Forbidden: token expired"
    )
    assert "joined" not in rel.local_unit_data


def test_a_join_that_cannot_reach_the_host_waits(snap_commands, placeholder):
    secret = _token_secret()
    error = agent.JoinRetryError("Failed connecting to LXD: i/o timeout")

    with patch.object(agent, "join", side_effect=error):
        state, rel = _relate(remote=_offered(secret), secrets={secret}, resources={placeholder})

    assert state.unit_status == testing.WaitingStatus(
        "cannot join node-1: Failed connecting to LXD: i/o timeout"
    )
    assert "joined" not in rel.local_unit_data


def test_the_agent_port_is_filtered_before_the_join(snap_commands, placeholder):
    calls, _ = snap_commands
    secret = _token_secret()

    _relate(remote=_offered(secret), secrets={secret}, resources={placeholder})

    nft = calls.index(["nft", "-f", "-"])
    assert nft < calls.index(["snap", "run", "lxd-dpu-agent", "join", "eyJ0b2tlbiI6dHJ1ZX0="])


def test_waits_for_the_host_cluster_address(snap_commands, placeholder):
    remote = {0: {"member": "node-1"}}

    state, _ = _relate(remote=remote, resources={placeholder})

    assert state.unit_status == testing.WaitingStatus("host node-1 has no cluster address")


def test_a_firewall_failure_blocks_before_the_join(snap_commands, placeholder):
    calls, _ = snap_commands
    secret = _token_secret()

    with patch.object(firewall, "apply", side_effect=firewall.FirewallError("boom")):
        state, _ = _relate(remote=_offered(secret), secrets={secret}, resources={placeholder})

    assert state.unit_status == testing.BlockedStatus(
        "cannot filter the agent port; see juju debug-log"
    )
    assert not any(c[:4] == ["snap", "run", "lxd-dpu-agent", "join"] for c in calls)


def _paired_state(state_file, secret, remote=None, address="[fd2b:5d1a:7c93::15]:8443", **kwargs):
    state_file.write_text("name: node-1-dpu-0\n")
    rel = testing.Relation(
        "host",
        remote_app_name="microcloud",
        remote_units_data=_offered(secret) if remote is None else remote,
        local_unit_data={"joined": "true"},
    )
    stored = testing.StoredState(
        owner_path="MicroCloudDPUCharm",
        content={"owner": "microcloud/0", "paired_address": address},
    )
    return rel, testing.State(
        relations={rel}, secrets={secret}, networks={_internal()}, stored_states={stored}, **kwargs
    )


def test_relation_broken_unpairs_and_removes_the_filter(snap_commands, placeholder, state_file):
    calls, _ = snap_commands
    rel, state = _paired_state(state_file, _token_secret(), resources={placeholder})
    ctx = testing.Context(MicroCloudDPUCharm)

    out = ctx.run(ctx.on.relation_broken(rel), state)

    assert ["snap", "stop", "--disable", "lxd-dpu-agent"] in calls
    assert ["nft", "delete", "table", "inet", "lxd-dpu-agent"] in calls
    assert not state_file.exists()
    assert out.unit_status == testing.BlockedStatus("needs host relation")


def test_the_owning_host_departing_unpairs(snap_commands, placeholder, state_file):
    calls, _ = snap_commands
    # Juju no longer lists the departing unit.
    rel, state = _paired_state(state_file, _token_secret(), remote={}, resources={placeholder})
    ctx = testing.Context(MicroCloudDPUCharm)

    out = ctx.run(ctx.on.relation_departed(rel, remote_unit=0, departing_unit=0), state)

    assert ["snap", "stop", "--disable", "lxd-dpu-agent"] in calls
    assert not state_file.exists()
    assert out.unit_status == testing.WaitingStatus("no microcloud unit for host node-1")


def test_another_unit_departing_keeps_the_pairing(snap_commands, placeholder, state_file):
    calls, _ = snap_commands
    rel, state = _paired_state(state_file, _token_secret(), resources={placeholder})
    ctx = testing.Context(MicroCloudDPUCharm)

    out = ctx.run(ctx.on.relation_departed(rel, remote_unit=1, departing_unit=1), state)

    assert ["snap", "stop", "--disable", "lxd-dpu-agent"] not in calls
    assert state_file.exists()
    assert out.unit_status == testing.ActiveStatus("paired with node-1")


def test_a_failed_unpair_blocks(snap_commands, placeholder, state_file):
    rel, state = _paired_state(state_file, _token_secret(), resources={placeholder})
    ctx = testing.Context(MicroCloudDPUCharm)

    with patch.object(agent, "unpair", side_effect=agent.AgentError("cannot stop the agent")):
        out = ctx.run(ctx.on.relation_broken(rel), state)

    assert out.unit_status == testing.BlockedStatus("cannot unpair; see juju debug-log")


def test_refresh_pairing_forgets_the_host_and_waits_for_a_new_token(
    snap_commands, placeholder, state_file
):
    calls, _ = snap_commands
    # The host has dropped the old token after the first pairing.
    remote = {0: _host()}
    rel, state = _paired_state(state_file, _token_secret(), remote=remote, resources={placeholder})
    ctx = testing.Context(MicroCloudDPUCharm)

    out = ctx.run(ctx.on.action("refresh-pairing"), state)

    assert ["snap", "stop", "--disable", "lxd-dpu-agent"] in calls
    assert not state_file.exists()
    assert "joined" not in out.get_relation(rel.id).local_unit_data
    assert ctx.action_results == {"status": "waiting for join token"}


def test_refresh_pairing_fails_when_unpair_fails(snap_commands, placeholder, state_file):
    _, state = _paired_state(state_file, _token_secret(), resources={placeholder})
    ctx = testing.Context(MicroCloudDPUCharm)

    with (
        patch.object(agent, "unpair", side_effect=agent.AgentError("boom")),
        pytest.raises(testing.ActionFailed, match="cannot unpair"),
    ):
        ctx.run(ctx.on.action("refresh-pairing"), state)


def test_a_new_agent_address_re_pairs(snap_commands, placeholder, state_file):
    calls, _ = snap_commands
    secret = _token_secret()
    rel, state = _paired_state(
        state_file, secret, address="[fd2b:5d1a:7c93::99]:8443", resources={placeholder}
    )
    ctx = testing.Context(MicroCloudDPUCharm)

    out = ctx.run(ctx.on.relation_changed(rel), state)

    stop = calls.index(["snap", "stop", "--disable", "lxd-dpu-agent"])
    assert stop < calls.index(["snap", "run", "lxd-dpu-agent", "join", "eyJ0b2tlbiI6dHJ1ZX0="])
    assert out.get_relation(rel.id).local_unit_data["address"] == "[fd2b:5d1a:7c93::15]:8443"
    assert out.unit_status == testing.ActiveStatus("paired with node-1")


def test_an_unchanged_address_keeps_the_pairing(snap_commands, placeholder, state_file):
    calls, _ = snap_commands
    rel, state = _paired_state(state_file, _token_secret(), resources={placeholder})
    ctx = testing.Context(MicroCloudDPUCharm)

    ctx.run(ctx.on.relation_changed(rel), state)

    assert ["snap", "stop", "--disable", "lxd-dpu-agent"] not in calls


CONNECT_ENV = ["snap", "connect", "lxd-dpu-agent:ovn-env", "microovn:ovn-env"]


def test_the_agent_is_not_connected_without_microovn(snap_commands, placeholder):
    calls, _ = snap_commands

    _install(resources={placeholder})

    assert not any(c[:2] == ["snap", "connect"] for c in calls)


def test_the_agent_is_connected_to_microovn(snap_commands, placeholder, microovn_listed):
    calls, _ = snap_commands
    microovn_listed.update(rev="1234", tracking="latest/edge")

    _install(resources={placeholder})

    assert CONNECT_ENV in calls
    assert ["snap", "restart", "lxd-dpu-agent"] not in calls


def test_a_running_agent_restarts_once_after_new_connections(
    snap_commands, placeholder, microovn_listed
):
    calls, _ = snap_commands
    microovn_listed.update(rev="1234", tracking="latest/edge")

    with patch.object(agent, "active", return_value=True):
        _install(resources={placeholder})
        _install(resources={placeholder})

    assert calls.count(["snap", "restart", "lxd-dpu-agent"]) == 1
    assert calls.count(CONNECT_ENV) == 1


def test_a_failed_connection_blocks(snap_commands, placeholder, microovn_listed):
    microovn_listed.update(rev="1234", tracking="latest/edge")

    with patch.object(snap, "connect", side_effect=snap.SnapError("boom")):
        state = _install(resources={placeholder})

    assert state.unit_status == testing.BlockedStatus(
        "cannot connect lxd-dpu-agent to microovn; see juju debug-log"
    )


def _peers(local=None, app=None, peers=None):
    return testing.PeerRelation(
        "ovn",
        local_unit_data=local or {},
        local_app_data=app or {},
        peers_data=peers or {},
    )


def _reconciled(peer, **kwargs):
    kwargs.setdefault("networks", {_internal()})
    ctx = testing.Context(MicroCloudDPUCharm)
    state = ctx.run(ctx.on.config_changed(), testing.State(relations={peer}, **kwargs))
    return state, state.get_relation(peer.id)


INSTALL_MICROOVN = ["snap", "install", "microovn", "--channel", "latest/edge"]
HOLD_MICROOVN = ["snap", "refresh", "--hold", "microovn"]


def test_an_empty_microovn_channel_installs_nothing(snap_commands, placeholder):
    calls, _ = snap_commands

    _reconciled(_peers(), resources={placeholder})

    assert not any(c[1] in ("install", "refresh") and "microovn" in c for c in calls)


def test_microovn_is_installed_from_its_channel_and_held(snap_commands, placeholder):
    calls, _ = snap_commands

    _, peer = _reconciled(
        _peers(), config={"microovn-channel": "latest/edge"}, resources={placeholder}
    )

    assert INSTALL_MICROOVN in calls
    assert HOLD_MICROOVN in calls
    assert peer.local_unit_data["microovn-channel"] == "latest/edge"


def test_an_installed_microovn_is_left_alone_with_an_empty_channel(
    snap_commands, placeholder, microovn_listed
):
    calls, _ = snap_commands
    microovn_listed.update(rev="1234", tracking="latest/edge")

    _, peer = _reconciled(_peers(), resources={placeholder})

    assert not any(c[:2] == ["snap", "refresh"] and "microovn" in c for c in calls)
    assert peer.local_unit_data["microovn-channel"] == "latest/edge"


def test_microovn_refreshes_on_this_units_turn(snap_commands, placeholder, microovn_listed):
    calls, _ = snap_commands
    microovn_listed.update(rev="1234", tracking="latest/edge")

    _, peer = _reconciled(
        _peers(app={"refresh": "microcloud-dpu/0"}),
        config={"microovn-channel": "26.03/stable"},
        resources={placeholder},
    )

    assert ["snap", "refresh", "microovn", "--channel", "26.03/stable"] in calls
    assert peer.local_unit_data["microovn-channel"] == "26.03/stable"


def test_microovn_waits_for_its_turn(snap_commands, placeholder, microovn_listed):
    calls, _ = snap_commands
    microovn_listed.update(rev="1234", tracking="latest/edge")

    with patch.object(agent, "paired", return_value=True):
        state, peer = _reconciled(
            _peers(app={"refresh": "microcloud-dpu/1"}),
            config={"microovn-channel": "26.03/stable"},
            resources={placeholder},
        )

    assert not any(c[:2] == ["snap", "refresh"] and "--channel" in c for c in calls)
    assert peer.local_unit_data["microovn-channel"] == "latest/edge"


def test_the_queued_refresh_is_appended_to_an_active_status(
    snap_commands, placeholder, microovn_listed
):
    microovn_listed.update(rev="1234", tracking="latest/edge")
    secret = _token_secret()
    host = testing.Relation("host", remote_units_data=_offered(secret))
    peer = _peers(app={"refresh": "microcloud-dpu/1"})
    ctx = testing.Context(MicroCloudDPUCharm)

    state = ctx.run(
        ctx.on.config_changed(),
        testing.State(
            relations={host, peer},
            secrets={secret},
            networks={_internal()},
            config={"microovn-channel": "26.03/stable"},
            resources={placeholder},
        ),
    )

    assert state.unit_status == testing.ActiveStatus(
        "paired with node-1; MicroOVN refresh to 26.03/stable queued"
    )


def test_the_leader_gives_the_turn_to_the_lowest_unit_behind(
    snap_commands, placeholder, microovn_listed
):
    microovn_listed.update(rev="1234", tracking="26.03/stable")
    peer = _peers(
        peers={2: {"microovn-channel": "latest/edge"}, 1: {"microovn-channel": "latest/edge"}}
    )

    _, peer = _reconciled(
        peer, leader=True, config={"microovn-channel": "26.03/stable"}, resources={placeholder}
    )

    assert peer.local_app_data["refresh"] == "microcloud-dpu/1"


def test_the_leader_clears_the_turn_once_every_unit_is_done(
    snap_commands, placeholder, microovn_listed
):
    microovn_listed.update(rev="1234", tracking="26.03/stable")
    peer = _peers(
        app={"refresh": "microcloud-dpu/1"},
        peers={1: {"microovn-channel": "26.03/stable"}},
    )

    _, peer = _reconciled(
        peer, leader=True, config={"microovn-channel": "26.03/stable"}, resources={placeholder}
    )

    assert "refresh" not in peer.local_app_data


def test_the_leader_skips_units_goal_state_dropped(snap_commands, placeholder, microovn_listed):
    microovn_listed.update(rev="1234", tracking="26.03/stable")
    peer = _peers(
        peers={1: {"microovn-channel": "latest/edge"}, 2: {"microovn-channel": "latest/edge"}}
    )

    with patch.object(
        ovn_peers, "goal_state_units", return_value={"microcloud-dpu/0", "microcloud-dpu/2"}
    ):
        _, peer = _reconciled(
            peer, leader=True, config={"microovn-channel": "26.03/stable"}, resources={placeholder}
        )

    assert peer.local_app_data["refresh"] == "microcloud-dpu/2"


def test_a_failed_microovn_install_blocks(snap_commands, placeholder):
    with patch.object(microovn, "install_channel", side_effect=snap.SnapError("boom")):
        state, _ = _reconciled(
            _peers(), config={"microovn-channel": "latest/edge"}, resources={placeholder}
        )

    assert state.unit_status == testing.BlockedStatus(
        "cannot install microovn; see juju debug-log"
    )


def test_a_failed_microovn_refresh_blocks(snap_commands, placeholder, microovn_listed):
    microovn_listed.update(rev="1234", tracking="latest/edge")

    with patch.object(microovn, "install_channel", side_effect=snap.SnapError("boom")):
        state, _ = _reconciled(
            _peers(app={"refresh": "microcloud-dpu/0"}),
            config={"microovn-channel": "26.03/stable"},
            resources={placeholder},
        )

    assert state.unit_status == testing.BlockedStatus(
        "cannot refresh microovn; see juju debug-log"
    )
