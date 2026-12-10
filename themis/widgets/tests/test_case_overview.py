"""The rules on a case overview, as protovalidate's Python runtime reads them.

The widget helper, the working-document linter and the push hook validate the record here, through the asset
module, and the browser validates it again in TypeScript (apps/web/src/widgets/case-overview.test.ts). Both suites
read the cases in apps/web/src/widgets/case-overview-cases.test-support.json, which `case_overview_case_source` holds
and `case_files` writes, so the two runtimes are shown to accept and refuse the same records.
"""

from __future__ import annotations

import json

import protovalidate
import pytest
from google.protobuf import any_pb2, json_format

from themis.widgets import asset
from themis.widgets.models import case_overview_pb2
from themis.widgets.tests import case_files

_FILE = json.loads(case_files.CASE_OVERVIEW_CASES.read_text('utf-8'))
_CASES = _FILE['cases']


def _record(stated: dict[str, object]) -> case_overview_pb2.CaseOverview:
    return json_format.ParseDict(stated, case_overview_pb2.CaseOverview())


@pytest.mark.parametrize(
    ('stated', 'rules'),
    [(case['record'], case['rules']) for case in _CASES],
    ids=[case['name'] for case in _CASES],
)
def test_a_record_breaks_exactly_the_rules_its_case_names(stated: dict[str, object], rules: list[str]) -> None:
    violated = sorted(violation.proto.rule_id for violation in protovalidate.collect_violations(_record(stated)))
    assert violated == rules


def test_the_cases_hold_records_that_are_accepted_and_ones_that_are_refused() -> None:
    assert any(case['rules'] for case in _CASES)
    assert any(not case['rules'] for case in _CASES)


def test_a_record_s_json_form_keeps_the_field_names_and_leaves_unset_fields_out() -> None:
    record = _record(_FILE['json_form'])
    assert json_format.MessageToDict(record, preserving_proto_field_name=True) == _FILE['json_form']


@pytest.mark.parametrize(
    ('stated', 'rules'),
    [(case['record'], case['rules']) for case in _CASES],
    ids=[case['name'] for case in _CASES],
)
def test_the_asset_module_writes_and_reads_exactly_the_records_that_break_no_rule(
    stated: dict[str, object], rules: list[str]
) -> None:
    record = _record(stated)
    wrapped = any_pb2.Any()
    wrapped.Pack(record)
    if rules:
        with pytest.raises(asset.AssetError, match='fails its rules'):
            asset.encode(record)
        with pytest.raises(asset.AssetError, match='fails its rules'):
            asset.decode(wrapped.SerializeToString())
    else:
        assert asset.decode(asset.encode(record)) == record
