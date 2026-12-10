"""A payload with its lists as long as its contract allows, for checking that its rules can be evaluated there.

A rule that ranges over a list costs more the longer the list is, and a validator that gives a rule a budget stops one
that costs too much. `at_list_limits` makes the longest payload a contract admits out of a short one.
"""

from __future__ import annotations

import string
import types
from collections.abc import Callable, Collection, Mapping

from google.protobuf import descriptor, message

from buf.validate import validate_pb2
from themis.widgets import ownership

# A value keeps its shape: each letter or digit is replaced within its own alphabet, anything else stays.
_ALPHABETS = (string.ascii_uppercase, string.ascii_lowercase, string.digits)

# What makes a copy of a list's first element differ from the first and from the other copies: it is given the copy
# and the copy's number, from 1, and changes the copy in place.
SetApart = Callable[[message.Message, int], None]

_NO_LIST: Mapping[str, SetApart] = types.MappingProxyType({})


def at_list_limits[Payload: message.Message](
    payload: Payload, *, set_apart: Mapping[str, SetApart] = _NO_LIST, as_written: Collection[str] = ()
) -> Payload:
    """A copy of `payload` in which every list holding an element is as long as its `max_items` allows.

    Each list's first element is repeated, the lists beneath it filled the same way. A list `payload` leaves empty,
    and one the contract states no `max_items` for, stays as it is.

    The copies differ where the contract's declarations hold a list to distinct elements. Where the contract marks an
    `element_key` on the element, each copy gets a key of its own, and in a list with `repeated.unique` each copy is a
    value of its own, both in the shape of the first element's.

    Args:
        payload: The payload to lengthen.
        set_apart: For a list that a rule in CEL holds to distinct elements, which no declaration states: the list
            field's full name, with what makes each copy differ as the rule asks.
        as_written: The full name of each list field of messages that keeps the length `payload` gives it, with the
            lists beneath its elements still filled. It is for a list that no copy of its first element lengthens
            into a valid one, and for a list at whose limit a rule cannot be evaluated; the caller says which.

    Raises:
        NotImplementedError: If `payload` fills a map or a list of distinct enum members, which this does not
            lengthen.
        ValueError: If a list of distinct keys or values needs more of them than the shape of its first one has.
    """
    filled = type(payload)()
    filled.CopyFrom(payload)
    _fill(filled, set_apart, as_written)
    return filled


def _fill(msg: message.Message, set_apart: Mapping[str, SetApart], as_written: Collection[str]) -> None:
    for field, value in msg.ListFields():
        if not field.is_repeated:
            if field.message_type is not None:
                _fill(value, set_apart, as_written)
            continue
        if field.message_type is not None and field.message_type.GetOptions().map_entry:
            raise NotImplementedError(f'{field.full_name} is a map')
        # grpcio-tools types the extension as a bare FieldDescriptor, not the handle Extensions[] expects.
        rules = field.GetOptions().Extensions[validate_pb2.field].repeated  # pyright: ignore[reportArgumentType]
        if field.message_type is None:
            if rules.unique and field.enum_type is not None:
                raise NotImplementedError(f'{field.full_name} is a list of distinct enum members')
            taken = set(value)
            latest = value[0]
            while len(value) < rules.max_items:
                if rules.unique:
                    latest = _next_free(latest, taken)
                value.append(latest)
            continue
        for element in value:
            _fill(element, set_apart, as_written)
        if field.full_name in as_written:
            continue
        key = _key_of(field)
        taken = set() if key is None else {getattr(element, key.name) for element in value}
        latest = None if key is None else getattr(value[0], key.name)
        differ = set_apart.get(field.full_name)
        for number in range(1, rules.max_items - len(value) + 1):
            value.append(value[0])
            if key is not None:
                latest = _next_free(latest, taken)
                setattr(value[-1], key.name, latest)
            if differ is not None:
                differ(value[-1], number)


def _key_of(field: descriptor.FieldDescriptor) -> descriptor.FieldDescriptor | None:
    """The field the elements of the list `field` are matched by, None where its elements mark none."""
    if field.message_type is None:
        return None
    keys = [each for each in field.message_type.fields if ownership.is_element_key(each)]
    return keys[0] if keys else None


def _next_free(value: object, taken: set[object]) -> str | int:
    """The first value after `value`, among those of its shape, that `taken` does not hold, which then holds it."""
    following = _after(value)
    while following in taken:
        following = _after(following)
    taken.add(following)
    return following


def _after(value: object) -> str | int:
    """The value after `value` among those of its shape, counting up from its last letter or digit.

    Raises:
        ValueError: If `value` is the last of its shape, or of a type that has no next value.
    """
    if isinstance(value, int) and not isinstance(value, bool):
        return value + 1
    if not isinstance(value, str):
        raise ValueError(f'no value follows {value!r}')
    characters = list(value)
    for index in reversed(range(len(characters))):
        alphabet = next((each for each in _ALPHABETS if characters[index] in each), None)
        if alphabet is None:
            continue
        place = alphabet.index(characters[index]) + 1
        characters[index] = alphabet[place % len(alphabet)]
        if place < len(alphabet):
            return ''.join(characters)
    raise ValueError(f'no value of the shape of {value!r} is left')
