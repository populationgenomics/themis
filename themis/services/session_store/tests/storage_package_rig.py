"""The session store over Postgres, served to the tests of the storage package (`packages/session-storage`).

The package holds its `Storage` to Pi Durable's conformance suite and to its own cases over an in-memory fake of
this service. This module serves the same tests the service itself (`src/over-service.test.ts` in the package):
the servicer behind the auth interceptor, over the Cloud SQL backend on a throwaway Postgres that carries the
committed migrations, as `conftest.py` arranges it for the service's own tests.

A test asks for a session over HTTP at the address that `RIG_URL_VAR` names. The reply says where the service
listens and which headers a call has to carry: the worker's bearer and its claim, which in the deployment the
sandbox worker adds to each call that a harness makes. Three requests exist, each a POST with a JSON body:

- `/sessions` stores an Analysis, appends a kickoff for it and takes the writer lease. `storage_format` is the
  format that the lease is asked for. With `reply_bytes` the session is served by a service whose replies have
  that bound, in place of the deployment's.
- `/successors` moves the clock past the expiry of the lease of `session` and has another execution take it.
- `/analyses` stores an Analysis and nothing for it, so it has no session row.

Run it with the command that needs the service, which gets the address in its environment and whose exit status
becomes this module's. Without a command it prints the address and serves until SIGINT or SIGTERM::

    python -m themis.services.session_store.tests.storage_package_rig bun test src/over-service.test.ts
"""

from __future__ import annotations

import os

# Set before gRPC is first imported: this process starts the command while gRPC threads run, and with
# fork support on, gRPC logs the fork on stderr. At its default verbosity it also logs each connection
# that a client closes, which reads as a fault below the test runner's report.
os.environ.setdefault('GRPC_ENABLE_FORK_SUPPORT', '0')
os.environ.setdefault('GRPC_VERBOSITY', 'ERROR')

import base64
import contextlib
import dataclasses
import datetime
import functools
import http.server
import json
import signal
import subprocess
import sys
import threading
from collections.abc import Callable
from typing import override

import grpc

from themis.rpc import session_store_pb2, session_store_pb2_grpc
from themis.services.session_store import cloudsql
from themis.services.session_store import servicer as servicer_mod
from themis.services.session_store import settings as settings_mod
from themis.services.session_store.tests import conftest, harness
from themis.testing import docker_env
from themis.testing import postgres as postgres_db

RIG_URL_VAR = 'THEMIS_SESSION_STORE_RIG_URL'

type Json = dict[str, object]


class Rig:
    """Mints sessions on the served service, through its rpcs and one statement of the tables' owner.

    Attributes:
        sessions: How many sessions and Analyses were asked for.
    """

    def __init__(self, stack: contextlib.ExitStack, admin: conftest.Admin, store: cloudsql.CloudSqlStorage) -> None:
        """Serve over `store`; `stack` owns each server that a request starts."""
        self.sessions = 0
        self._stack = stack
        self._admin = admin
        self._store = store
        self._clock = harness.Clock()
        self._wake_ups = harness.RecordedWakeUps()
        # The Analysis each session token resolves to, and where the service with its session's bound listens.
        self._analyses: dict[str, str] = {}
        self._targets: dict[str, str] = {}
        self._served: dict[int, str] = {}
        self._executions = 0
        channel = stack.enter_context(grpc.insecure_channel(self._serve(settings_mod.SERVICE.reply_bytes)))
        self._stub = session_store_pb2_grpc.SessionStoreStub(channel)

    def new_session(self, request: Json) -> Json:
        """A session with its row, an unread kickoff and no record, and a lease that the reply's headers hold."""
        token = self._new_analysis(request)
        appended = session_store_pb2.AppendInboundRequest(request_id='web:kickoff', message=harness.kickoff())
        self._stub.AppendInbound(appended, metadata=harness.web(token))
        return self._writer(token, self._take(token, request))

    def successor(self, request: Json) -> Json:
        """The lease of `session` passes its expiry and another execution takes it."""
        token = _field(request, 'session', str)
        # One clock serves every session, so every lease expires here. An expired lease that nobody took still
        # admits its holder's writes, which leaves the other sessions as they were.
        self._clock.advance(settings_mod.SERVICE.lease_duration + datetime.timedelta(seconds=1))
        return self._writer(token, self._take(token, request))

    def new_analysis(self, request: Json) -> Json:
        """An Analysis without a session row; the reply's headers state no lease epoch."""
        return self._writer(self._new_analysis(request), None)

    def _serve(self, reply_bytes: int) -> str:
        if reply_bytes not in self._served:
            settings = dataclasses.replace(settings_mod.SERVICE, reply_bytes=reply_bytes)
            servicer = servicer_mod.Servicer(self._store, self._wake_ups, clock=self._clock, settings=settings)
            self._served[reply_bytes] = self._stack.enter_context(harness.serving_target(servicer, self._analyses))
        return self._served[reply_bytes]

    def _new_analysis(self, request: Json) -> str:
        self.sessions += 1
        token = f'token-{self.sessions}'
        reply_bytes = settings_mod.SERVICE.reply_bytes
        if 'reply_bytes' in request:
            reply_bytes = _field(request, 'reply_bytes', int)
        self._targets[token] = self._serve(reply_bytes)
        self._admin.store_analysis(f'ana-{self.sessions}', f'sesn-{self.sessions}')
        self._analyses[token] = f'ana-{self.sessions}'
        return token

    def _take(self, token: str, request: Json) -> int:
        self._executions += 1
        asked = session_store_pb2.TakeLeaseRequest(
            holder=f'execution-{self._executions}', storage_format=_field(request, 'storage_format', int)
        )
        response = self._stub.TakeLease(asked, metadata=harness.worker(token=token))
        if not response.HasField('granted'):
            raise RuntimeError(f'the lease on the session of {token} was not granted: {response}')
        return response.granted.epoch

    def _writer(self, token: str, epoch: int | None) -> Json:
        headers = {
            # gRPC carries the bytes of a `-bin` key as base64.
            key: base64.b64encode(value).decode('ascii') if isinstance(value, bytes) else value
            for key, value in harness.worker(epoch, token=token)
        }
        return {'address': f'http://{self._targets[token]}', 'session': token, 'headers': headers}


def _field[Value](request: Json, name: str, kind: type[Value]) -> Value:
    value = request.get(name)
    if not isinstance(value, kind):
        raise TypeError(f'the request needs `{name}` as {kind.__name__}, got {value!r}')
    return value


class _Handler(http.server.BaseHTTPRequestHandler):
    def __init__(self, routes: dict[str, Callable[[Json], Json]], *args: object) -> None:
        self._routes = routes
        super().__init__(*args)  # type: ignore[arg-type]

    def do_POST(self) -> None:  # the name `http.server` dispatches to
        answer = self._routes.get(self.path)
        if answer is None:
            self.send_error(404, f'no such request: {self.path}')
            return
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        reply = json.dumps(answer(body)).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    @override
    def log_request(self, code: int | str = '-', size: int | str = '-') -> None:
        del code, size  # a line per session would bury the test runner's report


def main(command: list[str]) -> int:
    """Serve the rig, and run `command` against it when one is given.

    Returns:
        The exit status of `command`, or 1 when it succeeded without asking for a session. 0 when no command
        was given and a signal stopped the rig.
    """
    os.environ.update(docker_env.env_additions(os.environ))
    # SIGTERM ends the rig as an interrupt does: the command is stopped, and the servers and the Postgres with it.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    with contextlib.ExitStack() as stack:
        postgres = stack.enter_context(conftest.migrated_postgres(postgres_db.build_image()))
        admin = stack.enter_context(conftest.administering(postgres))
        rig = Rig(stack, admin, stack.enter_context(conftest.cloudsql_storage_on(postgres)))
        routes = {'/sessions': rig.new_session, '/successors': rig.successor, '/analyses': rig.new_analysis}
        server = stack.enter_context(http.server.HTTPServer(('127.0.0.1', 0), functools.partial(_Handler, routes)))
        threading.Thread(target=server.serve_forever, name='storage-package-rig', daemon=True).start()
        stack.callback(server.shutdown)
        url = f'http://127.0.0.1:{server.server_port}'
        if not command:
            print(f'{RIG_URL_VAR}={url}', flush=True)
            with contextlib.suppress(KeyboardInterrupt):
                threading.Event().wait()
            return 0
        status = subprocess.run(command, env={**os.environ, RIG_URL_VAR: url}, check=False).returncode  # noqa: S603
        if status == 0 and rig.sessions == 0:
            print(f'`{command[0]}` asked the rig for no session: no test ran against the service', file=sys.stderr)
            return 1
        return status


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
