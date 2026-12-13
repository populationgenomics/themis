"""The SpliceAI2 model servicer: a request held to its rules, scored by the port, and the answer held to its rules.

Subclasses the generated `themis.rpc.spliceai2_model_pb2_grpc.SpliceAi2ModelServicer`. Contract:
`schema/proto/themis/rpc/spliceai2_model.proto`.

The three statuses the contract gives `ScoreVariant` are ended here with the mark of the servicer's own
text (`themis/common/authored_status.py`), which is how the caller tells them from the same codes made
between it and the service. Two more statuses carry no mark, and the caller reads neither as a statement
about the variant. UNAVAILABLE is a reference sequence that could not be read. INTERNAL is a model that
did not score a sequence, an answer that breaks a rule of its message, or a backend that answers from a
table and holds no answer, which is the fixture backend alone.

The servicer reads no session: the rpc admits callers that call as themselves, and the gate has admitted
the call before the servicer sees it.
"""

from __future__ import annotations

import asyncio
import logging
from typing import override

import grpc
import grpc.aio
import protovalidate

from themis.clients.auth import interceptor as interceptor_mod
from themis.common import authored_status
from themis.rpc import spliceai2_model_pb2, spliceai2_model_pb2_grpc
from themis.services.spliceai2_model import backend as backend_mod

_logger = logging.getLogger(__name__)


class Servicer(spliceai2_model_pb2_grpc.SpliceAi2ModelServicer):
    """Serves `SpliceAi2Model` over one backend."""

    def __init__(self, backend: asyncio.Future[backend_mod.SpliceAi2ModelBackend]) -> None:
        """Serve over the backend of a future.

        Args:
            backend: The backend, once it is built: the server is started before then (`__main__`). A
                call waits for it.
        """
        self._backend = backend

    @override
    async def ScoreVariant(
        self, request: spliceai2_model_pb2.ScoreVariantRequest, context: grpc.aio.ServicerContext
    ) -> spliceai2_model_pb2.ScoreVariantResponse:
        try:
            protovalidate.validate(request)
        except protovalidate.ValidationError as e:
            await authored_status.abort(context, grpc.StatusCode.INVALID_ARGUMENT, _broken_rules(e))
        # Shielded: a call that is cancelled while it waits would cancel the future for every call.
        backend = await asyncio.shield(self._backend)
        try:
            response = await backend.score_variant(request)
        except backend_mod.ReferenceAlleleMismatchError as e:
            await authored_status.abort(context, grpc.StatusCode.FAILED_PRECONDITION, str(e))
        except backend_mod.WindowOffChromosomeError as e:
            await authored_status.abort(context, grpc.StatusCode.NOT_FOUND, str(e))
        except backend_mod.ReferenceUnreadableError as e:
            _logger.warning('the reference sequence could not be read: %s', e)
            raise interceptor_mod.StatusError(
                grpc.StatusCode.UNAVAILABLE, 'the reference sequence could not be read'
            ) from e
        except backend_mod.ModelFaultError as e:
            _logger.error('the model did not score a sequence: %s', e)
            raise interceptor_mod.StatusError(grpc.StatusCode.INTERNAL, 'the model did not score the variant') from e
        except backend_mod.NoAnswerHeldError as e:
            raise interceptor_mod.StatusError(grpc.StatusCode.INTERNAL, str(e)) from e
        try:
            protovalidate.validate(response)
        except protovalidate.ValidationError as e:
            _logger.error('the answer breaks a rule of its message: %s', _broken_rules(e))
            raise interceptor_mod.StatusError(
                grpc.StatusCode.INTERNAL, 'the answer breaks a rule of its message'
            ) from e
        return response


def _broken_rules(error: protovalidate.ValidationError) -> str:
    """Each rule a message breaks, as the field it is on and what the rule says. No value is repeated."""
    return '; '.join(
        f'{_field_path(violation.proto.field)}: {violation.proto.message}' for violation in error.violations
    )


def _field_path(path: protovalidate.FieldPathPb | None) -> str:
    """A violation's field path as `strands[1]`; `<message>` for a rule on the message, which has none."""
    if path is None:
        return '<message>'
    parts = []
    for element in path.elements:
        subscript = element.subscript
        index = f'[{subscript.value}]' if subscript is not None and subscript.field == 'index' else ''
        parts.append(f'{element.field_name}{index}')
    return '.'.join(parts) or '<message>'
