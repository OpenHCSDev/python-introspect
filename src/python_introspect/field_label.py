"""Display labels declared as ``Annotated`` metadata or on declaring classes."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, get_args, get_origin
from weakref import WeakKeyDictionary

from python_introspect.annotation_types import resolve_optional

_TYPE_LABELS: WeakKeyDictionary[object, Callable[[], str | None]] = WeakKeyDictionary()


class FieldLabelOwner(ABC):
    """Type whose UI display label is derived from its active declaration."""

    def __init_subclass__(cls, **kwargs: object) -> None:
        super().__init_subclass__(**kwargs)
        _TYPE_LABELS[cls] = cls.declared_display_label

    @classmethod
    @abstractmethod
    def declared_display_label(cls) -> str | None: ...


@dataclass(frozen=True)
class FieldLabel:
    """Display label for a field whose name does not read well to users.

    Declared as ``Annotated[T, FieldLabel("...")]``. Interfaces derive every
    other label from the field name and every tooltip from the field docstring.
    """

    text: str

    def resolve_text(self) -> str:
        return self.text


class DynamicFieldLabel(FieldLabel):
    """Display label resolved dynamically from active domain declarations."""

    __slots__ = ("_resolver",)
    _resolver: Callable[[], str]

    def __init__(self, resolver: Callable[[], str]) -> None:
        object.__setattr__(self, "_resolver", resolver)
        object.__setattr__(self, "text", "")

    def resolve_text(self) -> str:
        return self._resolver()


def declared_field_label(annotation: object) -> str | None:
    """Return the label declared on an ``Annotated`` or ``FieldLabelOwner`` annotation."""

    unwrapped = resolve_optional(annotation)
    if get_origin(unwrapped) is Annotated:
        base, *metadata = get_args(unwrapped)
        for item in metadata:
            if isinstance(item, FieldLabel):
                return item.resolve_text()
        unwrapped = resolve_optional(base)
    try:
        resolver = _TYPE_LABELS.get(unwrapped)
    except TypeError:
        resolver = None
    if resolver is not None:
        return resolver()
    return None
