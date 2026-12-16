"""The spend metrics' vocabulary as the program's dashboards and alert queries read it.

The producers write these names (`themis/telemetry/names.py`); the program cannot import that module, so this
is its copy, held to it name for name by `themis/services/cost_exporter/tests/test_metric_contract.py`. A series
reaches a query as `prometheus.googleapis.com/<name>/counter`, with the labels named here. What the tokens cost is
the queries' own multiplier, not a series.
"""

from __future__ import annotations

REQUEST_TOKENS = 'themis_anthropic_request_tokens'

MODEL_LABEL = 'model'
TYPE_LABEL = 'type'
STOP_REASON_LABEL = 'stop_reason'
PROMPT_LENGTH_LABEL = 'prompt_length'

# The `type` label's values, in the producers' order.
TOKEN_TYPES = ('input', 'output', 'cacheRead', 'cacheCreation', 'cacheCreation1h')
# The `prompt_length` label's values, in the producers' order: the side of 100,000 prompt tokens a request fell on.
PROMPT_LENGTHS = ('upTo100k', 'over100k')

# The service name the sandbox worker exports under, which is the `job` label of the series that hold the agent's
# tokens (`themis/services/sandbox_worker/service_name.py`; the same test holds it).
SANDBOX_JOB = 'themis-sandbox'
