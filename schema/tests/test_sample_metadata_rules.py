"""The rules on a request for a sample's read files, as protovalidate reads them in Python.

The web tier checks the request before it sends it, and the sample metadata service refuses the same values with
INVALID_ARGUMENT.
"""

from __future__ import annotations

import protovalidate
import pytest

from themis.rpc import sample_metadata_pb2

_NOT_PATH_SAFE = ['', ' ', 'f 7', 'f/7', '../f-7', 'f.7', 'f-7\n', 'fé', 'f' * 65]
_PATH_SAFE = ['7', 'f-7', 'F_7', 'S-0042_a', '-', '_', 'f' * 64]


def _violated_rules(request: sample_metadata_pb2.ResolveProjectSampleReadsRequest) -> list[str]:
    return [violation.proto.rule_id for violation in protovalidate.collect_violations(request)]


@pytest.mark.parametrize('family_id', _NOT_PATH_SAFE)
def test_a_family_id_that_is_not_path_safe_is_rejected_by_the_grammar(family_id: str) -> None:
    request = sample_metadata_pb2.ResolveProjectSampleReadsRequest(
        project_id='validation', family_id=family_id, sample_id='S-01'
    )
    assert _violated_rules(request) == ['string.pattern']


@pytest.mark.parametrize('sample_id', _NOT_PATH_SAFE)
def test_a_sample_id_that_is_not_path_safe_is_rejected_by_the_grammar(sample_id: str) -> None:
    request = sample_metadata_pb2.ResolveProjectSampleReadsRequest(
        project_id='validation', family_id='f-7', sample_id=sample_id
    )
    assert _violated_rules(request) == ['string.pattern']


@pytest.mark.parametrize('path_safe', _PATH_SAFE)
def test_a_request_of_path_safe_ids_breaks_no_rule(path_safe: str) -> None:
    request = sample_metadata_pb2.ResolveProjectSampleReadsRequest(
        project_id='validation', family_id=path_safe, sample_id=path_safe
    )
    assert _violated_rules(request) == []
