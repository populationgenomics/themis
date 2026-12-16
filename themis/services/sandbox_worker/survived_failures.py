"""The counter of failures that an execution outlives, by kind.

An execution that fails ends with a status that Cloud Run counts, and a policy pages on it. A failure that leaves
the execution alive has no such trace: a model request that the exit could not put to Anthropic is an error to the
harness, which tries again, and a run that ends in good order with its workspace not pushed exits with 0. Each is
counted here, and the alert policy on the counter pages on the kinds that are faults of the deployment
(`infra/themis_infra/alerts.py`). The vocabulary is `themis.telemetry.operational_names`.
"""

from __future__ import annotations

from opentelemetry import metrics

from themis.telemetry import operational_names


class SurvivedFailures:
    """The `themis_sandbox_survived_failures` counter over one meter."""

    def __init__(self, meter: metrics.Meter) -> None:
        self._counter = meter.create_counter(
            operational_names.SANDBOX_SURVIVED_FAILURES,
            description='Failures that an execution of the sandbox job outlived, by kind.',
        )

    def count(self, kind: operational_names.SurvivedFailure) -> None:
        """Count one failure of `kind`. Safe to call from any thread."""
        self._counter.add(1, {operational_names.KIND_LABEL: kind.value})
