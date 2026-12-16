"""What the evidence image builds once, for its server and for every interface it serves.

Two things are the image's rather than any one interface's. Authorization is the same wherever it
applies — one interceptor gating every rpc of every interface, resolving the same session token
through the same auth service and every caller's ID token against the same certificates — so an
image-wide `THEMIS_AUTHORIZER_BACKEND` selects the authorizer the server is built with, and no
interface reads it. And the nine database-backed interfaces reach public HTTP upstreams, as does
`literature` — its discovery half, and the ingest path that resolves an unknown id against PubMed
or Crossref — so they share one `httpx2.AsyncClient`: a client each would be ten connection pools
against overlapping hosts. The resources bucket is the third: the pinned RefSeq release lies in it, which the
variant, transcript and splice interfaces read and one check at the start and one opened copy serve, and so does the
table of precomputed SpliceAI2 scores and the gene-disease reference tables, which the splice and gene_disease
interfaces read through the same storage client.

Everything else stays the interface's own — which adapter its port builds, and the vars that
configure it (`services.md`, "One deployment, several interfaces").
"""

from __future__ import annotations

import contextlib
import dataclasses
from collections.abc import Callable

import httpx2

from themis.clients.auth import interceptor as interceptor_mod
from themis.services.evidence import release as release_mod
from themis.services.evidence import resources as resources_mod
from themis.services.evidence.upstreams import destinations

_FIXTURE_CONTEXTS_VAR = 'THEMIS_EVIDENCE_FIXTURE_CONTEXTS'
_FIXTURE_CALLERS_VAR = 'THEMIS_EVIDENCE_FIXTURE_CALLERS'

# The live upstreams' shared client: a generous default (VariantValidator self-extends per call).
_HTTP_TIMEOUT = httpx2.Timeout(30.0, connect=10.0)


@dataclasses.dataclass(frozen=True)
class Deps:
    """The image-level collaborators: what the server is gated by, and what each `register` is handed.

    Attributes:
        authorizer: What the image's auth interceptor resolves every call through
            (rpc-authorization.md): the session resolver, the caller verifier, and the one deployment
            fact admission turns on — the project that completes a `Caller`'s account id. The
            server's, through `interceptor.gated_server`; no interface reads it.
        http_client: The client every live upstream call is issued on, held open for the server's
            lifetime by `stack`. It reaches only the hosts `upstreams.destinations` admits.
        stack: Owns whatever an interface's own adapter holds open for the server's lifetime — the
            GCS client and Cloud SQL connector `literature` builds. It unwinds once the server has
            stopped: on a Cloud Run stop, or on a startup failure.
        open_resources: Names the resources bucket and builds the client it is read through on first call, and
            answers the same ones after (`resources.opener_from_env`), raising `SystemExit` when the bucket is
            unset. Called only by a live adapter that reads a reference set, at registration.
        check_release: Checks on first call that the pinned RefSeq release is whole in those resources, raising
            `SystemExit` when it is not, and answers the checked release, whose store the first rpc to read it
            opens; the same one after (`release.checker`). Called only by a live adapter that reads the release,
            at registration, so a fixture deployment checks nothing.
    """

    authorizer: interceptor_mod.Authorizer
    http_client: httpx2.AsyncClient
    stack: contextlib.AsyncExitStack
    open_resources: Callable[[], resources_mod.Resources]
    check_release: Callable[[], release_mod.CheckedRelease]


async def deps_from_env(stack: contextlib.AsyncExitStack) -> Deps:
    """Build the image's collaborators from the environment, or `SystemExit`.

    Args:
        stack: Owns the HTTP client for as long as the server runs.

    Returns:
        The collaborators, ready to hand to each interface's `register`.

    Raises:
        SystemExit: `THEMIS_AUTHORIZER_BACKEND` is unset or unknown, or the authorizer's config — the
            session seed, the caller verifier's seed, or the project — is missing or malformed.
    """
    open_resources = resources_mod.opener_from_env(stack)
    return Deps(
        authorizer=_authorizer_from_env(),
        http_client=await stack.enter_async_context(destinations.admitting_client(timeout=_HTTP_TIMEOUT)),
        stack=stack,
        open_resources=open_resources,
        check_release=release_mod.checker(open_resources),
    )


def _authorizer_from_env() -> interceptor_mod.Authorizer:
    return interceptor_mod.authorizer_from_env(
        fixture_contexts_var=_FIXTURE_CONTEXTS_VAR, fixture_callers_var=_FIXTURE_CALLERS_VAR
    )
