from buf.validate import validate_pb2 as _validate_pb2
from themis.rpc import sandbox_options_pb2 as _sandbox_options_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class ScoreVariantRequest(_message.Message):
    __slots__ = ("chromosome", "position", "reference_allele", "alternate_allele", "strands")
    CHROMOSOME_FIELD_NUMBER: _ClassVar[int]
    POSITION_FIELD_NUMBER: _ClassVar[int]
    REFERENCE_ALLELE_FIELD_NUMBER: _ClassVar[int]
    ALTERNATE_ALLELE_FIELD_NUMBER: _ClassVar[int]
    STRANDS_FIELD_NUMBER: _ClassVar[int]
    chromosome: str
    position: int
    reference_allele: str
    alternate_allele: str
    strands: _containers.RepeatedScalarFieldContainer[int]
    def __init__(self, chromosome: _Optional[str] = ..., position: _Optional[int] = ..., reference_allele: _Optional[str] = ..., alternate_allele: _Optional[str] = ..., strands: _Optional[_Iterable[int]] = ...) -> None: ...

class Site(_message.Message):
    __slots__ = ("delta_score", "distance", "reference_score", "alternate_score")
    DELTA_SCORE_FIELD_NUMBER: _ClassVar[int]
    DISTANCE_FIELD_NUMBER: _ClassVar[int]
    REFERENCE_SCORE_FIELD_NUMBER: _ClassVar[int]
    ALTERNATE_SCORE_FIELD_NUMBER: _ClassVar[int]
    delta_score: float
    distance: int
    reference_score: float
    alternate_score: float
    def __init__(self, delta_score: _Optional[float] = ..., distance: _Optional[int] = ..., reference_score: _Optional[float] = ..., alternate_score: _Optional[float] = ...) -> None: ...

class StrandScores(_message.Message):
    __slots__ = ("strand", "donor_gain", "donor_loss", "acceptor_gain", "acceptor_loss")
    STRAND_FIELD_NUMBER: _ClassVar[int]
    DONOR_GAIN_FIELD_NUMBER: _ClassVar[int]
    DONOR_LOSS_FIELD_NUMBER: _ClassVar[int]
    ACCEPTOR_GAIN_FIELD_NUMBER: _ClassVar[int]
    ACCEPTOR_LOSS_FIELD_NUMBER: _ClassVar[int]
    strand: int
    donor_gain: _containers.RepeatedCompositeFieldContainer[Site]
    donor_loss: _containers.RepeatedCompositeFieldContainer[Site]
    acceptor_gain: _containers.RepeatedCompositeFieldContainer[Site]
    acceptor_loss: _containers.RepeatedCompositeFieldContainer[Site]
    def __init__(self, strand: _Optional[int] = ..., donor_gain: _Optional[_Iterable[_Union[Site, _Mapping]]] = ..., donor_loss: _Optional[_Iterable[_Union[Site, _Mapping]]] = ..., acceptor_gain: _Optional[_Iterable[_Union[Site, _Mapping]]] = ..., acceptor_loss: _Optional[_Iterable[_Union[Site, _Mapping]]] = ...) -> None: ...

class ScoreVariantResponse(_message.Message):
    __slots__ = ("strands", "model_version", "checkpoint_sha256", "reference_fasta_uri")
    STRANDS_FIELD_NUMBER: _ClassVar[int]
    MODEL_VERSION_FIELD_NUMBER: _ClassVar[int]
    CHECKPOINT_SHA256_FIELD_NUMBER: _ClassVar[int]
    REFERENCE_FASTA_URI_FIELD_NUMBER: _ClassVar[int]
    strands: _containers.RepeatedCompositeFieldContainer[StrandScores]
    model_version: str
    checkpoint_sha256: _containers.RepeatedScalarFieldContainer[str]
    reference_fasta_uri: str
    def __init__(self, strands: _Optional[_Iterable[_Union[StrandScores, _Mapping]]] = ..., model_version: _Optional[str] = ..., checkpoint_sha256: _Optional[_Iterable[str]] = ..., reference_fasta_uri: _Optional[str] = ...) -> None: ...
