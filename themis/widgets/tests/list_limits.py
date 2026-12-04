"""A payload with its lists as long as its contract allows, for checking that its rules can be evaluated there.

A rule that ranges over a list costs more the longer the list is, and a validator that gives a rule a budget stops one
that costs too much. `at_list_limits` makes the longest payload a contract admits out of a short one.
"""

from __future__ import annotations

import string

from google.protobuf import descriptor, message

from buf.validate import validate_pb2
from themis.widgets import ownership

# A key keeps its shape: each letter or digit is replaced within its own alphabet, anything else stays.
_ALPHABETS = (string.ascii_uppercase, string.ascii_lowercase, string.digits)


def at_list_limits[Payload: message.Message](payload: Payload) -> Payload:
    """A copy of `payload` in which every list holding an element is as long as its `max_items` allows.

    Each list's first element is repeated, the lists beneath it filled the same way. Where the contract marks an
    `element_key` on the element, each copy gets a key of its own, in the shape of the first element's. A list
    `payload` leaves empty, and one the contract states no `max_items` for, stays as it is.

    Raises:
        NotImplementedError: If `payload` fills a map, which this does not lengthen.
        ValueError: If a keyed list needs more keys than the shape of its first element's key has.
    """
    filled = type(payload)()
    filled.CopyFrom(payload)
    _fill(filled)
    return filled


def _fill(msg: message.Message) -> None:
    for field, value in msg.ListFields():
        if not field.is_repeated:
            if field.message_type is not None:
                _fill(value)
            continue
        if field.message_type is not None and field.message_type.GetOptions().map_entry:
            raise NotImplementedError(f'{field.full_name} is a map')
        if field.message_type is not None:
            for element in value:
                _fill(element)
        # grpcio-tools types the extension as a bare FieldDescriptor, not the handle Extensions[] expects.
        limit = field.GetOptions().Extensions[validate_pb2.field].repeated.max_items  # pyright: ignore[reportArgumentType]
        key = _key_of(field)
        taken = set() if key is None else {getattr(element, key.name) for element in value}
        latest = None if key is None else getattr(value[0], key.name)
        while len(value) < limit:
            value.append(value[0])
            if key is not None:
                latest = _after(latest)
                while latest in taken:
                    latest = _after(latest)
                taken.add(latest)
                setattr(value[-1], key.name, latest)


def _key_of(field: descriptor.FieldDescriptor) -> descriptor.FieldDescriptor | None:
    """The field the elements of the list `field` are matched by, None where its elements mark none."""
    if field.message_type is None:
        return None
    keys = [each for each in field.message_type.fields if ownership.is_element_key(each)]
    return keys[0] if keys else None


def _after(key: object) -> str | int:
    """The key after `key` among those of its shape, counting up from its last letter or digit.

    Raises:
        ValueError: If `key` is the last of its shape, or of a type that has no next key.
    """
    if isinstance(key, int) and not isinstance(key, bool):
        return key + 1
    if not isinstance(key, str):
        raise ValueError(f'no key follows {key!r}')
    characters = list(key)
    for index in reversed(range(len(characters))):
        alphabet = next((each for each in _ALPHABETS if characters[index] in each), None)
        if alphabet is None:
            continue
        place = alphabet.index(characters[index]) + 1
        characters[index] = alphabet[place % len(alphabet)]
        if place < len(alphabet):
            return ''.join(characters)
    raise ValueError(f'no key of the shape of {key!r} is left')
