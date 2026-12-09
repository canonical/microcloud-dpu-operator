# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Pairing the lxd-dpu-agent with its host, and running its service."""

import logging
import subprocess
from pathlib import Path

from snap import SNAP_NAME

logger = logging.getLogger(__name__)

# The agent's default --state-dir. The charm never sets the state-dir option.
STATE_FILE = Path(f"/var/snap/{SNAP_NAME}/common/state.yaml")


class AgentError(Exception):
    """Raised when an agent command fails."""


class JoinRetryError(AgentError):
    """Raised when a join fails for a reason that clears without an operator."""


# Join errors a later join gets past: the host did not answer, or the token expired
# and the host issues a new one.
_RETRYABLE = (
    "Failed connecting to LXD",
    "Failed sending join request",
    "Failed reading join response",
    "Join token has expired",
)

# Join errors that need an operator, even next to a retryable one: the host refused,
# or an address answered with a certificate the token does not name.
_REFUSED = ("LXD rejected the join", "does not match the join token")


def _retryable(stderr: str) -> bool:
    return any(m in stderr for m in _RETRYABLE) and not any(m in stderr for m in _REFUSED)


def _error(
    result: subprocess.CompletedProcess, what: str = "", kind: type[AgentError] = AgentError
) -> AgentError:
    # The command may hold the join token, so the error carries only the last stderr line.
    lines = result.stderr.strip().splitlines()
    message = lines[-1].removeprefix("Error: ") if lines else f"exit status {result.returncode}"
    return kind(f"{what}: {message}" if what else message)


def _run(cmd: list[str], what: str = "") -> None:
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise _error(result, what)


def paired() -> bool:
    """Return whether a join has succeeded and the agent holds its association."""
    return STATE_FILE.exists()


def join(token: str) -> None:
    """Pair the agent with the host that issued the token.

    The service must not run meanwhile: join serves on the same address while LXD
    checks the agent. Raises JoinRetryError when a later join can succeed unaided.
    """
    _run(["snap", "stop", SNAP_NAME], "cannot stop the agent")
    logger.info("Joining the host")
    result = subprocess.run(
        ["snap", "run", SNAP_NAME, "join", token], capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        raise _error(result, kind=JoinRetryError if _retryable(result.stderr) else AgentError)


def active() -> bool:
    """Return whether the agent service is enabled and running."""
    result = subprocess.run(
        ["snap", "services", SNAP_NAME], capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        return False

    # Service  Startup  Current  Notes
    for line in result.stdout.splitlines()[1:]:
        fields = line.split()
        if fields[:1] == [f"{SNAP_NAME}.{SNAP_NAME}"]:
            return fields[1:3] == ["enabled", "active"]

    return False


def start() -> None:
    """Enable and start the agent service."""
    if not active():
        logger.info("Starting the agent")
        _run(["snap", "start", "--enable", SNAP_NAME], "cannot start the agent")


def restart() -> None:
    """Restart the running agent, so it sees newly connected interfaces."""
    logger.info("Restarting the agent")
    _run(["snap", "restart", SNAP_NAME], "cannot restart the agent")


def unpair() -> None:
    """Stop and disable the service and forget the host, so a later relation joins again.

    The key pair stays: LXD pins the agent certificate only at join.
    """
    logger.info("Unpairing the agent")
    _run(["snap", "stop", "--disable", SNAP_NAME], "cannot stop the agent")
    STATE_FILE.unlink(missing_ok=True)
