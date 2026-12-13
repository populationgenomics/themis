"""Server entrypoint: build the authorizer and the backend from the environment, and serve.

Every selector is required, with no silent default. `THEMIS_SPLICEAI2_MODEL_BACKEND` picks the backend:
`live`, the model over the reference FASTA file (see `live.py` for its two settings), with the
checkpoints read from `WEIGHTS_DIRECTORY`, where the image's build puts them; or `fixture`, a table
seeded from `THEMIS_SPLICEAI2_MODEL_FIXTURE` (see `fixture.py`), which needs neither torch nor a
checkpoint.

The service admits no session. Its authorizer verifies the caller as `interceptor.authorizer_resolving_through`
reads it from the environment (`THEMIS_AUTHORIZER_BACKEND`, `THEMIS_ID_TOKEN_AUDIENCE`,
`THEMIS_GCP_PROJECT`, and in fixture mode `THEMIS_SPLICEAI2_MODEL_FIXTURE_CALLERS`), and resolves no
session token, so the service holds no address of the auth service and a call that presents a token is
denied.

The server listens on `PORT`, the Cloud Run convention, before it has a backend: the platform's startup
probe has to be able to connect well before the model is loaded. Its `grpc.health.v1` health service says
NOT_SERVING until the backend is built. The live backend reads the reference's index, loads the
checkpoints, and reads one window of the reference and runs the model over it; only then does health say
SERVING, so an instance that cannot score never passes its startup probe, and it exits with the cause.
`SLOWEST_START_SECONDS` is how long a start may take until health says
SERVING, which is what a startup probe has to wait for. Each step of a start is one log line with the
time it took (`themis/telemetry/startup.py`), and each scored call one line with its two durations. On
SIGTERM the server stops, giving in-flight calls a short grace.

The server is built through `interceptor.gated_server` and no other way, so every rpc is behind the
auth interceptor (rpc-authorization.md).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import pathlib
from collections.abc import AsyncIterator, Awaitable, Callable

import grpc.aio
from grpc_health.v1 import health, health_pb2, health_pb2_grpc

from themis.clients.auth import interceptor as interceptor_mod
from themis.clients.auth import session as session_mod
from themis.rpc import auth_pb2, spliceai2_model_pb2_grpc
from themis.services.spliceai2_model import backend as backend_mod
from themis.services.spliceai2_model import fixture, live, reference
from themis.services.spliceai2_model import model as model_mod
from themis.services.spliceai2_model import servicer as servicer_mod
from themis.telemetry import serving, startup

_FIXTURE_CALLERS_VAR = 'THEMIS_SPLICEAI2_MODEL_FIXTURE_CALLERS'
_BACKEND_VAR = 'THEMIS_SPLICEAI2_MODEL_BACKEND'
# Where the image's build puts the checkpoint files (`model.CHECKPOINT_NAMES`).
WEIGHTS_DIRECTORY = pathlib.Path('/opt/spliceai2')

# The rest of a live start beside its two reads of the reference, the index and the first pass's window: the
# imports, an instance's first read of an image of several gigabytes, the checkpoints, and the first pass.
_START_BESIDE_THE_READS_SECONDS = 80
SLOWEST_START_SECONDS = 2 * reference.SLOWEST_READ_SECONDS + _START_BESIDE_THE_READS_SECONDS

type ModelLoader = Callable[[pathlib.Path, str], model_mod.SpliceSiteModel]


async def _no_session(session_token: str) -> auth_pb2.SessionContext:
    """Resolve no token: the service's one rpc admits callers that call as themselves."""
    del session_token
    raise session_mod.UnresolvedSessionError


def build_authorizer() -> interceptor_mod.Authorizer:
    return interceptor_mod.authorizer_resolving_through(_no_session, fixture_callers_var=_FIXTURE_CALLERS_VAR)


def _load_checkpoints(directory: pathlib.Path, device: str) -> model_mod.SpliceSiteModel:
    # Deferred: only this service's image installs torch, and the fixture backend starts without it.
    from themis.services.spliceai2_model import torch_model  # noqa: PLC0415

    return torch_model.load(directory, device)


async def build_backend(
    stack: contextlib.AsyncExitStack, clock: startup.StartupClock, *, load_model: ModelLoader = _load_checkpoints
) -> backend_mod.SpliceAi2ModelBackend:
    """The backend `THEMIS_SPLICEAI2_MODEL_BACKEND` names, ready to score, or `SystemExit`.

    Args:
        stack: Owns what the live backend holds open for as long as the server runs: the storage client
            and the thread the model runs on. It unwinds once the server has stopped, or on a startup
            failure.
        clock: Logs each step of building the live backend.
        load_model: Loads the checkpoints of a directory onto a device.
    """
    kind = os.environ.get(_BACKEND_VAR)
    if kind is None:
        raise SystemExit(f'{_BACKEND_VAR} is required (expected "live" or "fixture")')
    if kind == 'fixture':
        return fixture.backend_from_env()
    if kind != 'live':
        raise SystemExit(f'unsupported {_BACKEND_VAR} {kind!r} (expected "live" or "fixture")')
    settings = live.settings_from_env()
    genome = await asyncio.to_thread(live.open_genome, settings.reference_fasta, stack)
    clock.step('reference index read')
    try:
        site_model = await asyncio.to_thread(load_model, WEIGHTS_DIRECTORY, settings.device)
    except (OSError, RuntimeError) as e:
        raise SystemExit(f'the checkpoints of {WEIGHTS_DIRECTORY} cannot be loaded onto {settings.device}: {e}') from e
    clock.step('checkpoints loaded')
    backend = stack.enter_context(contextlib.closing(live.LiveBackend(genome, site_model)))
    try:
        await backend.first_pass()
    except (ValueError, backend_mod.ReferenceUnreadableError) as e:
        raise SystemExit(f'{live.REFERENCE_FASTA_VAR}: no window of the reference can be read: {e}') from e
    except backend_mod.ModelFaultError as e:
        raise SystemExit(f'the model cannot score a window of the reference on {settings.device}: {e}') from e
    clock.step('first pass of the model run')
    return backend


def build_server(authorizer: interceptor_mod.Authorizer, servicer: servicer_mod.Servicer) -> grpc.aio.Server:
    """The gated server over `servicer`."""
    server = interceptor_mod.gated_server(authorizer)
    spliceai2_model_pb2_grpc.add_SpliceAi2ModelServicer_to_server(servicer, server)
    return server


@contextlib.asynccontextmanager
async def _listening(
    clock: startup.StartupClock, *, load_model: ModelLoader = _load_checkpoints
) -> AsyncIterator[tuple[grpc.aio.Server, int, Callable[[], Awaitable[None]]]]:
    """The server, started on `PORT` before it has a backend; its port; and what makes it ready.

    Health says NOT_SERVING until the third item has been awaited to its end: it builds the backend,
    hands it to the servicer and sets health to SERVING, or raises `SystemExit` as `build_backend` does.
    The server is stopped on exit, before what the backend holds open is closed.
    """
    async with contextlib.AsyncExitStack() as stack:
        authorizer = build_authorizer()
        clock.step('authorizer built')
        # A future the start resolves, not a task: the servicer is registered before the server starts,
        # and the backend is built only after it.
        built: asyncio.Future[backend_mod.SpliceAi2ModelBackend] = asyncio.get_running_loop().create_future()
        server = build_server(authorizer, servicer_mod.Servicer(built))
        # grpc_health ships no py.typed; `health.aio` is a runtime re-export pyright can't see.
        health_servicer = health.aio.HealthServicer()  # pyright: ignore[reportAttributeAccessIssue]
        # Set before the start: a new health servicer says SERVING for the empty service name.
        await health_servicer.set('', health_pb2.HealthCheckResponse.NOT_SERVING)
        health_pb2_grpc.add_HealthServicer_to_server(health_servicer, server)
        port = server.add_insecure_port(f'[::]:{os.environ.get("PORT", "8080")}')  # TLS terminated by Cloud Run
        await server.start()
        clock.step('server started')

        async def become_ready() -> None:
            backend = await build_backend(stack, clock, load_model=load_model)
            clock.step('backend built')
            built.set_result(backend)
            await health_servicer.set('', health_pb2.HealthCheckResponse.SERVING)
            clock.step('health set to SERVING')

        try:
            yield server, port, become_ready
        finally:
            await server.stop(None)


async def _serve(clock: startup.StartupClock, *, load_model: ModelLoader = _load_checkpoints) -> None:
    async with _listening(clock, load_model=load_model) as (server, _port, become_ready):
        await become_ready()
        await serving.serve_until_stopped(server)


def main() -> None:
    logging.basicConfig(level=logging.WARNING)
    for timed in (startup, live):
        logging.getLogger(timed.__name__).setLevel(logging.INFO)
    asyncio.run(_serve(startup.StartupClock()))


if __name__ == '__main__':
    main()
