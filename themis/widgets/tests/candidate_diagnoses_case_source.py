"""The source of the candidate diagnoses' case file: records in JSON form, each with the rules it breaks.

`case_files` writes what `cases` returns to apps/web/src/widgets/candidate-diagnoses-cases.test-support.json, which
the Python and the TypeScript suite both read, so the two protovalidate runtimes are held to one table. Nothing here
reads that file: a test reads it through `case_files.CANDIDATE_DIAGNOSES_CASES`, where `ownership_cases` is the
module that reads its committed file for the tests. A record is written with its proto field names and enum value
names, the form `json_format` gives with field names preserved.

A case states the ids it is about. Every other entry, diagnosis and variant gets its id from its place in its list:
`e1`, `d1`, `v1`.
"""

from __future__ import annotations

import base64
from collections.abc import Callable, Sequence
from typing import cast

from themis.widgets import asset
from themis.widgets.models import candidate_diagnoses_pb2

type Json = dict[str, object]

_HETEROZYGOUS = 'ZYGOSITY_HETEROZYGOUS'
_HOMOZYGOUS = 'ZYGOSITY_HOMOZYGOUS'
_HEMIZYGOUS = 'ZYGOSITY_HEMIZYGOUS'
_ZYGOSITY_UNKNOWN = 'ZYGOSITY_UNKNOWN'
_HOMOPLASMIC = 'ZYGOSITY_HOMOPLASMIC'
_HETEROPLASMIC = 'ZYGOSITY_HETEROPLASMIC'
_TRANS = 'PHASE_TRANS'
_CIS = 'PHASE_CIS'
_PHASE_UNKNOWN = 'PHASE_UNKNOWN'
_PHASES = {_TRANS: 'in trans', _CIS: 'in cis', _PHASE_UNKNOWN: 'of unknown phase'}
_DOMINANT = 'INHERITANCE_AUTOSOMAL_DOMINANT'
_RECESSIVE = 'INHERITANCE_AUTOSOMAL_RECESSIVE'
_IMPRINTED = 'INHERITANCE_IMPRINTED'
_PATERNAL = 'PARENT_OF_ORIGIN_PATERNAL'
_MATERNAL = 'PARENT_OF_ORIGIN_MATERNAL'
_ISODISOMY = 'DISOMY_ISODISOMY'
_HETERODISOMY = 'DISOMY_HETERODISOMY'
_DE_NOVO = 'ORIGIN_DE_NOVO'
_FROM_MOTHER = 'ORIGIN_MATERNAL'
_FROM_FATHER = 'ORIGIN_PATERNAL'
_FROM_BOTH = 'ORIGIN_BIPARENTAL'
_ORIGINS = {
    _DE_NOVO: 'de novo',
    _FROM_MOTHER: 'from the mother',
    _FROM_FATHER: 'from the father',
    _FROM_BOTH: 'from both parents',
    'ORIGIN_INHERITED': 'from a parent that the data do not show',
    'ORIGIN_UNKNOWN': 'of unknown origin',
}
_DISOMIES = {_ISODISOMY: 'an isodisomy', _HETERODISOMY: 'a heterodisomy', 'DISOMY_MIXED': 'mixed'}
_STRONG = 'STRENGTH_STRONG'
_MODERATE = 'STRENGTH_MODERATE'
_WEAK = 'STRENGTH_WEAK'
_LEVELS = {_STRONG: 'strong', _MODERATE: 'moderate', _WEAK: 'weak'}
_OUTCOMES = {
    'OUTCOME_STRONG_CANDIDATE': 'a strong candidate',
    'OUTCOME_POSSIBLE_CANDIDATE': 'a possible candidate',
    'OUTCOME_NO_STRONG_CANDIDATE': 'no strong candidate',
}
_VERDICTS = {'VERDICT_VIABLE': 'viable', 'VERDICT_FOLLOW_UP': 'to follow up', 'VERDICT_NOT_VIABLE': 'not viable'}
# What the family's tables state of a call, each with the words a case calls it by.
_CALLS_STATED: dict[str, Json] = {
    'two alleles of which one is the allele': {'genotype': '0/1', 'carries': True, 'zygosity': 'ZYGOSITY_HET'},
    'two phased alleles of which one is the allele': {'genotype': '1|0', 'carries': True, 'zygosity': 'ZYGOSITY_HET'},
    'two alleles that are both the allele': {'genotype': '1/1', 'carries': True, 'zygosity': 'ZYGOSITY_HOM_ALT'},
    'one allele that is the allele': {'genotype': '1', 'carries': True, 'zygosity': 'ZYGOSITY_HOM_ALT'},
    'two alleles of which none is the allele': {'genotype': '0/0', 'carries': False, 'zygosity': 'ZYGOSITY_HOM_REF'},
    'one allele that is not the allele': {'genotype': '0', 'carries': False, 'zygosity': 'ZYGOSITY_HOM_REF'},
    'the allele beside a missing allele': {'genotype': './1', 'carries': True},
    'two missing alleles': {'genotype': './.'},
    'no genotype, of a member who does not carry': {'carries': False},
}
_VARIANT_BLOCKS = ['BLOCK_CALLS', 'BLOCK_ANNOTATION', 'BLOCK_POPULATION', 'BLOCK_SCORES', 'BLOCK_CLINVAR']
_GENE_BLOCKS = ['BLOCK_VALIDITY', 'BLOCK_PANELS', 'BLOCK_TRANSCRIPT_MAP']
_PREDICTORS = {
    'PREDICTOR_REVEL': 'REVEL',
    'PREDICTOR_ALPHAMISSENSE': "AlphaMissense's main file",
    'PREDICTOR_ALPHAMISSENSE_ISOFORM': "AlphaMissense's file of isoforms",
    'PREDICTOR_ALPHAMISSENSE_MAX': "AlphaMissense's highest score",
    'PREDICTOR_SPLICEAI_MAX': "SpliceAI2's highest score",
}
_CONFIDENCES = {
    'CONFIDENCE_GREEN': 'green',
    'CONFIDENCE_AMBER': 'amber',
    'CONFIDENCE_RED': 'red',
    'CONFIDENCE_NO_LIST': 'no list',
}

_PHASE_WITH_VARIANTS = 'candidate_diagnosis.phase_with_variants'
_DISTINCT = 'candidate_diagnosis.variants.distinct'
_DISTINCT_DIAGNOSES = 'entry.diagnoses.distinct_variants'
_END_WITH_SYMBOLIC = 'variant.end_with_symbolic_alt'
_END_NOT_BEFORE_POS = 'variant.end_not_before_pos'
_LAST_BASE_WITHIN_CHROMOSOME = 'variant.last_base_within_chromosome'
_SYMBOLIC_REF = 'variant.symbolic_ref_one_base'
_ALT_DIFFERS = 'variant.alt_differs_from_ref'
_ZYGOSITY_UNLESS_UPD = 'variant.zygosity_unless_upd'
_ORIGIN_UNLESS_UPD = 'variant.origin_unless_upd'
_PARENT_WITH_UPD = 'variant.parent_of_origin_with_upd'
_DISOMY_ONLY_ON_UPD = 'variant.disomy_only_on_upd'
_LONE_UPD_IMPRINTED = 'candidate_diagnosis.lone_upd_imprinted'
_ONE_UPD = 'candidate_diagnosis.variants.one_upd'
_TRANSCRIPT_WITH_GENE = 'candidate_diagnosis.transcript_with_gene'
_GENE_FACTS_WITH_GENE = 'candidate_diagnosis.gene_facts_with_gene'
_ANNOTATION_ON_NAMED = 'variant.annotation_on_named_transcript'
_DISEASE_NON_BLANK = 'candidate_diagnosis.disease.non_blank'
_TRANSCRIPT_REASON_NON_BLANK = 'transcript_choice.reason.non_blank'
_CANDIDATE_NON_BLANK = 'set_aside.candidate.non_blank'
_SET_ASIDE_REASON_NON_BLANK = 'set_aside.reason.non_blank'
_EXPLAINED_FEATURE_LINE = 'candidate_diagnosis.explained_features.single_spaced_line'
_UNEXPLAINED_FEATURE_LINE = 'entry.unexplained_features.single_spaced_line'
_EXPLAINED_FEATURE_NO_TERM_ID = 'candidate_diagnosis.explained_features.no_term_id'
_UNEXPLAINED_FEATURE_NO_TERM_ID = 'entry.unexplained_features.no_term_id'
_EMPTY_LIST_OUTCOME = 'candidate_diagnoses.empty_list_outcome'
_NO_RECORD = 'clinvar.no_record_holds_nothing'
_CONSTRAINT_STATES_A_VALUE = 'constraint.states_a_value'
# A term that is not the term of `_VALIDITY`.
_OTHER_TERM = 'MONDO:9999800'
_PATTERN = 'string.pattern'
_MAX_LEN = 'string.max_len'
_MIN_LEN = 'string.min_len'
_MAX_ITEMS = 'repeated.max_items'

_SNV: Json = {
    'chrom': 'chr7',
    'pos': 2000300,
    'ref': 'C',
    'alt': 'T',
    'zygosity': _HETEROZYGOUS,
    'origin': _FROM_MOTHER,
}
_DELETION: Json = {
    'chrom': 'chr7',
    'pos': 2004500,
    'ref': 'T',
    'alt': '<DEL>',
    'end': 2009800,
    'zygosity': _HETEROZYGOUS,
    'origin': _FROM_FATHER,
}
_ELSEWHERE: Json = {
    'chrom': 'chr2',
    'pos': 1000200,
    'ref': 'G',
    'alt': 'A',
    'zygosity': _HETEROZYGOUS,
    'origin': _DE_NOVO,
}
_THIRD: Json = {
    'chrom': 'chrX',
    'pos': 3000400,
    'ref': 'A',
    'alt': 'AT',
    'zygosity': _HEMIZYGOUS,
    'origin': _FROM_MOTHER,
}
_FOURTH: Json = {
    'chrom': 'chr11',
    'pos': 4000500,
    'ref': 'TG',
    'alt': 'T',
    'zygosity': _HOMOZYGOUS,
    'origin': _FROM_BOTH,
}
_MITOCHONDRIAL: Json = {
    'chrom': 'chrM',
    'pos': 5000,
    'ref': 'A',
    'alt': 'G',
    'zygosity': _HETEROPLASMIC,
    'origin': _FROM_MOTHER,
}
# The whole of chr11, the chromosome of `_FOURTH`.
_UPD: Json = {
    'chrom': 'chr11',
    'pos': 1,
    'ref': 'N',
    'alt': '<UPD>',
    'end': 135086622,
    'parent_of_origin': _MATERNAL,
}
_ALLELE_LENGTH = 5000
# A length for a text of a source, which the contract gives no upper limit: that of a name that writes out an
# insertion of some 2,500 bases.
_SOURCE_TEXT_LENGTH = 2500
# What a search that found no candidate writes.
_EMPTY_LIST = candidate_diagnoses_pb2.CandidateDiagnoses(
    outcome=candidate_diagnoses_pb2.CandidateDiagnoses.OUTCOME_NO_STRONG_CANDIDATE
)
_ID_LENGTH = 128
_TERM_LENGTH = 32
_TERMS = 128
_FEATURES = 32
_DOC_ID = '0f8fad5b-d9cb-469f-a165-70867728950e'
_GENE = 'HGNC:99990'
_OTHER_GENE = 'HGNC:99991'
_MALFORMED_GENES = [
    '1',
    'hgnc:1',
    'GENE1',
    'HGNC:',
    'HGNC:0',
    'HGNC:01',
    'HGNC:12345678',
    'HGNC:1, HGNC:2',
    'HGNC:1\n',
    'xHGNC:1',
]
_NAMED = 'NM_000000.2'
_OTHER_NAMED = 'ENST00000000000.3'
_CHOICE: Json = {'accession': _NAMED, 'reason': 'The exon that holds the variant is in this transcript alone.'}
_ACCESSIONS = [_NAMED, 'NR_000000.1', _OTHER_NAMED, 'NM_1.10']
_MALFORMED_ACCESSIONS = [
    'NM_000000',
    'ENST00000000000',
    'XM_000000.1',
    'NP_000000.1',
    'ENSG00000000000.1',
    'nm_000000.2',
    'NM_000000.',
    'NM_.2',
    'NM_000000.2, NM_000000.3',
    'NM_000000.2\n',
    'xNM_000000.2',
]

_TABLES: Json = {'name': 'variants', 'versions': ['tables-2026-01']}
_GNOMAD: Json = {'name': 'Gnomad.DescribeVariant', 'versions': ['gnomad_r4']}
_VEP: Json = {'name': 'Vep.Annotate', 'versions': ['VEP 114', 'GRCh38']}
_CLINVAR_SOURCE: Json = {'name': 'ClinVar.DescribeVariant', 'versions': ['2026-01']}
_GENE_DISEASE: Json = {'name': 'GeneDisease.DescribeGene', 'versions': ['2026-01']}
_PANELAPP: Json = {'name': 'panelapp_australia.entries', 'versions': ['2026-01']}
_CALL: Json = {
    'sample_id': 'S-01',
    'genotype': '0/1',
    'carries': True,
    'zygosity': 'ZYGOSITY_HET',
    'depth': 31,
    'alt_reads': 15,
    'genotype_quality': 99,
}
_REFERENCE_CALL: Json = {'sample_id': 'S-02', 'genotype': '0/0', 'carries': False, 'zygosity': 'ZYGOSITY_HOM_REF'}
_ANNOTATION: Json = {
    'transcript': 'NM_000000.0',
    'mane_select': True,
    'hgvs_c': 'NM_000000.0:c.100C>T',
    'hgvs_p': 'NP_000000.0:p.(Arg34Trp)',
    'hgvs_g': 'NC_000007.14:g.2000300C>T',
    'consequences': ['missense_variant', 'splice_region_variant'],
    'gene_symbol': 'GENE1',
    'source': _VEP,
}
_ANCESTRY: Json = {'group': 'nfe', 'allele_count': '2', 'allele_number': '68000', 'homozygotes': '1'}
# A 64-bit count is a string in a record's JSON form.
_JOINT: Json = {'allele_count': '5', 'homozygotes': '1', 'frequency': 0.00002}
_EXOMES: Json = {
    'allele_count': '3',
    'allele_number': '152000',
    'homozygotes': '1',
    'hemizygotes': '2',
    'by_ancestry': [_ANCESTRY],
}
_GENOMES: Json = {
    'allele_count': '2',
    'allele_number': '76000',
    'by_ancestry': [{'group': 'ami', 'allele_count': '1', 'allele_number': '900'}],
}
_POPULATION: Json = {'joint': _JOINT, 'exomes': _EXOMES, 'genomes': _GENOMES, 'source': _GNOMAD}
_SCORE: Json = {'predictor': 'PREDICTOR_REVEL', 'score': 0.31, 'source': _TABLES}
_PICK: Json = {
    'predictor': 'PREDICTOR_ALPHAMISSENSE',
    'score': 0.27,
    'policy_pick': True,
    'points': '2.0',
    'source': _TABLES,
}
_CLINVAR: Json = {
    'variation_id': 'VCV000000001.2',
    'classification': 'Uncertain significance',
    'review_stars': 1,
    'conditions': ['Example syndrome, type 1', 'not provided'],
    'source': _CLINVAR_SOURCE,
}
# Each value is a sum of powers of two, which a 32-bit field holds exactly, so the JSON form writes it back as it is.
_CONSTRAINT: Json = {
    'regional_missense': {'observed_expected': 0.375, 'high_coverage': True},
    'mpc': 1.5,
    'genomic_z': 2.75,
    'source': {
        'name': 'variants, transcripts',
        'versions': [
            'genomic_constraint: file example-windows.txt',
            'mcr: file example-regions.tsv',
            'mpc: file example-scores.tsv',
        ],
    },
}
_GAP: Json = {'block': 'BLOCK_POPULATION', 'reason': 'no evidence service takes a symbolic allele'}
_VALIDITY: Json = {
    'source': 'ClinGen Gene Validity',
    'disease': 'Example syndrome, type 1',
    'ontology_id': 'MONDO:9999900',
    'statements': [{'classification': 'Definitive'}],
    'inheritance': 'Autosomal dominant',
}
# A curation whose submitters state different classifications.
_DISPUTED_VALIDITY: Json = {
    'source': 'GenCC',
    'disease': 'Example syndrome, type 1',
    'ontology_id': 'MONDO:9999900',
    'statements': [
        {'submitter': 'Example Submitter A', 'classification': 'Definitive', 'date': '2018-03-30 13:31:56'},
        {
            'submitter': 'Example Submitter B',
            'classification': 'Disputed Evidence',
            'date': '2024-08-29T00:00:00.000000Z',
        },
        {'submitter': 'Example Submitter C', 'classification': 'Supportive', 'date': '2021-09-14'},
        {'submitter': 'Example Submitter D', 'classification': 'Limited'},
    ],
    'inheritance': 'Autosomal dominant',
}
# A curation that ClinGen's table holds twice: two statements without a submitter, which their dates tell apart.
_VALIDITY_CURATED_TWICE: Json = {
    'source': 'ClinGen Gene Validity',
    'disease': 'Example syndrome, type 1',
    'ontology_id': 'MONDO:9999900',
    'statements': [
        {'classification': 'Limited', 'date': '2023-05-02T16:00:00.000Z'},
        {'classification': 'Definitive', 'date': '2019-11-20T17:00:00.000Z'},
    ],
    'inheritance': 'AD',
}
_PANEL: Json = {
    'panel': 'Example panel',
    'confidence': 'CONFIDENCE_GREEN',
    'inheritance': 'Monoallelic',
    'panel_id': 9907,
}
_DISPUTED_VALIDITY_STATEMENT: Json = {'submitter': 'Example Submitter A', 'classification': 'Definitive'}
# What the rules ask of an element, for the lists that are filled to their bounds.
_BARE_VALIDITY: Json = {'source': 'GenCC', 'statements': [{'classification': 'Supportive'}]}
_BARE_PANEL: Json = {'panel': 'Example panel', 'confidence': 'CONFIDENCE_AMBER'}
# A transcript of one exon on the plus strand with one variant on it, as a transcript map states it. A 64-bit
# coordinate is a string in a record's JSON form.
_MAP_VARIANT: Json = {
    'label': 'c.100C>T',
    'genomic': {'start': '2000300', 'end': '2000300'},
    'consequence': 'MOLECULAR_CONSEQUENCE_MISSENSE_VARIANT',
}
_MAP_TRACK: Json = {
    'label': 'Candidate variants',
    'variants': {'items': [_MAP_VARIANT], 'spec': {'method': "Placed from the family's tables."}},
}
_TRANSCRIPT_MAP: Json = {
    'transcript': {
        'accession': 'NM_000000.0',
        'gene_symbol': 'GENE1',
        'protein': 'NP_000000.0',
        'genome_build': 'GRCh38',
        'chromosome_accession': 'NC_000007.14',
        'strand': 1,
        'mane_select': True,
        'coding_length': 300,
        'exons': [
            {
                'start': 1,
                'end': 400,
                'genomic': {'start': '2000101', 'end': '2000500'},
                'runs': [{'start': 1, 'genomic_start': '2000101', 'length': 400}],
            }
        ],
        'cds_start': 101,
    },
    'tracks': [_MAP_TRACK],
    'provenance': [{'source': 'RefSeq release', 'dataset_versions': ['release-2026-01']}],
}
# Each block of a variant and of a gene, with the facts that hold it filled.
_VARIANT_BLOCKS_HELD: dict[str, Json] = {
    'BLOCK_CALLS': {'calls': [_CALL], 'calls_source': _TABLES},
    'BLOCK_ANNOTATION': {'annotation': _ANNOTATION},
    'BLOCK_POPULATION': {'population': _POPULATION},
    'BLOCK_SCORES': {'scores': [_SCORE]},
    'BLOCK_CLINVAR': {'clinvar': _CLINVAR},
}
_GENE_BLOCKS_HELD: dict[str, Json] = {
    'BLOCK_VALIDITY': {'validity': [_VALIDITY], 'validity_source': _GENE_DISEASE},
    'BLOCK_PANELS': {'panels': [_PANEL], 'panels_source': _PANELAPP},
    'BLOCK_TRANSCRIPT_MAP': {'transcript_map': _TRANSCRIPT_MAP},
}


# A list as a run and a user leave it: a call and a sentence on the whole, an entry with its reasoning and its
# ratings, which a user has judged, an entry of two diagnoses claimed together, one of a mitochondrial diagnosis,
# one of a uniparental disomy, and a candidate set aside. Variants hold their facts, and diagnoses their genes'.
JSON_FORM: Json = {
    'ranked': [
        {
            'id': 'e-first',
            'diagnoses': [
                {
                    'id': 'd-first',
                    'variants': [
                        _ELSEWHERE
                        | {
                            'id': 'chr2:1000200:G>A',
                            'reads_checked': True,
                            'facts': {
                                'calls': [_CALL, _REFERENCE_CALL | {'depth': 0}],
                                'calls_source': _TABLES,
                                'annotation': _ANNOTATION,
                                'population': _POPULATION,
                                'scores': [_SCORE, _PICK],
                                'gaps': [{'block': 'BLOCK_CLINVAR', 'reason': 'the lookup found no accession'}],
                                'constraint': _CONSTRAINT,
                            },
                        }
                    ],
                    'disease': 'Example syndrome, type 1',
                    'ontology_id': 'MONDO:9999900',
                    'inheritance': _DOMINANT,
                    'hgnc_id': _GENE,
                    'variant_evidence': {'level': _MODERATE, 'reason': 'No functional study of the variant.'},
                    'segregation': {'level': _STRONG, 'reason': 'Neither unaffected parent carries the variant.'},
                    'explained_term_ids': ['HP:0001250', 'HP:0001263'],
                    'explained_features': ['Absent deep tendon reflexes'],
                    'gene_facts': {
                        'gene_symbol': 'GENE1',
                        'validity': [_VALIDITY],
                        'validity_source': _GENE_DISEASE,
                        'panels': [_PANEL],
                        'panels_source': _PANELAPP,
                        'transcript_map': _TRANSCRIPT_MAP,
                    },
                }
            ],
            'phenotype_fit': {'level': _STRONG},
            'unexplained_term_ids': ['HP:0004322'],
            'unexplained_features': ['Murmur noted at two weeks'],
            'rationale': 'The variant arose in the affected child and the disease matches the seizures.',
            'against': 'The short stature is not part of the disease.',
            'citations': [{'doc_id': _DOC_ID, 'quote': 'seizures in every reported patient'}, {'doc_id': _DOC_ID}],
            'verdict': 'VERDICT_FOLLOW_UP',
            'note': 'Ask for the growth charts.',
        },
        {
            'id': 'e-second',
            'diagnoses': [
                {
                    'id': 'd-three',
                    'variants': [
                        _SNV
                        | {
                            'id': 'v-snv',
                            'transcript': _CHOICE,
                            'facts': {
                                'annotation': {
                                    'transcript': _NAMED,
                                    'hgvs_c': f'{_NAMED}:c.64C>T',
                                    'source': _TABLES,
                                }
                            },
                        },
                        _SNV | {'id': 'v-next', 'pos': 2000301, 'ref': 'A', 'alt': 'G'},
                        _DELETION | {'id': 'v-deletion', 'facts': {}},
                    ],
                    'phase': _TRANS,
                    'disease': 'Example enzyme deficiency',
                    'inheritance': _RECESSIVE,
                    'hgnc_id': _OTHER_GENE,
                    'gene_facts': {
                        'gaps': [
                            {'block': 'BLOCK_VALIDITY', 'reason': 'no curation of the gene'},
                            {'block': 'BLOCK_TRANSCRIPT_MAP', 'reason': 'the release holds no such transcript'},
                        ]
                    },
                },
                {
                    'id': 'd-third',
                    'variants': [
                        _THIRD
                        | {
                            'id': 'v-third',
                            'facts': {
                                'population': {'source': _GNOMAD},
                                'clinvar': {'no_record': True, 'source': _CLINVAR_SOURCE},
                            },
                        }
                    ],
                    'disease': 'Example myopathy',
                    'ontology_id': 'ORPHA:000000',
                    'inheritance': 'INHERITANCE_X_LINKED_RECESSIVE',
                    'variant_evidence': {'level': _WEAK},
                },
            ],
            'phenotype_fit': {'level': _WEAK, 'reason': 'Neither disease explains the seizures.'},
        },
        {
            'id': 'e-third',
            'diagnoses': [
                {
                    'id': 'd-mitochondrial',
                    'variants': [_MITOCHONDRIAL | {'id': 'v-mitochondrial', 'facts': {'clinvar': _CLINVAR}}],
                    'disease': 'Example mitochondrial disorder',
                    'ontology_id': 'OMIM:000000',
                    'inheritance': 'INHERITANCE_MITOCHONDRIAL',
                }
            ],
        },
        {
            'id': 'e-fourth',
            'diagnoses': [
                {
                    'id': 'd-disomy',
                    'variants': [_UPD | {'id': 'v-disomy', 'disomy': _ISODISOMY}],
                    'disease': 'Example imprinting disorder',
                    'inheritance': _IMPRINTED,
                }
            ],
        },
    ],
    'outcome': 'OUTCOME_POSSIBLE_CANDIDATE',
    'summary': 'One de novo variant may explain the seizures, and its effect is not shown.',
    'set_aside': [{'candidate': 'GENE2', 'reason': 'The variant is common in the population callset.'}],
}


def _diagnosis(variants: Sequence[Json] = (_SNV,), **changes: object) -> Json:
    """One diagnosis that breaks no rule, with `changes` laid over its fields.

    It states its variants in trans where it holds two or more that are no uniparental disomy.
    """
    counted = [variant for variant in variants if variant['alt'] != '<UPD>']
    phase: Json = {'phase': _TRANS} if len(counted) >= 2 else {}
    return (
        {'variants': list(variants)}
        | phase
        | {'disease': 'Example syndrome, type 1', 'inheritance': _DOMINANT}
        | changes
    )


def _entry(*diagnoses: Json, **changes: object) -> Json:
    """One entry that claims `diagnoses` together, with `changes` laid over its fields."""
    return {'diagnoses': list(diagnoses)} | changes


def _list(*entries: Json, **changes: object) -> Json:
    """The list of `entries`, with `changes` laid over its fields."""
    return {'ranked': list(entries)} | changes


def _empty(**changes: object) -> Json:
    """The list of no entry, which calls no strong candidate, with `changes` laid over its fields."""
    return _list(outcome='OUTCOME_NO_STRONG_CANDIDATE') | changes


def _of(diagnosis: Json) -> Json:
    """The list of one entry holding `diagnosis` alone."""
    return _list(_entry(diagnosis))


def _naming(variant: Json) -> Json:
    """The list whose one diagnosis names `variant` alone."""
    return _of(_diagnosis([variant]))


def _imprinted(upd: Json) -> Json:
    """The list whose one diagnosis is the uniparental disomy `upd` alone, under the imprinted mode."""
    return _of(_diagnosis([upd], inheritance=_IMPRINTED))


def _unphased(*variants: Json, **changes: object) -> Json:
    """One recessive diagnosis that holds `variants` and states no phase, with `changes` laid over its fields."""
    stated: Json = {'variants': list(variants), 'disease': 'Example syndrome, type 1', 'inheritance': _RECESSIVE}
    return stated | changes


def _beside(*variants: Json, **changes: object) -> Json:
    """The list of one entry holding `_unphased(*variants, **changes)` alone."""
    return _of(_unphased(*variants, **changes))


def _two(first: Json, second: Json) -> Json:
    """The list of one entry of two diagnoses, each naming one of the two variants alone."""
    return _list(_entry(_diagnosis([first]), _diagnosis([second])))


def _stating(**fields: object) -> Json:
    """The list of one entry of one diagnosis, the entry stating `fields`."""
    return _list(_entry(_diagnosis(), **fields))


def _claiming(**fields: object) -> Json:
    """The list of one entry whose one diagnosis states `fields`."""
    return _of(_diagnosis() | fields)


def _facts(**blocks: object) -> Json:
    """The list whose one variant holds `blocks` as the facts about it."""
    return _naming(_SNV | {'facts': blocks})


def _gene(**blocks: object) -> Json:
    """The list whose one diagnosis rests on `_GENE` and holds `blocks` as the facts about it."""
    return _claiming(hgnc_id=_GENE, gene_facts=blocks)


def _mapped(**changes: object) -> Json:
    """The list whose one diagnosis rests on a gene with `_TRANSCRIPT_MAP`, with `changes` laid over the map."""
    return _gene(transcript_map=_TRANSCRIPT_MAP | changes)


def _map_track(**changes: object) -> Json:
    """`_MAP_TRACK`, with `changes` laid over its variants."""
    return _MAP_TRACK | {'variants': cast('Json', _MAP_TRACK['variants']) | changes}


def _calls(*calls: Json) -> Json:
    return _facts(calls=list(calls), calls_source=_TABLES)


def _scores(*scores: Json) -> Json:
    return _facts(scores=list(scores))


def _of_callsets(**callsets: Json) -> Json:
    """The list whose one variant holds a population block of `callsets`, under its source."""
    return _facts(population={'source': _GNOMAD} | callsets)


def _bare_calls(count: int) -> list[Json]:
    return [{'sample_id': f'S-{number}'} for number in range(count)]


def _sourced(source: Json) -> Json:
    """The list whose one variant holds a population block from `source`."""
    return _facts(population=_POPULATION | {'source': source})


def _row(number: int) -> Json:
    """One of a run of single-base rows on chr7, `number` bases after `_SNV`."""
    return _SNV | {'pos': 2000300 + number}


def _terms(count: int) -> list[str]:
    return [f'HP:{number:07d}' for number in range(1, count + 1)]


def _features(count: int) -> list[str]:
    return [f'Feature {number}' for number in range(1, count + 1)]


def _numbered(elements: object, letter: str) -> list[Json]:
    """`elements` with an id on each that states none: `letter` and its place in the list, from 1."""
    if not isinstance(elements, list):
        raise TypeError(f'{elements!r} is no list')
    listed = cast('list[Json]', elements)
    return [{'id': f'{letter}{place}'} | element for place, element in enumerate(listed, start=1)]


def _identified(record: Json) -> Json:
    """`record` with an id on each entry, diagnosis and variant that states none: `e1`, `d1` and `v1` by place."""
    entries: list[Json] = []
    for entry in _numbered(record['ranked'], 'e'):
        diagnoses = [
            diagnosis | {'variants': _numbered(diagnosis['variants'], 'v')}
            for diagnosis in _numbered(entry['diagnoses'], 'd')
        ]
        entries.append(entry | {'diagnoses': diagnoses})
    return record | {'ranked': entries}


def _accepted_entries() -> list[tuple[str, Json]]:
    largest = _entry(
        _diagnosis([_row(number) for number in range(12)]),
        _diagnosis([_row(number) for number in range(12, 24)]),
        _diagnosis([_row(number) for number in range(24, 35)] + [_UPD | {'chrom': 'chr7', 'end': 159345973}]),
    )
    single = _entry(_diagnosis([_THIRD]), _diagnosis([_FOURTH]), _diagnosis([_ELSEWHERE]))
    three = [_SNV, _DELETION, _row(1)]
    return [
        (
            'ten entries of three diagnoses each, those of the first entry of twelve variants each',
            _list(largest, *[single] * 9),
        ),
        ('two diagnoses of three variants each', _list(_entry(_diagnosis(three), _diagnosis([_row(2), *three[1:]])))),
        (
            'two diagnoses of which one holds two of the three variants of the other',
            _list(_entry(_diagnosis(three), _diagnosis(three[:2]))),
        ),
        (
            'two diagnoses of which one holds the variants of the other and one more',
            _list(_entry(_diagnosis(three[:2]), _diagnosis(three))),
        ),
        ('two diagnoses whose variants differ in the chromosome alone', _two(_SNV, _SNV | {'chrom': 'chr8'})),
        ('two diagnoses whose variants differ in the position alone', _two(_SNV, _SNV | {'pos': 2000301})),
        (
            'two diagnoses whose variants differ in the reference allele alone',
            _two(_SNV | {'ref': 'C', 'alt': 'G'}, _SNV | {'ref': 'CA', 'alt': 'G'}),
        ),
        ('two diagnoses whose variants differ in the alternate allele alone', _two(_SNV, _SNV | {'alt': 'G'})),
        ('two diagnoses whose variants differ in the end alone', _two(_DELETION, _DELETION | {'end': 2009900})),
        # chr1 with 23 and chr12 with 3 would read alike with nothing between the chromosome and the position.
        (
            'two diagnoses whose chromosome and position hold the same characters in a row',
            _two(_SNV | {'chrom': 'chr1', 'pos': 23}, _SNV | {'chrom': 'chr12', 'pos': 3}),
        ),
        # C with CT and CC with T would read alike with nothing between the two alleles.
        (
            'two diagnoses whose alleles hold the same letters in a row',
            _two(_SNV | {'ref': 'C', 'alt': 'CT'}, _SNV | {'ref': 'CC', 'alt': 'T'}),
        ),
    ]


def _accepted_disomies() -> list[tuple[str, Json]]:
    homozygous = _FOURTH
    return [
        ('a uniparental disomy from the mother', _imprinted(_UPD | {'parent_of_origin': _MATERNAL})),
        ('a uniparental disomy from the father', _imprinted(_UPD | {'parent_of_origin': _PATERNAL})),
        *(
            (f'a uniparental disomy stated as {words}', _imprinted(_UPD | {'disomy': disomy}))
            for disomy, words in _DISOMIES.items()
        ),
        (
            'a uniparental disomy of a part of a chromosome',
            _imprinted(_UPD | {'pos': 20000000, 'ref': 'A', 'end': 30000000}),
        ),
        (
            'a uniparental disomy that ends at the last base of its chromosome',
            _imprinted(_UPD | {'chrom': 'chrX', 'end': 156040895}),
        ),
        ('a sequence variant under the imprinted mode', _of(_diagnosis([_SNV], inheritance=_IMPRINTED))),
        ('a symbolic deletion under the imprinted mode', _of(_diagnosis([_DELETION], inheritance=_IMPRINTED))),
        (
            'a pair of sequence variants under the imprinted mode',
            _of(_diagnosis([_SNV, _SNV | {'pos': 2000301}], inheritance=_IMPRINTED)),
        ),
        (
            'a uniparental disomy beside a variant under the imprinted mode',
            _beside(homozygous, _UPD, inheritance=_IMPRINTED),
        ),
        (
            'a uniparental disomy beside a homozygous variant, with no phase',
            _beside(homozygous, _UPD | {'disomy': _ISODISOMY}),
        ),
        ('a uniparental disomy before a homozygous variant, with no phase', _beside(_UPD, homozygous)),
        ('a uniparental disomy beside a heterozygous variant on another chromosome', _beside(_SNV, _UPD)),
        *(
            (
                f'a uniparental disomy beside two variants {words}',
                _beside(homozygous, homozygous | {'pos': 4000600}, _UPD, phase=phase),
            )
            for phase, words in _PHASES.items()
        ),
        (
            'a uniparental disomy between two variants in trans',
            _beside(homozygous, _UPD, homozygous | {'pos': 4000600}, phase=_TRANS),
        ),
        (
            'a heterodisomy beside two heterozygous variants from the mother, in trans',
            _beside(_SNV, _row(900), _UPD | {'chrom': 'chr7', 'end': 159345973, 'disomy': _HETERODISOMY}, phase=_TRANS),
        ),
        (
            'seven variants and a uniparental disomy',
            _beside(*[_row(number) for number in range(7)], _UPD, phase=_CIS),
        ),
        (
            'an imprinted diagnosis and one of the same uniparental disomy beside a variant',
            _list(_entry(_diagnosis([_UPD], inheritance=_IMPRINTED), _unphased(homozygous, _UPD))),
        ),
    ]


def _accepted_ratings() -> list[tuple[str, Json]]:
    weak: Json = {'level': _WEAK}
    thin = _diagnosis(inheritance=_RECESSIVE, variant_evidence=weak)
    return [
        ('an entry that fits poorly', _stating(phenotype_fit=weak)),
        ('a recessive diagnosis of one heterozygous variant, with thin evidence', _of(thin)),
        ('an entry that fits poorly, of a diagnosis with thin evidence', _list(_entry(thin, phenotype_fit=weak))),
        (
            'an entry of two diagnoses that fits poorly, one of them with thin evidence',
            _list(_entry(_diagnosis([_THIRD]), thin, phenotype_fit=weak)),
        ),
        *((f'a {words} phenotype fit', _stating(phenotype_fit={'level': level})) for level, words in _LEVELS.items()),
        *(
            (f'{words} variant evidence', _claiming(variant_evidence={'level': level}))
            for level, words in _LEVELS.items()
        ),
        *((f'{words} segregation', _claiming(segregation={'level': level})) for level, words in _LEVELS.items()),
        (
            'a phenotype fit with its reason',
            _stating(phenotype_fit={'level': _MODERATE, 'reason': 'The short stature stays open.'}),
        ),
        (
            'variant evidence with its reason',
            _claiming(variant_evidence={'level': _STRONG, 'reason': 'A known disease variant, de novo.'}),
        ),
        (
            'segregation with its reason',
            _claiming(segregation={'level': _WEAK, 'reason': 'An affected sibling does not carry the variant.'}),
        ),
    ]


def _accepted_ids() -> list[tuple[str, Json]]:
    marks = 'chr7:2000300:C>T|chr7:2004500:T><DEL>+a_b.c-d'
    return [
        ('ids of one character', _list(_entry(_diagnosis([_SNV | {'id': 'v'}], id='d'), id='e'))),
        (
            f'ids of {_ID_LENGTH} characters',
            _list(
                _entry(_diagnosis([_SNV | {'id': 'v' * _ID_LENGTH}], id='d' * _ID_LENGTH), id='e' * _ID_LENGTH),
            ),
        ),
        ('ids that hold every admitted mark', _list(_entry(_diagnosis([_SNV | {'id': marks}], id=marks), id=marks))),
    ]


def _accepted_list() -> list[tuple[str, Json]]:
    return [
        ('an empty list that calls no strong candidate', _empty()),
        ('a list of one entry with no call', _list(_entry(_diagnosis()))),
        *(
            (f'{words} called on a list of one entry', _list(_entry(_diagnosis()), outcome=outcome))
            for outcome, words in _OUTCOMES.items()
        ),
        ('a list with its summary', _list(_entry(_diagnosis()), summary='One candidate explains the seizures.')),
        ('an empty list with its summary', _empty(summary='No candidate was found.')),
        ('a candidate set aside from an empty list', _empty(set_aside=[{'candidate': 'GENE2', 'reason': 'common'}])),
        (
            'fifty candidates set aside',
            _empty(set_aside=[{'candidate': f'GENE{number}', 'reason': 'common'} for number in range(1, 51)]),
        ),
        ('one candidate set aside twice', _empty(set_aside=[{'candidate': 'GENE2', 'reason': 'common'}] * 2)),
    ]


def _accepted_judgement() -> list[tuple[str, Json]]:
    return [
        ('a diagnosis that rests on a gene', _claiming(hgnc_id=_GENE)),
        ('an HGNC id of one digit', _claiming(hgnc_id='HGNC:1')),
        ('an HGNC id of seven digits', _claiming(hgnc_id='HGNC:1234567')),
        ('a diagnosis that explains a term', _claiming(explained_term_ids=['HP:0001250'])),
        (f'a diagnosis that explains {_TERMS} terms', _claiming(explained_term_ids=_terms(_TERMS))),
        ('an entry that leaves a term unexplained', _stating(unexplained_term_ids=['HP:0001250'])),
        (f'an entry that leaves {_TERMS} terms unexplained', _stating(unexplained_term_ids=_terms(_TERMS))),
        (
            'a term that a diagnosis explains and its entry leaves unexplained',
            _list(_entry(_diagnosis(explained_term_ids=['HP:0001250']), unexplained_term_ids=['HP:0001250'])),
        ),
        (
            f'a term id of {_TERM_LENGTH} characters',
            _claiming(explained_term_ids=['HP:' + '0' * (_TERM_LENGTH - 3)]),
        ),
        ('a term id from another ontology', _claiming(explained_term_ids=['MP:0000001'])),
        ('a term id of letters, digits and underscores', _claiming(explained_term_ids=['Ab_1:c_2'])),
        ('a term id of one character on each side', _claiming(explained_term_ids=['a:1'])),
        ('a diagnosis that explains a feature', _claiming(explained_features=['Optic atrophy'])),
        (f'a diagnosis that explains {_FEATURES} features', _claiming(explained_features=_features(_FEATURES))),
        ('an entry that leaves a feature unexplained', _stating(unexplained_features=['Optic atrophy'])),
        (
            f'an entry that leaves {_FEATURES} features unexplained',
            _stating(unexplained_features=_features(_FEATURES)),
        ),
        (
            'a feature that a diagnosis explains and its entry leaves unexplained',
            _list(_entry(_diagnosis(explained_features=['Optic atrophy']), unexplained_features=['Optic atrophy'])),
        ),
        ('a feature that holds a colon between words', _claiming(explained_features=['Hearing loss: both ears'])),
        ('a feature that holds a term id among its words', _claiming(explained_features=['Seizure (HP:0001250)'])),
        ('a feature of a short label, a colon and a value', _claiming(explained_features=['IQ:70'])),
        ('a feature with a letter outside ASCII', _claiming(explained_features=['Café-au-lait macules'])),
        (
            'a diagnosis that explains a term and a feature',
            _claiming(explained_term_ids=['HP:0001250'], explained_features=['Optic atrophy']),
        ),
        ('an entry with a citation of a passage', _stating(citations=[{'doc_id': _DOC_ID, 'quote': 'a passage'}])),
        ('an entry with a citation of a whole paper', _stating(citations=[{'doc_id': _DOC_ID}])),
        ('an entry with ten citations', _stating(citations=[{'doc_id': _DOC_ID}] * 10)),
        *((f'an entry a user judged {words}', _stating(verdict=verdict)) for verdict, words in _VERDICTS.items()),
        ('a variant whose reads a user checked', _naming(_SNV | {'reads_checked': True})),
    ]


def _on(*variants: Json, **changes: object) -> Json:
    """The list whose one diagnosis rests on `_GENE` and names `variants`, with `changes` laid over its fields."""
    return _of(_diagnosis(variants, hgnc_id=_GENE, **changes))


def _accepted_transcripts() -> list[tuple[str, Json]]:
    return [
        *(
            (
                f'a variant that names the transcript {accession}',
                _on(_SNV | {'transcript': _CHOICE | {'accession': accession}}),
            )
            for accession in _ACCESSIONS
        ),
        ('a structural variant that names a transcript', _on(_DELETION | {'transcript': _CHOICE})),
        (
            'a pair of which one variant names a transcript',
            _on(_SNV | {'transcript': _CHOICE}, _SNV | {'pos': 2000900}),
        ),
        (
            'a pair whose variants name two transcripts',
            _on(
                _SNV | {'transcript': _CHOICE},
                _SNV | {'pos': 2000900, 'transcript': _CHOICE | {'accession': _OTHER_NAMED}},
            ),
        ),
        (
            'three variants that name three transcripts',
            _on(
                _SNV | {'transcript': _CHOICE},
                _row(1) | {'transcript': _CHOICE | {'accession': _OTHER_NAMED}},
                _row(2) | {'transcript': _CHOICE | {'accession': 'NR_000000.1'}},
            ),
        ),
        (
            'a variant on a named transcript whose annotation is on it',
            _on(_SNV | {'transcript': _CHOICE, 'facts': {'annotation': _ANNOTATION | {'transcript': _NAMED}}}),
        ),
        (
            'a variant on a named transcript whose annotation states no transcript',
            _on(
                _SNV
                | {
                    'transcript': _CHOICE,
                    'facts': {'annotation': {'hgvs_g': 'NC_000007.14:g.2000300C>T', 'source': _TABLES}},
                }
            ),
        ),
        (
            'a variant on a named transcript whose facts hold no annotation',
            _on(_SNV | {'transcript': _CHOICE, 'facts': {'gaps': [_GAP]}}),
        ),
        (
            'a variant that names no transcript, with an annotation on one',
            _on(_SNV | {'facts': {'annotation': _ANNOTATION}}),
        ),
        (
            'two entries that name one variant of one gene on two transcripts',
            _list(
                _entry(_diagnosis([_SNV | {'transcript': _CHOICE}], hgnc_id=_GENE)),
                _entry(_diagnosis([_SNV], hgnc_id=_GENE)),
            ),
        ),
    ]


def _accepted_variant_facts() -> list[tuple[str, Json]]:
    return [
        ('a variant with no block of facts', _facts()),
        (
            'a structural variant with facts',
            _naming(_DELETION | {'facts': {'calls': [_CALL], 'calls_source': _TABLES}}),
        ),
        ('a uniparental disomy with facts', _imprinted(_UPD | {'facts': {'gaps': [_GAP]}})),
        (
            'one variant in two diagnoses, with different facts',
            _list(
                _entry(_diagnosis([_SNV | {'facts': {'gaps': [_GAP]}}])),
                _entry(_diagnosis([_SNV | {'facts': {'clinvar': _CLINVAR}}])),
            ),
        ),
        ('a population block of a variant that the source holds no entry of', _of_callsets()),
        ('a population block of the joint counts alone', _of_callsets(joint=_JOINT)),
        ('a population block of the exome callset alone', _of_callsets(exomes=_EXOMES)),
        ('a population block of the genome callset alone', _of_callsets(genomes=_GENOMES)),
        ('a population block of both callsets and no joint counts', _of_callsets(exomes=_EXOMES, genomes=_GENOMES)),
        ('joint counts that state the allele count alone', _of_callsets(joint={'allele_count': '3'})),
        ('joint counts that state nothing', _of_callsets(joint={})),
        ('a joint frequency of zero', _of_callsets(joint=_JOINT | {'frequency': 0})),
        ('a joint frequency of one', _of_callsets(joint=_JOINT | {'frequency': 1})),
        ('a callset that states its allele count alone', _of_callsets(genomes={'allele_count': '3'})),
        (
            'a callset that states each count as zero',
            _of_callsets(exomes={'allele_number': '0', 'homozygotes': '0', 'hemizygotes': '0'}),
        ),
        (
            'an ancestry group that states each count as zero',
            _of_callsets(
                exomes=_EXOMES | {'by_ancestry': [{'group': 'nfe', 'allele_number': '0', 'homozygotes': '0'}]}
            ),
        ),
        (
            'a callset with 32 ancestry groups',
            _of_callsets(genomes=_GENOMES | {'by_ancestry': [{'group': f'g{n}'} for n in range(32)]}),
        ),
        (
            'a variant with every block of facts',
            _facts(
                calls=[_CALL],
                calls_source=_TABLES,
                annotation=_ANNOTATION,
                population=_POPULATION,
                scores=[_SCORE, _PICK],
                clinvar=_CLINVAR,
                constraint=_CONSTRAINT,
            ),
        ),
        (
            'a constraint block of a genomic z-score below zero alone',
            _facts(constraint={'genomic_z': -0.5, 'source': _TABLES}),
        ),
        ('a constraint block of an MPC score of zero alone', _facts(constraint={'mpc': 0, 'source': _TABLES})),
        (
            'a constraint block of a regional missense ratio alone, with no coverage',
            _facts(constraint={'regional_missense': {'observed_expected': 0.25}, 'source': _TABLES}),
        ),
        (
            'a constraint block of a regional missense ratio of zero alone',
            _facts(constraint={'regional_missense': {'observed_expected': 0}, 'source': _TABLES}),
        ),
        *((f'a call of {words}', _calls({'sample_id': 'S-01'} | stated)) for words, stated in _CALLS_STATED.items()),
        ('a call that states its sample alone', _calls({'sample_id': 'S-01'})),
        (
            'a call with a depth of zero',
            _calls({'sample_id': 'S-01', 'genotype': './.', 'depth': 0, 'alt_reads': 0}),
        ),
        ('calls for two samples', _calls(_CALL, _CALL | {'sample_id': 'S-02'})),
        ('100 calls', _calls(*_bare_calls(100))),
        ('an annotation that states its source alone', _facts(annotation={'source': _VEP})),
        ('a source with no version', _sourced({'name': 'variants'})),
        ('a source with 40 versions', _sourced({'name': 'variants', 'versions': [f'v{n}' for n in range(40)]})),
        ('a score of zero', _scores(_SCORE | {'score': 0})),
        ('a negative score', _scores(_SCORE | {'score': -0.5})),
        ('a score that is the pick of the policy, with its points', _scores(_PICK)),
        ('a score that is the pick of the policy, with no points', _scores(_PICK | {'points': ''})),
        ('the pick of the policy beside another score', _scores(_SCORE, _PICK)),
        *(
            (f'a score of {words}', _scores({'predictor': predictor, 'score': 0.5, 'source': _TABLES}))
            for predictor, words in _PREDICTORS.items()
        ),
        (
            'a score of each predictor',
            _scores(*({'predictor': predictor, 'source': _TABLES} for predictor in _PREDICTORS)),
        ),
        *(
            (f'the points {points!r}', _scores(_PICK | {'points': points}))
            for points in ['0', '0.5', '-1.0', '-0.5', '12', '4.25']
        ),
        ('a variant ClinVar holds no record of', _facts(clinvar={'no_record': True, 'source': _CLINVAR_SOURCE})),
        ('a ClinVar accession with no version', _facts(clinvar=_CLINVAR | {'variation_id': 'VCV000000001'})),
        *(
            (f'the ClinVar accession {a!r}', _facts(clinvar=_CLINVAR | {'variation_id': a}))
            for a in ['RCV000000001.3', '1', 'VCV000000001.2, VCV000000002.1']
        ),
        ('a ClinVar record with no star', _facts(clinvar=_CLINVAR | {'review_stars': 0})),
        ('a ClinVar record with four stars', _facts(clinvar=_CLINVAR | {'review_stars': 4})),
        ('a ClinVar record with no condition', _facts(clinvar=_CLINVAR | {'conditions': []})),
        (
            'a ClinVar record with 150 conditions',
            _facts(clinvar=_CLINVAR | {'conditions': [f'Example condition {n}' for n in range(150)]}),
        ),
        ('a gap line for a variant', _facts(gaps=[_GAP])),
        (
            'a gap line for each block of a variant',
            _facts(gaps=[{'block': block, 'reason': 'no source holds the variant'} for block in _VARIANT_BLOCKS]),
        ),
        *(
            (
                f'a gap line of a variant for {block}, which is present',
                _facts(gaps=[{'block': block, 'reason': 'a part is missing'}], **held),
            )
            for block, held in _VARIANT_BLOCKS_HELD.items()
        ),
    ]


def _accepted_gene_facts() -> list[tuple[str, Json]]:
    gaps = [
        {'block': 'BLOCK_VALIDITY', 'reason': 'no curation'},
        {'block': 'BLOCK_PANELS', 'reason': 'on no panel'},
        {'block': 'BLOCK_TRANSCRIPT_MAP', 'reason': 'the release holds no such transcript'},
    ]
    return [
        ('a gene with no block of facts', _gene()),
        (
            'two diagnoses of one gene, with different facts about it',
            _list(
                _entry(
                    _diagnosis(hgnc_id=_GENE, gene_facts={'gene_symbol': 'GENE1'}),
                    _diagnosis([_THIRD], hgnc_id=_GENE, gene_facts={'gene_symbol': 'GENE1A'}),
                )
            ),
        ),
        ('an annotation with no consequence term', _facts(annotation=_ANNOTATION | {'consequences': []})),
        (
            'an annotation of 50 consequence terms',
            _facts(annotation=_ANNOTATION | {'consequences': ['intron_variant'] * 50}),
        ),
        ('a diagnosis that rests on a gene and holds no facts about it', _claiming(hgnc_id=_GENE)),
        ('a gene by its symbol alone', _gene(gene_symbol='GENE1')),
        (
            'a gene with every block of facts',
            _gene(
                gene_symbol='GENE1',
                validity=[_VALIDITY],
                validity_source=_GENE_DISEASE,
                panels=[_PANEL],
                panels_source=_PANELAPP,
                transcript_map=_TRANSCRIPT_MAP,
            ),
        ),
        ('a transcript map with a track that holds no variant', _mapped(tracks=[_map_track(items=[])])),
        (
            'a validity curation that states its source and one classification alone',
            _gene(validity=[_BARE_VALIDITY], validity_source=_GENE_DISEASE),
        ),
        ('100 validity curations', _gene(validity=[_BARE_VALIDITY] * 100, validity_source=_GENE_DISEASE)),
        (
            'a validity curation whose submitters state different classifications, one of them without a date',
            _gene(validity=[_DISPUTED_VALIDITY], validity_source=_GENE_DISEASE),
        ),
        (
            'a validity curation of two statements without a submitter, each with its date',
            _gene(validity=[_VALIDITY_CURATED_TWICE], validity_source=_GENE_DISEASE),
        ),
        (
            'a validity curation of 100 statements, of which two are of one submitter',
            _gene(
                validity=[_DISPUTED_VALIDITY | {'statements': [_DISPUTED_VALIDITY_STATEMENT] * 100}],
                validity_source=_GENE_DISEASE,
            ),
        ),
        (
            'a curation of another MONDO term than the diagnosis states',
            _claiming(
                hgnc_id=_GENE,
                ontology_id=_OTHER_TERM,
                gene_facts={'validity': [_VALIDITY], 'validity_source': _GENE_DISEASE},
            ),
        ),
        (
            'a curation of a MONDO term in a diagnosis that states an OMIM id',
            _claiming(
                hgnc_id=_GENE,
                ontology_id='OMIM:000000',
                gene_facts={'validity': [_VALIDITY], 'validity_source': _GENE_DISEASE},
            ),
        ),
        *(
            (
                f'a panel that lists the gene as {words}',
                _gene(panels=[_PANEL | {'confidence': confidence}], panels_source=_PANELAPP),
            )
            for confidence, words in _CONFIDENCES.items()
        ),
        (
            'a panel that states its name and its confidence alone',
            _gene(panels=[_BARE_PANEL], panels_source=_PANELAPP),
        ),
        ('300 panels', _gene(panels=[_BARE_PANEL] * 300, panels_source=_PANELAPP)),
        ('a source of validity curations that holds none of the gene', _gene(validity_source=_GENE_DISEASE)),
        ('a source of panels that holds the gene on none', _gene(panels_source=_PANELAPP)),
        ('a gap line for each block of a gene', _gene(gaps=gaps)),
        *(
            (
                f'a gap line of a gene for {block}, which is present',
                _gene(gaps=[{'block': block, 'reason': 'a part is missing'}], **held),
            )
            for block, held in _GENE_BLOCKS_HELD.items()
        ),
    ]


# Each field that holds bounded text: what a case calls it, its bound in characters, and the list that holds a text.
_BOUNDED_TEXT: list[tuple[str, int, Callable[[str], Json]]] = [
    ('a summary', 400, lambda text: _empty(summary=text)),
    ('a reason of a phenotype fit', 300, lambda text: _stating(phenotype_fit={'level': _WEAK, 'reason': text})),
    ('a reason of variant evidence', 300, lambda text: _claiming(variant_evidence={'level': _WEAK, 'reason': text})),
    ('a reason of segregation', 300, lambda text: _claiming(segregation={'level': _WEAK, 'reason': text})),
    ('a rationale', 2000, lambda text: _stating(rationale=text)),
    ('a statement of what speaks against an entry', 1000, lambda text: _stating(against=text)),
    ('a quote', 2000, lambda text: _stating(citations=[{'doc_id': _DOC_ID, 'quote': text}])),
    ('a note on an entry', 4000, lambda text: _stating(note=text)),
    ('a feature that a diagnosis explains', 120, lambda text: _claiming(explained_features=[text])),
    ('a feature that an entry leaves unexplained', 120, lambda text: _stating(unexplained_features=[text])),
    ('a candidate set aside', 200, lambda text: _empty(set_aside=[{'candidate': text, 'reason': 'common'}])),
    ('a reason to set a candidate aside', 500, lambda text: _empty(set_aside=[{'candidate': 'GENE2', 'reason': text}])),
    ('a source name', 200, lambda text: _sourced({'name': text})),
    ('a reason to name a transcript', 300, lambda text: _on(_SNV | {'transcript': _CHOICE | {'reason': text}})),
    (
        'an ancestry group',
        64,
        lambda text: _of_callsets(exomes=_EXOMES | {'by_ancestry': [_ANCESTRY | {'group': text}]}),
    ),
    (
        'a validity source',
        100,
        lambda text: _gene(validity=[_VALIDITY | {'source': text}], validity_source=_GENE_DISEASE),
    ),
    (
        'a validity classification',
        100,
        lambda text: _gene(
            validity=[_VALIDITY | {'statements': [{'classification': text}]}], validity_source=_GENE_DISEASE
        ),
    ),
]

# Each field that holds a text of a source at whatever length the source states it: what a case calls it, and the
# list that holds a text.
_SOURCE_TEXT: list[tuple[str, Callable[[str], Json]]] = [
    ('a source version', lambda text: _sourced({'name': 'variants', 'versions': [text]})),
    ('a reason of a gap', lambda text: _facts(gaps=[_GAP | {'reason': text}])),
    ('a sample id', lambda text: _calls(_CALL | {'sample_id': text})),
    ('a genotype of a call', lambda text: _calls(_CALL | {'genotype': text})),
    ('a transcript', lambda text: _facts(annotation=_ANNOTATION | {'transcript': text})),
    ('a coding change', lambda text: _facts(annotation=_ANNOTATION | {'hgvs_c': text})),
    ('a protein change', lambda text: _facts(annotation=_ANNOTATION | {'hgvs_p': text})),
    ('a genomic change', lambda text: _facts(annotation=_ANNOTATION | {'hgvs_g': text})),
    ('a consequence term', lambda text: _facts(annotation=_ANNOTATION | {'consequences': [text]})),
    ('a gene symbol of an annotation', lambda text: _facts(annotation=_ANNOTATION | {'gene_symbol': text})),
    ('a ClinVar accession', lambda text: _facts(clinvar=_CLINVAR | {'variation_id': text})),
    ('a ClinVar condition', lambda text: _facts(clinvar=_CLINVAR | {'conditions': [text]})),
    ('a ClinVar classification', lambda text: _facts(clinvar=_CLINVAR | {'classification': text})),
    ('a gene symbol of a gene block', lambda text: _gene(gene_symbol=text)),
    (
        'a validity disease',
        lambda text: _gene(validity=[_VALIDITY | {'disease': text}], validity_source=_GENE_DISEASE),
    ),
    (
        'a validity disease id',
        lambda text: _gene(validity=[_VALIDITY | {'ontology_id': text}], validity_source=_GENE_DISEASE),
    ),
    (
        'a validity submitter',
        lambda text: _gene(
            validity=[_VALIDITY | {'statements': [{'submitter': text, 'classification': 'Definitive'}]}],
            validity_source=_GENE_DISEASE,
        ),
    ),
    (
        'a validity date',
        lambda text: _gene(
            validity=[_VALIDITY | {'statements': [{'classification': 'Definitive', 'date': text}]}],
            validity_source=_GENE_DISEASE,
        ),
    ),
    (
        'a validity mode of inheritance',
        lambda text: _gene(validity=[_VALIDITY | {'inheritance': text}], validity_source=_GENE_DISEASE),
    ),
    ('a panel name', lambda text: _gene(panels=[_PANEL | {'panel': text}], panels_source=_PANELAPP)),
    (
        'a panel mode of inheritance',
        lambda text: _gene(panels=[_PANEL | {'inheritance': text}], panels_source=_PANELAPP),
    ),
]

# Each field that has to hold text: what a case calls it, the list that holds it empty, and the rule that breaks.
_REQUIRED_TEXT: list[tuple[str, Json, str]] = [
    ('a source with no name', _sourced({'versions': ['gnomad_r4']}), _MIN_LEN),
    ('a gap with no reason', _facts(gaps=[{'block': 'BLOCK_POPULATION'}]), _MIN_LEN),
    ('a call with no sample id', _calls({'genotype': '0/1', 'carries': True}), _MIN_LEN),
    (
        'a consequence term that is empty',
        _facts(annotation=_ANNOTATION | {'consequences': ['missense_variant', '']}),
        _MIN_LEN,
    ),
    (
        'an ancestry group with no label',
        _of_callsets(exomes=_EXOMES | {'by_ancestry': [_ANCESTRY | {'group': ''}]}),
        _MIN_LEN,
    ),
    (
        'a validity curation with no source',
        _gene(validity=[_VALIDITY | {'source': ''}], validity_source=_GENE_DISEASE),
        _MIN_LEN,
    ),
    (
        'a statement of a validity curation with no classification',
        _gene(
            validity=[_VALIDITY | {'statements': [{'submitter': 'Example Submitter A', 'classification': ''}]}],
            validity_source=_GENE_DISEASE,
        ),
        _MIN_LEN,
    ),
    ('a panel with no name', _gene(panels=[_PANEL | {'panel': ''}], panels_source=_PANELAPP), _MIN_LEN),
]

# Each text that a writer of the ranking has to state: what a case calls it, the rule that refuses it empty or
# blank, and the list that holds a text.
_STATED_TEXT: list[tuple[str, str, Callable[[str], Json]]] = [
    ('a disease', _DISEASE_NON_BLANK, lambda text: _of(_diagnosis(disease=text))),
    (
        'a reason to name a transcript',
        _TRANSCRIPT_REASON_NON_BLANK,
        lambda text: _on(_SNV | {'transcript': _CHOICE | {'reason': text}}),
    ),
    (
        'a candidate set aside',
        _CANDIDATE_NON_BLANK,
        lambda text: _empty(set_aside=[{'candidate': text, 'reason': 'common'}]),
    ),
    (
        'a reason to set a candidate aside',
        _SET_ASIDE_REASON_NON_BLANK,
        lambda text: _empty(set_aside=[{'candidate': 'GENE2', 'reason': text}]),
    ),
]
# Texts that hold no character other than whitespace, each with what a case calls it.
_BLANK = {'': 'that is empty', ' ': 'of one space', ' \t\n': 'of a space, a tab and a newline'}


def _accepted() -> list[tuple[str, Json]]:
    hemizygous = [_THIRD, _THIRD | {'pos': 3000500}, _THIRD | {'pos': 3000600}]
    three = [_SNV, _row(1), _DELETION]
    return [
        *_accepted_list(),
        ('ten entries', _list(*[_entry(_diagnosis())] * 10)),
        *_accepted_entries(),
        *_accepted_disomies(),
        *_accepted_ratings(),
        *_accepted_ids(),
        *_accepted_judgement(),
        *_accepted_transcripts(),
        *_accepted_variant_facts(),
        *_accepted_gene_facts(),
        *((f'{what} of {limit} characters', holding('x' * limit)) for what, limit, holding in _BOUNDED_TEXT),
        *(
            (f'{what} of {_SOURCE_TEXT_LENGTH} characters', holding('x' * _SOURCE_TEXT_LENGTH))
            for what, holding in _SOURCE_TEXT
        ),
        *((f'{what} of one character between spaces', holding(' x ')) for what, _, holding in _STATED_TEXT),
        *((f'a variant {words}', _naming(_SNV | {'origin': origin})) for origin, words in _ORIGINS.items()),
        ('a de novo variant on both copies', _naming(_SNV | {'zygosity': _HOMOZYGOUS, 'origin': _DE_NOVO})),
        ('an entry of two diagnoses with different variants', _list(_entry(_diagnosis(), _diagnosis([_THIRD])))),
        (
            'an entry of three diagnoses',
            _list(_entry(_diagnosis(), _diagnosis([_THIRD]), _diagnosis([_ELSEWHERE]))),
        ),
        (
            'two diagnoses that share one variant of a pair',
            _list(_entry(_diagnosis([_SNV, _DELETION]), _diagnosis([_SNV]))),
        ),
        ('the same diagnosis in two entries', _list(_entry(_diagnosis()), _entry(_diagnosis()))),
        ('a heterozygous variant', _naming(_SNV | {'zygosity': _HETEROZYGOUS})),
        ('a homozygous variant', _naming(_SNV | {'zygosity': _HOMOZYGOUS})),
        ('a hemizygous variant', _naming(_SNV | {'zygosity': _HEMIZYGOUS})),
        ('a variant of unknown zygosity', _naming(_SNV | {'zygosity': _ZYGOSITY_UNKNOWN})),
        ('a homoplasmic variant on chrM', _naming(_MITOCHONDRIAL | {'zygosity': _HOMOPLASMIC})),
        ('a heteroplasmic variant on chrM', _naming(_MITOCHONDRIAL)),
        ('a homoplasmic variant on a nuclear chromosome', _naming(_SNV | {'zygosity': _HOMOPLASMIC})),
        ('a heteroplasmic variant on a nuclear chromosome', _naming(_SNV | {'zygosity': _HETEROPLASMIC})),
        ('a hemizygous variant on chrM', _naming(_MITOCHONDRIAL | {'zygosity': _HEMIZYGOUS})),
        (
            'a pair on chrM of unknown phase',
            _of(_diagnosis([_MITOCHONDRIAL, _MITOCHONDRIAL | {'pos': 6000}], phase=_PHASE_UNKNOWN)),
        ),
        ('a pair in trans', _of(_diagnosis([_SNV, _DELETION], phase=_TRANS))),
        ('a pair in cis', _of(_diagnosis([_SNV, _DELETION], phase=_CIS))),
        ('a pair of unknown phase', _of(_diagnosis([_SNV, _DELETION], phase=_PHASE_UNKNOWN))),
        *(
            (
                f'a homozygous and a heterozygous variant {words}',
                _of(_diagnosis([_SNV | {'zygosity': _HOMOZYGOUS}, _DELETION], phase=phase)),
            )
            for phase, words in _PHASES.items()
        ),
        *(
            (f'a pair on two chromosomes {words}', _of(_diagnosis([_SNV, _ELSEWHERE], phase=phase)))
            for phase, words in _PHASES.items()
        ),
        *(
            (f'two hemizygous variants {words}', _of(_diagnosis(hemizygous[:2], phase=phase)))
            for phase, words in _PHASES.items()
        ),
        *(
            (f'three hemizygous variants {words}', _of(_diagnosis(hemizygous, phase=phase)))
            for phase, words in _PHASES.items()
        ),
        *((f'three variants {words}', _of(_diagnosis(three, phase=phase))) for phase, words in _PHASES.items()),
        *(
            (
                f'three variants of which one is homozygous, {words}',
                _of(_diagnosis([_SNV | {'zygosity': _HOMOZYGOUS}, _row(1), _DELETION], phase=phase)),
            )
            for phase, words in _PHASES.items()
        ),
        *(
            (
                f'three variants on two chromosomes, {words}',
                _of(_diagnosis([_SNV, _row(1), _ELSEWHERE], phase=phase)),
            )
            for phase, words in _PHASES.items()
        ),
        (
            'three variants in trans whose origins are all from the mother',
            _of(_diagnosis([_SNV, _row(1), _row(2)], phase=_TRANS)),
        ),
        ('eight variants in cis', _of(_diagnosis([_row(number) for number in range(8)], phase=_CIS))),
        ('a diagnosis of nine variants', _of(_diagnosis([_row(number) for number in range(9)]))),
        (
            'nine variants and a uniparental disomy',
            _beside(*[_row(number) for number in range(9)], _UPD, phase=_TRANS),
        ),
        (
            'a pair that differs in the chromosome alone',
            _of(_diagnosis([_SNV, _SNV | {'chrom': 'chr8'}], phase=_PHASE_UNKNOWN)),
        ),
        ('a pair that differs in the position alone', _of(_diagnosis([_SNV, _SNV | {'pos': 2000301}]))),
        (
            'a pair that differs in the reference allele alone',
            _of(_diagnosis([_SNV | {'ref': 'C', 'alt': 'G'}, _SNV | {'ref': 'CA', 'alt': 'G'}])),
        ),
        ('a pair that differs in the alternate allele alone', _of(_diagnosis([_SNV, _SNV | {'alt': 'G'}]))),
        ('two deletions that differ in the end alone', _of(_diagnosis([_DELETION, _DELETION | {'end': 2009900}]))),
        ('a disease of one character', _of(_diagnosis(disease='d'))),
        ('a disease of 200 characters', _of(_diagnosis(disease='d' * 200))),
        ('a MONDO id', _of(_diagnosis(ontology_id='MONDO:9999900'))),
        ('an OMIM id', _of(_diagnosis(ontology_id='OMIM:000000'))),
        ('an Orphanet id', _of(_diagnosis(ontology_id='ORPHA:000000'))),
        ('an id of one digit', _of(_diagnosis(ontology_id='ORPHA:0'))),
        ('an id with leading zeros', _of(_diagnosis(ontology_id='OMIM:000001'))),
        ('an Orphanet id with a long number', _of(_diagnosis(ontology_id='ORPHA:' + '1234567890' * 4))),
        ('an OMIM id with a long number', _of(_diagnosis(ontology_id='OMIM:' + '1234567890' * 4))),
        ('a MONDO id of seven zeros', _of(_diagnosis(ontology_id='MONDO:0000000'))),
        ('autosomal recessive', _of(_diagnosis(inheritance=_RECESSIVE))),
        ('X-linked dominant', _of(_diagnosis(inheritance='INHERITANCE_X_LINKED_DOMINANT'))),
        ('X-linked recessive', _of(_diagnosis(inheritance='INHERITANCE_X_LINKED_RECESSIVE'))),
        ('mitochondrial', _of(_diagnosis(inheritance='INHERITANCE_MITOCHONDRIAL'))),
        ('imprinted, of a uniparental disomy alone', _imprinted(_UPD)),
        ('a variant on chr1', _naming(_SNV | {'chrom': 'chr1'})),
        ('a variant on chr22', _naming(_SNV | {'chrom': 'chr22'})),
        ('a variant on chrX', _naming(_SNV | {'chrom': 'chrX'})),
        ('a variant on chrY', _naming(_SNV | {'chrom': 'chrY'})),
        ('a variant on chrM', _naming(_SNV | {'chrom': 'chrM', 'pos': 5000})),
        ('a variant at position 1', _naming(_SNV | {'pos': 1})),
        ('a sequence variant at the last base of its chromosome', _naming(_SNV | {'chrom': 'chr1', 'pos': 248956422})),
        (
            'a reference allele that ends at the last base of its chromosome',
            _naming(_SNV | {'chrom': 'chr1', 'pos': 248956421, 'ref': 'CA', 'alt': 'C'}),
        ),
        (
            'an insertion after the last base of its chromosome',
            _naming(_SNV | {'chrom': 'chr1', 'pos': 248956422, 'ref': 'C', 'alt': 'CAG'}),
        ),
        ('a padded pair of alleles', _naming(_SNV | {'ref': 'CAG', 'alt': 'CTG'})),
        (
            f'a reference allele of {_ALLELE_LENGTH} bases',
            _naming(_SNV | {'ref': 'C' + 'A' * (_ALLELE_LENGTH - 1), 'alt': 'C'}),
        ),
        (
            f'an alternate allele of {_ALLELE_LENGTH} bases',
            _naming(_SNV | {'ref': 'C', 'alt': 'C' + 'A' * (_ALLELE_LENGTH - 1)}),
        ),
        ('a deletion in bases', _naming(_SNV | {'ref': 'CAG', 'alt': 'C'})),
        ('an insertion in bases', _naming(_SNV | {'ref': 'C', 'alt': 'CAG'})),
        ('a change of two bases', _naming(_SNV | {'ref': 'AG', 'alt': 'CT'})),
        ('an N in the reference allele', _naming(_SNV | {'ref': 'N', 'alt': 'A'})),
        ('an N in the alternate allele', _naming(_SNV | {'ref': 'A', 'alt': 'AN'})),
        ('a symbolic deletion', _naming(_DELETION)),
        ('a symbolic duplication', _naming(_DELETION | {'alt': '<DUP>'})),
        ('a symbolic inversion', _naming(_DELETION | {'alt': '<INV>'})),
        ('a symbolic allele beside the reference allele N', _naming(_DELETION | {'ref': 'N'})),
        ('a symbolic allele that ends at its position', _naming(_DELETION | {'end': 2004500})),
        ('a symbolic deletion that ends at the last base of its chromosome', _naming(_DELETION | {'end': 159345973})),
    ]


def _refused_entries() -> list[tuple[str, Json, list[str]]]:
    pair = [_SNV, _DELETION]
    three = [_SNV, _DELETION, _row(1)]
    eight = [_row(number) for number in range(8)]
    nine = [_row(number) for number in range(9)]
    return [
        ('eleven entries', _list(*[_entry(_diagnosis())] * 11), [_MAX_ITEMS]),
        ('an entry of no diagnosis', _list(_entry()), ['repeated.min_items']),
        (
            'an entry of four diagnoses',
            _list(_entry(_diagnosis(), _diagnosis([_THIRD]), _diagnosis([_ELSEWHERE]), _diagnosis([_FOURTH]))),
            [_MAX_ITEMS],
        ),
        (
            'two diagnoses with the same variant',
            _list(_entry(_diagnosis(), _diagnosis(disease='Another disease'))),
            [_DISTINCT_DIAGNOSES],
        ),
        (
            'two diagnoses with the same pair in the same order',
            _list(_entry(_diagnosis(pair), _diagnosis(pair, disease='Another disease'))),
            [_DISTINCT_DIAGNOSES],
        ),
        (
            'two diagnoses with the same pair in another phase',
            _list(_entry(_diagnosis(pair), _diagnosis(pair, phase=_CIS))),
            [_DISTINCT_DIAGNOSES],
        ),
        (
            'two diagnoses with the same variant in another zygosity',
            _list(_entry(_diagnosis(), _diagnosis([_SNV | {'zygosity': _HOMOZYGOUS}]))),
            [_DISTINCT_DIAGNOSES],
        ),
        (
            'two diagnoses with the same pair in swapped order',
            _list(_entry(_diagnosis(pair), _diagnosis(pair[::-1]))),
            [_DISTINCT_DIAGNOSES],
        ),
        (
            'three diagnoses, the first and the last with the same variant',
            _list(_entry(_diagnosis(), _diagnosis([_THIRD]), _diagnosis())),
            [_DISTINCT_DIAGNOSES],
        ),
        (
            'two diagnoses with the same three variants in another order',
            _list(_entry(_diagnosis(three), _diagnosis([three[2], three[0], three[1]]))),
            [_DISTINCT_DIAGNOSES],
        ),
        (
            'two diagnoses with the same eight variants, the second in reverse',
            _list(_entry(_diagnosis(eight), _diagnosis(eight[::-1]))),
            [_DISTINCT_DIAGNOSES],
        ),
        (
            'two diagnoses with the same variant and the same uniparental disomy beside it',
            _list(_entry(_unphased(_FOURTH, _UPD), _unphased(_UPD, _FOURTH | {'origin': _FROM_MOTHER}))),
            [_DISTINCT_DIAGNOSES],
        ),
        (
            'three diagnoses, the first and the last with the same three variants',
            _list(_entry(_diagnosis(three), _diagnosis([_THIRD]), _diagnosis(three[::-1]))),
            [_DISTINCT_DIAGNOSES],
        ),
        (
            'two diagnoses of the same nine variants',
            _list(_entry(_diagnosis(nine), _diagnosis(nine[::-1]))),
            [_DISTINCT_DIAGNOSES],
        ),
        (
            'two diagnoses of no variant',
            _list(_entry(_diagnosis([]), _diagnosis([]))),
            ['repeated.min_items', 'repeated.min_items'],
        ),
    ]


def _refused_diagnoses() -> list[tuple[str, Json, list[str]]]:
    pair = [_SNV, _DELETION]
    nine = [_row(number) for number in range(9)]
    return [
        ('a diagnosis of no variant', _of(_diagnosis([])), ['repeated.min_items']),
        ('a diagnosis of no variant that states a phase', _of(_diagnosis([], phase=_TRANS)), ['repeated.min_items']),
        (
            'a diagnosis of nine variants that states no phase',
            _of(_diagnosis(nine, phase='PHASE_UNSPECIFIED')),
            [_PHASE_WITH_VARIANTS],
        ),
        (
            'nine variants and a uniparental disomy, with no phase',
            _beside(*nine, _UPD),
            [_PHASE_WITH_VARIANTS],
        ),
        (
            'three variants with no phase',
            _of(_diagnosis([_SNV, _DELETION, _THIRD], phase='PHASE_UNSPECIFIED')),
            [_PHASE_WITH_VARIANTS],
        ),
        ('eight variants with no phase', _of(_diagnosis(nine[:8], phase='PHASE_UNSPECIFIED')), [_PHASE_WITH_VARIANTS]),
        ('one sequence variant twice', _of(_diagnosis([_SNV, _SNV])), [_DISTINCT]),
        (
            'three variants, the first and the last the same',
            _of(_diagnosis([_SNV, _DELETION, _SNV | {'zygosity': _HOMOZYGOUS, 'origin': _FROM_BOTH}])),
            [_DISTINCT],
        ),
        ('one structural variant twice', _of(_diagnosis([_DELETION, _DELETION])), [_DISTINCT]),
        (
            'one variant twice, in two zygosities',
            _of(_diagnosis([_SNV, _SNV | {'zygosity': _HOMOZYGOUS}])),
            [_DISTINCT],
        ),
        ('a pair with no phase', _of(_diagnosis(pair, phase='PHASE_UNSPECIFIED')), [_PHASE_WITH_VARIANTS]),
        ('a pair with a phase outside the vocabulary', _of(_diagnosis(pair, phase=4)), ['enum.defined_only']),
        *(
            (f'one variant stated {words}', _of(_diagnosis(phase=phase)), [_PHASE_WITH_VARIANTS])
            for phase, words in _PHASES.items()
        ),
        ('a disease of 201 characters', _of(_diagnosis(disease='d' * 201)), [_MAX_LEN]),
        ('an id with the prefix Orphanet', _of(_diagnosis(ontology_id='Orphanet:000000')), [_PATTERN]),
        ('an id with the prefix MIM', _of(_diagnosis(ontology_id='MIM:000000')), [_PATTERN]),
        ('an OMIM phenotypic series', _of(_diagnosis(ontology_id='OMIM:PS000000')), [_PATTERN]),
        ('an id with a lower-case prefix', _of(_diagnosis(ontology_id='mondo:9999900')), [_PATTERN]),
        ('an id from another ontology', _of(_diagnosis(ontology_id='HP:0000000')), [_PATTERN]),
        ('an id with no number', _of(_diagnosis(ontology_id='MONDO:')), [_PATTERN]),
        ('a MONDO id of six digits', _of(_diagnosis(ontology_id='MONDO:999990')), [_PATTERN]),
        ('a MONDO id of eight digits', _of(_diagnosis(ontology_id='MONDO:99999000')), [_PATTERN]),
        ('an OMIM id with no number', _of(_diagnosis(ontology_id='OMIM:')), [_PATTERN]),
        ('a number with no prefix', _of(_diagnosis(ontology_id='0000000')), [_PATTERN]),
        ('an id with text before its prefix', _of(_diagnosis(ontology_id='xMONDO:9999900')), [_PATTERN]),
        ('two ids', _of(_diagnosis(ontology_id='MONDO:9999900, OMIM:000000')), [_PATTERN]),
        ('an id that ends in a newline', _of(_diagnosis(ontology_id='MONDO:9999900\n')), [_PATTERN]),
        ('no mode of inheritance', _of(_diagnosis(inheritance='INHERITANCE_UNSPECIFIED')), ['enum.not_in']),
        ('a mode outside the vocabulary', _of(_diagnosis(inheritance=7)), ['enum.defined_only']),
        (
            'a variant that names a transcript in a diagnosis that names no gene',
            _naming(_SNV | {'transcript': _CHOICE}),
            [_TRANSCRIPT_WITH_GENE],
        ),
        (
            'a pair whose second variant names a transcript in a diagnosis that names no gene',
            _of(_diagnosis([_SNV, _DELETION | {'transcript': _CHOICE}])),
            [_TRANSCRIPT_WITH_GENE],
        ),
        (
            'a variant on a named transcript whose annotation is on another',
            _on(_SNV | {'transcript': _CHOICE, 'facts': {'annotation': _ANNOTATION | {'transcript': _OTHER_NAMED}}}),
            [_ANNOTATION_ON_NAMED],
        ),
        (
            'the third of three variants on a named transcript, with an annotation on another',
            _on(
                _SNV,
                _row(1),
                _row(2) | {'transcript': _CHOICE, 'facts': {'annotation': _ANNOTATION | {'transcript': 'NM_000000.3'}}},
            ),
            [_ANNOTATION_ON_NAMED],
        ),
        (
            'facts about a gene in a diagnosis that names none',
            _claiming(gene_facts={'gene_symbol': 'GENE1'}),
            [_GENE_FACTS_WITH_GENE],
        ),
        (
            'facts about a gene that state nothing, in a diagnosis that names none',
            _claiming(gene_facts={}),
            [_GENE_FACTS_WITH_GENE],
        ),
        *(
            (
                f'a variant that names the transcript {accession!r}',
                _on(_SNV | {'transcript': _CHOICE | {'accession': accession}}),
                [_PATTERN],
            )
            for accession in ['', *_MALFORMED_ACCESSIONS]
        ),
    ]


def _refused_disomies() -> list[tuple[str, Json, list[str]]]:
    homozygous = _FOURTH
    elsewhere = _UPD | {'chrom': 'chr2', 'end': 242193529}
    return [
        ('a uniparental disomy alone under another mode', _naming(_UPD), [_LONE_UPD_IMPRINTED]),
        (
            'a uniparental disomy that ends one base beyond its chromosome',
            _imprinted(_UPD | {'chrom': 'chrX', 'end': 156040896}),
            [_LAST_BASE_WITHIN_CHROMOSOME],
        ),
        ('no variant under the imprinted mode', _of(_diagnosis([], inheritance=_IMPRINTED)), ['repeated.min_items']),
        (
            'a uniparental disomy alone that states a phase',
            _of(_diagnosis([_UPD], phase=_PHASE_UNKNOWN, inheritance=_IMPRINTED)),
            [_PHASE_WITH_VARIANTS],
        ),
        *(
            (
                f'a uniparental disomy beside a variant, stated {words}',
                _beside(homozygous, _UPD, phase=phase),
                [_PHASE_WITH_VARIANTS],
            )
            for phase, words in _PHASES.items()
        ),
        (
            'a uniparental disomy before a variant, stated in cis',
            _beside(_UPD, homozygous, phase=_CIS),
            [_PHASE_WITH_VARIANTS],
        ),
        (
            'a uniparental disomy beside two variants, with no phase',
            _beside(homozygous, homozygous | {'pos': 4000600}, _UPD),
            [_PHASE_WITH_VARIANTS],
        ),
        ('two uniparental disomies', _beside(_UPD, elsewhere), [_ONE_UPD]),
        ('two uniparental disomies beside a variant', _beside(_UPD, homozygous, elsewhere), [_ONE_UPD]),
        (
            'two uniparental disomies beside two variants in trans',
            _beside(_UPD, homozygous, elsewhere, _SNV, phase=_TRANS),
            [_ONE_UPD],
        ),
        (
            'a uniparental disomy that states an origin',
            _imprinted(_UPD | {'origin': _FROM_MOTHER}),
            [_ORIGIN_UNLESS_UPD],
        ),
        (
            'two uniparental disomies that state a phase',
            _beside(_UPD, elsewhere, phase=_PHASE_UNKNOWN),
            [_PHASE_WITH_VARIANTS, _ONE_UPD],
        ),
        (
            'one uniparental disomy twice, from either parent',
            _beside(_UPD, _UPD | {'parent_of_origin': _PATERNAL}),
            [_DISTINCT, _ONE_UPD],
        ),
        (
            'a uniparental disomy with no parent of origin',
            _imprinted(_UPD | {'parent_of_origin': 0}),
            [_PARENT_WITH_UPD],
        ),
        (
            'a parent of origin outside the vocabulary',
            _imprinted(_UPD | {'parent_of_origin': 3}),
            ['enum.defined_only'],
        ),
        ('a kind of disomy outside the vocabulary', _imprinted(_UPD | {'disomy': 4}), ['enum.defined_only']),
        (
            'a uniparental disomy that states a zygosity',
            _imprinted(_UPD | {'zygosity': _HOMOZYGOUS}),
            [_ZYGOSITY_UNLESS_UPD],
        ),
        (
            'a sequence variant that states a parent of origin',
            _naming(_SNV | {'parent_of_origin': _MATERNAL}),
            [_PARENT_WITH_UPD],
        ),
        (
            'a symbolic deletion that states a parent of origin',
            _naming(_DELETION | {'parent_of_origin': _PATERNAL}),
            [_PARENT_WITH_UPD],
        ),
        (
            'a sequence variant that states a kind of disomy',
            _naming(_SNV | {'disomy': _ISODISOMY}),
            [_DISOMY_ONLY_ON_UPD],
        ),
        (
            'a symbolic deletion that states a kind of disomy',
            _naming(_DELETION | {'disomy': 'DISOMY_MIXED'}),
            [_DISOMY_ONLY_ON_UPD],
        ),
        ('a symbolic deletion with no zygosity', _naming(_DELETION | {'zygosity': 0}), [_ZYGOSITY_UNLESS_UPD]),
        ('a uniparental disomy with no end', _imprinted(_UPD | {'end': 0}), [_END_WITH_SYMBOLIC]),
        ('a uniparental disomy beside two reference bases', _imprinted(_UPD | {'ref': 'NN'}), [_SYMBOLIC_REF]),
    ]


def _refused_variants() -> list[tuple[str, Json, list[str]]]:
    chromosomes = ['2', 'Chr2', 'chr0', 'chr02', 'chr23', 'chrx', 'chrMT', 'chr2 ', 'chr2\n', 'xchr1', 'chr1x']
    references = ['', 'g', 'R', 'XAG', 'AXG', 'GA*']
    alternates = ['', 'a', 'R', '*', '.', 'A,T', 'XAG', 'AXG', 'GA*', 'A<DEL>']
    symbolic = ['<INS>', '<CNV>', '<del>', '<DEL>A', '<upd>']
    return [
        *((f'the chromosome {c!r}', _naming(_SNV | {'chrom': c}), [_PATTERN]) for c in chromosomes),
        ('no zygosity', _naming(_SNV | {'zygosity': 'ZYGOSITY_UNSPECIFIED'}), [_ZYGOSITY_UNLESS_UPD]),
        ('a zygosity outside the vocabulary', _naming(_SNV | {'zygosity': 7}), ['enum.defined_only']),
        ('no origin', _naming(_SNV | {'origin': 'ORIGIN_UNSPECIFIED'}), [_ORIGIN_UNLESS_UPD]),
        ('a symbolic deletion with no origin', _naming(_DELETION | {'origin': 0}), [_ORIGIN_UNLESS_UPD]),
        ('an origin outside the vocabulary', _naming(_SNV | {'origin': 7}), ['enum.defined_only']),
        (
            'the second of three variants with no origin',
            _of(_diagnosis([_SNV, _row(1) | {'origin': 0}, _DELETION])),
            [_ORIGIN_UNLESS_UPD],
        ),
        ('position 0', _naming(_SNV | {'pos': 0}), ['int32.gte']),
        ('a negative position', _naming(_SNV | {'pos': -1}), ['int32.gte']),
        *((f'the reference allele {r!r}', _naming(_SNV | {'ref': r}), [_PATTERN]) for r in references),
        *((f'the alternate allele {a!r}', _naming(_SNV | {'alt': a}), [_PATTERN]) for a in alternates),
        *((f'the symbolic allele {a!r}', _naming(_DELETION | {'alt': a}), [_PATTERN]) for a in symbolic),
        ('an alternate allele equal to the reference allele', _naming(_SNV | {'ref': 'C', 'alt': 'C'}), [_ALT_DIFFERS]),
        ('the allele N on both sides', _naming(_SNV | {'ref': 'N', 'alt': 'N'}), [_ALT_DIFFERS]),
        ('an allele in bases with an end', _naming(_SNV | {'end': 2000300}), [_END_WITH_SYMBOLIC]),
        (
            'an allele in bases with a negative end',
            _naming(_SNV | {'end': -1}),
            [_END_NOT_BEFORE_POS, _END_WITH_SYMBOLIC],
        ),
        ('a symbolic allele with no end', _naming(_DELETION | {'end': 0}), [_END_WITH_SYMBOLIC]),
        (
            'a symbolic allele that ends before its position',
            _naming(_DELETION | {'end': 2004499}),
            [_END_NOT_BEFORE_POS],
        ),
        ('a symbolic allele with a negative end', _naming(_DELETION | {'end': -1}), [_END_NOT_BEFORE_POS]),
        (
            'a symbolic deletion that ends one base beyond its chromosome',
            _naming(_DELETION | {'end': 159345974}),
            [_LAST_BASE_WITHIN_CHROMOSOME],
        ),
        (
            'a symbolic deletion on chrM that ends one base beyond it',
            _naming(_DELETION | {'chrom': 'chrM', 'pos': 100, 'end': 16570}),
            [_LAST_BASE_WITHIN_CHROMOSOME],
        ),
        (
            'a sequence variant one base beyond its chromosome',
            _naming(_SNV | {'chrom': 'chr1', 'pos': 248956423}),
            [_LAST_BASE_WITHIN_CHROMOSOME],
        ),
        (
            'a reference allele that ends one base beyond its chromosome',
            _naming(_SNV | {'chrom': 'chr1', 'pos': 248956422, 'ref': 'CA', 'alt': 'C'}),
            [_LAST_BASE_WITHIN_CHROMOSOME],
        ),
        ('a symbolic deletion on a chromosome outside the 25', _naming(_DELETION | {'chrom': 'chr23'}), [_PATTERN]),
        ('a symbolic allele beside two reference bases', _naming(_DELETION | {'ref': 'TC'}), [_SYMBOLIC_REF]),
        (
            'a symbolic allele beside two reference bases, with no end',
            _naming(_DELETION | {'ref': 'TC', 'end': 0}),
            [_END_WITH_SYMBOLIC, _SYMBOLIC_REF],
        ),
        (
            'a pair whose second variant breaks a rule',
            _of(_diagnosis([_SNV, _DELETION | {'end': 0}])),
            [_END_WITH_SYMBOLIC],
        ),
    ]


def _refused_ids() -> list[tuple[str, Json, list[str]]]:
    malformed = ['', 'a b', 'a/b', 'a,b', 'a\n', 'é', 'x' * (_ID_LENGTH + 1)]
    return [
        *((f'an entry with the id {i!r}', _stating(id=i), [_PATTERN]) for i in malformed),
        *((f'a diagnosis with the id {i!r}', _claiming(id=i), [_PATTERN]) for i in malformed),
        *((f'a variant with the id {i!r}', _naming(_SNV | {'id': i}), [_PATTERN]) for i in malformed),
    ]


def _refused_list() -> list[tuple[str, Json, list[str]]]:
    return [
        ('an empty list with no call', _list(), [_EMPTY_LIST_OUTCOME]),
        (
            'a strong candidate called on an empty list',
            _list(outcome='OUTCOME_STRONG_CANDIDATE'),
            [_EMPTY_LIST_OUTCOME],
        ),
        (
            'a possible candidate called on an empty list',
            _list(outcome='OUTCOME_POSSIBLE_CANDIDATE'),
            [_EMPTY_LIST_OUTCOME],
        ),
        ('a call outside the vocabulary', _list(_entry(_diagnosis()), outcome=4), ['enum.defined_only']),
        (
            '51 candidates set aside',
            _empty(set_aside=[{'candidate': f'GENE{number}', 'reason': 'common'} for number in range(1, 52)]),
            [_MAX_ITEMS],
        ),
    ]


def _refused_judgement() -> list[tuple[str, Json, list[str]]]:
    terms = ['', 'Seizure', 'HP:', ':0001250', '1HP:0001250', 'HP 0001250', 'HP:0001250 ', 'HP:0001250\n', 'HP:1,HP:2']
    untrimmed = [
        '',
        ' ',
        'Kidney cysts ',
        ' Kidney cysts',
        'Kidney  cysts',
        'Kidney\ncysts',
        'Kidney\rcysts',
        'Kidney\tcysts',
        'Kidney cysts\r\n',
        '\u00a0',
        'Kidney\u00a0cysts',
        'Kidney\u200bcysts',
        'Kidney\u2028cysts',
    ]
    ontology_ids = ['HP:0001250', 'MONDO:0000001', 'hp:0001250']
    reason_alone: Json = {'reason': 'The short stature stays open.'}
    return [
        ('a phenotype fit with a reason and no level', _stating(phenotype_fit=reason_alone), ['enum.not_in']),
        ('variant evidence with a reason and no level', _claiming(variant_evidence=reason_alone), ['enum.not_in']),
        ('segregation with a reason and no level', _claiming(segregation=reason_alone), ['enum.not_in']),
        ('a phenotype fit that states nothing', _stating(phenotype_fit={}), ['enum.not_in']),
        ('variant evidence that states nothing', _claiming(variant_evidence={}), ['enum.not_in']),
        ('segregation that states nothing', _claiming(segregation={}), ['enum.not_in']),
        (
            'a phenotype fit of a level outside the vocabulary',
            _stating(phenotype_fit={'level': 4}),
            ['enum.defined_only'],
        ),
        (
            'variant evidence of a level outside the vocabulary',
            _claiming(variant_evidence={'level': 4}),
            ['enum.defined_only'],
        ),
        ('segregation of a level outside the vocabulary', _claiming(segregation={'level': 4}), ['enum.defined_only']),
        *((f'the HGNC id {gene!r}', _claiming(hgnc_id=gene), [_PATTERN]) for gene in _MALFORMED_GENES),
        *((f'the explained term {term!r}', _claiming(explained_term_ids=[term]), [_PATTERN]) for term in terms),
        *((f'the unexplained term {term!r}', _stating(unexplained_term_ids=[term]), [_PATTERN]) for term in terms),
        (
            f'an explained term id of {_TERM_LENGTH + 1} characters',
            _claiming(explained_term_ids=['HP:' + '0' * (_TERM_LENGTH - 2)]),
            [_MAX_LEN],
        ),
        (
            f'an unexplained term id of {_TERM_LENGTH + 1} characters',
            _stating(unexplained_term_ids=['HP:' + '0' * (_TERM_LENGTH - 2)]),
            [_MAX_LEN],
        ),
        (
            'one explained term twice',
            _claiming(explained_term_ids=['HP:0001250', 'HP:0001263', 'HP:0001250']),
            ['repeated.unique'],
        ),
        (
            'one unexplained term twice',
            _stating(unexplained_term_ids=['HP:0001250', 'HP:0001250']),
            ['repeated.unique'],
        ),
        (f'{_TERMS + 1} explained terms', _claiming(explained_term_ids=_terms(_TERMS + 1)), [_MAX_ITEMS]),
        (f'{_TERMS + 1} unexplained terms', _stating(unexplained_term_ids=_terms(_TERMS + 1)), [_MAX_ITEMS]),
        *(
            (f'the explained feature {feature!r}', _claiming(explained_features=[feature]), [_EXPLAINED_FEATURE_LINE])
            for feature in untrimmed
        ),
        *(
            (
                f'the unexplained feature {feature!r}',
                _stating(unexplained_features=[feature]),
                [_UNEXPLAINED_FEATURE_LINE],
            )
            for feature in untrimmed
        ),
        *(
            (
                f'the explained feature {feature!r}',
                _claiming(explained_features=[feature]),
                [_EXPLAINED_FEATURE_NO_TERM_ID],
            )
            for feature in ontology_ids
        ),
        *(
            (
                f'the unexplained feature {feature!r}',
                _stating(unexplained_features=[feature]),
                [_UNEXPLAINED_FEATURE_NO_TERM_ID],
            )
            for feature in ontology_ids
        ),
        (
            'one explained feature twice',
            _claiming(explained_features=['Optic atrophy', 'Nystagmus', 'Optic atrophy']),
            ['repeated.unique'],
        ),
        (
            'one unexplained feature twice',
            _stating(unexplained_features=['Optic atrophy', 'Optic atrophy']),
            ['repeated.unique'],
        ),
        (
            f'{_FEATURES + 1} explained features',
            _claiming(explained_features=_features(_FEATURES + 1)),
            [_MAX_ITEMS],
        ),
        (
            f'{_FEATURES + 1} unexplained features',
            _stating(unexplained_features=_features(_FEATURES + 1)),
            [_MAX_ITEMS],
        ),
        ('eleven citations', _stating(citations=[{'doc_id': _DOC_ID}] * 11), [_MAX_ITEMS]),
        ('a citation with no paper', _stating(citations=[{'quote': 'a passage'}]), ['string.uuid_empty']),
        ('a citation of a paper by its title', _stating(citations=[{'doc_id': 'A paper'}]), ['string.uuid']),
        ('a verdict outside the vocabulary', _stating(verdict=4), ['enum.defined_only']),
    ]


def _refused_variant_facts() -> list[tuple[str, Json, list[str]]]:
    clinvar_statements: Json = {
        'an accession': {'variation_id': 'VCV000000001'},
        'a classification': {'classification': 'Benign'},
        'a star': {'review_stars': 1},
        'a condition': {'conditions': ['Example syndrome, type 1']},
    }
    six_lines = [{'block': block, 'reason': 'no source'} for block in [*_VARIANT_BLOCKS, 'BLOCK_CALLS']]
    return [
        (
            'a negative joint frequency',
            _of_callsets(joint=_JOINT | {'frequency': -0.1}),
            ['double.gte_lte'],
        ),
        (
            'a joint frequency above one',
            _of_callsets(joint=_JOINT | {'frequency': 1.1}),
            ['double.gte_lte'],
        ),
        (
            'a joint frequency that is no number',
            _of_callsets(joint=_JOINT | {'frequency': 'NaN'}),
            ['double.finite', 'double.gte_lte'],
        ),
        (
            'a call of a zygosity outside the vocabulary',
            _calls({'sample_id': 'S-01', 'genotype': '0/1', 'zygosity': 4}),
            ['enum.defined_only'],
        ),
        ('an annotation with no source', _facts(annotation=_ANNOTATION | {'source': None}), ['required']),
        ('a population block with no source', _facts(population=_POPULATION | {'source': None}), ['required']),
        ('a score with no source', _scores(_SCORE | {'source': None}), ['required']),
        ('a ClinVar block with no source', _facts(clinvar=_CLINVAR | {'source': None}), ['required']),
        (
            'a callset with 33 ancestry groups',
            _of_callsets(genomes=_GENOMES | {'by_ancestry': [{'group': f'g{n}'} for n in range(33)]}),
            [_MAX_ITEMS],
        ),
        ('a score with no predictor', _scores(_SCORE | {'predictor': 'PREDICTOR_UNSPECIFIED'}), ['enum.not_in']),
        ('a predictor outside the vocabulary', _scores(_SCORE | {'predictor': 6}), ['enum.defined_only']),
        (
            'six scores',
            _scores(*({'predictor': predictor, 'source': _TABLES} for predictor in [*_PREDICTORS, 'PREDICTOR_REVEL'])),
            [_MAX_ITEMS],
        ),
        *(
            (f'the points {points!r}', _scores(_PICK | {'points': points}), [_PATTERN])
            for points in ['+2.0', '2.', '.5', 'two', '1e3', '\u22121.0', ' 2.0', '2.0\n', '2.0 points']
        ),
        *(
            (f'a score of {score}', _scores(_SCORE | {'score': score}), ['double.finite'])
            for score in ['NaN', 'Infinity', '-Infinity']
        ),
        *(
            (
                f'a variant ClinVar holds no record of, with {what}',
                _facts(clinvar={'no_record': True, 'source': _CLINVAR_SOURCE} | cast('Json', stated)),
                [_NO_RECORD],
            )
            for what, stated in clinvar_statements.items()
        ),
        ('a ClinVar record with five stars', _facts(clinvar=_CLINVAR | {'review_stars': 5}), ['uint32.lte']),
        (
            'a constraint block that states no value',
            _facts(constraint={'source': _TABLES}),
            [_CONSTRAINT_STATES_A_VALUE],
        ),
        ('a constraint block with no source', _facts(constraint=_CONSTRAINT | {'source': None}), ['required']),
        (
            'a regional missense block that states no ratio',
            _facts(constraint=_CONSTRAINT | {'regional_missense': {'high_coverage': True}}),
            ['required'],
        ),
        (
            'a constraint block whose regional missense ratio is below zero',
            _facts(constraint=_CONSTRAINT | {'regional_missense': {'observed_expected': -0.25}}),
            ['float.gte'],
        ),
        *(
            (
                f'a constraint block whose {words} is not finite',
                _facts(constraint=_CONSTRAINT | stated),
                ['float.finite'],
            )
            for words, stated in cast(
                'dict[str, Json]',
                {
                    'regional missense ratio': {'regional_missense': {'observed_expected': 'Infinity'}},
                    'MPC score': {'mpc': 'NaN'},
                    'genomic z-score': {'genomic_z': '-Infinity'},
                },
            ).items()
        ),
        ('six gap lines for a variant', _facts(gaps=six_lines), [_MAX_ITEMS]),
        ('a gap with no block', _facts(gaps=[{'reason': 'no source'}]), ['enum.not_in']),
        (
            'a gap for a block outside the vocabulary',
            _facts(gaps=[{'block': 9, 'reason': 'no source'}]),
            ['enum.defined_only'],
        ),
    ]


def _refused_gene_facts() -> list[tuple[str, Json, list[str]]]:
    four_lines = [{'block': block, 'reason': 'no source'} for block in [*_GENE_BLOCKS, 'BLOCK_VALIDITY']]
    return [
        (
            'a validity curation with no statement',
            _gene(validity=[_VALIDITY | {'statements': []}], validity_source=_GENE_DISEASE),
            ['repeated.min_items'],
        ),
        (
            'a panel with no confidence',
            _gene(panels=[_PANEL | {'confidence': 'CONFIDENCE_UNSPECIFIED'}], panels_source=_PANELAPP),
            ['enum.not_in'],
        ),
        (
            'a confidence outside the vocabulary',
            _gene(panels=[_PANEL | {'confidence': 5}], panels_source=_PANELAPP),
            ['enum.defined_only'],
        ),
        ('a panel with the id 0', _gene(panels=[_PANEL | {'panel_id': 0}], panels_source=_PANELAPP), ['uint32.gt']),
        ('four gap lines for a gene', _gene(gaps=four_lines), [_MAX_ITEMS]),
        ('a transcript map with no track', _mapped(tracks=[]), ['repeated.min_items']),
        (
            'a transcript map with a variant whose genomic span ends before it starts',
            _mapped(tracks=[_map_track(items=[_MAP_VARIANT | {'genomic': {'start': '2000300', 'end': '2000299'}}])]),
            ['transcript_map.variant.genomic_ordered'],
        ),
        (
            'a transcript map with a track that does not say how it was made',
            _mapped(tracks=[_map_track(spec=None)]),
            ['required'],
        ),
    ]


def _without_unset(value: object) -> object:
    """`value` with every field a case states as None left out, at any depth."""
    if isinstance(value, dict):
        fields = cast('Json', value)
        return {name: _without_unset(field) for name, field in fields.items() if field is not None}
    if isinstance(value, list):
        return [_without_unset(element) for element in cast('list[object]', value)]
    return value


def cases() -> Json:
    """The case file's content: the record whose JSON form is held, the empty list's asset, and the cases.

    A case's `rules` are the ids of the rules its record breaks, sorted; none for a record that is accepted.
    """
    accepted = _accepted()
    refused = [
        *_refused_list(),
        *_refused_entries(),
        *_refused_diagnoses(),
        *_refused_disomies(),
        *_refused_variants(),
        *_refused_ids(),
        *_refused_judgement(),
        *_refused_variant_facts(),
        *_refused_gene_facts(),
        *(
            (f'{what} of {limit + 1} characters', holding('x' * (limit + 1)), [_MAX_LEN])
            for what, limit, holding in _BOUNDED_TEXT
        ),
        *((what, record, [rule]) for what, record, rule in _REQUIRED_TEXT),
        *(
            (f'{what} {words}', holding(blank), [rule])
            for what, rule, holding in _STATED_TEXT
            for blank, words in _BLANK.items()
        ),
    ]
    names = [name for name, *_ in [*accepted, *refused]]
    if len(names) != len(set(names)):
        raise ValueError(f'case names used twice: {sorted({name for name in names if names.count(name) > 1})}')

    def record(stated: Json) -> object:
        return _without_unset(_identified(stated))

    return {
        'json_form': JSON_FORM,
        'empty_asset': base64.b64encode(asset.encode(_EMPTY_LIST)).decode(),
        'cases': [
            *({'name': name, 'record': record(stated), 'rules': []} for name, stated in accepted),
            *({'name': name, 'record': record(stated), 'rules': sorted(rules)} for name, stated, rules in refused),
        ],
    }
