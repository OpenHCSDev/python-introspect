"""Single-authority JSON value type aliases shared across jsonable and nominal wire codecs."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, ForwardRef, TypeAlias
from collections.abc import Mapping, Sequence
from typing_extensions import TypeAliasType

JsonScalarValue: TypeAlias = str | int | float | bool | None
if TYPE_CHECKING:
    JsonValue: TypeAlias = (
        JsonScalarValue
        | list["JsonValue"]
        | dict[str, "JsonValue"]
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

JsonSchemaValue: TypeAlias = (
    JsonScalarValue
    | Sequence["JsonSchemaValue"]
    | Mapping[str, "JsonSchemaValue"]
)
