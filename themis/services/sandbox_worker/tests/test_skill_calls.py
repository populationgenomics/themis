"""Every rpc a skill names is one the guest can make.

A skill's text is the model's account of the callable surface, and nothing generated holds it to the allowlist:
a skill that names an rpc the hatch refuses, or an accessor `services` does not define, sends a session into
`PERMISSION_DENIED` or an `AttributeError` that no test here would see. A skill names an rpc bare as often as
qualified — `PollFullTexts`, `Validate` — so every capitalised token in the text is read against the name of every
rpc any `themis.rpc` contract declares, and one that is an rpc's name has to be on the generated allowlist. A token
of one word is read that way only where the skill writes it as code, in a code span or a fenced block: in prose it
is an English word, and "Commit and push" tells the agent to use git, where `Commit` is also an rpc of the session
store.

That reading passes over a name no contract declares, which is the name of an rpc that does not exist yet. An rpc is
named for what it does, a verb and its object, so a token that opens with the verb of a declared rpc and names more
than the verb is read as an rpc's name too, and it has to be declared.

A skill may name no rpc and no accessor of its own, as one that sends the agent to another skill's method does, so
what guards the patterns against matching nothing is the skills taken together.
"""

from __future__ import annotations

import importlib
import pathlib
import re

import pytest

from themis.services.sandbox_worker import _generated
from themis.services.sandbox_worker.guest import services as guest_services
from themis.services.sandbox_worker.tests import skill_markdown

_RPC_STUBS = skill_markdown.REPO_ROOT / 'themis' / 'rpc'
# An rpc name is one capitalised identifier; read every such token, and let the rpc universe decide which matter.
_CAPITALISED = re.compile(r'\b[A-Z][A-Za-z]+\b')
_ACCESSOR = re.compile(r'\bservices\.([a-z_]+)\(\)')
_HUMP = re.compile(r'[A-Z][a-z]+')
# A message is named for its rpc, with what it is at the end.
_MESSAGE_ENDINGS = ('Request', 'Response')
_SKILL_IDS = [skill.name for skill in skill_markdown.SKILLS]


def _every_rpc_name() -> set[str]:
    """The name of every method of every service any `themis.rpc` contract declares, exposed or not."""
    names: set[str] = set()
    for stub in sorted(_RPC_STUBS.glob('*_pb2.py')):
        module = importlib.import_module(f'themis.rpc.{stub.stem}')
        for service in module.DESCRIPTOR.services_by_name.values():
            names.update(service.methods_by_name)
    return names


def _exposed_rpc_names() -> set[str]:
    return {method.rsplit('/', 1)[1] for method in _generated.GUEST_METHODS}


def _humps(name: str) -> list[str]:
    return _HUMP.findall(name)


def _capitalised(skill: pathlib.Path) -> set[str]:
    return set(_CAPITALISED.findall(skill_markdown.text(skill)))


def _written_as_code(skill: pathlib.Path) -> str:
    parts: list[str] = []
    for source in skill_markdown.files(skill):
        parts.extend(block.text for block in skill_markdown.blocks(source))
        parts.extend(skill_markdown.code_spans(source))
    return '\n'.join(parts)


def _rpcs_named(skill: pathlib.Path) -> set[str]:
    as_code = set(_CAPITALISED.findall(_written_as_code(skill)))
    of_several_words = {token for token in _capitalised(skill) if len(_humps(token)) > 1}
    return (as_code | of_several_words) & _every_rpc_name()


def _named_like_an_rpc(skill: pathlib.Path) -> set[str]:
    """The tokens that open with a declared rpc's verb, name more than the verb, and are no message's name."""
    verbs = {_humps(name)[0] for name in _every_rpc_name()}
    return {
        token
        for token in _capitalised(skill)
        if len(_humps(token)) > 1
        and ''.join(_humps(token)) == token
        and _humps(token)[0] in verbs
        and not token.endswith(_MESSAGE_ENDINGS)
    }


def _accessors_named(skill: pathlib.Path) -> set[str]:
    return set(_ACCESSOR.findall(skill_markdown.text(skill)))


def test_there_is_a_skill_to_hold_to_the_surface() -> None:
    """Parametrising over an empty set skips every case below and reports green."""
    assert sorted(skill_markdown.SKILLS_DIR.glob('*/SKILL.md')), 'no agents/skills/*/SKILL.md found'


def test_the_skills_name_rpcs_and_accessors_for_the_patterns_to_find() -> None:
    """A pattern that finds nothing in any skill leaves the tests below with nothing to refuse."""
    skills = skill_markdown.SKILLS
    assert any(_rpcs_named(skill) for skill in skills), 'no skill names an rpc: the pattern or the skills have moved'
    assert any(_accessors_named(skill) for skill in skills), 'no skill names a services.<name>() accessor'
    assert any(_named_like_an_rpc(skill) for skill in skills), 'no skill has a token that reads as an rpc name'


@pytest.mark.parametrize('skill', skill_markdown.SKILLS, ids=_SKILL_IDS)
def test_every_rpc_the_skill_names_is_agent_exposed(skill: pathlib.Path) -> None:
    universe = _every_rpc_name()
    exposed = _exposed_rpc_names()
    assert universe > exposed, 'the rpc universe holds nothing beyond the exposed set, so nothing here can fail'
    unexposed = sorted(_rpcs_named(skill) - exposed)
    assert not unexposed, f'{skill.name} names rpcs the hatch does not admit: {unexposed}'


@pytest.mark.parametrize('skill', skill_markdown.SKILLS, ids=_SKILL_IDS)
def test_every_name_the_skill_gives_an_rpc_is_declared(skill: pathlib.Path) -> None:
    undeclared = sorted(_named_like_an_rpc(skill) - _every_rpc_name())
    assert not undeclared, f'{skill.name} names rpcs no contract declares: {undeclared}'


@pytest.mark.parametrize('skill', skill_markdown.SKILLS, ids=_SKILL_IDS)
def test_every_accessor_the_skill_names_is_generated(skill: pathlib.Path) -> None:
    missing = sorted(name for name in _accessors_named(skill) if not callable(getattr(guest_services, name, None)))
    assert not missing, f'{skill.name} names accessors the guest SDK does not define: {missing}'
