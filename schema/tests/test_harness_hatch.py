"""Test the allowlist of the harness's hatch (``tools.schema.harness_hatch``).

Three layers. The collection step runs over a hand-built ``FileDescriptorSet``: only an rpc that carries
``harness_hatch`` is collected, and an absent option and an explicit false both leave an rpc off. The committed
list is compared with the module compiled by ``buf``, so a mark changed without a regen fails here. The last layer
holds the list to what it stands for, off the compiled contracts: the worker's own service is on it whole, every
rpc that the worker forwards admits the worker, the lease stays with the worker, and nothing on it is reachable
from the agent's guest.
"""

from __future__ import annotations

import pytest
from google.protobuf import descriptor, descriptor_pb2, descriptor_pool

from themis.harness.rpc import harness_host_pb2
from themis.rpc import sandbox_options_pb2, session_store_pb2
from themis.services.sandbox_worker import _generated, _generated_harness_hatch
from tools.schema import agent_exposed, harness_hatch

_needs_buf = pytest.mark.usefixtures('buf_cli')

_HARNESS_HOST = harness_host_pb2.DESCRIPTOR.services_by_name['HarnessHost']
_SESSION_STORE = session_store_pb2.DESCRIPTOR.services_by_name['SessionStore']


def _file(name: str, package: str, *, methods: dict[str, bool | None]) -> descriptor_pb2.FileDescriptorProto:
    """A file descriptor declaring one service `Svc` whose rpcs take and return `Message`.

    Each rpc maps to the value of its `harness_hatch` option: None leaves the option absent.
    """
    file = descriptor_pb2.FileDescriptorProto(name=name, package=package, syntax='proto3')
    file.message_type.add(name='Message')
    message = f'.{package}.Message' if package else '.Message'
    service = file.service.add(name='Svc')
    for method_name, marked in methods.items():
        method = service.method.add(name=method_name, input_type=message, output_type=message)
        if marked is not None:
            # grpcio-tools types the extension as a bare FieldDescriptor, not the handle Extensions[] expects.
            method.options.Extensions[sandbox_options_pb2.harness_hatch] = marked  # pyright: ignore[reportArgumentType]
    return file


def _image(*files: descriptor_pb2.FileDescriptorProto) -> bytes:
    return descriptor_pb2.FileDescriptorSet(file=files).SerializeToString()


def _path(method: descriptor.MethodDescriptor) -> str:
    return f'/{method.containing_service.full_name}/{method.name}'


def _method(path: str) -> descriptor.MethodDescriptor:
    return descriptor_pool.Default().FindMethodByName(path.strip('/').replace('/', '.'))


def _callers(method: descriptor.MethodDescriptor) -> list[int]:
    # grpcio-tools types the extension as a bare FieldDescriptor, not the handle Extensions[] expects.
    return list(method.GetOptions().Extensions[sandbox_options_pb2.admits_caller])  # pyright: ignore[reportArgumentType]


def test_collects_only_marked_rpcs_sorted() -> None:
    image = _image(
        _file('themis/rpc/zeta.proto', 'themis.rpc.zeta', methods={'Write': True, 'Lease': None}),
        _file('themis/rpc/alpha.proto', 'themis.rpc.alpha', methods={'Run': True, 'Skip': False}),
    )
    assert harness_hatch.marked_methods(image) == ['/themis.rpc.alpha.Svc/Run', '/themis.rpc.zeta.Svc/Write']


def test_an_image_with_no_marked_rpc_fails_loud() -> None:
    image = _image(_file('themis/rpc/ledger.proto', 'themis.rpc.ledger', methods={'Get': None}))
    with pytest.raises(ValueError, match='no rpc carries harness_hatch'):
        harness_hatch.marked_methods(image)


def test_marked_rpc_without_a_package_fails_loud() -> None:
    image = _image(_file('bad.proto', '', methods={'Do': True}))
    with pytest.raises(ValueError, match='no package'):
        harness_hatch.marked_methods(image)


@_needs_buf
def test_the_committed_allowlist_is_what_the_contracts_source_marks() -> None:
    marked = harness_hatch.marked_methods(agent_exposed.build_image())
    assert frozenset(marked) == _generated_harness_hatch.HARNESS_METHODS


@pytest.mark.parametrize('method', list(_HARNESS_HOST.methods), ids=[method.name for method in _HARNESS_HOST.methods])
def test_every_rpc_of_the_workers_own_service_is_on_the_hatch(method: descriptor.MethodDescriptor) -> None:
    # The hatch is the only way to HarnessHost, so an rpc of it off the list is one nothing can call.
    assert _path(method) in _generated_harness_hatch.HARNESS_METHODS


_FORWARDED = sorted(_generated_harness_hatch.HARNESS_METHODS - {_path(method) for method in _HARNESS_HOST.methods})


def test_the_hatch_forwards_rpcs() -> None:
    # The parametrised test below passes vacuously over an empty list.
    assert _FORWARDED


@pytest.mark.parametrize('path', _FORWARDED)
def test_a_forwarded_rpc_admits_the_sandbox_worker(path: str) -> None:
    # The worker forwards the harness's call under its own principal, so the callee has to admit that one.
    assert sandbox_options_pb2.CALLER_SANDBOX_WORKER in _callers(_method(path))


@pytest.mark.parametrize('rpc', ['TakeLease', 'RenewLease', 'ReleaseLease', 'RecordStartFailure'])
def test_the_lease_and_the_record_of_a_failed_start_stay_with_the_worker(rpc: str) -> None:
    # The harness never chooses its epoch. A harness that could take or release the lease could.
    assert _path(_SESSION_STORE.methods_by_name[rpc]) not in _generated_harness_hatch.HARNESS_METHODS


def test_the_two_hatches_share_no_rpc() -> None:
    assert _generated.GUEST_METHODS, 'the agent hatch is empty, so this would pass whatever was marked'
    assert not _generated_harness_hatch.HARNESS_METHODS & _generated.GUEST_METHODS
