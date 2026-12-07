# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import ipaddress
import subprocess
from unittest.mock import patch

import pytest

import firewall


def _recorder(rc=0, stderr=""):
    calls = []

    def run(cmd, **kwargs):
        calls.append((cmd, kwargs.get("input")))
        return subprocess.CompletedProcess(cmd, rc, "", stderr)

    return calls, run


def test_ruleset_accepts_only_the_host_on_the_agent_port():
    rules = firewall.ruleset(8443, ipaddress.ip_address("fd2b:5d1a:7c93::10"))

    assert "tcp dport 8443 ip6 saddr fd2b:5d1a:7c93::10 accept" in rules
    assert "tcp dport 8443 drop" in rules
    assert "policy accept;" in rules


def test_ruleset_uses_ip_for_an_ipv4_host():
    rules = firewall.ruleset(9443, ipaddress.ip_address("10.0.0.10"))

    assert "tcp dport 9443 ip saddr 10.0.0.10 accept" in rules


def test_apply_replaces_the_table_in_one_transaction():
    calls, run = _recorder()

    with patch("subprocess.run", side_effect=run):
        firewall.apply(8443, ipaddress.ip_address("10.0.0.10"))

    [(cmd, script)] = calls
    assert cmd == ["nft", "-f", "-"]
    assert script.startswith("table inet lxd-dpu-agent\ndelete table inet lxd-dpu-agent\n")


def test_apply_installs_nftables_when_missing(nft):
    nft.return_value = False
    calls, run = _recorder()

    with patch("subprocess.run", side_effect=run):
        firewall.apply(8443, ipaddress.ip_address("10.0.0.10"))

    assert calls[0][0] == ["apt-get", "install", "-y", "--no-install-recommends", "nftables"]


def test_apply_reports_an_nft_error():
    _, run = _recorder(rc=1, stderr="Error: syntax error")

    with patch("subprocess.run", side_effect=run), pytest.raises(firewall.FirewallError):
        firewall.apply(8443, ipaddress.ip_address("10.0.0.10"))


def test_remove_ignores_a_missing_table():
    _, run = _recorder(rc=1, stderr="Error: No such file or directory; did you mean table")

    with patch("subprocess.run", side_effect=run):
        firewall.remove()


def test_remove_skips_without_nftables(nft):
    nft.return_value = False

    with patch("subprocess.run") as run:
        firewall.remove()

    run.assert_not_called()
