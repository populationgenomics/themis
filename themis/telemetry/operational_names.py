"""The metric vocabulary of operational alerting: the names and labels its producers write and its policies read.

The gRPC servers record the rpc metric, the auth service the outcome of each ACL load, a deploy its outcome, the
dispatcher what each sweep found waiting, and the sandbox worker each failure that its execution outlived; the
Pulumi program's alert policies read them by these names
(`infra/themis_infra/operational_metrics.py` carries its own copy, which a test holds to this module). The rpc metric
and its labels are OpenTelemetry's RPC semantic conventions, dots included, so a query names them in PromQL's quoted
form; Themis's own names use underscores.
"""

from __future__ import annotations

import enum

# OpenTelemetry's RPC semantic conventions: how long each call took, in seconds, by method and final status.
RPC_SERVER_CALL_DURATION = 'rpc.server.call.duration'
RPC_SYSTEM_NAME_LABEL = 'rpc.system.name'
RPC_METHOD_LABEL = 'rpc.method'
RPC_RESPONSE_STATUS_CODE_LABEL = 'rpc.response.status_code'
# The `rpc.system.name` value every Themis server records.
RPC_SYSTEM_GRPC = 'grpc'

# The Unix time of each auth instance's latest attempt to load the ACL, by outcome.
ACL_ATTEMPT = 'themis_auth_acl_attempt_timestamp_seconds'
OUTCOME_LABEL = 'outcome'

# The Unix time a deploy run finished, on a series of its own per run, by result.
DEPLOY_FINISHED = 'themis_deploy_finished_timestamp_seconds'
RESULT_LABEL = 'result'

# What the dispatcher's latest sweep found: how many sessions have work and no live lease, and for how many seconds
# the one that has waited longest has been in that state, which is 0 when none waits.
SESSIONS_WAITING = 'themis_sessions_waiting'
SESSIONS_OLDEST_WAIT_SECONDS = 'themis_sessions_oldest_wait_seconds'

# How many failures an execution of the sandbox job outlived, by kind.
SANDBOX_SURVIVED_FAILURES = 'themis_sandbox_survived_failures'
KIND_LABEL = 'kind'


class AclLoadOutcome(enum.StrEnum):
    """How an attempt to load a version of the ACL ended: the `outcome` label's values.

    `LOADED` is a clean load; every other value is why the version was refused.
    """

    LOADED = 'loaded'
    TIMEOUT = 'timeout'
    UNREADABLE = 'unreadable'
    INVALID = 'invalid'


class DeployResult(enum.StrEnum):
    """How a deploy run ended: the `result` label's values."""

    SUCCEEDED = 'succeeded'
    FAILED = 'failed'


class SurvivedFailure(enum.StrEnum):
    """A failure that an execution of the sandbox job outlived: the `kind` label's values.

    Three of them are faults of the deployment, which no retry of the run cures: `MODEL_TOKEN_NOT_OBTAINED`,
    `MODEL_ACCESS_REFUSED` and `WORKSPACE_NOT_SAVED`. The others pass on their own or are the run's own, and the
    curator sees a run that failed on them.

    Attributes:
        MODEL_TOKEN_NOT_OBTAINED: The model exit could not exchange the job's identity for an access token.
        MODEL_ACCESS_REFUSED: Anthropic answered a model request with 403, or with 401 to a token that the exit
            had just renewed.
        MODEL_UNREACHABLE: The model exit could not reach Anthropic.
        MODEL_RATE_LIMITED: Anthropic answered a model request with 429.
        MODEL_REQUEST_REFUSED: Anthropic answered a model request with another 4xx.
        MODEL_FAULT: Anthropic answered a model request with a 5xx.
        MODEL_REPLY_BROKEN: Anthropic's reply to a model request broke off before its end.
        MODEL_REQUEST_NOT_ADMITTED: The model exit refused a request of the harness under one of its own rules.
        WORKSPACE_NOT_SAVED: A run ended in good order and the lease was released, with the workspace not pushed.
    """

    MODEL_TOKEN_NOT_OBTAINED = 'model_token_not_obtained'  # noqa: S105 - a kind's name, not a token
    MODEL_ACCESS_REFUSED = 'model_access_refused'
    MODEL_UNREACHABLE = 'model_unreachable'
    MODEL_RATE_LIMITED = 'model_rate_limited'
    MODEL_REQUEST_REFUSED = 'model_request_refused'
    MODEL_FAULT = 'model_fault'
    MODEL_REPLY_BROKEN = 'model_reply_broken'
    MODEL_REQUEST_NOT_ADMITTED = 'model_request_not_admitted'
    WORKSPACE_NOT_SAVED = 'workspace_not_saved'
