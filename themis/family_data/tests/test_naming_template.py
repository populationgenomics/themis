"""A naming template: a Project's name at the site, and the Project a name belongs to."""

from __future__ import annotations

import pytest

from themis.family_data import naming_template

_TEMPLATES = [
    pytest.param('{project}-test', id='suffix'),
    pytest.param('gs://example-{project}-test', id='prefix-and-suffix'),
    pytest.param('{project}', id='bare'),
]


@pytest.mark.parametrize(
    ('template', 'name'),
    [
        ('{project}-test', 'ds-a-test'),
        ('gs://example-{project}-test', 'gs://example-ds-a-test'),
        ('{project}', 'ds-a'),
    ],
)
def test_a_template_names_a_project_by_filling_its_placeholder(template: str, name: str) -> None:
    assert naming_template.NamingTemplate.parse(template).name_of('ds-a') == name


@pytest.mark.parametrize('template', _TEMPLATES)
@pytest.mark.parametrize('project_id', ['ds-a', 'ds-a-test', 'x', '{project}'])
def test_a_name_reads_back_to_the_project_it_was_made_for(template: str, project_id: str) -> None:
    parsed = naming_template.NamingTemplate.parse(template)
    assert parsed.project_of(parsed.name_of(project_id)) == project_id


@pytest.mark.parametrize(
    'name',
    [
        pytest.param('ds-a', id='no-suffix'),
        pytest.param('ds-a-main', id='another-tier'),
        pytest.param('-test', id='no-project'),
        pytest.param('', id='empty'),
        pytest.param('ds-a-test ', id='trailing-space'),
    ],
)
def test_a_name_the_template_yields_for_no_project_belongs_to_none(name: str) -> None:
    assert naming_template.NamingTemplate.parse('{project}-test').project_of(name) is None


def test_a_name_shorter_than_the_text_around_the_placeholder_belongs_to_no_project() -> None:
    # `aba` starts with `ab` and ends with `ba`, and leaves nothing between them.
    assert naming_template.NamingTemplate.parse('ab{project}ba').project_of('aba') is None


@pytest.mark.parametrize(
    'template',
    [
        pytest.param('ds-a-test', id='no-placeholder'),
        pytest.param('', id='empty'),
        pytest.param('{project}-{project}', id='twice'),
        pytest.param('{Project}-test', id='other-spelling'),
        pytest.param('<project>-test', id='other-brackets'),
    ],
)
def test_a_template_without_exactly_one_placeholder_is_refused(template: str) -> None:
    with pytest.raises(ValueError, match='exactly once') as refusal:
        naming_template.NamingTemplate.parse(template)
    if template:
        assert template not in str(refusal.value)


def test_an_empty_project_id_names_nothing() -> None:
    with pytest.raises(ValueError, match='empty'):
        naming_template.NamingTemplate.parse('{project}-test').name_of('')
