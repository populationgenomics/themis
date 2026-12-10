"""A round's records are read back field by field, and anything but what the loop wrote is refused."""

from __future__ import annotations

import dataclasses
import json
import pathlib

import pytest

from tools.run_review import rounds

SETTINGS = rounds.Settings(
    gcp_project='cpg-themis-dev',
    service_account='themis-clu@cpg-themis-dev.iam.gserviceaccount.com',
    web_origin='https://app.example.org',
    workbench_project='prj_1',
    deadline_seconds=7200,
    settle_seconds=180,
    prepared_at='2026-10-05T09:30:00+00:00',
    scenario=rounds.CASE_ANALYSIS,
)


def test_the_settings_survive_the_round_record(tmp_path: pathlib.Path) -> None:
    rounds.create(tmp_path, SETTINGS)
    assert rounds.settings(tmp_path) == SETTINGS


def test_a_round_record_that_states_no_scenario_is_a_round_of_variant_classification(tmp_path: pathlib.Path) -> None:
    document = dataclasses.asdict(SETTINGS)
    del document['scenario']
    (tmp_path / rounds.ROUND_RECORD).write_text(json.dumps(document), 'utf-8')
    assert rounds.settings(tmp_path).scenario == rounds.VARIANT_CLASSIFICATION


@pytest.mark.parametrize('scenario', ['scenario_of_another_harness', ''])
def test_a_round_written_for_a_scenario_the_harness_does_not_have_is_refused_by_the_scenario_s_name(
    tmp_path: pathlib.Path, scenario: str
) -> None:
    document = {**dataclasses.asdict(SETTINGS), 'scenario': scenario}
    (tmp_path / rounds.ROUND_RECORD).write_text(json.dumps(document), 'utf-8')
    with pytest.raises(rounds.OtherScenarioError) as refused:
        rounds.settings(tmp_path)
    assert str(tmp_path / rounds.ROUND_RECORD) in str(refused.value)
    assert f'the scenario {scenario!r}' in str(refused.value)


def test_a_round_record_whose_scenario_is_no_name_is_refused(tmp_path: pathlib.Path) -> None:
    document = {**dataclasses.asdict(SETTINGS), 'scenario': None}
    (tmp_path / rounds.ROUND_RECORD).write_text(json.dumps(document), 'utf-8')
    with pytest.raises(rounds.RoundError, match='`scenario` is a string'):
        rounds.settings(tmp_path)


def test_settings_are_not_made_for_a_scenario_the_loop_does_not_run() -> None:
    with pytest.raises(rounds.RoundError, match='a round holds runs of one of'):
        dataclasses.replace(SETTINGS, scenario='scenario_of_another_harness')


@pytest.mark.parametrize(
    'name',
    ['', '.', '..', 'a/b', '/a', rounds.ROUND_RECORD, '.run.lock', '.hidden', 'x' * 256, 'é' * 128],
    ids=[
        'empty',
        'dot',
        'dots',
        'a path',
        'absolute',
        "the round's record",
        'the lock',
        'hidden',
        'long',
        'long bytes',
    ],
)
def test_a_name_that_cannot_be_one_directory_of_a_round_is_refused(tmp_path: pathlib.Path, name: str) -> None:
    with pytest.raises(rounds.RoundError, match=r'instance id .* cannot name a directory of a round'):
        rounds.run_parent(tmp_path, name, 'instance id')


@pytest.mark.parametrize('name', ['v1', 'instance-a', 'two words', 'x' * 255, 'round.json.bak'])
def test_a_name_of_one_file_name_is_a_directory_of_the_round(tmp_path: pathlib.Path, name: str) -> None:
    assert rounds.run_parent(tmp_path, name, 'instance id') == tmp_path / name


@pytest.mark.parametrize(
    ('change', 'reason'),
    [
        ({'deadline_seconds': '7200'}, '`deadline_seconds` is an integer'),
        ({'deadline_seconds': True}, '`deadline_seconds` is an integer'),
        ({'web_origin': None}, '`web_origin` is a string'),
        ({'written_by_a_newer_harness': 1}, 'fields this harness does not read'),
    ],
    ids=['string for integer', 'bool for integer', 'null for string', 'unknown field'],
)
def test_a_round_record_of_another_shape_is_refused(
    tmp_path: pathlib.Path, change: dict[str, object], reason: str
) -> None:
    (tmp_path / rounds.ROUND_RECORD).write_text(json.dumps({**dataclasses.asdict(SETTINGS), **change}), 'utf-8')
    with pytest.raises(rounds.RoundError, match=reason):
        rounds.settings(tmp_path)


def test_a_round_record_missing_a_field_is_refused(tmp_path: pathlib.Path) -> None:
    document = dataclasses.asdict(SETTINGS)
    del document['settle_seconds']
    (tmp_path / rounds.ROUND_RECORD).write_text(json.dumps(document), 'utf-8')
    with pytest.raises(rounds.RoundError, match='has no `settle_seconds`'):
        rounds.settings(tmp_path)


def test_a_record_that_is_not_an_object_is_refused(tmp_path: pathlib.Path) -> None:
    (tmp_path / rounds.ROUND_RECORD).write_text('[1, 2]', 'utf-8')
    with pytest.raises(rounds.RoundError, match='is not a JSON object'):
        rounds.settings(tmp_path)
