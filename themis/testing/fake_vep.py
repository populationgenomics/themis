"""Ensembl VEP's REST endpoints, as `Variant.Locate` reaches them, answering seeded terms.

VEP cannot annotate the synthetic release's invented chromosome, so a test of Locate seeds what VEP states and serves
it through `httpx2.MockTransport(FakeVep(...).answer)`. The response shape is the one the recorded RefSeq POST in
`themis/services/evidence/upstreams/tests/fixtures/vep_refseq_post.json` has, cut to what Locate reads.
"""

from __future__ import annotations

import json
from collections.abc import Mapping

import httpx2

RELEASE = 999


class FakeVep:
    """States seeded terms on one transcript version for each allele posted, as Locate writes it (`NC_000099.1:g.1A>G`).

    A batch holding a seeded refusal is answered 400, as VEP answers a batch holding a notation it cannot read.
    """

    def __init__(
        self,
        terms: Mapping[str, tuple[str, ...]],
        *,
        rejected: Mapping[str, str] | None = None,
        on: str | tuple[str, ...] = 'NM_900001.2',
        every: tuple[str, ...] | None = None,
    ) -> None:
        """Seed the answers.

        Args:
            terms: Each allele to the terms stated for it.
            rejected: Each allele refused, to the reason given.
            on: The transcript version, or versions, the terms are stated on.
            every: Stated for each allele `terms` does not name; absent, VEP states nothing for those.
        """
        self._terms = terms
        self._rejected = {} if rejected is None else rejected
        self._on = (on,) if isinstance(on, str) else on
        self._every = every
        self.posted: list[str] = []  # every notation posted, in order, across batches

    def _stated(self, allele: str) -> tuple[str, ...] | None:
        return self._terms.get(allele, self._every)

    def answer(self, request: httpx2.Request) -> httpx2.Response:
        """The response to one request to the VEP host: `/info/software`, or a POST of HGVS notations."""
        if request.url.path == '/info/software':
            return httpx2.Response(200, json={'release': RELEASE})
        if request.url.path != '/vep/human/hgvs' or dict(request.url.params) != {
            'refseq': '1',
            'transcript_version': '1',
        }:
            raise AssertionError(f'VEP asked something Locate does not ask: {request.url}')
        sent: list[str] = json.loads(request.content)['hgvs_notations']
        self.posted.extend(sent)
        refused = [allele for allele in sent if allele in self._rejected]
        if refused:
            return httpx2.Response(400, json={'error': self._rejected[refused[0]]})
        annotations = []
        for allele in sent:
            stated = self._stated(allele)
            if stated is not None:
                consequences = [{'transcript_id': on, 'consequence_terms': list(stated)} for on in self._on]
                annotations.append({'input': allele, 'transcript_consequences': consequences})
        return httpx2.Response(200, json=annotations)
