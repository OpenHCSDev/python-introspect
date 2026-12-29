"""JSON value types and schema behavior shared by wire representations and decoders."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import (
    TYPE_CHECKING,
    ClassVar,
    ForwardRef,
    Mapping as _TypingMapping,
    Sequence as _TypingSequence,
    TypeAlias,
)
from typing_extensions import TypeAliasType

JsonScalarValue: TypeAlias = str | int | float | bool | None
if TYPE_CHECKING:
    JsonValue: TypeAlias = (
        JsonScalarValue
        | _TypingSequence["JsonValue"]
        | _TypingMapping[str, "JsonValue"]
    )
else:
    _JSON_VALUE_REFERENCE = ForwardRef("JsonValue", module=__name__)
    _JSON_VALUE_UNION: TypeAlias = (
        JsonScalarValue
        | Mapping[str, _JSON_VALUE_REFERENCE]
        | tuple[_JSON_VALUE_REFERENCE, ...]
        | list[_JSON_VALUE_REFERENCE]
    )
    JsonValue = TypeAliasType("JsonValue", _JSON_VALUE_UNION)
JsonObject: TypeAlias = Mapping[str, JsonValue]


class JsonSchemaOwner:
    """Base capability for declarations that publish a JSON Schema fragment."""

    __slots__ = ()

    @classmethod
    def schema(cls) -> dict[str, JsonValue]:
        raise TypeError(f"{cls.__name__} declares no JSON schema")


class JsonScalar(JsonSchemaOwner):
    """A wire value whose JSON Schema has a fixed primitive ``type``."""

    __slots__ = ()

    json_type: ClassVar[str]

    @classmethod
    def schema(cls) -> dict[str, JsonValue]:
        return {"type": cls.json_type}


class JsonNumber(JsonScalar):
    """A wire value serialized as a JSON number."""

    __slots__ = ()

    json_type = "number"


class JsonString(JsonScalar):
    """A wire value serialized as a JSON string."""

    __slots__ = ()

    json_type = "string"
