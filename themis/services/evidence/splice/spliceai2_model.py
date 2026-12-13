"""The splice interface's port to the SpliceAI2 model service, and the adapter that calls it over gRPC.

The model service scores one variant for a call (`themis/rpc/spliceai2_model.proto`). It runs one call at a time
on one instance, and that instance starts after a time without calls. The port states the service's faults as the
tiers of `Splice.PredictSpliceAi2` read them, so nothing above it handles a gRPC status.
"""

from __future__ import annotations

import abc
import asyncio
import contextlib
import os
from typing import override

import grpc
import grpc.aio
import protovalidate
from opentelemetry.instrumentation import grpc as grpc_instrumentation

from themis.clients import id_token
from themis.clients.auth import session
from themis.common import authored_status
from themis.rpc import spliceai2_model_pb2, spliceai2_model_pb2_grpc

MODEL_URL_VAR = 'THEMIS_SPLICEAI2_MODEL_URL'


class ReferenceMismatchError(Exception):
    """The model service's reference sequence does not hold the variant's reference allele at its position."""


class NoScoreError(Exception):
    """The model has no score for the variant: the bases it reads around it reach past an end of the chromosome."""


class ModelUnavailableError(Exception):
    """The model service could not be reached, or did not answer within the call's time."""


class SpliceAi2Model(abc.ABC):
    """The model service, as the splice interface calls it."""

    @abc.abstractmethod
    async def score_variant(
        self, request: spliceai2_model_pb2.ScoreVariantRequest, *, timeout_s: float
    ) -> spliceai2_model_pb2.ScoreVariantResponse:
        """The model's scores for one variant on the request's strands, one entry for each, in their order.

        Args:
            request: The variant and the strands, within the rules `ScoreVariantRequest` states.
            timeout_s: How long the call may take, a start of the model service and any wait for it included.

        Raises:
            ReferenceMismatchError: The service's reference does not hold the reference allele there.
            NoScoreError: The model's window around the variant runs off the chromosome.
            ModelUnavailableError: The service could not be reached or did not answer in `timeout_s`.
            RuntimeError: The service failed the call in another way, or answered what its contract rules out.
        """


class GrpcSpliceAi2Model(SpliceAi2Model):
    """The deployed model service, over its generated stub."""

    def __init__(self, stub: spliceai2_model_pb2_grpc.SpliceAi2ModelAsyncStub) -> None:
        self._stub = stub

    @override
    async def score_variant(
        self, request: spliceai2_model_pb2.ScoreVariantRequest, *, timeout_s: float
    ) -> spliceai2_model_pb2.ScoreVariantResponse:
        try:
            response = await self._stub.ScoreVariant(request, timeout=timeout_s)
        except grpc.aio.AioRpcError as error:
            code, details = error.code(), error.details()
            # A code is the service's verdict on the variant only under its mark; the same code without it comes
            # from what lies between the two services.
            if authored_status.authored(error):
                if code is grpc.StatusCode.FAILED_PRECONDITION:
                    raise ReferenceMismatchError(details) from error
                if code is grpc.StatusCode.NOT_FOUND:
                    raise NoScoreError(details) from error
            if code is grpc.StatusCode.DEADLINE_EXCEEDED:
                raise ModelUnavailableError(f'it did not answer within {timeout_s:g} s') from error
            if code is grpc.StatusCode.UNAVAILABLE:
                raise ModelUnavailableError('it could not be reached, or could not take the call') from error
            # Unmarked details can hold an address of ours, and the text of an unhandled error reaches the caller:
            # the details stay on the chained error, for the log.
            raise RuntimeError(f'the SpliceAI2 model service failed ScoreVariant with {code.name}') from error
        try:
            protovalidate.validate(response)
        except protovalidate.ValidationError as error:
            raise RuntimeError(f'the SpliceAI2 model service answered what its contract rules out: {error}') from error
        if [scores.strand for scores in response.strands] != list(request.strands):
            raise RuntimeError(
                f'the SpliceAI2 model service answered for the strands {[s.strand for s in response.strands]} '
                f'where {list(request.strands)} were asked'
            )
        return response


class OneAtATime(SpliceAi2Model):
    """Lets one call through to a model service at a time. Another waits for its turn, and not for long.

    The wait comes out of the call's time, so a call that waited has less of it left for the model service.

    This is the pacing of `Splice.PredictSpliceAi2` across calls (docs/design/sandbox-rpc-exposure.md, "Security:
    what an exposed rpc asserts"): however many calls arrive, an instance of the evidence service has one in flight.
    """

    def __init__(self, model: SpliceAi2Model, *, turn_wait_s: float) -> None:
        """Wrap `model`.

        Args:
            model: The model service.
            turn_wait_s: How long a call waits for its turn before it ends with nothing computed.
        """
        self._model = model
        self._turn_wait_s = turn_wait_s
        self._turn = asyncio.Lock()

    @override
    async def score_variant(
        self, request: spliceai2_model_pb2.ScoreVariantRequest, *, timeout_s: float
    ) -> spliceai2_model_pb2.ScoreVariantResponse:
        loop = asyncio.get_running_loop()
        asked = loop.time()
        wait_s = min(self._turn_wait_s, timeout_s)
        try:
            async with asyncio.timeout(wait_s):
                await self._turn.acquire()
        except TimeoutError:
            raise ModelUnavailableError(
                f'it serves one call at a time, and the turn of this one did not come within {wait_s:g} s'
            ) from None
        try:
            return await self._model.score_variant(request, timeout_s=timeout_s - (loop.time() - asked))
        finally:
            self._turn.release()


def model_from_env(stack: contextlib.AsyncExitStack) -> SpliceAi2Model:
    """The model service at `THEMIS_SPLICEAI2_MODEL_URL`, called as this service's own account.

    Args:
        stack: Closes the channel once the server has stopped.

    Raises:
        SystemExit: The variable is unset.
    """
    url = os.environ.get(MODEL_URL_VAR)
    if not url:
        raise SystemExit(f'{MODEL_URL_VAR} is required for the live backend: the URL of the SpliceAI2 model service')
    channel = grpc.aio.secure_channel(
        session.grpc_target(url),
        id_token.channel_credentials(url),
        interceptors=grpc_instrumentation.aio_client_interceptors(),
    )
    stack.push_async_callback(channel.close)
    return GrpcSpliceAi2Model(spliceai2_model_pb2_grpc.SpliceAi2ModelStub(channel))
