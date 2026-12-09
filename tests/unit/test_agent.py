# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import subprocess
from unittest.mock import patch

import pytest

import agent

SERVICES = "Service  Startup  Current  Notes\nlxd-dpu-agent.lxd-dpu-agent  {}  {}  -\n"


def _services(startup, current):
    def run(cmd, **kwargs):
        if cmd[:2] == ["snap", "services"]:
            return subprocess.CompletedProcess(cmd, 0, SERVICES.format(startup, current), "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    return run


def _failed_join(stderr):
    def run(cmd, **kwargs):
        rc = 1 if cmd[:2] == ["snap", "run"] else 0
        return subprocess.CompletedProcess(cmd, rc, "", stderr if rc else "")

    return run


def test_paired_follows_the_state_file(state_file):
    assert not agent.paired()

    state_file.write_text("name: node-1-dpu-0\n")

    assert agent.paired()


def test_a_failed_join_reports_the_agent_error_but_not_the_token():
    token = "c2VjcmV0LXRva2Vu"
    stderr = "Error: Failed connecting to LXD at any join token address: timeout\n"

    with (
        patch("subprocess.run", side_effect=_failed_join(stderr)),
        pytest.raises(agent.AgentError) as exc,
    ):
        agent.join(token)

    assert str(exc.value) == "Failed connecting to LXD at any join token address: timeout"
    assert token not in str(exc.value)


@pytest.mark.parametrize(
    "stderr",
    [
        # dialHosts joins one failure per token address.
        "Error: Failed connecting to LXD at any join token address: "
        "10.0.0.10:8443: Failed connecting to LXD: dial tcp 10.0.0.10:8443: i/o timeout\n"
        "[fd2b::10]:8443: Failed connecting to LXD: dial tcp [fd2b::10]:8443: "
        "connect: connection refused\n",
        "Error: Failed reading join response: read tcp: i/o timeout\n",
        "Error: Join token has expired\n",
    ],
)
def test_a_join_that_can_succeed_later_is_retryable(stderr):
    with (
        patch("subprocess.run", side_effect=_failed_join(stderr)),
        pytest.raises(agent.JoinRetryError),
    ):
        agent.join("token")


@pytest.mark.parametrize(
    "stderr",
    [
        "Error: LXD rejected the join: Forbidden: Join token was not issued by this member\n",
        "Error: Failed connecting to LXD at any join token address: "
        "10.0.0.10:8443: Failed connecting to LXD: dial tcp 10.0.0.10:8443: i/o timeout\n"
        "10.0.1.10:8443: Failed connecting to LXD: "
        "LXD certificate fingerprint does not match the join token\n",
        "Error: Join token has no address in the subnet 10.0.0.0/24 of the listen address "
        '"10.0.0.5:8443"; token addresses: 10.0.1.10:8443\n',
    ],
)
def test_a_refused_join_is_not_retryable(stderr):
    with (
        patch("subprocess.run", side_effect=_failed_join(stderr)),
        pytest.raises(agent.AgentError) as exc,
    ):
        agent.join("token")

    assert not isinstance(exc.value, agent.JoinRetryError)


@pytest.mark.parametrize(
    ("startup", "current", "active"),
    [("enabled", "active", True), ("disabled", "inactive", False), ("disabled", "active", False)],
)
def test_active_needs_the_service_enabled_and_running(startup, current, active):
    with patch("subprocess.run", side_effect=_services(startup, current)):
        assert agent.active() is active


def test_start_leaves_a_running_agent_alone():
    with patch("subprocess.run", side_effect=_services("enabled", "active")) as run:
        agent.start()

    assert [c.args[0][:2] for c in run.call_args_list] == [["snap", "services"]]


def test_unpair_disables_the_service_and_forgets_the_host(state_file):
    state_file.write_text("name: node-1-dpu-0\n")
    key = state_file.with_name("agent.key")
    key.write_text("key")

    with patch("subprocess.run", side_effect=_services("enabled", "active")) as run:
        agent.unpair()

    assert run.call_args_list[0].args[0] == ["snap", "stop", "--disable", "lxd-dpu-agent"]
    assert not state_file.exists()
    assert key.exists()


def test_restart_restarts_the_service():
    with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, "", "")) as run:
        agent.restart()

    assert run.call_args.args[0] == ["snap", "restart", "lxd-dpu-agent"]
