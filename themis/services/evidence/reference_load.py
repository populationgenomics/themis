"""A load of reference data that the first rpc to read it waits for, as the log and the caller see it.

The service scales to zero, so what it loads before it listens is waited for by the caller of every interface,
whichever one that caller wanted (docs/design/evidence-interfaces.md, "Reference data is checked at start and loaded
by the first call that needs it"). An adapter therefore checks at registration that its data is where it is pinned,
and holds the load in a `load_once.LoadOnce`, which runs it once on a worker thread for the first rpc that reads the
data. `reported` is what that `LoadOnce` is given to run.

What an rpc reads from the bucket while it answers, such as rows of a table too large to load or a record of an
opened store, fails in the same way as a load, and `reading` is the block such a read runs in.

Both name the data in the log, by what the caller of `reported` or `reading` gives: a file's name within its table,
a store's builds. A fault can be located from that line alone. Nothing of it reaches the rpc's caller.
"""

from __future__ import annotations

import contextlib
import logging
import time
from collections.abc import Callable, Iterator

from themis.services.evidence import errors

_LOG = logging.getLogger(__name__)


def reported[K, V](what: str, load: Callable[[K], V], *, named: Callable[[K], str]) -> Callable[[K], V]:
    """`load`, with its duration in the log and a failure of it raised as a fault of the service.

    Args:
        what: The data as a caller and the log read it, such as "the gene-disease reference tables". It reaches
            the caller of a failed load, so it names no bucket or path.
        load: Reads and builds the data of a key. Blocking.
        named: What the log calls the data of a key, such as a file's name within its table. It reaches the log
            alone, so it may name a bucket or a path.

    Returns:
        A blocking load that raises `errors.ReferenceDataUnavailableError` where `load` raised anything. The cause
        is logged, and chained.
    """

    def reported_load(key: K) -> V:
        name = named(key)
        started = time.monotonic()
        _LOG.info('loading %s: %s', what, name)
        try:
            loaded = load(key)
        except Exception as e:
            _LOG.exception('loading %s failed after %.3f s: %s', what, time.monotonic() - started, name)
            raise _fault('load', what) from e
        _LOG.info('loaded %s in %.3f s: %s', what, time.monotonic() - started, name)
        return loaded

    return reported_load


@contextlib.contextmanager
def reading(what: str, source: str) -> Iterator[None]:
    """A block that reads `what` from where it lies, with a failure of it raised as a fault of the service.

    For a block that takes nothing of a caller's request on trust: whatever it raises is read as a fault of the
    read, so a check of the request belongs before the block.

    Args:
        what: The data as a caller and the log read it, such as "rows of the SpliceAI2 score table". It reaches
            the caller of a failed read, so it names no bucket or path.
        source: What the log calls the part that is read, such as a file's name within its table and the row
            group. It reaches the log alone, so it may name a bucket or a path.

    Raises:
        errors.ReferenceDataUnavailableError: If the block raised anything. The cause is logged, and chained.
    """
    try:
        yield
    except Exception as e:
        _LOG.exception('reading %s failed: %s', what, source)
        raise _fault('read', what) from e


def _fault(verb: str, what: str) -> errors.ReferenceDataUnavailableError:
    return errors.ReferenceDataUnavailableError(
        f'the service could not {verb} {what}; nothing was looked up, and the next call tries again'
    )
