"""The SpliceAI2 model service: where it runs, what it runs on, who reaches it and what it reaches.

The program holds the image's settings and its time bounds as copies, because the Pulumi runtime cannot import the
service. These tests hold each copy to the image's own code and to the reference manifest.
"""

from __future__ import annotations

import urllib.parse

import pytest

from themis.services.evidence import serving as evidence_serving
from themis.services.spliceai2_model import __main__ as service_main
from themis.services.spliceai2_model import live, reference
from themis_infra import capture, spliceai2
from tools.resources import manifest

_QUOTA_PREFERENCE_TYPE = 'gcp:cloudquota/sQuotaPreference:SQuotaPreference'
_API_TYPE = 'gcp:projects/service:Service'
_SERVICE_TYPE = 'gcp:cloudrunv2/service:Service'
_RECORD_TYPE = 'gcp:dns/recordSet:RecordSet'
_SERVICE = 'themis-spliceai2-model'
_EVIDENCE = 'themis-evidence'
_AUDIENCE = 'THEMIS_ID_TOKEN_AUDIENCE'
# Neither the stack files' model region nor the environment's own, so a resource placed in either fails here.
_MODEL_REGION = 'europe-west4'
# Cloud Run's floor for an instance with an L4 GPU.
_L4_MIN_CPU = 4
_L4_MIN_MEMORY_GIB = 16


@pytest.fixture(scope='module')
def elsewhere() -> capture.Capture:
    """Dev's program with the model in `_MODEL_REGION`."""
    return capture.capture_program_in_a_child('dev', {'themis:spliceai2ModelRegion': _MODEL_REGION})


def _service(program: capture.Capture, name: str = _SERVICE) -> capture.Registration:
    (service,) = [s for s in capture.of_type(program, _SERVICE_TYPE) if s.state['name'] == name]
    return service


def _account(program: capture.Capture, name: str = _SERVICE) -> str:
    """The IAM member the service `name` runs as."""
    (workload,) = [w for w in program.workloads if w.kind == 'service' and w.name == name]
    return f'serviceAccount:{workload.service_account}'


def test_the_gpu_quota_is_requested_in_the_model_s_region(elsewhere: capture.Capture) -> None:
    (preference,) = capture.of_type(elsewhere, _QUOTA_PREFERENCE_TYPE)
    assert preference.state['dimensions'] == {'region': _MODEL_REGION}
    assert preference.state['quotaConfig']['preferredValue'] == str(spliceai2.GPUS)


def test_the_program_enables_the_api_that_takes_a_quota_request(program: capture.Capture) -> None:
    enabled = {api.state['service'] for api in capture.of_type(program, _API_TYPE)}
    assert 'cloudquotas.googleapis.com' in enabled


def test_the_service_runs_in_the_model_s_region(elsewhere: capture.Capture) -> None:
    assert _service(elsewhere).state['location'] == _MODEL_REGION


def test_the_service_checks_the_audience_of_the_url_it_is_served_at_in_the_model_s_region(
    elsewhere: capture.Capture,
) -> None:
    audience = capture.env_values(_service(elsewhere))[_AUDIENCE]
    assert isinstance(audience, str)
    assert audience in _service(elsewhere).state['urls']
    assert f'.{_MODEL_REGION}.run.app' in audience


def test_the_evidence_service_is_handed_the_service_s_url(elsewhere: capture.Capture) -> None:
    # The evidence service mints its ID token for the URL it is handed, and the model service refuses a token of
    # another audience.
    handed = capture.env_values(_service(elsewhere, _EVIDENCE))['THEMIS_SPLICEAI2_MODEL_URL']
    assert handed == capture.env_values(_service(elsewhere))[_AUDIENCE]


def test_the_services_network_answers_the_service_s_host_before_the_evidence_service_starts(
    elsewhere: capture.Capture,
) -> None:
    # Without the record the host keeps its public answer, and Cloud Run refuses the call as not internal.
    audience = capture.env_values(_service(elsewhere))[_AUDIENCE]
    host = f'{urllib.parse.urlsplit(str(audience)).hostname}.'
    (record,) = [r for r in capture.of_type(elsewhere, _RECORD_TYPE) if r.state['name'] == host]
    assert record.urn in elsewhere.dependencies[_service(elsewhere, _EVIDENCE).urn]


def _invokers(program: capture.Capture) -> list[capture.Binding]:
    return [b for b in program.bindings if b.role == 'roles/run.invoker' and b.target == _SERVICE]


def test_only_the_evidence_service_may_invoke_the_service(program: capture.Capture) -> None:
    held = [(b.capability, b.member) for b in _invokers(program)]
    assert held == [('ServiceInvoker', _account(program, _EVIDENCE))]


def test_the_invoker_binding_is_made_in_the_model_s_region(elsewhere: capture.Capture) -> None:
    # A binding names its service by region, and one made in the environment's region names no service.
    (invoker,) = _invokers(elsewhere)
    assert elsewhere.resources[invoker.urn].state['location'] == _MODEL_REGION


@pytest.mark.parametrize('stack', capture.stack_names())
def test_the_service_s_account_reads_the_resources_bucket_and_holds_nothing_else(
    stack: str, stack_programs: dict[str, capture.Capture]
) -> None:
    # The account runs outside the environment's region, so what it holds is what can be read from there.
    program = stack_programs[stack]
    held = {(b.capability, b.role, b.target) for b in program.bindings if b.member == _account(program)}
    assert held == {('BucketObjectReader', 'roles/storage.objectViewer', f'{program.project}-resources')}


def test_the_service_is_made_after_the_grant_its_first_revision_reads_the_reference_under(
    program: capture.Capture,
) -> None:
    # Cloud Run starts a revision as it makes the service, and the revision exits unless it can read the reference.
    grants = {b.urn for b in program.bindings if b.member == _account(program)}
    assert grants
    assert grants <= program.dependencies[_service(program).urn]


def test_the_service_is_made_after_the_request_for_its_gpu_quota(program: capture.Capture) -> None:
    # Cloud Run refuses a GPU instance in a region whose quota is zero.
    (preference,) = capture.of_type(program, _QUOTA_PREFERENCE_TYPE)
    assert preference.urn in program.dependencies[_service(program).urn]


def test_the_service_takes_only_internal_traffic(program: capture.Capture) -> None:
    assert _service(program).state['ingress'] == 'INGRESS_TRAFFIC_INTERNAL_ONLY'


def test_the_service_has_no_vpc_attachment(program: capture.Capture) -> None:
    # It calls no service of ours, and an attachment would need a subnet in the model's region.
    assert 'vpcAccess' not in _service(program).state['template']


def test_the_service_is_handed_the_url_of_no_other_service(program: capture.Capture) -> None:
    # A process that took over the container learns no address of ours from its environment.
    own = capture.env_values(_service(program))[_AUDIENCE]
    urls = {value for value in capture.env_values(_service(program)).values() if str(value).startswith('https://')}
    assert urls == {own}


def test_an_instance_holds_one_l4_gpu_without_zonal_redundancy(program: capture.Capture) -> None:
    template = _service(program).state['template']
    assert template['nodeSelector'] == {'accelerator': 'nvidia-l4'}
    assert template['gpuZonalRedundancyDisabled'] is True
    (container,) = template['containers']
    assert container['resources']['limits']['nvidia.com/gpu'] == '1'


def test_an_instance_has_the_cpu_and_memory_cloud_run_requires_of_one_with_an_l4(program: capture.Capture) -> None:
    (container,) = _service(program).state['template']['containers']
    limits = container['resources']['limits']
    assert int(limits['cpu']) >= _L4_MIN_CPU
    assert limits['memory'].endswith('Gi')
    assert int(limits['memory'].removesuffix('Gi')) >= _L4_MIN_MEMORY_GIB


def test_an_instance_is_billed_for_its_lifetime_as_cloud_run_requires_of_one_with_a_gpu(
    program: capture.Capture,
) -> None:
    (container,) = _service(program).state['template']['containers']
    assert container['resources']['cpuIdle'] is False


def test_the_service_scales_to_zero_and_never_past_the_gpus_the_quota_request_asks_for(
    program: capture.Capture,
) -> None:
    template = _service(program).state['template']
    (container,) = template['containers']
    gpus_per_instance = int(container['resources']['limits']['nvidia.com/gpu'])
    # The provider drops a zero from what it sends, and Cloud Run reads an absent minimum as zero.
    assert template['scaling'].get('minInstanceCount', 0) == 0
    assert template['scaling']['maxInstanceCount'] * gpus_per_instance == spliceai2.GPUS


def test_an_instance_serves_one_request_at_a_time(program: capture.Capture) -> None:
    # Two requests at once would run their passes of the model over one GPU's memory.
    assert _service(program).state['template']['maxInstanceRequestConcurrency'] == 1


@pytest.mark.parametrize('stack', capture.stack_names())
def test_the_startup_probe_waits_for_the_image_s_slowest_start(
    stack: str, stack_programs: dict[str, capture.Capture]
) -> None:
    # The image ends a start that cannot read the reference or load the model with a message that says why. A
    # probe that gives up first kills the instance before the message is written.
    (container,) = _service(stack_programs[stack]).state['template']['containers']
    probe = container['startupProbe']
    assert probe['grpc'] == {'port': 8080}
    assert probe['failureThreshold'] * probe['periodSeconds'] >= service_main.SLOWEST_START_SECONDS


def test_the_service_states_the_program_s_request_timeout(program: capture.Capture) -> None:
    # Without one Cloud Run holds a call for five minutes.
    assert _service(program).state['template']['timeout'] == f'{spliceai2.REQUEST_TIMEOUT_SECONDS}s'


def test_the_request_timeout_is_the_evidence_service_s_deadline_for_one_rpc() -> None:
    # Shorter, Cloud Run would end a call that its caller still waits for. Longer, a call that its caller has left
    # could keep the one instance's one slot.
    assert spliceai2.REQUEST_TIMEOUT_SECONDS == evidence_serving.RPC_DEADLINE_S


def test_the_request_timeout_leaves_the_image_its_slowest_read_of_the_reference() -> None:
    assert spliceai2.REQUEST_TIMEOUT_SECONDS > reference.SLOWEST_READ_SECONDS


def test_the_image_accepts_the_settings_the_program_hands_it(
    program: capture.Capture, monkeypatch: pytest.MonkeyPatch
) -> None:
    handed = capture.env_values(_service(program))
    assert handed[service_main.BACKEND_VAR] == 'live'
    for name in (live.REFERENCE_FASTA_VAR, live.DEVICE_VAR):
        monkeypatch.setenv(name, str(handed[name]))
    assert live.settings_from_env() == live.Settings(
        reference_fasta=f'gs://{program.project}-resources/{spliceai2.REFERENCE_FASTA_OBJECT}', device='cuda'
    )


def test_the_reference_the_service_reads_is_the_genome_the_reference_manifest_mirrors_with_its_index() -> None:
    pinned = manifest.load()
    assembly = pinned.assembly('broad-hg38')
    assert f'{pinned.dataset}/{assembly.object("genome").object}' == spliceai2.REFERENCE_FASTA_OBJECT
    assert f'{pinned.dataset}/{assembly.object("index").object}' == f'{spliceai2.REFERENCE_FASTA_OBJECT}.fai'
