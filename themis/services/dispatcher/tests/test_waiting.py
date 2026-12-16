"""The sweep's gauges, as the metric exporter receives them."""

from __future__ import annotations

import asyncio
import datetime
import threading
from typing import override

import pytest
from opentelemetry.sdk import metrics as sdk_metrics
from opentelemetry.sdk.metrics import export as metrics_export

from themis.services.dispatcher import waiting
from themis.telemetry import metrics as telemetry_metrics


class _Exporter(metrics_export.MetricExporter):
    """Keeps what it is given, and answers each export with the result it was built with."""

    def __init__(self, result: metrics_export.MetricExportResult) -> None:
        super().__init__()
        self._result = result
        self.exported: list[dict[str, int | float]] = []

    @override
    def export(
        self, metrics_data: metrics_export.MetricsData, timeout_millis: float = 10_000, **kwargs: object
    ) -> metrics_export.MetricExportResult:
        self.exported.append(
            {
                metric.name: point.value
                for resource_metrics in metrics_data.resource_metrics
                for scope_metrics in resource_metrics.scope_metrics
                for metric in scope_metrics.metrics
                for point in metric.data.data_points
                if isinstance(point, metrics_export.NumberDataPoint)
            }
        )
        return self._result

    @override
    def force_flush(self, timeout_millis: float = 10_000) -> bool:
        return True

    @override
    def shutdown(self, timeout_millis: float = 30_000, **kwargs: object) -> None:
        pass


def _gauges(exporter: _Exporter) -> waiting.TelemetryWaitingGauges:
    reader = telemetry_metrics.OneShotReader(exporter)
    provider = sdk_metrics.MeterProvider(metric_readers=[reader], shutdown_on_exit=False)
    return waiting.TelemetryWaitingGauges(provider.get_meter('test'), reader)


def test_a_measurement_is_exported_as_the_two_gauges_when_it_is_recorded() -> None:
    exporter = _Exporter(metrics_export.MetricExportResult.SUCCESS)

    asyncio.run(_gauges(exporter).record(waiting.Waiting(sessions=3, oldest_wait=datetime.timedelta(minutes=7))))

    assert exporter.exported == [{'themis_sessions_waiting': 3, 'themis_sessions_oldest_wait_seconds': 420.0}]


def test_each_record_exports_its_own_measurement() -> None:
    exporter = _Exporter(metrics_export.MetricExportResult.SUCCESS)

    async def record_twice() -> None:
        gauges = _gauges(exporter)
        await gauges.record(waiting.Waiting(sessions=3, oldest_wait=datetime.timedelta(minutes=7)))
        await gauges.record(waiting.Waiting(sessions=0, oldest_wait=datetime.timedelta(0)))

    asyncio.run(record_twice())

    assert exporter.exported == [
        {'themis_sessions_waiting': 3, 'themis_sessions_oldest_wait_seconds': 420.0},
        {'themis_sessions_waiting': 0, 'themis_sessions_oldest_wait_seconds': 0.0},
    ]


def test_a_measurement_the_exporter_does_not_accept_raises() -> None:
    exporter = _Exporter(metrics_export.MetricExportResult.FAILURE)

    with pytest.raises(waiting.NotExportedError, match='FAILURE'):
        asyncio.run(_gauges(exporter).record(waiting.Waiting(sessions=3, oldest_wait=datetime.timedelta(minutes=7))))


class _HeldReader(telemetry_metrics.OneShotReader):
    """A reader whose first flush waits, once it has begun, until the test lets it go on.

    Attributes:
        flushing: Set on the event loop once the first flush has begun.
        go_on: Set by the test to let the first flush collect and export.
    """

    def __init__(self, exporter: metrics_export.MetricExporter, loop: asyncio.AbstractEventLoop) -> None:
        super().__init__(exporter)
        self.flushing = asyncio.Event()
        self.go_on = threading.Event()
        self._loop = loop
        self._flushes = 0

    @override
    def flush(self, *, timeout: datetime.timedelta) -> None:
        self._flushes += 1
        if self._flushes == 1:
            self._loop.call_soon_threadsafe(self.flushing.set)
            self.go_on.wait()
        super().flush(timeout=timeout)


def test_a_record_made_while_another_is_exported_does_not_replace_its_measurement() -> None:
    exporter = _Exporter(metrics_export.MetricExportResult.SUCCESS)

    async def record_one_during_the_other() -> None:
        reader = _HeldReader(exporter, asyncio.get_running_loop())
        provider = sdk_metrics.MeterProvider(metric_readers=[reader], shutdown_on_exit=False)
        gauges = waiting.TelemetryWaitingGauges(provider.get_meter('test'), reader)
        async with asyncio.timeout(30), asyncio.TaskGroup() as group:
            group.create_task(gauges.record(waiting.Waiting(sessions=3, oldest_wait=datetime.timedelta(minutes=7))))
            await reader.flushing.wait()
            group.create_task(gauges.record(waiting.Waiting(sessions=1, oldest_wait=datetime.timedelta(minutes=2))))
            await asyncio.sleep(0)  # one turn of the loop, in which the second record runs as far as it can
            reader.go_on.set()

    asyncio.run(record_one_during_the_other())

    assert exporter.exported == [
        {'themis_sessions_waiting': 3, 'themis_sessions_oldest_wait_seconds': 420.0},
        {'themis_sessions_waiting': 1, 'themis_sessions_oldest_wait_seconds': 120.0},
    ]
