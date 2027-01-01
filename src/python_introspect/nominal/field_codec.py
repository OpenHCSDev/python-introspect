"""Strict JSON boundary conversion derived from dataclass store_files."""

from __future__ import annotations

import argparse
import hashlib
import importlib
import inspect
import json
import math
import operator
import os
import re
import sys
from types import ModuleType
import types
from abc import ABC, abstractmethod
from base64 import b64decode, b64encode
from collections.abc import (
    Callable,
    Collection,
    Hashable,
    Iterable,
    Iterator,
    Mapping,
    MutableMapping,
)
from contextvars import ContextVar
from copy import copy, deepcopy
from dataclasses import MISSING, Field, dataclass, field, fields, is_dataclass, replace
from datetime import datetime
from enum import Enum, EnumMeta, IntFlag
from functools import cache, cached_property, partial, reduce
from pathlib import Path
from typing_extensions import TypeVar as _ExtTypeVar
from typing import (
    TYPE_CHECKING,
    Annotated,
    ClassVar,
    ForwardRef,
    Generic,
    Literal,
    Protocol,
    TypeAlias,
    TypeGuard,
    TypeVar,
    Union,
    get_args,
    get_origin,
    overload,
    runtime_checkable,
)
from urllib.parse import quote
from uuid import uuid4
from weakref import WeakKeyDictionary, WeakSet

from annotated_types import BaseMetadata, Ge, Gt, Interval, Le, Len, Lt, MaxLen, MinLen
from metaclass_registry.declared_family import (
    DeclaredFamily,
    FamilyMember,
    FamilyMeta,
    UntaggedRecords,
)
from metaclass_registry.mro_dispatch import MroDispatch, ProjectedMroMeta, handles
from typing_extensions import Format as _AnnotationFormat
from typing_extensions import (
    Never,
    Self,
    TypeForm,
    TypeIs,
    get_original_bases,
    get_type_hints,
)
from typing_extensions import get_annotations as _get_annotations

from python_introspect.annotation_types import (
    unwrap_type_alias,
)
from python_introspect.choices import AnnotationChoices, declared_annotation_choices
from python_introspect.jsonable import MemberFamily
from python_introspect.field_label import declared_field_label
from python_introspect.nominal.json_schema import (
    JsonSchemaValue,
    JsonScalar,
    JsonScalarValue,
    JsonSchemaOwner,
    JsonString,
    JsonValue,
)
from python_introspect.nominal.registration_inheritance import RegistrationInheritance
from python_introspect.nominal.sealed import Sealed
from python_introspect.validation import (
    AnnotationValidationError,
    _validate_constraint,
    validate_annotated_dataclass,
)

if TYPE_CHECKING:
    from pydantic import BaseModel as _PydanticBaseModel
    from pydantic import GetCoreSchemaHandler
    from pydantic._internal._schema_generation_shared import GenerateJsonSchemaHandler
    from pydantic.json_schema import CoreRef, DefsRef
    from pydantic_core import CoreSchema
else:
    CoreRef = str


class DataclassInstance(Protocol):
    """Any dataclass instance: the field table ``dataclasses`` stamps on every one."""

    __dataclass_fields__: ClassVar[dict[str, Field[object]]]


T = TypeVar("T")
_DescT = TypeVar("_DescT", bound="ValueDescription")
V = TypeVar("V")
_DirT_co = TypeVar("_DirT_co", covariant=True)
_RepT = TypeVar("_RepT")
_WireT = _ExtTypeVar("_WireT", default=JsonValue)
_ValT_co = TypeVar("_ValT_co", covariant=True)
D = TypeVar("D")
K = TypeVar("K")
E = TypeVar("E")
M = TypeVar("M")
C = TypeVar("C")
Target = TypeVar("Target")
EditorT = TypeVar("EditorT")
_DecoderFnT = TypeVar("_DecoderFnT", bound=Callable[..., object])
_SuppressedT = TypeVar("_SuppressedT", bound=bool)
_StrT = TypeVar("_StrT", bound=str)
_NominalTextT = TypeVar("_NominalTextT", bound="NominalText", covariant=True)
_NumberT = TypeVar("_NumberT", int, float)
_FamilyT = TypeVar("_FamilyT", bound=DeclaredFamily)
_IterT = TypeVar("_IterT", bound=Iterable[object])


_UNDECLARED = object()
_UNBOXED_SCALAR_CLASSES: frozenset[type[object]] = frozenset({type(None), str, bool, int})


class _ClassForwardRef(MroDispatch):
    @classmethod
    def prepare(cls, value: object) -> object:
        return cls.handler_for(value.__class__)(value)

    @handles(str)
    @staticmethod
    def from_str(value: str) -> object:
        if sys.version_info < (3, 14):
            return ForwardRef(value, is_argument=False, is_class=True)
        return value

    @handles(ForwardRef)
    @staticmethod
    def from_forward_ref(value: ForwardRef) -> object:
        if sys.version_info < (3, 14):
            return ForwardRef(value.__forward_arg__, is_argument=False, is_class=True)
        return value

    @handles(object)
    @staticmethod
    def other(value: object) -> object:
        return value


def _build_nominal_lookup(
    target: TypeForm[T],
    *accepted: type,
) -> Callable[[object], TypeIs[T]]:
    del target

    class _Lookup(MroDispatch):
        @handles(*accepted)
        @staticmethod
        def matches() -> bool:
            return True

        @handles(object)
        @staticmethod
        def mismatch() -> bool:
            return False

    def _matches(value: object) -> TypeIs[T]:
        return bool(_Lookup.handler_for(type(value))())

    return _matches


def _nominal_candidates(
    predicate: Callable[[object], TypeIs[T]],
    value: object,
) -> tuple[T, ...]:
    return (value,) if predicate(value) else ()


def _nominal_require(
    predicate: Callable[[object], TypeIs[T]],
    value: object,
    error: Callable[[object], Exception],
) -> T:
    if predicate(value):
        return value
    raise error(value)


_is_type = _build_nominal_lookup(type, type)
_is_family_class = _build_nominal_lookup(type[DeclaredFamily], FamilyMeta)
_is_dict = _build_nominal_lookup(dict[str, object], dict)
_is_list = _build_nominal_lookup(list[object], list)
_is_str = _build_nominal_lookup(str, str)
_is_bytes = _build_nominal_lookup(bytes, bytes)
_is_tuple = _build_nominal_lookup(tuple[object, ...], tuple)
_is_mapping = _build_nominal_lookup(Mapping[object, object], dict, types.MappingProxyType, Mapping)
_is_iterable = _build_nominal_lookup(
    Iterable[object],
    list,
    tuple,
    set,
    frozenset,
    dict,
    types.MappingProxyType,
    types.GeneratorType,
    range,
    Iterable,
)
_is_enum_class = _build_nominal_lookup(type[Enum], EnumMeta)


def _is_subclass_candidate(candidate: object, parent: type | tuple[type, ...]) -> bool:
    return any(issubclass(found, parent) for found in _nominal_candidates(_is_type, candidate))


def _require_record_object(
    data: object,
    message: str = "Expected a record object.",
) -> dict[str, object]:
    return _nominal_require(_is_dict, data, lambda _raw: MalformedRecord(message))


def _require_wire_text(value: object, message: str) -> str:
    return _nominal_require(_is_str, value, lambda _raw: MalformedRecord(message))


class _RealWireShape(MroDispatch):
    @classmethod
    def matches(cls, value: object) -> TypeIs[int | float]:
        return bool(cls.handler_for(value.__class__)(value))

    @handles(bool)
    @staticmethod
    def from_bool(value: bool) -> bool:
        del value
        return False

    @handles(int)
    @staticmethod
    def from_int(value: int) -> bool:
        return value.__class__ is int

    @handles(float)
    @staticmethod
    def from_float(value: float) -> bool:
        return value.__class__ is float

    @handles(object)
    @staticmethod
    def other(value: object) -> bool:
        del value
        return False


class _Utf8Ingress(MroDispatch):
    @classmethod
    def to_text(cls, value: object) -> str:
        return cls.handler_for(value.__class__)(value)

    @handles(str)
    @staticmethod
    def from_str(value: str) -> str:
        return value

    @handles(bytes)
    @staticmethod
    def from_bytes(value: bytes) -> str:
        return value.decode("utf-8")

    @handles(bytearray)
    @staticmethod
    def from_bytearray(value: bytearray) -> str:
        return bytes(value).decode("utf-8")

    @handles(object)
    @staticmethod
    def other(value: object) -> str:
        raise MalformedRecord(f"Expected JSON text, received {value.__class__.__name__}")


def _is_unboxed_json_scalar(value: object) -> TypeIs[JsonScalarValue]:
    return value.__class__ in _UNBOXED_SCALAR_CLASSES


def _declared_family_class_args(args: tuple[object, ...]) -> tuple[type[DeclaredFamily], ...]:
    return _nominal_candidates(_is_family_class, args[0]) if args else ()


_LoadedResultT = TypeVar("_LoadedResultT")


def _with_loaded_module(
    module_name: str,
    reader: Callable[[ModuleType], _LoadedResultT],
    default: _LoadedResultT,
) -> _LoadedResultT:
    if module_name not in sys.modules:
        return default
    loaded = sys.modules[module_name]
    if not NullPresence.holds_value(loaded):
        return default
    return reader(loaded)


def _pydantic_base_models() -> tuple[type, ...]:
    return _with_loaded_module(
        "pydantic",
        lambda mod: _nominal_candidates(_is_type, mod.BaseModel),
        (),
    )


def _register_pydantic_json_value(
    by_annotation: dict[object, type[ValueDecoder[object]]],
) -> None:
    _with_loaded_module(
        "pydantic",
        lambda mod: by_annotation.setdefault(mod.JsonValue, _UndeclaredDecoder),
        None,
    )


def _is_json_value_alias(candidate: object) -> bool:
    if candidate is JsonValue:
        return True
    return _with_loaded_module(
        "pydantic",
        lambda mod: candidate is mod.JsonValue,
        False,
    )


def _unbox_numpy_scalar(numpy_module: ModuleType, value: object) -> object:
    if isinstance(value, numpy_module.generic):
        return value.item()
    return value


def _unbox_numpy_value(value: object) -> object:
    return _with_loaded_module(
        "numpy",
        lambda mod: _unbox_numpy_scalar(mod, value),
        value,
    )


@dataclass
class SchemaDefinition:
    """One declaration's schema inside one document, never an equal-shaped substitute."""

    declaration: object
    name: str
    schema: dict[str, JsonValue] = field(default_factory=dict)
    uses: int = 0

    @property
    def reference(self) -> str:
        return f"#/$defs/{self.name}"

    def worth_sharing(self) -> bool:
        body = len(FieldCodec.compact(self.schema))
        reference = len(FieldCodec.compact({"$ref": self.reference}))
        definition = len(FieldCodec.compact(self.encoded())) + len(self.name) + 3
        return body * self.uses > definition + reference * self.uses

    def encoded(self) -> dict[str, JsonValue]:
        return {"$comment": str(self.declaration), **self.schema}


@dataclass
class SchemaDefinitions(Sealed):
    definitions: dict[object, SchemaDefinition] = field(default_factory=dict)
    active: bool = True
    current: ClassVar[ContextVar[SchemaDefinitions]]

    @classmethod
    def build_isolated_parts(
        cls, render: Callable[[], dict[str, JsonValue]]
    ) -> tuple[dict[str, JsonValue], dict[str, dict[str, JsonValue]]]:
        document = cls()
        token = cls.current.set(document)
        try:
            return document.finish_parts(render())
        finally:
            cls.current.reset(token)

    @classmethod
    def build_isolated(cls, render: Callable[[], dict[str, JsonValue]]) -> dict[str, JsonValue]:
        document = cls()
        token = cls.current.set(document)
        try:
            return document.finish(render())
        finally:
            cls.current.reset(token)

    @classmethod
    def build(cls, render: Callable[[], dict[str, JsonValue]]) -> dict[str, JsonValue]:
        if cls.current.get().active:
            return render()
        return cls.build_isolated(render)

    @classmethod
    def value(
        cls, declaration: object, render: Callable[[], dict[str, JsonValue]]
    ) -> dict[str, JsonValue]:
        def reference() -> dict[str, JsonValue]:
            return cls.current.get().reference(declaration, render)

        return cls.build(reference)

    def reference(
        self,
        declaration: object,
        render: Callable[[], dict[str, JsonValue]],
    ) -> dict[str, JsonValue]:
        if declaration not in self.definitions:
            definition = SchemaDefinition(declaration, f"d{len(self.definitions)}")
            self.definitions[declaration] = definition
            definition.schema = render()
        definition = self.definitions[declaration]
        definition.uses += 1
        return {"$ref": definition.reference}

    def finish_parts(
        self, schema: dict[str, JsonValue]
    ) -> tuple[dict[str, JsonValue], dict[str, dict[str, JsonValue]]]:
        references = {definition.reference: definition for definition in self.definitions.values()}
        shared = {
            reference for reference, definition in references.items() if definition.worth_sharing()
        }
        unshared = {
            reference: definition
            for reference, definition in references.items()
            if reference not in shared
        }
        result = _SchemaNodeResolver.resolve_record(schema, unshared)
        definitions: dict[str, dict[str, JsonValue]] = {
            definition.name: _SchemaNodeResolver.resolve_record(definition.encoded(), unshared)
            for definition in self.definitions.values()
            if definition.reference in shared
        }
        return result, definitions

    def finish(self, schema: dict[str, JsonValue]) -> dict[str, JsonValue]:
        result, definitions = self.finish_parts(schema)
        if not definitions:
            return result
        defs_payload: dict[str, JsonValue] = dict(definitions)
        return {**result, "$defs": defs_payload}


class _SchemaNodeResolver(MroDispatch):
    @classmethod
    def resolve(
        cls,
        value: JsonValue,
        unshared: Mapping[str, SchemaDefinition],
        remapped: Mapping[str, str] = {},
    ) -> JsonValue:
        return cls.handler_for(value.__class__)(value, unshared, remapped)

    @classmethod
    def resolve_record(
        cls,
        value: dict[str, JsonValue],
        unshared: Mapping[str, SchemaDefinition],
        remapped: Mapping[str, str] = {},
    ) -> dict[str, JsonValue]:
        if "$id" in value:
            return value
        reference = value.get("$ref")
        if _is_str(reference) and reference in unshared:
            definition = unshared[reference]
            return {
                **cls.resolve_record(definition.schema, unshared, remapped),
                **{
                    key: cls.resolve(item, unshared, remapped)
                    for key, item in value.items()
                    if key != "$ref"
                },
            }
        if _is_str(reference) and reference in remapped:
            return {
                "$ref": remapped[reference],
                **{
                    key: cls.resolve(item, unshared, remapped)
                    for key, item in value.items()
                    if key != "$ref"
                },
            }
        return {key: cls.resolve(item, unshared, remapped) for key, item in value.items()}

    @handles(list)
    @staticmethod
    def from_list(
        value: list[JsonValue],
        unshared: Mapping[str, SchemaDefinition],
        remapped: Mapping[str, str] = {},
    ) -> list[JsonValue]:
        return [_SchemaNodeResolver.resolve(item, unshared, remapped) for item in value]

    @handles(dict)
    @staticmethod
    def from_dict(
        value: dict[str, JsonValue],
        unshared: Mapping[str, SchemaDefinition],
        remapped: Mapping[str, str] = {},
    ) -> dict[str, JsonValue]:
        return _SchemaNodeResolver.resolve_record(value, unshared, remapped)

    @handles(object)
    @staticmethod
    def other(
        value: JsonValue,
        unshared: Mapping[str, SchemaDefinition],
        remapped: Mapping[str, str] = {},
    ) -> JsonValue:
        del unshared, remapped
        return value


SchemaDefinitions.current = ContextVar("schema_document", default=SchemaDefinitions(active=False))


class UnsupportedFieldType(TypeError):
    """A declaration has no codec, distinct from a malformed supported declaration."""


class MalformedRecord(ValueError):
    """Data that does not satisfy its declaration.

    Every data refusal at the JSON and record boundary raises this. A broken
    declaration stays a TypeError and is never caught at a data boundary.
    """

    def located(self, name: str, fix: str) -> dict[str, str]:
        return {name: f"{self}; fix: {fix}"}

    def preferred_over(self, earlier: MalformedRecord) -> MalformedRecord:
        """A refusal from the member the record names replaces an earlier unnamed refusal."""
        return self

    def kept_over(self, later: MalformedRecord) -> MalformedRecord:
        """The refusal a union keeps: the first from the named member stays."""
        return self

    @classmethod
    def refusing(cls, subject: str) -> Refusing:
        return Refusing(subject)

    def known_located(self, name: str, fix: str) -> dict[str, str]:
        return self.located(name, fix)

    def nested_unknown(
        self, owner: ValueDecoder[object], prefix: tuple[str, ...]
    ) -> tuple[UnknownField, ...]:
        return ()

    def innermost_refusal(self) -> MalformedRecord:
        """Walk chained ``MalformedRecord`` causes to the innermost refusal."""
        return _INNERMOST_MALFORMED.resolve(self, self.__cause__)


class _InnermostMalformed(MroDispatch):
    """MRO unwrapper walking chained ``MalformedRecord`` causes."""

    def resolve(self, current: MalformedRecord, cause: object) -> MalformedRecord:
        return self.handler_for(cause.__class__)(self, current, cause)

    @handles(MalformedRecord)
    def _malformed(self, current: MalformedRecord, cause: MalformedRecord) -> MalformedRecord:
        del current
        return cause.innermost_refusal()

    @handles(object)
    def _stop(self, current: MalformedRecord, cause: object) -> MalformedRecord:
        del cause
        return current


_INNERMOST_MALFORMED = _InnermostMalformed()


def boundary_decoder(decoder: _DecoderFnT) -> _DecoderFnT:
    """Declares a decoder that meets absence from outside, so its None spellings are not debt."""
    return decoder


class _ActiveErrorRaise(MroDispatch):
    @handles(BaseException)
    @staticmethod
    def active(error: BaseException) -> bool:
        raise error

    @handles(object)
    @staticmethod
    def absent(error: object) -> bool:
        del error
        return False


_ACTIVE_ERROR_RAISE = _ActiveErrorRaise()


@dataclass(frozen=True, slots=True)
class RefusalBoundary(Generic[_SuppressedT]):
    """Shared exception handling; each boundary declares whether it can suppress a refusal."""

    subject: str

    def __enter__(self) -> None:
        return None

    @boundary_decoder
    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: types.TracebackType | None,
    ) -> _SuppressedT | Literal[False]:
        del kind, trace
        if not NullPresence.holds_value(error):
            return False
        try:
            _ACTIVE_ERROR_RAISE.dispatch_sync(error)
            return False
        except MalformedRecord as refused:
            return self.refused(refused)
        except ValueError as refused:
            malformed = MalformedRecord(f"{self.subject}: {refused}")
            malformed.__cause__ = refused
            return self.refused(malformed)

    @abstractmethod
    def refused(self, error: MalformedRecord) -> _SuppressedT: ...


class Refusing(RefusalBoundary[Never]):
    """A normal decode never suppresses its error or falls through without a value."""

    def refused(self, error: MalformedRecord) -> Never:
        raise error


@dataclass(frozen=True, slots=True)
class Collecting(RefusalBoundary[Literal[True]]):
    """The same data boundary collects a sibling refusal instead of stopping at it."""

    problems: dict[str, str]
    fix: str

    def refused(self, error: MalformedRecord) -> Literal[True]:
        self.problems.update(error.located(self.subject, self.fix))
        return True


@dataclass(frozen=True)
class UnknownField:
    """An undeclared input's path; its enclosing decoder supplies the declared destinations."""

    owner: ValueDecoder[object]
    path: tuple[str, ...]

    def enclosed(self, owner: ValueDecoder[object], prefix: tuple[str, ...]) -> UnknownField:
        return type(self)(owner, (*prefix, *self.path))

    def describe(self) -> str:
        name = self.path[-1]
        # One visited set for the whole walk: each record type is expanded once. A set copied
        # per path re-walked every shared type down every branch, and on 2026-11-10 printing
        # one decode failure held the UI thread until it was killed.
        destinations = sorted(set(self.owner.field_paths(name, set())) - {self.path})
        if not destinations:
            return "Unknown fields; fix: remove this field"
        parents = " or ".join(".".join(path[:-1]) or "the top level" for path in destinations)
        paths = " or ".join(".".join(path) for path in destinations)
        return f"{name} belongs under {parents}; fix: move {name} to {paths}"


class RecordProblems(MalformedRecord):
    """Sibling failures keep paths and unknown-field identities until their outer declaration."""

    def __init__(self, problems: Mapping[str, str], unknown: tuple[UnknownField, ...] = ()) -> None:
        self.known = types.MappingProxyType(dict(problems))
        self.unknown = unknown
        super().__init__()

    def __str__(self) -> str:
        return "\n".join(f"{name}: {problem}" for name, problem in self.problems.items())

    @property
    def problems(self) -> dict[str, str]:
        return {**self.known, **{".".join(item.path): item.describe() for item in self.unknown}}

    def located(self, name: str, fix: str) -> dict[str, str]:
        return {f"{name}.{path}": problem for path, problem in self.problems.items()}

    def known_located(self, name: str, fix: str) -> dict[str, str]:
        return {f"{name}.{path}": problem for path, problem in self.known.items()}

    def nested_unknown(
        self, owner: ValueDecoder[object], prefix: tuple[str, ...]
    ) -> tuple[UnknownField, ...]:
        return tuple(item.enclosed(owner, prefix) for item in self.unknown)

    @staticmethod
    def collecting(problems: dict[str, str], name: str, fix: str) -> Collecting:
        """Run one check through the existing boundary, preserving nested field paths."""
        return Collecting(name, problems, fix)


class FieldDirective:
    """An annotation owns its instructions by directive type, never a string key."""

    @staticmethod
    @cache
    def _index(annotation: object) -> Mapping[type, tuple[object, ...]]:
        """Compile a declaration's metadata once, indexed by every class of each item's MRO:
        looking up a directive class finds exactly its instances."""
        found: dict[type, list[object]] = {}
        if get_origin(annotation) is Annotated:
            for item in get_args(annotation)[1:]:
                for capability in type(item).__mro__:
                    found.setdefault(capability, []).append(item)
        return types.MappingProxyType({kind: tuple(items) for kind, items in found.items()})

    @classmethod
    def on(cls, annotation: object) -> tuple[Self, ...]:
        return tuple(item for item in cls._index(annotation).get(cls, ()) if isinstance(item, cls))

    @classmethod
    def single(cls, annotation: object) -> tuple[Self, ...]:
        matches = cls.on(annotation)
        if len(matches) > 1:
            raise TypeError(f"A field declares {cls.__name__} more than once")
        return matches

    @classmethod
    def read(cls, annotation: object, default: D) -> object:
        for directive in cls.single(annotation):
            return directive
        return default


@dataclass(frozen=True, eq=False)
class ValueDirective(FieldDirective, Generic[V]):
    value: V

    @classmethod
    def read(cls, annotation: object, default: D) -> V | D:
        for directive in cls.single(annotation):
            return directive.value
        return default


@dataclass(frozen=True)
class FlagDirective(ValueDirective[bool]):
    value: bool = True


class ViewName(ValueDirective[str], DeclaredFamily, affix="Name"):
    """A field's declared key in one encoded view."""


class ViewExclusion(FlagDirective, DeclaredFamily, affix="Exclude"):
    """The nominal encoded view owns exclusion, optional field naming, and projection selection."""

    @classmethod
    def key_in(cls, annotation: object, default: str) -> str:
        return default

    @classmethod
    def projection_views(cls) -> tuple[type, ...]:
        """Views whose declared projections participate in this view, in C3 priority order."""
        return cls.__mro__

    @classmethod
    def select_projected_fields(cls, fields: dict[str, Projected]) -> dict[str, Projected]:
        """Prefer the nearest view for wire aliases; equal-view aliases are ambiguous."""
        priorities = {owner: index for index, owner in enumerate(cls.projection_views())}
        selected: dict[str, tuple[str, Projected]] = {}
        for name, member in fields.items():
            if member.wire_name in selected:
                previous_name, previous_member = selected[member.wire_name]
                priority = priorities[member.view]
                previous_priority = priorities[previous_member.view]
                if priority == previous_priority:
                    raise TypeError(
                        f"Conflicting projected wire name {member.wire_name!r} "
                        f"for {cls.__qualname__}: {previous_name}, {name}."
                    )
                if priority > previous_priority:
                    continue
            selected[member.wire_name] = (name, member)
        return dict(selected.values())


class WireName(ViewName):
    pass


class WireOrder(ValueDirective[int]):
    @classmethod
    def sort_key(cls, annotation: object, index: int) -> tuple[int, int]:
        return (cls.read(annotation, index), index)


class WireRequired(FlagDirective):
    @classmethod
    def is_required(cls, annotation: object) -> bool:
        return cls.read(annotation, False)


@boundary_decoder
def default_holds_value(declared: Field[object]) -> bool:
    return NullPresence.holds_value(declared.default)


class DefaultNonNull(FieldDirective):
    def rejects_null(self, declared: Field) -> bool:
        return default_holds_value(declared)


class WireChoices(ValueDirective[Callable[[], Iterable[str]]]):
    @classmethod
    def declared_choices(cls, annotation: object) -> tuple[str, ...] | None:
        for choices in cls.single(annotation):
            return tuple(choices.value())
        return None


class WireOmitDefault(FlagDirective):
    @classmethod
    def omits_default(cls, annotation: object) -> bool:
        return cls.read(annotation, False)


class FieldPlanFlagDirective(FlagDirective):
    """A boolean directive selecting a specialized ``FieldPlan``."""


class WireNullDefault(FieldPlanFlagDirective):
    """An explicit external null has the same meaning as an omitted field."""


class WireTransient(FieldPlanFlagDirective):
    """Exclude a process-local field from wire encoding, decoding, and schema compilation."""


class WireAbsentNone(FieldPlanFlagDirective):
    """Treat wire absence as ``None`` or the declared null member."""


class WireContext(FieldPlanFlagDirective):
    """Supply a constructor field from decode context rather than wire payload."""


class WireBind(ValueDirective[Mapping[str, str]]):
    @classmethod
    def sources_of(cls, annotation: object) -> Mapping[str, str]:
        return cls.read(annotation, {})


class WireInline(FieldPlanFlagDirective):
    """Flatten a nested record's or family's wire keys into its enclosing object."""


class Description(ValueDirective[str]):
    @classmethod
    def fix_for(cls, annotation: object) -> str:
        return f"supply {cls.read(annotation, annotation)}"


class DisclosureIdentity(FlagDirective):
    """Fields that identify the same entity across read-only disclosure refreshes.

    A marked record field derives its identity through that record's declarations;
    an immutable nominal identity supplies its existing equality and hash contract.
    """

    @classmethod
    def marks(cls, annotation: object) -> bool:
        return cls.read(annotation, False)


class WireExclude(ViewExclusion):
    pass


class SnapshotExclude(ViewExclusion):
    @classmethod
    def key_in(cls, annotation: object, default: str) -> str:
        return SnapshotName.read(annotation, default)


class SnapshotName(ViewName):
    pass


class Normalize(ValueDirective[Callable[[object], object]]):
    @classmethod
    def normalizer_for(
        cls,
        annotation: object,
        fallback: Callable[[object], object],
    ) -> Callable[[object], object]:
        return cls.read(annotation, fallback)


class EditorFormat(ValueDirective[Callable[[object], JsonValue]]):
    @classmethod
    def formatter_for(
        cls,
        annotation: object,
        fallback: Callable[[object], JsonValue],
    ) -> Callable[[object], JsonValue]:
        return cls.read(annotation, fallback)


class Editor(ValueDirective[type]):
    pass


class Catalog(ValueDirective[type]):
    pass


class Multiline(FlagDirective):
    pass


class TargetBound(FlagDirective):
    pass


RegistrationPolicyValue: TypeAlias = type[RegistrationInheritance]  # type: ignore[type-arg]


class RegistrationPolicy(ValueDirective[RegistrationPolicyValue]):
    pass


class SlicePolicy(ValueDirective[type]):
    pass


class NativeContext(ValueDirective[object]):
    pass


class NativeScope(FlagDirective):
    pass


class RuntimeScope(FlagDirective):
    pass


class WatchPaths(ValueDirective[Callable[..., tuple[Path, ...]]]):
    pass


class WatchSource(ValueDirective[type]):
    pass


class WatchViews(ValueDirective[tuple[type, ...]]):
    pass


class Differs(ValueDirective[Callable[[object, object], bool]]):
    pass


class ContextSource(ValueDirective[type]):
    pass


class ArgumentDefault(ABC):
    """One declared parser-default policy; constructor defaults stay with the field."""

    @abstractmethod
    def options(self, plan: FieldPlan) -> Mapping[str, object]: ...


@dataclass(frozen=True)
class InferredArgumentDefault(ArgumentDefault):
    """An absent option stays absent. The constructor's declaration, not argparse,
    reports required fields beside every other decoding refusal."""

    def options(self, plan: FieldPlan) -> Mapping[str, object]:
        return {"default": argparse.SUPPRESS}


@dataclass(frozen=True)
class GivenArgumentDefault(ArgumentDefault):
    value: object

    def options(self, plan: FieldPlan) -> Mapping[str, object]:
        return {"default": self.value}


@dataclass(frozen=True)
class FactoryArgumentDefault(ArgumentDefault):
    factory: Callable[[], object]

    def options(self, plan: FieldPlan) -> Mapping[str, object]:
        return {"default": self.factory()}


class ArgumentGroup:
    """Ungrouped arguments belong directly to their parser."""

    def owner(
        self, parser: argparse.ArgumentParser, groups: dict[str, argparse._MutuallyExclusiveGroup]
    ) -> argparse._ActionsContainer:
        return parser


@dataclass(frozen=True)
class NamedArgumentGroup(ArgumentGroup):
    name: str

    def owner(
        self, parser: argparse.ArgumentParser, groups: dict[str, argparse._MutuallyExclusiveGroup]
    ) -> argparse._ActionsContainer:
        if self.name not in groups:
            groups[self.name] = parser.add_mutually_exclusive_group(required=True)
        return groups[self.name]


@dataclass(frozen=True, eq=False)
class Argument(FieldDirective):
    """The CLI's argument declaration, including its external argparse options."""

    flags: tuple[str, ...] = ()
    group: ArgumentGroup = field(default_factory=ArgumentGroup)
    default: ArgumentDefault = field(default_factory=InferredArgumentDefault)
    options: Mapping[str, object] = field(default_factory=dict)

    @classmethod
    def declared(cls, annotation: object) -> Argument:
        for argument in cls.single(annotation):
            return argument
        return cls()

    def description(self, name: str) -> str:
        return FieldCodec.decode(str, self.options.get("help", name.replace("_", " ").capitalize()))

    def flags_for(self, name: str) -> tuple[str, ...]:
        return self.flags or ("--" + name.replace("_", "-"),)

    def text(self, plan: FieldPlan, encoded: object) -> object:
        for converter_cls in _nominal_candidates(_is_type, self.options.get("type")):
            if is_dataclass(converter_cls):
                (entry,) = FieldCodec.argument_fields(converter_cls)
                return entry.value.argument_text(entry.raw(encoded))
        return plan.value.argument_text(encoded)

    def words(self, name: str, text: object) -> tuple[str, ...]:
        flag = self.flags_for(name)[0]
        nargs = self.options.get("nargs")
        if nargs not in (None, "?"):
            values = tuple(str(value) for value in FieldCodec.decode(list[object], text))
            return (flag, *values) if flag.startswith("-") else values
        return (f"{flag}={text}",) if flag.startswith("-") else (str(text),)

    def add_to(
        self,
        parser: argparse.ArgumentParser,
        groups: dict[str, argparse._MutuallyExclusiveGroup],
        plan: FieldPlan,
    ) -> None:
        owner = self.group.owner(parser, groups)
        options: Mapping[str, object] = {
            **({} if "action" in self.options else plan.value.argument_options(self)),
            **self.options,
            **self.default.options(plan),
        }
        flags = self.flags_for(plan.name)
        if any(flag.startswith("-") for flag in flags):
            options = {**options, "dest": plan.key}
        else:
            options = {key: value for key, value in options.items() if key != "required"}
        owner.add_argument(*flags, **options)  # type: ignore[arg-type]


class ViewColumn(ABC):
    """Stored and computed fields expose one read-only presentation contract."""

    @property
    @abstractmethod
    def name(self) -> str: ...

    @property
    @abstractmethod
    def annotation(self) -> object: ...

    @property
    def label(self) -> str:
        return declared_field_label(self.annotation) or self.name.replace("_", " ").title()

    @abstractmethod
    def current(self, record: object) -> object: ...

    def excluded_in(self, view: type[ViewExclusion]) -> bool:
        return view.read(self.annotation, False)

    def minimum_width(self, values: Iterable[str]) -> int:
        """Keep headers and individual words intact while the viewport can afford them."""
        return max(
            len(self.label),
            max((len(word) for value in values for word in value.split()), default=0),
        )

    @staticmethod
    def fit_widths(
        weights: Iterable[int], available: int, minimums: Iterable[int]
    ) -> tuple[int, ...]:
        """Allocate measured content proportionally after retaining readable words."""
        weights = tuple(max(1, weight) for weight in weights)
        available = min(available, sum(weights))
        minimums = tuple(minimums)
        if sum(minimums) > available:
            return minimums
        flexible = max(0, available - sum(minimums))
        demands = tuple(max(0, weight - minimum) for weight, minimum in zip(weights, minimums))
        demands = demands if sum(demands) else weights
        total, used = sum(demands), 0
        widths = []
        for demand, minimum in zip(demands, minimums):
            end = used + demand
            widths.append(minimum + flexible * end // total - flexible * used // total)
            used = end
        return tuple(widths)


@dataclass(frozen=True)
class FieldPlan(ViewColumn):
    """One field's wire keys, checks and compiled value decoder."""

    declared: Field[object]
    _annotation: object
    directives: ClassVar[tuple[type[FieldDirective], ...]] = ()

    def recorded(self) -> tuple[FieldPlan, ...]:
        return (self,)

    def require_wire_key(self) -> None:
        key = self.key
        if not _is_str(key) or not key:
            raise TypeError("Wire field names must be nonempty strings.")

    @classmethod
    def _concrete_plans(cls) -> tuple[type[FieldPlan], ...]:
        found: list[type[FieldPlan]] = []
        pending = list(cls.__subclasses__())
        while pending:
            sub = pending.pop()
            if not inspect.isabstract(sub):
                found.append(sub)
            pending.extend(sub.__subclasses__())
        return tuple(found)

    @classmethod
    def claims(cls, declared: Field[object], annotation: object) -> bool:
        return any(bool(directive.read(annotation, False)) for directive in cls.directives)

    @property
    def name(self) -> str:
        return self.declared.name

    @property
    def annotation(self) -> object:
        return self._annotation

    @cached_property
    def key(self) -> str:
        return WireName.read(self.annotation, self.name)

    @property
    def fix(self) -> str:
        """What to supply: the field's own description when it declares one, which a caller
        reads, rather than the annotation's repr."""
        return Description.fix_for(self.annotation)

    def locate(self, problems: dict[str, str], refused: MalformedRecord) -> None:
        """Known problems only; a decoder plan encloses unknown fields itself (unknown_under)."""
        problems.update(refused.known_located(self.key, self.fix))

    def locate_all(self, problems: dict[str, str], refused: MalformedRecord) -> None:
        """Known and unknown problems together, for a decoder with no plan to enclose them."""
        problems.update(refused.located(self.key, self.fix))

    def field_paths(self, key: str, seen: set[type]) -> tuple[tuple[str, ...], ...]:
        direct = ((self.key,),) if self.key == key else ()
        return direct + tuple((self.key, *path) for path in self.value.field_paths(key, seen))

    def unknown_under(
        self, refused: MalformedRecord, owner: ValueDecoder[object]
    ) -> tuple[UnknownField, ...]:
        return refused.nested_unknown(owner, (self.key,))

    @cached_property
    def required(self) -> bool:
        return WireRequired.is_required(self.annotation)

    @cached_property
    def reject_null(self) -> bool:
        return any(
            policy.rejects_null(self.declared) for policy in DefaultNonNull.single(self.annotation)
        )

    @cached_property
    def choices(self) -> tuple[str, ...] | None:
        return WireChoices.declared_choices(self.annotation)

    @cached_property
    def omit_default(self) -> bool:
        return WireOmitDefault.omits_default(self.annotation)

    def key_in(self, view: type[ViewExclusion]) -> str:
        return view.key_in(self.annotation, self.key)

    @cached_property
    def value(self) -> ValueDecoder[object]:
        return compile_decoder(self.annotation)

    @property
    def constructor_required(self) -> bool:
        return self.declared.default is MISSING and self.declared.default_factory is MISSING

    @property
    def positional_init(self) -> bool:
        declared = self.declared
        return bool(declared.init) and declared.kw_only is False

    def setting(self, directive: type[ValueDirective[V]], default: D) -> V | D:
        return directive.read(self.annotation, default)

    def current(self, record: object) -> object:
        return getattr(record, self.declared.name)

    def assign(self, record: object, value: object) -> None:
        """Assign this declared field on an editable record."""
        setattr(record, self.name, value)

    def accept_python_argument(self, value: object) -> object:
        """Normalize one constructor argument through this field's compiled ValueDecoder."""
        return self.value.accept_python(value)

    @cached_property
    def argument_normalizer(self) -> Callable[[object], object]:
        return Normalize.normalizer_for(self.annotation, self.value.argument_payload)

    @cached_property
    def editor_normalizer(self) -> Callable[[object], object]:
        return Normalize.normalizer_for(self.annotation, self.value.decode_editor)

    @cached_property
    def editor_formatter(self) -> Callable[[object], JsonValue]:
        return EditorFormat.formatter_for(self.annotation, self.value.encode_editor)

    def argument_words(self, encoded: object) -> tuple[str, ...]:
        """The command-line spelling ``argument_payload`` decodes back to ``encoded``."""
        argument = Argument.declared(self.annotation)
        return argument.words(self.name, argument.text(self, encoded))

    def editor_payload(self, value: object) -> object:
        return self.editor_normalizer(value)

    def editor_default(self, value: object) -> JsonValue:
        return self.editor_formatter(value)

    @property
    def description(self) -> str:
        return Argument.declared(self.annotation).description(self.name)

    def add_argument(
        self, parser: argparse.ArgumentParser, groups: dict[str, argparse._MutuallyExclusiveGroup]
    ) -> None:
        Argument.declared(self.annotation).add_to(parser, groups, self)

    def contribute(self, fields: list[FieldPlan]) -> tuple[str, ...]:
        fields.append(self)
        return (self.key,)

    @property
    def wire_keys(self) -> tuple[str, ...]:
        return (self.key,)

    def encoded(self, value: object, *, key: str | None = None) -> object:
        return {key or self.key: value}

    def write_encoded(self, target: dict[str, object], value: object, key: str) -> None:
        target[key] = value

    def project_encoded(
        self,
        value: V,
        record: Callable[[Mapping[str, V]], V],
    ) -> V:
        """Project an already encoded field through its declared record shape."""
        return record({self.key: value})

    def schema_fields(self) -> dict[str, JsonValue]:
        annotation, declared = self.annotation, self.declared
        base = FieldCodec.representation(annotation)[0]
        if self.reject_null and get_origin(base) in (Union, types.UnionType):
            members = tuple(item for item in get_args(base) if item is not types.NoneType)
            annotation = members[0] if len(members) == 1 else Union[members]  # noqa: UP007
        schema = FieldCodec.value_schema(annotation)
        for description in Description.single(self.annotation):
            schema.update(description=description.value)
        for choices in WireChoices.single(self.annotation):
            schema.update(enum=list(choices.value()))
        if (
            declared.default is not MISSING
            and default_holds_value(declared)
            and not OmittedPresence.is_omitted(declared.default)
        ):
            schema.update(default=FieldCodec.encode(declared.default, annotation))
        return {self.key: schema}

    def default(self) -> object:
        declared = self.declared
        return (
            declared.default
            if declared.default is not MISSING
            else (
                declared.default_factory() if declared.default_factory is not MISSING else MISSING
            )
        )

    def omitted(self, value: object) -> bool:
        if OmittedPresence.is_omitted(value):
            return True
        if not self.omit_default:
            return False
        declared = self.declared
        if declared.default is not MISSING:
            return bool(value == declared.default)
        if declared.default_factory is not MISSING:
            return bool(value == declared.default_factory())
        return False

    def captured(self, data: object) -> dict[str, object]:
        record = _require_record_object(data)
        return {self.name: record[self.key]} if self.key in record else {}

    def raw(self, data: object) -> object:
        values = self.captured(data)
        if self.name not in values:
            raise MalformedRecord(f"Missing required field {self.key}")
        return values[self.name]

    @boundary_decoder
    def decoded(self, data: object) -> dict[str, object]:
        return self.decoded_using(data, lambda raw: self.value.decode_bound(raw, {}))

    def decoded_bound(
        self, data: dict[str, object], context: Mapping[str, object]
    ) -> dict[str, object]:
        return self.decoded(data)

    def _validate_raw(self, value: object) -> None:
        if self.reject_null and not NullPresence.holds_value(value):
            raise MalformedRecord(f"Null field {self.key}")
        for choices in WireChoices.single(self.annotation):
            allowed = tuple(choices.value())
            if value not in allowed:
                joined = ", ".join(allowed)
                raise MalformedRecord(f"Field {self.key} must be one of: {joined}")

    def decode_into(
        self, target: dict[str, object], data: dict[str, object], context: Mapping[str, object]
    ) -> None:
        if self.key not in data:
            return
        value = data[self.key]
        self._validate_raw(value)
        target[self.name] = self.value.decode_bound(value, {})

    def decoded_external(self, data: dict[str, object]) -> dict[str, object]:
        return self.decoded_using(data, lambda raw: self.value.decode_external(raw, data))

    def decoded_selected(
        self,
        data: object,
        keys: object,
        selections: Mapping[tuple[type, str], object],
    ) -> dict[str, object]:
        return self.decoded_using(
            data, lambda value: self.value.decode_keys(value, keys, selections)
        )

    def decoded_using(self, data: object, decode: Callable[[object], object]) -> dict[str, object]:
        captured = self.captured(data)
        if self.name not in captured:
            return {}
        value = captured[self.name]
        self._validate_raw(value)
        return {self.name: decode(value)}

    def read(self, data: object) -> object:
        values = self.decoded(data)
        if self.name in values:
            return values[self.name]
        default = self.default()
        if default is MISSING:
            raise MalformedRecord(f"Missing required field {self.key}")
        return default


class DeclaredFieldPlan(FieldPlan):
    """The value representation declares its plan; ordinary fields declare this one."""

    @classmethod
    def claims(cls, declared: Field[object], annotation: object) -> bool:
        _, representation = FieldCodec.representation(annotation)
        return super().claims(declared, annotation) or representation.field_plan is cls


class TransientFieldPlan(DeclaredFieldPlan):
    """A process-local field never enters a record or compiles a wire decoder."""

    directives = (WireTransient,)

    def recorded(self) -> tuple[FieldPlan, ...]:
        return ()

    def accept_python_argument(self, value: object) -> object:
        return value


class NullDefaultFieldPlan(DeclaredFieldPlan):
    directives = (WireNullDefault,)

    def captured(self, data: object) -> dict[str, object]:
        return {
            name: value
            for name, value in super().captured(data).items()
            if NullPresence.holds_value(value)
        }

    def decode_into(
        self, target: dict[str, object], data: dict[str, object], context: Mapping[str, object]
    ) -> None:
        if not NullPresence.holds_value(data.get(self.key)):
            return
        super().decode_into(target, data, context)


class MissingNoneFieldPlan(DeclaredFieldPlan):
    """Wire absence is None or the declared null member, independently of the
    constructor's default factory."""

    directives = (WireAbsentNone,)

    def omitted(self, value: object) -> bool:
        return not NullPresence.holds_value(value) or super().omitted(value)

    def captured(self, data: object) -> dict[str, object]:
        return {self.name: super().captured(data).get(self.name)}

    def decode_into(
        self, target: dict[str, object], data: dict[str, object], context: Mapping[str, object]
    ) -> None:
        value = data.get(self.key)
        self._validate_raw(value)
        target[self.name] = self.value.decode_bound(value, {})


class ContextFieldPlan(DeclaredFieldPlan):
    """A constructor value supplied by the caller, never by wire data."""

    directives = (WireContext,)

    def contribute(self, fields: list[FieldPlan]) -> tuple[str, ...]:
        return ()

    @property
    def wire_keys(self) -> tuple[str, ...]:
        return ()

    def encoded(self, value: object, *, key: str | None = None) -> dict[str, object]:
        return {}

    def write_encoded(self, target: dict[str, object], value: object, key: str) -> None:
        return None

    def project_encoded(
        self,
        value: V,
        record: Callable[[Mapping[str, V]], V],
    ) -> V:
        return record({})

    def decoded(self, data: object) -> dict[str, object]:
        raise MalformedRecord(f"Missing decode context: {self.name}")

    def decoded_bound(
        self, data: dict[str, object], context: Mapping[str, object]
    ) -> dict[str, object]:
        result: dict[str, object] = {}
        self.decode_into(result, data, context)
        return result

    def decode_into(
        self, target: dict[str, object], data: dict[str, object], context: Mapping[str, object]
    ) -> None:
        if self.name not in context:
            raise MalformedRecord(f"Missing decode context: {self.name}")
        target[self.name] = self.value.decode_bound(context[self.name], context)


class BoundFieldPlan(DeclaredFieldPlan):
    """A nested record receives its context from declared sibling fields."""

    directives = (WireBind,)

    @cached_property
    def bound_sources(self) -> Mapping[str, str]:
        return WireBind.sources_of(self.annotation)

    def decoded_bound(
        self, data: dict[str, object], context: Mapping[str, object]
    ) -> dict[str, object]:
        bound = {name: data[source] for name, source in self.bound_sources.items()}
        return self.decoded_using(data, lambda raw: self.value.decode_bound(raw, bound))

    def decode_into(
        self, target: dict[str, object], data: dict[str, object], context: Mapping[str, object]
    ) -> None:
        if self.key not in data:
            return
        value = data[self.key]
        self._validate_raw(value)
        bound = {name: data[source] for name, source in self.bound_sources.items()}
        target[self.name] = self.value.decode_bound(value, bound)


class InlineFieldPlan(DeclaredFieldPlan):
    directives = (WireInline,)

    def field_paths(self, key: str, seen: set[type]) -> tuple[tuple[str, ...], ...]:
        return _RecordDecoder(self.inlined).field_paths(key, seen)

    def unknown_under(
        self, refused: MalformedRecord, owner: ValueDecoder[object]
    ) -> tuple[UnknownField, ...]:
        return refused.nested_unknown(owner, ())

    @classmethod
    def _inlined_type_for(cls, annotation: object) -> type:
        declared, representation = FieldCodec.representation(annotation)
        if representation.inlined_wire_type():
            return representation.wire_record()
        if not _is_type(declared):
            raise TypeError(f"Expected an inlined record class, got {declared!r}")
        return declared

    @classmethod
    def _claims_inlined_type(cls, inlined: type) -> bool:
        del inlined
        return True

    @classmethod
    def claims(cls, declared: Field[object], annotation: object) -> bool:
        del declared
        _, representation = FieldCodec.representation(annotation)
        if not (
            any(directive.read(annotation, False) for directive in cls.directives)
            or InlineFieldPlan in representation.field_plan.__mro__
        ):
            return False
        return cls._claims_inlined_type(cls._inlined_type_for(annotation))

    @cached_property
    def inlined(self) -> type:
        return self._inlined_type_for(self.annotation)

    @cached_property
    def record(self) -> _RecordPlan:
        return FieldCodec._record_plan(self.inlined)

    @abstractmethod
    def contribute(self, fields: list[FieldPlan]) -> tuple[str, ...]: ...

    @property
    @abstractmethod
    def wire_keys(self) -> tuple[str, ...]: ...

    def encoded(self, value: object, *, key: str | None = None) -> object:
        del key
        return value

    def write_encoded(self, target: dict[str, object], value: object, key: str) -> None:
        del key
        target.update(_require_record_object(value, "Expected an inlined record object."))

    def project_encoded(
        self,
        value: V,
        record: Callable[[Mapping[str, V]], V],
    ) -> V:
        del record
        return value

    def captured(self, data: object) -> dict[str, object]:
        record = _require_record_object(data)
        return {self.name: {key: record[key] for key in self.wire_keys if key in record}}

    def decode_into(
        self, target: dict[str, object], data: dict[str, object], context: Mapping[str, object]
    ) -> None:
        target.update(self.decoded_bound(data, context))


class InlineRecordPlan(InlineFieldPlan):
    @classmethod
    def _claims_inlined_type(cls, inlined: type) -> bool:
        return not _is_family_class(inlined)

    def contribute(self, fields: list[FieldPlan]) -> tuple[str, ...]:
        fields.extend(self.record.fields)
        return self.record.required_keys

    @cached_property
    def wire_keys(self) -> tuple[str, ...]:
        return tuple(entry.key for entry in self.record.fields)


class InlineFamilyPlan(InlineFieldPlan):

    @classmethod
    def _claims_inlined_type(cls, inlined: type) -> bool:
        return _is_family_class(inlined)

    @cached_property
    def family(self) -> type[DeclaredFamily]:
        return self.inlined

    def contribute(self, fields: list[FieldPlan]) -> tuple[str, ...]:
        del fields
        return (self.family.family_discriminator,)

    @cached_property
    def wire_keys(self) -> tuple[str, ...]:
        return tuple(
            dict.fromkeys(
                (
                    self.family.family_discriminator,
                    *(
                        entry.key
                        for member in self.family.members_with(self.family)
                        for entry in FieldCodec._record_plan(member).fields
                    ),
                )
            )
        )


ExternalDecoder: TypeAlias = Callable[[object, Mapping[str, object]], object]


class ExternalField(ABC):
    """A declared field type owns its external value and any sibling context it requires."""

    @classmethod
    def decode_external(cls, value: object, record: Mapping[str, object]) -> object:
        return cls.decode_external_value(value, record)

    @classmethod
    @abstractmethod
    def decode_external_value(cls, value: object, record: Mapping[str, object]) -> object: ...


class ExternalNullMember:
    """The family member representing an external null, without changing retained wire form."""

    @classmethod
    def _is_non_null_external_member(cls) -> bool:
        return False


class ExternalNull(ExternalField, MroDispatch, FamilyMember):
    """A family's declared null member owns nullable external ingress."""

    @classmethod
    def _is_non_null_external_member(cls) -> bool:
        return True

    @classmethod
    def decode_external(cls, value: object, record: Mapping[str, object]) -> object:
        handler = cls.handler_for(value.__class__)
        return handler(value, record)

    @handles(type(None))
    @classmethod
    def decode_null(
        cls,
        value: object,
        record: Mapping[str, object],
    ) -> object:
        del value, record
        if not _is_family_class(cls):
            raise TypeError(f"{cls.__qualname__} is not a DeclaredFamily")
        (member,) = cls.members_with(ExternalNullMember)
        return member()

    @handles(object)
    @classmethod
    def decode_non_null(cls, value: object, record: Mapping[str, object]) -> object:
        return super().decode_external(value, record)

    @classmethod
    def from_wire(cls, value: object) -> Self:
        return FieldCodec.decode_external(cls, value, {})


class SingleExternalMember(ExternalNull, DeclaredFamily):
    @classmethod
    def wire_member(cls, value: object) -> type[Self]:
        del value
        (member,) = (
            candidate
            for candidate in cls.members_with(cls)
            if candidate._is_non_null_external_member()
        )
        return member


class DefaultExternalName:
    """The family member selected when an external name is absent or unrecognized."""


class DefaultedName(FamilyMember):
    """Precedes a family's base: an absent or unrecognized name selects DefaultExternalName."""

    @classmethod
    def recorded_member(cls, name: object) -> type[Self]:
        return cls.member_or_default(name, DefaultExternalName)


class ExternalName(ExternalField, DefaultedName, DeclaredFamily):

    @classmethod
    @boundary_decoder
    def from_external(cls, value: object) -> type[Self]:
        return cls.recorded_member(FieldCodec.decode(str | None, value))

    @classmethod
    def decode_external_value(cls, value: object, record: Mapping[str, object]) -> object:
        del record
        return cls.from_external(value)


class CapturedJson:
    """An already encoded leaf: its representation owns the complete JSON value."""

    @staticmethod
    def capture(value: object) -> object:
        return _JsonLeafCapture.capture(value)


class CapturedJsonObject(CapturedJson, dict):
    """Object spelling remains usable by the existing inline-field operation."""


class CapturedJsonArray(CapturedJson, list):
    """Array spelling remains JSON while its contents stay one represented leaf."""


class _JsonLeafCapture(MroDispatch):
    @classmethod
    def capture(cls, value: object) -> object:
        return cls.handler_for(value.__class__)(value)

    @handles(CapturedJson)
    @staticmethod
    def already_captured(value: CapturedJson) -> CapturedJson:
        return value

    @handles(dict)
    @staticmethod
    def capture_dict(value: dict[str, object]) -> CapturedJsonObject:
        return CapturedJsonObject(value)

    @handles(list)
    @staticmethod
    def capture_list(value: list[object]) -> CapturedJsonArray:
        return CapturedJsonArray(value)

    @handles(object)
    @staticmethod
    def capture_other(value: object) -> object:
        return value


class ValueEncoding:
    """The encoding operation supplied to a declaration's existing traversal."""

    def json_text(self, text: str) -> object:
        return self.literal(json.loads(text))

    def literal(self, value: object) -> object:
        return value

    def encode(self, decoder: ValueDecoder[object], value: object) -> object:
        return decoder.encode(value)


@dataclass
class SharedValueEncoding(ValueEncoding):
    """One synchronous publication cut, keyed by source identity and its declaration.

    Retaining each source prevents id reuse. This never caches across publications,
    equates logical values, or lends a cached encoding to a public caller.
    """

    captured: dict[tuple[int, int], tuple[object, object]] = field(default_factory=dict)
    texts: dict[str, object] = field(default_factory=dict)

    def json_text(self, text: str) -> object:
        # Complete immutable wire text, including tags and occurrence evidence.
        if text not in self.texts:
            self.texts[text] = super().json_text(text)
        return self.texts[text]

    def literal(self, value: object) -> object:
        return CapturedJson.capture(value)

    def encode(self, decoder: ValueDecoder[object], value: object) -> object:
        key = (id(decoder), id(value))
        if key in self.captured:
            return self.captured[key][1]
        encoded = decoder.encode_shared(value, self)
        self.captured[key] = (value, encoded)
        return encoded


@dataclass
class SharedValueDecoding:
    captured: dict[tuple[type, int], tuple[object, FrozenRecordMember]] = field(
        default_factory=dict
    )
    closed: bool = field(default=False, init=False)
    current: ClassVar[ContextVar[SharedValueDecoding | None]] = ContextVar(
        "shared_record_read", default=None
    )

    def decode(self, declaration: type[FrozenRecordMember], data: object) -> object:
        if self.closed:
            return declaration.from_wire(data)
        key = (declaration, id(data))
        if key not in self.captured:
            self.captured[key] = (data, declaration.from_wire(data))
        return self.captured[key][1].detached()

    def close(self) -> None:
        self.closed = True
        self.captured.clear()


@dataclass(frozen=True, slots=True)
class ValueDecoder(JsonSchemaOwner, Generic[_ValT_co]):
    """One annotation owns its wire conversion, draft projection and choice domain."""

    origins: ClassVar[tuple[object, ...]] = ()
    annotations: ClassVar[tuple[object, ...]] = ()
    target: object
    constraints: tuple[object, ...] = field(default=(), kw_only=True)
    constrained_annotation: object = field(default=_UNDECLARED, kw_only=True)

    @property
    def schema_target(self) -> object:
        return self.constrained_annotation if self.constraints else self.target

    def _enforce_constraints(self, value: object) -> None:
        if not self.constraints:
            return
        label = str(self.schema_target)
        try:
            for item in self.constraints:
                _validate_constraint(item, value, label)
        except AnnotationValidationError as error:
            raise MalformedRecord(str(error)) from error

    def satisfies_constraints(self, value: object) -> bool:
        if not self.constraints:
            return True
        label = str(self.schema_target)
        try:
            for item in self.constraints:
                _validate_constraint(item, value, label)
        except AnnotationValidationError:
            return False
        return True

    def accept_python(self, value: object) -> object:
        """Normalize Python constructor input before runtime annotation validation."""
        return value

    def sql_checks(self, column: str, quote: Callable[[object], str]) -> tuple[str, ...]:
        """Stored-value predicates; the SQL owner quotes its column and constants."""
        return ()

    def field_paths(self, key: str, seen: set[type]) -> tuple[tuple[str, ...], ...]:
        """Scalars declare no fields; containers and records own their traversal."""
        return ()

    @property
    def accepts_null(self) -> bool:
        return False

    @property
    def non_null_alternative(self) -> bool:
        return not self.accepts_null

    def fits_wire(self, data: object) -> bool:
        """Check outer wire shape without decoding nested values.

        This may pass a value decoding rejects, but must never reject one decoding accepts.
        """
        return True

    def shape_refusal(self, data: object) -> MalformedRecord:
        """Why fits_wire refused data; it states a refusal and never decides one."""
        return MalformedRecord(f"Expected {self.target}, received {type(data).__name__}")

    def fits_external(self, data: object) -> bool:
        """A sibling-aware external reader may accept more than the stored wire shape."""
        return any(self.external_decoders(data)) or self.fits_wire(data)

    def external_decoders(self, data: object) -> Iterable[ExternalDecoder]:
        return ()

    def __init_subclass__(cls) -> None:
        super(ValueDecoder, cls).__init_subclass__()
        ValueDecoder._forget_registered()

    @classmethod
    def from_annotation(cls, target: object, args: tuple[object, ...]) -> ValueDecoder[object]:
        return cls(target)

    @classmethod
    @cache
    def _decoder_tables(
        cls,
        pydantic_count: int,
    ) -> tuple[dict[object, type[ValueDecoder[object]]], dict[object, type[ValueDecoder[object]]]]:
        del pydantic_count
        by_origin: dict[object, type[ValueDecoder[object]]] = {}
        by_annotation: dict[object, type[ValueDecoder[object]]] = {}
        pending: list[type[ValueDecoder[object]]] = list(ValueDecoder.__subclasses__())
        ordered: list[type[ValueDecoder[object]]] = []
        while pending:
            sub = pending.pop(0)
            ordered.append(sub)
            pending.extend(sub.__subclasses__())
        for sub in ordered:
            parent_origins = {
                base.origins for base in sub.__bases__ if issubclass(base, ValueDecoder)
            }
            if sub.origins not in parent_origins:
                for origin in sub.origins:
                    by_origin[origin] = sub
            parent_annotations = {
                base.annotations for base in sub.__bases__ if issubclass(base, ValueDecoder)
            }
            if sub.annotations not in parent_annotations:
                for annotation in sub.annotations:
                    by_annotation[annotation] = sub
        for base_model in _pydantic_base_models():
            by_origin.setdefault(base_model, _PydanticDecoder)
        _register_pydantic_json_value(by_annotation)
        return by_origin, by_annotation

    @classmethod
    def registered_annotations(cls) -> Mapping[object, type[ValueDecoder[object]]]:
        return cls._decoder_tables(len(_pydantic_base_models()))[1]

    @classmethod
    def _forget_registered(cls) -> None:
        for attr in ("_decoder_tables", "_registered"):
            descriptor = vars(ValueDecoder).get(attr)
            if descriptor:
                descriptor.__func__.cache_clear()

    @classmethod
    @cache
    def _registered(cls, annotation: object) -> tuple[type[ValueDecoder[object]], ...]:
        by_origin, by_annotation = cls._decoder_tables(len(_pydantic_base_models()))
        matches: list[type[ValueDecoder[object]]] = []
        if annotation in by_annotation:
            matches.append(by_annotation[annotation])
        type_classes = _nominal_candidates(_is_type, annotation)
        declarations: tuple[object, ...] = (
            type_classes[0].__mro__ if type_classes else (annotation,)
        )
        for declaration in declarations:
            origin = get_origin(declaration) or declaration
            if origin in by_origin:
                matches.append(by_origin[origin])
        return tuple(matches)

    @classmethod
    def annotation_class(cls, annotation: object) -> type[ValueDecoder[object]]:
        matches = cls._registered(annotation)
        if not matches:
            raise KeyError(annotation)
        return matches[0]

    @classmethod
    def represented_class(cls, annotation: object) -> type[ValueDecoder[object]]:
        """A represented value with no registered decoder is a scalar of its representation;
        a declared record keeps its record fields as comparison content."""
        scalar: type[ValueDecoder[object]] = (
            _OpaqueRecordDecoder if is_dataclass(annotation) else _OpaqueDecoder
        )
        return next(iter(cls._registered(annotation)), scalar)

    def value_schema(self) -> dict[str, JsonValue]:
        """The compiled decoder owns target-dependent schema as well as conversion."""
        return self.schema()

    @classmethod
    def with_representation(
        cls,
        annotation: object,
        target: object,
        args: tuple[object, ...],
        representation: type[FieldRepresentation],
    ) -> ValueDecoder[object]:
        return representation.decoder(
            annotation,
            representation,
            cls.representation_plan(target, args, representation),
        )

    @classmethod
    def representation_plan(
        cls,
        target: object,
        args: tuple[object, ...],
        representation: type[FieldRepresentation],
    ) -> ValueDecoder[object]:
        return cls.from_annotation(target, args)

    @abstractmethod
    def decode(self, data: object) -> _ValT_co:
        """Decode raw wire input; callers enter through decode_bound."""
        ...

    @abstractmethod
    def encode(self, value: object) -> object: ...

    def encode_shared(self, value: object, encoding: ValueEncoding) -> object:
        """Custom representations and scalars keep their own encoding contract."""
        return encoding.literal(self.encode(value))

    def comparison(self, value: object) -> object:
        """The nominal value and its declaration-owned comparison content."""
        declaration = type(value)
        return (declaration.__module__, declaration.__qualname__, self.compared(value))

    def compared(self, value: object) -> object:
        return self.encode(value)

    def represented_comparison(self, represented: ValueDecoder[object], value: object) -> object:
        """A structure owns its comparison content; wire spellings do not."""
        return self.compared(value)

    def compile_comparison(self, compiled: set[object]) -> None:
        """Compile every decoder ``compared`` reaches, so a declaration with no codec
        owner refuses when its declarer is prepared, never inside an observation.
        Content compared by its own encoding reaches nothing further."""

    def compile_represented_comparison(self, compiled: set[object]) -> None:
        self.compile_comparison(compiled)

    def decode_external(self, data: object, record: Mapping[str, object]) -> _ValT_co:
        return self.decode_resolved(self._read_external(data, record))

    def _read_external(self, data: object, record: Mapping[str, object]) -> _ValT_co:
        for decode in self.external_decoders(data):
            return self.decode_resolved(decode(data, record))
        return self.decode_bound(data, record)

    def _is_accepted(self, value: object) -> TypeIs[_ValT_co]:
        return self.accepts_value(value) and self.satisfies_constraints(value)

    def decode_resolved(self, value: object) -> _ValT_co:
        if not self._is_accepted(value):
            raise MalformedRecord(f"Resolved value does not match {self.target}")
        return value

    def accepts_value(self, value: object) -> bool:
        target_cls = self.target
        return _is_type(target_cls) and isinstance(value, target_cls)

    def accepts_external_value(self, value: object) -> bool:
        """A structural container match does not validate its contents."""
        return False

    def encode_document(self, value: object) -> object:
        return self.encode(value)

    def _decode_document_body(self, data: object) -> _ValT_co:
        return self.decode(data)

    def decode_document(self, data: object) -> _ValT_co:
        decoded = self._decode_document_body(data)
        self._enforce_constraints(decoded)
        return decoded

    def decode_bound(self, data: object, context: Mapping[str, object]) -> _ValT_co:
        del context
        decoded = self.decode(data)
        self._enforce_constraints(decoded)
        return decoded

    def decode_array(
        self,
        data: list[object],
        container: Callable[[Iterable[_ValT_co]], C],
    ) -> C:
        return container(self.decode_bound(value, {}) for value in data)

    def encode_array(self, items: Iterable[object], encoding: ValueEncoding) -> list[object]:
        return [encoding.encode(self, item) for item in items]

    def decode_selected(
        self,
        data: object,
        selections: Mapping[tuple[type, str], object],
    ) -> _ValT_co:
        del selections
        return self.decode_bound(data, {})

    def decode_keys(
        self,
        data: object,
        keys: object,
        selections: Mapping[tuple[type, str], object],
    ) -> _ValT_co:
        del data, keys, selections
        raise TypeError("Selected keys require a mapping field")

    @property
    def editor_annotation(self) -> object:
        return str

    def encode_editor(self, value: object) -> JsonValue:
        encoded = FieldCodec.encode(value, self.target)
        return json.dumps(encoded)

    @boundary_decoder
    def decode_editor(self, value: object) -> object:
        return NullPresence.map_value(value, lambda raw: json.loads(_Utf8Ingress.to_text(raw)))

    def select_editor(self, unrestricted: EditorT, choices: EditorT) -> EditorT:
        del choices
        return unrestricted

    def editor_choices(self) -> tuple[tuple[str, object], ...]:
        raise TypeError("The declared decoder does not offer finite choices")

    def argument_options(self, argument: Argument) -> dict[str, object]:
        """argparse options for this annotation's command-line text."""
        return {}

    def argument_text(self, encoded: object) -> object:
        """The command-line spelling of an encoded value."""
        return encoded

    def argument_payload(self, text: object) -> object:
        """The payload value that command-line text spells."""
        return text


class _StringConstructorDecoder(ValueDecoder[_ValT_co]):
    """A value whose wire text spelling is also accepted at the Python constructor boundary."""

    __slots__ = ()

    def accept_python(self, value: object) -> object:
        if value.__class__ is str:
            return self.decode(value)
        return value


class _TextEditorDecoder(ValueDecoder[_ValT_co]):
    """Text values keep their wire spelling in an unrestricted editor."""

    __slots__ = ()

    def encode_editor(self, value: object) -> str:
        return str(self.encode(value))

    def decode_editor(self, value: object) -> object:
        return value


@dataclass(frozen=True, slots=True)
class _BaseRepresentedDecoder(ValueDecoder[_ValT_co]):
    """A declared representation capability; null without one decodes structurally."""

    representation: type[FieldRepresentation[_ValT_co]]
    structural: ValueDecoder[_ValT_co]

    def sql_checks(self, column: str, quote: Callable[[object], str]) -> tuple[str, ...]:
        return (
            *self.representation.sql_checks(column, quote),
            *self.wire_structure.sql_checks(column, quote),
        )

    @property
    def wire_structure(self) -> ValueDecoder[object]:
        return self.representation.wire_structure(self.structural)

    @property
    def accepts_null(self) -> bool:
        return self.wire_structure.accepts_null

    def field_paths(self, key: str, seen: set[type]) -> tuple[tuple[str, ...], ...]:
        return self.wire_structure.field_paths(key, seen)

    @boundary_decoder
    def fits_wire(self, data: object) -> bool:
        return self.representation.fits_wire_value(data, self.structural, self.wire_structure)

    def fits_external(self, data: object) -> bool:
        # The representation reads through its wire structure, so an external read takes
        # whatever that structure's external reader takes.
        return ValueDecoder.fits_external(self, data) or self.wire_structure.fits_external(data)

    def shape_refusal(self, data: object) -> MalformedRecord:
        return self.wire_structure.shape_refusal(data)

    def external_decoders(self, data: object) -> Iterable[ExternalDecoder]:
        return FieldCodec.external_decoders(self.representation)

    def argument_options(self, argument: Argument) -> dict[str, object]:
        return self.representation.argument_options(argument)

    def encode(self, value: object) -> object:
        rep: type[FieldRepresentation] = self.representation
        return NullPresence.map_value(value, rep.encode)

    def encode_shared(self, value: object, encoding: ValueEncoding) -> object:
        return NullPresence.map_value(
            value,
            lambda item: self.representation.encode_shared(item, encoding),
        )

    def accepts_value(self, value: object) -> bool:
        return self.structural.accepts_value(value)

    def accept_python(self, value: object) -> object:
        if not NullPresence.holds_value(value):
            return value
        return self.structural.accept_python(value)

    @boundary_decoder
    def decode(self, data: object) -> _ValT_co:
        return self.representation.decode_field(data, self.structural)


class _RepresentedDecoder(_BaseRepresentedDecoder[_ValT_co]):
    """A declared representation whose structure owns comparison semantics."""

    __slots__ = ()

    def compared(self, value: object) -> object:
        return self.structural.represented_comparison(self, value)

    def compile_comparison(self, compiled: set[object]) -> None:
        self.structural.compile_represented_comparison(compiled)


class _TextRepresentedDecoder(_RepresentedDecoder[_ValT_co], _TextEditorDecoder[_ValT_co]):
    """A declared text representation uses its spelling in the editor too."""

    __slots__ = ()


class _SingleFieldDecoder(_RepresentedDecoder[_ValT_co]):
    """The original field owns the editor as well as the whole wire value."""

    __slots__ = ()

    def _single_wire_field(self) -> DeclaredFieldPlan:
        rep: type[FieldRepresentation] = self.representation
        if not issubclass(rep, SingleValueEncoding):
            raise TypeError(f"Expected SingleValueEncoding, got {rep!r}")
        return rep.wire_field()

    @property
    def editor_annotation(self) -> object:
        return self._single_wire_field().value.editor_annotation

    def encode_editor(self, value: object) -> JsonValue:
        entry = self._single_wire_field()
        return entry.editor_default(entry.current(value))

    def decode_editor(self, value: object) -> object:
        return self._single_wire_field().editor_payload(value)


@dataclass(frozen=True, slots=True)
class _NominalTextDecoder(
    _StringConstructorDecoder[_StrT], _BaseRepresentedDecoder[_StrT], _TextEditorDecoder[_StrT]
):
    """The field owns the decoded kind; its inherited spelling owns wire text and comparison."""

    structural: _ScalarDecoder[_StrT, type[_StrT]]

    def decode(self, data: object) -> _StrT:
        return self.structural.target(_BaseRepresentedDecoder.decode(self, data))

    def encode(self, value: object) -> object:
        rep: type[FieldRepresentation] = self.representation
        encoded = rep.encode(value)
        target = self.structural.target
        if not isinstance(value, target):
            raise MalformedRecord(f"Expected {target}, received {value.__class__.__name__}")
        return encoded


class FieldRepresentation(MroDispatch, ABC, JsonSchemaOwner, Generic[_RepT]):
    """A field capability, declared as ``Annotated[ValueType, Representation]``.

    Private transports can declare captures without permitting those objects in
    ordinary JSON. All record structure remains owned by FieldCodec.
    """

    field_plan: ClassVar[type[FieldPlan]] = DeclaredFieldPlan
    decoder: ClassVar[type[_BaseRepresentedDecoder[object]]] = _RepresentedDecoder

    @classmethod
    def sql_checks(cls, column: str, quote: Callable[[object], str]) -> tuple[str, ...]:
        """Constraints on a stored column, already quoted by its SQL owner."""
        return ()

    @classmethod
    def for_value(cls, value: object) -> type[FieldRepresentation]:
        return cls

    @classmethod
    def project_view(
        cls, value: object, view: type[ViewExclusion], annotation: object
    ) -> JsonValue:
        return FieldCodec.encode(value, annotation)

    @classmethod
    def producer_owners(cls) -> tuple[type[FieldRepresentation], ...]:
        return tuple(parent for parent in cls.__mro__ if issubclass(parent, FieldRepresentation))

    @classmethod
    def decoder_for(cls, annotation: object, target: object) -> ValueDecoder[object]:
        owner = ValueDecoder.represented_class(target)
        return owner.with_representation(annotation, target, get_args(target), cls)

    @classmethod
    def filter_schema_constraints(cls, constraints: tuple[object, ...]) -> tuple[object, ...]:
        return _RepresentedConstraintFilter.keep(constraints)

    @classmethod
    def schema_for(cls, annotation: object) -> dict[str, JsonValue]:
        schema = cls.schema()
        if type(None) in get_args(annotation):
            return FieldCodec.alternatives_schema("anyOf", [schema, {"type": "null"}])
        return schema

    @classmethod
    def wire_structure(cls, structural: ValueDecoder[object]) -> ValueDecoder[object]:
        return structural

    @classmethod
    @boundary_decoder
    def fits_wire_value(
        cls,
        data: object,
        structural: ValueDecoder[object],
        wire_structure: ValueDecoder[object],
    ) -> bool:
        return (
            wire_structure.fits_wire(data)
            if NullPresence.holds_value(data)
            else structural.fits_wire(data)
        )

    @classmethod
    def decode_field(cls, data: object, structural: ValueDecoder[_RepT]) -> _RepT:
        handler: Callable[[object, ValueDecoder[_RepT]], _RepT] = cls.handler_for(type(data))
        try:
            return handler(data, structural)
        except MalformedRecord:
            raise
        except ValueError as error:
            raise MalformedRecord(f"Invalid {cls.__name__}: {error}") from error

    @handles(type(None))
    @classmethod
    def decode_null(cls, data: object, structural: ValueDecoder[_RepT]) -> _RepT:
        return structural.decode_bound(data, {})

    @handles(object)
    @classmethod
    def decode_value(cls, data: object, structural: ValueDecoder[_RepT]) -> _RepT:
        return cls.decode(data)

    @classmethod
    @abstractmethod
    def encode(cls, value: _RepT) -> object: ...

    @classmethod
    def encode_shared(cls, value: Never, encoding: ValueEncoding) -> object:
        rep: type[FieldRepresentation] = cls
        return encoding.literal(rep.encode(value))

    @classmethod
    @abstractmethod
    def decode(cls, value: object) -> _RepT: ...

    @classmethod
    def argument_options(cls, argument: Argument) -> dict[str, object]:
        """argparse options for this representation's command-line text."""
        return {}

    @classmethod
    def stored_as_text(cls) -> bool:
        """Whether SQLite stores this field representation as TEXT."""
        return False

    @classmethod
    def inlined_wire_type(cls) -> bool:
        """Whether this representation supplies an alternate inline wire record."""
        return False

    @classmethod
    def wire_record(cls) -> type:
        """Return the inline wire record type when ``inlined_wire_type()`` holds."""
        raise TypeError(f"{cls.__name__} declares no inline wire record")

    @classmethod
    def inlined_wire_record(cls) -> type:
        """Return ``cls.wire_record()``."""
        return cls.wire_record()

    @classmethod
    def project_record_value(
        cls,
        current: object,
        view: type[ViewExclusion],
        entry: FieldPlan,
    ) -> JsonValue:
        """Project a record field value for the requested view using this representation."""
        return cls.project_view(current, view, entry.annotation)


class StructuralRepresentation(FieldRepresentation[object]):
    """The value has no representation codec, so FieldCodec handles its structure."""

    @classmethod
    def filter_schema_constraints(cls, constraints: tuple[object, ...]) -> tuple[object, ...]:
        return constraints

    @classmethod
    def for_value(cls, value: object) -> type[FieldRepresentation]:
        declared: object = type(value)
        return FieldCodec.representation(declared)[1]

    @classmethod
    def project_view(
        cls, value: object, view: type[ViewExclusion], annotation: object
    ) -> JsonValue:
        return FieldCodec._project_structure(value, view, annotation)

    @classmethod
    def producer_owners(cls) -> tuple[type[FieldRepresentation], ...]:
        return ()

    @classmethod
    def decoder_for(cls, annotation: object, target: object) -> ValueDecoder[object]:
        return _structural_decoder(target)

    @classmethod
    def schema_for(cls, annotation: object) -> dict[str, JsonValue]:
        return _structural_decoder(annotation).value_schema()

    @classmethod
    def project_record_value(
        cls,
        current: object,
        view: type[ViewExclusion],
        entry: FieldPlan,
    ) -> JsonValue:
        if _is_unboxed_json_scalar(current):
            return current
        return cls.for_value(current).project_view(current, view, entry.annotation)


class AcceptsNull(FieldRepresentation[_RepT]):
    """Null is this representation's input, not the structural target's."""

    @classmethod
    @boundary_decoder
    def fits_wire_value(
        cls,
        data: object,
        structural: ValueDecoder[object],
        wire_structure: ValueDecoder[object],
    ) -> bool:
        del structural
        return not NullPresence.holds_value(data) or wire_structure.fits_wire(data)

    @handles(type(None))
    @classmethod
    def decode_null(cls, data: object, structural: ValueDecoder[_RepT]) -> _RepT:
        return cls.decode_value(data, structural)


@runtime_checkable
class WiredValue(Protocol):
    def to_wire(self) -> object: ...


class WireForm(FieldRepresentation[object]):
    """A value shown in its own wire form; a read-only result's field is never decoded."""

    @classmethod
    def encode(cls, value: Never) -> object:
        if not isinstance(value, WiredValue):
            raise TypeError(f"Expected WiredValue, got {value.__class__.__name__}")
        return value.to_wire()

    @classmethod
    def decode(cls, value: object) -> object:
        raise TypeError("A read-only wire form is not decoded")


class WireValue(WireForm, Generic[_WireT]):
    """A value supplies its representation to the single field boundary."""

    __slots__ = ()

    @classmethod
    def encode(cls, value: Never) -> object:
        if not isinstance(value, WiredValue):
            raise TypeError(f"Expected WiredValue, got {value.__class__.__name__}")
        return FieldCodec.encode(value.to_wire())

    @classmethod
    def representation(cls) -> type[FieldRepresentation]:
        return cls

    @abstractmethod
    def to_wire(self) -> JsonValue: ...

    @classmethod
    @abstractmethod
    def from_wire(cls, data: _WireT) -> Self: ...

    @classmethod
    def decode(cls, value: object) -> WireValue:
        wire_cls: type[WireValue] = cls
        return wire_cls.from_wire(FieldCodec.encode(value))


class StrWireStructure(FieldRepresentation[_RepT]):
    """A representation whose external wire structure is a plain string."""

    __slots__ = ()

    @classmethod
    def wire_structure(cls, structural: ValueDecoder[object]) -> ValueDecoder[object]:
        return compile_decoder(str)


class ExternalWireValue(ExternalField, WireValue[JsonValue]):
    """An external field whose decoding delegates directly to ``from_wire``."""

    __slots__ = ()

    @classmethod
    def decode_external_value(cls, value: object, record: Mapping[str, object]) -> Self:
        del record
        return cls.from_wire(FieldCodec.encode(value))


class TextWireValue(JsonString, WireValue[str]):
    """A string-backed wire value exposing its ``text`` attribute directly on the wire."""

    __slots__ = ()
    text: str

    def to_wire(self) -> str:
        return self.text


class PydanticWireValue(WireValue[object]):
    if TYPE_CHECKING:

        def model_dump(
            self,
            *,
            mode: str = "python",
            by_alias: bool = False,
            exclude_none: bool = False,
        ) -> dict[str, JsonValue]: ...

        @classmethod
        def model_validate(cls, obj: object) -> Self: ...


    """A Pydantic model that serializes to JSON-compatible wire data via ``model_dump``."""

    __slots__ = ()

    def to_wire(self) -> dict[str, JsonValue]:
        return self.model_dump(mode="json")

    @classmethod
    def from_wire(cls, data: object) -> Self:
        return cls.model_validate(data)


class NullWireValue(WireValue[None]):
    __slots__ = ()

    def to_wire(self) -> None:
        return None


class RecordWireValue(WireValue[dict[str, JsonValue]]):
    """A dataclass wire value whose wire representation is ``FieldCodec.encode_record(self)``."""

    __slots__ = ()

    def to_wire(self) -> dict[str, JsonValue]:
        return FieldCodec.encode_record(self)


def _to_wire_ingress(value: object) -> object:
    """Convert in-memory Python containers and declared values to canonical wire input."""
    try:
        return _UndeclaredWireEncoder.encode_value(value)
    except (TypeError, ValueError) as error:
        raise MalformedRecord(str(error)) from error


class ExternalJsonShape(FieldRepresentation[_RepT]):
    """Decode the external shape directly, without revalidating each subtree."""

    @handles(object)
    @classmethod
    def decode_value(cls, data: object, structural: ValueDecoder[_RepT]) -> _RepT:
        return cls.from_wire(data)

    @classmethod
    @abstractmethod
    def from_wire(cls, data: object) -> _RepT: ...

    @classmethod
    def _pydantic_validate(cls, value: object) -> object:
        if cls in type(value).__mro__:
            return value
        try:
            return FieldCodec.decode(cls, _to_wire_ingress(value))
        except TypeError as error:
            raise MalformedRecord(str(error)) from error

    @classmethod
    def __get_pydantic_core_schema__(
        cls, _source: object, _handler: GetCoreSchemaHandler
    ) -> CoreSchema:
        core_schema = importlib.import_module("pydantic_core").core_schema
        return core_schema.no_info_plain_validator_function(
            cls._pydantic_validate,
            serialization=core_schema.plain_serializer_function_ser_schema(
                cls.encode,
                when_used="json",
            ),
        )

    @classmethod
    def __get_pydantic_json_schema__(
        cls, _core_schema: CoreSchema, handler: GenerateJsonSchemaHandler
    ) -> dict[str, JsonValue]:
        del _core_schema
        root, local_defs = SchemaDefinitions.build_isolated_parts(lambda: _build_value_schema(cls))
        if not local_defs:
            return root
        generator = handler.generate_json_schema
        remapped: dict[str, str] = {}
        def_keys: dict[str, DefsRef] = {}
        for key in local_defs:
            defs_ref, ref_schema = generator.get_cache_defs_ref_schema(
                CoreRef(f"{cls.__module__}.{cls.__qualname__}.{key}:0")
            )
            def_keys[key] = defs_ref
            remapped[f"#/$defs/{key}"] = str(ref_schema["$ref"])
        for key, raw_def in local_defs.items():
            generator.definitions[def_keys[key]] = _SchemaNodeResolver.resolve_record(
                raw_def, {}, remapped
            )
        return _SchemaNodeResolver.resolve_record(root, {}, remapped)


class SingleValueEncoding(WireValue[JsonValue]):
    """Encode one declared field as the whole wire value."""

    @classmethod
    def encode(cls, value: Never) -> object:
        if not isinstance(value, WiredValue):
            raise TypeError(f"Expected WiredValue, got {value.__class__.__name__}")
        return value.to_wire()

    @classmethod
    def wire_field(cls) -> DeclaredFieldPlan:
        (entry,) = (
            item
            for item in FieldCodec._record_plan(cls).fields
            if isinstance(item, DeclaredFieldPlan)
        )
        return entry

    def to_wire(self) -> JsonValue:
        entry = self.wire_field()
        return _validate_json_value(
            FieldCodec.encode_document(entry.current(self), entry.annotation)
        )


class SingleFieldValue(ExternalJsonShape[object], SingleValueEncoding):
    """One declared field is the whole wire value, not an object envelope."""

    decoder = _SingleFieldDecoder

    @classmethod
    def wire_structure(cls, structural: ValueDecoder[object]) -> ValueDecoder[object]:
        del structural
        return cls.wire_field().value

    @classmethod
    def from_wire(cls, data: object) -> Self:
        entry = cls.wire_field()
        return cls(**{entry.name: FieldCodec.decode_document(entry.annotation, data)})  # type: ignore[call-arg]

    @classmethod
    def schema(cls) -> dict[str, JsonValue]:
        return FieldCodec.value_schema(cls.wire_field().annotation)

    @classmethod
    def argument_options(cls, argument: Argument) -> dict[str, object]:
        return compile_decoder(cls.wire_field().annotation).argument_options(argument)


class DeclaredWireType(ExternalJsonShape[object], WireValue[JsonValue]):
    """A member whose whole wire value is one declared JSON type, converted by its own
    from_wire and to_wire."""

    wire_type: ClassVar[object]

    @classmethod
    def wire_structure(cls, structural: ValueDecoder[object]) -> ValueDecoder[object]:
        del structural
        return compile_decoder(cls.wire_type)

    @classmethod
    def schema(cls) -> dict[str, JsonValue]:
        return FieldCodec.value_schema(cls.wire_type)


class MemberUnion(ExternalJsonShape[object], WireValue[JsonValue]):
    """A wire value that is whichever of its members it holds; the decoder, its decoding and
    its schema all derive from that member set."""

    __slots__ = ()

    @classmethod
    def project_view(
        cls, value: object, view: type[ViewExclusion], annotation: object
    ) -> JsonValue:
        return RepresentedProjection.of(value, view, annotation)

    @classmethod
    @abstractmethod
    def union_members(cls) -> tuple[type, ...]:
        """The members this union decodes into."""

    @classmethod
    def union_decoder(cls) -> UnionDecoder[object]:
        return UnionDecoder.for_members(cls.union_members())

    @classmethod
    def wire_structure(cls, structural: ValueDecoder[object]) -> ValueDecoder[object]:
        del structural
        return cls.union_decoder()

    @classmethod
    def from_wire(cls, data: object) -> Self:
        decoded = cls.union_decoder().decode_bound(data, {})
        if not isinstance(decoded, cls):
            raise MalformedRecord(f"Expected {cls.__name__}, received {decoded.__class__.__name__}")
        return decoded

    @classmethod
    def schema(cls) -> dict[str, JsonValue]:
        return FieldCodec.value_schema(cls.union_decoder().target)


class DeclaredError(ExternalJsonShape[object], WireValue[JsonValue], Exception):
    __slots__ = ()
    wire_type: ClassVar[object] = tuple[str]

    @classmethod
    def wire_structure(cls, structural: ValueDecoder[object]) -> ValueDecoder[object]:
        del structural
        return compile_decoder(cls.wire_type)

    @classmethod
    def schema(cls) -> dict[str, JsonValue]:
        return FieldCodec.value_schema(cls.wire_type)

    @classmethod
    def declared_by_name(cls) -> dict[str, type[DeclaredError]]:
        found: dict[str, type[DeclaredError]] = {}
        pending = list(DeclaredError.__subclasses__())
        while pending:
            sub = pending.pop()
            found[f"{sub.__module__}.{sub.__qualname__}"] = sub
            pending.extend(sub.__subclasses__())
        return found

    def to_wire(self) -> JsonValue:
        return FieldCodec.encode(self.args, self.wire_type)

    @classmethod
    def from_wire(cls, data: object) -> Self:
        error = cls.__new__(cls)
        BaseException.__init__(
            error,
            *_nominal_require(
                _is_tuple,
                FieldCodec.decode(cls.wire_type, data),
                lambda raw: MalformedRecord(
                    f"Expected error args tuple, received {raw.__class__.__name__}"
                ),
            ),
        )
        return error


class SubclassUnion(UntaggedRecords, DeclaredFamily, AcceptsNull[object], MemberUnion):
    """An untagged wire family; each union declares its own root with affix=""."""

    @classmethod
    def fits_wire_value(
        cls,
        data: object,
        structural: ValueDecoder[object],
        wire_structure: ValueDecoder[object],
    ) -> bool:
        return wire_structure.fits_wire(data)

    @classmethod
    def union_members(cls) -> tuple[type, ...]:
        return cls.members_with(cls)

    @classmethod
    def argument_options(cls, argument: Argument) -> dict[str, object]:
        """The union root offers its members' choices; a member offers only its own."""
        if cls.family_root is not cls:
            return super().argument_options(argument)
        return cls.union_decoder().argument_options(argument)


class TaggedUnion(SubclassUnion):
    """A family whose members cross the wire as tagged records, each carrying its kind."""

    @classmethod
    def decodes_tagged_records(cls) -> bool:
        return True

    @classmethod
    def _from_tagged_wire(cls, data: Mapping[str, object]) -> Self:
        return super().from_wire(data)

    @classmethod
    def from_wire(cls, data: object) -> Self:
        if _is_dict(data) and cls.family_discriminator in data:
            family = cls
            member = _declared_member(family, data[cls.family_discriminator])
            return member._from_tagged_wire(data)
        return super().from_wire(data)


class PresentMember:
    """A provided member contributes itself to an optional member sequence."""

    def present(self) -> tuple[Self]:
        return (self,)

    def require_present(self) -> Self:
        return self

    def require_absent(
        self, reason: str = "A value was supplied where absence is required."
    ) -> None:
        raise ValueError(reason)


class NullMember(AcceptsNull[object], ExternalField, ExternalJsonShape[object], NullWireValue):
    @classmethod
    def decode_external_value(cls, value: object, record: Mapping[str, object]) -> Self:
        del record
        return cls.from_wire(value)

    def present(self) -> tuple[()]:
        return ()

    def require_present(self) -> Never:
        raise ValueError("A required value is absent.")

    def require_absent(self, reason: str = "") -> None:
        del reason

    @classmethod
    def wire_structure(cls, structural: ValueDecoder[object]) -> ValueDecoder[object]:
        del structural
        return compile_decoder(type(None))

    @classmethod
    def from_wire(cls, data: object) -> Self:
        FieldCodec.decode(type(None), data)
        return cls()

    @classmethod
    def schema(cls) -> dict[str, JsonValue]:
        return FieldCodec.value_schema(type(None))


class NullPresence(MroDispatch):
    @classmethod
    def holds_value(cls, value: object) -> bool:
        return bool(cls.handler_for(value.__class__)(value))

    @classmethod
    def map_value(cls, value: object, transform: Callable[[object], object]) -> object:
        return transform(value) if cls.holds_value(value) else None

    @handles(type(None))
    @staticmethod
    def none_value(value: None) -> bool:
        del value
        return False

    @handles(NullWireValue)
    @staticmethod
    def null_wire_value(value: NullWireValue) -> bool:
        del value
        return False

    @handles(object)
    @staticmethod
    def ordinary(value: object) -> bool:
        del value
        return True


class OmittedWireValue:
    """An omitted wire-field sentinel, distinct from JSON ``null``, ``false``, and ``0``."""

    __slots__ = ()

    def __copy__(self) -> Self:
        return self

    def __deepcopy__(self, memo: object) -> Self:
        del memo
        return self

    @classmethod
    def __get_pydantic_core_schema__(
        cls,
        source_type: object,
        handler: GetCoreSchemaHandler,
    ) -> CoreSchema:
        del source_type, handler
        core_schema = sys.modules["pydantic_core"].core_schema

        return core_schema.is_instance_schema(cls)

    @classmethod
    def __get_pydantic_json_schema__(
        cls,
        schema: CoreSchema,
        handler: object,
    ) -> dict[str, JsonValue]:
        del schema, handler
        return {"not": {}}


class OmittedPresence(MroDispatch):
    @classmethod
    def is_omitted(cls, value: object) -> bool:
        return bool(cls.handler_for(value.__class__)(value))

    @handles(OmittedWireValue)
    @staticmethod
    def omitted_wire_value(value: OmittedWireValue) -> bool:
        del value
        return True

    @handles(object)
    @staticmethod
    def ordinary(value: object) -> bool:
        del value
        return False


class RecordTag(MroDispatch):
    """The family owns its tag; an ordinary record has none."""

    @classmethod
    def of(cls, value: object) -> dict[str, str]:
        return cls.handler_for(value.__class__)(value)

    @handles(DeclaredFamily)
    @staticmethod
    def family(value: DeclaredFamily) -> dict[str, str]:
        return value.record_tag()

    @handles(object)
    @staticmethod
    def ordinary(value: object) -> dict[str, str]:
        return {}


class RecordMember(ExternalJsonShape, RecordWireValue):
    """A wire union's record case uses the declared record codec."""

    @classmethod
    def encode(cls, value: Never) -> object:
        return FieldCodec.encode_record(value)

    @classmethod
    def encode_shared(cls, value: Never, encoding: ValueEncoding) -> object:
        return encoding.literal(cls.encode(value))

    @classmethod
    def project_view(
        cls, value: object, view: type[ViewExclusion], annotation: object
    ) -> JsonValue:
        return FieldCodec._project_record(value, view)

    @classmethod
    def wire_structure(cls, structural: ValueDecoder[object]) -> ValueDecoder[object]:
        del structural
        return _member_decoders[cls]

    @classmethod
    def from_wire(cls, data: object) -> Self:
        return FieldCodec.decode_record(cls, data)

    @classmethod
    def schema(cls) -> dict[str, JsonValue]:
        return FieldCodec.record_schema(cls)


_CONSTRUCTOR_ARGUMENT_PLANS: WeakKeyDictionary[
    type[DeclaredRecord], tuple[tuple[FieldPlan, ...], Mapping[str, FieldPlan]]
] = WeakKeyDictionary()


def _constructor_argument_plans(
    record: type[DeclaredRecord],
) -> tuple[tuple[FieldPlan, ...], Mapping[str, FieldPlan]]:
    if record not in _CONSTRUCTOR_ARGUMENT_PLANS:
        declarations = FieldCodec._record_plan(record).declarations
        by_name = {plan.name: plan for plan in declarations}
        positional = tuple(plan for plan in declarations if plan.positional_init)
        _CONSTRUCTOR_ARGUMENT_PLANS[record] = (positional, types.MappingProxyType(by_name))
    return _CONSTRUCTOR_ARGUMENT_PLANS[record]


_NORMALIZED_RECORD_INITS: WeakSet[type] = WeakSet()


def _install_normalized_record_init(record_cls: type[DeclaredRecord]) -> None:
    if record_cls in _NORMALIZED_RECORD_INITS or not is_dataclass(record_cls):
        return
    raw_init = record_cls.__init__

    def _normalized_init(self: DeclaredRecord, *args: object, **kwargs: object) -> None:
        positional, by_name = _constructor_argument_plans(self.__class__)
        normalized_args = (
            *(
                plan.accept_python_argument(arg)
                for plan, arg in zip(positional, args, strict=False)
            ),
            *args[len(positional) :],
        )
        normalized_kwargs = {
            key: (by_name[key].accept_python_argument(val) if key in by_name else val)
            for key, val in kwargs.items()
        }
        raw_init(self, *normalized_args, **normalized_kwargs)

    record_cls.__init__ = _normalized_init  # type: ignore[method-assign]
    _NORMALIZED_RECORD_INITS.add(record_cls)


def _decode_wire_record(
    target: type[T],
    payload: object,
    *,
    require_all_fields: bool = False,
) -> T:
    normalized = _to_wire_ingress(payload)
    if require_all_fields:
        mapping = _require_record_object(normalized)
        plan = FieldCodec._record_plan(target)
        missing = sorted(plan.accepted_keys - mapping.keys())
        if missing:
            raise MalformedRecord(
                f"Missing required wire fields for {target.__name__}: {', '.join(missing)}"
            )
    return FieldCodec.decode_record(target, normalized)


class DeclaredRecord(RecordMember):
    """Nominal dataclass base deriving constructor validation, FieldCodec wire encoding,
    JSON Schema, and optional Pydantic v2 integration directly from field annotations."""

    __slots__ = ()
    _post_validate_hooks: ClassVar[tuple[Callable[..., None], ...]] = ()

    def __init_subclass__(cls, **kwargs: object) -> None:
        super().__init_subclass__(**kwargs)
        hooks = list(cls._post_validate_hooks)
        own_post_init: Callable[..., None] = cls.__post_init__
        if own_post_init is not DeclaredRecord.__post_init__:
            if own_post_init not in hooks:
                hooks.append(own_post_init)
            cls.__post_init__ = DeclaredRecord.__post_init__  # type: ignore[method-assign]
        cls._post_validate_hooks = tuple(hooks)

    def __new__(cls, *args: object, **kwargs: object) -> Self:
        del args, kwargs
        _install_normalized_record_init(cls)
        return object.__new__(cls)

    def __post_init__(self) -> None:
        validate_annotated_dataclass(self)
        for hook in type(self)._post_validate_hooks:
            hook(self)

    @classmethod
    def decode_wire(cls, payload: object, *, require_all_fields: bool = False) -> Self:
        return _decode_wire_record(cls, payload, require_all_fields=require_all_fields)

    def to_wire_dict(self) -> dict[str, JsonValue]:
        """Encode this record nominally into a JSON-compatible dictionary."""
        from .field_codec import FieldCodec

        return FieldCodec.encode_record(self)

    def to_json_bytes(self, *, allow_nan: bool = False) -> bytes:
        """Encode this record nominally into compact UTF-8 JSON bytes."""
        from .field_codec import FieldCodec

        return FieldCodec.compact(FieldCodec.encode(self, type(self)), allow_nan=allow_nan).encode(
            "utf-8"
        )

    @classmethod
    def from_json_bytes(cls, raw: str | bytes) -> Self:
        """Parse and decode ``raw`` JSON bytes/text nominally into ``cls``."""
        from .field_codec import FieldCodec

        return FieldCodec.decode(cls, FieldCodec.parse(raw))

    def write_json(self, path: Path, *, allow_nan: bool = False) -> Path:
        """Persist compact nominal JSON for this record to ``path``."""
        path.write_bytes(self.to_json_bytes(allow_nan=allow_nan))
        return path

    @classmethod
    def read_json(cls, path: Path) -> Self:
        """Read and nominally decode ``cls`` from ``path``."""
        return cls.from_json_bytes(path.read_bytes())


class _SharedDecodingDispatch(MroDispatch):
    @classmethod
    def read(
        cls,
        reading: SharedValueDecoding | None,
        declaration: type[FrozenRecordMember],
        data: object,
    ) -> object:
        return cls.handler_for(reading.__class__)(reading, declaration, data)

    @handles(type(None))
    @staticmethod
    def unshared(
        reading: None,
        declaration: type[FrozenRecordMember],
        data: object,
    ) -> object:
        del reading
        return declaration.from_wire(data)

    @handles(SharedValueDecoding)
    @staticmethod
    def shared(
        reading: SharedValueDecoding,
        declaration: type[FrozenRecordMember],
        data: object,
    ) -> object:
        return reading.decode(declaration, data)


class FrozenRecordMember(RecordMember):
    """A record declaring immutable wire fields can share those values between copies.

    Its copy protocol must retain all occurrence fields and detach derived mutable state.
    Mutable records retain SharedRecordMember's deep-copy contract.
    """

    def __deepcopy__(self, memo: dict[int, object]) -> Self:
        """Mutable and frozen reads share the native copy protocol; only this leaf differs."""
        dup = copy(self)
        if is_dataclass(self) and "__setattr__" not in vars(self.__class__):
            memo[id(self)] = dup
            for member_field in fields(self):
                dup.__dict__[member_field.name] = deepcopy(self.__dict__[member_field.name], memo)
        return dup

    def detached(self) -> Self:
        return deepcopy(self)

    @handles(object)
    @classmethod
    def decode_value(cls, data: object, structural: ValueDecoder[object]) -> object:
        del structural
        return _SharedDecodingDispatch.read(SharedValueDecoding.current.get(), cls, data)


class TaggedRecordMember(RecordMember):
    """A record member whose wire shape retains its declared family selector."""

    @classmethod
    def schema(cls) -> dict[str, JsonValue]:
        """Describe the nominal family shape, including its selector."""
        return StructuralRepresentation.schema_for(cls)

    @classmethod
    def wire_structure(cls, structural: ValueDecoder[object]) -> ValueDecoder[object]:
        return structural

    @classmethod
    def _from_tagged_wire(cls, data: Mapping[str, object]) -> Self:
        return cls.from_wire(data)

    @classmethod
    def from_wire(cls, data: object) -> Self:
        decoded = _structural_decoder(cls).decode(data)
        if not isinstance(decoded, cls):
            raise MalformedRecord(f"Expected {cls.__name__}, received {decoded.__class__.__name__}")
        return decoded


class RepresentedProjection(MroDispatch):
    """A represented value's view: its wire encoding, unless its record is its wire form."""

    @classmethod
    def of(cls, value: object, view: type[ViewExclusion], annotation: object) -> JsonValue:
        return cls.handler_for(value.__class__)(value, view, annotation)

    @handles(RecordMember)
    @staticmethod
    def record(value: RecordMember, view: type[ViewExclusion], annotation: object) -> JsonValue:
        return FieldCodec._project_record(value, view)

    @handles(object)
    @staticmethod
    def encoded(value: object, view: type[ViewExclusion], annotation: object) -> JsonValue:
        return FieldCodec.encode(value, annotation)


class JsonShapeMember(FamilyMember):
    """Concrete member opting in to untagged JSON shape ingress within a JsonShapeFamily."""

    @classmethod
    def from_json_value(cls, value: Never) -> object:
        return cls(value=value)  # type: ignore[call-arg]

    def __init_subclass__(cls, **options: object) -> None:
        super().__init_subclass__(**options)
        if not _is_family_class(cls):
            return
        member_key = cls.selection_key()
        if not member_key:
            return
        if not issubclass(cls, JsonShapeFamily):
            raise TypeError(f"{cls.__name__} must inherit a JsonShapeFamily")
        cls._register_json_shape_owner(cls)


class JsonShapeFamily(AcceptsNull[object], ExternalJsonShape[object], SingleValueEncoding):
    """Untagged external JSON enters one declaration-owned value family."""

    _owners_by_family: ClassVar[
        WeakKeyDictionary[type, dict[type, tuple[type[JsonShapeMember], object]]]
    ] = WeakKeyDictionary()

    @classmethod
    def _family_owners(cls) -> dict[type, tuple[type[JsonShapeMember], object]]:
        return JsonShapeFamily._owners_by_family.setdefault(cls, {})

    @classmethod
    def _register_json_shape_owner(cls, member: type[JsonShapeMember]) -> None:
        shape, annotation = cls._json_shape()
        owners = [
            base
            for base in cls.__mro__
            if issubclass(base, JsonShapeFamily) and base is not JsonShapeFamily
        ]
        for base in owners:
            owned = base._family_owners()
            if shape in owned and owned[shape][0].selection_key() != member.selection_key():
                raise TypeError(f"Two {base.__name__} owners for {shape.__name__}")
        for base in owners:
            base._family_owners()[shape] = (member, annotation)

    def __init_subclass__(cls, **options: object) -> None:
        super().__init_subclass__(**options)
        if JsonShapeFamily in cls.__bases__ and not _is_family_class(cls):
            raise TypeError("A JSON shape family requires a declared family")
        cls._family_owners()

    @classmethod
    def _json_shape(cls) -> tuple[type, object]:
        hints = {
            name: hint
            for name, hint in FieldCodec._types(cls).items()
            if hint is not ClassVar and get_origin(hint) is not ClassVar
        }
        if tuple(hints) != ("value",):
            raise TypeError("A JSON shape must declare one value field")
        annotation = next(iter(hints.values()))
        raw_shape = get_origin(annotation) or annotation
        if raw_shape in (tuple, frozenset):
            raw_shape = list
        shape_classes = _nominal_candidates(_is_type, raw_shape)
        if not shape_classes:
            raise TypeError(f"Unsupported JSON shape declaration: {cls.__name__}")
        shape = shape_classes[0]
        for base in shape.__mro__:
            if base in (dict, list, str, int, float, bool, type(None)):
                return base, annotation
        raise TypeError(f"Unsupported JSON shape declaration: {cls.__name__}")

    @classmethod
    def from_wire(cls, data: object) -> Self:
        owners = cls._family_owners()
        try:
            member, annotation = owners[data.__class__]
        except KeyError:
            raise MalformedRecord(
                f"Expected one {cls.__name__} owner for {data.__class__.__name__}"
            ) from None
        result = member.from_json_value(FieldCodec.decode(annotation, data))
        if not isinstance(result, cls):
            raise TypeError("A JSON shape factory must return its own family")
        return result

    @classmethod
    def wire_structure(cls, structural: ValueDecoder[object]) -> ValueDecoder[object]:
        del structural
        owned = tuple(annotation for _, annotation in cls._family_owners().values())
        return compile_decoder(Union[owned])  # type: ignore[valid-type]

    @classmethod
    def schema(cls) -> dict[str, JsonValue]:
        alternatives = [
            FieldCodec.value_schema(annotation) for _, annotation in cls._family_owners().values()
        ]
        return FieldCodec.alternatives_schema("anyOf", alternatives)


class TextRepresentation(StrWireStructure[_RepT]):
    """External text scalars share strict decoding at the canonical boundary.

    Its schema names the representation, so text with no declared spelling never shares a stored
    form with plain ``str`` or with another representation; SpelledText declares one.
    """

    decoder: ClassVar[type[_BaseRepresentedDecoder[object]]] = _TextRepresentedDecoder

    @classmethod
    def sql_checks(cls, column: str, quote: Callable[[object], str]) -> tuple[str, ...]:
        return (f"{column} IS NULL OR typeof({column}) = 'text'",)

    @classmethod
    def decode(cls, value: object) -> _RepT:
        with MalformedRecord.refusing(f"Invalid {cls.__name__}"):
            return cls.from_text(FieldCodec.decode(str, value))

    @classmethod
    @abstractmethod
    def from_text(cls, value: str) -> _RepT: ...

    @classmethod
    def text_form(cls) -> type[TextRepresentation]:
        return cls

    @classmethod
    def schema(cls) -> dict[str, JsonValue]:
        form = cls.text_form()
        return {"type": "string", "description": f"{form.__module__}.{form.__qualname__} text"}

    @classmethod
    def stored_as_text(cls) -> bool:
        return True


class ValidatedScalar(FieldRepresentation[object]):
    """The wire scalar is the decoded value, validated identically in both directions."""

    @classmethod
    def encode(cls, value: object) -> object:
        return cls.decode(value)


class SpelledText(TextRepresentation[str], ValidatedScalar):
    """Text with one declared spelling: what decoding accepts and what its schema reports."""

    spelling: ClassVar[re.Pattern[str]]

    @classmethod
    def spells(cls, value: str) -> bool:
        return bool(cls.spelling.fullmatch(value))

    @classmethod
    def from_text(cls, value: str) -> str:
        if not cls.spells(value):
            raise MalformedRecord(f"{cls.__name__} is spelled {cls.spelling.pattern}")
        return value

    @classmethod
    def command_line(cls, text: str) -> str:
        try:
            return cls.from_text(text)
        except MalformedRecord as error:
            raise argparse.ArgumentTypeError(f"{text!r}: {error}") from error

    @classmethod
    def argument_options(cls, argument: Argument) -> dict[str, object]:
        return {"type": cls.command_line}

    @classmethod
    def anchored(cls) -> str:
        """The whole-value pattern every schema of this spelling declares."""
        return f"^(?:{cls.spelling.pattern})$"

    @classmethod
    def schema(cls) -> dict[str, JsonValue]:
        return {"type": "string", "pattern": cls.anchored()}


class HexDigits(SpelledText):
    """Lowercase hexadecimal text; members declare their digit count."""

    digits: ClassVar[int]

    @classmethod
    def minimum_digits(cls) -> int:
        """Fixed-width spellings use their declared width at both ends."""
        return cls.digits

    @classmethod
    def repetition(cls) -> str:
        minimum = cls.minimum_digits()
        return str(cls.digits) if minimum == cls.digits else f"{minimum},{cls.digits}"

    @classmethod
    def sql_checks(cls, column: str, quote: Callable[[object], str]) -> tuple[str, ...]:
        return (
            *super().sql_checks(column, quote),
            f"length({column}) BETWEEN {cls.minimum_digits()} AND {cls.digits}",
            f"{column} NOT GLOB '*[^0-9a-f]*'",
            f"instr({column}, char(0)) = 0",
        )

    def __init_subclass__(cls, **options: object) -> None:
        super().__init_subclass__(**options)
        cls.spelling = re.compile(f"[0-9a-f]{{{cls.repetition()}}}")


class NominalText(PresentMember, str):
    """Text whose declared class carries its identity."""

    __slots__ = ()
    spelled_by: ClassVar[type[NominalSpelling[NominalText]]]

    @classmethod
    def representation(cls) -> type[FieldRepresentation]:
        return cls.spelled_by

    @classmethod
    def __get_pydantic_core_schema__(
        cls, _source: object, _handler: GetCoreSchemaHandler
    ) -> CoreSchema:
        core_schema = sys.modules["pydantic_core"].core_schema

        return core_schema.no_info_plain_validator_function(
            partial(FieldCodec.decode, cls),
            json_schema_input_schema=core_schema.str_schema(
                strict=True, pattern=cls.spelled_by.anchored()
            ),
            serialization=core_schema.plain_serializer_function_ser_schema(cls.spelled_by.encode),
        )


class NominalSpelling(SpelledText, Generic[_NominalTextT]):
    """One spelling declared for a nominal value and inherited by its kinds."""

    value_type: ClassVar[type]
    decoder: ClassVar[type[_BaseRepresentedDecoder[object]]] = _NominalTextDecoder

    def __init_subclass__(cls, **options: object) -> None:
        super().__init_subclass__(**options)
        cls.value_type = next(
            get_args(base)[0]
            for base in get_original_bases(cls)
            if get_origin(base) is NominalSpelling
        )
        cls.value_type.spelled_by = cls

    @classmethod
    def from_text(cls, value: str) -> _NominalTextT:  # type: ignore[override]
        return cls.value_type(super().from_text(value))

    @classmethod
    def decode(cls, value: object) -> _NominalTextT:  # type: ignore[override]
        return cls.from_text(_require_wire_text(value, f"Expected text for {cls.__name__}"))

    @classmethod
    def encode(cls, value: object) -> str:
        return str(cls.decode(value))


class PathText(TextRepresentation[Path]):
    @classmethod
    def encode(cls, value: object) -> str:
        if not isinstance(value, os.PathLike):
            raise MalformedRecord("Expected a filesystem path")
        raw = os.fspath(value)
        return FieldCodec.decode(str, raw)

    @classmethod
    def from_text(cls, value: str) -> Path:
        return Path(value)


class AbsolutePathText(PathText):
    """A filesystem path resolved once, where its external spelling enters."""

    @classmethod
    def from_text(cls, value: str) -> Path:
        return Path(value).expanduser().resolve()


class BoundedText(TextRepresentation[str], ValidatedScalar):
    """Nonempty identity text of bounded length: an owner, incarnation or message ID."""

    max_length: ClassVar[int] = 4096

    @classmethod
    def sql_checks(cls, column: str, quote: Callable[[object], str]) -> tuple[str, ...]:
        return (
            *super().sql_checks(column, quote),
            f"instr({column}, char(0)) = 0",
            f"length({column}) BETWEEN 1 AND {cls.max_length}",
        )

    @classmethod
    def from_text(cls, value: str) -> str:
        if "\0" in value:
            raise MalformedRecord(f"{cls.__name__} cannot contain NUL")
        if not value or len(value) > cls.max_length:
            raise MalformedRecord(f"{cls.__name__} is nonempty and at most {cls.max_length} long")
        return value


class ResourcePathText(BoundedText):
    max_length = 512

    @classmethod
    def from_text(cls, value: str) -> str:
        checked = super().from_text(value)
        if checked.startswith("/") or ".." in Path(checked).parts:
            raise MalformedRecord("Invalid relative resource path")
        return checked


class IdentifierText(BoundedText):
    max_length = 256

    @classmethod
    def from_text(cls, value: str) -> str:
        checked = super().from_text(value)
        if any(ch.isspace() for ch in checked):
            raise MalformedRecord("Expected a non-empty whitespace-free identifier")
        return checked


class SequenceNumber(ValidatedScalar):
    """An exact bounded integer sequence position; its minimum is the kind's one rule."""

    minimum: ClassVar[int]

    @classmethod
    def decode(cls, value: object) -> int:
        position = FieldCodec.decode(int, value)
        if position < cls.minimum:
            raise MalformedRecord(f"{cls.__name__} is at least {cls.minimum}")
        return position

    @classmethod
    def schema(cls) -> dict[str, JsonValue]:
        return {"type": "integer", "minimum": cls.minimum}


class EnvelopeSequence(SequenceNumber):
    """A positive 1-based envelope sequence position."""

    minimum = 1


class ProjectionSequence(SequenceNumber):
    """A non-negative projection sequence position (0 before the first envelope)."""

    minimum = 0


@dataclass(frozen=True)
class RecordedTimestamp:
    """A time as its writer spelled it; the text round-trips byte for byte."""

    text: str

    @classmethod
    def written(cls, moment: datetime) -> RecordedTimestamp:
        """A timestamp written, spelled once in ISO 8601."""
        return cls(moment.isoformat())

    @cached_property
    def at(self) -> datetime:
        normalized = (
            f"{self.text[:-1]}+00:00"
            if sys.version_info < (3, 11) and self.text.endswith(("Z", "z"))
            else self.text
        )
        return datetime.fromisoformat(normalized)

    def require_aware(self) -> RecordedTimestamp:
        if not NullPresence.holds_value(self.at.utcoffset()):
            raise ValueError("A recorded time must name its UTC offset")
        return self


class TimestampText(TextRepresentation[RecordedTimestamp]):
    @classmethod
    def encode(cls, value: object) -> str:
        if not isinstance(value, RecordedTimestamp):
            raise MalformedRecord("Expected a RecordedTimestamp")
        return value.text

    @classmethod
    def from_text(cls, value: str) -> RecordedTimestamp:
        return RecordedTimestamp(value).require_aware()


class Id128(NominalText):
    """A 128-bit identity; subclasses declare the kind it belongs to."""

    @classmethod
    def mint(cls) -> Self:
        return cls(uuid4().hex)


class Id128Text(NominalSpelling[Id128], HexDigits):
    """A 128-bit identity: an input, turn, bus root, recipient lookup or claim generation."""

    digits = 32


class Sha256Text(HexDigits):
    digits = 64


class Hex256Text(HexDigits):
    """256 bits written as 64 lowercase hex digits."""

    digits = 64


class GitCommitText(HexDigits):
    """A git commit, abbreviated to no fewer than seven digits."""

    digits = 40

    @classmethod
    def minimum_digits(cls) -> int:
        return 7


class DisclosedRecord:
    __slots__ = ()

    @classmethod
    @cache
    def disclosure_identity(cls) -> tuple[FieldPlan, ...]:
        return tuple(
            plan
            for plan in FieldCodec.field_plans(cls)
            if DisclosureIdentity.marks(plan.annotation)
        )

    def disclose(self, presentation: type[_DescT]) -> _DescT:
        identity = type(self).disclosure_identity()
        return (
            presentation.identified_record(self, identity)
            if identity
            else presentation.record(self)
        )


class ValueDescription(MroDispatch, ABC):
    """Presentation dispatch independent of FieldCodec's external decoder dispatch."""

    @classmethod
    def describe(cls, value: object) -> Self:
        handler: Callable[[object], Self] = cls.handler_for(type(value))
        return handler(value)

    @handles(DisclosedRecord)
    @classmethod
    def disclosed(cls, value: DisclosedRecord) -> Self:
        return value.disclose(cls)

    @classmethod
    @abstractmethod
    def scalar(cls, value: object) -> Self: ...

    @classmethod
    @abstractmethod
    def record(cls, value: object) -> Self: ...

    @classmethod
    @abstractmethod
    def identified_record(cls, value: object, identity: tuple[FieldPlan, ...]) -> Self: ...

    @classmethod
    @abstractmethod
    def class_value(cls, value: type) -> Self: ...

    @classmethod
    @abstractmethod
    def family_value(cls, value: type[DeclaredFamily]) -> Self: ...

    @classmethod
    @abstractmethod
    def mapping(cls, value: Mapping[Hashable, object]) -> Self: ...

    @classmethod
    @abstractmethod
    def sequence(cls, value: Collection[object]) -> Self: ...


class Projected(ViewColumn, property):
    """A computed field declared by its owner for a named read-only view."""

    _declared: ClassVar[WeakKeyDictionary[type, dict[str, Projected]]] = WeakKeyDictionary()
    fget: Callable[..., object]

    @property
    def name(self) -> str:
        return self._declared_name

    def __init__(
        self,
        getter: Callable[..., object],
        *,
        view: type[ViewExclusion],
        name: str | None = None,
    ) -> None:
        super().__init__(getter)
        self.view = view
        self.wire_name = name or getter.__name__
        self._declared_name = self.wire_name

    def __set_name__(self, owner: type, name: str) -> None:
        """Every class body declaring this field records it, a slots rebuild included."""
        self._declared_name = name
        Projected._declared.setdefault(owner, {})[name] = self

    @cached_property
    def annotation(self) -> object:
        return inspect.signature(self.fget, eval_str=True).return_annotation

    def current(self, record: object) -> object:
        return self.__get__(record, type(record))

    @staticmethod
    def of(declaration: type) -> Iterator[tuple[str, Projected]]:
        """Each projected field visible on ``declaration``, base declarations first."""
        for base in reversed(declaration.__mro__):
            yield from Projected._declared.get(base, {}).items()


def projected(
    *, view: type[ViewExclusion], name: str | None = None
) -> Callable[[Callable[..., object]], Projected]:
    return lambda getter: Projected(getter, view=view, name=name)


class FieldCodec(MroDispatch, Sealed):
    """Family tags use their declared ``family_discriminator`` (default ``kind``); aliases
    use Annotated fields carrying WireName and the other typed directives.

    Decoding rejects unknown fields and primitive coercions (including bool as
    int). Missing fields use declared defaults. Tuple fields round-trip as JSON
    arrays. Init fields and explicitly projected wire properties participate;
    projected values are derived again on decode. ClassVars are not stored.
    WireNonNull rejects an explicit null while allowing an omitted default.
    WireInline writes a nested record's keys into its parent's object (a clash is a
    TypeError).
    Annotated field representations add scalar/capture behavior while retaining
    the single record codec and declaration-derived schema.
    """

    @overload
    @classmethod
    def decode_external(
        cls, annotation: TypeForm[T], value: object, record: Mapping[str, object]
    ) -> T: ...

    @overload
    @classmethod
    def decode_external(
        cls, annotation: object, value: object, record: Mapping[str, object]
    ) -> object: ...

    @classmethod
    def decode_external(
        cls, annotation: object, value: object, record: Mapping[str, object]
    ) -> object:
        return compile_decoder(annotation).decode_external(value, record)

    @overload
    @classmethod
    def decode_resolved(cls, annotation: TypeForm[T], value: object) -> T: ...

    @overload
    @classmethod
    def decode_resolved(cls, annotation: object, value: object) -> object: ...

    @classmethod
    def decode_resolved(cls, annotation: object, value: object) -> object:
        return compile_decoder(annotation).decode_resolved(value)

    @classmethod
    @cache
    def external_decoders(cls, target: type) -> tuple[ExternalDecoder, ...]:
        """A declaration's external readers are a fact of the declaration: resolved once
        for it, never again for each value it decodes."""
        return tuple(getattr(cls, name)(target) for name in cls.handler_names_for(target))

    @handles(ExternalField)
    @classmethod
    def external_decoder(cls, target: type[ExternalField]) -> ExternalDecoder:
        return target.decode_external

    @classmethod
    def representation(
        cls,
        annotation: object,
    ) -> tuple[object, type[FieldRepresentation]]:
        """The value type and its declared representation, structural when unencoded."""
        return _resolve_representation(annotation)

    @classmethod
    def _value_representation(
        cls,
        value: object,
        annotation: object,
    ) -> type[FieldRepresentation]:
        return cls.representation(annotation)[1].for_value(value)

    @classmethod
    def record_fields(cls, record: type) -> tuple[tuple[Field[object], str], ...]:
        """The compiled record owns declaration order and expanded keys."""
        return cls._record_plan(record).record_fields

    @classmethod
    def field_plans(cls, record: type) -> tuple[FieldPlan, ...]:
        """All declarations, including context fields, without unused value decoders."""
        return cls._record_plan(record).declarations

    @classmethod
    def record_key(cls, record: type, name: str) -> str:
        return cls.field_plan(record, name).key

    @staticmethod
    @cache
    def _types(declaration: type) -> dict[str, object]:
        """Every field annotation a declaration has, each evaluated in the module that wrote it.
        get_type_hints on a class swaps the class dict in as the eval globals, so a lambda in an
        annotation could not see its own module (WireRevision.goal_execution, 2026-10-30); each
        base's own annotations are evaluated here with its module as globals and its type
        parameters and dict as locals, keeping typing's None-to-NoneType and extras."""
        hints: dict[str, object] = {}
        for base in reversed(declaration.__mro__):
            hints |= FieldCodec._evaluate_annotations(
                base, _get_annotations(base, format=_AnnotationFormat.FORWARDREF)
            )
        arguments = FieldCodec._type_arguments(declaration)
        return {name: FieldCodec._substituted(hint, arguments) for name, hint in hints.items()}

    @staticmethod
    def _type_arguments(declaration: type) -> dict[object, object]:
        """What each generic base's type parameters are bound to in ``declaration``: a field a
        base declares as ``tuple[Member, ...]`` is ``tuple[Thread, ...]`` in a subclass of
        ``Base[Thread]``."""
        bound: dict[object, object] = {}
        for base in reversed(declaration.__mro__):
            for original in getattr(base, "__orig_bases__", ()):
                origin = get_origin(original)
                parameters = getattr(origin, "__type_params__", ()) or getattr(
                    origin, "__parameters__", ()
                )
                bound |= {
                    parameter: FieldCodec._substituted(argument, bound)
                    for parameter, argument in zip(parameters, get_args(original), strict=False)
                }
        return bound

    @staticmethod
    def _substituted(hint: object, bound: dict[object, object]) -> object:
        if hint in bound:
            return bound[hint]
        free = getattr(hint, "__parameters__", ())
        if free and all(parameter in bound for parameter in free):
            params = tuple(bound[parameter] for parameter in free)
            method_name = "__class_getitem__" if _is_type(hint) else "__getitem__"
            return getattr(hint, method_name)(params)
        return hint

    @staticmethod
    def _evaluate_annotations(
        declaration: type,
        annotations: dict[str, object],
    ) -> dict[str, type[object]]:
        """One evaluator for complete records and individual compared fields."""
        own = types.ModuleType(declaration.__qualname__)
        own.__annotations__ = {
            name: _ClassForwardRef.prepare(hint) for name, hint in annotations.items()
        }
        type_params = getattr(declaration, "__type_params__", ()) or getattr(
            declaration, "__parameters__", ()
        )
        return get_type_hints(
            own,
            globalns=vars(sys.modules[declaration.__module__]),
            localns={param.__name__: param for param in type_params} | dict(vars(declaration)),
            include_extras=True,
        )

    @classmethod
    def field_annotation(cls, record: type, name: str) -> type[object]:
        """A field resolves where it was declared, without evaluating unrelated annotations."""
        declarer = next(
            owner
            for owner in record.__mro__
            if name in _get_annotations(owner, format=_AnnotationFormat.FORWARDREF)
        )
        annotations = _get_annotations(
            declarer,
            format=_AnnotationFormat.FORWARDREF,
        )
        return cls._evaluate_annotations(declarer, {name: annotations[name]})[name]

    @overload
    @classmethod
    def encode(cls, value: type[DeclaredFamily], annotation: object = None) -> str: ...

    @overload
    @classmethod
    def encode(cls, value: JsonString, annotation: object = None) -> str: ...

    @overload
    @classmethod
    def encode(cls, value: WireValue[_WireT], annotation: None = None) -> _WireT: ...

    @overload
    @classmethod
    def encode(cls, value: DeclaredFamily) -> dict[str, JsonValue]: ...

    @overload
    @classmethod
    def encode(cls, value: object, annotation: object = None) -> JsonValue: ...

    @classmethod
    def encode(cls, value: object, annotation: object = None) -> JsonValue:
        return _validate_json_value(compile_decoder(annotation).encode(value))

    @staticmethod
    def compact(
        value: object,
        *,
        ensure_ascii: bool = True,
        sort_keys: bool = False,
        allow_nan: bool = True,
    ) -> str:
        """Write an already encoded JSON value without layout whitespace.

        Callers retain their boundary's Unicode, ordering and numeric contract;
        declared values pass through ``encode`` before this text boundary.
        """
        return json.dumps(
            value,
            ensure_ascii=ensure_ascii,
            sort_keys=sort_keys,
            allow_nan=allow_nan,
            separators=(",", ":"),
        )

    @classmethod
    def ordering(cls, encoded: object) -> str:
        """The order of an unordered collection's encoded members: their sorted compact text."""
        return cls.compact(encoded, sort_keys=True)

    @classmethod
    def digest(cls, value: object) -> str:
        """SHA-256 of a declared value's sorted compact encoding."""
        return hashlib.sha256(cls.compact(cls.encode(value), sort_keys=True).encode()).hexdigest()

    @classmethod
    def comparison_digest(cls, value: object) -> str:
        """Stable identity of declared comparison fields, including nested records.

        This is an observation key, not another wire format or load path. Fields
        excluded from dataclass comparison never become notification identity.
        """
        compared = compile_decoder(None).comparison(value)
        return hashlib.sha256(cls.compact(compared, sort_keys=True).encode()).hexdigest()

    @classmethod
    def compared_fields(cls, record: type) -> tuple[FieldPlan, ...]:
        """Construct comparison plans at the codec's declared-record boundary."""
        return tuple(
            recorded
            for item in fields(record)
            if item.compare
            for annotation in (cls.field_annotation(record, item.name),)
            for recorded in _select_field_plan(item, annotation)(
                declared=item, _annotation=annotation
            ).recorded()
        )

    @classmethod
    def compile_comparison(cls, record: type, *others: type) -> None:
        """Prepare the declared comparison views, sharing nested records across the batch."""
        compiled: set[object] = set()
        for declaration in (record, *others):
            _member_decoders[declaration].compile_comparison(compiled)

    @classmethod
    def encode_shared(cls, value: object, declared: object) -> object:
        """Encode one batch while retaining shared source occurrences inside that cut."""
        return SharedValueEncoding().encode(compile_decoder(declared), value)

    @classmethod
    def encode_document(cls, value: object, declared: object) -> object:
        """A document whose declaration names its leaf member stores that member untagged."""
        return compile_decoder(declared).encode_document(value)

    @classmethod
    def decode_shared(cls, target: TypeForm[T], data: object) -> T:
        """Decode stable shared input in one isolated cut, detaching returned occurrences."""
        reading = SharedValueDecoding()
        token = reading.current.set(reading)
        try:
            return cls.decode(target, data)
        finally:
            reading.close()
            reading.current.reset(token)

    @overload
    @classmethod
    def decode_document(cls, declared: TypeForm[T], data: object) -> T: ...

    @overload
    @classmethod
    def decode_document(cls, declared: object, data: object) -> object: ...

    @classmethod
    def decode_document(cls, declared: object, data: object) -> object:
        return compile_decoder(declared).decode_document(data)

    @classmethod
    def encode_record(cls, value: object) -> dict[str, JsonValue]:
        """Encode a record: its family tag, then its declared fields."""
        merged: dict[str, object] = {**cls._tag(value), **cls.encode_fields(value)}
        return {key: _validate_json_value(item) for key, item in merged.items()}

    @staticmethod
    def _tag(value: object) -> dict[str, str]:
        return RecordTag.of(value)

    @classmethod
    def encode_fields(cls, value: object) -> dict[str, object]:
        """Encode declared fields, except ``wire_exclude`` ones, including inside a custom wire
        representation."""
        return _require_record_object(_member_decoders[type(value)].encode(value))

    @overload
    @classmethod
    def decode_bound(
        cls,
        target: TypeForm[T],
        data: object,
        _context: Mapping[str, object] | None = None,
        /,
        **context: object,
    ) -> T: ...

    @overload
    @classmethod
    def decode_bound(
        cls,
        target: object,
        data: object,
        _context: Mapping[str, object] | None = None,
        /,
        **context: object,
    ) -> object: ...

    @classmethod
    def decode_bound(
        cls,
        target: object,
        data: object,
        _context: Mapping[str, object] | None = None,
        /,
        **context: object,
    ) -> object:
        merged: dict[str, object] = dict(_context or ())
        if context:
            merged.update(context)
        return compile_decoder(target).decode_bound(data, merged)

    @classmethod
    def decode_record(
        cls,
        target: type[T],
        data: object,
        *,
        field_types: Mapping[str, type[object]] = types.MappingProxyType({}),
    ) -> T:
        """Decode declared fields, with nominal narrowing supplied by their contextual owner."""
        decoder = _RecordDecoder(target)
        for name, narrowed in field_types.items():
            annotation, _ = cls.representation(cls.field_plan(target, name).annotation)
            if not any(
                issubclass(narrowed, base) for base in _nominal_candidates(_is_type, annotation)
            ):
                raise TypeError(f"{target.__name__}.{name} cannot widen its declared type")
        return decoder.decode_selected(data, {}, field_types=field_types)

    @classmethod
    def argument_fields(cls, target: type) -> tuple[FieldPlan, ...]:
        return cls._record_plan(target).bindings

    @classmethod
    def add_arguments(cls, target: type, parser: argparse.ArgumentParser) -> None:
        groups: dict[str, argparse._MutuallyExclusiveGroup] = {}
        for entry in cls.argument_fields(target):
            entry.add_argument(parser, groups)

    @classmethod
    def decode_arguments(cls, target: type[T], arguments: argparse.Namespace) -> T:
        """Argparse contributes only raw input; field plans own its conversion."""
        raw = vars(arguments)
        return cls.decode_record(
            target,
            {
                entry.key: entry.argument_normalizer(raw[entry.key])
                for entry in cls.argument_fields(target)
                if entry.key in raw
            },
        )

    @classmethod
    def encode_arguments(cls, target: type, value: object) -> tuple[str, ...]:
        """The command line ``decode_arguments`` reads back as ``value``'s ``target`` fields."""
        encoded = cls.encode_fields(value)
        return tuple(
            word
            for entry in cls.argument_fields(target)
            for word in entry.argument_words(encoded[entry.key])
        )

    @classmethod
    def editor_arguments(cls, target: type, values: Mapping[str, object]) -> dict[str, object]:
        plans = {entry.key: entry for entry in cls.argument_fields(target)}
        return {key: plans[key].editor_payload(value) for key, value in values.items()}

    @classmethod
    def decode_selected(
        cls,
        target: type[T],
        data: object,
        selections: Mapping[tuple[type, str], object],
        *,
        fields: tuple[str, ...],
    ) -> T:
        """Decode selected mapping keys by their declaring record and field, not wire shape."""
        entries = tuple(
            entry for entry in cls._record_plan(target).bindings if entry.name in fields
        )
        return _RecordDecoder(target).decode_entries(data, entries, selections, {}, {})

    @classmethod
    def decode(cls, target: TypeForm[T], data: object) -> T:
        res: T = compile_decoder(target).decode_bound(data, {})  # type: ignore[assignment]
        return res

    @classmethod
    def field_plan(cls, record: type, name: str) -> FieldPlan:
        return cls._record_plan(record).named[name]

    @staticmethod
    def parse(text: str | bytes) -> object:
        """External JSON text is data: strict UTF-8, syntax and duplicate keys refuse it."""
        try:
            raw = _Utf8Ingress.to_text(text)
            return _STRICT_JSON_DECODER.decode(raw)
        except MalformedRecord:
            raise
        except ValueError as error:
            raise MalformedRecord(f"Invalid JSON: {error}") from error

    @classmethod
    def require_fields(cls, record: object, *names: str) -> None:
        """A record built in code holds each field, or each one ``names`` selects, to the
        rule its declared type states."""
        for name, annotation in cls.field_types(type(record)):
            if names and name not in names:
                continue
            value = getattr(record, name)
            if cls.decode(annotation, cls.encode(value)) != value:
                raise MalformedRecord(f"{type(record).__name__}.{name} is not its declared type")

    @staticmethod
    def field_types(target: type) -> tuple[tuple[str, object], ...]:
        return _cached_field_types(target)

    @staticmethod
    def construct(target: Callable[..., T], values: dict[str, object]) -> T:
        """A record built from decoded data refuses its values as a malformed record."""
        try:
            return target(**values)
        except MalformedRecord:
            raise
        except ValueError as error:
            raise MalformedRecord(f"Invalid {target.__name__}: {error}") from error

    @staticmethod
    def alternatives_schema(
        combinator: Literal["anyOf", "oneOf"],
        alternatives: list[dict[str, JsonValue]],
    ) -> dict[str, JsonValue]:
        """An alternative schema with no possible member rejects every value."""
        return {combinator: list[JsonValue](alternatives)} if alternatives else {"not": {}}

    @classmethod
    def record_schema(cls, *targets: type) -> dict[str, JsonValue]:
        """Named request fields; external tool/CLI selection remains separate."""
        return SchemaDefinitions.build(lambda: _build_record_schema(targets, {}, []))

    @classmethod
    def value_schema(cls, annotation: object) -> dict[str, JsonValue]:
        """Derive external scalar, array, and constraint schemas from decode declarations."""
        return _build_value_schema(annotation)

    @classmethod
    def project(
        cls, value: object, view: type[ViewExclusion], annotation: object = None
    ) -> JsonValue:
        """Encode a redacted view using field exclusions and owned properties.

        A family record carries its tag at every depth, as in its wire form.

        Projection is deliberately one way. Excluded secrets cannot be rebuilt
        from a read-only view, and a view never serves as a persistence record.
        """
        return cls._value_representation(value, annotation).project_view(value, view, annotation)

    @classmethod
    def _project_structure(
        cls, value: object, view: type[ViewExclusion], annotation: object
    ) -> JsonValue:
        return _StructureProjector.project(value, view, annotation)

    @classmethod
    def _project_record(cls, value: object, view: type[ViewExclusion]) -> JsonValue:
        """A record's view: its tag, its view's fields and the properties the view owns."""
        record_type = type(value)
        raw_result: dict[str, object] = dict(cls._tag(value))
        plan = cls._record_plan(record_type)
        for entry, key, rep in plan._bindings_for(view):
            current = entry.current(value)
            if entry.omitted(current):
                continue
            encoded = rep.project_record_value(current, view, entry)
            entry.write_encoded(raw_result, encoded, key)
        properties = cls.projections(record_type, view)
        if properties:
            for name, member in properties.items():
                raw_result[member.wire_name] = cls.project(getattr(value, name), view)
        return {key: _validate_json_value(item) for key, item in raw_result.items()}

    @classmethod
    def _record_plan(cls, record: type) -> _RecordPlan:
        return _cached_record_plan(record)

    @classmethod
    def recorded_field_plans(cls, record: type) -> tuple[FieldPlan, ...]:
        """Declared field plans that belong to the stored/wire record."""
        return tuple(recorded for plan in cls.field_plans(record) for recorded in plan.recorded())

    @classmethod
    def view_columns(cls, declaration: type, view: type[ViewExclusion]) -> tuple[ViewColumn, ...]:
        """One column source for native tables and plain-text views."""
        return (
            *(plan for plan in cls.recorded_field_plans(declaration) if not plan.excluded_in(view)),
            *cls.projections(declaration, view).values(),
        )

    @staticmethod
    def projections(
        declaration: object, view: type[ViewExclusion]
    ) -> types.MappingProxyType[str, Projected]:
        if not _is_type(declaration):
            return types.MappingProxyType({})
        return _cached_projections(declaration, view)


class _IntrinsicRepresentation(MroDispatch):
    @classmethod
    def resolve(cls, target: object) -> type[FieldRepresentation]:
        for candidate in _nominal_candidates(_is_type, target):
            rep: type[FieldRepresentation] = cls.handler_for(candidate)(candidate)
            return rep
        return StructuralRepresentation

    @handles(NominalText)
    @staticmethod
    def from_text(target: type[NominalText]) -> type[FieldRepresentation]:
        return target.representation()

    @handles(WireValue)
    @staticmethod
    def from_wire_value(target: type[WireValue]) -> type[FieldRepresentation]:
        return target.representation()

    @handles(object)
    @staticmethod
    def default(target: type) -> type[FieldRepresentation]:
        del target
        return StructuralRepresentation


@cache
def _resolve_representation(
    annotation: object,
) -> tuple[object, type[FieldRepresentation]]:
    metadata: Iterable[object]
    if get_origin(annotation) is Annotated:
        raw_target, *metadata = get_args(annotation)
    else:
        raw_target, metadata = annotation, ()
    representations = [
        item for item in metadata if _is_subclass_candidate(item, FieldRepresentation)
    ]
    if len(representations) > 1:
        raise TypeError("A field must have one representation")
    if _is_json_value_alias(raw_target):
        return object, representations[0] if representations else _JsonValueRepresentation
    target = unwrap_type_alias(raw_target)
    if get_origin(target) is Annotated:
        inner_target, *inner_meta = get_args(target)
        inner_reps = [
            item for item in inner_meta if _is_subclass_candidate(item, FieldRepresentation)
        ]
        representations = [*representations, *inner_reps]
        if len(representations) > 1:
            raise TypeError("A field must have one representation")
        target = inner_target
    if _is_json_value_alias(target):
        return object, representations[0] if representations else _JsonValueRepresentation
    if representations:
        return target, representations[0]
    if target is object:
        return object, _JsonValueRepresentation
    return target, _IntrinsicRepresentation.resolve(target)


class _StructureProjector(MroDispatch):
    @classmethod
    def project(cls, value: object, view: type[ViewExclusion], annotation: object) -> JsonValue:
        return cls.handler_for(value.__class__)(value, view, annotation)

    @staticmethod
    def _project_sequence(
        items: Iterable[object],
        view: type[ViewExclusion],
        annotation: object,
    ) -> list[JsonValue]:
        arguments = get_args(FieldCodec.representation(annotation)[0])
        item_annotation = arguments[0] if arguments else None
        return [FieldCodec.project(item, view, item_annotation) for item in items]

    @handles(list)
    @staticmethod
    def from_list(value: list[object], view: type[ViewExclusion], annotation: object) -> JsonValue:
        return _StructureProjector._project_sequence(value, view, annotation)

    @handles(tuple)
    @staticmethod
    def from_tuple(
        value: tuple[object, ...], view: type[ViewExclusion], annotation: object
    ) -> JsonValue:
        return _StructureProjector._project_sequence(value, view, annotation)

    @handles(object)
    @staticmethod
    def other(value: object, view: type[ViewExclusion], annotation: object) -> JsonValue:
        del annotation
        if not _nominal_candidates(_is_type, value) and is_dataclass(value):
            return FieldCodec._project_record(value, view)
        return FieldCodec.encode(value)


@dataclass(frozen=True)
class _RecordPlan:
    """A record's field plan, derived once from its declaration."""

    declarations: tuple[FieldPlan, ...]
    fields: tuple[FieldPlan, ...]
    bindings: tuple[FieldPlan, ...]
    required_keys: tuple[str, ...]
    """The keys every stored row carries, in wire order: one list the decoder enforces
    and the schema publishes."""
    accepted_keys: frozenset[str]
    _view_bindings: dict[
        type[ViewExclusion],
        tuple[tuple[FieldPlan, str, type[FieldRepresentation]], ...],
    ] = field(default_factory=dict, init=False, compare=False, repr=False)

    @cached_property
    def required_wire_keys(self) -> frozenset[str]:
        return frozenset(self.required_keys)

    @cached_property
    def contributors(self) -> Mapping[str, FieldPlan]:
        """The plan that answers for each wire key: a declared field's own key, or a key an
        inlined record or family contributes."""
        return {
            key: plan
            for plan in (*self.declarations, *self.fields)
            for key in reversed(plan.wire_keys)
        }

    @cached_property
    def record_fields(self) -> tuple[tuple[Field[object], str], ...]:
        return tuple((plan.declared, plan.key) for plan in self.bindings)

    @cached_property
    def named(self) -> Mapping[str, FieldPlan]:
        """Each binding under the name its field declares."""
        return {plan.name: plan for plan in self.bindings}

    def _bindings_for(
        self,
        view: type[ViewExclusion],
    ) -> tuple[tuple[FieldPlan, str, type[FieldRepresentation]], ...]:
        if view not in self._view_bindings:
            self._view_bindings[view] = tuple(
                (entry, entry.key_in(view), FieldCodec.representation(entry.annotation)[1])
                for entry in self.bindings
                if not entry.excluded_in(view)
            )
        return self._view_bindings[view]

    def encoded(
        self,
        value: object,
        view: type[ViewExclusion],
        encode_value: Callable[[FieldPlan, object], object],
    ) -> dict[str, object]:
        result: dict[str, object] = {}
        for entry, key, _ in self._bindings_for(view):
            current = getattr(value, entry.name)
            if entry.omitted(current):
                continue
            entry.write_encoded(result, encode_value(entry, current), key)
        return result

    def encoded_with(
        self,
        value: object,
        view: type[ViewExclusion],
        encoding: ValueEncoding,
    ) -> dict[str, object]:
        result: dict[str, object] = {}
        for entry, key, _ in self._bindings_for(view):
            current = getattr(value, entry.name)
            if entry.omitted(current):
                continue
            entry.write_encoded(result, encoding.encode(entry.value, current), key)
        return result

    def schema_fields(
        self,
        properties: dict[str, JsonValue],
        required: list[str],
    ) -> dict[str, JsonValue]:
        for entry in self.fields:
            properties.update(entry.schema_fields())
        required.extend(self.required_keys)
        return properties


def _select_field_plan(declared_field: Field[object], annotation: object) -> type[FieldPlan]:
    claimed = {
        plan for plan in FieldPlan._concrete_plans() if plan.claims(declared_field, annotation)
    }
    selected = claimed - {base for plan in claimed for base in plan.__mro__[1:]}
    if len(selected) != 1:
        raise TypeError(
            f"Field {declared_field.name} must have exactly one declared field plan: {selected}"
        )
    return selected.pop()


def _build_record_plan(record: type) -> _RecordPlan:
    """Resolve every per-row type decision for one record declaration once."""
    hints = FieldCodec._types(record)
    declarations = tuple(
        _select_field_plan(item, hints[item.name])(declared=item, _annotation=hints[item.name])
        for item in fields(record)
    )
    declared = tuple(
        recorded for plan in declarations for recorded in plan.recorded() if recorded.declared.init
    )
    for plan in declared:
        plan.require_wire_key()
    entries = tuple(
        plan
        for _, plan in sorted(
            enumerate(declared),
            key=lambda row: WireOrder.sort_key(row[1].annotation, row[0]),
        )
    )
    computed = {member.wire_name for member in FieldCodec.projections(record, WireExclude).values()}
    wire_fields: list[FieldPlan] = []
    required_keys: list[str] = []
    for entry in entries:
        keys = entry.contribute(wire_fields)
        if entry.required or entry.constructor_required:
            required_keys.extend(keys)
    wire_keys = [key for entry in entries for key in entry.wire_keys]
    if len(set(wire_keys)) != len(wire_keys) or (
        _is_family_class(record) and record.family_discriminator in wire_keys
    ):
        raise TypeError("Conflicting wire field names.")
    return _RecordPlan(
        declarations=declarations,
        fields=tuple(wire_fields),
        bindings=entries,
        required_keys=tuple(required_keys),
        accepted_keys=frozenset(wire_keys) | computed,
    )


def _declared_doc(member: type) -> str:
    """Own class docstring, skipping dataclass-synthesized signatures."""
    raw = vars(member).get("__doc__") or ""
    doc = inspect.cleandoc(raw) if _is_str(raw) and raw else ""
    if not doc or (is_dataclass(member) and doc.startswith(f"{member.__name__}(")):
        return ""
    return doc


def _tagged_model_schema(
    member: type,
    selector: dict[str, JsonValue],
    tag: str,
) -> dict[str, JsonValue]:
    schema = compile_decoder(member).value_schema()
    properties = FieldCodec.decode(dict[str, JsonValue], schema.get("properties", {}))
    required = FieldCodec.decode(list[str], schema.get("required", []))
    return {**schema, "properties": {**selector, **properties}, "required": [tag, *required]}


def _build_record_schema(
    targets: tuple[type, ...],
    properties: dict[str, JsonValue],
    required: list[str],
) -> dict[str, JsonValue]:
    """Build fields once, including an internally supplied family selector."""
    for target in targets:
        _cached_record_plan(target).schema_fields(properties, required)
    return {
        "type": "object",
        "properties": properties,
        "required": list[JsonValue](required),
        "additionalProperties": False,
    }


def _build_family_schema(target: type[DeclaredFamily]) -> dict[str, JsonValue]:
    """Instance values carry their selector inside the encoded object."""
    alternatives = []
    for member in target.members_with(target):
        tag = member.family_discriminator
        selector: dict[str, JsonValue] = {
            tag: {"type": "string", "const": str(member.selection_key())},
        }
        schema = (
            _build_record_schema((member,), selector, [tag])
            if is_dataclass(member)
            else _tagged_model_schema(member, selector, tag)
        )
        doc = _declared_doc(member)
        if doc and "description" not in schema:
            schema = {"description": doc, **schema}
        alternatives.append(schema)
    return FieldCodec.alternatives_schema("oneOf", alternatives)


@cache
def _cached_field_types(target: type) -> tuple[tuple[str, object], ...]:
    if not is_dataclass(target):
        raise TypeError(f"Expected dataclass type, got {target!r}")
    hints = FieldCodec._types(target)
    return tuple((item.name, hints[item.name]) for item in fields(target) if item.init)


@cache
def _cached_record_plan(record: type) -> _RecordPlan:
    return _build_record_plan(record)


@cache
def _cached_projections(
    declaration: type, view: type[ViewExclusion]
) -> types.MappingProxyType[str, Projected]:
    views = frozenset(view.projection_views())
    visible = {name: member for name, member in Projected.of(declaration) if member.view in views}
    return types.MappingProxyType(view.select_projected_fields(visible))


class _ContextDecoder(ValueDecoder[_ValT_co]):
    """A standalone decode starts with one empty binding context."""

    def external_decoders(self, data: object) -> Iterable[ExternalDecoder]:
        return FieldCodec.external_decoders(self.target)

    def decode(self, data: object) -> _ValT_co:
        return self.decode_bound(data, {})

    @abstractmethod
    def decode_bound(self, data: object, context: Mapping[str, object]) -> _ValT_co: ...


class _ChoiceDecoder(ValueDecoder[_ValT_co]):
    """A finite domain: its command line offers exactly the editor's choices."""

    __slots__ = ()

    def sql_checks(self, column: str, quote: Callable[[object], str]) -> tuple[str, ...]:
        # SQL IN is an unordered set: stored schema text must not depend on import order.
        choices = ", ".join(sorted(quote(value) for _, value in self.editor_choices()))
        return (f"{column} IN ({choices})",)

    def argument_options(self, argument: Argument) -> dict[str, object]:
        return {"choices": [self.argument_text(value) for _, value in self.editor_choices()]}

    def select_editor(self, unrestricted: EditorT, choices: EditorT) -> EditorT:
        del unrestricted
        return choices


@dataclass(frozen=True, slots=True)
class _ScalarDecoder(ValueDecoder[_ValT_co], Generic[_ValT_co, Target]):
    """A plain target accepts no wire value unless a scalar below declares it."""

    target: Target

    @property
    def accepts_null(self) -> bool:
        return self.accepts(None)

    def decode(self, data: object) -> _ValT_co:
        if self.accepts(data):
            return data
        raise MalformedRecord(f"Expected {self.target}, received {type(data).__name__}")

    def accepts(self, data: object) -> TypeGuard[_ValT_co]:
        return False

    def encode(self, value: object) -> object:
        raise TypeError(f"Unsupported JSON value: {type(value).__name__}")


@dataclass(frozen=True, slots=True)
class _OpaqueDecoder(_ScalarDecoder[T, Target]):
    """A represented value with no structure of its own: its representation is its content."""

    bound: type = object

    def accepts_value(self, value: object) -> bool:
        if _is_type(self.target):
            return isinstance(value, self.target)
        return any(
            self.bound in candidate.__mro__ for candidate in _nominal_candidates(_is_type, value)
        )

    def represented_comparison(self, represented: ValueDecoder[object], value: object) -> object:
        return represented.encode(value)

    def compile_represented_comparison(self, compiled: set[object]) -> None:
        """Its representation's encoding is its content."""


class _OpaqueRecordDecoder(_OpaqueDecoder[T, type[T]]):
    """A represented record compares its declared record fields, not its wire spelling."""

    __slots__ = ()

    def represented_comparison(self, represented: ValueDecoder[object], value: object) -> object:
        return _member_decoders[self.target].compared(value)

    def compile_represented_comparison(self, compiled: set[object]) -> None:
        _member_decoders[self.target].compile_comparison(compiled)


class _ExactScalarDecoder(_ScalarDecoder[T, type[T]], JsonScalar):
    """A JSON scalar decoded only from its own type."""

    __slots__ = ()

    def accepts(self, data: object) -> TypeGuard[T]:
        return data.__class__ is self.target

    def fits_wire(self, data: object) -> bool:
        return self.accepts(data)

    def accepts_value(self, value: object) -> bool:
        return self.accepts(value)

    def accepts_external_value(self, value: object) -> bool:
        return self.accepts(value)

    def encode(self, value: object) -> T:
        unboxed = _unbox_numpy_value(value)
        if not self.accepts(unboxed):
            raise TypeError(f"Expected {self.target}, received {value.__class__.__name__}")
        return unboxed

    def decode_array(
        self,
        data: list[object],
        container: Callable[[Iterable[T]], C],
    ) -> C:
        if self.constraints:
            return super().decode_array(data, container)
        target = self.target
        accepted = [item for item in data if item.__class__ is target and self.accepts(item)]
        if len(accepted) == len(data):
            return container(accepted)
        return super().decode_array(data, container)

    def encode_array(self, items: Iterable[object], encoding: ValueEncoding) -> list[object]:
        target = self.target
        result = list(items)
        if all(item.__class__ is target for item in result):
            return result
        return super().encode_array(result, encoding)


class _BytesDecoder(_ScalarDecoder[bytes, type[bytes]], JsonString):
    """Binary fields cross JSON as strict RFC 4648 base64, without text decoding."""

    __slots__ = ()
    annotations = (bytes,)

    @boundary_decoder
    def decode(self, data: object) -> bytes:
        text = FieldCodec.decode(str, data)
        with MalformedRecord.refusing("Invalid base64 bytes"):
            return b64decode(text, validate=True)

    def encode(self, value: object) -> str:
        raw = _nominal_require(
            _is_bytes,
            value,
            lambda raw: TypeError(f"Expected bytes, received {raw.__class__.__name__}"),
        )
        if raw.__class__ is not self.target:
            raise TypeError(f"Expected bytes, received {value.__class__.__name__}")
        return b64encode(raw).decode("ascii")

    @classmethod
    def schema(cls) -> dict[str, JsonValue]:
        return {**super().schema(), "contentEncoding": "base64"}


class _PathDecoder(PathText, _TextEditorDecoder[Path]):
    """The path representation also owns direct and concrete-subclass values."""

    origins = (Path,)

    @classmethod
    def text_form(cls) -> type[TextRepresentation]:
        return PathText


class _NullDecoder(_ExactScalarDecoder[None]):
    __slots__ = ()
    annotations = (type(None),)
    json_type = "null"

    def sql_checks(self, column: str, quote: Callable[[object], str]) -> tuple[str, ...]:
        return (f"{column} IS NULL",)


class _TextDecoder(_ExactScalarDecoder[str], _TextEditorDecoder[str]):
    __slots__ = ()
    annotations = (str,)
    json_type = "string"

    def encode(self, value: object) -> str:
        return str(super().encode(value))


class _UnboxedPrimitiveDecoder(_ExactScalarDecoder[T]):
    __slots__ = ()

    def accept_python(self, value: object) -> object:
        return _unbox_numpy_value(value)


class _FlagDecoder(_UnboxedPrimitiveDecoder[bool]):
    __slots__ = ()
    annotations = (bool,)
    json_type = "boolean"

    def argument_options(self, argument: Argument) -> dict[str, object]:
        return {"action": "store_true"}


class _NumberDecoder(_UnboxedPrimitiveDecoder[_NumberT]):
    __slots__ = ()

    def argument_options(self, argument: Argument) -> dict[str, object]:
        return {"type": self.target}


class _IntegerDecoder(_NumberDecoder[int]):
    __slots__ = ()
    annotations = (int,)
    json_type = "integer"


class _RealDecoder(_NumberDecoder[float]):
    """A finite number; an integer is a real number on the wire."""

    __slots__ = ()
    annotations = (float,)
    json_type = "number"

    def fits_wire(self, data: object) -> TypeGuard[int | float]:
        return _RealWireShape.matches(data)

    def accept_python(self, value: object) -> object:
        unboxed = _unbox_numpy_value(value)
        return float(unboxed) if unboxed.__class__ is int else unboxed

    def accepts(self, data: object) -> TypeGuard[float]:
        return self.fits_wire(data) and math.isfinite(data)

    def decode_array(
        self,
        data: list[object],
        container: Callable[[Iterable[float]], C],
    ) -> C:
        if self.constraints:
            return ValueDecoder.decode_array(self, data, container)
        accepted = [item for item in data if self.accepts(item)]
        if len(accepted) == len(data):
            return container(accepted)
        return ValueDecoder.decode_array(self, data, container)

    def encode_array(self, items: Iterable[object], encoding: ValueEncoding) -> list[object]:
        result = list(items)
        if all(self.accepts(item) for item in result):
            return result
        return ValueDecoder.encode_array(self, result, encoding)


def _is_exact_json_value(value: object) -> TypeIs[JsonValue]:
    if _is_unboxed_json_scalar(value):
        return True
    cls = value.__class__
    if cls is float and _RealWireShape.matches(value):
        return math.isfinite(value)
    if cls is list and _is_list(value):
        return all(_is_exact_json_value(item) for item in value)
    if cls is dict and _is_dict(value):
        return all(_is_str(key) and _is_exact_json_value(item) for key, item in value.items())
    return False


class _JsonValueNormalizer(MroDispatch):
    @classmethod
    def normalize(cls, value: object) -> JsonValue:
        if _is_unboxed_json_scalar(value):
            return value
        handler = cls.handler_for(value.__class__)
        return handler(value)

    @handles(dict)
    @staticmethod
    def from_dict(value: dict[object, object]) -> JsonValue:
        if value.__class__ is dict and _is_exact_json_value(value):
            return value
        result: dict[str, JsonValue] = {}
        for key, item in value.items():
            if not _is_str(key):
                raise ValueError("Expected a JSON value with string keys and finite numbers")
            result[str(key)] = _JsonValueNormalizer.normalize(item)
        return result

    @handles(list)
    @staticmethod
    def from_list(value: list[object]) -> JsonValue:
        if value.__class__ is list and _is_exact_json_value(value):
            return value
        return [_JsonValueNormalizer.normalize(item) for item in value]

    @handles(float)
    @staticmethod
    def from_float(value: float) -> JsonValue:
        result = value if value.__class__ is float else float(value)
        if not math.isfinite(result):
            raise ValueError("Expected a JSON value with string keys and finite numbers")
        return result

    @handles(bool)
    @staticmethod
    def from_bool(value: bool) -> JsonValue:
        return bool(value)

    @handles(int)
    @staticmethod
    def from_int(value: int) -> JsonValue:
        return int(value)

    @handles(str)
    @staticmethod
    def from_str(value: str) -> JsonValue:
        return str(value)

    @handles(object)
    @staticmethod
    def invalid(value: object) -> JsonValue:
        del value
        raise ValueError("Expected a JSON value with string keys and finite numbers")


def _validate_json_value(value: object) -> JsonValue:
    return _JsonValueNormalizer.normalize(value)


class _JsonValueRepresentation(FieldRepresentation[JsonValue]):
    """An opaque JSON declaration validates JSON, not Python object representations."""

    @classmethod
    def decode(cls, data: object) -> JsonValue:
        try:
            return _validate_json_value(data)
        except ValueError as error:
            raise MalformedRecord(
                "Expected a JSON value with string keys and finite numbers"
            ) from error

    @classmethod
    def encode(cls, value: object) -> JsonValue:
        # An in-process value that is not JSON is the caller's bug, not refused data.
        try:
            return _validate_json_value(value)
        except ValueError as error:
            raise TypeError("Expected a JSON value with string keys and finite numbers") from error

    @classmethod
    def schema(cls) -> dict[str, JsonValue]:
        return {}


class _UndeclaredWireEncoder(MroDispatch):
    @classmethod
    def encode_value(cls, value: object) -> object:
        unboxed = _unbox_numpy_value(value)
        if _is_unboxed_json_scalar(unboxed):
            return unboxed
        return cls.handler_for(unboxed.__class__)(unboxed)

    @handles(float)
    @staticmethod
    def from_float(value: float) -> object:
        if value.__class__ is float and math.isfinite(value):
            return value
        return compile_decoder(value.__class__).encode(value)

    @handles(list)
    @staticmethod
    def from_list(value: list[object]) -> object:
        if value.__class__ is list:
            return [_UndeclaredWireEncoder.encode_value(item) for item in value]
        return compile_decoder(value.__class__).encode(value)

    @handles(dict)
    @staticmethod
    def from_dict(value: dict[object, object]) -> object:
        if value.__class__ is not dict:
            return compile_decoder(value.__class__).encode(value)
        encoded: dict[str, object] = {}
        for key, item in value.items():
            if key.__class__ is not str:
                return [
                    [_UndeclaredWireEncoder.encode_value(k), _UndeclaredWireEncoder.encode_value(v)]
                    for k, v in value.items()
                ]
            encoded[key] = _UndeclaredWireEncoder.encode_value(item)
        return encoded

    @handles(Mapping)
    @staticmethod
    def from_mapping(value: Mapping[object, object]) -> object:
        return _UndeclaredWireEncoder.from_dict(dict(value))

    @handles(FamilyMeta)
    @staticmethod
    def from_family_class(value: type[DeclaredFamily]) -> object:
        return value.selection_key()

    @handles(object)
    @staticmethod
    def from_other(value: object) -> object:
        return compile_decoder(value.__class__).encode(value)


class _UndeclaredWireComparer(MroDispatch):
    @classmethod
    def compare_value(cls, decoder: _UndeclaredDecoder, value: object) -> object:
        return cls.handler_for(value.__class__)(decoder, value)

    @handles(type)
    @staticmethod
    def from_type(decoder: _UndeclaredDecoder, value: type) -> object:
        del decoder
        return value.__module__, value.__qualname__

    @handles(dict)
    @staticmethod
    def from_dict(decoder: _UndeclaredDecoder, value: dict[object, object]) -> object:
        if value.__class__ is dict:
            any_decoder = decoder
            return _PairKeyDictDecoder(dict, any_decoder, any_decoder, (object, object)).compared(
                value
            )
        return compile_decoder(value.__class__).compared(value)

    @handles(object)
    @staticmethod
    def from_other(decoder: _UndeclaredDecoder, value: object) -> object:
        del decoder
        return compile_decoder(value.__class__).compared(value)


@dataclass(frozen=True, slots=True)
class _UndeclaredDecoder(_JsonValueRepresentation, ValueDecoder[JsonValue]):
    """Only an undeclared value needs runtime representation selection."""

    annotations = (object, None, JsonValue)

    def accepts_value(self, value: object) -> bool:
        return True

    @classmethod
    def encode(cls, value: object) -> object:  # type: ignore[override]
        return _UndeclaredWireEncoder.encode_value(value)

    def compared(self, value: object) -> object:
        return _UndeclaredWireComparer.compare_value(self, value)


class OtherMemberRecord(MalformedRecord):
    """A record naming no member of the family asked to decode it."""

    def preferred_over(self, earlier: MalformedRecord) -> MalformedRecord:
        return earlier

    def kept_over(self, later: MalformedRecord) -> MalformedRecord:
        return later.preferred_over(self)


def _declared_member(
    family: type[_FamilyT],
    name: object,
) -> type[_FamilyT]:
    """A wire name the family's recorded_member does not resolve is malformed data."""
    try:
        return family.recorded_member(name)
    except ValueError as error:
        raise OtherMemberRecord(str(error)) from error


@dataclass(frozen=True, slots=True)
class _FamilyNameDecoder(
    _StringConstructorDecoder[type[DeclaredFamily]],
    _ChoiceDecoder[type[DeclaredFamily]],
    _OpaqueDecoder[type[DeclaredFamily], object],
):
    origins = (type,)
    bound: type[DeclaredFamily] = DeclaredFamily

    def value_schema(self) -> dict[str, JsonValue]:
        return {
            "type": "string",
            "enum": [FieldCodec.encode(value) for _, value in self.editor_choices()],
        }

    def fits_wire(self, data: object) -> bool:
        return data.__class__ is str

    def encode(self, value: object) -> str:
        if not _is_family_class(value):
            raise TypeError(f"Expected DeclaredFamily class, received {value!r}")
        return str(value.selection_key())

    def editor_choices(self) -> tuple[tuple[str, object], ...]:
        return tuple((name, name) for name in self.bound.names())

    def decode(self, data: object) -> type[DeclaredFamily]:
        if data.__class__ is not str:
            raise MalformedRecord("Expected a declared family name.")
        return _declared_member(self.bound, data)

    @classmethod
    def from_annotation(
        cls, target: object, args: tuple[object, ...]
    ) -> ValueDecoder[object]:
        for bound in _declared_family_class_args(args):
            return _FamilyNameDecoder(target, bound)
        first_arg = args[0] if args else _UNDECLARED
        for cls_bound in _nominal_candidates(_is_type, first_arg):
            choices = declared_annotation_choices(target)
            if choices is not None:
                return _TypeChoicesDecoder(target, bound=cls_bound, choices=choices)
        raise UnsupportedFieldType(f"Unsupported JSON type: {target}")

    @classmethod
    def representation_plan(
        cls,
        target: object,
        args: tuple[object, ...],
        representation: type[FieldRepresentation],
    ) -> ValueDecoder[object]:
        del representation
        for bound in _declared_family_class_args(args):
            return cls(target, bound)
        first_arg = args[0] if args else _UNDECLARED
        for cls_bound in _nominal_candidates(_is_type, first_arg):
            return _OpaqueDecoder(target, bound=cls_bound)
        raise UnsupportedFieldType(f"Unsupported JSON type: {target}")

    def external_decoders(self, data: object) -> Iterable[ExternalDecoder]:
        del data
        return FieldCodec.external_decoders(self.bound)



@dataclass(frozen=True, slots=True)
class _TypeChoicesDecoder(
    _StringConstructorDecoder[type[object]],
    _ChoiceDecoder[type[object]],
    _OpaqueDecoder[type[object], object],
):
    choices: AnnotationChoices = field(kw_only=True)

    def value_schema(self) -> dict[str, JsonValue]:
        return {
            "type": "string",
            "enum": [label for label, _ in self.choices.labelled_choices()],
        }

    def fits_wire(self, data: object) -> bool:
        return data.__class__ is str and any(
            label == data for label, _ in self.choices.labelled_choices()
        )

    def encode(self, value: object) -> str:
        if not self.accepts_value(value) or value not in self.choices.choices():
            raise MalformedRecord(
                f"Expected concrete {self.bound.__qualname__} class, received {value!r}"
            )
        return self.choices.label(value)

    def editor_choices(self) -> tuple[tuple[str, object], ...]:
        return tuple((label, label) for label, _ in self.choices.labelled_choices())

    def decode(self, data: object) -> type[object]:
        if data.__class__ is not str:
            raise MalformedRecord(
                f"Expected {self.bound.__qualname__} class name, received {type(data).__name__}"
            )
        try:
            resolved = self.choices.choice_for_label(data)
        except ValueError as exc:
            raise MalformedRecord(str(exc)) from exc
        if not _is_type(resolved):
            raise MalformedRecord(f"Choice {data!r} did not resolve to a class")
        return resolved

@dataclass(frozen=True, slots=True)
class _LiteralDecoder(_ChoiceDecoder[_ValT_co], ValueDecoder[_ValT_co]):
    origins = (Literal,)
    values: tuple[_ValT_co, ...]
    value_plans: tuple[ValueDecoder[object], ...]

    @classmethod
    def from_annotation(cls, target: object, args: tuple[object, ...]) -> ValueDecoder[object]:
        return _LiteralDecoder(
            target,
            args,
            tuple(compile_decoder(item.__class__) for item in args),
        )

    def value_schema(self) -> dict[str, JsonValue]:
        base = FieldCodec.value_schema(self.values[0].__class__)
        return {**base, "enum": [FieldCodec.encode(value) for _, value in self.editor_choices()]}

    def accepts_value(self, value: object) -> bool:
        return any(value.__class__ is item.__class__ and value == item for item in self.values)

    def fits_wire(self, data: object) -> bool:
        return any(plan.fits_wire(data) for plan in self.value_plans)

    def encode(self, value: object) -> object:
        for item, plan in zip(self.values, self.value_plans, strict=True):
            if value.__class__ is item.__class__ and value == item:
                return plan.encode(value)
        raise TypeError(f"Value does not match {self.target}")

    def editor_choices(self) -> tuple[tuple[str, object], ...]:
        return tuple((str(value), value) for value in self.values)

    def decode(self, data: object) -> _ValT_co:
        if self._is_accepted(data):
            return data
        raise MalformedRecord(f"Value does not match {self.target}")


class _SharedValueEncoder(ValueDecoder[_ValT_co]):
    """A decoder whose top-level encode delegates directly to its shared ValueEncoding pass."""

    def encode(self, value: object) -> object:
        return self.encode_shared(value, ValueEncoding())


@dataclass(frozen=True, slots=True)
class UnionDecoder(_SharedValueEncoder[_ValT_co], _ContextDecoder[_ValT_co]):
    origins = (Union, types.UnionType)
    alternatives: tuple[ValueDecoder[_ValT_co], ...]

    @classmethod
    def for_members(cls, members: tuple[type, ...]) -> UnionDecoder[object]:
        return _cached_union_decoder(members)

    def value_schema(self) -> dict[str, JsonValue]:
        raw_args = get_args(self.target)
        present_args = tuple(
            item for item in raw_args if not _is_subclass_candidate(item, OmittedWireValue)
        )
        args = present_args or raw_args
        if len(args) == 1:
            return FieldCodec.value_schema(args[0])
        return FieldCodec.alternatives_schema(
            "anyOf",
            [FieldCodec.value_schema(item) for item in args],
        )

    def sql_checks(self, column: str, quote: Callable[[object], str]) -> tuple[str, ...]:
        alternatives = tuple(
            alternative.sql_checks(column, quote) for alternative in self.alternatives
        )
        if not all(alternatives):
            return ()
        return (
            " OR ".join(
                "(" + " AND ".join(f"({check})" for check in checks) + ")"
                for checks in alternatives
            ),
        )

    def field_paths(self, key: str, seen: set[type]) -> tuple[tuple[str, ...], ...]:
        return tuple(path for member in self.alternatives for path in member.field_paths(key, seen))

    @property
    def accepts_null(self) -> bool:
        return any(alternative.accepts_null for alternative in self.alternatives)

    def fits_wire(self, data: object) -> bool:
        return any(alternative.fits_wire(data) for alternative in self.alternatives)

    @classmethod
    def from_annotation(cls, target: object, args: tuple[object, ...]) -> ValueDecoder[object]:
        return UnionDecoder(target, tuple(compile_decoder(item) for item in args))

    @classmethod
    def representation_plan(
        cls,
        target: object,
        args: tuple[object, ...],
        representation: type[FieldRepresentation],
    ) -> ValueDecoder[object]:
        alternatives = tuple(compile_decoder(Annotated[item, representation]) for item in args)
        return UnionDecoder(target, alternatives)

    def _read_external(self, data: object, record: Mapping[str, object]) -> _ValT_co:
        if any(alternative.accepts_external_value(data) for alternative in self.alternatives):
            return self.decode_bound(data, record)
        return self.decode_candidates(
            data,
            lambda alternative: alternative.decode_external(data, record),
            fits=lambda alternative: alternative.fits_external(data),
        )

    @property
    def editor_annotation(self) -> object:
        return Union[tuple(item.editor_annotation for item in self.alternatives)]  # type: ignore[valid-type]

    def argument_options(self, argument: Argument) -> dict[str, object]:
        return self.alternatives[0].argument_options(argument)

    def accepts_value(self, value: object) -> bool:
        return any(alternative._is_accepted(value) for alternative in self.alternatives)

    def accept_python(self, value: object) -> object:
        if not NullPresence.holds_value(value) or self.accepts_value(value):
            return value
        for alternative in self.alternatives:
            if alternative.accepts_null:
                continue
            candidate = alternative.accept_python(value)
            if candidate is not value and alternative._is_accepted(candidate):
                return candidate
        non_null = tuple(alt for alt in self.alternatives if alt.non_null_alternative)
        if len(non_null) == 1:
            return non_null[0].accept_python(value)
        return value

    def selected(self, value: object) -> ValueDecoder[_ValT_co]:
        for alternative in self.alternatives:
            if alternative._is_accepted(value):
                return alternative
        raise TypeError(f"Value does not match {self.target}")

    def encode_shared(self, value: object, encoding: ValueEncoding) -> object:
        return encoding.encode(self.selected(value), value)

    def compared(self, value: object) -> object:
        return self.selected(value).compared(value)

    def compile_comparison(self, compiled: set[object]) -> None:
        for alternative in self.alternatives:
            alternative.compile_comparison(compiled)

    def shape_refusal(self, data: object) -> MalformedRecord:
        refusals = tuple(alternative.shape_refusal(data) for alternative in self.alternatives)
        refusal = MalformedRecord(
            f"Value does not match {self.target}: " + "; ".join(map(str, refusals))
        )
        refusal.__cause__ = refusals[0]
        return refusal

    def decode_candidates(
        self,
        data: object,
        attempt: Callable[[ValueDecoder[_ValT_co]], _ValT_co],
        *,
        fits: Callable[[ValueDecoder[_ValT_co]], bool],
    ) -> _ValT_co:
        candidates = tuple(alt for alt in self.alternatives if fits(alt))
        if not candidates:
            raise self.shape_refusal(data)
        errors: list[MalformedRecord] = []
        try:
            for alternative in candidates:
                try:
                    return attempt(alternative)
                except MalformedRecord as error:
                    errors[:] = [errors[0].kept_over(error) if errors else error]
            chosen = errors[0]
            raise MalformedRecord(f"Value does not match {self.target}: {chosen}") from chosen
        finally:
            errors.clear()
            chosen = MalformedRecord()

    @boundary_decoder
    def decode(self, data: object) -> _ValT_co:
        return self.decode_bound(data, {})

    def decode_bound(self, data: object, context: Mapping[str, object]) -> _ValT_co:
        decoded = self.decode_candidates(
            data,
            lambda alternative: alternative.decode_bound(data, context),
            fits=lambda alternative: alternative.fits_wire(data),
        )
        self._enforce_constraints(decoded)
        return decoded


@cache
def _cached_union_decoder(members: tuple[type, ...]) -> UnionDecoder[object]:
    items: tuple[object, ...] = members
    union_target: object = reduce(operator.or_, items)
    return UnionDecoder(
        union_target,
        tuple(compile_decoder(member) for member in members),
    )


@dataclass(frozen=True, slots=True)
class _ArrayDecoder(_SharedValueEncoder[_IterT]):
    container: ClassVar[type]
    items: tuple[ValueDecoder[object], ...]

    def field_paths(self, key: str, seen: set[type]) -> tuple[tuple[str, ...], ...]:
        return tuple(("[]", *path) for item in self.items for path in item.field_paths(key, seen))

    def value_schema(self) -> dict[str, JsonValue]:
        return {"type": "array", "items": FieldCodec.value_schema(self.items[0].schema_target)}

    def fits_wire(self, data: object) -> TypeIs[list[object]]:
        return _is_list(data)

    def shape_refusal(self, data: object) -> MalformedRecord:
        return MalformedRecord("Expected a JSON array.")

    @classmethod
    def from_annotation(cls, target: object, args: tuple[object, ...]) -> ValueDecoder[_IterT]:
        return cls(target, tuple(compile_decoder(item) for item in (args or (None,))))

    @classmethod
    def representation_plan(
        cls,
        target: object,
        args: tuple[object, ...],
        representation: type[FieldRepresentation],
    ) -> ValueDecoder[_IterT]:
        del target, args, representation
        return _OpaqueDecoder[_IterT, type](cls.container)

    def _read_external(self, data: object, record: Mapping[str, object]) -> _IterT:
        return self.decode_items(
            data,
            lambda plan, value: plan.decode_external(value, record),
        )

    def accepts_value(self, value: object) -> bool:
        return isinstance(value, self.container)

    def encode_shared(self, value: object, encoding: ValueEncoding) -> list[object]:
        return self.encode_items(
            _nominal_require(
                _is_iterable,
                value,
                lambda raw: TypeError(f"Expected iterable, received {raw.__class__.__name__}"),
            ),
            encoding,
        )

    def compared(self, value: object) -> list[object]:
        items = list(
            _nominal_require(
                _is_iterable,
                value,
                lambda raw: TypeError(f"Expected iterable, received {raw.__class__.__name__}"),
            )
        )
        return [plan.comparison(item) for plan, item in self.plan_items(items)]

    def compile_comparison(self, compiled: set[object]) -> None:
        for plan in self.items:
            plan.compile_comparison(compiled)

    def decode(self, data: object) -> _IterT:
        if not self.fits_wire(data):
            raise _ArrayDecoder.shape_refusal(self, data)
        construct: Callable[[Iterable[object]], _IterT] = self.container
        return self.items[0].decode_array(data, construct)

    def encode_items(self, items: Iterable[object], encoding: ValueEncoding) -> list[object]:
        return self.items[0].encode_array(items, encoding)

    def decode_items(
        self,
        data: object,
        read: Callable[[ValueDecoder[object], object], object],
    ) -> _IterT:
        if not self.fits_wire(data):
            raise _ArrayDecoder.shape_refusal(self, data)
        construct: Callable[[Iterable[object]], _IterT] = self.container
        return construct(read(plan, value) for plan, value in self.plan_items(data))

    def plan_items(self, data: list[object]) -> Iterable[tuple[ValueDecoder[object], object]]:
        return ((self.items[0], value) for value in data)


class _FrozenSetDecoder(_ArrayDecoder[frozenset[object]]):
    origins = (frozenset,)
    container = frozenset

    def encode_shared(self, value: object, encoding: ValueEncoding) -> list[object]:
        return sorted(
            self.encode_items(
                _nominal_require(
                    _is_iterable,
                    value,
                    lambda raw: TypeError(f"Expected iterable, received {raw.__class__.__name__}"),
                ),
                encoding,
            ),
            key=FieldCodec.compact,
        )

    def compared(self, value: object) -> list[object]:
        return sorted(super().compared(value), key=repr)


class _ListDecoder(_ArrayDecoder[list[object]]):
    origins = (list,)
    container = list


class _TupleDecoder(_ArrayDecoder[tuple[E, ...]], Generic[E]):
    origins = (tuple,)
    container = tuple

    @classmethod
    def from_annotation(
        cls, target: object, args: tuple[object, ...]
    ) -> ValueDecoder[tuple[E, ...]]:
        if target is tuple:
            return _VariadicTupleDecoder(target, (compile_decoder(None),))
        if len(args) == 2 and args[1] is Ellipsis:
            return _VariadicTupleDecoder(target, (compile_decoder(args[0]),))
        return _FixedTupleDecoder(target, tuple(compile_decoder(item) for item in args))


class _VariadicTupleDecoder(_TupleDecoder[E]):
    """The inherited item decoder applies to every tuple element."""

    def accept_python(self, value: object) -> object:
        if value.__class__ in (list, tuple):
            item_plan = self.items[0]
            return tuple(item_plan.accept_python(item) for item in value)
        return value

    def argument_options(self, argument: Argument) -> dict[str, object]:
        if "nargs" in argument.options:
            return self.items[0].argument_options(argument)
        return super().argument_options(argument)


class _FixedTupleDecoder(_TupleDecoder[E]):
    def accept_python(self, value: object) -> object:
        if value.__class__ in (list, tuple):
            items = tuple(value)
            if len(items) == len(self.items):
                return tuple(
                    plan.accept_python(item) for plan, item in zip(self.items, items, strict=True)
                )
            return items
        return value

    def value_schema(self) -> dict[str, JsonValue]:
        if not self.items:
            return {"type": "array", "maxItems": 0}
        return {
            "type": "array",
            "prefixItems": [FieldCodec.value_schema(plan.schema_target) for plan in self.items],
            "minItems": len(self.items),
            "maxItems": len(self.items),
        }

    def fits_wire(self, data: object) -> TypeIs[list[object]]:
        return super().fits_wire(data) and len(data) == len(self.items)

    def shape_refusal(self, data: object) -> MalformedRecord:
        if super().fits_wire(data):
            return MalformedRecord("Tuple length does not match declaration")
        return super().shape_refusal(data)

    def plan_items(self, data: list[object]) -> Iterable[tuple[ValueDecoder[object], object]]:
        if not self.fits_wire(data):
            raise self.shape_refusal(data)
        return tuple(zip(self.items, data, strict=True))

    def decode(self, data: object) -> tuple[E, ...]:
        return self.decode_items(data, lambda plan, value: plan.decode_bound(value, {}))

    def encode_items(self, items: Iterable[object], encoding: ValueEncoding) -> list[object]:
        return [encoding.encode(plan, item) for plan, item in zip(self.items, items, strict=True)]


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise MalformedRecord("Duplicate JSON field")
    return result


_STRICT_JSON_DECODER = json.JSONDecoder(object_pairs_hook=_unique_object)


def _object_entries(data: object) -> Iterable[tuple[object, object]]:
    return _require_record_object(data, "Expected a JSON object.").items()


class _PairEntriesIngress(MroDispatch):
    @classmethod
    def entries(cls, data: object) -> Iterable[tuple[object, object]]:
        return cls.handler_for(data.__class__)(data)

    @handles(dict)
    @staticmethod
    def from_dict(data: dict[object, object]) -> Iterable[tuple[object, object]]:
        return data.items()

    @handles(list)
    @staticmethod
    def from_list(rows: list[object]) -> Iterable[tuple[object, object]]:
        pairs: list[tuple[object, object]] = []
        for pair in rows:
            if not _is_list(pair) or len(pair) != 2:
                raise MalformedRecord("Expected a JSON object or an array of key-value pairs.")
            pairs.append((pair[0], pair[1]))
        return pairs

    @handles(object)
    @staticmethod
    def other(data: object) -> Iterable[tuple[object, object]]:
        del data
        raise MalformedRecord("Expected a JSON object or an array of key-value pairs.")


def _object_or_pair_entries(data: object) -> Iterable[tuple[object, object]]:
    return _PairEntriesIngress.entries(data)


@dataclass(frozen=True, slots=True)
class _DictDecoder(ValueDecoder[dict[K, V]], Generic[K, V]):
    key: ValueDecoder[K]
    value: ValueDecoder[V]
    arguments: tuple[object, object]
    origins = (dict, Mapping, MutableMapping)

    def field_paths(self, key: str, seen: set[type]) -> tuple[tuple[str, ...], ...]:
        return tuple(("*", *path) for path in self.value.field_paths(key, seen))

    @staticmethod
    @abstractmethod
    def wire_mapping(entries: Iterable[tuple[object, object]]) -> object: ...

    def argument_options(self, argument: Argument) -> dict[str, object]:
        return {"type": FieldCodec.parse}

    @classmethod
    def from_annotation(cls, target: object, args: tuple[object, ...]) -> ValueDecoder[object]:
        key, value = args or (str, None)
        if key is str:
            return _StringKeyDictDecoder(
                target, compile_decoder(str), compile_decoder(value), (key, value)
            )
        return _PairKeyDictDecoder(
            target,
            compile_decoder(key),
            compile_decoder(value),
            (key, value),
        )

    @classmethod
    def representation_plan(
        cls,
        target: object,
        args: tuple[object, ...],
        representation: type[FieldRepresentation],
    ) -> ValueDecoder[dict[K, V]]:
        del target, args, representation
        return _OpaqueDecoder[dict[K, V], type](dict)

    def accepts_value(self, value: object) -> bool:
        origin_cls = get_origin(self.target) or self.target
        return _is_type(origin_cls) and isinstance(value, origin_cls)

    def compile_comparison(self, compiled: set[object]) -> None:
        self.key.compile_comparison(compiled)
        self.value.compile_comparison(compiled)

    def compared(self, value: object) -> list[tuple[object, object]]:
        mapping = _nominal_require(
            _is_mapping,
            value,
            lambda raw: TypeError(f"Expected mapping, received {raw.__class__.__name__}"),
        )
        pairs = [(self.key.comparison(k), self.value.comparison(v)) for k, v in mapping.items()]
        return sorted(pairs, key=lambda pair: repr(pair[0]))

    def decode(self, data: object) -> dict[K, V]:
        return self.decode_entries(
            data,
            lambda key: self.key.decode_bound(key, {}),
            lambda value: self.value.decode_bound(value, {}),
        )

    def _read_external(self, data: object, record: Mapping[str, object]) -> dict[K, V]:
        return self.decode_entries(
            data,
            lambda key: self.key.decode_external(key, record),
            lambda value: self.value.decode_external(value, record),
        )

    @staticmethod
    @abstractmethod
    def entries(data: object) -> Iterable[tuple[object, object]]:
        """The wire entries, as the key kind spells them: an object or a list of pairs."""

    def decode_entries(
        self,
        data: object,
        read_key: Callable[[object], K],
        read_value: Callable[[object], V],
    ) -> dict[K, V]:
        return {read_key(key): read_value(value) for key, value in self.entries(data)}

    def decode_keys(
        self,
        data: object,
        keys: object,
        selections: Mapping[tuple[type, str], object],
    ) -> dict[K, V]:
        encoded = tuple(
            FieldCodec.encode(key)
            for key in _nominal_require(
                _is_iterable,
                keys,
                lambda raw: TypeError(f"Expected iterable, received {raw.__class__.__name__}"),
            )
        )
        decoded = {
            self.key.decode_bound(key, {}): self.value.decode_selected(value, selections)
            for key, value in self.entries(data)
            if key in encoded
        }
        self._enforce_constraints(decoded)
        return decoded


class _ObjectWireDecoder(ValueDecoder[_ValT_co]):
    """A decoder whose wire representation is a JSON object."""

    __slots__ = ()

    def fits_wire(self, data: object) -> TypeGuard[dict[str, object]]:
        return _is_dict(data)


class _StringKeyDictDecoder(_ObjectWireDecoder[dict[str, object]], _DictDecoder[str, object]):
    def value_schema(self) -> dict[str, JsonValue]:
        return {
            "type": "object",
            "additionalProperties": FieldCodec.value_schema(self.arguments[1]),
        }

    entries = staticmethod(_object_entries)

    @staticmethod
    def wire_mapping(entries: Iterable[tuple[object, object]]) -> dict[str, object]:
        return {str(k): v for k, v in entries}

    def encode(self, value: object) -> dict[str, object]:
        mapping = _nominal_require(
            _is_mapping,
            value,
            lambda raw: TypeError(f"Expected mapping, received {raw.__class__.__name__}"),
        )
        return self.wire_mapping((key, self.value.encode(item)) for key, item in mapping.items())

    def encode_document(self, value: object) -> dict[str, object]:
        mapping = _nominal_require(
            _is_mapping,
            value,
            lambda raw: TypeError(f"Expected mapping, received {raw.__class__.__name__}"),
        )
        return {str(key): self.value.encode_document(item) for key, item in mapping.items()}

    def _decode_document_body(self, data: object) -> dict[str, object]:
        return {
            self.key.decode_bound(key, {}): self.value.decode_document(value)
            for key, value in self.entries(data)
        }


class _PairKeyDictDecoder(_DictDecoder[K, V]):
    def value_schema(self) -> dict[str, JsonValue]:
        return {
            "type": "array",
            "items": {
                "type": "array",
                "prefixItems": [FieldCodec.value_schema(argument) for argument in self.arguments],
                "minItems": 2,
                "maxItems": 2,
            },
        }

    entries = staticmethod(_object_or_pair_entries)

    def fits_wire(self, data: object) -> bool:
        return _is_dict(data) or _is_list(data)

    @staticmethod
    def wire_mapping(entries: Iterable[tuple[object, object]]) -> list[list[object]]:
        return [[key, value] for key, value in entries]

    def encode(self, value: object) -> list[list[object]]:
        mapping = _nominal_require(
            _is_mapping,
            value,
            lambda raw: TypeError(f"Expected mapping, received {raw.__class__.__name__}"),
        )
        return self.wire_mapping(
            (self.key.encode(key), self.value.encode(item)) for key, item in mapping.items()
        )


@dataclass(frozen=True, slots=True)
class _TaggedDocumentForm(Generic[_FamilyT]):
    """Family document form: requires the family discriminator tag."""

    decoder: _FamilyRecordDecoder[_FamilyT]

    def fits_wire(self, data: object) -> bool:
        return False

    def shape_refusal(self, data: object) -> MalformedRecord:
        if _is_dict(data):
            return MalformedRecord(
                f"Expected a string family {self.decoder.target.family_discriminator}."
            )
        return MalformedRecord("Expected a family object.")

    def encode_document(self, value: _FamilyT) -> object:
        return self.decoder.encode(value)

    def decode_document(self, data: object) -> _FamilyT:
        return self.decoder.decode(data)


class _LeafDocumentForm(_TaggedDocumentForm[_FamilyT]):
    """A directly declared leaf document omits its family selector."""

    @property
    def leaf(self) -> ValueDecoder[object]:
        """The decoder of the record this document declares directly."""
        return _member_decoders[self.decoder.target]

    def fits_wire(self, data: object) -> bool:
        return self.leaf.fits_wire(data)

    def shape_refusal(self, data: object) -> MalformedRecord:
        # The direct leaf form is this document's declared shape.
        return self.leaf.shape_refusal(data)

    def encode_document(self, value: _FamilyT) -> object:
        return _member_decoders[type(value)].encode(value)

    def decode_document(self, data: object) -> _FamilyT:
        decoded = self.leaf.decode_bound(data, {})
        if not isinstance(decoded, self.decoder.target):
            raise MalformedRecord(
                f"Expected {self.decoder.target.__name__}, received {decoded.__class__.__name__}"
            )
        return decoded


@dataclass(frozen=True, slots=True)
class _FamilyRecordDecoder(_SharedValueEncoder[_FamilyT], _ContextDecoder[_FamilyT]):
    """The encoded object carries its member's name under the family tag."""

    target: type[_FamilyT]

    def _document(self) -> _TaggedDocumentForm[_FamilyT]:
        """Resolve leaf-vs-family document form lazily so value encoding never walks a
        distributed family's discovery package."""
        return (
            _LeafDocumentForm(self) if self.target.is_leaf_document() else _TaggedDocumentForm(self)
        )

    def field_paths(self, key: str, seen: set[type]) -> tuple[tuple[str, ...], ...]:
        return tuple(
            path
            for member in self.target.members_with(self.target)
            for path in _member_decoders[member].field_paths(key, seen)
        )

    def value_schema(self) -> dict[str, JsonValue]:
        return _build_family_schema(self.target)

    def tagged(self, data: object) -> TypeGuard[dict[str, object]]:
        return _is_dict(data) and _is_str(data.get(self.target.family_discriminator))

    def fits_wire(self, data: object) -> bool:
        return self.tagged(data) or self._document().fits_wire(data)

    def encode_shared(self, value: object, encoding: ValueEncoding) -> dict[str, object]:
        if not isinstance(value, self.target):
            raise MalformedRecord(
                f"Expected {self.target.__name__}, received {value.__class__.__name__}"
            )
        encoded_body = _require_record_object(
            encoding.encode(_member_decoders[value.__class__], value)
        )
        return {**value.record_tag(), **encoded_body}

    def encode_document(self, value: object) -> object:
        if not isinstance(value, self.target):
            raise MalformedRecord(
                f"Expected {self.target.__name__}, received {value.__class__.__name__}"
            )
        return self._document().encode_document(value)

    def _decode_document_body(self, data: object) -> _FamilyT:
        return self._document().decode_document(data)

    def compared(self, value: object) -> object:
        return _member_decoders[type(value)].compared(value)

    def compile_comparison(self, compiled: set[object]) -> None:
        for member in self.target.members_with(self.target):
            _member_decoders[member].compile_comparison(compiled)

    def editor_choices(self) -> tuple[tuple[str, object], ...]:
        return tuple(
            (member.display_label(), {self.target.family_discriminator: member.selection_key()})
            for member in self.target.members_with(self.target)
        )

    def select_editor(self, unrestricted: EditorT, choices: EditorT) -> EditorT:
        members = self.target.members_with(self.target)
        if members and all(is_dataclass(member) and not fields(member) for member in members):
            return choices
        return unrestricted

    def argument_options(self, argument: Argument) -> dict[str, object]:
        """Every member is a command-line choice, labelled or not."""
        return {"choices": list(self.target.names())}

    def argument_text(self, encoded: object) -> object:
        return _require_record_object(encoded)[self.target.family_discriminator]

    def argument_payload(self, text: object) -> object:
        return {self.target.family_discriminator: text}

    def shape_refusal(self, data: object) -> MalformedRecord:
        return self._document().shape_refusal(data)

    def member(self, data: object) -> tuple[type[_FamilyT], dict[str, object]]:
        if not self.tagged(data):
            raise _TaggedDocumentForm(self).shape_refusal(data)
        tag = self.target.family_discriminator
        return _declared_member(self.target, data[tag]), {
            key: value for key, value in data.items() if key != tag
        }

    def decode_bound(self, data: object, context: Mapping[str, object]) -> _FamilyT:
        member, payload = self.member(data)
        decoded = _member_decoders[member].decode_bound(payload, context)
        if not isinstance(decoded, self.target):
            raise MalformedRecord(
                f"Expected {self.target.__name__}, received {decoded.__class__.__name__}"
            )
        self._enforce_constraints(decoded)
        return decoded


@dataclass(frozen=True, slots=True)
class _RecordDecoder(
    _ObjectWireDecoder[_ValT_co], _SharedValueEncoder[_ValT_co], _ContextDecoder[_ValT_co]
):
    """A dataclass record. Its plan is looked up at decode time, so a
    record that contains itself compiles without recursion."""

    target: type[_ValT_co]

    def value_schema(self) -> dict[str, JsonValue]:
        return FieldCodec.record_schema(self.target)

    @property
    def plan(self) -> _RecordPlan:
        return FieldCodec._record_plan(self.target)

    def fits_wire(self, data: object) -> TypeGuard[dict[str, object]]:
        if not _is_dict(data):
            return False
        plan = self.plan
        return plan.required_wire_keys <= data.keys() <= plan.accepted_keys

    @cached_property
    def compared_fields(self) -> tuple[FieldPlan, ...]:
        """The compiled decoder owns the compared-only view's lifetime. Class metadata
        and excluded context never enter this view; FieldPlan owns its value decoders."""
        return FieldCodec.compared_fields(self.target)

    def encode_shared(self, value: object, encoding: ValueEncoding) -> dict[str, object]:
        if not isinstance(value, self.target):
            raise MalformedRecord(f"Expected {self.target.__name__} record")
        result = self.plan.encoded_with(value, WireExclude, encoding)
        projections = FieldCodec.projections(self.target, WireExclude)
        for name, member in projections.items():
            result[member.wire_name] = FieldCodec.encode(getattr(value, name))
        return result

    def compared(self, value: object) -> object:
        # Each compared field compares through its declared type. Value decoders
        # compile per field on demand, so excluded live readers never compile.
        return tuple(
            (entry.name, entry.value.comparison(entry.current(value)))
            for entry in self.compared_fields
        )

    def compile_comparison(self, compiled: set[object]) -> None:
        if self.target in compiled:
            return
        compiled.add(self.target)
        for entry in self.compared_fields:
            entry.value.compile_comparison(compiled)

    def field_paths(self, key: str, seen: set[type]) -> tuple[tuple[str, ...], ...]:
        if self.target in seen:
            return ()
        seen.add(self.target)
        return tuple(path for entry in self.plan.bindings for path in entry.field_paths(key, seen))

    def missing_fields(self, data: dict[str, object]) -> dict[str, str]:
        return {
            key: f"Missing required fields for {self.target.__name__}: {key}; "
            f"fix: {self.plan.contributors[key].fix}"
            for key in self.plan.required_wire_keys.difference(data)
        }

    def unknown_fields(self, data: dict[str, object]) -> tuple[UnknownField, ...]:
        return tuple(UnknownField(self, (key,)) for key in data.keys() - self.plan.accepted_keys)

    def shape_refusal(self, data: object) -> MalformedRecord:
        if self.fits_wire(data):
            return MalformedRecord(f"Invalid {self.target.__name__} record.")
        return MalformedRecord("Expected a record object.")

    def checked(self, data: object) -> dict[str, object]:
        if not self.fits_wire(data):
            raise self.shape_refusal(data)
        return data

    def decode_bound(self, data: object, context: Mapping[str, object]) -> _ValT_co:
        return self.decode_entries(data, self.plan.bindings, {}, context, {})

    def decode_selected(
        self,
        data: object,
        selections: Mapping[tuple[type, str], object],
        *,
        context: Mapping[str, object] = {},
        field_types: Mapping[str, type[object]] = types.MappingProxyType({}),
    ) -> _ValT_co:
        return self.decode_entries(data, self.plan.bindings, selections, context, field_types)

    def _decode_fast(
        self,
        data: dict[str, object],
        entries: tuple[FieldPlan, ...],
        context: Mapping[str, object],
    ) -> _ValT_co:
        values: dict[str, object] = {}
        problems: dict[str, str] = {}
        unknown: list[UnknownField] = []
        for entry in entries:
            try:
                entry.decode_into(values, data, context)
            except MalformedRecord as refused:
                entry.locate(problems, refused)
                unknown.extend(entry.unknown_under(refused, self))
        if problems or unknown:
            raise RecordProblems(problems, tuple(unknown))
        constructed = FieldCodec.construct(self.target, values)
        self._enforce_constraints(constructed)
        return constructed

    def decode_entries(
        self,
        data_in: object,
        entries: tuple[FieldPlan, ...],
        selections: Mapping[tuple[type, str], object],
        context: Mapping[str, object],
        field_types: Mapping[str, type[object]],
    ) -> _ValT_co:
        if not _is_dict(data_in):
            raise MalformedRecord("Expected a record object; fix: supply a JSON object.")
        data = data_in
        plan = self.plan
        if not selections and not field_types:
            if plan.required_wire_keys <= data.keys() <= plan.accepted_keys:
                return self._decode_fast(data, entries, context)
        problems = self.missing_fields(data)
        unknown = list(self.unknown_fields(data))
        target = self.target
        values = {}
        for entry in entries:
            key = (target, entry.name)
            try:
                if entry.name in field_types:
                    narrowed = compile_decoder(field_types[entry.name])
                    values.update(
                        entry.decoded_using(
                            data,
                            lambda raw: narrowed.decode_bound(raw, context),
                        )
                    )
                else:
                    values.update(
                        entry.decoded_selected(data, selections[key], selections)
                        if key in selections
                        else entry.decoded_bound(data, context)
                    )
            except MalformedRecord as refused:
                entry.locate(problems, refused)
                unknown.extend(entry.unknown_under(refused, self))
        if problems or unknown:
            raise RecordProblems(problems, tuple(unknown))
        constructed = FieldCodec.construct(target, values)
        self._enforce_constraints(constructed)
        return constructed


@dataclass(frozen=True, slots=True)
class _BaseEnumDecoder(ValueDecoder[Enum]):
    target: type[Enum]
    value_plan: ValueDecoder[object]

    def value_schema(self) -> dict[str, JsonValue]:
        raw_values = [value for _, value in self.editor_choices()]
        encoded_values: list[JsonValue] = [FieldCodec.encode(item) for item in raw_values]
        return {**FieldCodec.value_schema(raw_values[0].__class__), "enum": encoded_values}

    @classmethod
    def from_annotation(cls, target: object, args: tuple[object, ...]) -> ValueDecoder[Enum]:
        del args
        enum_cls = _nominal_require(
            _is_enum_class,
            target,
            lambda raw: UnsupportedFieldType(f"Unsupported Enum type: {raw}"),
        )
        value_types = tuple(dict.fromkeys(member.value.__class__ for member in enum_cls))
        return cls(enum_cls, UnionDecoder.for_members(value_types))

    def encode(self, value: object) -> object:
        if not isinstance(value, self.target):
            raise TypeError(f"Expected {self.target.__name__}, received {value.__class__.__name__}")
        return self.value_plan.encode(value.value)

    def editor_choices(self) -> tuple[tuple[str, object], ...]:
        return tuple((str(member.value), member.value) for member in self.target)

    def decode(self, data: object) -> Enum:
        with MalformedRecord.refusing(f"Invalid {self.target.__name__}"):
            return self.target(data)


class _EnumDecoder(_ChoiceDecoder[Enum], _BaseEnumDecoder):
    __slots__ = ()
    origins = (Enum,)


class _IntFlagDecoder(_BaseEnumDecoder):
    """Declared flags support combinations beyond their individually named values."""

    __slots__ = ()
    origins = (IntFlag,)


class _ConstraintExtractor(MroDispatch):
    @handles(Interval, Len)
    def grouped(self, item: Interval | Len, found: list[object]) -> object:
        found.extend(item)
        return self.DISCARD

    @handles(BaseMetadata, AnnotationChoices)
    def atomic(self, item: object, found: list[object]) -> object:
        found.append(item)
        return self.DISCARD

    @handles(object)
    def ignore(self, item: object, found: list[object]) -> object:
        del item, found
        return self.DISCARD


_CONSTRAINT_EXTRACTOR = _ConstraintExtractor()


class _ConstraintSchema(MroDispatch):
    @handles(Ge)
    def ge(self, item: Ge, schema: dict[str, JsonValue]) -> object:
        schema.update({"minimum": FieldCodec.encode(item.ge)})
        return self.DISCARD

    @handles(Gt)
    def gt(self, item: Gt, schema: dict[str, JsonValue]) -> object:
        schema.update({"exclusiveMinimum": FieldCodec.encode(item.gt)})
        return self.DISCARD

    @handles(Le)
    def le(self, item: Le, schema: dict[str, JsonValue]) -> object:
        schema.update({"maximum": FieldCodec.encode(item.le)})
        return self.DISCARD

    @handles(Lt)
    def lt(self, item: Lt, schema: dict[str, JsonValue]) -> object:
        schema.update({"exclusiveMaximum": FieldCodec.encode(item.lt)})
        return self.DISCARD

    @handles(MinLen)
    def min_len(self, item: MinLen, schema: dict[str, JsonValue]) -> object:
        key = "minItems" if schema.get("type") == "array" else "minLength"
        schema.update({key: item.min_length})
        return self.DISCARD

    @handles(MaxLen)
    def max_len(self, item: MaxLen, schema: dict[str, JsonValue]) -> object:
        key = "maxItems" if schema.get("type") == "array" else "maxLength"
        schema.update({key: item.max_length})
        return self.DISCARD

    @handles(AnnotationChoices)
    def choices(self, item: AnnotationChoices, schema: dict[str, JsonValue]) -> object:
        schema.update({"enum": [FieldCodec.encode(choice) for choice in item.choices()]})
        return self.DISCARD

    @handles(object)
    def ignore(self, item: object, schema: dict[str, JsonValue]) -> object:
        del item, schema
        return self.DISCARD


_CONSTRAINT_SCHEMA = _ConstraintSchema()


@cache
def _extract_value_constraints(annotation: object) -> tuple[object, ...]:
    if _is_json_value_alias(annotation):
        return ()
    unwrapped = annotation if get_origin(annotation) is Annotated else unwrap_type_alias(annotation)
    if get_origin(unwrapped) is not Annotated:
        return ()
    inner, *metadata = get_args(unwrapped)
    found: list[object] = (
        [] if _is_json_value_alias(inner) else list(_extract_value_constraints(inner))
    )
    for item in metadata:
        _CONSTRAINT_EXTRACTOR.dispatch_sync(item, found)
    return tuple(found)


def _apply_constraint_schemas(
    base_schema: dict[str, JsonValue],
    constraints: tuple[object, ...],
) -> dict[str, JsonValue]:
    if not constraints:
        return base_schema
    patched = dict(base_schema)
    for item in constraints:
        _CONSTRAINT_SCHEMA.dispatch_sync(item, patched)
    return patched


class _RepresentedConstraintFilter(MroDispatch):
    @classmethod
    def keep(cls, constraints: tuple[object, ...]) -> tuple[object, ...]:
        return tuple(item for item in constraints if cls.handler_for(item.__class__)(item))

    @handles(AnnotationChoices)
    @staticmethod
    def drop_choices(item: AnnotationChoices) -> bool:
        del item
        return False

    @handles(object)
    @staticmethod
    def keep_constraint(item: object) -> bool:
        del item
        return True


def _build_value_schema(annotation: object) -> dict[str, JsonValue]:
    declared, representation = FieldCodec.representation(annotation)
    constraints = representation.filter_schema_constraints(_extract_value_constraints(annotation))
    return SchemaDefinitions.value(
        (declared, representation, constraints),
        lambda: _apply_constraint_schemas(representation.schema_for(declared), constraints),
    )


@cache
def _compile_decoder(annotation: object) -> ValueDecoder[object]:
    declared, representation = FieldCodec.representation(annotation)
    decoder = representation.decoder_for(annotation, declared)
    constraints = _extract_value_constraints(annotation)
    if constraints:
        return replace(decoder, constraints=constraints, constrained_annotation=annotation)
    return decoder


@overload
def compile_decoder(annotation: TypeForm[T]) -> ValueDecoder[T]: ...


@overload
def compile_decoder(annotation: object) -> ValueDecoder[object]: ...


def compile_decoder(annotation: object) -> ValueDecoder[object]:
    return _compile_decoder(annotation)


def _structural_decoder(annotation: object) -> ValueDecoder[object]:
    try:
        decoder = ValueDecoder.annotation_class(annotation)
    except KeyError:
        pass
    else:
        return decoder.from_annotation(annotation, get_args(annotation))
    for family_cls in _nominal_candidates(_is_family_class, annotation):
        return _FamilyRecordDecoder(family_cls)
    return _member_decoders[annotation]


@dataclass(frozen=True, slots=True)
class _PydanticDecoder(ValueDecoder[object]):
    target: type[_PydanticBaseModel]

    def value_schema(self) -> dict[str, JsonValue]:
        identity = quote(f"{self.target.__module__}.{self.target.__qualname__}", safe="")
        return {
            "$id": f"urn:python-schema:{identity}",
            **FieldCodec.decode(
                dict[str, JsonValue],
                self.target.model_json_schema(by_alias=True, mode="validation"),
            ),
        }

    @boundary_decoder
    def decode(self, data: object) -> object:
        with MalformedRecord.refusing(f"Invalid {self.target.__name__}"):
            return self.target.model_validate(data)

    def encode(self, value: object) -> object:
        if not isinstance(value, self.target):
            raise TypeError(f"Expected {self.target.__name__}, received {value.__class__.__name__}")
        return value.model_dump(mode="json", by_alias=True, exclude_none=True)


class _PythonInitCheck(MroDispatch):
    @classmethod
    def has_python_init(cls, target: type) -> bool:
        init_slot: object = target.__init__
        return bool(cls.handler_for(init_slot.__class__)(init_slot))

    @handles(types.FunctionType)
    @staticmethod
    def from_function(fn: types.FunctionType) -> bool:
        del fn
        return True

    @handles(object)
    @staticmethod
    def from_builtin(fn: object) -> bool:
        del fn
        return False


class _ExceptionTypeDispatch(MroDispatch):
    @classmethod
    def as_exception_class(cls, candidate: type) -> tuple[type[Exception], ...]:
        return cls.handler_for(candidate)(candidate)

    @handles(Exception)
    @staticmethod
    def is_exc(candidate: type[Exception]) -> tuple[type[Exception], ...]:
        return (candidate,)

    @handles(object)
    @staticmethod
    def not_exc(candidate: type) -> tuple[type[Exception], ...]:
        del candidate
        return ()

    @classmethod
    def stateless_bases(cls, candidate: type) -> Iterator[type[Exception]]:
        for exc_cls in cls.as_exception_class(candidate):
            if DeclaredError in exc_cls.__mro__ or _PythonInitCheck.has_python_init(exc_cls):
                for base in exc_cls.__bases__:
                    yield from cls.stateless_bases(base)
            else:
                yield exc_cls


class ReportedError(Exception, metaclass=ProjectedMroMeta):
    reports: ClassVar[type[BaseException]] = Exception

    @classmethod
    def _reporting_table(cls) -> dict[type[BaseException], type[ReportedError]]:
        table: dict[type[BaseException], type[ReportedError]] = {Exception: ReportedError}
        pending = list(ReportedError.__subclasses__())
        while pending:
            sub = pending.pop()
            parent_reports = {
                base.reports for base in sub.__bases__ if issubclass(base, ReportedError)
            }
            if sub.reports not in parent_reports:
                table[sub.reports] = sub
            pending.extend(sub.__subclasses__())
        return table

    @classmethod
    def reporting_for(cls, target: type[BaseException]) -> type[ReportedError]:
        table = cls._reporting_table()
        if target not in table:
            raise MalformedRecord(f"No reported error is declared for {target.__name__}")
        return table[target]

    @classmethod
    def report(cls, kind: str, message: str, target: type[BaseException]) -> ReportedError:
        reported = cls.reporting_for(target)
        module, _, name = kind.rpartition(".")
        candidate = vars(sys.modules[module]).get(name) if module in sys.modules else _UNDECLARED
        for loaded_cls in _nominal_candidates(_is_type, candidate):
            for exc_cls in _ExceptionTypeDispatch.as_exception_class(loaded_cls):
                standing = cls.standing_for(exc_cls)
                if target in standing.__mro__:
                    reported = standing
        return reported(kind, message)

    @classmethod
    def standing_for(cls, named: type[Exception]) -> type[ReportedError]:
        """The reported error that is also a ``named``: the one declared beside it, or projected."""
        table = cls._reporting_table()
        if named in table:
            return table[named]
        projected = ReportedError.project_mro(
            cls.stateless(named),
            name_suffix=named.__name__,
        )
        if _is_reported_error_subclass(projected):
            return projected
        return ReportedError

    @classmethod
    def stateless(cls, named: type) -> Iterator[type[Exception]]:
        yield from _ExceptionTypeDispatch.stateless_bases(named)

    def __init__(self, kind: str, message: str) -> None:
        Exception.__init__(self, kind, message)
        self.kind, self.message = kind, message

    def __reduce__(
        self,
    ) -> tuple[
        Callable[..., ReportedError], tuple[str, str, type[BaseException]], dict[str, object]
    ]:
        return (
            ReportedError.report,
            (self.kind, self.message, self.__class__.reports),
            self.__dict__,
        )

    def __str__(self) -> str:
        return f"{self.kind}: {self.message}"


def _is_reported_error_subclass(candidate: type) -> TypeIs[type[ReportedError]]:
    return ReportedError in candidate.__mro__


class ReportedValueError(ReportedError, ValueError):
    reports = ValueError


class ReportedTypeError(ReportedError, TypeError):
    reports = TypeError


class ReportedLookupError(ReportedError, LookupError):
    reports = LookupError


class ReportedKeyError(ReportedLookupError, KeyError):
    reports = KeyError


class ReportedIndexError(ReportedLookupError, IndexError):
    reports = IndexError


class ReportedRuntimeError(ReportedError, RuntimeError):
    reports = RuntimeError


class ReportedNotImplementedError(ReportedError, NotImplementedError):
    reports = NotImplementedError


class ReportedOSError(ReportedError, OSError):
    reports = OSError


class ReportedTimeoutError(ReportedOSError, TimeoutError):
    reports = TimeoutError


class ReportedConnectionError(ReportedOSError, ConnectionError):
    reports = ConnectionError


class ReportedPermissionError(ReportedOSError, PermissionError):
    reports = PermissionError


class ReportedFileNotFoundError(ReportedOSError, FileNotFoundError):
    reports = FileNotFoundError


class ReportedAttributeError(ReportedError, AttributeError):
    reports = AttributeError


class ReportedAssertionError(ReportedError, AssertionError):
    reports = AssertionError


class ReportedArithmeticError(ReportedError, ArithmeticError):
    reports = ArithmeticError


class ReportedEOFError(ReportedError, EOFError):
    reports = EOFError


class ErrorRecord(TaggedUnion, affix=""):

    @staticmethod
    def class_of(value: BaseException) -> str:
        cls = value.__class__
        return f"{cls.__module__}.{cls.__qualname__}"

    @classmethod
    def of(cls, value: BaseException) -> ErrorRecord:
        return ErrorRecorder.encode(value)

    @abstractmethod
    def error(self, target: type[BaseException]) -> BaseException: ...


@dataclass(frozen=True, slots=True)
class DeclaredErrorRecord(TaggedRecordMember, ErrorRecord):
    error_class: str
    declared: JsonValue

    def error(self, target: type[BaseException]) -> BaseException:
        del target
        by_name = DeclaredError.declared_by_name()
        if self.error_class not in by_name:
            raise MalformedRecord(f"{self.error_class} is not a declared error")
        return by_name[self.error_class].from_wire(self.declared)


@dataclass(frozen=True, slots=True)
class ReportedErrorRecord(TaggedRecordMember, ErrorRecord):
    error_class: str
    message: str

    def error(self, target: type[BaseException]) -> BaseException:
        return ReportedError.report(self.error_class, self.message, target)


class ErrorRecorder(MroDispatch):
    @classmethod
    def encode(cls, value: BaseException) -> ErrorRecord:
        return cls.handler_for(value.__class__)(value)

    @handles(DeclaredError)
    @staticmethod
    def declared(value: DeclaredError) -> ErrorRecord:
        return DeclaredErrorRecord(ErrorRecord.class_of(value), value.to_wire())

    @handles(object)
    @staticmethod
    def reported(value: BaseException) -> ErrorRecord:
        return ReportedErrorRecord(ErrorRecord.class_of(value), str(value))


@dataclass(frozen=True, slots=True)
class _ExceptionDecoder(ValueDecoder[BaseException]):
    origins = (BaseException,)
    target: type[BaseException]

    def value_schema(self) -> dict[str, JsonValue]:
        return FieldCodec.value_schema(ErrorRecord)

    @boundary_decoder
    def decode(self, data: object) -> BaseException:
        error = FieldCodec.decode(ErrorRecord, data).error(self.target)
        if not isinstance(error, self.target):
            raise MalformedRecord(f"{error.__class__.__qualname__} is not a {self.target.__name__}")
        return error

    def encode(self, value: object) -> object:
        if not isinstance(value, self.target):
            raise TypeError(f"Expected {self.target.__name__}, received {value.__class__.__name__}")
        return FieldCodec.encode(ErrorRecord.of(value), ErrorRecord)


def _is_pydantic_model_class(target: object) -> TypeIs[type[_PydanticBaseModel]]:
    return any(
        base_model in target_cls.__mro__
        for target_cls in _nominal_candidates(_is_type, target)
        for base_model in _pydantic_base_models()
    )


@dataclass(frozen=True, slots=True)
class _OmittedValueDecoder(ValueDecoder[OmittedWireValue]):
    target: type[OmittedWireValue]

    def value_schema(self) -> dict[str, JsonValue]:
        return {"not": {}}

    @property
    def non_null_alternative(self) -> bool:
        return False

    def fits_wire(self, data: object) -> bool:
        del data
        return False

    def accepts_value(self, value: object) -> bool:
        return isinstance(value, self.target)

    def compared(self, value: object) -> object:
        del value
        return self.target

    def decode(self, data: object) -> OmittedWireValue:
        del data
        raise MalformedRecord(f"{self.target.__name__} is an omitted field, not a JSON value")

    def encode(self, value: object) -> object:
        del value
        raise MalformedRecord(f"{self.target.__name__} is an omitted field, not a JSON value")


@dataclass(frozen=True, slots=True)
class _MemberFamilyRecordDecoder(_SharedValueEncoder[object], _ContextDecoder[object]):
    """Tagged ``{member_tag: member_fields}`` codec for ``MemberFamily`` dataclass hierarchies."""

    target: object
    family: MemberFamily

    def value_schema(self) -> dict[str, JsonValue]:
        variants: list[dict[str, JsonValue]] = [
            {
                "type": "object",
                "properties": {
                    self.family.tag_of(member): _member_decoders[member].value_schema()
                },
                "required": [self.family.tag_of(member)],
                "additionalProperties": False,
            }
            for member in self.family.members()
        ]
        if len(variants) == 1:
            return variants[0]
        return FieldCodec.alternatives_schema("oneOf", variants)

    def fits_wire(self, data: object) -> bool:
        if not _is_dict(data) or len(data) != 1:
            return False
        raw_tag = next(iter(data))
        if not _is_str(raw_tag):
            return False
        return any(self.family.tag_of(member) == raw_tag for member in self.family.members())

    def accepts_value(self, value: object) -> bool:
        return any(isinstance(value, member) for member in self.family.members())

    def encode_shared(self, value: object, encoding: ValueEncoding) -> dict[str, object]:
        if not self.accepts_value(value):
            raise MalformedRecord(
                f"Expected {self.family.name}, received {value.__class__.__name__}"
            )
        tag = self.family.tag_of(type(value))
        return {tag: encoding.encode(_member_decoders[type(value)], value)}

    def decode_bound(self, data: object, context: Mapping[str, object]) -> object:
        if not _is_dict(data) or len(data) != 1:
            raise MalformedRecord(
                f"Expected single-key tagged {self.family.name} object, received {type(data).__name__}"
            )
        raw_tag, payload = next(iter(data.items()))
        if not _is_str(raw_tag):
            raise MalformedRecord(f"Expected string tag for {self.family.name}")
        try:
            member_cls = self.family.member_tagged(raw_tag)
        except ValueError as exc:
            raise MalformedRecord(str(exc)) from exc
        decoded = _member_decoders[member_cls].decode_bound(payload, context)
        self._enforce_constraints(decoded)
        return decoded

    def compared(self, value: object) -> object:
        return (type(value), _member_decoders[type(value)].compared(value))

    def compile_comparison(self, compiled: set[object]) -> None:
        for member in self.family.members():
            _member_decoders[member].compile_comparison(compiled)

    def field_paths(self, key: str, seen: set[type]) -> tuple[tuple[str, ...], ...]:
        return tuple(
            path
            for member in self.family.members()
            for path in _member_decoders[member].field_paths(key, seen)
        )


def _resolve_dataclass_member_family(target: object) -> MemberFamily | None:
    if _is_family_class(target):
        return None

    family = MemberFamily.declared_by(target)
    if family is None:
        return None
    members = family.members()
    if not members or not all(is_dataclass(m) for m in members):
        return None
    return family


class _MemberDecoders(dict[object, ValueDecoder[object]]):
    def __missing__(self, target: object) -> ValueDecoder[object]:
        decoder: ValueDecoder[object]
        if _is_type(target) and issubclass(target, OmittedWireValue):
            decoder = _OmittedValueDecoder(target)
        elif _is_pydantic_model_class(target):
            decoder = _PydanticDecoder(target)
        elif (member_family := _resolve_dataclass_member_family(target)) is not None:
            decoder = _MemberFamilyRecordDecoder(target, member_family)
        elif _is_type(target) and is_dataclass(target):
            decoder = _RecordDecoder(target)
        else:
            raise UnsupportedFieldType(f"Unsupported JSON type: {target}")
        self[target] = decoder
        return decoder


_member_decoders = _MemberDecoders()


_SharedDecodedT = TypeVar("_SharedDecodedT")


@dataclass(frozen=True)
class JsonNode(DeclaredFamily, declared_name=None):
    family_discriminator = "node"

    @abstractmethod
    def expand(self, previous: list[JsonValue]) -> JsonValue: ...

    @abstractmethod
    def content_key(self) -> tuple[object, ...]: ...

    @staticmethod
    def require(previous: list[JsonValue], index: int) -> JsonValue:
        if not 0 <= index < len(previous):
            raise MalformedRecord(f"JSON reference {index} is not an earlier node")
        return previous[index]


@dataclass(frozen=True)
class JsonLiteral(JsonNode, declared_name="literal"):
    value: JsonValue

    def content_key(self) -> tuple[object, ...]:
        return (type(self), FieldCodec.compact(self.value))

    def expand(self, previous: list[JsonValue]) -> JsonValue:
        del previous
        return self.value


@dataclass(frozen=True)
class JsonArray(JsonNode, declared_name="array"):
    items: tuple[int, ...]

    def content_key(self) -> tuple[object, ...]:
        return (type(self), self.items)

    def expand(self, previous: list[JsonValue]) -> JsonValue:
        return [self.require(previous, index) for index in self.items]


@dataclass(frozen=True)
class JsonObjectNode(JsonNode, declared_name="object"):
    entries: dict[str, int]

    def content_key(self) -> tuple[object, ...]:
        return (type(self), tuple(self.entries.items()))

    def expand(self, previous: list[JsonValue]) -> JsonValue:
        return {key: self.require(previous, index) for key, index in self.entries.items()}


@dataclass
class JsonCapture(MroDispatch):
    """Decode the raw JSON boundary once; aliases refer to earlier completed nodes."""

    nodes: list[JsonNode] = field(default_factory=list)
    sources: dict[int, tuple[object, int]] = field(default_factory=dict)
    active: set[int] = field(default_factory=set)
    interned: dict[tuple[object, ...], int] = field(default_factory=dict)

    @handles(CapturedJson)
    def _captured_node(self, value: JsonValue) -> JsonNode:
        return JsonLiteral(value)

    @handles(dict)
    def _object_node(self, value: dict[str, JsonValue]) -> JsonNode:
        return JsonObjectNode({key: self.capture(item) for key, item in value.items()})

    @handles(list)
    def _array_node(self, value: list[JsonValue]) -> JsonNode:
        return JsonArray(tuple(self.capture(item) for item in value))

    @handles(object)
    def _literal_node(self, value: JsonValue) -> JsonNode:
        return JsonLiteral(value)

    def capture(self, value: JsonValue) -> int:
        identity = id(value)
        if identity in self.sources:
            return self.sources[identity][1]
        if identity in self.active:
            raise MalformedRecord("A JSON document cannot contain a cycle")
        self.active.add(identity)
        try:
            handler = self.handler_for(type(value))
            node: JsonNode = handler(self, value)
            key = node.content_key()
            if key in self.interned:
                index = self.interned[key]
            else:
                index = len(self.nodes)
                self.nodes.append(node)
                self.interned[key] = index
            self.sources[identity] = (value, index)
            return index
        finally:
            self.active.remove(identity)


@dataclass(frozen=True)
class SharedJson:
    """One captured publication, expanded only through the requested record declaration."""

    nodes: tuple[JsonNode, ...] = ()
    roots: tuple[int, ...] = ()

    @classmethod
    def of(cls, values: object, declaration: object) -> SharedJson:
        encoded = FieldCodec.encode_shared(values, declaration)
        if not isinstance(encoded, list):
            raise MalformedRecord("Shared JSON roots must be a declared array")
        capture = JsonCapture()
        roots = tuple(capture.capture(value) for value in encoded)
        return cls(tuple(capture.nodes), roots)

    def expanded(self) -> tuple[JsonValue, ...]:
        expanded: list[JsonValue] = []
        for node in self.nodes:
            expanded.append(node.expand(expanded))
        return tuple(JsonNode.require(expanded, root) for root in self.roots)

    def decode(self, declaration: TypeForm[_SharedDecodedT]) -> _SharedDecodedT:
        return FieldCodec.decode_shared(declaration, list(self.expanded()))
