"""What the counter of failures that an execution outlived has counted, for the worker's tests."""

from __future__ import annotations

from opentelemetry.sdk import metrics as sdk_metrics
from opentelemetry.sdk.metrics import export as metrics_export

from themis.services.sandbox_worker import survived_failures
from themis.telemetry import operational_names
from themis.testing import in_memory_metrics


def by_kind(reader: metrics_export.InMemoryMetricReader) -> dict[str, int | float]:
    """How many failures of each kind were counted on a meter that `reader` reads. A kind without one is absent."""
    series = in_memory_metrics.collected(reader).get(operational_names.SANDBOX_SURVIVED_FAILURES, {})
    return {dict(labels)[operational_names.KIND_LABEL]: count for labels, count in series.items()}


class Counted:
    """A counter of survived failures on a meter of its own, and what it has counted.

    Attributes:
        failures: The counter, for the object under test.
    """

    def __init__(self) -> None:
        self._reader = metrics_export.InMemoryMetricReader()
        provider = sdk_metrics.MeterProvider(metric_readers=[self._reader], shutdown_on_exit=False)
        self.failures = survived_failures.SurvivedFailures(provider.get_meter('test'))

    def by_kind(self) -> dict[str, int | float]:
        """How many failures of each kind were counted. A kind without one is absent."""
        return by_kind(self._reader)
