# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Pytest options and fixtures for the integration tests.

The ``juju`` fixture, a temporary model per module, comes from pytest-jubilant.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.integration.helpers import LXD_BINARIES


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--charm",
        default="",
        help="Path to the microcloud-dpu charm, built with `charmcraft pack`.",
    )
    parser.addoption(
        "--microcloud-charm",
        default="",
        help="Path to a microcloud charm that provides the dpus endpoint.",
    )
    parser.addoption(
        "--agent-snap",
        default="",
        help="Path to an lxd-dpu-agent snap to attach. Without it, the charm installs its channel.",
    )
    parser.addoption(
        "--lxd-channel",
        default="latest/edge/eken",
        help="LXD snap channel for MicroCloud. It needs the cluster_constituents API.",
    )
    parser.addoption(
        "--lxd-binaries",
        default="",
        help=(
            "Directory with lxd and lxc built from LXD source. They replace the binaries"
            " of MicroCloud's LXD snap, for an LXD change that no channel has yet."
        ),
    )
    parser.addoption(
        "--base",
        default="ubuntu@26.04",
        help="Base of every machine in the model.",
    )
    parser.addoption(
        "--microovn-channel",
        default="latest/edge",
        help="Install MicroOVN from this channel for the OVN tests. It must support init preseed.",
    )
    parser.addoption(
        "--ovn-underlay-space",
        default="",
        help="Bind ovn-underlay to this Juju space. Otherwise use the model's default space.",
    )


def _charm(request: pytest.FixtureRequest, option: str) -> Path:
    path = request.config.getoption(option)
    assert path, f"{option} must be provided; build the charm with `charmcraft pack` first"
    assert Path(path).is_file(), f"{option} points at a missing file: {path}"
    # jubilant only treats a pathlib.Path as a local charm.
    return Path(path).absolute()


@pytest.fixture(scope="module")
def charm_path(request: pytest.FixtureRequest) -> Path:
    return _charm(request, "--charm")


@pytest.fixture(scope="module")
def microcloud_charm_path(request: pytest.FixtureRequest) -> Path:
    return _charm(request, "--microcloud-charm")


@pytest.fixture(scope="module")
def agent_snap(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Return the snap to attach, or an empty file, which the charm treats as none."""
    path = request.config.getoption("--agent-snap")
    if path:
        assert Path(path).is_file(), f"--agent-snap points at a missing file: {path}"
        return Path(path).absolute()

    empty = tmp_path_factory.mktemp("resource") / "lxd-dpu-agent.snap"
    empty.touch()
    return empty


@pytest.fixture(scope="module")
def lxd_channel(request: pytest.FixtureRequest) -> str:
    return request.config.getoption("--lxd-channel")


@pytest.fixture(scope="module")
def lxd_binaries(request: pytest.FixtureRequest) -> Path | None:
    """Return the directory of LXD binaries to swap in, or None to keep the channel's."""
    path = request.config.getoption("--lxd-binaries")
    if not path:
        return None
    for name in LXD_BINARIES:
        assert (Path(path) / name).is_file(), f"--lxd-binaries has no {name}: {path}"
    return Path(path).absolute()


@pytest.fixture(scope="module")
def base(request: pytest.FixtureRequest) -> str:
    return request.config.getoption("--base")


@pytest.fixture(scope="module")
def microovn_channel(request: pytest.FixtureRequest) -> str:
    return request.config.getoption("--microovn-channel")


@pytest.fixture(scope="module")
def ovn_underlay_space(request: pytest.FixtureRequest) -> str:
    return request.config.getoption("--ovn-underlay-space")
