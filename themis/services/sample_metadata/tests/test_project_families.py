"""`ListProjectFamilies` over an in-process server as deployed: behind the gate, over the fixture registry."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Mapping, Sequence
from typing import override

import grpc
import pytest
from google.protobuf import message

from buf.validate import validate_pb2
from themis.clients.auth import claim as claim_mod
from themis.family_data import guest_paths
from themis.rpc import sample_metadata_pb2, sample_metadata_pb2_grpc
from themis.services.sample_metadata import backend as backend_mod
from themis.services.sample_metadata import file_sets, fixture, listing, servicer
from themis.services.sample_metadata.tests import harness
from themis.testing import auth as auth_fixture

_Answer = sample_metadata_pb2.ListProjectFamiliesResponse


def _list(
    backend: backend_mod.SampleMetadataBackend,
    project_id: str = harness.PROJECT,
    metadata: auth_fixture.Metadata = harness.WEB,
) -> _Answer | harness.Refusal:
    """Call `ListProjectFamilies` on `backend` behind the gate, as `metadata`'s caller."""

    async def rpc(stub: sample_metadata_pb2_grpc.SampleMetadataAsyncStub) -> _Answer:
        request = sample_metadata_pb2.ListProjectFamiliesRequest(project_id=project_id)
        return await stub.ListProjectFamilies(request, metadata=claim_mod.pairs(metadata))

    # The shared fixture's resolver: a session a caller presents resolves, to a session of another Project.
    return asyncio.run(harness.call(backend, auth_fixture.resolving_to(auth_fixture.SESSION), rpc))


def _seeded(families: Mapping[str, object], project_id: str = harness.PROJECT) -> backend_mod.SampleMetadataBackend:
    """The fixture registry whose dataset for `project_id` holds `families` and no record."""
    return fixture.backend_from_seed(harness.seed({project_id: harness.dataset(families, [])}), source='test')


def _family(external_id: str | None = 'fam-00', members: Mapping[str, object] | None = None) -> dict[str, object]:
    """A seeded family called `external_id`, of `members` or else of none."""
    return harness.family(external_id=external_id, members=members or {})


def _answered(
    backend: backend_mod.SampleMetadataBackend,
    project_id: str = harness.PROJECT,
    metadata: auth_fixture.Metadata = harness.WEB,
) -> _Answer:
    result = _list(backend, project_id, metadata)
    assert isinstance(result, _Answer), result
    return result


def _refused(
    backend: backend_mod.SampleMetadataBackend,
    project_id: str = harness.PROJECT,
    metadata: auth_fixture.Metadata = harness.WEB,
) -> harness.Refusal:
    result = _list(backend, project_id, metadata)
    assert isinstance(result, harness.Refusal), result
    return result


def _family_ids(answer: _Answer) -> list[str]:
    return [family.family_id for family in answer.families]


def _toy() -> backend_mod.SampleMetadataBackend:
    return fixture.backend_from_seed(harness.toy_seed(), source='test')


def test_the_web_tier_is_listed_each_family_by_both_ids_with_its_members() -> None:
    answer = _answered(_toy())
    assert [(family.family_id, family.external_id) for family in answer.families] == [
        ('f-7', 'fam-19'),
        ('f-8', 'fam-20'),
    ]
    child, mother, father = answer.families[0].members
    assert child == sample_metadata_pb2.ListedMember(
        participant_id='p-71',
        external_id='inst-0042',
        sex=sample_metadata_pb2.SEX_FEMALE,
        affected=sample_metadata_pb2.AFFECTED_STATUS_AFFECTED,
        father_participant_id='p-73',
        mother_participant_id='p-72',
        sequencing_types=['exome', 'genome'],
    )
    assert (mother.external_id, list(mother.sequencing_types)) == ('inst-0043', ['genome'])
    assert not mother.HasField('father_participant_id')
    assert not mother.HasField('mother_participant_id')
    # A member who was never sequenced is listed, with nothing sequenced.
    assert (father.external_id, list(father.sequencing_types)) == ('inst-0044', [])


def test_what_was_sequenced_is_each_type_once_whatever_the_number_of_samples() -> None:
    samples = {'s-1': 'genome', 's-2': 'exome', 's-3': 'genome'}
    families = {'f-1': _family(members={'p-1': harness.member(samples=samples)})}
    assert list(_answered(_seeded(families)).families[0].members[0].sequencing_types) == ['exome', 'genome']


def test_a_parent_who_is_no_member_of_the_family_is_not_named() -> None:
    families = {
        'f-1': _family(members={'p-1': harness.member(father='p-9', mother='p-2')}),
        'f-2': _family(members={'p-9': harness.member(), 'p-2': harness.member()}),
    }
    child = _answered(_seeded(families)).families[0].members[0]
    assert not child.HasField('father_participant_id')
    assert not child.HasField('mother_participant_id')


def test_a_family_with_no_member_is_listed_with_none() -> None:
    answer = _answered(_seeded({'f-1': _family('fam-01')}))
    assert [(family.external_id, len(family.members)) for family in answer.families] == [('fam-01', 0)]


def test_a_project_whose_dataset_holds_no_family_is_answered_empty() -> None:
    assert _answered(_seeded({})) == _Answer()


def test_a_listing_holds_the_families_of_the_project_asked_for_and_of_no_other() -> None:
    other = harness.dataset({'f-9': _family('fam-90')}, [])
    backend = fixture.backend_from_seed(
        harness.seed({harness.PROJECT: harness.toy_dataset(), 'ds-b': other}), source='test'
    )
    assert _family_ids(_answered(backend)) == ['f-7', 'f-8']
    assert _family_ids(_answered(backend, 'ds-b')) == ['f-9']


def _listed(
    family_id: str,
    project_id: str = harness.PROJECT,
    *participant_ids: str,
    faulty_members: Sequence[backend_mod.FaultyMember] = (),
) -> backend_mod.ListedFamily:
    members = tuple(
        backend_mod.ListedMember(
            participant_id=participant_id,
            external_id=f'inst-of-{participant_id}',
            sex=sample_metadata_pb2.SEX_UNKNOWN,
            affected=sample_metadata_pb2.AFFECTED_STATUS_UNKNOWN,
            father_participant_id=None,
            mother_participant_id=None,
            sequencing_types=(),
        )
        for participant_id in participant_ids
    )
    return backend_mod.ListedFamily(
        family_id=family_id,
        project_id=project_id,
        external_id=f'fam-of-{family_id}',
        members=members,
        faulty_members=tuple(faulty_members),
    )


class _ListingOnly(backend_mod.SampleMetadataBackend):
    """The base of a test's backend that is asked to list a Project's families, and nothing else."""

    @override
    async def describe_family(self, project_id: str, family_id: str) -> backend_mod.FamilyDescription | None:
        raise AssertionError('this test describes no family')

    @override
    async def list_family_file_locations(
        self, project_id: str, family_ids: Sequence[str]
    ) -> dict[str, backend_mod.FamilyRecords]:
        raise AssertionError('this test binds no files')


class _Listing(_ListingOnly):
    """Lists `families` whatever it is asked."""

    def __init__(self, families: Sequence[backend_mod.ListedFamily]) -> None:
        self._families = list(families)

    @override
    async def list_project_families(self, project_id: str) -> list[backend_mod.ListedFamily]:
        return self._families


def test_a_family_an_adapter_lists_from_another_project_is_no_family_of_the_listing() -> None:
    backend = _Listing([_listed('f-1'), _listed('f-9', 'ds-b')])
    assert _family_ids(_answered(backend)) == ['f-1']


@pytest.mark.parametrize(
    ('families', 'stated'),
    [
        pytest.param([_listed('f-1'), _listed('f-1')], "family 'f-1' twice", id='a-family-twice'),
        pytest.param(
            [_listed('f-1', harness.PROJECT, 'p-1', 'p-1')], "one member twice for family 'f-1'", id='a-member-twice'
        ),
        pytest.param(
            [
                _listed(
                    'f-1',
                    harness.PROJECT,
                    'p-1',
                    faulty_members=[backend_mod.FaultyMember('p-1', backend_mod.MemberFault.UNDEFINED_SEX)],
                )
            ],
            "one member twice for family 'f-1'",
            id='a-member-stated-and-faulty',
        ),
        pytest.param(
            [_listed('not safe/1'), _listed('not safe/1')],
            'a family whose id is not path-safe twice',
            id='an-id-that-is-not-path-safe',
        ),
    ],
)
def test_what_an_adapter_lists_twice_is_internal_and_no_fault_of_the_registry(
    families: Sequence[backend_mod.ListedFamily], stated: str
) -> None:
    refusal = _refused(_Listing(families))
    assert refusal.code is grpc.StatusCode.INTERNAL
    assert stated in refusal.details
    assert 'not safe/1' not in refusal.details


@pytest.mark.parametrize(
    ('metadata', 'code'),
    [
        pytest.param(auth_fixture.AGENT, grpc.StatusCode.PERMISSION_DENIED, id='the-agent-through-the-hatch'),
        pytest.param(auth_fixture.WORKER, grpc.StatusCode.PERMISSION_DENIED, id='the-worker-as-itself'),
        pytest.param((), grpc.StatusCode.UNAUTHENTICATED, id='no-caller'),
    ],
)
def test_no_caller_on_the_agent_path_is_admitted(metadata: auth_fixture.Metadata, code: grpc.StatusCode) -> None:
    # Each presents a session that resolves, so what refuses it is the rpc's admission and nothing else.
    assert _refused(_toy(), metadata=metadata).code is code


@pytest.mark.parametrize(
    'metadata',
    [
        pytest.param(harness.WEB, id='the-web-tier'),
        pytest.param(harness.OPERATOR, id='the-operator'),
    ],
)
def test_the_web_tier_and_the_operator_are_answered_with_no_session(metadata: auth_fixture.Metadata) -> None:
    assert _family_ids(_answered(_toy(), metadata=metadata)) == ['f-7', 'f-8']


def test_a_session_the_call_carries_does_not_decide_the_project() -> None:
    # The shared fixture resolves this token to a session of another Project.
    assert auth_fixture.SESSION.project.id != harness.PROJECT
    assert _family_ids(_answered(_toy(), metadata=auth_fixture.WEB_WITH_SESSION)) == ['f-7', 'f-8']


@pytest.mark.parametrize(
    ('project_id', 'stated'),
    [
        pytest.param('', 'a Project id is non-blank', id='no-project'),
        pytest.param(' \t', 'a Project id is non-blank', id='a-blank-project'),
        pytest.param('p' * 256, 'at most 255 characters', id='an-over-long-project'),
    ],
)
def test_a_malformed_request_is_invalid_argument_and_says_how(project_id: str, stated: str) -> None:
    refusal = _refused(_toy(), project_id)
    assert refusal.code is grpc.StatusCode.INVALID_ARGUMENT
    assert stated in refusal.details


def test_a_project_the_registry_holds_no_dataset_for_is_not_found() -> None:
    refusal = _refused(_toy(), 'ds-unseeded')
    assert refusal.code is grpc.StatusCode.NOT_FOUND
    assert 'ds-unseeded' not in refusal.details


def test_a_project_id_of_255_characters_is_asked_about() -> None:
    # One character short of the request's bound, so the registry is asked and holds no such dataset.
    assert _refused(_toy(), 'p' * 255).code is grpc.StatusCode.NOT_FOUND


def test_a_family_s_members_are_listed_in_the_order_its_clinical_record_has_them_in() -> None:
    # Neither the seed nor a registry orders a family's members, so both answers state one order.
    members = {participant_id: harness.member() for participant_id in ('p-10', 'p-9', 'p-100', 'p-2')}
    backend = _seeded({'f-1': _family('fam-01', members)})
    listed = [member.participant_id for member in _answered(backend).families[0].members]
    assert listed == ['p-2', 'p-9', 'p-10', 'p-100']
    described = harness.describe_for_the_web(backend, harness.PROJECT, 'f-1')
    assert isinstance(described, sample_metadata_pb2.DescribeProjectFamilyResponse), described
    assert [member.participant_id for member in described.members] == listed


def _one(family: object, family_id: str = 'f-1') -> backend_mod.SampleMetadataBackend:
    """The fixture registry whose listing holds the clean family `f-0` and then `family`."""
    return _seeded({'f-0': _family('fam-00'), family_id: family})


def _with_member(participant_id: str = 'p-1', **stated: object) -> object:
    return _family('fam-01', {participant_id: {**harness.member('inst-0001'), **stated}})


_SECRET = 'not-to-be-repeated'


@pytest.mark.parametrize(
    ('backend', 'named'),
    [
        pytest.param(
            _one(_family(None)),
            "family 'f-1': the registry holds no external id for it",
            id='family-without-an-external-id',
        ),
        pytest.param(
            _one(_family(' \n')),
            "family 'f-1': the registry holds no external id for it",
            id='family-with-a-blank-external-id',
        ),
        pytest.param(
            _one(_family(_SECRET + 'x' * 256)),
            "family 'f-1': its external id is longer than 255 characters",
            id='family-external-id-too-long',
        ),
        pytest.param(
            _one(_family(_SECRET), family_id='not safe/1'),
            "a family's id is not path-safe",
            id='family-id-not-path-safe',
        ),
        pytest.param(
            _one(_family('fam-01', {f'p-{number}': harness.member(_SECRET) for number in range(65)})),
            "family 'f-1' has 65 members; a family has at most 64",
            id='family-of-65-members',
        ),
        pytest.param(
            _one(_with_member(external_id=None)),
            "member 'p-1' of family 'f-1': the registry holds no external id for them",
            id='member-without-an-external-id',
        ),
        pytest.param(
            _one(_with_member(external_id=_SECRET + 'x' * 256)),
            "member 'p-1' of family 'f-1': their external id is longer than 255 characters",
            id='member-external-id-too-long',
        ),
        pytest.param(
            _one(_with_member(participant_id=_SECRET + 'p' * 64)),
            "family 'f-1': a member has an id that is blank or longer than 64 bytes",
            id='member-id-too-long',
        ),
        pytest.param(
            _one(_with_member(participant_id=' ')),
            "family 'f-1': a member has an id that is blank or longer than 64 bytes",
            id='member-id-blank',
        ),
        pytest.param(
            _one(_with_member(samples={'s-1': 'Whole Genome ' + _SECRET})),
            "member 'p-1' of family 'f-1': what was sequenced for a sample of theirs is not",
            id='sequencing-type-not-of-the-contract-s-form',
        ),
        pytest.param(
            _one(_with_member(samples={f's-{number}': f'type-{number}' for number in range(9)})),
            "member 'p-1' of family 'f-1' has 9 samples; a member has at most 8",
            id='nine-samples-of-nine-types',
        ),
        pytest.param(
            _one(_with_member(samples={f's-{number}': 'genome' for number in range(9)})),
            "member 'p-1' of family 'f-1' has 9 samples; a member has at most 8",
            id='nine-samples-of-one-type',
        ),
    ],
)
def test_one_faulty_record_fails_the_listing_of_its_whole_project_and_is_named_by_the_registry_s_id(
    backend: backend_mod.SampleMetadataBackend, named: str
) -> None:
    refusal = _refused(backend)
    assert refusal.code is grpc.StatusCode.FAILED_PRECONDITION
    assert named in refusal.details
    # No value of a record is repeated: no external id, and no id that is not path-safe.
    assert _SECRET not in refusal.details
    assert 'not safe/1' not in refusal.details


@pytest.mark.parametrize('fault', list(backend_mod.MemberFault), ids=lambda fault: fault.value)
def test_a_member_the_adapter_states_as_faulty_fails_the_listing_and_is_named(fault: backend_mod.MemberFault) -> None:
    faulty = _listed('f-2', harness.PROJECT, 'p-1', faulty_members=[backend_mod.FaultyMember('p-2', fault)])
    refusal = _refused(_Listing([_listed('f-1', harness.PROJECT, 'p-0'), faulty]))
    assert refusal.code is grpc.StatusCode.FAILED_PRECONDITION
    assert refusal.details.startswith("member 'p-2' of family 'f-2': ")


def test_a_family_of_64_members_each_sequenced_eight_ways_is_listed() -> None:
    samples = {f's-{number}': f'type-{number}' for number in range(8)}
    members = {
        f'p-{member}': harness.member(samples={f'{sample}-{member}': kind for sample, kind in samples.items()})
        for member in range(64)
    }
    answer = _answered(_seeded({'f-1': _family('fam-01', members)}))
    assert len(answer.families[0].members) == 64
    assert all(len(member.sequencing_types) == 8 for member in answer.families[0].members)


def test_an_external_id_of_255_characters_is_listed_whatever_their_width() -> None:
    wide = '\N{CJK UNIFIED IDEOGRAPH-5BB6}' * 255
    answer = _answered(_seeded({'f-1': _family(wide, {'p-1': harness.member(wide)})}))
    assert answer.families[0].external_id == wide
    assert answer.families[0].members[0].external_id == wide


def _trios(count: int, *, external_id_width: int = 0) -> dict[str, object]:
    """`count` families of three, a child and both parents, their external ids padded to `external_id_width`."""
    families: dict[str, object] = {}
    for number in range(count):
        child, mother, father = (f'p-{number}-{place}' for place in range(3))
        families[f'f-{number}'] = _family(
            f'fam-{number}'.ljust(external_id_width, 'x'),
            {
                child: harness.member(
                    f'inst-{number}-0'.ljust(external_id_width, 'x'),
                    father=father,
                    mother=mother,
                    samples={f's-{number}-0': 'genome'},
                ),
                mother: harness.member(f'inst-{number}-1'.ljust(external_id_width, 'x')),
                father: harness.member(f'inst-{number}-2'.ljust(external_id_width, 'x')),
            },
        )
    return families


def test_a_project_at_both_ceilings_of_count_is_listed_whole() -> None:
    answer = _answered(_seeded(_trios(listing.MAX_FAMILIES)))
    assert len(answer.families) == listing.MAX_FAMILIES
    assert sum(len(family.members) for family in answer.families) == listing.MAX_MEMBERS_PER_LISTING
    assert answer.ByteSize() <= listing.MAX_LISTING_BYTES


def test_a_project_of_one_family_past_the_ceiling_is_failed_precondition_and_never_listed_in_part() -> None:
    families = {f'f-{number}': _family(f'fam-{number}') for number in range(listing.MAX_FAMILIES + 1)}
    refusal = _refused(_seeded(families))
    assert refusal.code is grpc.StatusCode.FAILED_PRECONDITION
    assert '10001 families; a listing holds at most 10000' in refusal.details


def test_a_project_of_one_member_past_the_ceiling_is_failed_precondition() -> None:
    families = _trios(listing.MAX_FAMILIES)
    families['f-0'] = _family('fam-0', {f'p-0-{place}': harness.member(f'inst-0-{place}') for place in range(4)})
    refusal = _refused(_seeded(families))
    assert refusal.code is grpc.StatusCode.FAILED_PRECONDITION
    assert '30001 members; a listing holds at most 30000' in refusal.details


def test_a_listing_within_both_counts_and_past_the_ceiling_in_bytes_is_failed_precondition() -> None:
    # External ids at their longest make a listing several times the size its counts suggest.
    refusal = _refused(_seeded(_trios(5000, external_id_width=255)))
    assert refusal.code is grpc.StatusCode.FAILED_PRECONDITION
    assert f'bytes as encoded; a listing has at most {listing.MAX_LISTING_BYTES}' in refusal.details


# The contract's bound on a listing as encoded, written out so that the constant is held to it.
_FOUR_MEBIBYTES = 4_194_304


def _wide_family(number: int, widths: Sequence[int], own_width: int = 255) -> backend_mod.ListedFamily:
    """A family with a member for each of `widths`; each external id has as many characters as its width says."""
    members = tuple(
        backend_mod.ListedMember(
            participant_id=f'p-{number:04d}-{place:02d}',
            external_id='x' * width,
            sex=sample_metadata_pb2.SEX_UNKNOWN,
            affected=sample_metadata_pb2.AFFECTED_STATUS_UNKNOWN,
            father_participant_id=None,
            mother_participant_id=None,
            sequencing_types=(),
        )
        for place, width in enumerate(widths)
    )
    return backend_mod.ListedFamily(
        family_id=f'f-{number:04d}',
        project_id=harness.PROJECT,
        external_id='x' * own_width,
        members=members,
        faulty_members=(),
    )


def _encoded(families: Sequence[backend_mod.ListedFamily]) -> int:
    return listing.listing(families).ByteSize()


def _family_encoding_to(number: int, size: int) -> backend_mod.ListedFamily:
    """A family that adds exactly `size` bytes to a listing."""
    for full in range(64):
        for own_width in (255, 254):
            smallest = _encoded([_wide_family(number, [*[255] * full, 1], own_width)])
            largest = _encoded([_wide_family(number, [*[255] * full, 255], own_width)])
            if not smallest <= size <= largest:
                continue
            for width in range(1, 256):
                family = _wide_family(number, [*[255] * full, width], own_width)
                if _encoded([family]) == size:
                    return family
    raise AssertionError(f'no family adds {size} bytes to a listing')


def test_a_listing_of_exactly_the_ceiling_in_bytes_is_listed_and_one_byte_more_is_not() -> None:
    each = _encoded([_wide_family(0, [255] * 20)])
    count = _FOUR_MEBIBYTES // each - 1
    families = [_wide_family(number, [255] * 20) for number in range(count)]
    rest = _FOUR_MEBIBYTES - _encoded(families)
    assert _encoded([*families, _family_encoding_to(count, rest)]) == _FOUR_MEBIBYTES
    with pytest.raises(file_sets.RegistryFaultError, match='4194305 bytes as encoded; a listing has at most 4194304'):
        listing.listing([*families, _family_encoding_to(count, rest + 1)])


@pytest.mark.parametrize(
    ('request_type', 'field'),
    [
        pytest.param(sample_metadata_pb2.DescribeProjectFamilyRequest, 'family_id', id='the-family-of-a-record'),
        pytest.param(sample_metadata_pb2.ResolveProjectSampleReadsRequest, 'family_id', id='the-family-of-reads'),
        pytest.param(sample_metadata_pb2.ResolveProjectSampleReadsRequest, 'sample_id', id='the-sample-of-reads'),
    ],
)
def test_the_rule_a_request_message_carries_is_the_one_the_service_holds_a_request_to(
    request_type: type[message.Message], field: str
) -> None:
    # The web tier checks a request against this rule before it sends one, so that the service refuses none.
    named = request_type.DESCRIPTOR.fields_by_name[field]
    # grpcio-tools types the extension as a bare FieldDescriptor, not the handle Extensions[] expects.
    pattern = named.GetOptions().Extensions[validate_pb2.field].string.pattern  # pyright: ignore[reportArgumentType]
    ids = ['f-7', 'F_7', 'f' * 64, '', 'f' * 65, 'f 7', 'f-7\n', 'f/7', 'fä', *harness.SEPARATORS_PYTHON_STRIPS]
    assert [re.fullmatch(pattern, ident) is not None for ident in ids] == [
        guest_paths.is_path_safe(ident) for ident in ids
    ]
    assert guest_paths.is_path_safe('f-7')
    assert not guest_paths.is_path_safe('f 7')


class _Unreachable(_ListingOnly):
    @override
    async def list_project_families(self, project_id: str) -> list[backend_mod.ListedFamily]:
        raise backend_mod.RegistryUnavailableError('registry.internal.example refused token abc123')


def test_a_registry_that_gives_no_usable_answer_is_unavailable_and_its_detail_goes_to_the_log_alone(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.ERROR, logger=servicer.__name__):
        refusal = _refused(_Unreachable())
    assert refusal.code is grpc.StatusCode.UNAVAILABLE
    assert refusal.details == 'the sample registry gave no usable answer'
    assert 'registry.internal.example refused token abc123' in caplog.text
