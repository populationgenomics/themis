"""The invariant the stored-session type keeps, whichever adapter builds one and whatever its source handed over."""

from __future__ import annotations

import pytest

from themis.rpc import auth_pb2
from themis.services.auth import backend as auth_backend

_Interval = auth_pb2.ClinVarMask.Interval

_A_MASK = auth_pb2.ClinVarMask(
    small_variants=[_Interval(chromosome='chr2', start=5200, end=5200)],
    structural_variants=[_Interval(chromosome='chr2', start=90000, end=94999)],
)


def _stored(
    *, scope_family_ids: object = (), clinvar_mask: object = auth_pb2.ClinVarMask()
) -> auth_backend.StoredSession:
    # Typed as an adapter's source types them, which is not at all.
    return auth_backend.StoredSession(
        analysis_id='an_1',
        project_id='asd',
        scope_family_ids=scope_family_ids,  # pyright: ignore[reportArgumentType]
        clinvar_mask=clinvar_mask,  # pyright: ignore[reportArgumentType]
    )


@pytest.mark.parametrize('scope_family_ids', [(), ('fam-9',), ('fam-9', 'fam-8')])
@pytest.mark.parametrize('clinvar_mask', [auth_pb2.ClinVarMask(), _A_MASK], ids=['the empty mask', 'a mask'])
def test_a_valid_data_scope_and_a_valid_clinvar_mask_each_empty_or_not_are_held(
    scope_family_ids: tuple[str, ...], clinvar_mask: auth_pb2.ClinVarMask
) -> None:
    stored = _stored(scope_family_ids=scope_family_ids, clinvar_mask=clinvar_mask)
    assert (stored.scope_family_ids, stored.clinvar_mask) == (scope_family_ids, clinvar_mask)


def test_a_record_that_states_no_data_scope_is_malformed_and_not_read_as_the_empty_scope() -> None:
    with pytest.raises(auth_backend.MalformedSessionError, match=r'Analysis an_1 .*states no data scope'):
        _stored(scope_family_ids=None)


@pytest.mark.parametrize(
    ('scope_family_ids', 'fault'),
    [
        (('fam-9', ''), 'not path-safe'),
        (('fam-9', ' \t'), 'not path-safe'),
        (('fam-9', '../fam-8'), 'not path-safe'),
        (('fam-9', 'f' * 65), 'not path-safe'),
        (('fam-9', None), 'not path-safe'),
        (('fam-9', ('fam-8',)), 'not path-safe'),
        (('fam-9', 'fam-8', 'fam-9'), 'lists a family twice'),
        ('fam-9', 'not a list of family ids'),
        (['fam-9'], 'not a list of family ids'),
        ({'fam-9': 'fam-9'}, 'not a list of family ids'),
    ],
)
def test_a_data_scope_no_session_may_hold_is_a_malformed_record_naming_its_analysis_and_no_id(
    scope_family_ids: object, fault: str
) -> None:
    with pytest.raises(auth_backend.MalformedSessionError, match=rf'Analysis an_1 .*{fault}') as refused:
        _stored(scope_family_ids=scope_family_ids)
    assert 'fam-9' not in str(refused.value)


def test_a_record_that_states_no_clinvar_mask_is_malformed_and_not_read_as_the_empty_mask() -> None:
    with pytest.raises(auth_backend.MalformedSessionError, match=r'Analysis an_1 .*states no ClinVar mask'):
        _stored(clinvar_mask=None)


@pytest.mark.parametrize(
    'clinvar_mask',
    [b'', _A_MASK.SerializeToString(), {'small_variants': []}, auth_pb2.DataScope()],
    ids=['zero bytes', 'serialized bytes', 'a dict', 'another message'],
)
def test_a_clinvar_mask_that_is_no_message_of_its_type_is_a_malformed_record(clinvar_mask: object) -> None:
    with pytest.raises(auth_backend.MalformedSessionError, match=r'Analysis an_1 .*not a ClinVarMask message'):
        _stored(clinvar_mask=clinvar_mask)


@pytest.mark.parametrize('mask_list', ['small_variants', 'structural_variants'])
@pytest.mark.parametrize(
    ('entries', 'fault'),
    [
        ([_Interval(chromosome='chr2', start=5200777, end=5200776)], 'whose start lies after its end'),
        ([_Interval(chromosome='chr2', start=0, end=5200777)], 'starts before base 1'),
        ([_Interval(chromosome='chr23', start=5200777, end=5200777)], 'chromosome that GRCh38 does not name'),
        ([_Interval(chromosome='2', start=5200777, end=5200777)], 'chromosome that GRCh38 does not name'),
        ([_Interval(chromosome='chr2\n', start=5200777, end=5200777)], 'chromosome that GRCh38 does not name'),
        ([_Interval(start=5200777, end=5200777)], 'chromosome that GRCh38 does not name'),
        ([_Interval(chromosome='chr2', start=5200777, end=5200777)] * 257, 'lists more than 256'),
    ],
)
def test_a_clinvar_mask_no_session_may_carry_is_a_malformed_record_naming_its_analysis_and_no_entry(
    mask_list: str, entries: list[auth_pb2.ClinVarMask.Interval], fault: str
) -> None:
    clinvar_mask = auth_pb2.ClinVarMask(**{mask_list: entries})
    with pytest.raises(auth_backend.MalformedSessionError, match=rf'Analysis an_1 .*{fault}') as refused:
        _stored(clinvar_mask=clinvar_mask)
    assert '5200777' not in str(refused.value)
    assert 'chr2' not in str(refused.value)


def test_a_clinvar_mask_at_its_bounds_is_held() -> None:
    entries = [_Interval(chromosome='chrM', start=1, end=2**32 - 1)] * 256
    clinvar_mask = auth_pb2.ClinVarMask(small_variants=entries, structural_variants=entries)
    assert _stored(clinvar_mask=clinvar_mask).clinvar_mask == clinvar_mask


@pytest.mark.parametrize('clinvar_mask', [auth_pb2.ClinVarMask(), _A_MASK], ids=['the empty mask', 'a mask'])
def test_a_stored_mask_is_read_back_from_the_bytes_of_its_message(clinvar_mask: auth_pb2.ClinVarMask) -> None:
    assert auth_backend.parse_stored_clinvar_mask('an_1', clinvar_mask.SerializeToString()) == clinvar_mask


def test_zero_stored_bytes_are_the_empty_mask() -> None:
    assert auth_backend.parse_stored_clinvar_mask('an_1', b'') == auth_pb2.ClinVarMask()


def _with_an_unknown_field_in_its_entry() -> bytes:
    entry = _Interval(chromosome='chr2', start=5200, end=5200).SerializeToString() + b'\x20\x01'
    return b'\x0a' + bytes([len(entry)]) + entry


@pytest.mark.parametrize(
    ('stored', 'fault'),
    [
        (None, 'states no ClinVar mask'),
        ('', 'not stored as bytes'),
        (_A_MASK, 'not stored as bytes'),
        (bytearray(), 'not stored as bytes'),
        (b'\xff\xff', 'does not parse'),
        (_A_MASK.SerializeToString()[:-1], 'does not parse'),
        # field 3 of the mask, and field 4 of an entry: neither is declared
        (b'\x18\x01', 'holds a field the contract lacks'),
        (_with_an_unknown_field_in_its_entry(), 'holds a field the contract lacks'),
    ],
)
def test_stored_bytes_that_are_no_mask_of_the_contract_are_a_malformed_record_and_never_the_empty_mask(
    stored: object, fault: str
) -> None:
    with pytest.raises(auth_backend.MalformedSessionError, match=rf'Analysis an_1 .*{fault}') as refused:
        auth_backend.parse_stored_clinvar_mask('an_1', stored)
    assert '5200' not in str(refused.value)
