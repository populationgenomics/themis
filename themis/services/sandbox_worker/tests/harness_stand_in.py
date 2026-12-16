"""A stand-in for the harness, which the tests launch in the harness's own sandbox.

The program runs by path under ``python -I`` inside the sandbox, on the test's interpreter, so it imports the
standard library and `grpc` and nothing of this repository. It has no generated stubs: a request and a reply cross
its hatch as the bytes of a serialized message.

It reads what a harness is told from its environment, as the table in `harness_launch` states it: the socket of
its hatch in ``POSTERN_HATCH`` and the base URL of the model exit in ``THEMIS_MODEL_EXIT_URL``. The command line
is an action and the action's arguments as one JSON object. The program does what the action names and prints
what it observed as one line of JSON:

``call {"request": HEX, "methods": [METHOD, ...]}``
    Calls each method on the hatch with the request whose serialized bytes ``HEX`` gives, and reads each reply to
    its end. Prints, for each method, the status code's name, the status's details and the number of messages.
``post {"target": TARGET, "headers": {NAME: VALUE, ...}, "body": TEXT}``
    Posts the body to the model exit. Prints the answer's status and its body.
``look {"connect": [[HOST, PORT], ...], "resolve": [NAME, ...]}``
    Tries a TCP connection to each address and a lookup of each name. Prints which succeeded and the error of each
    that failed, the working directory and the files in it, the names in the environment that begin with
    ``POSTERN_``, every name in the environment, and the sockets under ``/run/postern``.
``connect {"path": PATH}``
    Connects to the Unix socket at the path, and prints that it did.
``exit {"status": STATUS}``
    Exits with the status and prints nothing.
"""

from __future__ import annotations

import http.client
import json
import os
import pathlib
import socket
import sys
import urllib.parse
from collections.abc import Sequence

import grpc

_HATCH_ENV = 'POSTERN_HATCH'
_MODEL_EXIT_URL_ENV = 'THEMIS_MODEL_EXIT_URL'
_HATCH_VARIABLES = 'POSTERN_'
_HATCH_SOCKETS = pathlib.Path('/run/postern')
# How long a connection attempt or an answer of the model exit may take.
_WITHIN_S = 20.0


def _call(request: bytes, methods: Sequence[str]) -> dict[str, object]:
    calls: dict[str, object] = {}
    with grpc.insecure_channel(f'unix:{os.environ[_HATCH_ENV]}') as channel:
        for method in methods:
            messages = 0
            code, details = grpc.StatusCode.OK.name, ''
            try:
                # As a stream of replies, which reads the one reply of a unary rpc as well.
                for _ in channel.unary_stream(method)(request):
                    messages += 1
            except grpc.RpcError as error:
                if not isinstance(error, grpc.Call):
                    raise
                code, details = error.code().name, error.details() or ''
            calls[method] = {'code': code, 'details': details, 'messages': messages}
    return {'calls': calls}


def _post(target: str, headers: dict[str, str], body: str) -> dict[str, object]:
    address = urllib.parse.urlsplit(os.environ[_MODEL_EXIT_URL_ENV])
    if address.hostname is None or address.port is None:
        raise ValueError(f'{_MODEL_EXIT_URL_ENV} states no host and port')
    connection = http.client.HTTPConnection(address.hostname, address.port, timeout=_WITHIN_S)
    try:
        connection.request('POST', target, body=body.encode('utf-8'), headers=headers)
        response = connection.getresponse()
        return {'status': response.status, 'body': response.read().decode('utf-8')}
    finally:
        connection.close()


def _look(connect: Sequence[tuple[str, int]], resolve: Sequence[str]) -> dict[str, object]:
    connected: dict[str, bool] = {}
    resolved: dict[str, bool] = {}
    errors: dict[str, str] = {}
    for host, port in connect:
        address = f'{host}:{port}'
        try:
            socket.create_connection((host, port), timeout=_WITHIN_S).close()
        except OSError as error:
            errors[address] = f'{type(error).__name__}: {error}'
        connected[address] = address not in errors
    for name in resolve:
        try:
            socket.getaddrinfo(name, None)
        except OSError as error:
            errors[name] = f'{type(error).__name__}: {error}'
        resolved[name] = name not in errors
    return {
        'connected': connected,
        'resolved': resolved,
        'errors': errors,
        'working_directory': os.getcwd(),
        'files': sorted(os.listdir()),
        'hatch_variables': sorted(name for name in os.environ if name.startswith(_HATCH_VARIABLES)),
        'environment': sorted(os.environ),
        'sockets': sorted(entry.name for entry in _HATCH_SOCKETS.iterdir() if entry.is_socket()),
    }


def _connect(path: str) -> dict[str, object]:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
        peer.connect(path)
    return {'connected': True}


def main(argv: Sequence[str]) -> None:
    """Do what `argv`, an action and its arguments as JSON, names, and print what was observed.

    Raises:
        SystemExit: The action is ``exit``, or is none of the five.
    """
    action, arguments = argv[0], json.loads(argv[1])
    match action:
        case 'call':
            told = _call(bytes.fromhex(arguments['request']), arguments['methods'])
        case 'post':
            told = _post(arguments['target'], arguments['headers'], arguments['body'])
        case 'look':
            told = _look([(host, port) for host, port in arguments['connect']], arguments['resolve'])
        case 'connect':
            told = _connect(arguments['path'])
        case 'exit':
            raise SystemExit(arguments['status'])
        case _:
            raise SystemExit(f'no action {action!r}')
    print(json.dumps(told), flush=True)


if __name__ == '__main__':
    main(sys.argv[1:])
