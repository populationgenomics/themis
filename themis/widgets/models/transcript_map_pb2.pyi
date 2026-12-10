from buf.validate import validate_pb2 as _validate_pb2
from themis.evidence.models import evidence_pb2 as _evidence_pb2
from themis.widgets.models import widget_pb2 as _widget_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class TranscriptMap(_message.Message):
    __slots__ = ("transcript", "tracks", "provenance")
    class Citation(_message.Message):
        __slots__ = ("doc_id", "quote")
        DOC_ID_FIELD_NUMBER: _ClassVar[int]
        QUOTE_FIELD_NUMBER: _ClassVar[int]
        doc_id: str
        quote: str
        def __init__(self, doc_id: _Optional[str] = ..., quote: _Optional[str] = ...) -> None: ...
    class Run(_message.Message):
        __slots__ = ("start", "genomic_start", "length")
        START_FIELD_NUMBER: _ClassVar[int]
        GENOMIC_START_FIELD_NUMBER: _ClassVar[int]
        LENGTH_FIELD_NUMBER: _ClassVar[int]
        start: int
        genomic_start: int
        length: int
        def __init__(self, start: _Optional[int] = ..., genomic_start: _Optional[int] = ..., length: _Optional[int] = ...) -> None: ...
    class Exon(_message.Message):
        __slots__ = ("start", "end", "genomic", "runs")
        START_FIELD_NUMBER: _ClassVar[int]
        END_FIELD_NUMBER: _ClassVar[int]
        GENOMIC_FIELD_NUMBER: _ClassVar[int]
        RUNS_FIELD_NUMBER: _ClassVar[int]
        start: int
        end: int
        genomic: _evidence_pb2.GenomicSpan
        runs: _containers.RepeatedCompositeFieldContainer[TranscriptMap.Run]
        def __init__(self, start: _Optional[int] = ..., end: _Optional[int] = ..., genomic: _Optional[_Union[_evidence_pb2.GenomicSpan, _Mapping]] = ..., runs: _Optional[_Iterable[_Union[TranscriptMap.Run, _Mapping]]] = ...) -> None: ...
    class Transcript(_message.Message):
        __slots__ = ("accession", "gene_symbol", "protein", "genome_build", "chromosome_accession", "strand", "mane_select", "mane_plus_clinical", "coding_length", "exons", "cds_start")
        ACCESSION_FIELD_NUMBER: _ClassVar[int]
        GENE_SYMBOL_FIELD_NUMBER: _ClassVar[int]
        PROTEIN_FIELD_NUMBER: _ClassVar[int]
        GENOME_BUILD_FIELD_NUMBER: _ClassVar[int]
        CHROMOSOME_ACCESSION_FIELD_NUMBER: _ClassVar[int]
        STRAND_FIELD_NUMBER: _ClassVar[int]
        MANE_SELECT_FIELD_NUMBER: _ClassVar[int]
        MANE_PLUS_CLINICAL_FIELD_NUMBER: _ClassVar[int]
        CODING_LENGTH_FIELD_NUMBER: _ClassVar[int]
        EXONS_FIELD_NUMBER: _ClassVar[int]
        CDS_START_FIELD_NUMBER: _ClassVar[int]
        accession: str
        gene_symbol: str
        protein: str
        genome_build: str
        chromosome_accession: str
        strand: int
        mane_select: bool
        mane_plus_clinical: bool
        coding_length: int
        exons: _containers.RepeatedCompositeFieldContainer[TranscriptMap.Exon]
        cds_start: int
        def __init__(self, accession: _Optional[str] = ..., gene_symbol: _Optional[str] = ..., protein: _Optional[str] = ..., genome_build: _Optional[str] = ..., chromosome_accession: _Optional[str] = ..., strand: _Optional[int] = ..., mane_select: _Optional[bool] = ..., mane_plus_clinical: _Optional[bool] = ..., coding_length: _Optional[int] = ..., exons: _Optional[_Iterable[_Union[TranscriptMap.Exon, _Mapping]]] = ..., cds_start: _Optional[int] = ...) -> None: ...
    class Variant(_message.Message):
        __slots__ = ("label", "genomic", "residues", "consequence", "citation")
        LABEL_FIELD_NUMBER: _ClassVar[int]
        GENOMIC_FIELD_NUMBER: _ClassVar[int]
        RESIDUES_FIELD_NUMBER: _ClassVar[int]
        CONSEQUENCE_FIELD_NUMBER: _ClassVar[int]
        CITATION_FIELD_NUMBER: _ClassVar[int]
        label: str
        genomic: _evidence_pb2.GenomicSpan
        residues: _evidence_pb2.ResidueSpan
        consequence: _evidence_pb2.MolecularConsequence
        citation: TranscriptMap.Citation
        def __init__(self, label: _Optional[str] = ..., genomic: _Optional[_Union[_evidence_pb2.GenomicSpan, _Mapping]] = ..., residues: _Optional[_Union[_evidence_pb2.ResidueSpan, _Mapping]] = ..., consequence: _Optional[_Union[_evidence_pb2.MolecularConsequence, str]] = ..., citation: _Optional[_Union[TranscriptMap.Citation, _Mapping]] = ...) -> None: ...
    class GenomicRegion(_message.Message):
        __slots__ = ("label", "span", "citation")
        LABEL_FIELD_NUMBER: _ClassVar[int]
        SPAN_FIELD_NUMBER: _ClassVar[int]
        CITATION_FIELD_NUMBER: _ClassVar[int]
        label: str
        span: _evidence_pb2.GenomicSpan
        citation: TranscriptMap.Citation
        def __init__(self, label: _Optional[str] = ..., span: _Optional[_Union[_evidence_pb2.GenomicSpan, _Mapping]] = ..., citation: _Optional[_Union[TranscriptMap.Citation, _Mapping]] = ...) -> None: ...
    class ProteinRegion(_message.Message):
        __slots__ = ("label", "span", "citation")
        LABEL_FIELD_NUMBER: _ClassVar[int]
        SPAN_FIELD_NUMBER: _ClassVar[int]
        CITATION_FIELD_NUMBER: _ClassVar[int]
        label: str
        span: _evidence_pb2.ResidueSpan
        citation: TranscriptMap.Citation
        def __init__(self, label: _Optional[str] = ..., span: _Optional[_Union[_evidence_pb2.ResidueSpan, _Mapping]] = ..., citation: _Optional[_Union[TranscriptMap.Citation, _Mapping]] = ...) -> None: ...
    class CustomSpec(_message.Message):
        __slots__ = ("method",)
        METHOD_FIELD_NUMBER: _ClassVar[int]
        method: str
        def __init__(self, method: _Optional[str] = ...) -> None: ...
    class Variants(_message.Message):
        __slots__ = ("items", "spec")
        ITEMS_FIELD_NUMBER: _ClassVar[int]
        SPEC_FIELD_NUMBER: _ClassVar[int]
        items: _containers.RepeatedCompositeFieldContainer[TranscriptMap.Variant]
        spec: TranscriptMap.CustomSpec
        def __init__(self, items: _Optional[_Iterable[_Union[TranscriptMap.Variant, _Mapping]]] = ..., spec: _Optional[_Union[TranscriptMap.CustomSpec, _Mapping]] = ...) -> None: ...
    class GenomicRegions(_message.Message):
        __slots__ = ("items", "spec")
        ITEMS_FIELD_NUMBER: _ClassVar[int]
        SPEC_FIELD_NUMBER: _ClassVar[int]
        items: _containers.RepeatedCompositeFieldContainer[TranscriptMap.GenomicRegion]
        spec: TranscriptMap.CustomSpec
        def __init__(self, items: _Optional[_Iterable[_Union[TranscriptMap.GenomicRegion, _Mapping]]] = ..., spec: _Optional[_Union[TranscriptMap.CustomSpec, _Mapping]] = ...) -> None: ...
    class ProteinRegions(_message.Message):
        __slots__ = ("items", "spec")
        ITEMS_FIELD_NUMBER: _ClassVar[int]
        SPEC_FIELD_NUMBER: _ClassVar[int]
        items: _containers.RepeatedCompositeFieldContainer[TranscriptMap.ProteinRegion]
        spec: TranscriptMap.CustomSpec
        def __init__(self, items: _Optional[_Iterable[_Union[TranscriptMap.ProteinRegion, _Mapping]]] = ..., spec: _Optional[_Union[TranscriptMap.CustomSpec, _Mapping]] = ...) -> None: ...
    class Track(_message.Message):
        __slots__ = ("label", "variants", "genomic_regions", "protein_regions")
        LABEL_FIELD_NUMBER: _ClassVar[int]
        VARIANTS_FIELD_NUMBER: _ClassVar[int]
        GENOMIC_REGIONS_FIELD_NUMBER: _ClassVar[int]
        PROTEIN_REGIONS_FIELD_NUMBER: _ClassVar[int]
        label: str
        variants: TranscriptMap.Variants
        genomic_regions: TranscriptMap.GenomicRegions
        protein_regions: TranscriptMap.ProteinRegions
        def __init__(self, label: _Optional[str] = ..., variants: _Optional[_Union[TranscriptMap.Variants, _Mapping]] = ..., genomic_regions: _Optional[_Union[TranscriptMap.GenomicRegions, _Mapping]] = ..., protein_regions: _Optional[_Union[TranscriptMap.ProteinRegions, _Mapping]] = ...) -> None: ...
    TRANSCRIPT_FIELD_NUMBER: _ClassVar[int]
    TRACKS_FIELD_NUMBER: _ClassVar[int]
    PROVENANCE_FIELD_NUMBER: _ClassVar[int]
    transcript: TranscriptMap.Transcript
    tracks: _containers.RepeatedCompositeFieldContainer[TranscriptMap.Track]
    provenance: _containers.RepeatedCompositeFieldContainer[_evidence_pb2.Provenance]
    def __init__(self, transcript: _Optional[_Union[TranscriptMap.Transcript, _Mapping]] = ..., tracks: _Optional[_Iterable[_Union[TranscriptMap.Track, _Mapping]]] = ..., provenance: _Optional[_Iterable[_Union[_evidence_pb2.Provenance, _Mapping]]] = ...) -> None: ...
