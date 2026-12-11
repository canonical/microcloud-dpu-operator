# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import datetime
import json
from dataclasses import replace
from unittest.mock import patch

import ops
import pytest
from ops import testing

import agent
import microovn
import ovn_cluster
import ovn_peer_secrets
import ovn_peers
from charm import MicroCloudDPUCharm

APP = "microcloud-dpu"
LOCAL = f"{APP}/0"
OTHER = f"{APP}/1"
LOCAL_NAME = "node-1-dpu-0"
OTHER_NAME = "node-2-dpu-0"
LOCAL_ADDRESS = "fd00::10"
LOCAL_ENCAP = "fd01::10"
OTHER_ADDRESS = "fd00::11"


def identity(name: str, address: str) -> dict[str, str]:
    return {"name": name, "address": address, "host": name.split("-dpu-", 1)[0], "services": ""}


@pytest.fixture
def ovn(snap_commands, microovn_listed):
    microovn_listed.update(rev="1191", tracking="latest/edge")
    with (
        patch.object(microovn, "prepare_daemon"),
        patch.object(microovn, "access", return_value=None),
        patch.object(ovn_peer_secrets, "certificate", return_value="recipient-cert"),
        patch.object(ovn_peers, "goal_state_units", return_value={LOCAL, OTHER}) as present,
        patch.object(
            microovn, "members", side_effect=microovn.Starting("not initialized")
        ) as members,
        patch.object(microovn, "services", return_value={"central", "chassis", "switch"}) as roles,
        patch.object(microovn, "assigned_services", return_value={LOCAL_NAME: {"central"}}),
        patch.object(microovn, "init") as init,
        patch.object(microovn, "cluster_id", return_value="cluster-ca-digest"),
        patch.object(microovn, "raft_healthy", return_value=True),
        patch.object(microovn, "raft_servers", return_value=[]) as raft,
        patch.object(microovn, "revoke_token") as revoke,
    ):
        yield present, members, roles, init, raft, revoke


def peer(*, app=None, local=None, other=None):
    return testing.PeerRelation(
        "ovn",
        local_app_data=app or {},
        local_unit_data=local or {},
        peers_data={1: other} if other is not None else {},
    )


def state(relation, *, leader=True, enabled=True, encap=True, secrets=()):
    networks = {
        testing.Network(
            "microcloud-internal",
            bind_addresses=[testing.BindAddress([testing.Address(LOCAL_ADDRESS)])],
        )
    }
    if encap:
        networks.add(
            testing.Network(
                "ovn-underlay",
                bind_addresses=[testing.BindAddress([testing.Address(LOCAL_ENCAP)])],
            )
        )
    return testing.State(
        leader=leader,
        config={"ovn-cluster": enabled},
        networks=networks,
        relations=[relation],
        secrets=secrets,
    )


def test_starts_only_after_bootstrap_marker_has_been_committed(ovn, snap_commands, monkeypatch):
    monkeypatch.setenv("JUJU_AVAILABILITY_ZONE", "zone-a")
    _, members, _, init, _, _ = ovn
    relation = peer()
    ctx = testing.Context(MicroCloudDPUCharm)
    output = ctx.run(ctx.on.relation_created(relation), state(relation))
    relation = output.get_relation(relation.id)
    assert relation.local_app_data["bootstrap"] == LOCAL
    assert relation.local_unit_data["address"] == LOCAL_ADDRESS
    assert relation.local_unit_data["encap"] == LOCAL_ENCAP
    assert relation.local_unit_data["zone"] == "zone-a"
    assert json.loads(relation.local_app_data["members"])[LOCAL]["zone"] == "zone-a"
    assert ["snap", "refresh", "--hold", "microovn"] in snap_commands[0]
    init.assert_not_called()

    members.side_effect = [microovn.Starting("not initialized")] + [
        {LOCAL_NAME: f"[{LOCAL_ADDRESS}]:6686"}
    ] * 3
    with (
        patch.object(agent, "active", return_value=True),
        patch.object(agent, "restart") as restart,
    ):
        output = ctx.run(ctx.on.update_status(), output)
        output = ctx.run(ctx.on.update_status(), output)
    init.assert_called_once_with(LOCAL_NAME, LOCAL_ADDRESS, LOCAL_ENCAP, token="")
    restart.assert_called_once()
    assert output.get_relation(relation.id).local_unit_data["member"] == "true"
    assert output.get_relation(relation.id).local_app_data["bootstrapped"] == "true"


def test_pairing_waits_for_local_membership_and_the_integration_bridge(ovn, state_file):
    _, members, _, _, _, _ = ovn
    secret = testing.Secret(tracked_content={"token": "join-token"})
    host = testing.Relation(
        "host",
        remote_units_data={
            0: {
                "member": "node-1",
                "cluster-address": "fd00::1",
                "tokens": json.dumps({LOCAL: secret.id}),
            }
        },
    )
    cluster = peer()
    initial = state(cluster, secrets={secret})
    initial = replace(initial, relations={cluster, host})
    ctx = testing.Context(MicroCloudDPUCharm)

    with patch.object(microovn, "integration_bridge_ready", return_value=True) as bridge:
        output = ctx.run(ctx.on.relation_changed(host), initial)
        assert output.get_relation(host.id).local_unit_data["name"] == LOCAL_NAME
        assert "joined" not in output.get_relation(host.id).local_unit_data
        assert not state_file.exists()
        bridge.assert_not_called()

        members.side_effect = None
        members.return_value = {LOCAL_NAME: f"[{LOCAL_ADDRESS}]:6686"}
        bridge.return_value = False
        output = ctx.run(ctx.on.update_status(), output)
        assert output.get_relation(cluster.id).local_unit_data["member"] == "true"
        assert "waiting for MicroOVN membership and br-int before pairing" in (
            output.unit_status.message
        )
        assert output.unit_status.name == "waiting"
        assert not state_file.exists()

        bridge.return_value = True
        output = ctx.run(ctx.on.update_status(), output)
        assert output.get_relation(host.id).local_unit_data["joined"] == "true"
        assert state_file.exists()

        members.side_effect = microovn.MicroOVNError("cluster unavailable")
        bridge.reset_mock()
        output = ctx.run(ctx.on.update_status(), output)
        assert output.get_relation(host.id).local_unit_data["joined"] == "true"
        assert state_file.exists()
        bridge.assert_not_called()


def test_new_leader_honours_the_live_bootstrapper_then_replaces_a_departed_one(ovn):
    present, _, _, init, _, _ = ovn
    relation = peer(app={"bootstrap": OTHER}, other={"name": OTHER_NAME})
    ctx = testing.Context(MicroCloudDPUCharm)
    output = ctx.run(ctx.on.leader_elected(), state(relation))
    assert output.get_relation(relation.id).local_app_data["bootstrap"] == OTHER
    init.assert_not_called()

    present.return_value = {LOCAL}
    output = ctx.run(ctx.on.update_status(), output)
    assert output.get_relation(relation.id).local_app_data["bootstrap"] == LOCAL
    init.assert_not_called()


def test_power_loss_does_not_clear_bootstrap_or_member_markers(ovn):
    _, _, _, init, _, _ = ovn
    relation = peer(
        app={"bootstrap": LOCAL, "bootstrapped": "true", "driver": LOCAL},
        local={"name": LOCAL_NAME, "member": "true", "services": "central,chassis,switch"},
    )
    ctx = testing.Context(MicroCloudDPUCharm)
    output = ctx.run(ctx.on.update_status(), state(relation))

    assert output.unit_status == testing.MaintenanceStatus("waiting for MicroOVN to start")
    assert output.get_relation(relation.id).local_unit_data["member"] == "true"
    assert output.get_relation(relation.id).local_app_data["bootstrap"] == LOCAL
    init.assert_not_called()


def test_failed_init_does_not_mark_a_member_without_switch_and_chassis(ovn):
    _, members, roles, init, _, _ = ovn
    relation = peer(
        app={
            "bootstrap": LOCAL,
            "members": json.dumps({LOCAL: identity(LOCAL_NAME, LOCAL_ADDRESS)}),
        },
    )
    ctx = testing.Context(MicroCloudDPUCharm)
    members.side_effect = [
        microovn.Starting("not initialized"),
        {LOCAL_NAME: f"[{LOCAL_ADDRESS}]:6686"},
    ]
    roles.return_value = {"switch"}
    output = ctx.run(ctx.on.update_status(), state(relation))

    assert output.unit_status.name == "blocked"
    assert "cannot bootstrap MicroOVN" in output.unit_status.message
    assert "member" not in output.get_relation(relation.id).local_unit_data
    init.assert_called_once()


def test_nonmember_leader_leaves_member_as_driver(ovn):
    relation = peer(
        app={"bootstrap": OTHER},
        other={
            "name": OTHER_NAME,
            "address": OTHER_ADDRESS,
            "host": "node-2",
            "member": "true",
            "services": "central,chassis,switch",
        },
    )
    ctx = testing.Context(MicroCloudDPUCharm)
    output = ctx.run(ctx.on.leader_elected(), state(relation))
    assert output.get_relation(relation.id).local_app_data["driver"] == OTHER
    assert output.unit_status == testing.WaitingStatus("waiting for MicroOVN join token")


@pytest.mark.parametrize("juju_version", ["3.6.31", "4.0.17"])
def test_driver_revokes_previous_request_and_grants_only_its_next_joiner(ovn, juju_version):
    _, members, _, _, _, revoke = ovn
    members.side_effect = None
    members.return_value = {LOCAL_NAME: f"[{LOCAL_ADDRESS}]:6686"}
    expiry = datetime.datetime.now(datetime.UTC) + datetime.timedelta(hours=3)
    relation = peer(
        app={"bootstrap": LOCAL, "driver": OTHER},
        other={
            "name": OTHER_NAME,
            "host": "node-2",
            "address": OTHER_ADDRESS,
            "encap": "fd01::11",
            "zone": "zone-b",
            "ready": "true",
            "recipient": "other-cert",
            "join": json.dumps({"unit": LOCAL, "name": "old-token-name"}),
        },
    )
    ctx = testing.Context(MicroCloudDPUCharm, juju_version=juju_version)
    with (
        patch.object(
            microovn, "issue_token", return_value=("private-join-token", expiry)
        ) as issue,
        patch.object(ovn_peer_secrets, "seal", return_value="sealed-test-content") as seal,
    ):
        output = ctx.run(ctx.on.leader_elected(), state(relation))
        issue.assert_not_called()
        enrolled = json.loads(output.get_relation(relation.id).local_app_data["members"])
        assert enrolled[OTHER] == identity(OTHER_NAME, OTHER_ADDRESS) | {"zone": "zone-b"}
        output = ctx.run(ctx.on.update_status(), output)
        (secret,) = output.secrets
        output = replace(output, secrets=[replace(secret, remote_grants={})])
        output = ctx.run(ctx.on.update_status(), output)

    revoke.assert_any_call("old-token-name")
    assert revoke.call_args_list[0].args == ("old-token-name",)
    issue.assert_called_once_with(OTHER_NAME)
    seal.assert_called_once_with("other-cert", "private-join-token")
    output_peer = output.get_relation(relation.id)
    assert output_peer.local_app_data["joining"] == OTHER
    assert "private-join-token" not in str(output_peer.local_unit_data)
    (secret,) = output.secrets
    assert secret.latest_content == {"sealed": "sealed-test-content"}
    assert secret.remote_grants == {relation.id: {OTHER}}


@pytest.mark.parametrize("published_membership", [True, False])
def test_departed_running_member_is_preserved_and_flagged(ovn, published_membership):
    present, members, _, _, _, revoke = ovn
    present.return_value = {LOCAL}
    members.side_effect = None
    members.return_value = {
        LOCAL_NAME: f"[{LOCAL_ADDRESS}]:6686",
        OTHER_NAME: f"[{OTHER_ADDRESS}]:6686",
    }
    departed = {OTHER: identity(OTHER_NAME, OTHER_ADDRESS)}
    if published_membership:
        departed[OTHER]["services"] = "chassis,switch"
    relation = peer(app={"cluster-id": "cluster-ca-digest", "members": json.dumps(departed)})
    ctx = testing.Context(MicroCloudDPUCharm)
    with (
        patch.object(microovn, "member_reachable", return_value=True),
        patch.object(microovn, "remove_member") as remove,
    ):
        output = ctx.run(ctx.on.update_status(), state(relation))

    remove.assert_not_called()
    revoke.assert_not_called()
    assert f"MicroOVN member {OTHER_NAME} has no unit" in output.unit_status.message


def test_departure_is_cleaned_from_both_raft_databases_when_clustering_off(ovn):
    present, members, _, _, raft, revoke = ovn
    present.return_value = {LOCAL}
    members.side_effect = None
    members.return_value = {
        LOCAL_NAME: f"[{LOCAL_ADDRESS}]:6686",
        OTHER_NAME: f"[{OTHER_ADDRESS}]:6686",
    }
    departed = {
        OTHER: {
            "name": OTHER_NAME,
            "address": OTHER_ADDRESS,
            "host": "node-2",
            "services": "central,chassis,switch",
        }
    }
    relation = peer(
        app={
            "bootstrapped": "true",
            "cluster-id": "cluster-ca-digest",
            "members": json.dumps(departed),
        }
    )
    raft.return_value = [microovn.RaftServer("dead-id", OTHER_ADDRESS, True)]
    ctx = testing.Context(MicroCloudDPUCharm)
    with (
        patch.object(microovn, "member_reachable", return_value=False),
        patch.object(microovn, "remove_member") as remove,
        patch.object(microovn, "kick_raft_server") as kick,
    ):
        output = ctx.run(ctx.on.update_status(), state(relation, enabled=False))

    remove.assert_called_once_with(OTHER_NAME)
    revoke.assert_called_once_with(OTHER_NAME)
    assert [call.args for call in kick.call_args_list] == [("nb", "dead-id"), ("sb", "dead-id")]
    assert "MicroOVN clustering off, cluster left running" in output.unit_status.message


def test_driver_reissues_a_request_whose_owned_secret_is_gone(ovn):
    _, members, _, _, _, revoke = ovn
    members.side_effect = None
    members.return_value = {LOCAL_NAME: f"[{LOCAL_ADDRESS}]:6686"}
    expiry = datetime.datetime.now(datetime.UTC) + datetime.timedelta(hours=3)
    stale = testing.Secret({"sealed": "removed-secret"})
    relation = peer(
        app={
            "bootstrap": LOCAL,
            "driver": LOCAL,
            "driver-generation": "current-generation",
            "members": json.dumps({OTHER: identity(OTHER_NAME, OTHER_ADDRESS)}),
        },
        local={
            "token-generation": "current-generation",
            "join": json.dumps(
                {
                    "unit": OTHER,
                    "name": OTHER_NAME,
                    "address": OTHER_ADDRESS,
                    "generation": "current-generation",
                    "recipient": ovn_cluster._digest("other-cert"),
                    "secret": stale.id,
                    "expiry": expiry.isoformat(),
                }
            ),
        },
        other={
            "name": OTHER_NAME,
            "address": OTHER_ADDRESS,
            "encap": "fd01::11",
            "ready": "true",
            "recipient": "other-cert",
        },
    )
    ctx = testing.Context(MicroCloudDPUCharm, juju_version="4.0.17")
    with (
        patch.object(
            microovn, "issue_token", return_value=("private-join-token", expiry)
        ) as issue,
        patch.object(ovn_peer_secrets, "seal", return_value="new-kind-of-sealed-content"),
    ):
        output = ctx.run(ctx.on.update_status(), state(relation))

    revoke.assert_any_call(OTHER_NAME)
    issue.assert_called_once_with(OTHER_NAME)
    (secret,) = output.secrets
    assert secret.id != stale.id
    assert secret.latest_content == {"sealed": "new-kind-of-sealed-content"}


@pytest.mark.parametrize("both_confirmed", [False, True])
def test_central_rebalance_waits_for_both_databases(ovn, both_confirmed):
    present, members, _, _, raft, _ = ovn
    names = [LOCAL_NAME, "node-1-dpu-1", OTHER_NAME, "node-3-dpu-0"]
    addresses = [LOCAL_ADDRESS, "fd00::12", OTHER_ADDRESS, "fd00::13"]
    desired_indices = {0, 2, 3}
    present.return_value = {f"{APP}/{index}" for index in range(len(names))}
    members.side_effect = None
    members.return_value = {
        name: f"[{address}]:6686" for name, address in zip(names, addresses, strict=True)
    }
    relation = testing.PeerRelation(
        "ovn",
        local_app_data={
            "bootstrap": LOCAL,
            "central": json.dumps([names[i] for i in sorted(desired_indices)]),
        },
        peers_data={
            i: {
                "name": names[i],
                "address": addresses[i],
                "host": names[i].split("-dpu-", 1)[0],
                "services": "central,chassis,switch",
                "member": "true",
            }
            for i in (1, 2, 3)
        },
    )
    observed = [microovn.RaftServer(f"id-{i}", addresses[i], True) for i in range(len(names))]
    raft.side_effect = [observed, observed if both_confirmed else observed[:-1]]
    ctx = testing.Context(MicroCloudDPUCharm)
    with (
        patch.object(
            microovn, "assigned_services", return_value=dict.fromkeys(names, {"central"})
        ),
        patch.object(microovn, "set_central") as change,
    ):
        ctx.run(ctx.on.update_status(), state(relation))

    if both_confirmed:
        change.assert_called_once_with(names[1], enabled=False)
    else:
        change.assert_not_called()


def test_pending_raft_cleanup_precedes_the_next_join_and_central_change(ovn):
    present, members, _, _, raft, _ = ovn
    present.return_value = {LOCAL, OTHER}
    members.side_effect = None
    members.return_value = {LOCAL_NAME: f"[{LOCAL_ADDRESS}]:6686"}
    dead_unit = f"{APP}/2"
    dead_address = "fd00::12"
    departed = {
        dead_unit: {
            "name": "node-3-dpu-0",
            "address": dead_address,
            "host": "node-3",
            "services": "central,chassis,switch",
        }
    }
    relation = peer(
        app={
            "bootstrapped": "true",
            "cluster-id": "cluster-ca-digest",
            "members": json.dumps(departed),
        },
        other={
            "name": OTHER_NAME,
            "address": OTHER_ADDRESS,
            "encap": "fd01::11",
            "ready": "true",
            "recipient": "other-cert",
        },
    )
    raft.return_value = [microovn.RaftServer("still-in-raft", dead_address, True)]
    ctx = testing.Context(MicroCloudDPUCharm)
    with (
        patch.object(microovn, "kick_raft_server") as kick,
        patch.object(ovn_cluster.Cluster, "_refresh_request") as issue,
        patch.object(ovn_cluster.Cluster, "_set_central") as change,
    ):
        output = ctx.run(ctx.on.update_status(), state(relation))

    assert [call.args for call in kick.call_args_list] == [
        ("nb", "still-in-raft"),
        ("sb", "still-in-raft"),
    ]
    assert json.loads(output.get_relation(relation.id).local_unit_data["raft-cleanup"]) == {
        dead_unit: dead_address,
    }
    issue.assert_not_called()
    change.assert_not_called()


def test_departed_bootstrap_marker_is_preserved_while_listener_answers(ovn):
    present, _, _, init, _, _ = ovn
    present.return_value = {LOCAL}
    relation = peer(
        app={
            "bootstrap": OTHER,
            "members": json.dumps({OTHER: identity(OTHER_NAME, OTHER_ADDRESS)}),
        },
    )
    ctx = testing.Context(MicroCloudDPUCharm)
    with patch.object(microovn, "member_reachable", return_value=True) as reachable:
        output = ctx.run(ctx.on.leader_elected(), state(relation))

    reachable.assert_called_once_with(f"[{OTHER_ADDRESS}]:6686")
    assert output.get_relation(relation.id).local_app_data["bootstrap"] == OTHER
    init.assert_not_called()


@pytest.mark.parametrize("installed", [False, True])
def test_nonmember_leader_relays_driver_access_while_waiting_for_ovn(
    ovn, microovn_listed, installed
):
    if not installed:
        microovn_listed.clear()
    credentials = {"ca-cert": "ca", "client-cert": "certificate", "client-key": "key"}
    access = ("ssl:[fd00::11]:6641", "ssl:[fd00::11]:6642", credentials)
    secret = testing.Secret(tracked_content={"sealed": "sealed-driver-access"})
    relation = peer(
        app={
            "bootstrap": OTHER,
            "driver": OTHER,
            "driver-generation": "generation",
        },
        other={
            "name": OTHER_NAME,
            "host": "node-2",
            "address": OTHER_ADDRESS,
            "member": "true",
            "services": "central,chassis,switch",
            "access-secret": secret.id,
            "access-recipient": LOCAL,
            "access-generation": "generation",
        },
    )
    ctx = testing.Context(MicroCloudDPUCharm)
    with (
        patch.object(
            ovn_peer_secrets, "open_secret", return_value=json.dumps(access)
        ) as open_secret,
        patch("ovn_cluster.relation.publish_ovn") as publish,
    ):
        output = ctx.run(ctx.on.update_status(), state(relation, secrets=[secret]))

    open_secret.assert_called_once_with("sealed-driver-access")
    assert publish.call_args.args[1:] == access
    assert output.get_relation(relation.id).local_app_data["driver"] == OTHER
    expected = (
        "waiting for MicroOVN join token"
        if installed
        else "microovn not installed; set microovn-channel"
    )
    assert output.unit_status.message == expected


@pytest.mark.parametrize("juju_version", ["3.6.31", "4.0.17"])
def test_nonleader_driver_rotates_the_same_targeted_access_secret(ovn, juju_version):
    _, members, _, _, _, _ = ovn
    members.side_effect = None
    members.return_value = {LOCAL_NAME: f"[{LOCAL_ADDRESS}]:6686"}
    credentials = {"ca-cert": "ca", "client-cert": "certificate", "client-key": "key"}
    access = ("ssl:[fd00::10]:6641", "ssl:[fd00::10]:6642", credentials)
    rotated = (*access[:2], {**credentials, "client-key": "rotated-key"})
    relation = peer(
        app={
            "bootstrap": LOCAL,
            "bootstrapped": "true",
            "driver": LOCAL,
            "driver-generation": "generation",
            "leader": OTHER,
        },
        other={"name": OTHER_NAME, "recipient": "other-cert"},
    )
    ctx = testing.Context(MicroCloudDPUCharm, juju_version=juju_version)
    with (
        patch.object(microovn, "access", side_effect=[access, access, rotated]),
        patch.object(
            ovn_peer_secrets, "seal", side_effect=["first-envelope", "rotated-envelope"]
        ) as seal,
    ):
        output = ctx.run(ctx.on.update_status(), state(relation, leader=False))
        (secret,) = output.secrets
        first_id = secret.id
        assert secret.latest_content == {"sealed": "first-envelope"}
        output = replace(output, secrets=[replace(secret, remote_grants={})])
        output = ctx.run(ctx.on.update_status(), output)
        (secret,) = output.secrets
        assert secret.remote_grants == {relation.id: {OTHER}}
        output = ctx.run(ctx.on.update_status(), output)

    (secret,) = output.secrets
    assert secret.id == first_id
    assert secret.latest_content == {"sealed": "rotated-envelope"}
    assert secret.remote_grants == {relation.id: {OTHER}}
    assert [call.args[0] for call in seal.call_args_list] == ["other-cert", "other-cert"]
    assert seal.call_count == 2


def test_rejects_pre_initialized_cluster_on_non_bootstrap_unit(ovn):
    _, members, _, _, _, _ = ovn
    members.side_effect = None
    members.return_value = {LOCAL_NAME: f"[{LOCAL_ADDRESS}]:6686"}
    relation = peer(app={"bootstrap": OTHER})
    ctx = testing.Context(MicroCloudDPUCharm)

    output = ctx.run(ctx.on.update_status(), state(relation, leader=False))

    assert output.unit_status == testing.BlockedStatus("MicroOVN is already initialized")
    assert "member" not in output.get_relation(relation.id).local_unit_data


def test_rejects_foreign_cluster_with_mismatched_cluster_id(ovn):
    _, members, _, _, _, _ = ovn
    members.side_effect = None
    members.return_value = {LOCAL_NAME: f"[{LOCAL_ADDRESS}]:6686"}
    relation = peer(app={"bootstrapped": "true", "cluster-id": "expected-ca-digest"})
    ctx = testing.Context(MicroCloudDPUCharm)

    with patch.object(microovn, "cluster_id", return_value="foreign-ca-digest"):
        output = ctx.run(ctx.on.update_status(), state(relation, leader=False))

    assert output.unit_status == testing.BlockedStatus("MicroOVN belongs to a different cluster")
    assert "member" not in output.get_relation(relation.id).local_unit_data


def test_rejects_pre_initialized_cluster_under_different_member_name(ovn):
    _, members, _, init, _, _ = ovn
    members.side_effect = None
    members.return_value = {"other-node": "[fd00::99]:6686"}
    relation = peer(app={"bootstrap": OTHER, "bootstrapped": "true"})
    ctx = testing.Context(MicroCloudDPUCharm)

    output = ctx.run(ctx.on.update_status(), state(relation, leader=False))

    assert output.unit_status == testing.BlockedStatus("MicroOVN is already initialized")
    init.assert_not_called()


def test_ovn_db_quorum_loss_blocks_even_when_microovn_control_plane_is_up(ovn):
    _, members, _, _, _, _ = ovn
    members.side_effect = None
    members.return_value = {LOCAL_NAME: f"[{LOCAL_ADDRESS}]:6686"}
    relation = peer(
        local={"member": "true", "services": "central,chassis,switch"},
        app={"bootstrapped": "true", "cluster-id": "cluster-ca-digest"},
    )
    ctx = testing.Context(MicroCloudDPUCharm)

    with patch.object(microovn, "raft_healthy", side_effect=lambda db: db != "nb"):
        output = ctx.run(ctx.on.update_status(), state(relation))

    assert output.unit_status == testing.BlockedStatus(
        "OVN database access impaired (nb no quorum)"
    )


def test_microovn_control_plane_loss_waits_with_healthy_ovn_dbs(ovn):
    _, members, _, _, _, _ = ovn
    members.side_effect = microovn.MicroOVNError("dqlite no quorum")
    relation = peer(
        local={"member": "true", "services": "central,chassis,switch"},
        app={"bootstrapped": "true", "cluster-id": "cluster-ca-digest"},
    )
    ctx = testing.Context(MicroCloudDPUCharm)

    with patch.object(microovn, "raft_healthy", return_value=True):
        output = ctx.run(ctx.on.update_status(), state(relation))

    assert output.unit_status == testing.WaitingStatus(
        "cannot manage MicroOVN membership; OVN databases healthy"
    )


def test_microovn_control_plane_loss_blocks_when_ovn_dbs_also_lost_quorum(ovn):
    _, members, _, _, _, _ = ovn
    members.side_effect = microovn.MicroOVNError("dqlite no quorum")
    relation = peer(
        local={"member": "true", "services": "central,chassis,switch"},
        app={"bootstrapped": "true", "cluster-id": "cluster-ca-digest"},
    )
    ctx = testing.Context(MicroCloudDPUCharm)

    with patch.object(microovn, "raft_healthy", return_value=False):
        output = ctx.run(ctx.on.update_status(), state(relation))

    assert output.unit_status == testing.BlockedStatus(
        "OVN database access impaired (nb, sb no quorum)"
    )


def test_preinitialized_microovn_does_not_publish_ready_for_bootstrap(ovn):
    _, members, _, _, _, _ = ovn
    members.side_effect = None
    members.return_value = {LOCAL_NAME: f"[{LOCAL_ADDRESS}]:6686"}
    relation = peer(local={"ready": "true"})
    ctx = testing.Context(MicroCloudDPUCharm)

    output = ctx.run(ctx.on.update_status(), state(relation, leader=False))

    assert output.unit_status == testing.BlockedStatus("MicroOVN is already initialized")
    assert "ready" not in output.get_relation(relation.id).local_unit_data


def test_leader_ignores_transient_model_error_reading_driver_access_secret(ovn):
    relation = peer(
        app={"bootstrapped": "true", "driver": OTHER, "driver-generation": "generation"},
        other={
            "name": OTHER_NAME,
            "address": OTHER_ADDRESS,
            "host": "node-2",
            "member": "true",
            "services": "central,chassis,switch",
            "access-secret": "secret:pending-grant",
            "access-recipient": LOCAL,
            "access-generation": "generation",
        },
    )
    ctx = testing.Context(MicroCloudDPUCharm)

    def get_secret(*, id=None, label=None):
        if id == "secret:pending-grant":
            raise ops.ModelError("permission denied")
        raise ops.SecretNotFoundError

    with (
        patch.object(ops.Model, "get_secret", side_effect=get_secret),
        patch("ovn_cluster.relation.publish_ovn") as publish,
    ):
        output = ctx.run(ctx.on.update_status(), state(relation))

    publish.assert_not_called()
    assert output.unit_status == testing.WaitingStatus("waiting for MicroOVN join token")


def test_former_driver_clears_join_request_after_new_driver_rotates(ovn):
    _, members, _, _, _, _ = ovn
    members.side_effect = None
    members.return_value = {
        LOCAL_NAME: f"[{LOCAL_ADDRESS}]:6686",
        OTHER_NAME: f"[{OTHER_ADDRESS}]:6686",
    }
    stale = testing.Secret(tracked_content={"sealed": "old"}, owner="unit")
    relation = peer(
        app={
            "bootstrapped": "true",
            "cluster-id": "cluster-ca-digest",
            "driver": OTHER,
            "driver-generation": "new-generation",
        },
        local={
            "member": "true",
            "services": "chassis,switch",
            "join": json.dumps({"unit": f"{APP}/2", "name": "node-3-dpu-0", "secret": stale.id}),
        },
        other={
            "name": OTHER_NAME,
            "address": OTHER_ADDRESS,
            "host": "node-2",
            "member": "true",
            "services": "central,chassis,switch",
            "token-generation": "new-generation",
        },
    )
    ctx = testing.Context(MicroCloudDPUCharm)

    output = ctx.run(ctx.on.update_status(), state(relation, leader=False, secrets=[stale]))

    assert "join" not in output.get_relation(relation.id).local_unit_data
    assert output.secrets == frozenset()
