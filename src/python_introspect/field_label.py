"""Display labels declared as ``Annotated`` metadata or on classes."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, get_args, get_origin

from python_introspect.annotation_types import resolve_optional


class DeclaredDisplayLabel:
    """Mixin for types whose display label is derived at render time."""

    __slots__ = ()

    @classmethod
    def declared_display_label(cls) -> str | None:
        return None


@dataclass(frozen=True, slots=True)
class FieldLabel:
    """Display label for a field whose name does not read well to users.

    Declared as ``Annotated[T, FieldLabel("...")]``. Interfaces derive every
    other label from the field name and every tooltip from the field docstring.
    """

    text: str

    def resolve(self) -> str:
        """Return the resolved display label."""
        return self.text


def declared_field_label(annotation: object) -> str | None:
    """Return the label declared on an ``Annotated`` annotation or type, if any."""

    current = annotation
    while True:
        if get_origin(current) is Annotated:
            base, *metadata = get_args(current)
            for item in metadata:
                if isinstance(item, FieldLabel):
                    return item.resolve()
            current = base
            continue
        unwrapped = resolve_optional(current)
        if unwrapped is not current:
            current = unwrapped
            continue
        break
    if isinstance(current, type) and issubclass(current, DeclaredDisplayLabel):
        return current.declared_display_label()
    return None
