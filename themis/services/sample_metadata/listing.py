"""A Project's listing: the answer of `ListProjectFamilies`, built from the port's records under the contract's rules.

The one implementation of the listing's ceilings, over the port's types and so the same whichever adapter
answered. A listed family and its members are held to the rules `description` holds a described family
to, by the same functions. An answer carries the fields listed here and nothing else the registry holds.
A family, member, id or value that breaks a rule is a fault in the registry, raised and never dropped or
cut to fit, and so is a listing beyond a ceiling (`docs/design/project-families.md` §"One compact
listing, and a clinical record on demand").
"""

from __future__ import annotations

from collections.abc import Collection, Sequence

from themis.family_data import guest_paths
from themis.rpc import sample_metadata_pb2
from themis.services.sample_metadata import backend as backend_mod
from themis.services.sample_metadata import description as description_mod
from themis.services.sample_metadata import file_sets as file_sets_mod

MAX_FAMILIES = 10_000
MAX_MEMBERS_PER_LISTING = 30_000
MAX_LISTING_BYTES = 4 * 1024 * 1024


def listing(families: Sequence[backend_mod.ListedFamily]) -> sample_metadata_pb2.ListProjectFamiliesResponse:
    """The answer that lists `families`.

    Args:
        families: The families of one Project's dataset, as the port answered them.

    Raises:
        file_sets_mod.RegistryFaultError: A family or a member breaks a rule the contract states, or the
            listing is beyond one of its ceilings. The message names the family or the member by the
            registry's id, or the ceiling, and repeats no value of a record.
    """
    if len(families) > MAX_FAMILIES:
        raise file_sets_mod.RegistryFaultError(
            f'the Project has {len(families)} families; a listing holds at most {MAX_FAMILIES}'
        )
    members = sum(len(family.members) for family in families)
    if members > MAX_MEMBERS_PER_LISTING:
        raise file_sets_mod.RegistryFaultError(
            f"the Project's families have {members} members; a listing holds at most {MAX_MEMBERS_PER_LISTING}"
        )
    answer = sample_metadata_pb2.ListProjectFamiliesResponse(families=[_family(family) for family in families])
    size = answer.ByteSize()
    if size > MAX_LISTING_BYTES:
        raise file_sets_mod.RegistryFaultError(
            f"the Project's listing is {size} bytes as encoded; a listing has at most {MAX_LISTING_BYTES}"
        )
    return answer


def _family(family: backend_mod.ListedFamily) -> sample_metadata_pb2.ListedFamily:
    if not guest_paths.is_path_safe(family.family_id):
        raise file_sets_mod.RegistryFaultError(f"a family's id is not {description_mod.PATH_SAFE_RULE}")
    named = description_mod.family_named(family.family_id, family.external_id)
    description_mod.require_members_stated(named, len(family.members), family.faulty_members)
    member_ids = frozenset(member.participant_id for member in family.members)
    members = [_member(named, member, member_ids) for member in family.members]
    return sample_metadata_pb2.ListedFamily(
        family_id=family.family_id,
        external_id=family.external_id,
        members=sorted(members, key=lambda member: description_mod.member_order(member.participant_id)),
    )


def _member(
    family: str, member: backend_mod.ListedMember, member_ids: Collection[str]
) -> sample_metadata_pb2.ListedMember:
    who = description_mod.member_named(family, member.participant_id, member.external_id)
    answer = sample_metadata_pb2.ListedMember(
        participant_id=member.participant_id,
        external_id=member.external_id,
        sex=member.sex,
        affected=member.affected,
        sequencing_types=_sequencing_types(who, member.sequencing_types),
    )
    father = description_mod.parent_in_family(member.father_participant_id, member_ids)
    mother = description_mod.parent_in_family(member.mother_participant_id, member_ids)
    if father is not None:
        answer.father_participant_id = father
    if mother is not None:
        answer.mother_participant_id = mother
    return answer


def _sequencing_types(who: str, recorded: Sequence[str]) -> list[str]:
    """The distinct sequencing types among `recorded`, one entry a sample, in ascending order.

    The member is held to the bound on a member's samples that their description holds them to, so a
    family that is listed is not refused for it when its row is opened.
    """
    description_mod.require_sample_count(who, len(recorded))
    if not all(description_mod.is_sequencing_type(sequencing_type) for sequencing_type in recorded):
        raise file_sets_mod.RegistryFaultError(
            f'{who}: what was sequenced for a sample of theirs is not {description_mod.SEQUENCING_TYPE_RULE}'
        )
    return sorted(set(recorded))
