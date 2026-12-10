"""What the file channel served one launch, as a span carries it: the names it is read under in Cloud Trace.

A command makes thousands of requests to the file channel, so they are counted for each launch
(`file_channel.Counts`) and are not spans of their own. `record` writes one launch's counts onto a span, one
attribute for each count, and `SPAN_NAME` is the name of a span that is of one launch's requests and of nothing
else. The names are the worker's own, under ``themis.``: no semantic convention names these.

The module imports OpenTelemetry's API and the file channel, and nothing of the Anthropic SDK.
"""

from __future__ import annotations

from opentelemetry import trace

from themis.services.sandbox_worker import file_channel

# The span of what the file channel served one launch.
SPAN_NAME = 'sandbox.file_requests'

# What the file channel served to one launch: the requests, those of them for a name that is no file of the session,
# those it refused otherwise, those that storage or the worker failed (`file_channel.Counts` has the statuses of
# each), the bytes of the bodies it sent, and the seconds the requests took, summed.
FILE_REQUESTS_COUNT = 'themis.sandbox.file_requests.count'
FILE_REQUESTS_NOT_FOUND_COUNT = 'themis.sandbox.file_requests.not_found.count'
FILE_REQUESTS_REFUSED_COUNT = 'themis.sandbox.file_requests.refused.count'
FILE_REQUESTS_FAILED_COUNT = 'themis.sandbox.file_requests.failed.count'
FILE_REQUESTS_SIZE = 'themis.sandbox.file_requests.size'
FILE_REQUESTS_DURATION = 'themis.sandbox.file_requests.duration'
# Where those seconds went: the pieces of files' bytes that were passed on, the seconds the requests waited for
# storage and the seconds they took to write pieces to their readers, each summed and with its longest single one.
FILE_REQUESTS_PIECES_COUNT = 'themis.sandbox.file_requests.pieces.count'
FILE_REQUESTS_STORAGE_DURATION = 'themis.sandbox.file_requests.storage.duration'
FILE_REQUESTS_STORAGE_LONGEST_DURATION = 'themis.sandbox.file_requests.storage.longest.duration'
FILE_REQUESTS_SEND_DURATION = 'themis.sandbox.file_requests.send.duration'
FILE_REQUESTS_SEND_LONGEST_DURATION = 'themis.sandbox.file_requests.send.longest.duration'
# The answers that ended short of their last byte: those whose reader left or whose launch ended, those with a
# write that broke when the reader's connection had taken no byte for the channel's bound, and those with a write
# that failed otherwise.
FILE_REQUESTS_READER_LEFT_COUNT = 'themis.sandbox.file_requests.reader_left.count'
FILE_REQUESTS_STALLED_COUNT = 'themis.sandbox.file_requests.stalled.count'
FILE_REQUESTS_SEND_FAILED_COUNT = 'themis.sandbox.file_requests.send_failed.count'


def record(span: trace.Span, counts: file_channel.Counts) -> None:
    """Record on `span` what the file channel served to the launch the span is of."""
    span.set_attribute(FILE_REQUESTS_COUNT, counts.requests)
    span.set_attribute(FILE_REQUESTS_NOT_FOUND_COUNT, counts.not_found)
    span.set_attribute(FILE_REQUESTS_REFUSED_COUNT, counts.refused)
    span.set_attribute(FILE_REQUESTS_FAILED_COUNT, counts.failed)
    span.set_attribute(FILE_REQUESTS_SIZE, counts.size)
    span.set_attribute(FILE_REQUESTS_DURATION, counts.duration)
    span.set_attribute(FILE_REQUESTS_PIECES_COUNT, counts.pieces)
    span.set_attribute(FILE_REQUESTS_STORAGE_DURATION, counts.storage_duration)
    span.set_attribute(FILE_REQUESTS_STORAGE_LONGEST_DURATION, counts.storage_longest)
    span.set_attribute(FILE_REQUESTS_SEND_DURATION, counts.send_duration)
    span.set_attribute(FILE_REQUESTS_SEND_LONGEST_DURATION, counts.send_longest)
    span.set_attribute(FILE_REQUESTS_READER_LEFT_COUNT, counts.reader_left)
    span.set_attribute(FILE_REQUESTS_STALLED_COUNT, counts.stalled)
    span.set_attribute(FILE_REQUESTS_SEND_FAILED_COUNT, counts.send_failed)
