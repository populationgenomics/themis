"""Dispatcher entrypoint: the HTTP service that starts executions of the sandbox job.

It serves the two routes of `handler.py`, a wake-up from the session store's queue and the scheduler's
sweep, over the real backends: the session store at `THEMIS_SESSION_STORE_URL` (the URL is also the
audience of the ID token the dispatcher presents there), the Cloud KMS MAC key version
`THEMIS_SESSION_TOKEN_KEY_VERSION` that a session's token is derived with, and the Cloud Run Admin API
for the job `THEMIS_SANDBOX_JOB_NAME` in `THEMIS_SANDBOX_JOB_PROJECT` and `THEMIS_SANDBOX_JOB_REGION`. Each
is required, and a missing one ends the process before it serves. The image has no offline mode: the
doubles the tests wire in live beside the tests.

A sweep's measurement goes to Cloud Monitoring through the Telemetry API as one series per environment:
the sweep describes the deployment and not the instance that happened to run it, so the series' instance
is a fixed name. `PORT` is the Cloud Run convention; `/healthz` reports liveness.
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime
import logging
import os
import time
from collections.abc import AsyncIterator, Mapping

import aiohttp
import google.auth
from aiohttp import web
from opentelemetry.sdk import metrics as sdk_metrics

from themis.clients.auth import derive as derive_mod
from themis.services.dispatcher import handler as handler_mod
from themis.services.dispatcher import job_runner as job_runner_mod
from themis.services.dispatcher import session_store as session_store_mod
from themis.services.dispatcher import sweep as sweep_mod
from themis.services.dispatcher import waiting as waiting_mod
from themis.services.dispatcher import wake as wake_mod
from themis.telemetry import metrics as telemetry_metrics
from themis.telemetry import names, telemetry_api

# The Cloud Run service's name, the `job` label of the measurement's series.
SERVICE_NAME = 'themis-dispatcher'
# The `instance` label of the measurement's series, the same whichever instance ran the sweep.
_SERIES_INSTANCE = 'sweep'
_CLOUD_PLATFORM_SCOPE = 'https://www.googleapis.com/auth/cloud-platform'


@dataclasses.dataclass(frozen=True)
class Settings:
    """What the deploy tells the dispatcher."""

    session_store_url: str
    session_token_key_version: str
    job_project: str
    job_region: str
    job_name: str


def _require(environ: Mapping[str, str], name: str) -> str:
    value = environ.get(name)
    if not value:
        raise SystemExit(f'required environment variable {name} is unset or empty')
    return value


def settings_from(environ: Mapping[str, str]) -> Settings:
    """Read the settings from `environ`; a missing or empty one exits naming it."""
    return Settings(
        session_store_url=_require(environ, 'THEMIS_SESSION_STORE_URL'),
        session_token_key_version=_require(environ, 'THEMIS_SESSION_TOKEN_KEY_VERSION'),
        job_project=_require(environ, 'THEMIS_SANDBOX_JOB_PROJECT'),
        job_region=_require(environ, 'THEMIS_SANDBOX_JOB_REGION'),
        job_name=_require(environ, 'THEMIS_SANDBOX_JOB_NAME'),
    )


def _utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


def _meter_provider() -> tuple[sdk_metrics.MeterProvider, telemetry_metrics.OneShotReader]:
    credentials, project = telemetry_api.application_default_credentials()
    resource = telemetry_metrics.workload_resource(
        project=project,
        service_name=SERVICE_NAME,
        attributes={telemetry_metrics.SERVICE_INSTANCE_ID: _SERIES_INSTANCE},
        detectors=telemetry_api.google_cloud_detectors(),
    )
    reader = telemetry_metrics.OneShotReader(
        telemetry_metrics.telemetry_api_exporter(credentials, timeout=waiting_mod.EXPORT_TIMEOUT)
    )
    return sdk_metrics.MeterProvider(metric_readers=[reader], resource=resource, shutdown_on_exit=False), reader


@contextlib.asynccontextmanager
async def _dispatcher(settings: Settings) -> AsyncIterator[handler_mod.Dispatcher]:
    """The dispatcher over the real backends, which are closed when the block ends."""
    credentials, _ = google.auth.default(scopes=[_CLOUD_PLATFORM_SCOPE])
    provider, reader = _meter_provider()
    try:
        async with (
            aiohttp.ClientSession() as http,
            session_store_mod.channel(settings.session_store_url) as channel,
        ):
            yield handler_mod.Dispatcher(
                session_store=session_store_mod.GrpcSessionStore(channel),
                deriver=derive_mod.kms_deriver(settings.session_token_key_version),
                job_runner=job_runner_mod.CloudRunJobRunner(
                    http,
                    project=settings.job_project,
                    region=settings.job_region,
                    job=settings.job_name,
                    credentials=credentials,
                ),
                gauges=waiting_mod.TelemetryWaitingGauges(provider.get_meter(names.METER_NAME), reader),
                clock=_utc_now,
                monotonic=time.monotonic,
                wake_timeouts=wake_mod.SERVICE_TIMEOUTS,
                sweep_limits=sweep_mod.SERVICE_LIMITS,
            )
    finally:
        provider.shutdown()


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    settings = settings_from(os.environ)
    web.run_app(handler_mod.build_app(lambda: _dispatcher(settings)), port=int(os.environ.get('PORT', '8080')))


if __name__ == '__main__':
    main()
