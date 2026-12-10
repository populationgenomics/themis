"""The ClinVar mask's overlap test, and its two lists of rpcs held against the contracts.

What each rpc does under a mask is asserted in its own interface's suite; the lists only say that the
question was answered for every rpc the agent can call.
"""

from __future__ import annotations

import importlib
import pathlib

import pytest

from themis.rpc import sandbox_options_pb2
from themis.services import evidence
from themis.services.evidence import clinvar_mask


@pytest.mark.parametrize(
    ('entry', 'placed'),
    [
        pytest.param(('chr2', 5200, 5200), ('2', 5200, 5200), id='the-same-base'),
        pytest.param(('chr2', 5310, 5312), ('2', 5312, 5320), id='one-shared-base-at-the-end'),
        pytest.param(('chr2', 5310, 5312), ('2', 5300, 5400), id='an-interval-that-contains-the-entry'),
        pytest.param(('chr2', 5312, 5312), ('2', 5312, 5313), id='an-insertion-written-as-its-two-flanking-bases'),
        pytest.param(('chr2', 5313, 5313), ('2', 5312, 5313), id='an-insertion-masked-at-its-later-flank'),
        pytest.param(('chr2', 5312, 5312), ('2', 5313, 5312), id='an-insertion-written-with-its-start-after-its-end'),
        pytest.param(('chrX', 5200, 5200), ('X', 5200, 5200), id='chrX-and-X'),
        pytest.param(('chrM', 5200, 5200), ('MT', 5200, 5200), id='chrM-and-MT'),
        pytest.param(('chrM', 5200, 5200), ('M', 5200, 5200), id='chrM-and-M'),
        pytest.param(('chr2', 5200, 5200), ('chr2', 5200, 5200), id='both-with-the-prefix'),
    ],
)
def test_intervals_that_share_a_base_of_one_chromosome_overlap(
    entry: tuple[str, int, int], placed: tuple[str, int, int]
) -> None:
    assert clinvar_mask.interval(*entry).overlaps(clinvar_mask.interval(*placed))
    assert clinvar_mask.interval(*placed).overlaps(clinvar_mask.interval(*entry))


@pytest.mark.parametrize(
    ('entry', 'placed'),
    [
        pytest.param(('chr2', 5200, 5200), ('2', 5201, 5201), id='the-next-base'),
        pytest.param(('chr2', 5200, 5200), ('2', 5199, 5199), id='the-base-before'),
        pytest.param(('chr2', 5310, 5312), ('2', 5313, 5320), id='an-interval-that-starts-after-the-entry-ends'),
        pytest.param(('chr2', 5311, 5311), ('2', 5313, 5312), id='an-insertion-one-base-past-the-entry'),
        pytest.param(('chr2', 5200, 5200), ('3', 5200, 5200), id='the-same-base-of-another-chromosome'),
        pytest.param(('chr2', 5200, 5200), ('22', 5200, 5200), id='a-chromosome-whose-name-starts-alike'),
    ],
)
def test_intervals_that_share_no_base_do_not_overlap(entry: tuple[str, int, int], placed: tuple[str, int, int]) -> None:
    assert not clinvar_mask.interval(*entry).overlaps(clinvar_mask.interval(*placed))
    assert not clinvar_mask.interval(*placed).overlaps(clinvar_mask.interval(*entry))


def _rpcs_that_admit_the_agent() -> set[str]:
    """Every rpc of the evidence image whose contract admits the agent, by the method's full name.

    An interface is a subpackage with an `interface.py`, and its contract is the `themis.rpc` module of
    the same name; an interface without one fails the import.
    """
    root = pathlib.Path(evidence.__path__[0])
    interfaces = sorted(child.name for child in root.iterdir() if (child / 'interface.py').is_file())
    admitted: set[str] = set()
    for interface in interfaces:
        contract = importlib.import_module(f'themis.rpc.{interface}_pb2')
        for service in contract.DESCRIPTOR.services_by_name.values():
            for method in service.methods:
                # grpcio-tools types the extension as a bare FieldDescriptor, not the handle Extensions[] expects.
                callers = method.GetOptions().Extensions[sandbox_options_pb2.admits_caller]  # pyright: ignore[reportArgumentType]
                if sandbox_options_pb2.CALLER_AGENT in callers:
                    admitted.add(method.full_name)
    return admitted


def test_the_contracts_expose_rpcs_to_the_agent() -> None:
    # The comparisons below pass vacuously over an empty discovery.
    assert _rpcs_that_admit_the_agent()


def test_every_rpc_that_admits_the_agent_is_on_one_of_the_two_lists() -> None:
    unlisted = _rpcs_that_admit_the_agent() - clinvar_mask.APPLIES - clinvar_mask.NOT_COVERED.keys()
    assert not unlisted, f'say for each whether it applies the ClinVar mask: {sorted(unlisted)}'


def test_no_rpc_is_on_both_lists() -> None:
    assert not clinvar_mask.APPLIES & clinvar_mask.NOT_COVERED.keys()


def test_the_lists_name_only_rpcs_that_admit_the_agent() -> None:
    stale = (clinvar_mask.APPLIES | clinvar_mask.NOT_COVERED.keys()) - _rpcs_that_admit_the_agent()
    assert not stale, f'listed, and no rpc of the evidence image that admits the agent: {sorted(stale)}'
