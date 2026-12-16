"""The operational metrics' vocabulary as the program's alert policies read it.

The producers write these names (`themis/telemetry/operational_names.py`); the program cannot import that module, so
this is its copy, held to it name for name by `themis/telemetry/tests/test_operational_metric_contract.py`. A series
reaches a query as `prometheus.googleapis.com/<name>/<kind>`; the rpc metric's dotted names take PromQL's quoted form.
"""

from __future__ import annotations

RPC_SERVER_CALL_DURATION = 'rpc.server.call.duration'
RPC_SYSTEM_NAME_LABEL = 'rpc.system.name'
RPC_METHOD_LABEL = 'rpc.method'
RPC_RESPONSE_STATUS_CODE_LABEL = 'rpc.response.status_code'
RPC_SYSTEM_GRPC = 'grpc'

# The time of each auth instance's latest attempt to load the ACL, by outcome: a clean load, or why it was refused.
ACL_ATTEMPT = 'themis_auth_acl_attempt_timestamp_seconds'
OUTCOME_LABEL = 'outcome'
ACL_LOADED = 'loaded'

# The time each deploy run finished, by result.
DEPLOY_FINISHED = 'themis_deploy_finished_timestamp_seconds'
RESULT_LABEL = 'result'
DEPLOY_SUCCEEDED = 'succeeded'

# What the dispatcher's latest sweep found: how many sessions have work and no live lease, and for how many seconds
# the one that has waited longest has been in that state, which is 0 when none waits.
SESSIONS_WAITING = 'themis_sessions_waiting'
SESSIONS_OLDEST_WAIT_SECONDS = 'themis_sessions_oldest_wait_seconds'

# How many failures an execution of the sandbox job outlived, by kind, and the kinds that are faults of the
# deployment: the model exit got no access token, Anthropic refused the token, and a run ended with its workspace
# not pushed.
SANDBOX_SURVIVED_FAILURES = 'themis_sandbox_survived_failures'
KIND_LABEL = 'kind'
SURVIVED_MODEL_TOKEN_NOT_OBTAINED = 'model_token_not_obtained'  # noqa: S105 - a kind's name, not a token
SURVIVED_MODEL_ACCESS_REFUSED = 'model_access_refused'
SURVIVED_WORKSPACE_NOT_SAVED = 'workspace_not_saved'
