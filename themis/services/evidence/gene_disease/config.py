"""The gene_disease interface's environment contract: `THEMIS_GENE_DISEASE_*` to a backend.

`THEMIS_GENE_DISEASE_BACKEND` selects the adapter (required — no silent default): `fixture`
(in-memory, seeded from `THEMIS_GENE_DISEASE_FIXTURE`) or `live` (the three reference dumps and the
HGNC complete set in the image's resources bucket (`THEMIS_RESOURCES_BUCKET`), read through the image's
storage client and loaded by the first rpc).

Building the live adapter asks the bucket whether it holds them, so it is the one build in the image
that is `async`.
"""

from __future__ import annotations

import os

from themis.services.evidence import deps as deps_mod
from themis.services.evidence.gene_disease import backend as gene_disease_backend

_BACKEND_VAR = 'THEMIS_GENE_DISEASE_BACKEND'
_FIXTURE_VAR = 'THEMIS_GENE_DISEASE_FIXTURE'


async def backend_from_env(deps: deps_mod.Deps) -> gene_disease_backend.GeneDiseaseBackend:
    """The adapter named by `THEMIS_GENE_DISEASE_BACKEND`, or `SystemExit`.

    Raises:
        SystemExit: the selector is unset or unknown, the fixture's seed is missing or malformed, or
            the live adapter's resources bucket is unset.
        RuntimeError: the live adapter's bucket lacks a reference object.
    """
    backend = os.environ.get(_BACKEND_VAR)
    if backend is None:
        raise SystemExit(f'{_BACKEND_VAR} is required (expected "fixture" or "live")')
    if backend == 'fixture':
        return gene_disease_backend.fixture_backend_from_json(os.environ.get(_FIXTURE_VAR), var_name=_FIXTURE_VAR)
    if backend == 'live':
        return await gene_disease_backend.LiveBackend.create(deps.open_resources())
    raise SystemExit(f'unsupported {_BACKEND_VAR} {backend!r} (expected "fixture" or "live")')
