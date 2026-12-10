"""Which store and genome builds Themis reads, and opening one with a weaver mapper over it.

`BUILDS` pins one build of each store and genome under a root that is a resources bucket or a local copy of one, as
`tools/resources/build.py` names them. Every reader opens through `open_genome` and `open_store`, so a store comes
with the one provider and mapper weaver resolves names through.
"""

from __future__ import annotations

import dataclasses

import weaver
from google.cloud import storage
from weaver_data_provider import genome as genome_mod
from weaver_data_provider import provider as provider_mod
from weaver_data_provider import store as store_mod


@dataclasses.dataclass(frozen=True)
class Builds:
    """Where each store and genome lives under a root, as `tools/resources/build.py` names them."""

    refseq38: str
    ensembl38: str
    genome38: str
    refseq37: str
    genome37: str


# The builds Themis reads. A new build lands beside the old one; moving to it is a change here.
BUILDS = Builds(
    refseq38='reference-stores/ncbi/GCF_000001405.40_GRCh38.p14/b1ea3edf9065d545',
    ensembl38='reference-stores/ensembl/116_GRCh38/e652a26210962feb',
    genome38='reference-genomes/ncbi/GCF_000001405.40_GRCh38.p14/8b20218179e0bb5e',
    refseq37='reference-stores/ncbi/GCF_000001405.25_GRCh37.p13/f19a835a4f769fad',
    genome37='reference-genomes/ncbi/GCF_000001405.25_GRCh37.p13/8e7919c943cb7411',
)


@dataclasses.dataclass(frozen=True)
class OpenedStore:
    """One store, the genome it is placed against, and the provider and mapper weaver reads them through."""

    name: str
    provider: provider_mod.BundleProvider
    store: store_mod.BundleStore
    genome: genome_mod.Genome
    # One per store, kept: weaver caches what it fetches for the mapper's life, and the provider answers its refget
    # lookups from the catalogues, where without one weaver digests whole chromosomes.
    mapper: weaver.VariantMapper

    @property
    def release(self) -> str:
        """The annotation releases the store stacks, oldest first, as one string."""
        return '+'.join(shard.release for shard in self.store.manifest.shards)


def disagreement(variant: weaver.Variant, mapper: weaver.VariantMapper) -> str:
    """Why `variant.validate` answered False, in weaver's words: a stated base that differs, or a position outside.

    `validate` answers only a boolean, so the reason is read from the error normalising the variant raises, whichever
    weaver error that is. Where normalising raises none, weaver gave no reason, and the reason is the bare finding.
    """
    try:
        mapper.normalize_variant(variant)
    except weaver.HGVSError as error:
        return f'{type(error).__name__}: {error}'
    return f'the sequence of {variant.ac} does not hold what the expression states'


def open_genome(path: str, storage_client: storage.Client | None) -> genome_mod.Genome:
    """Open the genome at `path`, a local directory or a `gs://` prefix, reading its checksum through the client.

    Raises:
        FileNotFoundError: If a local genome is missing.
        ValueError: If a `gs://` genome is missing or fails its checksum.
    """
    return genome_mod.Genome(path, storage_client=storage_client)


def open_store(name: str, path: str, genome: genome_mod.Genome, storage_client: storage.Client | None) -> OpenedStore:
    """Open the store at `path` over `genome`, with the provider and mapper weaver resolves names through.

    Raises:
        FileNotFoundError: If a local store is missing.
        ValueError: If a `gs://` store is missing or fails its checksums, or the store and the genome are on
            different assemblies.
    """
    store = store_mod.BundleStore(path, storage_client=storage_client)
    provider = provider_mod.BundleProvider(store, genome)
    return OpenedStore(name, provider, store, genome, weaver.VariantMapper(provider, refget=provider))
