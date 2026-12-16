"""Candidate diagnoses records for the harness's tests: an answer, and all that a record states around one.

A test of what reaches a submission builds the answer it asserts on, which is the ranking, each variant but a
uniparental disomy with the origin that the contract has it state. `judged` lays the rest of the record over it: the
keys, what the run judged, what a user set, and the facts about each variant and about each diagnosis's gene. Every
value it sets is invented and is one that no other field holds, so one that reached a document would be told from
the answer's own.
"""

from __future__ import annotations

from themis.evidence.models import evidence_pb2
from themis.widgets.models import candidate_diagnoses_pb2, transcript_map_pb2

Record = candidate_diagnoses_pb2.CandidateDiagnoses
_Map = transcript_map_pb2.TranscriptMap

_TABLES = Record.Source(name='variants', versions=['tables 0.0.1'])

# The facts that the sources hold about a variant: every block filled, and no gap.
FACTS_FOUND = Record.VariantFacts(
    calls=[
        Record.MemberCall(
            sample_id='TST-S1',
            genotype='0/1',
            carries=True,
            zygosity=Record.MemberCall.ZYGOSITY_HET,
            depth=31,
            alt_reads=14,
            genotype_quality=99,
        ),
        Record.MemberCall(
            sample_id='TST-S2',
            genotype='0/0',
            carries=False,
            zygosity=Record.MemberCall.ZYGOSITY_HOM_REF,
            depth=28,
            alt_reads=0,
        ),
    ],
    calls_source=_TABLES,
    annotation=Record.Annotation(
        transcript='NM_000000.0',
        mane_select=True,
        hgvs_c='NM_000000.0:c.100A>G',
        hgvs_p='NP_000000.0:p.(Lys34Glu)',
        hgvs_g='NC_000000.0:g.100A>G',
        consequences=['missense_variant', 'splice_region_variant'],
        gene_symbol='GENE1',
        source=Record.Source(name='transcripts', versions=['tables 0.0.1']),
    ),
    population=Record.Population(
        joint=Record.JointCounts(allele_count=5, homozygotes=1, frequency=0.00002),
        exomes=Record.CallsetCounts(
            allele_count=3,
            allele_number=152000,
            homozygotes=1,
            hemizygotes=2,
            by_ancestry=[Record.AncestryCount(group='group-a', allele_count=3, allele_number=41000, homozygotes=1)],
        ),
        genomes=Record.CallsetCounts(
            allele_count=2,
            allele_number=31000,
            by_ancestry=[Record.AncestryCount(group='group-b', allele_count=2, allele_number=9000)],
        ),
        source=Record.Source(name='variants', versions=['callset 0.0']),
    ),
    scores=[
        Record.PredictorScore(
            predictor=Record.PredictorScore.PREDICTOR_ALPHAMISSENSE,
            score=0.72,
            policy_pick=True,
            points='2.0',
            source=Record.Source(name='transcripts', versions=['tables 0.0.1']),
        ),
        Record.PredictorScore(predictor=Record.PredictorScore.PREDICTOR_REVEL, score=0.11, source=_TABLES),
    ],
    clinvar=Record.ClinVar(
        variation_id='VCV000000000.1',
        classification='Uncertain significance',
        review_stars=2,
        conditions=['An invented condition'],
        source=Record.Source(name='ClinVar.DescribeVariant', versions=['release 0000-00']),
    ),
    constraint=Record.Constraint(
        regional_missense=Record.Constraint.RegionalMissense(observed_expected=0.375, high_coverage=True),
        mpc=1.5,
        genomic_z=2.75,
        source=Record.Source(
            name='variants, transcripts',
            versions=[
                'genomic_constraint: file example-windows.txt',
                'mcr: file example-regions.tsv',
                'mpc: file example-scores.tsv',
            ],
        ),
    ),
)
# The facts about a variant that two sources answered they do not hold, and that the others could not be asked
# about.
FACTS_NOT_FOUND = Record.VariantFacts(
    population=Record.Population(source=Record.Source(name='variants')),
    clinvar=Record.ClinVar(no_record=True, source=Record.Source(name='ClinVar.DescribeVariant')),
    gaps=[
        Record.Gap(block=Record.Gap.BLOCK_CALLS, reason='The tables hold no row for the variant.'),
        Record.Gap(block=Record.Gap.BLOCK_ANNOTATION, reason='No transcript of the gene covers the variant.'),
        Record.Gap(block=Record.Gap.BLOCK_SCORES, reason='No predictor covers the variant.'),
    ],
)
# The facts about a gene whose validity was curated, with its HGNC record, and whose panels could not be read.
GENE_FACTS_WITH_VALIDITY = Record.GeneFacts(
    gene_symbol='GENE2',
    hgnc=Record.HgncGene(
        name='an invented protein 2',
        previous_symbols=['GENE2OLD'],
        alias_symbols=['GENE2ALIAS'],
        ensembl_gene_id='ENSG09999990002',
        uniprot_ids=['O0TS02'],
        source=Record.Source(name='GeneDisease.DescribeGene', versions=['symbols 0000-00']),
    ),
    validity=[
        Record.Validity(
            source='An invented curation',
            disease='A curated disease',
            ontology_id='MONDO:9999909',
            statements=[
                Record.Validity.Statement(
                    submitter='An invented submitter', classification='Definitive', date='2021-09-14'
                )
            ],
            inheritance='Autosomal recessive inheritance',
        )
    ],
    validity_source=Record.Source(name='GeneDisease.DescribeGene', versions=['curations 0000-00']),
    gaps=[Record.Gap(block=Record.Gap.BLOCK_PANELS, reason='The panel tables could not be read.')],
)
# The facts about a gene that panels list, whose transcript has a map, and that no curation of validity could be
# read for.
GENE_FACTS_WITH_PANELS = Record.GeneFacts(
    gene_symbol='GENE3',
    panels=[
        Record.PanelEntry(
            panel='An invented panel',
            confidence=Record.PanelEntry.CONFIDENCE_GREEN,
            inheritance='BIALLELIC',
            panel_id=9907,
        )
    ],
    panels_source=Record.Source(name='panelapp_australia.entries', versions=['snapshot 0000-00']),
    transcript_map=_Map(
        transcript=_Map.Transcript(
            accession='NM_000000.0',
            gene_symbol='GENE3',
            protein='NP_000000.0',
            genome_build='GRCh38',
            chromosome_accession='NC_000000.0',
            strand=1,
            coding_length=300,
            cds_start=1,
            exons=[
                _Map.Exon(
                    start=1,
                    end=300,
                    genomic=evidence_pb2.GenomicSpan(start=1, end=300),
                    runs=[_Map.Run(start=1, genomic_start=1, length=300)],
                )
            ],
        ),
        tracks=[
            _Map.Track(
                label='Invented variants',
                variants=_Map.Variants(spec=_Map.CustomSpec(method='An invented account of the track.')),
            )
        ],
        provenance=[evidence_pb2.Provenance(source='An invented release')],
    ),
    gaps=[Record.Gap(block=Record.Gap.BLOCK_VALIDITY, reason='The curations could not be read.')],
)


def empty() -> candidate_diagnoses_pb2.CandidateDiagnoses:
    """The record of a run that searched and found no candidate: no entry, under the outcome that says so."""
    return Record(outcome=Record.OUTCOME_NO_STRONG_CANDIDATE)


def keyed(answer: candidate_diagnoses_pb2.CandidateDiagnoses) -> candidate_diagnoses_pb2.CandidateDiagnoses:
    """`answer` with the key that the contract has each entry, diagnosis and variant state: its place in its list."""
    record = Record()
    record.CopyFrom(answer)
    for rank, entry in enumerate(record.ranked, 1):
        entry.id = f'entry-{rank}'
        for place, diagnosis in enumerate(entry.diagnoses, 1):
            diagnosis.id = f'diagnosis-{place}'
            for position, variant in enumerate(diagnosis.variants, 1):
                variant.id = f'variant-{position}'
    return record


def judged(answer: candidate_diagnoses_pb2.CandidateDiagnoses) -> candidate_diagnoses_pb2.CandidateDiagnoses:
    """`answer` with every field set that a record holds beside what `answer` states, and no rule broken.

    The call on the list, its summary and a candidate set aside. On each entry a phenotype fit, a term and a feature
    left unexplained, a rationale, what speaks against it, a citation, and a user's verdict and note. On each
    diagnosis a gene of its own, the variant evidence, the segregation, a term and a feature explained and the facts
    about the gene: of validity for the first diagnosis of an entry and of panels for the others. On each variant a
    user's tick and its facts: every block for the first variant of a diagnosis, which names the transcript that
    `FACTS_FOUND` annotates on, and for every other what the sources answer about a variant they do not hold. A list
    of one entry of two diagnoses, one of them of two variants, therefore sets every field of every message but
    those that `answer` states.
    """
    record = keyed(answer)
    record.outcome = Record.OUTCOME_POSSIBLE_CANDIDATE if record.ranked else Record.OUTCOME_NO_STRONG_CANDIDATE
    record.summary = 'A summary of the result.'
    record.set_aside.add(candidate='GENE4', reason='A reason for setting it aside.')
    for rank, entry in enumerate(record.ranked, 1):
        entry.phenotype_fit.CopyFrom(Record.Rating(level=Record.STRENGTH_WEAK, reason='A reason for the fit.'))
        entry.unexplained_term_ids.append('TST:0000002')
        entry.unexplained_features.append('A feature left unexplained.')
        entry.rationale = 'A rationale for the rank.'
        entry.against = 'What speaks against the entry.'
        entry.citations.add(doc_id='00000000-0000-4000-8000-000000000001', quote='A quoted passage.')
        entry.verdict = Record.VERDICT_FOLLOW_UP
        entry.note = "A user's note."
        for place, diagnosis in enumerate(entry.diagnoses, 1):
            diagnosis.hgnc_id = f'HGNC:99{rank:02}{place}'
            diagnosis.variant_evidence.CopyFrom(
                Record.Rating(level=Record.STRENGTH_MODERATE, reason='A reason for the evidence.')
            )
            diagnosis.segregation.CopyFrom(
                Record.Rating(level=Record.STRENGTH_STRONG, reason='A reason for the segregation.')
            )
            diagnosis.explained_term_ids.append('TST:0000001')
            diagnosis.explained_features.append('A feature explained.')
            diagnosis.gene_facts.CopyFrom(GENE_FACTS_WITH_VALIDITY if place == 1 else GENE_FACTS_WITH_PANELS)
            diagnosis.variants[0].transcript.CopyFrom(
                Record.TranscriptChoice(
                    accession=FACTS_FOUND.annotation.transcript, reason='A reason for the transcript.'
                )
            )
            for position, variant in enumerate(diagnosis.variants, 1):
                variant.reads_checked = True
                variant.facts.CopyFrom(FACTS_FOUND if position == 1 else FACTS_NOT_FOUND)
    return record
