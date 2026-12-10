"""A message's undeclared contents and its strings are found wherever they sit in it."""

from __future__ import annotations

from google.protobuf import field_mask_pb2, struct_pb2

from themis.svcv4.models import svcv4_pb2
from themis.widgets.models import svcv4_classification_pb2
from themis.workbench.models import workbench_pb2
from tools.run_review import protos

# Field 1000 with a varint payload: what a newer writer's field reads as to these stubs.
_UNKNOWN_FIELD = bytes([0xC0, 0x3E, 0x01])


def test_a_message_its_schema_names_whole_has_nothing_undeclared() -> None:
    record = svcv4_classification_pb2.Svcv4Classification(classification=svcv4_pb2.CLASSIFICATION_VUS)
    assert protos.undeclared(record) == []


def test_an_unknown_field_inside_a_map_value_is_found() -> None:
    struct = struct_pb2.Struct()
    struct.fields['k'].struct_value.MergeFromString(_UNKNOWN_FIELD)
    [found] = protos.undeclared(struct)
    assert 'google.protobuf.Struct field number(s) [1000]' in found


def test_an_enum_number_inside_a_repeated_message_is_found() -> None:
    record = svcv4_classification_pb2.Svcv4Classification(codes=[svcv4_classification_pb2.Svcv4Classification.Code()])
    record.codes[0].status = 42  # pyright: ignore[reportAttributeAccessIssue]
    [found] = protos.undeclared(record)
    assert 'Code.status enum number(s) [42]' in found


def test_a_declared_field_in_another_wire_type_is_found_at_any_depth_and_a_newer_writer_s_field_is_not() -> None:
    record = svcv4_classification_pb2.Svcv4Classification(codes=[svcv4_classification_pb2.Svcv4Classification.Code()])
    record.MergeFromString(_UNKNOWN_FIELD)
    assert protos.miswritten(record) == []
    code = svcv4_classification_pb2.Svcv4Classification.Code.DESCRIPTOR.fields_by_name['code']
    # The field `code`, a string, written as a varint.
    record.codes[0].MergeFromString(bytes([code.number << 3, 0x01]))
    [found] = protos.miswritten(record)
    assert f'Code field number(s) [{code.number}]' in found


def test_a_string_inside_a_nested_message_is_listed_with_the_path_to_it() -> None:
    stated = workbench_pb2.AnalysisInputs(
        case_analysis=workbench_pb2.CaseAnalysisInputs(family_id='f-7', kickoff_body='Rank three.')
    )
    assert protos.strings(stated) == [
        ('case_analysis.family_id', 'f-7'),
        ('case_analysis.kickoff_body', 'Rank three.'),
    ]


def test_each_string_of_a_repeated_field_is_listed_with_its_index() -> None:
    mask = field_mask_pb2.FieldMask(paths=['inputs', 'data_scope'])
    assert protos.strings(mask) == [('paths[0]', 'inputs'), ('paths[1]', 'data_scope')]


def test_a_map_s_string_key_and_the_strings_its_value_holds_are_listed() -> None:
    struct = struct_pb2.Struct()
    struct.fields['note'].list_value.values.add(string_value='tall')
    struct.fields['note'].list_value.values.add(number_value=7)
    assert protos.strings(struct) == [
        ("fields key 'note'", 'note'),
        ("fields['note'].list_value.values[0].string_value", 'tall'),
    ]
