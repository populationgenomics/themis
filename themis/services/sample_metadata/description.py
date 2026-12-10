"""A family's description: the answer of `DescribeFamily`, built from the port's records under the contract's rules.

The one implementation of the rules `schema/proto/themis/rpc/sample_metadata.proto` states for a family
and its members, over the port's types and so the same whichever adapter answered. The file sets are
`file_sets`'s. An answer carries the fields listed here and nothing else the
registry holds (`docs/design/family-data.md` §"What crosses to the agent"). A record, id or value that
breaks a rule is a fault in the registry, raised and never dropped or cut to fit.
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
_PATH_SAFE_RULE = 'path-safe, 1 to 64 characters of [A-Za-z0-9_-]'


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
    if not guest_paths.is_path_safe(family_id):
        raise file_sets_mod.RegistryFaultError(f"the family's id is not {_PATH_SAFE_RULE}")
    family = f'family {family_id!r}'
    if _blank(description.external_id):
        raise file_sets_mod.RegistryFaultError(f'{family}: the registry holds no external id for it')
    if not _characters_within(description.external_id, MAX_EXTERNAL_ID_CHARACTERS):
        raise file_sets_mod.RegistryFaultError(
            f'{family}: its external id is longer than {MAX_EXTERNAL_ID_CHARACTERS} characters'
        )
    if not _within(description.description, MAX_FREE_TEXT_BYTES):
        raise file_sets_mod.RegistryFaultError(f'{family}: its description is longer than {MAX_FREE_TEXT_BYTES} bytes')
    if len(description.members) > MAX_MEMBERS:
        raise file_sets_mod.RegistryFaultError(
            f'{family} has {len(description.members)} members; a family has at most {MAX_MEMBERS}'
        )
    if description.faulty_members:
        faulty = description.faulty_members[0]
        raise file_sets_mod.RegistryFaultError(f'{_who(family, faulty.participant_id)}: {_MEMBER_FAULTS[faulty.fault]}')
    member_ids = frozenset(member.participant_id for member in description.members)
    return sample_metadata_pb2.DescribeFamilyResponse(
        family_id=family_id,
        external_id=description.external_id,
        description=description.description,
        members=[_member(family, member, member_ids, labels) for member in description.members],
        file_sets=[
            _file_set(file_set) for file_set in file_sets_mod.family_file_sets(family_id, description.family_records())
        ],
        phenotype_ontology_release=labels.release,
    )


def _member(
    family: str,
    member: backend_mod.MemberRecord,
    member_ids: Collection[str],
    labels: phenotype_labels.PhenotypeLabels,
) -> sample_metadata_pb2.Member:
    who = _who(family, member.participant_id)
    if _blank(member.external_id):
        raise file_sets_mod.RegistryFaultError(f'{who}: the registry holds no external id for them')
    if not _characters_within(member.external_id, MAX_EXTERNAL_ID_CHARACTERS):
        raise file_sets_mod.RegistryFaultError(
            f'{who}: their external id is longer than {MAX_EXTERNAL_ID_CHARACTERS} characters'
        )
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
    # A parent who is no member of the family is not named: naming them would describe someone outside it.
    father, mother = member.father_participant_id, member.mother_participant_id
    if father is not None and father in member_ids:
        answer.father_participant_id = father
    if mother is not None and mother in member_ids:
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
    if len(samples) > MAX_SAMPLES_PER_MEMBER:
        raise file_sets_mod.RegistryFaultError(
            f'{who} has {len(samples)} samples; a member has at most {MAX_SAMPLES_PER_MEMBER}'
        )
    for sample in samples:
        if not guest_paths.is_path_safe(sample.sample_id):
            raise file_sets_mod.RegistryFaultError(f'{who}: a sample of theirs has an id that is not {_PATH_SAFE_RULE}')
        if _SEQUENCING_TYPE.fullmatch(sample.sequencing_type) is None:
            raise file_sets_mod.RegistryFaultError(
                f'{who}: what was sequenced for sample {sample.sample_id!r} is not 1 to 32 characters of '
                '[a-z0-9_-] that start with a letter'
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
