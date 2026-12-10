"""The rules on a create's data scope, mask, model choice and family inputs, as protovalidate reads them in Python.

A Python client validates the request before it sends it, and the web tier validates it again in
TypeScript (apps/web/src/server/rpc/handler.test.ts). The two runtimes evaluate one set of rules, so
each has to be shown to accept and refuse the same values.
"""

from __future__ import annotations

from typing import cast

import protovalidate
import pytest
from google.protobuf import message
from google.protobuf.internal import containers

from buf.validate import validate_pb2
from themis.services.sample_metadata import description
from themis.workbench.models import workbench_pb2


def _violated_rules(request: workbench_pb2.CreateAnalysisRequest) -> list[str]:
    return [violation.proto.rule_id for violation in protovalidate.collect_violations(request)]


def _request() -> workbench_pb2.CreateAnalysisRequest:
    return workbench_pb2.CreateAnalysisRequest(
        project_id='validation',
        inputs=workbench_pb2.AnalysisInputs(free_form=workbench_pb2.FreeFormInputs(prompt='Summarise the cohort.')),
    )


_MASK_LISTS = ['small_variants', 'structural_variants']


def _entries(
    request: workbench_pb2.CreateAnalysisRequest, mask_list: str
) -> containers.RepeatedCompositeFieldContainer[workbench_pb2.ClinVarMask.Interval]:
    return getattr(request.clinvar_mask, mask_list)


@pytest.mark.parametrize('mask_list', _MASK_LISTS)
@pytest.mark.parametrize(
    'chromosome',
    ['', '2', 'chr0', 'chr02', 'chr23', 'CHR2', 'chrx', 'chrMT', 'chrUn', 'chr2 ', 'chr2\n', 'chr2:5200'],
)
def test_an_entry_on_a_chromosome_the_reference_genome_lacks_is_rejected_by_the_name_rule(
    mask_list: str, chromosome: str
) -> None:
    request = _request()
    _entries(request, mask_list).add(chromosome=chromosome, start=5200, end=5200)
    assert _violated_rules(request) == ['string.pattern']


@pytest.mark.parametrize('chromosome', [*(f'chr{number}' for number in range(1, 23)), 'chrX', 'chrY', 'chrM'])
def test_an_entry_on_a_chromosome_of_the_reference_genome_breaks_no_rule(chromosome: str) -> None:
    request = _request()
    request.clinvar_mask.small_variants.add(chromosome=chromosome, start=5200, end=5200)
    assert _violated_rules(request) == []


@pytest.mark.parametrize('mask_list', _MASK_LISTS)
@pytest.mark.parametrize(
    ('start', 'end', 'rule'),
    [
        (0, 0, 'uint32.gte'),
        (0, 5200, 'uint32.gte'),
        (5201, 5200, 'clinvar_mask.interval.start_not_after_end'),
        (5200, 0, 'clinvar_mask.interval.start_not_after_end'),
    ],
)
def test_an_entry_that_starts_before_base_1_or_after_its_end_is_rejected_by_its_rule(
    mask_list: str, start: int, end: int, rule: str
) -> None:
    request = _request()
    _entries(request, mask_list).add(chromosome='chr2', start=start, end=end)
    assert _violated_rules(request) == [rule]


# The last one lies beyond the end of every chromosome: such an entry hides nothing and breaks no rule.
@pytest.mark.parametrize(('start', 'end'), [(1, 1), (5200, 5200), (5310, 5312), (90000, 94999), (1, 2**32 - 1)])
def test_an_entry_from_base_1_on_that_does_not_end_before_its_start_breaks_no_rule(start: int, end: int) -> None:
    request = _request()
    request.clinvar_mask.small_variants.add(chromosome='chr2', start=start, end=end)
    request.clinvar_mask.structural_variants.add(chromosome='chr2', start=start, end=end)
    assert _violated_rules(request) == []


@pytest.mark.parametrize('mask_list', _MASK_LISTS)
def test_a_mask_list_of_more_than_256_entries_is_rejected_by_its_bound(mask_list: str) -> None:
    request = _request()
    for position in range(1, 258):
        _entries(request, mask_list).add(chromosome='chr2', start=position, end=position)
    assert _violated_rules(request) == ['repeated.max_items']


def test_a_mask_at_its_upper_bounds_breaks_no_rule() -> None:
    request = _request()
    for position in range(1, 257):
        request.clinvar_mask.small_variants.add(chromosome='chr2', start=position, end=position)
        request.clinvar_mask.structural_variants.add(chromosome='chrX', start=position, end=position + 4999)
    assert _violated_rules(request) == []


def test_a_mask_with_no_entry_breaks_no_rule() -> None:
    request = _request()
    request.clinvar_mask.SetInParent()
    assert _violated_rules(request) == []


@pytest.mark.parametrize(
    ('family_ids', 'rule'),
    [
        ([f'f-{index}' for index in range(257)], 'repeated.max_items'),
        (['f-1', 'f-1'], 'repeated.unique'),
    ],
)
def test_a_malformed_data_scope_is_rejected_by_its_rule(family_ids: list[str], rule: str) -> None:
    request = _request()
    request.data_scope.family_ids.extend(family_ids)
    assert _violated_rules(request) == [rule]


@pytest.mark.parametrize(
    'family_id',
    [
        '',
        '  ',
        '\u00a0\u2003',
        'f 7',
        'f-7 ',
        'f-7\n',
        'f\x007',
        'f\t7',
        'f/7',
        '.',
        '..',
        'f.7',
        'famille-é',
        'f' * 65,
    ],
)
def test_a_family_id_that_is_not_path_safe_is_rejected_by_the_grammar(family_id: str) -> None:
    request = _request()
    request.data_scope.family_ids.append(family_id)
    assert _violated_rules(request) == ['string.pattern']


@pytest.mark.parametrize('family_id', ['7', 'f-7', 'F_7', 'fam-0042_a', '-', '_', 'f' * 64])
def test_a_path_safe_family_id_breaks_no_rule(family_id: str) -> None:
    request = _request()
    request.data_scope.family_ids.append(family_id)
    assert _violated_rules(request) == []


def test_a_data_scope_at_its_upper_bounds_breaks_no_rule() -> None:
    request = _request()
    request.data_scope.family_ids.extend(f'{index:f>64}' for index in range(256))
    assert _violated_rules(request) == []


def test_a_data_scope_that_lists_no_family_breaks_no_rule_and_is_stated() -> None:
    request = _request()
    request.data_scope.SetInParent()
    assert _violated_rules(request) == []
    # Stated and empty is another request than one that states no scope and gets the scenario's default.
    sent = workbench_pb2.CreateAnalysisRequest.FromString(request.SerializeToString())
    assert sent.HasField('data_scope')
    assert not _request().HasField('data_scope')


@pytest.mark.parametrize('model_id', ['', '  ', '\n\t'])
def test_a_blank_model_id_is_rejected(model_id: str) -> None:
    """A set field is checked even where it holds the empty string, so the default model has one form: unset."""
    request = _request()
    request.model_id = model_id
    assert _violated_rules(request) == ['model_id.non_blank']


def test_a_model_id_past_its_bound_is_rejected() -> None:
    request = _request()
    request.model_id = 'm' * 256
    assert _violated_rules(request) == ['string.max_len']


@pytest.mark.parametrize('model_id', ['model-a', 'Model A/β', 'é' * 255, '\U00010348' * 255])
def test_a_model_id_within_its_bound_breaks_no_rule(model_id: str) -> None:
    """The bound counts characters, and the rules hold no grammar of a provider's ids."""
    request = _request()
    request.model_id = model_id
    assert _violated_rules(request) == []


@pytest.mark.parametrize('number', [6, 99])
def test_an_effort_level_the_contract_does_not_define_is_rejected(number: int) -> None:
    request = _request()
    # A client built from a later contract sends such a number in the binary encoding, which
    # tools/web_app.py uses. Proto3 JSON sends a level by its name.
    request.effort = cast('workbench_pb2.Effort', number)
    received = workbench_pb2.CreateAnalysisRequest.FromString(request.SerializeToString())
    assert _violated_rules(received) == ['enum.defined_only']


@pytest.mark.parametrize('effort', [workbench_pb2.EFFORT_UNSPECIFIED, workbench_pb2.EFFORT_XHIGH])
def test_an_effort_level_the_contract_defines_breaks_no_rule(effort: workbench_pb2.Effort) -> None:
    request = _request()
    request.effort = effort
    assert _violated_rules(request) == []


def _case_analysis_request(family_id: str) -> workbench_pb2.CreateAnalysisRequest:
    return workbench_pb2.CreateAnalysisRequest(
        project_id='validation',
        inputs=workbench_pb2.AnalysisInputs(case_analysis=workbench_pb2.CaseAnalysisInputs(family_id=family_id)),
    )


def _field_rules(message_type: type[message.Message], field: str) -> validate_pb2.FieldRules:
    options = message_type.DESCRIPTOR.fields_by_name[field].GetOptions()
    # grpcio-tools types the extension as a bare FieldDescriptor, not the handle Extensions[] expects.
    return options.Extensions[validate_pb2.field]  # pyright: ignore[reportArgumentType]


def test_a_case_analysis_holds_its_family_id_to_the_rule_of_a_family_id_in_a_scope() -> None:
    """A proto option cannot refer to another field's, so the rule is written twice and compared here."""
    in_inputs = _field_rules(workbench_pb2.CaseAnalysisInputs, 'family_id')
    in_scope = _field_rules(workbench_pb2.DataScope, 'family_ids').repeated.items
    assert in_inputs.string.pattern
    assert in_inputs == in_scope


@pytest.mark.parametrize('family_id', ['', '  ', 'f 7', 'f\x007', 'f/7', '..', 'famille-é', 'f' * 65])
def test_a_case_analysis_of_a_family_id_that_is_not_path_safe_is_rejected(family_id: str) -> None:
    assert _violated_rules(_case_analysis_request(family_id)) == ['string.pattern']


@pytest.mark.parametrize('family_id', ['7', 'f-7', 'F_7', 'f' * 64])
def test_a_case_analysis_of_a_path_safe_family_id_breaks_no_rule(family_id: str) -> None:
    assert _violated_rules(_case_analysis_request(family_id)) == []


def _case_analysis_request_with_body(kickoff_body: str) -> workbench_pb2.CreateAnalysisRequest:
    request = _case_analysis_request('f-7')
    request.inputs.case_analysis.kickoff_body = kickoff_body
    return request


@pytest.mark.parametrize('kickoff_body', ['', '  ', '\n\t'])
def test_a_case_analysis_of_a_blank_kickoff_body_is_rejected(kickoff_body: str) -> None:
    """A set field is checked even where it holds the empty string, so the default body has one form: unset."""
    assert _violated_rules(_case_analysis_request_with_body(kickoff_body)) == ['kickoff_body.non_blank']


def test_a_case_analysis_of_a_kickoff_body_past_its_bound_is_rejected() -> None:
    assert _violated_rules(_case_analysis_request_with_body('x' * 10_001)) == ['string.max_len']


@pytest.mark.parametrize(
    'kickoff_body', ['Search the mitochondrial genome only.', 'First paragraph.\n\nSecond paragraph.', 'x' * 10_000]
)
def test_a_case_analysis_of_a_kickoff_body_within_its_bound_breaks_no_rule(kickoff_body: str) -> None:
    assert _violated_rules(_case_analysis_request_with_body(kickoff_body)) == []


def _case_analysis_request_with_external_id(family_external_id: str) -> workbench_pb2.CreateAnalysisRequest:
    request = _case_analysis_request('f-7')
    request.inputs.case_analysis.family_external_id = family_external_id
    return request


def test_a_case_analysis_bounds_its_external_id_as_the_sample_metadata_service_bounds_one() -> None:
    """The service refuses to answer a longer external id, so every one it can answer can be stored."""
    in_inputs = _field_rules(workbench_pb2.CaseAnalysisInputs, 'family_external_id')
    assert in_inputs.string.max_len == description.MAX_EXTERNAL_ID_CHARACTERS


@pytest.mark.parametrize('family_external_id', ['', '  ', '\n\t'])
def test_a_case_analysis_of_a_blank_external_id_is_rejected(family_external_id: str) -> None:
    """A set field is checked even where it holds the empty string, so no external id has one form: unset."""
    assert _violated_rules(_case_analysis_request_with_external_id(family_external_id)) == [
        'family_external_id.non_blank'
    ]


def test_a_case_analysis_of_an_external_id_past_its_bound_is_rejected() -> None:
    assert _violated_rules(_case_analysis_request_with_external_id('x' * 256)) == ['string.max_len']


@pytest.mark.parametrize('family_external_id', ['fam-19', 'Fam 19/β', '..', 'é' * 255])
def test_a_case_analysis_of_an_external_id_within_its_bound_breaks_no_rule(family_external_id: str) -> None:
    """The bound counts characters, and an external id need not be path-safe."""
    assert _violated_rules(_case_analysis_request_with_external_id(family_external_id)) == []
