"""What a protobuf message holds at any depth: what its schema does not name, and the strings of its string fields."""

from __future__ import annotations

from google.protobuf import descriptor, message, unknown_fields


def undeclared(msg: message.Message) -> list[str]:
    """Each place within `msg`, itself included, holding a field or an enum number its schema does not name.

    Either is what a newer writer leaves for these stubs, or what a field or member retired after the
    message was written leaves behind. Decoding keeps both, but `json_format` drops an unknown field
    silently, so a reader of the message's JSON would never learn of it.

    Returns:
        One description per message holding unknown field numbers, and per field holding enum numbers
        its enum does not name; empty where the schema names everything `msg` holds.
    """
    found: list[str] = []
    numbers = sorted({field.field_number for field in unknown_fields.UnknownFieldSet(msg)})
    if numbers:
        found.append(f'{msg.DESCRIPTOR.full_name} field number(s) {numbers}')
    for field, value in msg.ListFields():
        if field.message_type is not None and field.message_type.GetOptions().map_entry:
            held, items = field.message_type.fields_by_name['value'], list(value.values())
        else:
            held, items = field, list(value) if field.is_repeated else [value]
        if held.enum_type is not None:
            unnamed = sorted({item for item in items if item not in held.enum_type.values_by_number})
            if unnamed:
                found.append(f'{field.full_name} enum number(s) {unnamed}, which {held.enum_type.full_name} lacks')
        elif held.message_type is not None:
            for item in items:
                found += undeclared(item)
    return found


def miswritten(msg: message.Message) -> list[str]:
    """Each place within `msg`, itself included, that keeps a field its schema names among those it could not read.

    A parser keeps a field there, under the field's own number, when its bytes are in a wire type other than the
    field's. No writer of this schema wrote such a message, a newer one included, which tells it apart from what
    a newer writer leaves; `undeclared` lists both. That holds for a schema whose enums are open, as proto3's
    are: a closed enum's number that these stubs lack is kept the same way, by a writer that is only newer.

    Returns:
        One description per message keeping declared field numbers unread; empty where there is none.
    """
    found: list[str] = []
    declared = set(msg.DESCRIPTOR.fields_by_number)
    numbers = sorted({field.field_number for field in unknown_fields.UnknownFieldSet(msg)} & declared)
    if numbers:
        found.append(f'{msg.DESCRIPTOR.full_name} field number(s) {numbers}')
    for field, value in msg.ListFields():
        if field.message_type is None:
            continue
        if field.message_type.GetOptions().map_entry:
            held, items = field.message_type.fields_by_name['value'], list(value.values())
        else:
            held, items = field, list(value) if field.is_repeated else [value]
        if held.message_type is not None:
            for item in items:
                found += miswritten(item)
    return found


def strings(msg: message.Message) -> list[tuple[str, str]]:
    """Each string a string field within `msg` holds, with the path of the fields that lead to it from `msg`.

    The fields are read off the descriptor, so the list covers whatever string fields the schema declares. A
    path joins field names with dots. An element of a repeated field has its index after the field's name and
    a map's value its key, in brackets. A map's key that is a string is listed too, as `<field> key <key>`.

    Returns:
        A `(path, string)` pair per string; empty where `msg` holds none.
    """
    found: list[tuple[str, str]] = []
    for field, value in msg.ListFields():
        if field.message_type is not None and field.message_type.GetOptions().map_entry:
            entry = field.message_type.fields_by_name
            held = [(entry['key'], f'{field.name} key {key!r}', key) for key in value]
            held += [(entry['value'], f'{field.name}[{key!r}]', item) for key, item in value.items()]
        elif field.is_repeated:
            held = [(field, f'{field.name}[{index}]', item) for index, item in enumerate(value)]
        else:
            held = [(field, field.name, value)]
        for declared, path, item in held:
            if declared.type == descriptor.FieldDescriptor.TYPE_STRING:
                found.append((path, item))
            elif declared.message_type is not None:
                found += [(f'{path}.{below}', string) for below, string in strings(item)]
    return found
