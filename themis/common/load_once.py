"""Load each item of a keyed set at its first use, once, however many callers ask for it at the same moment."""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Callable, Hashable


class LoadOnce[K: Hashable, V]:
    """Loads each item at its first use, on a worker thread, and keeps it for every later use.

    Concurrent first uses of an item share one load, where a cache around the loading function would start one for
    each caller that arrives before the first has finished. A caller that is cancelled leaves the load running for
    the others. A load that fails is not kept: its callers get the error, and the next use loads again.

    Belongs to the event loop of its first use.
    """

    def __init__(self, load: Callable[[K], V]) -> None:
        """Hold the function that loads one item.

        Args:
            load: Loads the item of a key. Blocking: it runs on a worker thread.
        """
        self._load = load
        self._loads: dict[K, asyncio.Task[V]] = {}

    async def get(self, key: K) -> V:
        """The item of `key`, loaded now if this is its first use.

        Raises:
            Exception: Whatever the load raised.
        """
        load = self._loads.get(key)
        if load is None:
            load = asyncio.get_running_loop().create_task(asyncio.to_thread(self._load, key))
            self._loads[key] = load
            load.add_done_callback(functools.partial(self._forget_failed, key))
        return await asyncio.shield(load)

    def _forget_failed(self, key: K, load: asyncio.Task[V]) -> None:
        # Reading the exception also marks it retrieved, for a load whose every caller was cancelled.
        if (load.cancelled() or load.exception() is not None) and self._loads.get(key) is load:
            del self._loads[key]
