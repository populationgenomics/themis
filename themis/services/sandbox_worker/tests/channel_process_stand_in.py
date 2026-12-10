"""A stand-in for the file channel's process, for the tests of its supervisor.

Run by its path, as ``python <this file> <behaviour> <report> --control <path> --ready-fd <n>``: the first two
arguments are a test's, and the rest is what the supervisor gives the process it starts. The stand-in imports
nothing outside the standard library, so it runs in whatever environment it is given.

Each behaviour is one way a process can meet its supervisor. `SERVES` is the process as it should be: it reads the
file map's line, writes what it found itself started with to ``<report>``, says that it serves, and exits with
status 0 at the end of its standard input.

Whatever its behaviour, a stand-in lives for `LIVES_AT_MOST_S` seconds at the most: an alarm ends it then, with
a status that is neither an exit's nor a kill's. So a supervisor that fails to kill one finds it ended by another
signal than the kill's, and no stand-in outlives the suite.
"""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import signal
import sys
import time

SERVES = 'serves'
# Reads its input to the end and never says that it serves.
NEVER_SAYS = 'never-says'
# Exits with `EXIT_STATUS` at once.
EXITS_AT_ONCE = 'exits-at-once'
# Closes its readiness descriptor without the line, and then reads its input to the end.
ENDS_ITS_DESCRIPTOR = 'ends-its-descriptor'
# Writes another line than the one that says it serves, and then reads its input to the end.
SAYS_SOMETHING_ELSE = 'says-something-else'
# Says that it serves without having read anything, and reads nothing.
SAYS_SO_UNREAD = 'says-so-unread'
# Serves, and then exits with `EXIT_STATUS` while its input is open.
SERVES_THEN_EXITS = 'serves-then-exits'
# Serves, and neither the end of its input nor SIGTERM ends it.
IGNORES_THE_STOP = 'ignores-the-stop'

EXIT_STATUS = 7
# Longer than any wait a test gives a stand-in before it has it killed.
LIVES_AT_MOST_S = 30
_READY = b'ready\n'


def _open_descriptors() -> dict[str, list[int]]:
    """Each descriptor the process holds, with the device and the inode of what it is open on."""
    found = {}
    for descriptor in range(256):
        try:
            held = os.fstat(descriptor)
        except OSError:
            continue
        found[str(descriptor)] = [held.st_dev, held.st_ino]
    return found


def _serve(report: pathlib.Path, ready: int) -> None:
    """Read the file map's line, report what the process was started with, and say that it serves."""
    line = sys.stdin.buffer.readline()
    report.write_text(
        json.dumps(
            {
                'arguments': sys.argv[3:],
                'environment': dict(os.environ),
                'directory': os.getcwd(),
                'descriptors': _open_descriptors(),
                'ready': ready,
                'line_bytes': len(line),
                'line_sha256': hashlib.sha256(line).hexdigest(),
            }
        ),
        'utf-8',
    )
    os.write(ready, _READY)
    os.close(ready)


def main() -> None:
    signal.alarm(LIVES_AT_MOST_S)
    behaviour, report = sys.argv[1], pathlib.Path(sys.argv[2])
    ready = int(sys.argv[sys.argv.index('--ready-fd') + 1])
    if behaviour == EXITS_AT_ONCE:
        sys.exit(EXIT_STATUS)
    elif behaviour == NEVER_SAYS:
        sys.stdin.buffer.read()
    elif behaviour == ENDS_ITS_DESCRIPTOR:
        os.close(ready)
        sys.stdin.buffer.read()
    elif behaviour == SAYS_SOMETHING_ELSE:
        os.write(ready, b'unready\n')
        os.close(ready)
        sys.stdin.buffer.read()
    elif behaviour == SAYS_SO_UNREAD:
        os.write(ready, _READY)
        os.close(ready)
        signal.pause()
    elif behaviour == SERVES:
        _serve(report, ready)
        sys.stdin.buffer.read()
    elif behaviour == SERVES_THEN_EXITS:
        _serve(report, ready)
        sys.exit(EXIT_STATUS)
    elif behaviour == IGNORES_THE_STOP:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        _serve(report, ready)
        while True:
            time.sleep(3600)
    else:
        raise ValueError(f'no behaviour {behaviour!r}')


if __name__ == '__main__':
    main()
