from google.protobuf import struct_pb2 as _struct_pb2
from themis.evidence.models import evidence_pb2 as _evidence_pb2
from themis.rpc import sandbox_options_pb2 as _sandbox_options_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf.internal import enum_type_wrapper as _enum_type_wrapper
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class GateLevel(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    GATE_LEVEL_UNSPECIFIED: _ClassVar[GateLevel]
    GATE_LEVEL_DEFINITIVE: _ClassVar[GateLevel]
    GATE_LEVEL_STRONG: _ClassVar[GateLevel]
    GATE_LEVEL_MODERATE: _ClassVar[GateLevel]
    GATE_LEVEL_LIMITED: _ClassVar[GateLevel]
    GATE_LEVEL_LESS_THAN_LIMITED: _ClassVar[GateLevel]
    GATE_LEVEL_DISPUTED_OR_REFUTED: _ClassVar[GateLevel]

class GeneCoverage(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    GENE_COVERAGE_UNSPECIFIED: _ClassVar[GeneCoverage]
    GENE_COVERAGE_CURATED: _ClassVar[GeneCoverage]
    GENE_COVERAGE_NO_VALIDITY_ASSERTION: _ClassVar[GeneCoverage]
    GENE_COVERAGE_ABSENT: _ClassVar[GeneCoverage]
GATE_LEVEL_UNSPECIFIED: GateLevel
GATE_LEVEL_DEFINITIVE: GateLevel
GATE_LEVEL_STRONG: GateLevel
GATE_LEVEL_MODERATE: GateLevel
GATE_LEVEL_LIMITED: GateLevel
GATE_LEVEL_LESS_THAN_LIMITED: GateLevel
GATE_LEVEL_DISPUTED_OR_REFUTED: GateLevel
GENE_COVERAGE_UNSPECIFIED: GeneCoverage
GENE_COVERAGE_CURATED: GeneCoverage
GENE_COVERAGE_NO_VALIDITY_ASSERTION: GeneCoverage
GENE_COVERAGE_ABSENT: GeneCoverage

class DescribeGeneRequest(_message.Message):
    __slots__ = ("hgnc_id",)
    HGNC_ID_FIELD_NUMBER: _ClassVar[int]
    hgnc_id: str
    def __init__(self, hgnc_id: _Optional[str] = ...) -> None: ...

class DescribeGeneResponse(_message.Message):
    __slots__ = ("entities", "gene_scoped", "coverage", "gene_symbol", "previous_symbols", "hgnc", "raw", "provenance")
    ENTITIES_FIELD_NUMBER: _ClassVar[int]
    GENE_SCOPED_FIELD_NUMBER: _ClassVar[int]
    COVERAGE_FIELD_NUMBER: _ClassVar[int]
    GENE_SYMBOL_FIELD_NUMBER: _ClassVar[int]
    PREVIOUS_SYMBOLS_FIELD_NUMBER: _ClassVar[int]
    HGNC_FIELD_NUMBER: _ClassVar[int]
    RAW_FIELD_NUMBER: _ClassVar[int]
    PROVENANCE_FIELD_NUMBER: _ClassVar[int]
    entities: _containers.RepeatedCompositeFieldContainer[CuratedEntity]
    gene_scoped: GeneScopedSignals
    coverage: GeneCoverage
    gene_symbol: str
    previous_symbols: _containers.RepeatedScalarFieldContainer[str]
    hgnc: HgncGene
    raw: _struct_pb2.Struct
    provenance: _containers.RepeatedCompositeFieldContainer[_evidence_pb2.Provenance]
    def __init__(self, entities: _Optional[_Iterable[_Union[CuratedEntity, _Mapping]]] = ..., gene_scoped: _Optional[_Union[GeneScopedSignals, _Mapping]] = ..., coverage: _Optional[_Union[GeneCoverage, str]] = ..., gene_symbol: _Optional[str] = ..., previous_symbols: _Optional[_Iterable[str]] = ..., hgnc: _Optional[_Union[HgncGene, _Mapping]] = ..., raw: _Optional[_Union[_struct_pb2.Struct, _Mapping]] = ..., provenance: _Optional[_Iterable[_Union[_evidence_pb2.Provenance, _Mapping]]] = ...) -> None: ...

class HgncGene(_message.Message):
    __slots__ = ("name", "alias_symbols", "ensembl_gene_id", "uniprot_ids", "previous_symbols")
    NAME_FIELD_NUMBER: _ClassVar[int]
    ALIAS_SYMBOLS_FIELD_NUMBER: _ClassVar[int]
    ENSEMBL_GENE_ID_FIELD_NUMBER: _ClassVar[int]
    UNIPROT_IDS_FIELD_NUMBER: _ClassVar[int]
    PREVIOUS_SYMBOLS_FIELD_NUMBER: _ClassVar[int]
    name: str
    alias_symbols: _containers.RepeatedScalarFieldContainer[str]
    ensembl_gene_id: str
    uniprot_ids: _containers.RepeatedScalarFieldContainer[str]
    previous_symbols: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, name: _Optional[str] = ..., alias_symbols: _Optional[_Iterable[str]] = ..., ensembl_gene_id: _Optional[str] = ..., uniprot_ids: _Optional[_Iterable[str]] = ..., previous_symbols: _Optional[_Iterable[str]] = ...) -> None: ...

class CuratedEntity(_message.Message):
    __slots__ = ("source", "disease_label", "mondo_id", "inheritance_term", "mechanism_statements", "assertions")
    SOURCE_FIELD_NUMBER: _ClassVar[int]
    DISEASE_LABEL_FIELD_NUMBER: _ClassVar[int]
    MONDO_ID_FIELD_NUMBER: _ClassVar[int]
    INHERITANCE_TERM_FIELD_NUMBER: _ClassVar[int]
    MECHANISM_STATEMENTS_FIELD_NUMBER: _ClassVar[int]
    ASSERTIONS_FIELD_NUMBER: _ClassVar[int]
    source: str
    disease_label: str
    mondo_id: str
    inheritance_term: str
    mechanism_statements: _containers.RepeatedCompositeFieldContainer[MechanismStatement]
    assertions: _containers.RepeatedCompositeFieldContainer[ValidityAssertion]
    def __init__(self, source: _Optional[str] = ..., disease_label: _Optional[str] = ..., mondo_id: _Optional[str] = ..., inheritance_term: _Optional[str] = ..., mechanism_statements: _Optional[_Iterable[_Union[MechanismStatement, _Mapping]]] = ..., assertions: _Optional[_Iterable[_Union[ValidityAssertion, _Mapping]]] = ...) -> None: ...

class ValidityAssertion(_message.Message):
    __slots__ = ("submitter", "validity_classification", "assertion_date", "mechanism_note")
    SUBMITTER_FIELD_NUMBER: _ClassVar[int]
    VALIDITY_CLASSIFICATION_FIELD_NUMBER: _ClassVar[int]
    ASSERTION_DATE_FIELD_NUMBER: _ClassVar[int]
    MECHANISM_NOTE_FIELD_NUMBER: _ClassVar[int]
    submitter: str
    validity_classification: str
    assertion_date: str
    mechanism_note: str
    def __init__(self, submitter: _Optional[str] = ..., validity_classification: _Optional[str] = ..., assertion_date: _Optional[str] = ..., mechanism_note: _Optional[str] = ...) -> None: ...

class GeneScopedSignals(_message.Message):
    __slots__ = ("haploinsufficiency_score", "sources_holding_the_gene")
    HAPLOINSUFFICIENCY_SCORE_FIELD_NUMBER: _ClassVar[int]
    SOURCES_HOLDING_THE_GENE_FIELD_NUMBER: _ClassVar[int]
    haploinsufficiency_score: int
    sources_holding_the_gene: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, haploinsufficiency_score: _Optional[int] = ..., sources_holding_the_gene: _Optional[_Iterable[str]] = ...) -> None: ...

class MechanismStatement(_message.Message):
    __slots__ = ("source", "context", "text")
    SOURCE_FIELD_NUMBER: _ClassVar[int]
    CONTEXT_FIELD_NUMBER: _ClassVar[int]
    TEXT_FIELD_NUMBER: _ClassVar[int]
    source: str
    context: str
    text: str
    def __init__(self, source: _Optional[str] = ..., context: _Optional[str] = ..., text: _Optional[str] = ...) -> None: ...
