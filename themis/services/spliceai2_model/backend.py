"""The SpliceAI2 model service's port: one variant scored on the strands a request names.

The port speaks the contract's messages (`schema/proto/themis/rpc/spliceai2_model.proto`). The servicer
holds a request to the contract's rules before it asks, and an answer to them before it sends it. The
adapter is selected by `THEMIS_SPLICEAI2_MODEL_BACKEND`.
"""

from __future__ import annotations

import abc

from themis.rpc import spliceai2_model_pb2


class ReferenceAlleleMismatchError(Exception):
    """The request's reference allele is not what the reference sequence holds at the position.

    The message says what the reference holds there, and the servicer sends it to the caller.
    """


class WindowOffChromosomeError(Exception):
    """The bases the model reads around the position reach past an end of the chromosome.

    The message names the chromosome's length, and the servicer sends it to the caller.
    """


class ReferenceUnreadableError(Exception):
    """The reference sequence gave no usable answer: the read failed, or returned other than what the index places.

    The message is logged by the service and never sent to a caller.
    """


class ModelFaultError(Exception):
    """The model did not score a sequence: a pass failed, or returned other than a score for each position.

    The message is logged by the service and never sent to a caller.
    """


class NoAnswerHeldError(Exception):
    """A backend that answers from a table holds no answer for the variant on a strand the request names.

    A backend that runs the model never raises it.
    """


class SpliceAi2ModelBackend(abc.ABC):
    """What scores a variant."""

    @abc.abstractmethod
    async def score_variant(
        self, request: spliceai2_model_pb2.ScoreVariantRequest
    ) -> spliceai2_model_pb2.ScoreVariantResponse:
        """The three strongest sites of each effect on each strand the request names, in the request's order.

        Args:
            request: A request that breaks no rule of its message.

        Raises:
            ReferenceAlleleMismatchError: The reference sequence holds other bases at the position.
            WindowOffChromosomeError: The model's window reaches past an end of the chromosome.
            ReferenceUnreadableError: The reference sequence could not be read.
            ModelFaultError: The model did not score a sequence.
            NoAnswerHeldError: The backend answers from a table that lacks the variant or a strand.
        """
