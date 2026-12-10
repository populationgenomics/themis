"""A family's description: the answers of `DescribeFamily` and `DescribeProjectFamily`, under the contract's rules.

The one implementation of the rules `schema/proto/themis/rpc/sample_metadata.proto` states for a family
and its members, over the port's types and so the same whichever adapter answered. The file sets are
`file_sets`'s. An answer carries the fields listed here and nothing else the
registry holds (`docs/design/family-data.md` §"What crosses to the agent"). A record, id or value that
breaks a rule is a fault in the registry, raised and never dropped or cut to fit.

Both answers hold a family's members as `describe_members` builds them. The agent's (`describe`) adds the
family's file sets, each with the guest paths of its files. The web tier's (`clinical_record`) lists the
same sets by kind and samples, without their files (`docs/design/project-families.md` §"The web tier's
rpcs").

The rules that a family and a member are held to wherever an answer names one are the public functions
here, and a Project's listing is built from them too (`listing`).
"""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence

from themis.family_data import guest_paths, phenotype_terms
from themis.rpc import sample_metadata_pb2
from themis.services.sample_metadata import backend as backend_mod
from themis.services.sample_metadata import file_sets as file_sets_mod
from themis.services.sample_metadata import phenotype_labels

MAX_MEMBERS = 64
MAX_SAMPLES_PER_MEMBER = 8
MAX_TERMS_PER_LIST = 128
MAX_FREE_TEXT_BYTES = 4000
MAX_AGE_OF_ONSET_BYTES = 255
MAX_EXTERNAL_ID_CHARACTERS = 255
MAX_ID_BYTES = 64

_MEMBER_FAULTS = {
    backend_mod.MemberFault.UNDEFINED_SEX: 'the registry records a sex for them that is none it defines',
    backend_mod.MemberFault.UNDEFINED_AFFECTED_STATUS: (
        'the registry records an affected status for them that is none it defines'
    ),
    backend_mod.MemberFault.OUTSIDE_THE_FAMILYS_DATASET: (
        'the registry holds them in another dataset than the one it holds the family in'
    ),
    backend_mod.MemberFault.NOT_AMONG_THE_PARTICIPANTS: (
        "the registry's pedigree names them for the family, and it lists no such participant of the family"
    ),
}
_SEQUENCING_TYPE = re.compile(r'[a-z][a-z0-9_-]{0,31}')
PATH_SAFE_RULE = 'path-safe, 1 to 64 characters of [A-Za-z0-9_-]'
SEQUENCING_TYPE_RULE = '1 to 32 characters of [a-z0-9_-] that start with a letter'


def describe(
    family_id: str,
    description: backend_mod.FamilyDescription,
    *,
    labels: phenotype_labels.PhenotypeLabels,
) -> sample_metadata_pb2.DescribeFamilyResponse:
    """The answer that describes one family, each of its file sets with the guest paths of its files.

    Args:
        family_id: The registry's id for the family, which the caller has found path-safe.
        description: The family as the port answered it.
        labels: The release of the phenotype ontology that each member's terms are labelled from.

    Raises:
        file_sets_mod.RegistryFaultError: The family, a member or a file set breaks a rule the contract
            states, or the family is beyond one of the contract's bounds.
    """
    return sample_metadata_pb2.DescribeFamilyResponse(
        family_id=family_id,
        external_id=description.external_id,
        description=description.description,
        members=describe_members(family_id, description, labels=labels),
        file_sets=[
            _file_set(file_set) for file_set in file_sets_mod.family_file_sets(family_id, description.family_records())
        ],
        phenotype_ontology_release=labels.release,
    )


def clinical_record(
    family_id: str, description: backend_mod.FamilyDescription, *, labels: phenotype_labels.PhenotypeLabels
) -> sample_metadata_pb2.DescribeProjectFamilyResponse:
    """The answer that describes one family to the web tier: the family and its members, as `describe` answers them.

    It lists the family's file sets by kind and samples and carries no file of one, so a fault in a file
    of a set fails no such answer. Its members are in the order a Project's listing has them in
    (`member_order`), whichever order the port answered them in.

    Args:
        family_id: The registry's id for the family, which the caller has found path-safe.
        description: The family as the port answered it.
        labels: The release of the phenotype ontology that each member's terms are labelled from.

    Raises:
        file_sets_mod.RegistryFaultError: The family, a member, or a file set's id, kind or sample ids break
            a rule the contract states, or the family is beyond one of the contract's bounds.
    """
    members = describe_members(family_id, description, labels=labels)
    return sample_metadata_pb2.DescribeProjectFamilyResponse(
        family_id=family_id,
        external_id=description.external_id,
        description=description.description,
        members=sorted(members, key=lambda member: member_order(member.participant_id)),
        phenotype_ontology_release=labels.release,
        file_sets=[
            sample_metadata_pb2.ListedFileSet(kind=record.kind, sample_ids=record.sample_ids)
            for record in file_sets_mod.family_file_set_records(family_id, description.family_records())
        ],
    )


def describe_members(
    family_id: str, description: backend_mod.FamilyDescription, *, labels: phenotype_labels.PhenotypeLabels
) -> list[sample_metadata_pb2.Member]:
    """The members of one family as an answer carries them, the family's own fields held to the contract's rules.

    The part of a description that every answer about a family shares. Whoever calls it may then carry the
    family's id, external id and description as the port answered them.

    Args:
        family_id: The registry's id for the family, which the caller has found path-safe: a session's data
            scope lists path-safe ids alone, and a web-tier request names a family by one.
        description: The family as the port answered it.
        labels: The release of the phenotype ontology that each member's terms are labelled from.

    Raises:
        file_sets_mod.RegistryFaultError: The family or a member breaks a rule the contract states, or the
            family is beyond the contract's bound on its members.
    """
    family = family_named(family_id, description.external_id)
    if not _within(description.description, MAX_FREE_TEXT_BYTES):
        raise file_sets_mod.RegistryFaultError(f'{family}: its description is longer than {MAX_FREE_TEXT_BYTES} bytes')
    require_members_stated(family, len(description.members), description.faulty_members)
    member_ids = frozenset(member.participant_id for member in description.members)
    return [_member(family, member, member_ids, labels) for member in description.members]


def family_named(family_id: str, external_id: str) -> str:
    """The words a fault names the family `family_id` by, the family's external id held to the contract's rules.

    Args:
        family_id: The registry's id for the family, which the caller has found path-safe.
        external_id: The family's external id as the port answered it.

    Raises:
        file_sets_mod.RegistryFaultError: The external id is blank or beyond the contract's bound.
    """
    family = f'family {family_id!r}'
    if _blank(external_id):
        raise file_sets_mod.RegistryFaultError(f'{family}: the registry holds no external id for it')
    if not _characters_within(external_id, MAX_EXTERNAL_ID_CHARACTERS):
        raise file_sets_mod.RegistryFaultError(
            f'{family}: its external id is longer than {MAX_EXTERNAL_ID_CHARACTERS} characters'
        )
    return family


def require_members_stated(family: str, stated: int, faulty_members: Sequence[backend_mod.FaultyMember]) -> None:
    """Hold a family to the bound on its members, and to having none the adapter could not state.

    Args:
        family: The words a fault names the family by.
        stated: How many members the adapter stated.
        faulty_members: The participants the registry names for the family and the adapter could not state.

    Raises:
        file_sets_mod.RegistryFaultError: The family has more members than the contract's bound, or a
            faulty member, of which the first is named with what is at fault.
    """
    if stated > MAX_MEMBERS:
        raise file_sets_mod.RegistryFaultError(f'{family} has {stated} members; a family has at most {MAX_MEMBERS}')
    if faulty_members:
        faulty = faulty_members[0]
        raise file_sets_mod.RegistryFaultError(f'{_who(family, faulty.participant_id)}: {_MEMBER_FAULTS[faulty.fault]}')


def member_named(family: str, participant_id: str, external_id: str) -> str:
    """The words a fault names one member of `family` by, both of the member's ids held to the contract's rules.

    Raises:
        file_sets_mod.RegistryFaultError: The member's id is blank or beyond the contract's bound for an id,
            or their external id is blank or beyond its bound.
    """
    who = _who(family, participant_id)
    if _blank(external_id):
        raise file_sets_mod.RegistryFaultError(f'{who}: the registry holds no external id for them')
    if not _characters_within(external_id, MAX_EXTERNAL_ID_CHARACTERS):
        raise file_sets_mod.RegistryFaultError(
            f'{who}: their external id is longer than {MAX_EXTERNAL_ID_CHARACTERS} characters'
        )
    return who


def parent_in_family(parent_participant_id: str | None, member_ids: Collection[str]) -> str | None:
    """The parent an answer names for a member: the recorded one where they are a member of the family too.

    A parent who is no member of the family is not named, since naming them would describe someone outside it.
    """
    if parent_participant_id is not None and parent_participant_id in member_ids:
        return parent_participant_id
    return None


def is_sequencing_type(text: str) -> bool:
    """Whether `text` states what was sequenced in the contract's form (`SEQUENCING_TYPE_RULE`)."""
    return _SEQUENCING_TYPE.fullmatch(text) is not None


def require_sample_count(who: str, samples: int) -> None:
    """Hold a member to the contract's bound on their samples.

    Raises:
        file_sets_mod.RegistryFaultError: The member has more samples than the bound.
    """
    if samples > MAX_SAMPLES_PER_MEMBER:
        raise file_sets_mod.RegistryFaultError(
            f'{who} has {samples} samples; a member has at most {MAX_SAMPLES_PER_MEMBER}'
        )


def member_order(participant_id: str) -> tuple[int, str]:
    """The sort key of the order the web tier's answers hold a family's members in.

    A shorter id comes first and ids of one length are in code-point order, which is the order of
    their numbers for a registry that assigns numbers.
    """
    return len(participant_id), participant_id


def _member(
    family: str,
    member: backend_mod.MemberRecord,
    member_ids: Collection[str],
    labels: phenotype_labels.PhenotypeLabels,
) -> sample_metadata_pb2.Member:
    who = member_named(family, member.participant_id, member.external_id)
    _require_terms(who, 'present', member.phenotype_terms_present)
    _require_terms(who, 'absent', member.phenotype_terms_absent)
    if not _within(member.age_of_onset, MAX_AGE_OF_ONSET_BYTES):
        raise file_sets_mod.RegistryFaultError(
            f'{who}: their age of onset is longer than {MAX_AGE_OF_ONSET_BYTES} bytes'
        )
    if not _within(member.notes, MAX_FREE_TEXT_BYTES):
        raise file_sets_mod.RegistryFaultError(f'{who}: their notes are longer than {MAX_FREE_TEXT_BYTES} bytes')
    answer = sample_metadata_pb2.Member(
        participant_id=member.participant_id,
        external_id=member.external_id,
        sex=member.sex,
        affected=member.affected,
        phenotype_terms_present=member.phenotype_terms_present,
        phenotype_terms_absent=member.phenotype_terms_absent,
        age_of_onset=member.age_of_onset,
        notes=member.notes,
        samples=_samples(who, member.samples),
        phenotype_term_labels=[
            labels.label(term_id)
            for term_id in dict.fromkeys((*member.phenotype_terms_present, *member.phenotype_terms_absent))
        ],
    )
    father = parent_in_family(member.father_participant_id, member_ids)
    mother = parent_in_family(member.mother_participant_id, member_ids)
    if father is not None:
        answer.father_participant_id = father
    if mother is not None:
        answer.mother_participant_id = mother
    return answer


def _who(family: str, participant_id: str) -> str:
    """The words a fault names one member of `family` by.

    Raises:
        file_sets_mod.RegistryFaultError: The member's id is blank or beyond the contract's bound for an id.
    """
    if _blank(participant_id) or not _within(participant_id, MAX_ID_BYTES):
        raise file_sets_mod.RegistryFaultError(
            f'{family}: a member has an id that is blank or longer than {MAX_ID_BYTES} bytes'
        )
    return f'member {participant_id!r} of {family}'


def _require_terms(who: str, found: str, term_ids: Sequence[str]) -> None:
    if len(term_ids) > MAX_TERMS_PER_LIST:
        raise file_sets_mod.RegistryFaultError(
            f'{who}: {len(term_ids)} phenotype terms are recorded as {found}; a member has at most {MAX_TERMS_PER_LIST}'
        )
    if len(set(term_ids)) != len(term_ids):
        raise file_sets_mod.RegistryFaultError(f'{who}: a phenotype term is recorded as {found} more than once')
    if not all(phenotype_terms.is_term_id(term_id) for term_id in term_ids):
        raise file_sets_mod.RegistryFaultError(
            f'{who}: a phenotype term recorded as {found} is no ontology id of the form HP:0001263, '
            f'of at most {phenotype_terms.MAX_TERM_ID_CHARACTERS} characters'
        )


def _samples(who: str, samples: Sequence[backend_mod.SampleRecord]) -> list[sample_metadata_pb2.Sample]:
    require_sample_count(who, len(samples))
    for sample in samples:
        if not guest_paths.is_path_safe(sample.sample_id):
            raise file_sets_mod.RegistryFaultError(f'{who}: a sample of theirs has an id that is not {PATH_SAFE_RULE}')
        if not is_sequencing_type(sample.sequencing_type):
            raise file_sets_mod.RegistryFaultError(
                f'{who}: what was sequenced for sample {sample.sample_id!r} is not {SEQUENCING_TYPE_RULE}'
            )
    return [
        sample_metadata_pb2.Sample(sample_id=sample.sample_id, sequencing_type=sample.sequencing_type)
        for sample in samples
    ]


def _file_set(file_set: file_sets_mod.FileSet) -> sample_metadata_pb2.FileSet:
    return sample_metadata_pb2.FileSet(
        file_set_id=file_set.file_set_id,
        kind=file_set.kind,
        sample_ids=file_set.sample_ids,
        guest_files=sample_metadata_pb2.GuestFiles(
            files=[sample_metadata_pb2.GuestFile(path=file.guest_path) for file in file_set.files]
        ),
    )


def _blank(text: str) -> bool:
    return not text.strip()


def _characters_within(text: str, limit: int) -> bool:
    """Whether `text` has at most `limit` characters and is text a message can carry."""
    # A character is at most four bytes of UTF-8.
    return len(text) <= limit and _within(text, 4 * limit)


def _within(text: str, limit_bytes: int) -> bool:
    """Whether `text` is UTF-8 of at most `limit_bytes`; text that does not encode is not."""
    try:
        return len(text.encode('utf-8')) <= limit_bytes
    except UnicodeEncodeError:
        return False
