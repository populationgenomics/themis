"""Declared types for tables written from JSON records.

A type here says what a JSON value has to look like and which DuckDB type holds it. DuckDB's JSON
reader casts a number into a text column and skips a key no column was declared for, so ``check``
and ``check_fields`` compare each record with its declaration in Python first and raise on the
first difference, with the path of the field.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterable, Mapping


@dataclasses.dataclass(frozen=True)
class Scalar:
    """A JSON string, integer or boolean.

    Attributes:
        sql: The DuckDB type of a column holding the value.
        python: The type ``json`` decodes the value to.
    """

    sql: str
    python: type[str | int | bool]


TEXT = Scalar('VARCHAR', str)
INTEGER = Scalar('BIGINT', int)
BOOLEAN = Scalar('BOOLEAN', bool)


@dataclasses.dataclass(frozen=True)
class ListOf:
    """A JSON array whose elements all have the type ``element``; no element is null."""

    element: Type


@dataclasses.dataclass(frozen=True)
class MapOf:
    """A JSON object whose keys are data, such as release numbers; no value is null."""

    value: Type


@dataclasses.dataclass(frozen=True)
class Field:
    """One named value of a record or struct.

    Attributes:
        name: The JSON key, which is also the column or struct field name.
        type: The declared type of a value that is not null.
        nullable: Whether the value may be JSON null. The key has to be present either way.
    """

    name: str
    type: Type
    nullable: bool = False


@dataclasses.dataclass(frozen=True)
class Struct:
    """A JSON object that has exactly the keys of ``fields``."""

    fields: tuple[Field, ...]


type Type = Scalar | ListOf | MapOf | Struct


class DeclarationError(ValueError):
    """A record differs from its declaration.

    Attributes:
        path: The field that differs, such as ``gene_data.alias[2]``.
        problem: How it differs.
    """

    def __init__(self, path: str, problem: str) -> None:
        super().__init__(f'field {path} {problem}')
        self.path = path
        self.problem = problem


def sql_type(declared: Type) -> str:
    """The DuckDB type of a column declared as ``declared``."""
    match declared:
        case Scalar():
            return declared.sql
        case ListOf():
            return f'{sql_type(declared.element)}[]'
        case MapOf():
            return f'MAP(VARCHAR, {sql_type(declared.value)})'
        case Struct():
            members = ', '.join(f'"{field.name}" {sql_type(field.type)}' for field in declared.fields)
            return f'STRUCT({members})'


def check_fields(record: Mapping[str, object], fields: Iterable[Field], path: str = '') -> None:
    """Check that ``record`` has exactly the keys of ``fields``, each with a value of its declared type.

    Args:
        record: A decoded JSON object.
        fields: The declared fields of the object.
        path: The path of the object inside its record; empty for the record itself.

    Raises:
        DeclarationError: If a key is not declared, a declared key is missing, a value that is not nullable
            is null, or a value has another type than declared.
    """
    by_name = {field.name: field for field in fields}
    undeclared = sorted(record.keys() - by_name.keys())
    if undeclared:
        raise DeclarationError(_member(path, undeclared[0]), 'is not declared')
    for name, field in by_name.items():
        where = _member(path, name)
        if name not in record:
            raise DeclarationError(where, 'is missing')
        value = record[name]
        if value is None:
            if not field.nullable:
                raise DeclarationError(where, f'is null where {sql_type(field.type)} is declared without null')
            continue
        check(value, field.type, where)


def check(value: object, declared: Type, path: str) -> None:
    """Check that ``value``, which sits at ``path`` in its record, has the type ``declared``.

    Raises:
        DeclarationError: If the value, or a value nested in it, has another type than declared.
    """
    match declared:
        case Scalar():
            # `bool` is a subclass of `int`, so `isinstance` would let a JSON boolean into a BIGINT column.
            if type(value) is not declared.python:
                raise DeclarationError(path, f'is {_json_type(value)} where {declared.sql} is declared')
        case ListOf():
            if not isinstance(value, list):
                raise DeclarationError(path, f'is {_json_type(value)} where {sql_type(declared)} is declared')
            for index, element in enumerate(value):
                check(element, declared.element, f'{path}[{index}]')
        case MapOf():
            if not isinstance(value, dict):
                raise DeclarationError(path, f'is {_json_type(value)} where {sql_type(declared)} is declared')
            for key, member in value.items():
                check(member, declared.value, f'{path}[{key!r}]')
        case Struct():
            if not isinstance(value, dict):
                raise DeclarationError(path, f'is {_json_type(value)} where a struct is declared')
            check_fields(value, declared.fields, path)


def _member(path: str, name: str) -> str:
    return f'{path}.{name}' if path else name


def _json_type(value: object) -> str:
    if value is None:
        return 'null'
    if isinstance(value, bool):
        return 'a boolean'
    if isinstance(value, int | float):
        return 'a number'
    if isinstance(value, str):
        return 'a string'
    if isinstance(value, list):
        return 'an array'
    return 'an object'
