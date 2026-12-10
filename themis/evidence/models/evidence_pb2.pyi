import datetime

from google.protobuf import timestamp_pb2 as _timestamp_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf.internal import enum_type_wrapper as _enum_type_wrapper
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class Consequence(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    CONSEQUENCE_UNSPECIFIED: _ClassVar[Consequence]
    CONSEQUENCE_MISSENSE: _ClassVar[Consequence]
    CONSEQUENCE_NONSENSE: _ClassVar[Consequence]
    CONSEQUENCE_FRAMESHIFT: _ClassVar[Consequence]
    CONSEQUENCE_CANONICAL_SPLICE: _ClassVar[Consequence]
    CONSEQUENCE_INTRONIC: _ClassVar[Consequence]
    CONSEQUENCE_SYNONYMOUS: _ClassVar[Consequence]
    CONSEQUENCE_INFRAME_INDEL: _ClassVar[Consequence]
    CONSEQUENCE_START_LOST: _ClassVar[Consequence]
    CONSEQUENCE_STOP_LOST: _ClassVar[Consequence]
    CONSEQUENCE_EXON_DELETION: _ClassVar[Consequence]
    CONSEQUENCE_EXON_DUPLICATION: _ClassVar[Consequence]
    CONSEQUENCE_NON_CODING: _ClassVar[Consequence]

class MolecularConsequence(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    MOLECULAR_CONSEQUENCE_UNSPECIFIED: _ClassVar[MolecularConsequence]
    MOLECULAR_CONSEQUENCE_TRANSCRIPT_ABLATION: _ClassVar[MolecularConsequence]
    MOLECULAR_CONSEQUENCE_SPLICE_ACCEPTOR_VARIANT: _ClassVar[MolecularConsequence]
    MOLECULAR_CONSEQUENCE_SPLICE_DONOR_VARIANT: _ClassVar[MolecularConsequence]
    MOLECULAR_CONSEQUENCE_STOP_GAINED: _ClassVar[MolecularConsequence]
    MOLECULAR_CONSEQUENCE_FRAMESHIFT_VARIANT: _ClassVar[MolecularConsequence]
    MOLECULAR_CONSEQUENCE_STOP_LOST: _ClassVar[MolecularConsequence]
    MOLECULAR_CONSEQUENCE_START_LOST: _ClassVar[MolecularConsequence]
    MOLECULAR_CONSEQUENCE_TRANSCRIPT_AMPLIFICATION: _ClassVar[MolecularConsequence]
    MOLECULAR_CONSEQUENCE_FEATURE_ELONGATION: _ClassVar[MolecularConsequence]
    MOLECULAR_CONSEQUENCE_FEATURE_TRUNCATION: _ClassVar[MolecularConsequence]
    MOLECULAR_CONSEQUENCE_INFRAME_INSERTION: _ClassVar[MolecularConsequence]
    MOLECULAR_CONSEQUENCE_INFRAME_DELETION: _ClassVar[MolecularConsequence]
    MOLECULAR_CONSEQUENCE_MISSENSE_VARIANT: _ClassVar[MolecularConsequence]
    MOLECULAR_CONSEQUENCE_PROTEIN_ALTERING_VARIANT: _ClassVar[MolecularConsequence]
    MOLECULAR_CONSEQUENCE_SPLICE_DONOR_5TH_BASE_VARIANT: _ClassVar[MolecularConsequence]
    MOLECULAR_CONSEQUENCE_SPLICE_REGION_VARIANT: _ClassVar[MolecularConsequence]
    MOLECULAR_CONSEQUENCE_SPLICE_DONOR_REGION_VARIANT: _ClassVar[MolecularConsequence]
    MOLECULAR_CONSEQUENCE_SPLICE_POLYPYRIMIDINE_TRACT_VARIANT: _ClassVar[MolecularConsequence]
    MOLECULAR_CONSEQUENCE_INCOMPLETE_TERMINAL_CODON_VARIANT: _ClassVar[MolecularConsequence]
    MOLECULAR_CONSEQUENCE_START_RETAINED_VARIANT: _ClassVar[MolecularConsequence]
    MOLECULAR_CONSEQUENCE_STOP_RETAINED_VARIANT: _ClassVar[MolecularConsequence]
    MOLECULAR_CONSEQUENCE_SYNONYMOUS_VARIANT: _ClassVar[MolecularConsequence]
    MOLECULAR_CONSEQUENCE_CODING_SEQUENCE_VARIANT: _ClassVar[MolecularConsequence]
    MOLECULAR_CONSEQUENCE_MATURE_MIRNA_VARIANT: _ClassVar[MolecularConsequence]
    MOLECULAR_CONSEQUENCE_FIVE_PRIME_UTR_VARIANT: _ClassVar[MolecularConsequence]
    MOLECULAR_CONSEQUENCE_THREE_PRIME_UTR_VARIANT: _ClassVar[MolecularConsequence]
    MOLECULAR_CONSEQUENCE_NON_CODING_TRANSCRIPT_EXON_VARIANT: _ClassVar[MolecularConsequence]
    MOLECULAR_CONSEQUENCE_INTRON_VARIANT: _ClassVar[MolecularConsequence]
    MOLECULAR_CONSEQUENCE_NMD_TRANSCRIPT_VARIANT: _ClassVar[MolecularConsequence]
    MOLECULAR_CONSEQUENCE_NON_CODING_TRANSCRIPT_VARIANT: _ClassVar[MolecularConsequence]
    MOLECULAR_CONSEQUENCE_CODING_TRANSCRIPT_VARIANT: _ClassVar[MolecularConsequence]
    MOLECULAR_CONSEQUENCE_UPSTREAM_GENE_VARIANT: _ClassVar[MolecularConsequence]
    MOLECULAR_CONSEQUENCE_DOWNSTREAM_GENE_VARIANT: _ClassVar[MolecularConsequence]
CONSEQUENCE_UNSPECIFIED: Consequence
CONSEQUENCE_MISSENSE: Consequence
CONSEQUENCE_NONSENSE: Consequence
CONSEQUENCE_FRAMESHIFT: Consequence
CONSEQUENCE_CANONICAL_SPLICE: Consequence
CONSEQUENCE_INTRONIC: Consequence
CONSEQUENCE_SYNONYMOUS: Consequence
CONSEQUENCE_INFRAME_INDEL: Consequence
CONSEQUENCE_START_LOST: Consequence
CONSEQUENCE_STOP_LOST: Consequence
CONSEQUENCE_EXON_DELETION: Consequence
CONSEQUENCE_EXON_DUPLICATION: Consequence
CONSEQUENCE_NON_CODING: Consequence
MOLECULAR_CONSEQUENCE_UNSPECIFIED: MolecularConsequence
MOLECULAR_CONSEQUENCE_TRANSCRIPT_ABLATION: MolecularConsequence
MOLECULAR_CONSEQUENCE_SPLICE_ACCEPTOR_VARIANT: MolecularConsequence
MOLECULAR_CONSEQUENCE_SPLICE_DONOR_VARIANT: MolecularConsequence
MOLECULAR_CONSEQUENCE_STOP_GAINED: MolecularConsequence
MOLECULAR_CONSEQUENCE_FRAMESHIFT_VARIANT: MolecularConsequence
MOLECULAR_CONSEQUENCE_STOP_LOST: MolecularConsequence
MOLECULAR_CONSEQUENCE_START_LOST: MolecularConsequence
MOLECULAR_CONSEQUENCE_TRANSCRIPT_AMPLIFICATION: MolecularConsequence
MOLECULAR_CONSEQUENCE_FEATURE_ELONGATION: MolecularConsequence
MOLECULAR_CONSEQUENCE_FEATURE_TRUNCATION: MolecularConsequence
MOLECULAR_CONSEQUENCE_INFRAME_INSERTION: MolecularConsequence
MOLECULAR_CONSEQUENCE_INFRAME_DELETION: MolecularConsequence
MOLECULAR_CONSEQUENCE_MISSENSE_VARIANT: MolecularConsequence
MOLECULAR_CONSEQUENCE_PROTEIN_ALTERING_VARIANT: MolecularConsequence
MOLECULAR_CONSEQUENCE_SPLICE_DONOR_5TH_BASE_VARIANT: MolecularConsequence
MOLECULAR_CONSEQUENCE_SPLICE_REGION_VARIANT: MolecularConsequence
MOLECULAR_CONSEQUENCE_SPLICE_DONOR_REGION_VARIANT: MolecularConsequence
MOLECULAR_CONSEQUENCE_SPLICE_POLYPYRIMIDINE_TRACT_VARIANT: MolecularConsequence
MOLECULAR_CONSEQUENCE_INCOMPLETE_TERMINAL_CODON_VARIANT: MolecularConsequence
MOLECULAR_CONSEQUENCE_START_RETAINED_VARIANT: MolecularConsequence
MOLECULAR_CONSEQUENCE_STOP_RETAINED_VARIANT: MolecularConsequence
MOLECULAR_CONSEQUENCE_SYNONYMOUS_VARIANT: MolecularConsequence
MOLECULAR_CONSEQUENCE_CODING_SEQUENCE_VARIANT: MolecularConsequence
MOLECULAR_CONSEQUENCE_MATURE_MIRNA_VARIANT: MolecularConsequence
MOLECULAR_CONSEQUENCE_FIVE_PRIME_UTR_VARIANT: MolecularConsequence
MOLECULAR_CONSEQUENCE_THREE_PRIME_UTR_VARIANT: MolecularConsequence
MOLECULAR_CONSEQUENCE_NON_CODING_TRANSCRIPT_EXON_VARIANT: MolecularConsequence
MOLECULAR_CONSEQUENCE_INTRON_VARIANT: MolecularConsequence
MOLECULAR_CONSEQUENCE_NMD_TRANSCRIPT_VARIANT: MolecularConsequence
MOLECULAR_CONSEQUENCE_NON_CODING_TRANSCRIPT_VARIANT: MolecularConsequence
MOLECULAR_CONSEQUENCE_CODING_TRANSCRIPT_VARIANT: MolecularConsequence
MOLECULAR_CONSEQUENCE_UPSTREAM_GENE_VARIANT: MolecularConsequence
MOLECULAR_CONSEQUENCE_DOWNSTREAM_GENE_VARIANT: MolecularConsequence

class Provenance(_message.Message):
    __slots__ = ("source", "dataset_versions", "query", "retrieved_at")
    SOURCE_FIELD_NUMBER: _ClassVar[int]
    DATASET_VERSIONS_FIELD_NUMBER: _ClassVar[int]
    QUERY_FIELD_NUMBER: _ClassVar[int]
    RETRIEVED_AT_FIELD_NUMBER: _ClassVar[int]
    source: str
    dataset_versions: _containers.RepeatedScalarFieldContainer[str]
    query: str
    retrieved_at: _timestamp_pb2.Timestamp
    def __init__(self, source: _Optional[str] = ..., dataset_versions: _Optional[_Iterable[str]] = ..., query: _Optional[str] = ..., retrieved_at: _Optional[_Union[datetime.datetime, _timestamp_pb2.Timestamp, _Mapping]] = ...) -> None: ...

class ResidueSpan(_message.Message):
    __slots__ = ("start", "end")
    START_FIELD_NUMBER: _ClassVar[int]
    END_FIELD_NUMBER: _ClassVar[int]
    start: int
    end: int
    def __init__(self, start: _Optional[int] = ..., end: _Optional[int] = ...) -> None: ...

class GenomicSpan(_message.Message):
    __slots__ = ("start", "end")
    START_FIELD_NUMBER: _ClassVar[int]
    END_FIELD_NUMBER: _ClassVar[int]
    start: int
    end: int
    def __init__(self, start: _Optional[int] = ..., end: _Optional[int] = ...) -> None: ...
