"""What has to hold before each launch that serves the agent, in an execution whose guest can read dataset files.

See sandbox-worker.md §"The session is resolved again before each launch". The session's file map is fixed when an
execution starts, so the worker asks the auth service again before every launch that serves the agent, and a
session that no longer resolves gets none. Only a launched guest can ask the file channel for anything, and a launch
ends with its tool call. `GatedGuest` puts the check in front of every launch of the sandbox it wraps.

The gate is for the launches that serve the agent. An execution whose file map holds the reference data alone has
no gate, and the worker's own git launches without the file channel's port and so without the gate: in both cases
the guest can read nothing that the check would protect, since no session's access decides who reads reference
data.
"""

from __future__ import annotations

import logging
from typing import Protocol

import grpc
import postern

from themis.clients.auth import session as session_mod
from themis.services.sandbox_worker import session_scope, tool_tracing

_logger = logging.getLogger(__name__)

# What one check may wait for the auth service: what the SDK's per-tool deadline (150 s) leaves beside the longest
# launch (`tool.SHELL_TIMEOUT_S`), less a margin. An auth service that scaled to zero since the last call can take
# longer than this to start. The call that meets it fails as an outage, and a later one finds it started.
RESOLVE_TIMEOUT_S = 25.0


class NoLaunchError(RuntimeError):
    """A guest was not launched. The message reaches the agent as the tool call's result."""


class SessionNoLongerResolvesError(NoLaunchError):
    """The auth service refuses the session token: a decision, such as the Project leaving the ACL."""


class SessionRecordMalformedError(NoLaunchError):
    """The auth service cannot read the session's stored record, and will not until the record is corrected."""


class SessionCheckUnavailableError(NoLaunchError):
    """The auth service could not be asked: an outage, or the platform's refusal of the worker's own call."""


class Sandbox(Protocol):
    """The entry point of `postern.Sandbox` that the tools launch a guest through."""

    def run(self, argv: list[str], *, timeout: float = 60, max_output: int | None = None) -> postern.ProcResult: ...


class LaunchGate:
    """The check in front of every launch that serves the agent in one execution."""

    def __init__(self, resolver: session_scope.SessionResolver) -> None:
        """Gate the launches of one execution.

        Args:
            resolver: Resolves the worker's session.
        """
        self._resolver = resolver

    def check(self) -> None:
        """Pass, or say why no guest may be launched now. The check is a span in the trace of the call it is for.

        Raises:
            SessionNoLongerResolvesError: The auth service refuses the session token.
            SessionRecordMalformedError: The auth service cannot read the session's stored record.
            SessionCheckUnavailableError: The auth service could not be asked, or failed.
        """
        with tool_tracing.step('sandbox.launch_gate'):
            self._check()

    def _check(self) -> None:
        try:
            self._resolver.resolve(timeout=RESOLVE_TIMEOUT_S, wait_for_ready=False)
        except session_mod.UnresolvedSessionError as error:
            _logger.error('no launch: the auth service refuses the session token')
            raise SessionNoLongerResolvesError(
                "the Analysis's session no longer resolves, so no command runs and its Project's files are no "
                'longer readable'
            ) from error
        except session_scope.MalformedSessionRecordError as error:
            _logger.error("no launch: the auth service cannot read the session's stored record")
            raise SessionRecordMalformedError(
                "the platform cannot read the stored record of the Analysis's session, so no command runs; "
                'this is a fault in the record and not of the command, and running the command again does not help'
            ) from error
        except grpc.RpcError as error:
            _logger.exception('no launch: the auth service could not be asked whether the session resolves')
            raise SessionCheckUnavailableError(
                'the platform could not confirm that the session still resolves, so no command ran; this is an '
                'outage of the platform and not a fault of the command'
            ) from error


class GatedGuest:
    """A sandbox whose every launch passes `gate` first."""

    def __init__(self, sandbox: Sandbox, gate: LaunchGate) -> None:
        self._sandbox = sandbox
        self._gate = gate

    def run(self, argv: list[str], *, timeout: float = 60, max_output: int | None = None) -> postern.ProcResult:
        """Run `argv` in a fresh guest, as `postern.Sandbox.run` does.

        Raises:
            NoLaunchError: The gate did not pass and nothing was launched.
        """
        self._gate.check()
        return self._sandbox.run(argv, timeout=timeout, max_output=max_output)
