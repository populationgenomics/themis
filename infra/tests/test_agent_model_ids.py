"""The web service reads the ids of the models a deployment offers from the stack's secret, and it alone may.

The list is confidential stack config (docs/design/deployment.md, "State, secrets and confidential configuration"):
the program writes it to Secret Manager, and the web service's container reads it there as an environment variable.
"""

from __future__ import annotations

from themis_infra import capture

_SERVICE_TYPE = 'gcp:cloudrunv2/service:Service'
_SECRET_TYPE = 'gcp:secretmanager/secret:Secret'  # noqa: S105 — a type token
_SECRET_VERSION_TYPE = 'gcp:secretmanager/secretVersion:SecretVersion'  # noqa: S105 — a type token
_SECRET_BINDING_PREFIX = 'gcp:secretmanager/'  # noqa: S105 — a type token's prefix
_SECRET_ID = 'anthropic-agent-model-ids'  # noqa: S105 — the secret's name, not its value


def _service(program: capture.Capture, name: str) -> capture.Registration:
    [service] = [service for service in capture.of_type(program, _SERVICE_TYPE) if service.state['name'] == name]
    return service


def _secret_reference(service: capture.Registration, variable: str) -> dict[str, object]:
    """The secret and the version that an environment variable of a service's container carries."""
    [env] = [
        env
        for container in service.state['template']['containers']
        for env in container['envs']
        if env['name'] == variable
    ]
    assert 'value' not in env, f'{variable} is a plain value in the template'
    return env['valueSource']['secretKeyRef']


def _version(program: capture.Capture) -> capture.Registration:
    """The one version the stack writes of the model ids' secret."""
    [secret] = [s for s in capture.of_type(program, _SECRET_TYPE) if s.state['secretId'] == _SECRET_ID]
    [version] = [v for v in capture.of_type(program, _SECRET_VERSION_TYPE) if v.state['secret'] == secret.id]
    return version


def _bindings(program: capture.Capture) -> list[capture.Binding]:
    """Every IAM binding on the model ids' secret itself."""
    return [b for b in program.bindings if b.type_.startswith(_SECRET_BINDING_PREFIX) and b.target == _SECRET_ID]


def test_the_web_service_reads_the_model_ids_from_the_secret_at_its_latest_version(program: capture.Capture) -> None:
    # A reference to one numbered version would break every earlier revision once a changed list destroys that
    # version: traffic shifted back to such a revision could start no instance.
    reference = _secret_reference(_service(program, 'themis-web'), 'THEMIS_ANTHROPIC_AGENT_MODEL_IDS')
    assert reference == {'secret': _SECRET_ID, 'version': 'latest'}


def test_the_web_service_template_carries_the_number_of_the_version_the_stack_wrote(program: capture.Capture) -> None:
    # `latest` alone leaves the template as it was when the list changes, and the running instances on the old list.
    # A changed list is a new version with a new number, so the template changes and Cloud Run makes a revision.
    carried = capture.env_values(_service(program, 'themis-web'))['THEMIS_ANTHROPIC_AGENT_MODEL_IDS_VERSION']
    assert carried == _version(program).state['version']


def test_only_the_web_service_account_may_read_the_model_ids(program: capture.Capture) -> None:
    holders = [(binding.capability, binding.member) for binding in _bindings(program)]
    assert holders == [('SecretReader', f'serviceAccount:themis-web@{program.project}.iam.gserviceaccount.com')]


def test_the_web_service_is_made_after_the_version_and_the_grant_its_revision_reads_under(
    program: capture.Capture,
) -> None:
    # Cloud Run reads the secret as it makes a revision, and refuses the revision when it cannot.
    [grant] = _bindings(program)
    needed = {_version(program).urn, grant.urn}
    assert needed <= program.dependencies[_service(program, 'themis-web').urn]


def test_the_model_ids_leave_the_stack_as_a_secret_output(program: capture.Capture) -> None:
    # Pulumi prints a plain output in the log of every update, and the deploy's Pulumi step masks only secret ones.
    assert program.outputs['anthropic_agent_model_ids'] is True
