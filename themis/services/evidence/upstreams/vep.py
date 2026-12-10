"""Ensembl VEP REST adapter: molecular consequence, per-transcript predictor scores, and `raw`.

One VEP call carries several SVCv4 lines: the `most_severe_consequence` SO term is the routing key
(mapped here onto the `Consequence` enum); each annotated transcript's identity, MANE pair and
requested calibrated missense scores are read here (`TranscriptAnnotation`), at the spelling
`SCORE_PATHS` records for each wire form; and `spliceai` plus a colocated ClinVar/gnomAD snapshot
ride in the payload for the model to read. The whole variant annotation is returned as `raw`, each
requested dbNSFP column resolved; the backend wraps it all in `AnnotateResponse` and stamps
`retrieved_at`.

GRCh38 is the default host; GRCh37 uses the `grch37.rest.ensembl.org` host (MANE is GRCh38-only, as
is AlphaMissense). The per-transcript fields the contract promises are asked for on every call
through the option set below — Ensembl emits none of them by default — and a requested predictor
rides on top in one of two wire forms, which is why the accepted set is a table here rather than
caller text. Ensembl answers an option or flag it does not recognise with a 200 that simply lacks
the field, so a name this table has no form for is refused rather than sent: sent, it would come
back indistinguishable from the variant having no score.

The annotation carries no version of its own, so the host's `/info/software` release is fetched
alongside and stamped into `dataset_versions` beside the assembly: an annotation is reproducible only
against the VEP release that produced it, and the transcript set it names moves with that release.
"""

from __future__ import annotations

import asyncio
import dataclasses
import math
import urllib.parse
from collections.abc import Mapping, Sequence

import httpx2

from themis.evidence.models import evidence_pb2
from themis.services.evidence import errors, hgvs

_SOURCE = 'Ensembl VEP REST'
_RPC = 'Vep'
_GRCH38_HOST = 'https://rest.ensembl.org'
_GRCH37_HOST = 'https://grch37.rest.ensembl.org'

# The VEP REST options producing the per-transcript fields this adapter's contract promises:
# `hgvs` -> hgvsc/hgvsp, `numbers` -> exon/intron, `mane` -> mane/mane_select/mane_plus_clinical,
# `canonical` -> canonical, `transcript_version` -> a versioned transcript_id. Ensembl answers an
# option it does not recognise with a 200 that simply lacks the field, so a misspelling here is
# invisible in the response.
_ANNOTATION_OPTIONS: Mapping[str, int] = {'hgvs': 1, 'numbers': 1, 'canonical': 1, 'mane': 1, 'transcript_version': 1}

# Scores VEP serves as first-class fields: `?<name>=1` yields a nested object (`alphamissense`,
# `spliceai`), a scalar (`revel`) or a field pair (`cadd_phred` / `cadd_raw`). Ensembl documents
# REVEL as non-commercial use only; this project's use is academic / non-profit, which that grant
# covers, and REVEL is admitted on that footing.
_FIRST_CLASS_PREDICTORS = frozenset({'AlphaMissense', 'CADD', 'REVEL', 'SpliceAI'})

# Scores with no flag of their own, reached through the dbNSFP plugin by naming a column: `?BayesDel=1`
# is a 200 with the score absent. `BayesDel` resolves to the no-allele-frequency build, the one
# ClinGen calibrated. VEST4 is the one predictor SM6 approves that neither table holds: Ensembl's
# dbNSFP build answers `VEST4_score` with the string "invalid_field" on every variant.
_DBNSFP_COLUMNS: Mapping[str, str] = {
    'BayesDel': 'BayesDel_noAF_score',
    'ESM1b': 'ESM1b_score',
    'MutPred2': 'MutPred2_score',
    'VARITY_R': 'VARITY_R_score',
}

ACCEPTED_PREDICTORS: frozenset[str] = _FIRST_CLASS_PREDICTORS | frozenset(_DBNSFP_COLUMNS)

# Where each calibrated missense predictor's score sits on a transcript consequence, as the recorded
# payload shows: a first-class flag under a key of its own (AlphaMissense nests it in a per-flag
# object), a dbNSFP column lower-cased. CADD and SpliceAI are accepted but carry no calibrated
# missense score, so they stay in raw.
SCORE_PATHS: Mapping[str, tuple[str, ...]] = {
    'AlphaMissense': ('alphamissense', 'am_pathogenicity'),
    'REVEL': ('revel',),
    **{name: (column.lower(),) for name, column in _DBNSFP_COLUMNS.items()},
}

# dbNSFP writes a column's per-transcript values as one comma-joined string, "." where it holds
# none; this asks VEP to keep the entries matching the annotated transcript.
_TRANSCRIPT_MATCH = 'transcript_match=1'

# VEP's `most_severe_consequence` SO term -> the SVCv4 routing enum. A term not listed here (e.g. a
# structural or non-coding term VEP emits) maps to CONSEQUENCE_UNSPECIFIED, not a wrong routing key.
_SO_TERM_TO_CONSEQUENCE: Mapping[str, int] = {
    'missense_variant': evidence_pb2.CONSEQUENCE_MISSENSE,
    'stop_gained': evidence_pb2.CONSEQUENCE_NONSENSE,
    'frameshift_variant': evidence_pb2.CONSEQUENCE_FRAMESHIFT,
    'splice_acceptor_variant': evidence_pb2.CONSEQUENCE_CANONICAL_SPLICE,
    'splice_donor_variant': evidence_pb2.CONSEQUENCE_CANONICAL_SPLICE,
    'intron_variant': evidence_pb2.CONSEQUENCE_INTRONIC,
    'synonymous_variant': evidence_pb2.CONSEQUENCE_SYNONYMOUS,
    'inframe_insertion': evidence_pb2.CONSEQUENCE_INFRAME_INDEL,
    'inframe_deletion': evidence_pb2.CONSEQUENCE_INFRAME_INDEL,
    'start_lost': evidence_pb2.CONSEQUENCE_START_LOST,
    'stop_lost': evidence_pb2.CONSEQUENCE_STOP_LOST,
}


@dataclasses.dataclass(frozen=True)
class PredictorScore:
    """One requested calibrated predictor's score, finite and as served."""

    predictor: str
    score: float


@dataclasses.dataclass(frozen=True)
class TranscriptAnnotation:
    """One transcript VEP annotated: its Ensembl id, its MANE RefSeq pairs, and its scores.

    Attributes:
        transcript_id: VEP's unversioned Ensembl accession.
        mane_select: The versioned RefSeq accession it is the MANE Select pair of, or empty.
        mane_plus_clinical: The versioned RefSeq accession it is the MANE Plus Clinical pair of, or
            empty.
        scores: Each requested calibrated predictor VEP served a score for on it.
    """

    transcript_id: str
    mane_select: str
    mane_plus_clinical: str
    scores: tuple[PredictorScore, ...]


@dataclasses.dataclass(frozen=True)
class VepResult:
    """The VEP annotation for one variant.

    Attributes:
        most_severe_consequence: The routing consequence as a `Consequence` enum value (int);
            `CONSEQUENCE_UNSPECIFIED` for an SO term outside the SVCv4 routing set.
        gene_symbol: The canonical transcript's HGNC symbol, or empty if VEP carried none.
        hgnc_id: The canonical transcript's HGNC id (`HGNC:nnnn`), or empty if VEP carried none
            (never fabricated — an empty id signals the downstream reference-table key is unknown).
        transcripts: One element per transcript consequence VEP annotated, scored or not, in payload
            order.
        raw: The full VEP annotation object for the variant, for the proto `Struct`.
        source: Provenance source label.
        dataset_versions: The VEP release and the assembly it was run against, e.g.
            ``("VEP 116", "GRCh38")``.
        query: The exact request URL issued, for replay.
    """

    most_severe_consequence: int
    gene_symbol: str
    hgnc_id: str
    transcripts: tuple[TranscriptAnnotation, ...]
    raw: dict[str, object]
    source: str
    dataset_versions: tuple[str, ...]
    query: str


def consequence_for_so_term(so_term: str) -> int:
    """Map a VEP `most_severe_consequence` SO term onto the `Consequence` enum value."""
    return _SO_TERM_TO_CONSEQUENCE.get(so_term, evidence_pb2.CONSEQUENCE_UNSPECIFIED)


def accepted_predictors(rpc: str, requested: Sequence[str]) -> list[str]:
    """The requested predictor names, held to the set this adapter knows a wire form for.

    Args:
        rpc: The rpc's name, opening the refusal message.
        requested: The predictor names the request carries.

    Returns:
        `requested` as a list, when every name is one of `ACCEPTED_PREDICTORS`.

    Raises:
        errors.InvalidRequestError: Naming the ones that are not. Ensembl ignores a flag it does not
            recognise, so an unchecked name reaches a 200 with the score absent — which reads as the
            variant having none rather than as a request that was never made.
    """
    unknown = sorted({name for name in requested if name not in ACCEPTED_PREDICTORS})
    if unknown:
        raise errors.InvalidRequestError(f'{rpc} takes predictors from {sorted(ACCEPTED_PREDICTORS)}; got {unknown}')
    return list(requested)


def _dbnsfp_columns(predictors: Sequence[str]) -> list[str]:
    """The dbNSFP columns `predictors` names, in request order, deduped."""
    return list(dict.fromkeys(_DBNSFP_COLUMNS[name] for name in predictors if name in _DBNSFP_COLUMNS))


def _predictor_params(predictors: Sequence[str]) -> dict[str, str | int]:
    """The query parameters `predictors` becomes: a flag each, plus one `dbNSFP` naming the columns."""
    params: dict[str, str | int] = {name: 1 for name in predictors if name in _FIRST_CLASS_PREDICTORS}
    columns = _dbnsfp_columns(predictors)
    if columns:
        params['dbNSFP'] = ','.join([_TRANSCRIPT_MATCH, *columns])
    return params


def _dbnsfp_value(column: str, stated: object, transcript: str) -> float | None:
    """One dbNSFP column's value for one transcript consequence, or None where dbNSFP holds none.

    Raises:
        ValueError: If the column still names several different values after `transcript_match`, or
            names one that is not a number. Choosing among several would be a guess about which
            transcript the score belongs to, and the score decides MIS_PRD.
    """
    if isinstance(stated, bool) or not isinstance(stated, int | float | str):
        raise ValueError(f'VEP returned a {type(stated).__name__} for {column} on {transcript}')
    if not isinstance(stated, str):
        return float(stated)
    values = {part.strip() for part in stated.split(',')} - {'.', ''}
    if not values:
        return None
    if len(values) > 1:
        raise ValueError(
            f'VEP returned {len(values)} different {column} values for {transcript} ({stated!r}); '
            f'{_TRANSCRIPT_MATCH} left the column unresolved'
        )
    (value,) = values
    try:
        return float(value)
    except ValueError as e:
        raise ValueError(f'VEP returned a non-numeric {column} for {transcript}: {value!r}') from e


def _resolved_consequence(consequence: Mapping[str, object], columns: Sequence[str]) -> dict[str, object]:
    resolved = dict(consequence)
    transcript = str(consequence.get('transcript_id', '<unnamed transcript>'))
    for column in columns:
        key = column.lower()  # VEP lower-cases a dbNSFP column name in its output
        if key not in resolved:
            continue
        value = None if resolved[key] is None else _dbnsfp_value(column, resolved[key], transcript)
        if value is None:
            # A null or dbNSFP's "." is an absence; left in place it reads as a score.
            del resolved[key]
        else:
            resolved[key] = value
    return resolved


def _with_resolved_dbnsfp(annotation: Mapping[str, object], columns: Sequence[str]) -> dict[str, object]:
    """`annotation` with each requested dbNSFP column resolved to one value per transcript."""
    consequences = annotation.get('transcript_consequences')
    if not columns or not isinstance(consequences, list):
        return dict(annotation)
    resolved = [_resolved_consequence(c, columns) if isinstance(c, Mapping) else c for c in consequences]
    return {**annotation, 'transcript_consequences': resolved}


def _served_score(consequence: Mapping[str, object], predictor: str, transcript: str) -> float | None:
    """The predictor's score on one resolved transcript consequence, or None where VEP served none.

    VEP serving no score is the path's first key absent or null. Past that, a nested form whose
    object is present without a number at its leaf is drift in the upstream's shape, not an absence.

    Raises:
        ValueError: If a step of the path holds something other than an object, if a present object
            holds no score, or if the score is not a finite number. Read as an absence, each would drop
            a score VEP did serve.
    """
    *steps, leaf = SCORE_PATHS[predictor]
    held: Mapping[str, object] = consequence
    for step in steps:
        stated = held.get(step)
        if stated is None and held is consequence:
            return None
        if not isinstance(stated, Mapping):
            raise ValueError(f'VEP returned a {type(stated).__name__} for {step} on {transcript}, expected an object')
        held = stated
    stated = held.get(leaf)
    if stated is None:
        if steps:
            raise ValueError(f'VEP returned {".".join(steps)} on {transcript} without its {leaf}')
        return None
    if isinstance(stated, bool) or not isinstance(stated, int | float):
        raise ValueError(f'VEP returned a {type(stated).__name__} for {predictor} on {transcript}, expected a number')
    if not math.isfinite(stated):
        raise ValueError(f'VEP returned a non-finite {predictor} score on {transcript}: {stated!r}')
    return float(stated)


def _mane_accession(consequence: Mapping[str, object], key: str, transcript: str) -> str:
    stated = consequence.get(key)
    if stated is None:
        return ''
    if not isinstance(stated, str):
        raise ValueError(f'VEP returned a {type(stated).__name__} for {key} on {transcript}, expected an accession')
    return stated


def _transcripts(annotation: Mapping[str, object], predictors: Sequence[str]) -> tuple[TranscriptAnnotation, ...]:
    """Each transcript consequence of `annotation`, with the requested calibrated predictors' scores.

    An annotation carrying no `transcript_consequences` (an intergenic variant) annotates none.

    Raises:
        ValueError: If `transcript_consequences` is not a list of objects, if one names no
            `transcript_id`, or if a MANE accession or a score is malformed.
    """
    consequences = annotation.get('transcript_consequences')
    if consequences is None:
        return ()
    if not isinstance(consequences, list):
        raise ValueError(f'VEP returned a {type(consequences).__name__} for transcript_consequences, expected a list')
    wanted = [name for name in dict.fromkeys(predictors) if name in SCORE_PATHS]
    transcripts = []
    for consequence in consequences:
        if not isinstance(consequence, Mapping):
            raise ValueError(f'VEP returned a {type(consequence).__name__} transcript consequence, expected an object')
        transcript = consequence.get('transcript_id')
        if not isinstance(transcript, str) or not transcript:
            raise ValueError('VEP returned a transcript consequence naming no transcript_id')
        scores = []
        for predictor in wanted:
            score = _served_score(consequence, predictor, transcript)
            if score is not None:
                scores.append(PredictorScore(predictor=predictor, score=score))
        transcripts.append(
            TranscriptAnnotation(
                transcript_id=transcript,
                mane_select=_mane_accession(consequence, 'mane_select', transcript),
                mane_plus_clinical=_mane_accession(consequence, 'mane_plus_clinical', transcript),
                scores=tuple(scores),
            )
        )
    return tuple(transcripts)


def _carries_term(consequence: Mapping[str, object], so_term: object) -> bool:
    terms = consequence.get('consequence_terms')
    return isinstance(so_term, str) and isinstance(terms, list) and so_term in terms


def _canonical_consequence(
    consequences: list[Mapping[str, object]], most_severe: object
) -> Mapping[str, object] | None:
    """The transcript consequence that names the variant's gene.

    Prefers a MANE/canonical-flagged entry, else the one carrying the ``most_severe_consequence``
    term, else the first. Every entry for a coding variant shares the gene, so this only
    disambiguates ties.
    """
    for predicate in (
        lambda c: bool(c.get('mane_select')),
        lambda c: bool(c.get('canonical')),
        lambda c: _carries_term(c, most_severe),
    ):
        for consequence in consequences:
            if predicate(consequence):
                return consequence
    return consequences[0] if consequences else None


def _canonical_gene(annotation: Mapping[str, object]) -> tuple[str, str]:
    """The `(gene_symbol, hgnc_id)` of the annotation's canonical transcript consequence.

    Either element is empty when VEP did not carry it; the hgnc_id is never fabricated.
    """
    raw_consequences = annotation.get('transcript_consequences')
    if not isinstance(raw_consequences, list):
        return '', ''
    consequences = [c for c in raw_consequences if isinstance(c, Mapping)]
    canonical = _canonical_consequence(consequences, annotation.get('most_severe_consequence'))
    if canonical is None:
        return '', ''
    gene_symbol = canonical.get('gene_symbol')
    hgnc_id = canonical.get('hgnc_id')
    return (gene_symbol if isinstance(gene_symbol, str) else ''), (hgnc_id if isinstance(hgnc_id, str) else '')


def _host(genome_build: str) -> str:
    if genome_build == 'GRCh38':
        return _GRCH38_HOST
    if genome_build == 'GRCh37':
        return _GRCH37_HOST
    raise ValueError(f'unsupported genome build {genome_build!r}; expected GRCh38 or GRCh37')


def _dataset_versions(software: object, genome_build: str) -> tuple[str, ...]:
    """The releases the annotation rests on: the host's VEP release and the assembly queried.

    Args:
        software: The parsed `/info/software` body — `{"release": 116}`.
        genome_build: The assembly the annotation was run against.

    Returns:
        e.g. ``("VEP 116", "GRCh38")``.

    Raises:
        ValueError: If the body carries no integer `release`. The assembly alone does not reproduce
            an annotation, so there is no partial stamp to fall back to.
    """
    release = software.get('release') if isinstance(software, Mapping) else None
    if not isinstance(release, int):
        raise ValueError(f'Ensembl /info/software returned no integer release: {software!r}')
    return (f'VEP {release}', genome_build)


def parse_vep(
    annotation: Mapping[str, object], *, dataset_versions: tuple[str, ...], query: str, predictors: Sequence[str]
) -> VepResult:
    """Parse one VEP variant annotation into the routing consequence, the predictor scores and raw.

    Every transcript consequence is read, whatever the caller asked for: a payload whose
    transcripts are malformed fails here even for a caller reading only the routing consequence
    (`Variant.Normalize`). That is deliberate. Every real answer carries its consequences in this
    shape, so a failure is the upstream changing shape, which no caller should read around.

    Args:
        annotation: The first (and only) element of the VEP response list — the variant's annotation.
        dataset_versions: The VEP release and assembly, carried into provenance.
        query: The exact request URL issued, carried into provenance for replay.
        predictors: The predictor names the request asked for, from `ACCEPTED_PREDICTORS`. Each
            dbNSFP column among them is resolved to one value per transcript consequence — named
            rather than detected, because the payload carries other comma-joined fields
            (`ensembl_transcriptid`) that must be left as they are — and each calibrated one's score
            is read off at its `SCORE_PATHS` entry.

    Returns:
        The parsed `VepResult`.

    Raises:
        ValueError: If the annotation carries no `most_severe_consequence` (a malformed response),
            a dbNSFP column resolves to something other than one value for its transcript, or a
            transcript consequence, its MANE accessions or a requested score are malformed.
    """
    so_term = annotation.get('most_severe_consequence')
    if not isinstance(so_term, str):
        raise ValueError('VEP annotation has no most_severe_consequence')
    gene_symbol, hgnc_id = _canonical_gene(annotation)
    resolved = _with_resolved_dbnsfp(annotation, _dbnsfp_columns(predictors))
    return VepResult(
        most_severe_consequence=consequence_for_so_term(so_term),
        gene_symbol=gene_symbol,
        hgnc_id=hgnc_id,
        transcripts=_transcripts(resolved, predictors),
        raw=resolved,
        source=_SOURCE,
        dataset_versions=dataset_versions,
        query=query,
    )


async def fetch_vep(
    variant: str, predictors: Sequence[str], genome_build: str, *, http_client: httpx2.AsyncClient
) -> VepResult:
    """Annotate one variant via Ensembl VEP REST (HGVS endpoint).

    Args:
        variant: The HGVS expression to annotate, over a reference sequence that names its assembly;
            ClinVar's decorations are tolerated and stripped before the URL is built.
        predictors: The predictor scores to ask for, from `ACCEPTED_PREDICTORS` — each reaching the
            wire as its own flag or as a dbNSFP column, whichever form Ensembl serves it under.
            Additive to the per-transcript options every call carries; an empty list still gets
            HGVS, exon numbers and MANE flags.
        genome_build: `GRCh38` (default host) or `GRCh37` (the `grch37` host).
        http_client: The async HTTP client (caller owns its lifecycle).

    Returns:
        The parsed `VepResult`.

    Raises:
        errors.InvalidRequestError: If `variant` is not such an expression, if `predictors` names one
            this adapter has no wire form for, or if Ensembl rejects the request.
        httpx2.HTTPStatusError: If VEP returns a 429 or a 5xx, or if `/info/software` — which carries
            no caller input, so its failure is never a refusal — returns any non-2xx.
        ValueError: If the response is not a non-empty JSON list of annotation objects, if
            `/info/software` names no release, or if a dbNSFP column does not resolve to one value.
    """
    variant = hgvs.accepted_hgvs(_SOURCE, variant)
    requested = accepted_predictors(_RPC, predictors)
    host = _host(genome_build)
    url = f'{host}/vep/human/hgvs/{urllib.parse.quote(variant, safe="")}'
    params: dict[str, str | int] = {**_ANNOTATION_OPTIONS, **_predictor_params(requested)}
    headers = {'Content-Type': 'application/json'}
    response, software = await asyncio.gather(
        http_client.get(url, params=params, headers=headers),
        http_client.get(f'{host}/info/software', headers=headers),
    )
    errors.raise_for_status(response, upstream=_SOURCE, subject=f'{variant!r}')
    software.raise_for_status()
    payload = response.json()
    if not isinstance(payload, list) or not payload:
        raise ValueError(f'VEP returned no annotation for {variant!r}')
    annotation = payload[0]
    if not isinstance(annotation, dict):
        raise ValueError(f'VEP returned a non-object annotation for {variant!r}')
    return parse_vep(
        annotation,
        dataset_versions=_dataset_versions(software.json(), genome_build),
        query=str(response.request.url),
        predictors=requested,
    )


# ---- consequences on one transcript, for many genomic alleles -------------------------------------

# Every term VEP assigns to a transcript, most severe first, in its consequence table's order, each mapped to the
# `MolecularConsequence` value named after it. VEP's other terms describe regulatory regions, motifs or no feature,
# and never appear on a transcript consequence.
MOLECULAR_CONSEQUENCES: Mapping[str, evidence_pb2.MolecularConsequence] = {
    'transcript_ablation': evidence_pb2.MOLECULAR_CONSEQUENCE_TRANSCRIPT_ABLATION,
    'splice_acceptor_variant': evidence_pb2.MOLECULAR_CONSEQUENCE_SPLICE_ACCEPTOR_VARIANT,
    'splice_donor_variant': evidence_pb2.MOLECULAR_CONSEQUENCE_SPLICE_DONOR_VARIANT,
    'stop_gained': evidence_pb2.MOLECULAR_CONSEQUENCE_STOP_GAINED,
    'frameshift_variant': evidence_pb2.MOLECULAR_CONSEQUENCE_FRAMESHIFT_VARIANT,
    'stop_lost': evidence_pb2.MOLECULAR_CONSEQUENCE_STOP_LOST,
    'start_lost': evidence_pb2.MOLECULAR_CONSEQUENCE_START_LOST,
    'transcript_amplification': evidence_pb2.MOLECULAR_CONSEQUENCE_TRANSCRIPT_AMPLIFICATION,
    'feature_elongation': evidence_pb2.MOLECULAR_CONSEQUENCE_FEATURE_ELONGATION,
    'feature_truncation': evidence_pb2.MOLECULAR_CONSEQUENCE_FEATURE_TRUNCATION,
    'inframe_insertion': evidence_pb2.MOLECULAR_CONSEQUENCE_INFRAME_INSERTION,
    'inframe_deletion': evidence_pb2.MOLECULAR_CONSEQUENCE_INFRAME_DELETION,
    'missense_variant': evidence_pb2.MOLECULAR_CONSEQUENCE_MISSENSE_VARIANT,
    'protein_altering_variant': evidence_pb2.MOLECULAR_CONSEQUENCE_PROTEIN_ALTERING_VARIANT,
    'splice_donor_5th_base_variant': evidence_pb2.MOLECULAR_CONSEQUENCE_SPLICE_DONOR_5TH_BASE_VARIANT,
    'splice_region_variant': evidence_pb2.MOLECULAR_CONSEQUENCE_SPLICE_REGION_VARIANT,
    'splice_donor_region_variant': evidence_pb2.MOLECULAR_CONSEQUENCE_SPLICE_DONOR_REGION_VARIANT,
    'splice_polypyrimidine_tract_variant': evidence_pb2.MOLECULAR_CONSEQUENCE_SPLICE_POLYPYRIMIDINE_TRACT_VARIANT,
    'incomplete_terminal_codon_variant': evidence_pb2.MOLECULAR_CONSEQUENCE_INCOMPLETE_TERMINAL_CODON_VARIANT,
    'start_retained_variant': evidence_pb2.MOLECULAR_CONSEQUENCE_START_RETAINED_VARIANT,
    'stop_retained_variant': evidence_pb2.MOLECULAR_CONSEQUENCE_STOP_RETAINED_VARIANT,
    'synonymous_variant': evidence_pb2.MOLECULAR_CONSEQUENCE_SYNONYMOUS_VARIANT,
    'coding_sequence_variant': evidence_pb2.MOLECULAR_CONSEQUENCE_CODING_SEQUENCE_VARIANT,
    'mature_miRNA_variant': evidence_pb2.MOLECULAR_CONSEQUENCE_MATURE_MIRNA_VARIANT,
    '5_prime_UTR_variant': evidence_pb2.MOLECULAR_CONSEQUENCE_FIVE_PRIME_UTR_VARIANT,
    '3_prime_UTR_variant': evidence_pb2.MOLECULAR_CONSEQUENCE_THREE_PRIME_UTR_VARIANT,
    'non_coding_transcript_exon_variant': evidence_pb2.MOLECULAR_CONSEQUENCE_NON_CODING_TRANSCRIPT_EXON_VARIANT,
    'intron_variant': evidence_pb2.MOLECULAR_CONSEQUENCE_INTRON_VARIANT,
    'NMD_transcript_variant': evidence_pb2.MOLECULAR_CONSEQUENCE_NMD_TRANSCRIPT_VARIANT,
    'non_coding_transcript_variant': evidence_pb2.MOLECULAR_CONSEQUENCE_NON_CODING_TRANSCRIPT_VARIANT,
    'coding_transcript_variant': evidence_pb2.MOLECULAR_CONSEQUENCE_CODING_TRANSCRIPT_VARIANT,
    'upstream_gene_variant': evidence_pb2.MOLECULAR_CONSEQUENCE_UPSTREAM_GENE_VARIANT,
    'downstream_gene_variant': evidence_pb2.MOLECULAR_CONSEQUENCE_DOWNSTREAM_GENE_VARIANT,
}
_SEVERITY = {term: rank for rank, term in enumerate(MOLECULAR_CONSEQUENCES)}

# Alleles per POST: Ensembl caps a VEP POST body at 300 notations.
_BATCH = 200
# Requests one call has in flight at VEP, halved batches included. This bounds concurrency, not rate: Ensembl
# answers past 15 requests a second per address with 429, which fails the call as retryable.
_IN_FLIGHT = 4


def most_severe_molecular_consequence(terms: Sequence[str]) -> evidence_pb2.MolecularConsequence:
    """The most severe of the terms VEP states on one transcript, by VEP's ranking.

    Raises:
        ValueError: If `terms` is empty, or names a term outside VEP's transcript terms — one VEP has added since
            `MOLECULAR_CONSEQUENCES` was written, which belongs there rather than guessed at.
    """
    if not terms:
        raise ValueError('no consequence terms to rank')
    unknown = sorted(set(terms) - _SEVERITY.keys())
    if unknown:
        raise ValueError(f'VEP stated transcript consequence terms this service has no value for: {unknown}')
    return MOLECULAR_CONSEQUENCES[min(terms, key=_SEVERITY.__getitem__)]


@dataclasses.dataclass(frozen=True)
class TranscriptConsequences:
    """What VEP states for many alleles on one transcript accession, in whichever versions of it VEP annotates.

    Attributes:
        by_version: Each version of the accession VEP stated terms on, to each allele as it was sent, to those
            terms. VEP's release need not hold the version asked about, so a reader checks which it got. An allele
            VEP stated nothing for is absent, and a version it stated nothing on.
        rejected: Each allele VEP refused on its own, to VEP's stated reason.
        source: Provenance source label.
        dataset_versions: The VEP release and the assembly, e.g. ``("VEP 116", "GRCh38")``.
        query: What was asked: the endpoint, its options, how many alleles, and the transcript.
    """

    by_version: Mapping[str, Mapping[str, tuple[str, ...]]]
    rejected: Mapping[str, str]
    source: str
    dataset_versions: tuple[str, ...]
    query: str


def _refused(response: httpx2.Response) -> bool:
    """Whether VEP refused what a batch says: a 400, which an allele it cannot read is answered with.

    Any other 4xx is about the request (403, 413, a parameter) and stays the call's failure.
    """
    return response.status_code == httpx2.codes.BAD_REQUEST


def _terms_on(annotation: object, accession: str) -> tuple[str, dict[str, tuple[str, ...]]]:
    """One annotation's input, and the terms it states on each version of the unversioned `accession`.

    Every transcript consequence is read, so a malformed one on another transcript still fails.

    Raises:
        ValueError: If the annotation is not an object naming its input, or a transcript consequence is malformed.
    """
    if not isinstance(annotation, Mapping):
        raise ValueError(f'VEP returned a {type(annotation).__name__} annotation, expected an object')
    stated = annotation.get('input')
    if not isinstance(stated, str):
        raise ValueError('VEP returned an annotation naming no input')
    consequences = annotation.get('transcript_consequences', [])
    if not isinstance(consequences, list):
        raise ValueError(f'VEP returned a {type(consequences).__name__} for transcript_consequences, expected a list')
    terms: dict[str, list[str]] = {}
    for consequence in consequences:
        if not isinstance(consequence, Mapping):
            raise ValueError(f'VEP returned a {type(consequence).__name__} transcript consequence, expected an object')
        named = consequence.get('consequence_terms')
        if not isinstance(named, list) or not all(isinstance(term, str) for term in named):
            raise ValueError(f'VEP returned a transcript consequence for {stated!r} without a list of terms')
        transcript = consequence.get('transcript_id')
        if isinstance(transcript, str) and transcript.partition('.')[0] == accession:
            on = terms.setdefault(transcript, [])
            on.extend(term for term in named if term not in on)
    return stated, {transcript: tuple(named) for transcript, named in terms.items() if named}


def parse_transcript_consequences(payload: object, accession: str) -> dict[str, dict[str, tuple[str, ...]]]:
    """Each version of the unversioned `accession` VEP stated terms on, to each annotated allele's terms there.

    From one VEP POST response; an allele with no terms on any version is left out.

    Raises:
        ValueError: If the payload is not a list of annotation objects, or one is malformed.
    """
    if not isinstance(payload, list):
        raise ValueError(f'VEP returned a {type(payload).__name__}, expected a list of annotations')
    out: dict[str, dict[str, tuple[str, ...]]] = {}
    for annotation in payload:
        stated, on_versions = _terms_on(annotation, accession)
        for transcript, terms in on_versions.items():
            out.setdefault(transcript, {})[stated] = terms
    return out


async def fetch_transcript_consequences(
    alleles: Sequence[str], transcript: str, genome_build: str, *, http_client: httpx2.AsyncClient
) -> TranscriptConsequences:
    """Ask VEP for many genomic alleles' consequences on one RefSeq transcript, in batches it accepts.

    Args:
        alleles: HGVS expressions VEP annotates, each on a chromosome of `genome_build`.
        transcript: The versioned RefSeq accession whose consequences are read. Terms on every version of it are
            kept, since VEP's RefSeq set (`refseq=1`) holds the versions of its own release.
        genome_build: `GRCh38` (default host) or `GRCh37` (the `grch37` host).
        http_client: The async HTTP client (caller owns its lifecycle).

    Returns:
        The terms VEP states on each version of the transcript, per allele. A batch VEP refuses with a 400 is
        halved and both halves asked again, so one allele it cannot read is that allele's rejection rather than the
        whole call's; every allele refused on its own is each one's rejection, however many there are.

    Raises:
        httpx2.HTTPStatusError: If VEP answers a batch with any non-2xx but a 400 (a 429 or 5xx is retryable, any
            other a fault of this service's), refuses both halves of a refused batch in the batch's own words (the
            request, not an allele, is at fault), or answers `/info/software` with any non-2xx.
        ValueError: If a response is malformed, or `/info/software` names no release.
    """
    host = _host(genome_build)
    url = f'{host}/vep/human/hgvs'
    params: dict[str, str | int] = {'refseq': 1, 'transcript_version': 1}
    headers = {'Content-Type': 'application/json', 'Accept': 'application/json'}
    accession = transcript.partition('.')[0]
    by_version: dict[str, dict[str, tuple[str, ...]]] = {}
    rejected: dict[str, str] = {}

    in_flight = asyncio.Semaphore(_IN_FLIGHT)

    async def post(batch: Sequence[str]) -> httpx2.Response:
        async with in_flight:
            return await http_client.post(url, params=params, headers=headers, json={'hgvs_notations': list(batch)})

    async def ask(batch: Sequence[str]) -> None:
        await settle(batch, await post(batch))

    async def split(batch: Sequence[str], refusal: httpx2.Response) -> None:
        half = len(batch) // 2
        first, second = batch[:half], batch[half:]
        answers = await asyncio.gather(post(first), post(second))
        why = errors.explanation(refusal)
        # VEP refuses a batch naming its first allele it cannot read, which lies in only one half; both halves
        # refused in the same words as the whole is a refusal of the request itself, however it is split.
        if all(_refused(answer) and errors.explanation(answer) == why for answer in answers):
            raise errors.UpstreamStatusError(
                f'{_SOURCE} refused {len(batch)} alleles on {transcript} and both halves of them alike, so it '
                f'refuses the request rather than an allele: {why}',
                request=refusal.request,
                response=refusal,
                upstream=_SOURCE,
            )
        async with asyncio.TaskGroup() as halves:
            halves.create_task(settle(first, answers[0]))
            halves.create_task(settle(second, answers[1]))

    async def settle(batch: Sequence[str], response: httpx2.Response) -> None:
        if response.is_success:
            for version, terms in parse_transcript_consequences(response.json(), accession).items():
                by_version.setdefault(version, {}).update(terms)
        elif not _refused(response):
            # Never a refusal of the caller's: the alleles are weaver's, and a 400 is read as one above.
            raise errors.UpstreamStatusError(
                f'{_SOURCE} returned {response.status_code} for {len(batch)} alleles on {transcript}: '
                f'{errors.explanation(response)}',
                request=response.request,
                response=response,
                upstream=_SOURCE,
            )
        elif len(batch) == 1:
            rejected[batch[0]] = f'{response.status_code}: {errors.explanation(response)}'
        else:
            await split(batch, response)

    try:
        async with asyncio.TaskGroup() as group:
            software = group.create_task(http_client.get(f'{host}/info/software', headers=headers))
            for i in range(0, len(alleles), _BATCH):
                group.create_task(ask(alleles[i : i + _BATCH]))
    except BaseExceptionGroup as failures:
        raise errors.first_failure(failures) from failures
    software.result().raise_for_status()
    return TranscriptConsequences(
        by_version=by_version,
        rejected=rejected,
        source=_SOURCE,
        dataset_versions=_dataset_versions(software.result().json(), genome_build),
        query=f'POST {url}?refseq=1&transcript_version=1: {len(alleles)} alleles on {transcript}',
    )
