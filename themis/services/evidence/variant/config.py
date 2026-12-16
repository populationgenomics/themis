"""The variant interface's environment contract: `THEMIS_VARIANT_*` to a backend.

`THEMIS_VARIANT_BACKEND` selects the adapter (required — no silent default): `fixture` (in-memory,
seeded from `THEMIS_VARIANT_FIXTURE`) or `live` (the ClinGen Allele Registry, VariantValidator and Ensembl VEP, over
the image's shared HTTP client, and the pinned RefSeq release under `THEMIS_RESOURCES_BUCKET`, which the image checks
is whole when this adapter is built and opens on the first rpc that reads it).
"""

from __future__ import annotations

import os

from themis.services.evidence import deps as deps_mod
from themis.services.evidence.variant import backend as variant_backend

_BACKEND_VAR = 'THEMIS_VARIANT_BACKEND'
_FIXTURE_VAR = 'THEMIS_VARIANT_FIXTURE'


def backend_from_env(deps: deps_mod.Deps) -> variant_backend.VariantBackend:
    """The adapter named by `THEMIS_VARIANT_BACKEND`, or `SystemExit`.

    Raises:
        SystemExit: the selector is unset or unknown, the fixture's seed is missing or malformed, or the live
            adapter's release is not whole in the bucket.
    """
    backend = os.environ.get(_BACKEND_VAR)
    if backend is None:
        raise SystemExit(f'{_BACKEND_VAR} is required (expected "fixture" or "live")')
    if backend == 'fixture':
        return variant_backend.fixture_backend_from_json(os.environ.get(_FIXTURE_VAR), var_name=_FIXTURE_VAR)
    if backend == 'live':
        return variant_backend.LiveBackend(deps.http_client, deps.check_release())
    raise SystemExit(f'unsupported {_BACKEND_VAR} {backend!r} (expected "fixture" or "live")')
