"""The refusal a rule of the session store ends a call with."""

from __future__ import annotations

import grpc


class RefusedError(Exception):
    """A call ends under a status the contract gives its rpc, with details the service wrote.

    The servicer sends it with the mark of its own text (`themis/common/authored_status.py`), so the
    details hold nothing that the mark forbids: a request's own ids and sequence numbers, and no stored
    content.
    """

    def __init__(self, code: grpc.StatusCode, details: str) -> None:
        super().__init__(details)
        self.code = code
        self.details = details
