"""The meter pipeline Themis workloads emit through: OTLP over gRPC to Google Cloud's Telemetry API.

A point lands in Cloud Monitoring as a `prometheus.googleapis.com/<name>/<kind>` series on a
`prometheus_target` resource whose labels the API derives from the OpenTelemetry resource — `location`
from `cloud.region` (or `location`), `instance` from `service.instance.id` (or `faas.instance`), `job`
from `service.name` (or `faas.name`) — and whose project is `gcp.project_id`. A point without a
location or an instance is dropped server-side, so `workload_resource` refuses to build a resource
lacking either. A Cloud Run service gets region, instance and name from the GCP resource detector
(the metadata server plus `K_SERVICE`); a Cloud Run Job sets none of the markers the detector reads,
so a Job passes them explicitly. Application Default Credentials authenticate the channel, and the
API bills quota to their project.
"""

from __future__ import annotations

import datetime
from collections.abc import Iterable, Mapping
from typing import override

import google.auth.credentials
from opentelemetry import metrics as api_metrics
from opentelemetry.exporter.otlp.proto.grpc import metric_exporter as otlp_grpc
from opentelemetry.sdk import metrics as sdk_metrics
from opentelemetry.sdk import resources
from opentelemetry.sdk.metrics import export as metrics_export

from themis.telemetry import names, telemetry_api

# Resource attribute keys: OpenTelemetry's semantic conventions.
CLOUD_REGION = 'cloud.region'
CLOUD_AVAILABILITY_ZONE = 'cloud.availability_zone'
SERVICE_NAME = 'service.name'
SERVICE_INSTANCE_ID = 'service.instance.id'
FAAS_NAME = 'faas.name'
FAAS_INSTANCE = 'faas.instance'
K8S_POD_NAME = 'k8s.pod.name'
HOST_ID = 'host.id'

# The API's fallback chains for the two labels it drops a point without, in its order.
_LOCATION_ATTRIBUTES = ('location', CLOUD_AVAILABILITY_ZONE, CLOUD_REGION)
_INSTANCE_ATTRIBUTES = ('instance', SERVICE_INSTANCE_ID, FAAS_INSTANCE, K8S_POD_NAME, HOST_ID)

# A long-running service's export cadence, and how long one export may take.
_SERVICE_EXPORT_INTERVAL = datetime.timedelta(seconds=60)
_SERVICE_EXPORT_TIMEOUT = datetime.timedelta(seconds=30)


class ResourceError(ValueError):
    """The resource lacks an attribute the Telemetry API drops every point without."""


class ExportError(RuntimeError):
    """The Telemetry API did not accept an export."""


def workload_resource(
    *,
    project: str,
    service_name: str,
    attributes: Mapping[str, str] | None = None,
    detectors: Iterable[resources.ResourceDetector] = (),
) -> resources.Resource:
    """The resource a workload's series belong to: detected attributes, overridden by explicit ones.

    Args:
        project: The GCP project the points are written to.
        service_name: The workload's name — the series' `job` label.
        attributes: Explicit attributes, taking precedence over what `detectors` find. A Cloud Run Job
            passes its region and its `service.instance.id` here. A job that runs one execution at a time
            passes a stable id, so each run continues one series. A job whose executions run side by side
            passes the execution's id, so no two processes write one series.
        detectors: Resource detectors to run, `telemetry_api.google_cloud_detectors()` on a Cloud Run service.

    Raises:
        ResourceError: Nothing in the result yields a location or an instance.
    """
    detected = resources.Resource.get_empty()
    for detector in detectors:
        detected = detected.merge(detector.detect())
    explicit = {
        telemetry_api.GCP_PROJECT_ID: project,
        SERVICE_NAME: service_name,
        **(attributes or {}),
    }
    # Not `Resource.create`: its default detectors add a random per-process `service.instance.id`,
    # which would satisfy the instance check below for any workload.
    resource = detected.merge(resources.Resource(explicit))
    for label, candidates in (('location', _LOCATION_ATTRIBUTES), ('instance', _INSTANCE_ATTRIBUTES)):
        if not any(resource.attributes.get(candidate) for candidate in candidates):
            raise ResourceError(
                f'precondition failed: no resource attribute yields the {label} label; the Telemetry API '
                f'drops every point without one (any of {", ".join(candidates)})'
            )
    return resource


def telemetry_api_exporter(
    credentials: google.auth.credentials.Credentials, *, timeout: datetime.timedelta
) -> otlp_grpc.OTLPMetricExporter:
    """An OTLP/gRPC exporter to the Telemetry API, `credentials` attached to every call.

    Args:
        credentials: Google credentials, normally `telemetry_api.application_default_credentials()`.
        timeout: How long one export may take, retries of transient failures included.
    """
    return otlp_grpc.OTLPMetricExporter(
        endpoint=telemetry_api.ENDPOINT,
        credentials=telemetry_api.channel_credentials(credentials),
        timeout=timeout.total_seconds(),
    )


def service_meter_provider(
    service_name: str, *, detectors: Iterable[resources.ResourceDetector] | None = None
) -> sdk_metrics.MeterProvider:
    """A long-running service's meter provider: the Telemetry API exporter on a periodic reader, placed by detection.

    It exports every minute off the request path, so a failed export is logged by the SDK and never fails a request.
    The caller owns it, and shuts it down as the process stops, which exports what the last interval recorded.

    Args:
        service_name: The service's name — the series' `job` label.
        detectors: Resource detectors to run; `telemetry_api.google_cloud_detectors()`, the Cloud Run service's, when
            omitted. On Cloud Run they read the region and instance off the metadata server and the name off
            `K_SERVICE`.

    Raises:
        google.auth.exceptions.DefaultCredentialsError: No Application Default Credentials are configured.
        ValueError: The credentials name no project.
        ResourceError: The detectors place no location or instance, so every point would be dropped; a revision
            that cannot be placed fails its startup here instead.
    """
    credentials, project = telemetry_api.application_default_credentials()
    resource = workload_resource(
        project=project,
        service_name=service_name,
        detectors=telemetry_api.google_cloud_detectors() if detectors is None else detectors,
    )
    reader = metrics_export.PeriodicExportingMetricReader(
        telemetry_api_exporter(credentials, timeout=_SERVICE_EXPORT_TIMEOUT),
        export_interval_millis=_SERVICE_EXPORT_INTERVAL.total_seconds() * 1000,
        export_timeout_millis=_SERVICE_EXPORT_TIMEOUT.total_seconds() * 1000,
    )
    return sdk_metrics.MeterProvider(metric_readers=[reader], resource=resource)


def service_meter(provider: sdk_metrics.MeterProvider | None) -> api_metrics.Meter:
    """The meter a service records through: `provider`'s, or one that records nothing where there is no provider."""
    if provider is None:
        return api_metrics.NoOpMeter(names.METER_NAME)
    return provider.get_meter(names.METER_NAME)


class OneShotReader(metrics_export.MetricReader):
    """Exports on demand, for a process that sets its instruments once and exits.

    `flush` collects every instrument and exports once, raising when there is nothing to export or the
    API did not accept it, so the process exits non-zero rather than logging and exiting clean.
    Collection consumes a gauge's last value, so a second flush in one process raises "nothing to
    export". Shutdown exports nothing: a run that failed before its flush leaves no point behind.
    """

    def __init__(self, exporter: metrics_export.MetricExporter) -> None:
        # The exporter's preferences, as the SDK's own periodic reader takes them: the environment's
        # temporality preference reaches the exporter alone, and the two must not disagree.
        super().__init__(
            preferred_temporality=exporter._preferred_temporality,  # noqa: SLF001
            preferred_aggregation=exporter._preferred_aggregation,  # noqa: SLF001
        )
        self._exporter = exporter
        self._exported = False

    def flush(self, *, timeout: datetime.timedelta) -> None:
        """Collect every instrument once and export.

        `timeout` bounds the SDK's collection; the export itself is bounded by the exporter's own
        timeout, fixed at its construction.

        Raises:
            ExportError: No instrument recorded a value, so there was nothing to export, or the API
                did not accept the export.
        """
        self._exported = False
        self.collect(timeout_millis=timeout.total_seconds() * 1000)
        if not self._exported:
            raise ExportError('nothing to export: no instrument recorded a value')

    @override
    def _receive_metrics(
        self, metrics_data: metrics_export.MetricsData, timeout_millis: float = 10_000, **kwargs: object
    ) -> None:
        result = self._exporter.export(metrics_data, timeout_millis=timeout_millis)
        self._exported = True
        if result is not metrics_export.MetricExportResult.SUCCESS:
            raise ExportError(f'the Telemetry API did not accept the export: {result.name}')

    @override
    def shutdown(self, timeout_millis: float = 30_000, **kwargs: object) -> None:
        self._exporter.shutdown(timeout_millis=timeout_millis)
