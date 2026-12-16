"""The splice interface's environment contract: `THEMIS_SPLICE_*` to a backend.

`THEMIS_SPLICE_BACKEND` selects the adapter (required — no silent default): `fixture` (in-memory,
seeded from `THEMIS_SPLICE_FIXTURE`) or `live`. The live adapter reaches VariantValidator and NCBI Nucleotide
over the image's shared HTTP client. For SpliceAI2 it reads the pinned RefSeq release and the
pinned table of precomputed scores from the image's resources bucket (`THEMIS_RESOURCES_BUCKET`), and calls the
SpliceAI2 model service at `THEMIS_SPLICEAI2_MODEL_URL`. Building it checks that the release is whole in the bucket
and reads the table's manifest. The release's store and the table's files are opened by the first rpc that reads
them.
"""

from __future__ import annotations

import os

from themis.reference_data import spliceai2_scores
from themis.services.evidence import deps as deps_mod
from themis.services.evidence.splice import backend as splice_backend
from themis.services.evidence.splice import fixture, score_table, spliceai2, spliceai2_model

_BACKEND_VAR = 'THEMIS_SPLICE_BACKEND'
_FIXTURE_VAR = 'THEMIS_SPLICE_FIXTURE'


def backend_from_env(deps: deps_mod.Deps) -> splice_backend.SpliceBackend:
    """The adapter named by `THEMIS_SPLICE_BACKEND`, or `SystemExit`.

    Raises:
        SystemExit: the selector is unset or unknown, the fixture's seed is missing or malformed, or the live
            adapter lacks one of its sources: the release, the table of precomputed scores, or the model
            service's URL.
    """
    backend = os.environ.get(_BACKEND_VAR)
    if backend is None:
        raise SystemExit(f'{_BACKEND_VAR} is required (expected "fixture" or "live")')
    if backend == 'fixture':
        return fixture.backend_from_json(os.environ.get(_FIXTURE_VAR), var_name=_FIXTURE_VAR)
    if backend == 'live':
        return splice_backend.LiveBackend(deps.http_client, _spliceai2_from_env(deps))
    raise SystemExit(f'unsupported {_BACKEND_VAR} {backend!r} (expected "fixture" or "live")')


def _spliceai2_from_env(deps: deps_mod.Deps) -> spliceai2.SpliceAi2:
    """SpliceAI2's two sources, each checked as far as a start can check it, or `SystemExit`."""
    model = spliceai2_model.OneAtATime(spliceai2_model.model_from_env(deps.stack), turn_wait_s=spliceai2.TURN_WAIT_S)
    try:
        prefix = spliceai2_scores.prefix(spliceai2_scores.pinned_build_id())
    except RuntimeError as e:
        raise SystemExit(str(e)) from e
    except ValueError as e:
        raise SystemExit(f'PINNED_BUILD_ID in themis/reference_data/spliceai2_scores.py: {e}') from e
    resources = deps.open_resources()
    try:
        table = score_table.open_table(resources.root, prefix, resources.storage_client)
    except (FileNotFoundError, ValueError) as e:
        raise SystemExit(f'{resources.root} lacks the pinned table of precomputed SpliceAI2 scores: {e}') from e
    try:
        return spliceai2.SpliceAi2(deps.check_release(), table, model, computed_within_s=spliceai2.COMPUTED_WITHIN_S)
    except ValueError as e:
        raise SystemExit(f'the pinned RefSeq release cannot serve SpliceAI2: {e}') from e
