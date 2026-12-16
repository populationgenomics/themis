"""`.github/images.json` is the single declaration of the service image set.

`deploy.yml` builds and pushes from it, and no other workflow builds an image. The deploy
does not notice an entry that is missing or names the wrong `env`: an unlisted Dockerfile
is simply never built, and a misspelt `env` leaves the real override unset, which the
Pulumi program resolves to the service's live image — a green deploy of the previous
commit either way. These tests are the only thing that fails on that.

An image whose Dockerfile copies from a named build context declares the context under
`contexts`, and the deploy gives the build a directory for each (`tools/image_bake.py`).
"""

from __future__ import annotations

import json
import pathlib
import re
import subprocess
import tomllib

from tools import image_bake

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
_IMAGES_JSON = _REPO_ROOT / '.github' / 'images.json'
_INFRA_MAIN = _REPO_ROOT / 'infra' / '__main__.py'
_IMAGE_ENV = re.compile(r'THEMIS_[A-Z0-9_]+_IMAGE')
_PYPROJECT = _REPO_ROOT / 'pyproject.toml'
_SYNC_GROUP = re.compile(r'--group\s+([\w-]+)')
_STAGE = re.compile(r'^FROM\s+\S+\s+AS\s+(\S+)', re.IGNORECASE | re.MULTILINE)
# What a `COPY --from=` or a `RUN --mount=…,from=` names: a stage of the Dockerfile, or a named build context.
_COPIED_FROM = re.compile(r'\bfrom=([^\s,]+)')
# An `ARG` without a default.
_REQUIRED_ARG = re.compile(r'^ARG\s+([A-Za-z_][A-Za-z0-9_]*)\s*$', re.MULTILINE)

# `images.json` declares the *service* image set: every entry carries the Pulumi override
# the program reads, which is what `test_declared_envs_are_the_overrides_the_program_reads`
# pins. Images under `tools/` are operator tooling with no deployed service behind them —
# the Dataflow worker reaches its job through `--sdk-image`, not an override — so they have
# no env to declare and are built out of band. Images under `themis/testing/` are built by the
# tests that start them.
_UNDEPLOYED_PREFIXES = ('tools/', 'themis/testing/')

# The runtimes an entry may declare. `test_image_contents.py` decides whether to walk an image's
# imports from this key rather than inferring it from the Dockerfile, so a missing or misspelt one
# has to fail here: inference that finds nothing to walk reads as a skip, and a skipped image is an
# unchecked image. Teaching that file a new runtime is what earns an addition here.
_RUNTIMES = frozenset({'bun', 'python'})


def _declared() -> list[dict[str, str]]:
    return json.loads(_IMAGES_JSON.read_text('utf-8'))


def _tracked_dockerfiles() -> set[str]:
    listed = subprocess.run(
        ['git', 'ls-files', '*Dockerfile'],  # noqa: S607
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return {f for f in listed.stdout.split() if not f.startswith(_UNDEPLOYED_PREFIXES)}


def test_every_tracked_dockerfile_is_declared() -> None:
    declared = {entry['file'] for entry in _declared()}
    assert declared, 'images.json declares no images'
    assert declared == _tracked_dockerfiles()


def test_declared_envs_are_the_overrides_the_program_reads() -> None:
    # The program names each override once, as a module constant; an entry whose `env`
    # is not among them silently deploys the live image instead of the one just built.
    assert {entry['env'] for entry in _declared()} == set(_IMAGE_ENV.findall(_INFRA_MAIN.read_text('utf-8')))


def test_declared_build_inputs_exist() -> None:
    for entry in _declared():
        assert (_REPO_ROOT / entry['file']).is_file(), entry['file']
        assert (_REPO_ROOT / entry['context']).is_dir(), entry['context']


def test_declared_dependency_groups_exist() -> None:
    # A Dockerfile's `uv sync --group` names a dependency group; an undeclared one fails the build,
    # and nothing before the merge builds an image: the deploy's build is the first. A renamed group
    # is exactly the miss this catches.
    groups = set(tomllib.loads(_PYPROJECT.read_text('utf-8'))['dependency-groups'])
    assert groups, 'pyproject declares no dependency groups'
    for entry in _declared():
        named = _SYNC_GROUP.findall((_REPO_ROOT / entry['file']).read_text('utf-8'))
        unknown = sorted(set(named) - groups)
        assert not unknown, f'{entry["file"]} syncs undeclared group(s) {unknown}'


def _named_build_contexts(dockerfile: str) -> list[str]:
    """The names a Dockerfile copies from that are no stage of its own."""
    text = (_REPO_ROOT / dockerfile).read_text('utf-8')
    instructions = [line for line in text.splitlines() if not line.lstrip().startswith('#')]
    copied_from = {name for line in instructions for name in _COPIED_FROM.findall(line)}
    return sorted(copied_from - set(_STAGE.findall(text)))


def test_every_image_declares_the_named_build_contexts_its_dockerfile_copies_from() -> None:
    # The deploy gives the build a directory only for a context an entry declares, and a build whose
    # Dockerfile copies from a name it was not given fails at the deploy.
    declared = {
        str(pathlib.PurePosixPath(spec.context) / spec.dockerfile_in_context): sorted(spec.contexts)
        for spec in image_bake.parse_manifest(_declared())
    }
    assert declared == {file: _named_build_contexts(file) for file in declared}
    assert declared['themis/services/spliceai2_model/Dockerfile'] == ['weights']


def _required_build_arguments(dockerfile: str) -> list[str]:
    """The build arguments a Dockerfile declares without a default, which a build has to be given."""
    return _REQUIRED_ARG.findall((_REPO_ROOT / dockerfile).read_text('utf-8'))


def test_every_image_declares_the_commit_argument_its_dockerfile_takes() -> None:
    # The deploy gives a build the commit only under the name an entry declares. A Dockerfile whose argument
    # is not declared is built without it, and the worker's then fails at the step that reads the commit.
    declared = {
        str(pathlib.PurePosixPath(spec.context) / spec.dockerfile_in_context): spec.commit_arg
        for spec in image_bake.parse_manifest(_declared())
    }
    taken = {file: _required_build_arguments(file) for file in declared}
    assert {file: [arg] if arg is not None else [] for file, arg in declared.items()} == taken
    assert declared['themis/services/sandbox_worker/Dockerfile'] == 'THEMIS_IMAGE_COMMIT'


def test_every_declared_runtime_is_one_the_image_tests_know() -> None:
    declared = {entry['name']: entry.get('runtime') for entry in _declared()}
    assert declared, 'images.json declares no images'
    unknown = sorted(name for name, runtime in declared.items() if runtime not in _RUNTIMES)
    assert not unknown, f'entries whose runtime is missing or unknown: {unknown}'


def test_image_names_are_unique() -> None:
    # The name is the Artifact Registry repository path, so a duplicate would have two
    # services overwriting each other's tag at the same commit.
    names = [entry['name'] for entry in _declared()]
    assert len(names) == len(set(names))


def test_declared_entries_satisfy_bake_constraints() -> None:
    # `parse_manifest` enforces that no service image uses the `cache-` package prefix (which the
    # registry's cleanup policy sweeps) and that every Dockerfile sits inside its build context.
    specs = image_bake.parse_manifest(_declared())
    assert [spec.name for spec in specs] == [entry['name'] for entry in _declared()]
