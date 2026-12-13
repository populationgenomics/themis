"""Doubles of the SpliceAI2 model service, at the splice interface's port to it and on the wire.

`FakeModel` answers every call from the scores a test gives it, and records what it was asked. `UnusedModel`
stands in where a test's variant must be answered without the model. `ScriptedServicer` is the service itself as
a test scripts it, for a test of the gRPC adapter. Every score is made up.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import NoReturn, override

import grpc.aio

from themis.rpc import spliceai2_model_pb2, spliceai2_model_pb2_grpc
from themis.services.evidence.splice import spliceai2_model

MODEL_VERSION = '2.0'
CHECKPOINTS = ('1' * 64, '2' * 64)
REFERENCE_FASTA_URI = 'gs://invented-bucket/reference/genome.fa'


def site(delta_score: float, distance: int, reference_score: float, alternate_score: float) -> spliceai2_model_pb2.Site:
    return spliceai2_model_pb2.Site(
        delta_score=delta_score, distance=distance, reference_score=reference_score, alternate_score=alternate_score
    )


# The three sites the model states for an effect that a test asserts nothing about.
FLAT = (site(0.0, -32768, 0.0, 0.0), site(0.0, -32767, 0.0, 0.0), site(0.0, -32766, 0.0, 0.0))


class FakeModel(spliceai2_model.SpliceAi2Model):
    """Scores every requested strand with the sites it was given, or fails every call with `fault`.

    Attributes:
        requests: Each request, in the order the calls arrived.
        timeouts: The time each call was given.
        most_in_flight: The most calls that were inside the model at one moment.
        entered: Set once a call is inside the model.
    """

    def __init__(
        self,
        effects: Mapping[int, Mapping[str, Sequence[spliceai2_model_pb2.Site]]] | None = None,
        *,
        fault: Exception | None = None,
        release: asyncio.Event | None = None,
        model_version: str = MODEL_VERSION,
    ) -> None:
        """Script the model.

        Args:
            effects: For a strand, the three sites of an effect (`donor_gain`, ...); every other effect is
                `FLAT`.
            fault: What every call raises in place of an answer.
            release: Where given, a call stays inside the model until the test sets it.
            model_version: The release of the model that every answer states.
        """
        self._effects = effects or {}
        self._fault = fault
        self._release = release
        self._model_version = model_version
        self._in_flight = 0
        self.requests: list[spliceai2_model_pb2.ScoreVariantRequest] = []
        self.timeouts: list[float] = []
        self.most_in_flight = 0
        self.entered = asyncio.Event()

    @override
    async def score_variant(
        self, request: spliceai2_model_pb2.ScoreVariantRequest, *, timeout_s: float
    ) -> spliceai2_model_pb2.ScoreVariantResponse:
        self.requests.append(request)
        self.timeouts.append(timeout_s)
        self._in_flight += 1
        self.most_in_flight = max(self.most_in_flight, self._in_flight)
        self.entered.set()
        try:
            if self._release is not None:
                await self._release.wait()
            if self._fault is not None:
                raise self._fault
            return spliceai2_model_pb2.ScoreVariantResponse(
                strands=[self._scores(strand) for strand in request.strands],
                model_version=self._model_version,
                checkpoint_sha256=CHECKPOINTS,
                reference_fasta_uri=REFERENCE_FASTA_URI,
            )
        finally:
            self._in_flight -= 1

    def _scores(self, strand: int) -> spliceai2_model_pb2.StrandScores:
        effects = self._effects.get(strand, {})
        return spliceai2_model_pb2.StrandScores(
            strand=strand,
            donor_gain=effects.get('donor_gain', FLAT),
            donor_loss=effects.get('donor_loss', FLAT),
            acceptor_gain=effects.get('acceptor_gain', FLAT),
            acceptor_loss=effects.get('acceptor_loss', FLAT),
        )


class UnusedModel(spliceai2_model.SpliceAi2Model):
    """Fails on contact: for a variant that has to be answered without the model."""

    @override
    async def score_variant(self, request: spliceai2_model_pb2.ScoreVariantRequest, *, timeout_s: float) -> NoReturn:
        raise AssertionError(f'the model service was called for {request.chromosome}:{request.position}')


class Arrivals(spliceai2_model.SpliceAi2Model):
    """Passes every call on to `model`, and tells a test when the call of a given count has arrived."""

    def __init__(self, model: spliceai2_model.SpliceAi2Model) -> None:
        self._model = model
        self._arrived = 0
        self._waiting: dict[int, asyncio.Event] = {}

    def arrival(self, count: int) -> asyncio.Event:
        """Set when `count` calls have arrived."""
        event = self._waiting.setdefault(count, asyncio.Event())
        if self._arrived >= count:
            event.set()
        return event

    @override
    async def score_variant(
        self, request: spliceai2_model_pb2.ScoreVariantRequest, *, timeout_s: float
    ) -> spliceai2_model_pb2.ScoreVariantResponse:
        self._arrived += 1
        if self._arrived in self._waiting:
            self._waiting[self._arrived].set()
        return await self._model.score_variant(request, timeout_s=timeout_s)


type Handler = Callable[
    [spliceai2_model_pb2.ScoreVariantRequest, grpc.aio.ServicerContext],
    Awaitable[spliceai2_model_pb2.ScoreVariantResponse],
]


def answer(*strands: int) -> spliceai2_model_pb2.ScoreVariantResponse:
    """An answer the service's contract allows, with every effect `FLAT` on each of `strands`."""
    return spliceai2_model_pb2.ScoreVariantResponse(
        strands=[
            spliceai2_model_pb2.StrandScores(
                strand=strand, donor_gain=FLAT, donor_loss=FLAT, acceptor_gain=FLAT, acceptor_loss=FLAT
            )
            for strand in strands
        ],
        model_version=MODEL_VERSION,
        checkpoint_sha256=CHECKPOINTS,
        reference_fasta_uri=REFERENCE_FASTA_URI,
    )


class ScriptedServicer(spliceai2_model_pb2_grpc.SpliceAi2ModelServicer):
    """The model service on the wire, ending each call as `handler` ends it."""

    def __init__(self, handler: Handler) -> None:
        self._handler = handler

    @override
    async def ScoreVariant(
        self, request: spliceai2_model_pb2.ScoreVariantRequest, context: grpc.aio.ServicerContext
    ) -> spliceai2_model_pb2.ScoreVariantResponse:
        return await self._handler(request, context)
