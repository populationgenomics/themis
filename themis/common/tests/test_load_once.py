"""`load_once.LoadOnce`: one load for each item, however many callers arrive before it finishes."""

from __future__ import annotations

import asyncio
import threading

import pytest

from themis.common import load_once


def test_concurrent_first_uses_of_an_item_share_one_load() -> None:
    loads: list[str] = []
    let_finish = threading.Event()

    def load(key: str) -> str:
        loads.append(key)
        let_finish.wait(timeout=30)
        return f'loaded {key}'

    async def run() -> list[str]:
        items = load_once.LoadOnce(load)
        first = asyncio.ensure_future(items.get('chr1'))
        second = asyncio.ensure_future(items.get('chr1'))
        # Both callers are waiting before the load may finish.
        await asyncio.sleep(0)
        let_finish.set()
        return [await first, await second]

    assert asyncio.run(run()) == ['loaded chr1', 'loaded chr1']
    assert loads == ['chr1']


def test_a_later_use_gets_the_kept_item_and_another_key_is_loaded_on_its_own() -> None:
    loads: list[str] = []

    def load(key: str) -> str:
        loads.append(key)
        return f'loaded {key}'

    async def run() -> list[str]:
        items = load_once.LoadOnce(load)
        return [await items.get('chr1'), await items.get('chr1'), await items.get('chr2')]

    assert asyncio.run(run()) == ['loaded chr1', 'loaded chr1', 'loaded chr2']
    assert loads == ['chr1', 'chr2']


def test_a_load_that_fails_reaches_its_caller_and_the_next_use_loads_again() -> None:
    attempts: list[str] = []

    def load(key: str) -> str:
        attempts.append(key)
        if len(attempts) == 1:
            raise OSError('the bucket did not answer')
        return f'loaded {key} at attempt {len(attempts)}'

    async def run() -> str:
        items = load_once.LoadOnce(load)
        with pytest.raises(OSError, match='the bucket did not answer'):
            await items.get('chr1')
        return await items.get('chr1')

    assert asyncio.run(run()) == 'loaded chr1 at attempt 2'


def test_a_caller_that_is_cancelled_leaves_the_load_running_for_the_others() -> None:
    let_finish = threading.Event()

    def load(key: str) -> str:
        let_finish.wait(timeout=30)
        return f'loaded {key}'

    async def run() -> str:
        items = load_once.LoadOnce(load)
        first = asyncio.ensure_future(items.get('chr1'))
        second = asyncio.ensure_future(items.get('chr1'))
        await asyncio.sleep(0)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        let_finish.set()
        return await second

    assert asyncio.run(run()) == 'loaded chr1'


def test_a_load_that_fails_reaches_every_caller_that_waited_for_it() -> None:
    attempts: list[str] = []
    let_finish = threading.Event()

    def load(key: str) -> str:
        attempts.append(key)
        let_finish.wait(timeout=30)
        raise OSError('the bucket did not answer')

    async def run() -> tuple[str | BaseException, str | BaseException]:
        items = load_once.LoadOnce(load)
        first = asyncio.ensure_future(items.get('chr1'))
        second = asyncio.ensure_future(items.get('chr1'))
        # Both callers are waiting before the load may fail.
        await asyncio.sleep(0)
        let_finish.set()
        return await asyncio.gather(first, second, return_exceptions=True)

    first, second = asyncio.run(run())
    assert isinstance(first, OSError)
    assert second is first
    assert attempts == ['chr1']
