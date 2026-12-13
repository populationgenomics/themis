"""The bring-up's targeted `up`s name resources the program declares; a renamed one would target nothing."""

from __future__ import annotations

import pytest

from themis_infra import capture
from tools import bring_up

_DEV = bring_up.Environment(
    project='cpg-themis-dev',
    stack='dev',
    region='australia-southeast1',
    pulumi_project='themis',
    acl_secret='projects/cpg-themis-dev/secrets/acl',  # noqa: S106 — the secret's name, not its value
)


def _real(urn: str) -> str:
    # Under mocks a top-level resource's type chain starts with the stack's own type; a real URN omits it.
    return urn.replace('::pulumi:pulumi:Stack$', '::')


def _matches(target: str, urn: str) -> bool:
    # A target ending in `**` names everything under its type chain, the way `pulumi up --target` reads it.
    return urn.startswith(target.removesuffix('**')) if target.endswith('**') else urn == target


@pytest.mark.parametrize('target', [*bring_up.first_targets(_DEV), *bring_up.refresh_targets(_DEV)])
def test_every_target_names_a_resource_the_program_declares(program: capture.Capture, target: str) -> None:
    assert any(_matches(target, _real(urn)) for urn in program.resources), target


def test_the_bucket_the_bring_up_looks_for_placed_objects_in_is_the_program_s_resources_bucket(
    program: capture.Capture,
) -> None:
    buckets = {str(bucket.state['name']) for bucket in capture.of_type(program, 'gcp:storage/bucket:Bucket')}
    assert _DEV.resources_bucket in buckets


def test_the_refresh_the_bring_up_runs_is_the_program_s_refresh_job(program: capture.Capture) -> None:
    jobs = capture.of_type(program, 'gcp:cloudrunv2/job:Job')
    assert jobs
    assert bring_up.REFRESH_JOB in {job.state['name'] for job in jobs}


@pytest.mark.parametrize('target', bring_up.first_targets(_DEV))
def test_every_first_target_comes_with_its_parent(target: str) -> None:
    # On a fresh stack, a targeted `up` refuses a resource whose parent component it does not also create.
    chain = capture.urn_type_chain(target)
    targeted = [other.removesuffix('**') for other in bring_up.first_targets(_DEV) if other != target]
    assert len(chain) == 1 or '$'.join(chain[:-1]) in {'$'.join(capture.urn_type_chain(t)) for t in targeted}, target
