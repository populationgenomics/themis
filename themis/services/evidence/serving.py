"""What every evidence servicer of the evidence image does around its backend call.

Admission is the auth interceptor's, before any handler here runs (rpc-authorization.md): the server is
built by `interceptor.gated_server`, and each rpc's contract says who it admits. What the servicers share
is what comes after — bounding the upstream work under the rpc deadline, reporting an upstream's
transient failure as such, and mapping a raised `errors` type onto the status code the proto states
for it — so that lives here, and each of the nine database-backed servicers subclasses
`EvidenceServicer` alongside its generated base. Every status these write is marked as the
servicer's own (`authored_status`), since the sandbox hatch passes on only marked details. The data
they serve is public, and the one thing any of them reads of the call's session is its ClinVar mask
(`clinvar_mask`, which lists the rpcs that apply it).

`literature` does not subclass this: it maps its own failures per rpc and holds its own deadline
through `within_deadline` directly, and its producer reads the call's context (`context.current()`) to
charge the spend it starts.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable

import grpc
import httpx2
from google.protobuf import message

from themis.common import authored_status, trailer
from themis.services.evidence import errors

# The share of its caller's budget an evidence rpc gets before it must answer. Below the deadline the
# sandbox guest calls under, so an overrun arrives as this service's own DEADLINE_EXCEEDED naming the
# rpc rather than as a client-side cancellation naming nothing. A composition slower than this is cut
# rather than waited on: the per-upstream timeouts of a chained rpc still sum above it.
RPC_DEADLINE_S = 75.0

_logger = logging.getLogger(__name__)


async def within_deadline[R](context: grpc.aio.ServicerContext, rpc: str, work: Awaitable[R]) -> R:
    """Await one rpc's whole upstream work under the image's deadline, reporting how an upstream failed.

    An overrun aborts DEADLINE_EXCEEDED. An upstream failure a reissue may clear — a 429 or 5xx, a
    timeout, a failed connection (`errors.transient_upstream_fault`) — aborts UNAVAILABLE stating the
    rpc, the upstream and what it returned: a caller told only a code cannot tell an upstream outage
    from a fault of ours. Both are marked as the servicer's (`authored_status`), so the sandbox hatch
    passes the details on. Any other error propagates.

    Args:
        context: The rpc's context, aborted when the budget runs out or an upstream fails.
        rpc: The rpc's name, so the failure names the call the caller made.
        work: Everything the rpc awaits; expiry cancels it rather than leaving it running for a
            caller that is no longer there.

    Returns:
        What `work` returned, when it returned in time.
    """
    try:
        async with asyncio.timeout(RPC_DEADLINE_S):
            return await work
    except TimeoutError:
        await authored_status.abort(
            context,
            grpc.StatusCode.DEADLINE_EXCEEDED,
            f'{rpc} gave up after {RPC_DEADLINE_S:g}s: its upstreams had not answered. The request was '
            f'accepted, so reissuing it unchanged spends the same budget again.',
        )
    except httpx2.HTTPError as e:
        fault = errors.transient_upstream_fault(e)
        if fault is None:
            raise
        # Aborting ends the rpc without an unhandled exception, so grpc logs nothing: this line is the
        # only server-side record of an upstream outage. A fault left UNKNOWN keeps grpc's ERROR.
        _logger.warning(
            '%s: upstream %s failed (%s): %s',
            rpc,
            errors.upstream_of(e),
            type(e).__name__,
            trailer.clipped(fault, trailer.MESSAGE_LIMIT),
            exc_info=e,
        )
        await authored_status.abort(
            context,
            grpc.StatusCode.UNAVAILABLE,
            f'{rpc}: {fault}.',
        )


class EvidenceServicer:
    """The deadline and error mapping for one evidence interface's servicer."""

    async def _response_or_abort[R: message.Message](
        self, context: grpc.aio.ServicerContext, rpc: str, response: Awaitable[R]
    ) -> R:
        """Await one backend call under the rpc deadline, mapping its failures onto status codes."""
        try:
            return await within_deadline(context, rpc, response)
        except errors.UnknownVariantError as e:
            await authored_status.abort(context, grpc.StatusCode.NOT_FOUND, str(e))
        except errors.InvalidRequestError as e:
            await authored_status.abort(context, grpc.StatusCode.INVALID_ARGUMENT, str(e))
        except errors.InconsistentSourcesError as e:
            await authored_status.abort(context, grpc.StatusCode.FAILED_PRECONDITION, str(e))
        except errors.NotServedError as e:
            await authored_status.abort(context, grpc.StatusCode.FAILED_PRECONDITION, str(e))
        except errors.UnavailableError as e:
            # As for an upstream's outage in `within_deadline`: the abort logs nothing, so this line is the record.
            _logger.warning('%s: %s', rpc, e)
            await authored_status.abort(context, grpc.StatusCode.UNAVAILABLE, str(e))
        except errors.ReferenceDataUnavailableError as e:
            # The load logged its cause once; this line says which call met it.
            _logger.warning('%s: %s', rpc, e)
            await authored_status.abort(context, grpc.StatusCode.UNAVAILABLE, f'{rpc}: {e}.')
