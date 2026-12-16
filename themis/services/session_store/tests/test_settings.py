"""The checks on the durations and bounds the service runs with."""

from __future__ import annotations

import dataclasses
import datetime

import pytest

from themis.services.session_store import settings


@pytest.mark.parametrize('minutes', [5, 10], ids=['the-sweep-interval', 'twice-the-sweep-interval'])
def test_a_start_allowance_that_is_a_multiple_of_the_sweep_interval_is_refused(minutes: int) -> None:
    # A sweep would arrive at the moment the allowance ends, and its answer would depend on which came first.
    with pytest.raises(ValueError, match='multiple of the sweep interval'):
        dataclasses.replace(
            settings.SERVICE,
            sweep_interval=datetime.timedelta(minutes=5),
            start_allowance=datetime.timedelta(minutes=minutes),
        )


def test_a_bound_that_is_not_positive_is_refused() -> None:
    with pytest.raises(ValueError, match='start_limit'):
        dataclasses.replace(settings.SERVICE, start_limit=0)
