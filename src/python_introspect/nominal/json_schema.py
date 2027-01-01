"""JSON value types and schema behavior shared by wire representations and decoders."""

from __future__ import annotations

from collections.abc import Mapping
from typing import ClassVar

from python_introspect._json_types import (
    JsonObject as JsonObject,
    JsonScalarValue as JsonScalarValue,
    JsonSchemaValue as JsonSchemaValue,
    JsonValue as JsonValue,
)


class JsonSchemaOwner:
    """Base capability for declarations that publish a JSON Schema fragment."""

    __slots__ = ()

    @classmethod
    def schema(cls) -> Mapping[str, JsonSchemaValue]:
        raise TypeError(f"{cls.__name__} declares no JSON schema")


class JsonScalar(JsonSchemaOwner):
    """A wire value whose JSON Schema has a fixed primitive ``type``."""

    __slots__ = ()

    json_type: ClassVar[str]

    @classmethod
    def schema(cls) -> Mapping[str, JsonSchemaValue]:
        return {"type": cls.json_type}


class JsonNumber(JsonScalar):
    """A wire value serialized as a JSON number."""

    __slots__ = ()

    json_type = "number"


class JsonString(JsonScalar):
    """A wire value serialized as a JSON string."""

    __slots__ = ()

    json_type = "string"
