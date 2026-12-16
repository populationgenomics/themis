from buf.validate import validate_pb2 as _validate_pb2
from themis.widgets.models import transcript_map_pb2 as _transcript_map_pb2
from themis.widgets.models import widget_pb2 as _widget_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf.internal import enum_type_wrapper as _enum_type_wrapper
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class CandidateDiagnoses(_message.Message):
    __slots__ = ("ranked", "outcome", "summary", "set_aside")
    class Outcome(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
        __slots__ = ()
        OUTCOME_UNSPECIFIED: _ClassVar[CandidateDiagnoses.Outcome]
        OUTCOME_STRONG_CANDIDATE: _ClassVar[CandidateDiagnoses.Outcome]
        OUTCOME_POSSIBLE_CANDIDATE: _ClassVar[CandidateDiagnoses.Outcome]
        OUTCOME_NO_STRONG_CANDIDATE: _ClassVar[CandidateDiagnoses.Outcome]
    OUTCOME_UNSPECIFIED: CandidateDiagnoses.Outcome
    OUTCOME_STRONG_CANDIDATE: CandidateDiagnoses.Outcome
    OUTCOME_POSSIBLE_CANDIDATE: CandidateDiagnoses.Outcome
    OUTCOME_NO_STRONG_CANDIDATE: CandidateDiagnoses.Outcome
    class Strength(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
        __slots__ = ()
        STRENGTH_UNSPECIFIED: _ClassVar[CandidateDiagnoses.Strength]
        STRENGTH_STRONG: _ClassVar[CandidateDiagnoses.Strength]
        STRENGTH_MODERATE: _ClassVar[CandidateDiagnoses.Strength]
        STRENGTH_WEAK: _ClassVar[CandidateDiagnoses.Strength]
    STRENGTH_UNSPECIFIED: CandidateDiagnoses.Strength
    STRENGTH_STRONG: CandidateDiagnoses.Strength
    STRENGTH_MODERATE: CandidateDiagnoses.Strength
    STRENGTH_WEAK: CandidateDiagnoses.Strength
    class Verdict(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
        __slots__ = ()
        VERDICT_UNSPECIFIED: _ClassVar[CandidateDiagnoses.Verdict]
        VERDICT_VIABLE: _ClassVar[CandidateDiagnoses.Verdict]
        VERDICT_FOLLOW_UP: _ClassVar[CandidateDiagnoses.Verdict]
        VERDICT_NOT_VIABLE: _ClassVar[CandidateDiagnoses.Verdict]
    VERDICT_UNSPECIFIED: CandidateDiagnoses.Verdict
    VERDICT_VIABLE: CandidateDiagnoses.Verdict
    VERDICT_FOLLOW_UP: CandidateDiagnoses.Verdict
    VERDICT_NOT_VIABLE: CandidateDiagnoses.Verdict
    class Rating(_message.Message):
        __slots__ = ("level", "reason")
        LEVEL_FIELD_NUMBER: _ClassVar[int]
        REASON_FIELD_NUMBER: _ClassVar[int]
        level: CandidateDiagnoses.Strength
        reason: str
        def __init__(self, level: _Optional[_Union[CandidateDiagnoses.Strength, str]] = ..., reason: _Optional[str] = ...) -> None: ...
    class Citation(_message.Message):
        __slots__ = ("doc_id", "quote")
        DOC_ID_FIELD_NUMBER: _ClassVar[int]
        QUOTE_FIELD_NUMBER: _ClassVar[int]
        doc_id: str
        quote: str
        def __init__(self, doc_id: _Optional[str] = ..., quote: _Optional[str] = ...) -> None: ...
    class Source(_message.Message):
        __slots__ = ("name", "versions")
        NAME_FIELD_NUMBER: _ClassVar[int]
        VERSIONS_FIELD_NUMBER: _ClassVar[int]
        name: str
        versions: _containers.RepeatedScalarFieldContainer[str]
        def __init__(self, name: _Optional[str] = ..., versions: _Optional[_Iterable[str]] = ...) -> None: ...
    class Gap(_message.Message):
        __slots__ = ("block", "reason")
        class Block(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
            __slots__ = ()
            BLOCK_UNSPECIFIED: _ClassVar[CandidateDiagnoses.Gap.Block]
            BLOCK_CALLS: _ClassVar[CandidateDiagnoses.Gap.Block]
            BLOCK_ANNOTATION: _ClassVar[CandidateDiagnoses.Gap.Block]
            BLOCK_POPULATION: _ClassVar[CandidateDiagnoses.Gap.Block]
            BLOCK_SCORES: _ClassVar[CandidateDiagnoses.Gap.Block]
            BLOCK_CLINVAR: _ClassVar[CandidateDiagnoses.Gap.Block]
            BLOCK_VALIDITY: _ClassVar[CandidateDiagnoses.Gap.Block]
            BLOCK_PANELS: _ClassVar[CandidateDiagnoses.Gap.Block]
            BLOCK_TRANSCRIPT_MAP: _ClassVar[CandidateDiagnoses.Gap.Block]
        BLOCK_UNSPECIFIED: CandidateDiagnoses.Gap.Block
        BLOCK_CALLS: CandidateDiagnoses.Gap.Block
        BLOCK_ANNOTATION: CandidateDiagnoses.Gap.Block
        BLOCK_POPULATION: CandidateDiagnoses.Gap.Block
        BLOCK_SCORES: CandidateDiagnoses.Gap.Block
        BLOCK_CLINVAR: CandidateDiagnoses.Gap.Block
        BLOCK_VALIDITY: CandidateDiagnoses.Gap.Block
        BLOCK_PANELS: CandidateDiagnoses.Gap.Block
        BLOCK_TRANSCRIPT_MAP: CandidateDiagnoses.Gap.Block
        BLOCK_FIELD_NUMBER: _ClassVar[int]
        REASON_FIELD_NUMBER: _ClassVar[int]
        block: CandidateDiagnoses.Gap.Block
        reason: str
        def __init__(self, block: _Optional[_Union[CandidateDiagnoses.Gap.Block, str]] = ..., reason: _Optional[str] = ...) -> None: ...
    class MemberCall(_message.Message):
        __slots__ = ("sample_id", "genotype", "depth", "alt_reads", "genotype_quality", "carries", "zygosity")
        class Zygosity(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
            __slots__ = ()
            ZYGOSITY_UNSPECIFIED: _ClassVar[CandidateDiagnoses.MemberCall.Zygosity]
            ZYGOSITY_HOM_REF: _ClassVar[CandidateDiagnoses.MemberCall.Zygosity]
            ZYGOSITY_HET: _ClassVar[CandidateDiagnoses.MemberCall.Zygosity]
            ZYGOSITY_HOM_ALT: _ClassVar[CandidateDiagnoses.MemberCall.Zygosity]
        ZYGOSITY_UNSPECIFIED: CandidateDiagnoses.MemberCall.Zygosity
        ZYGOSITY_HOM_REF: CandidateDiagnoses.MemberCall.Zygosity
        ZYGOSITY_HET: CandidateDiagnoses.MemberCall.Zygosity
        ZYGOSITY_HOM_ALT: CandidateDiagnoses.MemberCall.Zygosity
        SAMPLE_ID_FIELD_NUMBER: _ClassVar[int]
        GENOTYPE_FIELD_NUMBER: _ClassVar[int]
        DEPTH_FIELD_NUMBER: _ClassVar[int]
        ALT_READS_FIELD_NUMBER: _ClassVar[int]
        GENOTYPE_QUALITY_FIELD_NUMBER: _ClassVar[int]
        CARRIES_FIELD_NUMBER: _ClassVar[int]
        ZYGOSITY_FIELD_NUMBER: _ClassVar[int]
        sample_id: str
        genotype: str
        depth: int
        alt_reads: int
        genotype_quality: int
        carries: bool
        zygosity: CandidateDiagnoses.MemberCall.Zygosity
        def __init__(self, sample_id: _Optional[str] = ..., genotype: _Optional[str] = ..., depth: _Optional[int] = ..., alt_reads: _Optional[int] = ..., genotype_quality: _Optional[int] = ..., carries: _Optional[bool] = ..., zygosity: _Optional[_Union[CandidateDiagnoses.MemberCall.Zygosity, str]] = ...) -> None: ...
    class Annotation(_message.Message):
        __slots__ = ("transcript", "mane_select", "hgvs_c", "hgvs_p", "hgvs_g", "consequences", "gene_symbol", "source")
        TRANSCRIPT_FIELD_NUMBER: _ClassVar[int]
        MANE_SELECT_FIELD_NUMBER: _ClassVar[int]
        HGVS_C_FIELD_NUMBER: _ClassVar[int]
        HGVS_P_FIELD_NUMBER: _ClassVar[int]
        HGVS_G_FIELD_NUMBER: _ClassVar[int]
        CONSEQUENCES_FIELD_NUMBER: _ClassVar[int]
        GENE_SYMBOL_FIELD_NUMBER: _ClassVar[int]
        SOURCE_FIELD_NUMBER: _ClassVar[int]
        transcript: str
        mane_select: bool
        hgvs_c: str
        hgvs_p: str
        hgvs_g: str
        consequences: _containers.RepeatedScalarFieldContainer[str]
        gene_symbol: str
        source: CandidateDiagnoses.Source
        def __init__(self, transcript: _Optional[str] = ..., mane_select: _Optional[bool] = ..., hgvs_c: _Optional[str] = ..., hgvs_p: _Optional[str] = ..., hgvs_g: _Optional[str] = ..., consequences: _Optional[_Iterable[str]] = ..., gene_symbol: _Optional[str] = ..., source: _Optional[_Union[CandidateDiagnoses.Source, _Mapping]] = ...) -> None: ...
    class AncestryCount(_message.Message):
        __slots__ = ("group", "allele_count", "allele_number", "homozygotes")
        GROUP_FIELD_NUMBER: _ClassVar[int]
        ALLELE_COUNT_FIELD_NUMBER: _ClassVar[int]
        ALLELE_NUMBER_FIELD_NUMBER: _ClassVar[int]
        HOMOZYGOTES_FIELD_NUMBER: _ClassVar[int]
        group: str
        allele_count: int
        allele_number: int
        homozygotes: int
        def __init__(self, group: _Optional[str] = ..., allele_count: _Optional[int] = ..., allele_number: _Optional[int] = ..., homozygotes: _Optional[int] = ...) -> None: ...
    class JointCounts(_message.Message):
        __slots__ = ("allele_count", "homozygotes", "frequency")
        ALLELE_COUNT_FIELD_NUMBER: _ClassVar[int]
        HOMOZYGOTES_FIELD_NUMBER: _ClassVar[int]
        FREQUENCY_FIELD_NUMBER: _ClassVar[int]
        allele_count: int
        homozygotes: int
        frequency: float
        def __init__(self, allele_count: _Optional[int] = ..., homozygotes: _Optional[int] = ..., frequency: _Optional[float] = ...) -> None: ...
    class CallsetCounts(_message.Message):
        __slots__ = ("allele_count", "allele_number", "homozygotes", "hemizygotes", "by_ancestry")
        ALLELE_COUNT_FIELD_NUMBER: _ClassVar[int]
        ALLELE_NUMBER_FIELD_NUMBER: _ClassVar[int]
        HOMOZYGOTES_FIELD_NUMBER: _ClassVar[int]
        HEMIZYGOTES_FIELD_NUMBER: _ClassVar[int]
        BY_ANCESTRY_FIELD_NUMBER: _ClassVar[int]
        allele_count: int
        allele_number: int
        homozygotes: int
        hemizygotes: int
        by_ancestry: _containers.RepeatedCompositeFieldContainer[CandidateDiagnoses.AncestryCount]
        def __init__(self, allele_count: _Optional[int] = ..., allele_number: _Optional[int] = ..., homozygotes: _Optional[int] = ..., hemizygotes: _Optional[int] = ..., by_ancestry: _Optional[_Iterable[_Union[CandidateDiagnoses.AncestryCount, _Mapping]]] = ...) -> None: ...
    class Population(_message.Message):
        __slots__ = ("joint", "exomes", "genomes", "source")
        JOINT_FIELD_NUMBER: _ClassVar[int]
        EXOMES_FIELD_NUMBER: _ClassVar[int]
        GENOMES_FIELD_NUMBER: _ClassVar[int]
        SOURCE_FIELD_NUMBER: _ClassVar[int]
        joint: CandidateDiagnoses.JointCounts
        exomes: CandidateDiagnoses.CallsetCounts
        genomes: CandidateDiagnoses.CallsetCounts
        source: CandidateDiagnoses.Source
        def __init__(self, joint: _Optional[_Union[CandidateDiagnoses.JointCounts, _Mapping]] = ..., exomes: _Optional[_Union[CandidateDiagnoses.CallsetCounts, _Mapping]] = ..., genomes: _Optional[_Union[CandidateDiagnoses.CallsetCounts, _Mapping]] = ..., source: _Optional[_Union[CandidateDiagnoses.Source, _Mapping]] = ...) -> None: ...
    class PredictorScore(_message.Message):
        __slots__ = ("predictor", "score", "policy_pick", "points", "source")
        class Predictor(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
            __slots__ = ()
            PREDICTOR_UNSPECIFIED: _ClassVar[CandidateDiagnoses.PredictorScore.Predictor]
            PREDICTOR_REVEL: _ClassVar[CandidateDiagnoses.PredictorScore.Predictor]
            PREDICTOR_ALPHAMISSENSE: _ClassVar[CandidateDiagnoses.PredictorScore.Predictor]
            PREDICTOR_ALPHAMISSENSE_ISOFORM: _ClassVar[CandidateDiagnoses.PredictorScore.Predictor]
            PREDICTOR_ALPHAMISSENSE_MAX: _ClassVar[CandidateDiagnoses.PredictorScore.Predictor]
            PREDICTOR_SPLICEAI_MAX: _ClassVar[CandidateDiagnoses.PredictorScore.Predictor]
        PREDICTOR_UNSPECIFIED: CandidateDiagnoses.PredictorScore.Predictor
        PREDICTOR_REVEL: CandidateDiagnoses.PredictorScore.Predictor
        PREDICTOR_ALPHAMISSENSE: CandidateDiagnoses.PredictorScore.Predictor
        PREDICTOR_ALPHAMISSENSE_ISOFORM: CandidateDiagnoses.PredictorScore.Predictor
        PREDICTOR_ALPHAMISSENSE_MAX: CandidateDiagnoses.PredictorScore.Predictor
        PREDICTOR_SPLICEAI_MAX: CandidateDiagnoses.PredictorScore.Predictor
        PREDICTOR_FIELD_NUMBER: _ClassVar[int]
        SCORE_FIELD_NUMBER: _ClassVar[int]
        POLICY_PICK_FIELD_NUMBER: _ClassVar[int]
        POINTS_FIELD_NUMBER: _ClassVar[int]
        SOURCE_FIELD_NUMBER: _ClassVar[int]
        predictor: CandidateDiagnoses.PredictorScore.Predictor
        score: float
        policy_pick: bool
        points: str
        source: CandidateDiagnoses.Source
        def __init__(self, predictor: _Optional[_Union[CandidateDiagnoses.PredictorScore.Predictor, str]] = ..., score: _Optional[float] = ..., policy_pick: _Optional[bool] = ..., points: _Optional[str] = ..., source: _Optional[_Union[CandidateDiagnoses.Source, _Mapping]] = ...) -> None: ...
    class ClinVar(_message.Message):
        __slots__ = ("no_record", "variation_id", "classification", "review_stars", "conditions", "source")
        NO_RECORD_FIELD_NUMBER: _ClassVar[int]
        VARIATION_ID_FIELD_NUMBER: _ClassVar[int]
        CLASSIFICATION_FIELD_NUMBER: _ClassVar[int]
        REVIEW_STARS_FIELD_NUMBER: _ClassVar[int]
        CONDITIONS_FIELD_NUMBER: _ClassVar[int]
        SOURCE_FIELD_NUMBER: _ClassVar[int]
        no_record: bool
        variation_id: str
        classification: str
        review_stars: int
        conditions: _containers.RepeatedScalarFieldContainer[str]
        source: CandidateDiagnoses.Source
        def __init__(self, no_record: _Optional[bool] = ..., variation_id: _Optional[str] = ..., classification: _Optional[str] = ..., review_stars: _Optional[int] = ..., conditions: _Optional[_Iterable[str]] = ..., source: _Optional[_Union[CandidateDiagnoses.Source, _Mapping]] = ...) -> None: ...
    class Constraint(_message.Message):
        __slots__ = ("regional_missense", "mpc", "genomic_z", "source")
        class RegionalMissense(_message.Message):
            __slots__ = ("observed_expected", "high_coverage")
            OBSERVED_EXPECTED_FIELD_NUMBER: _ClassVar[int]
            HIGH_COVERAGE_FIELD_NUMBER: _ClassVar[int]
            observed_expected: float
            high_coverage: bool
            def __init__(self, observed_expected: _Optional[float] = ..., high_coverage: _Optional[bool] = ...) -> None: ...
        REGIONAL_MISSENSE_FIELD_NUMBER: _ClassVar[int]
        MPC_FIELD_NUMBER: _ClassVar[int]
        GENOMIC_Z_FIELD_NUMBER: _ClassVar[int]
        SOURCE_FIELD_NUMBER: _ClassVar[int]
        regional_missense: CandidateDiagnoses.Constraint.RegionalMissense
        mpc: float
        genomic_z: float
        source: CandidateDiagnoses.Source
        def __init__(self, regional_missense: _Optional[_Union[CandidateDiagnoses.Constraint.RegionalMissense, _Mapping]] = ..., mpc: _Optional[float] = ..., genomic_z: _Optional[float] = ..., source: _Optional[_Union[CandidateDiagnoses.Source, _Mapping]] = ...) -> None: ...
    class VariantFacts(_message.Message):
        __slots__ = ("calls", "calls_source", "annotation", "population", "scores", "clinvar", "gaps", "constraint")
        CALLS_FIELD_NUMBER: _ClassVar[int]
        CALLS_SOURCE_FIELD_NUMBER: _ClassVar[int]
        ANNOTATION_FIELD_NUMBER: _ClassVar[int]
        POPULATION_FIELD_NUMBER: _ClassVar[int]
        SCORES_FIELD_NUMBER: _ClassVar[int]
        CLINVAR_FIELD_NUMBER: _ClassVar[int]
        GAPS_FIELD_NUMBER: _ClassVar[int]
        CONSTRAINT_FIELD_NUMBER: _ClassVar[int]
        calls: _containers.RepeatedCompositeFieldContainer[CandidateDiagnoses.MemberCall]
        calls_source: CandidateDiagnoses.Source
        annotation: CandidateDiagnoses.Annotation
        population: CandidateDiagnoses.Population
        scores: _containers.RepeatedCompositeFieldContainer[CandidateDiagnoses.PredictorScore]
        clinvar: CandidateDiagnoses.ClinVar
        gaps: _containers.RepeatedCompositeFieldContainer[CandidateDiagnoses.Gap]
        constraint: CandidateDiagnoses.Constraint
        def __init__(self, calls: _Optional[_Iterable[_Union[CandidateDiagnoses.MemberCall, _Mapping]]] = ..., calls_source: _Optional[_Union[CandidateDiagnoses.Source, _Mapping]] = ..., annotation: _Optional[_Union[CandidateDiagnoses.Annotation, _Mapping]] = ..., population: _Optional[_Union[CandidateDiagnoses.Population, _Mapping]] = ..., scores: _Optional[_Iterable[_Union[CandidateDiagnoses.PredictorScore, _Mapping]]] = ..., clinvar: _Optional[_Union[CandidateDiagnoses.ClinVar, _Mapping]] = ..., gaps: _Optional[_Iterable[_Union[CandidateDiagnoses.Gap, _Mapping]]] = ..., constraint: _Optional[_Union[CandidateDiagnoses.Constraint, _Mapping]] = ...) -> None: ...
    class Validity(_message.Message):
        __slots__ = ("source", "disease", "ontology_id", "statements", "inheritance")
        class Statement(_message.Message):
            __slots__ = ("submitter", "classification", "date")
            SUBMITTER_FIELD_NUMBER: _ClassVar[int]
            CLASSIFICATION_FIELD_NUMBER: _ClassVar[int]
            DATE_FIELD_NUMBER: _ClassVar[int]
            submitter: str
            classification: str
            date: str
            def __init__(self, submitter: _Optional[str] = ..., classification: _Optional[str] = ..., date: _Optional[str] = ...) -> None: ...
        SOURCE_FIELD_NUMBER: _ClassVar[int]
        DISEASE_FIELD_NUMBER: _ClassVar[int]
        ONTOLOGY_ID_FIELD_NUMBER: _ClassVar[int]
        STATEMENTS_FIELD_NUMBER: _ClassVar[int]
        INHERITANCE_FIELD_NUMBER: _ClassVar[int]
        source: str
        disease: str
        ontology_id: str
        statements: _containers.RepeatedCompositeFieldContainer[CandidateDiagnoses.Validity.Statement]
        inheritance: str
        def __init__(self, source: _Optional[str] = ..., disease: _Optional[str] = ..., ontology_id: _Optional[str] = ..., statements: _Optional[_Iterable[_Union[CandidateDiagnoses.Validity.Statement, _Mapping]]] = ..., inheritance: _Optional[str] = ...) -> None: ...
    class PanelEntry(_message.Message):
        __slots__ = ("panel", "confidence", "inheritance", "panel_id")
        class Confidence(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
            __slots__ = ()
            CONFIDENCE_UNSPECIFIED: _ClassVar[CandidateDiagnoses.PanelEntry.Confidence]
            CONFIDENCE_GREEN: _ClassVar[CandidateDiagnoses.PanelEntry.Confidence]
            CONFIDENCE_AMBER: _ClassVar[CandidateDiagnoses.PanelEntry.Confidence]
            CONFIDENCE_RED: _ClassVar[CandidateDiagnoses.PanelEntry.Confidence]
            CONFIDENCE_NO_LIST: _ClassVar[CandidateDiagnoses.PanelEntry.Confidence]
        CONFIDENCE_UNSPECIFIED: CandidateDiagnoses.PanelEntry.Confidence
        CONFIDENCE_GREEN: CandidateDiagnoses.PanelEntry.Confidence
        CONFIDENCE_AMBER: CandidateDiagnoses.PanelEntry.Confidence
        CONFIDENCE_RED: CandidateDiagnoses.PanelEntry.Confidence
        CONFIDENCE_NO_LIST: CandidateDiagnoses.PanelEntry.Confidence
        PANEL_FIELD_NUMBER: _ClassVar[int]
        CONFIDENCE_FIELD_NUMBER: _ClassVar[int]
        INHERITANCE_FIELD_NUMBER: _ClassVar[int]
        PANEL_ID_FIELD_NUMBER: _ClassVar[int]
        panel: str
        confidence: CandidateDiagnoses.PanelEntry.Confidence
        inheritance: str
        panel_id: int
        def __init__(self, panel: _Optional[str] = ..., confidence: _Optional[_Union[CandidateDiagnoses.PanelEntry.Confidence, str]] = ..., inheritance: _Optional[str] = ..., panel_id: _Optional[int] = ...) -> None: ...
    class HgncGene(_message.Message):
        __slots__ = ("name", "previous_symbols", "alias_symbols", "ensembl_gene_id", "uniprot_ids", "source")
        NAME_FIELD_NUMBER: _ClassVar[int]
        PREVIOUS_SYMBOLS_FIELD_NUMBER: _ClassVar[int]
        ALIAS_SYMBOLS_FIELD_NUMBER: _ClassVar[int]
        ENSEMBL_GENE_ID_FIELD_NUMBER: _ClassVar[int]
        UNIPROT_IDS_FIELD_NUMBER: _ClassVar[int]
        SOURCE_FIELD_NUMBER: _ClassVar[int]
        name: str
        previous_symbols: _containers.RepeatedScalarFieldContainer[str]
        alias_symbols: _containers.RepeatedScalarFieldContainer[str]
        ensembl_gene_id: str
        uniprot_ids: _containers.RepeatedScalarFieldContainer[str]
        source: CandidateDiagnoses.Source
        def __init__(self, name: _Optional[str] = ..., previous_symbols: _Optional[_Iterable[str]] = ..., alias_symbols: _Optional[_Iterable[str]] = ..., ensembl_gene_id: _Optional[str] = ..., uniprot_ids: _Optional[_Iterable[str]] = ..., source: _Optional[_Union[CandidateDiagnoses.Source, _Mapping]] = ...) -> None: ...
    class GeneFacts(_message.Message):
        __slots__ = ("gene_symbol", "validity", "validity_source", "panels", "panels_source", "gaps", "transcript_map", "hgnc")
        GENE_SYMBOL_FIELD_NUMBER: _ClassVar[int]
        VALIDITY_FIELD_NUMBER: _ClassVar[int]
        VALIDITY_SOURCE_FIELD_NUMBER: _ClassVar[int]
        PANELS_FIELD_NUMBER: _ClassVar[int]
        PANELS_SOURCE_FIELD_NUMBER: _ClassVar[int]
        GAPS_FIELD_NUMBER: _ClassVar[int]
        TRANSCRIPT_MAP_FIELD_NUMBER: _ClassVar[int]
        HGNC_FIELD_NUMBER: _ClassVar[int]
        gene_symbol: str
        validity: _containers.RepeatedCompositeFieldContainer[CandidateDiagnoses.Validity]
        validity_source: CandidateDiagnoses.Source
        panels: _containers.RepeatedCompositeFieldContainer[CandidateDiagnoses.PanelEntry]
        panels_source: CandidateDiagnoses.Source
        gaps: _containers.RepeatedCompositeFieldContainer[CandidateDiagnoses.Gap]
        transcript_map: _transcript_map_pb2.TranscriptMap
        hgnc: CandidateDiagnoses.HgncGene
        def __init__(self, gene_symbol: _Optional[str] = ..., validity: _Optional[_Iterable[_Union[CandidateDiagnoses.Validity, _Mapping]]] = ..., validity_source: _Optional[_Union[CandidateDiagnoses.Source, _Mapping]] = ..., panels: _Optional[_Iterable[_Union[CandidateDiagnoses.PanelEntry, _Mapping]]] = ..., panels_source: _Optional[_Union[CandidateDiagnoses.Source, _Mapping]] = ..., gaps: _Optional[_Iterable[_Union[CandidateDiagnoses.Gap, _Mapping]]] = ..., transcript_map: _Optional[_Union[_transcript_map_pb2.TranscriptMap, _Mapping]] = ..., hgnc: _Optional[_Union[CandidateDiagnoses.HgncGene, _Mapping]] = ...) -> None: ...
    class TranscriptChoice(_message.Message):
        __slots__ = ("accession", "reason")
        ACCESSION_FIELD_NUMBER: _ClassVar[int]
        REASON_FIELD_NUMBER: _ClassVar[int]
        accession: str
        reason: str
        def __init__(self, accession: _Optional[str] = ..., reason: _Optional[str] = ...) -> None: ...
    class Variant(_message.Message):
        __slots__ = ("reads_checked", "id", "chrom", "pos", "ref", "alt", "end", "zygosity", "parent_of_origin", "disomy", "transcript", "origin", "facts")
        class Zygosity(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
            __slots__ = ()
            ZYGOSITY_UNSPECIFIED: _ClassVar[CandidateDiagnoses.Variant.Zygosity]
            ZYGOSITY_HETEROZYGOUS: _ClassVar[CandidateDiagnoses.Variant.Zygosity]
            ZYGOSITY_HOMOZYGOUS: _ClassVar[CandidateDiagnoses.Variant.Zygosity]
            ZYGOSITY_HEMIZYGOUS: _ClassVar[CandidateDiagnoses.Variant.Zygosity]
            ZYGOSITY_UNKNOWN: _ClassVar[CandidateDiagnoses.Variant.Zygosity]
            ZYGOSITY_HOMOPLASMIC: _ClassVar[CandidateDiagnoses.Variant.Zygosity]
            ZYGOSITY_HETEROPLASMIC: _ClassVar[CandidateDiagnoses.Variant.Zygosity]
        ZYGOSITY_UNSPECIFIED: CandidateDiagnoses.Variant.Zygosity
        ZYGOSITY_HETEROZYGOUS: CandidateDiagnoses.Variant.Zygosity
        ZYGOSITY_HOMOZYGOUS: CandidateDiagnoses.Variant.Zygosity
        ZYGOSITY_HEMIZYGOUS: CandidateDiagnoses.Variant.Zygosity
        ZYGOSITY_UNKNOWN: CandidateDiagnoses.Variant.Zygosity
        ZYGOSITY_HOMOPLASMIC: CandidateDiagnoses.Variant.Zygosity
        ZYGOSITY_HETEROPLASMIC: CandidateDiagnoses.Variant.Zygosity
        class Origin(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
            __slots__ = ()
            ORIGIN_UNSPECIFIED: _ClassVar[CandidateDiagnoses.Variant.Origin]
            ORIGIN_DE_NOVO: _ClassVar[CandidateDiagnoses.Variant.Origin]
            ORIGIN_MATERNAL: _ClassVar[CandidateDiagnoses.Variant.Origin]
            ORIGIN_PATERNAL: _ClassVar[CandidateDiagnoses.Variant.Origin]
            ORIGIN_BIPARENTAL: _ClassVar[CandidateDiagnoses.Variant.Origin]
            ORIGIN_INHERITED: _ClassVar[CandidateDiagnoses.Variant.Origin]
            ORIGIN_UNKNOWN: _ClassVar[CandidateDiagnoses.Variant.Origin]
        ORIGIN_UNSPECIFIED: CandidateDiagnoses.Variant.Origin
        ORIGIN_DE_NOVO: CandidateDiagnoses.Variant.Origin
        ORIGIN_MATERNAL: CandidateDiagnoses.Variant.Origin
        ORIGIN_PATERNAL: CandidateDiagnoses.Variant.Origin
        ORIGIN_BIPARENTAL: CandidateDiagnoses.Variant.Origin
        ORIGIN_INHERITED: CandidateDiagnoses.Variant.Origin
        ORIGIN_UNKNOWN: CandidateDiagnoses.Variant.Origin
        class ParentOfOrigin(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
            __slots__ = ()
            PARENT_OF_ORIGIN_UNSPECIFIED: _ClassVar[CandidateDiagnoses.Variant.ParentOfOrigin]
            PARENT_OF_ORIGIN_PATERNAL: _ClassVar[CandidateDiagnoses.Variant.ParentOfOrigin]
            PARENT_OF_ORIGIN_MATERNAL: _ClassVar[CandidateDiagnoses.Variant.ParentOfOrigin]
        PARENT_OF_ORIGIN_UNSPECIFIED: CandidateDiagnoses.Variant.ParentOfOrigin
        PARENT_OF_ORIGIN_PATERNAL: CandidateDiagnoses.Variant.ParentOfOrigin
        PARENT_OF_ORIGIN_MATERNAL: CandidateDiagnoses.Variant.ParentOfOrigin
        class Disomy(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
            __slots__ = ()
            DISOMY_UNSPECIFIED: _ClassVar[CandidateDiagnoses.Variant.Disomy]
            DISOMY_ISODISOMY: _ClassVar[CandidateDiagnoses.Variant.Disomy]
            DISOMY_HETERODISOMY: _ClassVar[CandidateDiagnoses.Variant.Disomy]
            DISOMY_MIXED: _ClassVar[CandidateDiagnoses.Variant.Disomy]
        DISOMY_UNSPECIFIED: CandidateDiagnoses.Variant.Disomy
        DISOMY_ISODISOMY: CandidateDiagnoses.Variant.Disomy
        DISOMY_HETERODISOMY: CandidateDiagnoses.Variant.Disomy
        DISOMY_MIXED: CandidateDiagnoses.Variant.Disomy
        READS_CHECKED_FIELD_NUMBER: _ClassVar[int]
        ID_FIELD_NUMBER: _ClassVar[int]
        CHROM_FIELD_NUMBER: _ClassVar[int]
        POS_FIELD_NUMBER: _ClassVar[int]
        REF_FIELD_NUMBER: _ClassVar[int]
        ALT_FIELD_NUMBER: _ClassVar[int]
        END_FIELD_NUMBER: _ClassVar[int]
        ZYGOSITY_FIELD_NUMBER: _ClassVar[int]
        PARENT_OF_ORIGIN_FIELD_NUMBER: _ClassVar[int]
        DISOMY_FIELD_NUMBER: _ClassVar[int]
        TRANSCRIPT_FIELD_NUMBER: _ClassVar[int]
        ORIGIN_FIELD_NUMBER: _ClassVar[int]
        FACTS_FIELD_NUMBER: _ClassVar[int]
        reads_checked: bool
        id: str
        chrom: str
        pos: int
        ref: str
        alt: str
        end: int
        zygosity: CandidateDiagnoses.Variant.Zygosity
        parent_of_origin: CandidateDiagnoses.Variant.ParentOfOrigin
        disomy: CandidateDiagnoses.Variant.Disomy
        transcript: CandidateDiagnoses.TranscriptChoice
        origin: CandidateDiagnoses.Variant.Origin
        facts: CandidateDiagnoses.VariantFacts
        def __init__(self, reads_checked: _Optional[bool] = ..., id: _Optional[str] = ..., chrom: _Optional[str] = ..., pos: _Optional[int] = ..., ref: _Optional[str] = ..., alt: _Optional[str] = ..., end: _Optional[int] = ..., zygosity: _Optional[_Union[CandidateDiagnoses.Variant.Zygosity, str]] = ..., parent_of_origin: _Optional[_Union[CandidateDiagnoses.Variant.ParentOfOrigin, str]] = ..., disomy: _Optional[_Union[CandidateDiagnoses.Variant.Disomy, str]] = ..., transcript: _Optional[_Union[CandidateDiagnoses.TranscriptChoice, _Mapping]] = ..., origin: _Optional[_Union[CandidateDiagnoses.Variant.Origin, str]] = ..., facts: _Optional[_Union[CandidateDiagnoses.VariantFacts, _Mapping]] = ...) -> None: ...
    class CandidateDiagnosis(_message.Message):
        __slots__ = ("variants", "phase", "disease", "ontology_id", "inheritance", "id", "hgnc_id", "variant_evidence", "segregation", "explained_term_ids", "explained_features", "gene_facts")
        class Phase(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
            __slots__ = ()
            PHASE_UNSPECIFIED: _ClassVar[CandidateDiagnoses.CandidateDiagnosis.Phase]
            PHASE_TRANS: _ClassVar[CandidateDiagnoses.CandidateDiagnosis.Phase]
            PHASE_CIS: _ClassVar[CandidateDiagnoses.CandidateDiagnosis.Phase]
            PHASE_UNKNOWN: _ClassVar[CandidateDiagnoses.CandidateDiagnosis.Phase]
        PHASE_UNSPECIFIED: CandidateDiagnoses.CandidateDiagnosis.Phase
        PHASE_TRANS: CandidateDiagnoses.CandidateDiagnosis.Phase
        PHASE_CIS: CandidateDiagnoses.CandidateDiagnosis.Phase
        PHASE_UNKNOWN: CandidateDiagnoses.CandidateDiagnosis.Phase
        class Inheritance(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
            __slots__ = ()
            INHERITANCE_UNSPECIFIED: _ClassVar[CandidateDiagnoses.CandidateDiagnosis.Inheritance]
            INHERITANCE_AUTOSOMAL_DOMINANT: _ClassVar[CandidateDiagnoses.CandidateDiagnosis.Inheritance]
            INHERITANCE_AUTOSOMAL_RECESSIVE: _ClassVar[CandidateDiagnoses.CandidateDiagnosis.Inheritance]
            INHERITANCE_X_LINKED_DOMINANT: _ClassVar[CandidateDiagnoses.CandidateDiagnosis.Inheritance]
            INHERITANCE_X_LINKED_RECESSIVE: _ClassVar[CandidateDiagnoses.CandidateDiagnosis.Inheritance]
            INHERITANCE_MITOCHONDRIAL: _ClassVar[CandidateDiagnoses.CandidateDiagnosis.Inheritance]
            INHERITANCE_IMPRINTED: _ClassVar[CandidateDiagnoses.CandidateDiagnosis.Inheritance]
        INHERITANCE_UNSPECIFIED: CandidateDiagnoses.CandidateDiagnosis.Inheritance
        INHERITANCE_AUTOSOMAL_DOMINANT: CandidateDiagnoses.CandidateDiagnosis.Inheritance
        INHERITANCE_AUTOSOMAL_RECESSIVE: CandidateDiagnoses.CandidateDiagnosis.Inheritance
        INHERITANCE_X_LINKED_DOMINANT: CandidateDiagnoses.CandidateDiagnosis.Inheritance
        INHERITANCE_X_LINKED_RECESSIVE: CandidateDiagnoses.CandidateDiagnosis.Inheritance
        INHERITANCE_MITOCHONDRIAL: CandidateDiagnoses.CandidateDiagnosis.Inheritance
        INHERITANCE_IMPRINTED: CandidateDiagnoses.CandidateDiagnosis.Inheritance
        VARIANTS_FIELD_NUMBER: _ClassVar[int]
        PHASE_FIELD_NUMBER: _ClassVar[int]
        DISEASE_FIELD_NUMBER: _ClassVar[int]
        ONTOLOGY_ID_FIELD_NUMBER: _ClassVar[int]
        INHERITANCE_FIELD_NUMBER: _ClassVar[int]
        ID_FIELD_NUMBER: _ClassVar[int]
        HGNC_ID_FIELD_NUMBER: _ClassVar[int]
        VARIANT_EVIDENCE_FIELD_NUMBER: _ClassVar[int]
        SEGREGATION_FIELD_NUMBER: _ClassVar[int]
        EXPLAINED_TERM_IDS_FIELD_NUMBER: _ClassVar[int]
        EXPLAINED_FEATURES_FIELD_NUMBER: _ClassVar[int]
        GENE_FACTS_FIELD_NUMBER: _ClassVar[int]
        variants: _containers.RepeatedCompositeFieldContainer[CandidateDiagnoses.Variant]
        phase: CandidateDiagnoses.CandidateDiagnosis.Phase
        disease: str
        ontology_id: str
        inheritance: CandidateDiagnoses.CandidateDiagnosis.Inheritance
        id: str
        hgnc_id: str
        variant_evidence: CandidateDiagnoses.Rating
        segregation: CandidateDiagnoses.Rating
        explained_term_ids: _containers.RepeatedScalarFieldContainer[str]
        explained_features: _containers.RepeatedScalarFieldContainer[str]
        gene_facts: CandidateDiagnoses.GeneFacts
        def __init__(self, variants: _Optional[_Iterable[_Union[CandidateDiagnoses.Variant, _Mapping]]] = ..., phase: _Optional[_Union[CandidateDiagnoses.CandidateDiagnosis.Phase, str]] = ..., disease: _Optional[str] = ..., ontology_id: _Optional[str] = ..., inheritance: _Optional[_Union[CandidateDiagnoses.CandidateDiagnosis.Inheritance, str]] = ..., id: _Optional[str] = ..., hgnc_id: _Optional[str] = ..., variant_evidence: _Optional[_Union[CandidateDiagnoses.Rating, _Mapping]] = ..., segregation: _Optional[_Union[CandidateDiagnoses.Rating, _Mapping]] = ..., explained_term_ids: _Optional[_Iterable[str]] = ..., explained_features: _Optional[_Iterable[str]] = ..., gene_facts: _Optional[_Union[CandidateDiagnoses.GeneFacts, _Mapping]] = ...) -> None: ...
    class Entry(_message.Message):
        __slots__ = ("verdict", "note", "id", "diagnoses", "phenotype_fit", "unexplained_term_ids", "unexplained_features", "rationale", "against", "citations")
        VERDICT_FIELD_NUMBER: _ClassVar[int]
        NOTE_FIELD_NUMBER: _ClassVar[int]
        ID_FIELD_NUMBER: _ClassVar[int]
        DIAGNOSES_FIELD_NUMBER: _ClassVar[int]
        PHENOTYPE_FIT_FIELD_NUMBER: _ClassVar[int]
        UNEXPLAINED_TERM_IDS_FIELD_NUMBER: _ClassVar[int]
        UNEXPLAINED_FEATURES_FIELD_NUMBER: _ClassVar[int]
        RATIONALE_FIELD_NUMBER: _ClassVar[int]
        AGAINST_FIELD_NUMBER: _ClassVar[int]
        CITATIONS_FIELD_NUMBER: _ClassVar[int]
        verdict: CandidateDiagnoses.Verdict
        note: str
        id: str
        diagnoses: _containers.RepeatedCompositeFieldContainer[CandidateDiagnoses.CandidateDiagnosis]
        phenotype_fit: CandidateDiagnoses.Rating
        unexplained_term_ids: _containers.RepeatedScalarFieldContainer[str]
        unexplained_features: _containers.RepeatedScalarFieldContainer[str]
        rationale: str
        against: str
        citations: _containers.RepeatedCompositeFieldContainer[CandidateDiagnoses.Citation]
        def __init__(self, verdict: _Optional[_Union[CandidateDiagnoses.Verdict, str]] = ..., note: _Optional[str] = ..., id: _Optional[str] = ..., diagnoses: _Optional[_Iterable[_Union[CandidateDiagnoses.CandidateDiagnosis, _Mapping]]] = ..., phenotype_fit: _Optional[_Union[CandidateDiagnoses.Rating, _Mapping]] = ..., unexplained_term_ids: _Optional[_Iterable[str]] = ..., unexplained_features: _Optional[_Iterable[str]] = ..., rationale: _Optional[str] = ..., against: _Optional[str] = ..., citations: _Optional[_Iterable[_Union[CandidateDiagnoses.Citation, _Mapping]]] = ...) -> None: ...
    class SetAside(_message.Message):
        __slots__ = ("candidate", "reason")
        CANDIDATE_FIELD_NUMBER: _ClassVar[int]
        REASON_FIELD_NUMBER: _ClassVar[int]
        candidate: str
        reason: str
        def __init__(self, candidate: _Optional[str] = ..., reason: _Optional[str] = ...) -> None: ...
    RANKED_FIELD_NUMBER: _ClassVar[int]
    OUTCOME_FIELD_NUMBER: _ClassVar[int]
    SUMMARY_FIELD_NUMBER: _ClassVar[int]
    SET_ASIDE_FIELD_NUMBER: _ClassVar[int]
    ranked: _containers.RepeatedCompositeFieldContainer[CandidateDiagnoses.Entry]
    outcome: CandidateDiagnoses.Outcome
    summary: str
    set_aside: _containers.RepeatedCompositeFieldContainer[CandidateDiagnoses.SetAside]
    def __init__(self, ranked: _Optional[_Iterable[_Union[CandidateDiagnoses.Entry, _Mapping]]] = ..., outcome: _Optional[_Union[CandidateDiagnoses.Outcome, str]] = ..., summary: _Optional[str] = ..., set_aside: _Optional[_Iterable[_Union[CandidateDiagnoses.SetAside, _Mapping]]] = ...) -> None: ...
