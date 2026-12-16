"""The auth service's port: the two sources it answers from (access-control.md, self-hosted-sandbox.md §7).

The token store binds a per-session token's hash to the Analysis it was minted for, that Analysis's
Project id, and the data scope and ClinVar mask the Analysis was created with; the ACL says which Projects
exist, what each reads, and who may reach them. The adapter is
selected by ``THEMIS_BACKEND``: ``live.LiveBackend`` reads the token store in Cloud SQL and the ACL from
Secret Manager, and ``fixture.FixtureBackend`` holds both in memory.
"""

from __future__ import annotations

import abc
import dataclasses
import hashlib

from google.protobuf import message, unknown_fields

from themis.clients.auth import session as session_mod
from themis.rpc import auth_pb2

# A read of the ACL not finished within this is abandoned, and the last good copy kept. A read runs inside a
# request, so this is also the longest a request waits for one.
ACL_READ_TIMEOUT_SECONDS = 10


class UnresolvedError(Exception):
    """The session token resolves to no binding — an invalid, revoked, or expired token."""


class MalformedSessionError(Exception):
    """The token store binds the token to a record that states no valid session.

    The message names the Analysis and the fault, and quotes nothing else the record stores.
    """

    def __init__(self, analysis_id: str, fault: str) -> None:
        super().__init__(f'the session record of Analysis {analysis_id} is malformed: {fault}')


@dataclasses.dataclass(frozen=True)
class StoredSession:
    """What the token store binds a token to.

    Whichever adapter builds one, and whatever its source handed over, the data scope is a tuple of ids
    that ``session.validate_data_scope`` accepts, and the ClinVar mask is a message that
    ``session.validate_clinvar_mask`` accepts. Anything else is a ``MalformedSessionError``: a record that
    holds no scope or no mask states none, and is never read as the empty one.

    Attributes:
        analysis_id: The Analysis the token was minted for.
        project_id: The id of the Analysis's Project, as stored when the Analysis was created; whether the
            Project still exists is the ACL's to say.
        scope_family_ids: The families of the Analysis's data scope, by the ids the site's sample registry
            assigns them. Empty if the agent reads nothing from the registry.
        clinvar_mask: The Analysis's ClinVar mask. Both of its lists are empty if the agent reads ClinVar
            in full.
    """

    analysis_id: str
    project_id: str
    scope_family_ids: tuple[str, ...]
    clinvar_mask: auth_pb2.ClinVarMask

    def __post_init__(self) -> None:
        if self.clinvar_mask is None:
            raise MalformedSessionError(self.analysis_id, 'the record states no ClinVar mask')
        if not isinstance(self.clinvar_mask, auth_pb2.ClinVarMask):
            raise MalformedSessionError(self.analysis_id, 'the ClinVar mask is not a ClinVarMask message')
        try:
            session_mod.validate_clinvar_mask(self.clinvar_mask)
        except ValueError as e:
            raise MalformedSessionError(self.analysis_id, str(e)) from e
        if self.scope_family_ids is None:
            raise MalformedSessionError(self.analysis_id, 'the record states no data scope')
        # the scope rule alone passes any sequence of ids: a string, say, as one family per character
        if not isinstance(self.scope_family_ids, tuple):
            raise MalformedSessionError(self.analysis_id, 'the data scope is not a list of family ids')
        try:
            session_mod.validate_data_scope(self.scope_family_ids)
        except ValueError as e:
            raise MalformedSessionError(self.analysis_id, str(e)) from e


def parse_stored_clinvar_mask(analysis_id: str, stored: object) -> auth_pb2.ClinVarMask:
    """The mask a session record stores, read from its bytes: the serialized ``ClinVarMask`` of auth.proto.

    Zero bytes are the empty mask. The rules on the entries are ``StoredSession``'s to check.

    Args:
        analysis_id: The Analysis the record belongs to, for the error.
        stored: What the store handed over for the record's mask.

    Raises:
        MalformedSessionError: ``stored`` is no ``bytes``, does not parse as a ``ClinVarMask``, or holds a
            field that ``ClinVarMask`` or its entry does not declare. A mask written under a later
            contract is refused whole, where reading the fields this contract knows would drop the rest.
    """
    if stored is None:
        raise MalformedSessionError(analysis_id, 'the record states no ClinVar mask')
    if not isinstance(stored, bytes):
        raise MalformedSessionError(analysis_id, 'the ClinVar mask is not stored as bytes')
    try:
        mask = auth_pb2.ClinVarMask.FromString(stored)
    except message.DecodeError as e:
        raise MalformedSessionError(analysis_id, 'the stored ClinVar mask does not parse') from e
    for read in (mask, *mask.small_variants, *mask.structural_variants):
        if len(unknown_fields.UnknownFieldSet(read)) > 0:
            raise MalformedSessionError(analysis_id, 'the stored ClinVar mask holds a field the contract lacks')
    return mask


class AuthBackend(abc.ABC):
    """The token store and the ACL. Async: a live adapter offloads its blocking I/O to a thread."""

    @abc.abstractmethod
    async def resolve(self, session_token: str) -> StoredSession:
        """Return the token's binding.

        Raises:
            UnresolvedError: The token grants nothing.
            MalformedSessionError: The store binds the token to a data scope or a ClinVar mask that no
                ``StoredSession`` can state.
        """
        ...

    @abc.abstractmethod
    async def read_acl(self) -> bytes:
        """The current version of the ACL, unvalidated.

        Raises:
            Exception: Whatever the source raises when the ACL cannot be read; the caller keeps its last good copy.
        """
        ...


def hash_token(token: str) -> str:
    """SHA-256 of the token — the store never holds plaintext (§7)."""
    return hashlib.sha256(token.encode('utf-8')).hexdigest()
