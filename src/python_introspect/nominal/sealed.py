"""Mechanisms permit implementation subclasses only in their owning module."""

from __future__ import annotations

from typing import ClassVar


class Sealed:
    """Seal an implementation hierarchy to the module declaring its mechanism root."""

    __slots__ = ()
    _sealed_home: ClassVar[str]

    def __init_subclass__(cls, **kwargs: object) -> None:
        super().__init_subclass__(**kwargs)
        mechanisms = tuple(
            base for base in cls.__bases__ if base is not Sealed and issubclass(base, Sealed)
        )
        for mechanism in mechanisms:
            if cls.__module__ != mechanism._sealed_home:
                raise TypeError(
                    f"{cls.__qualname__} adapts the sealed mechanism "
                    f"{mechanism.__qualname__}; its implementation belongs in "
                    f"{mechanism._sealed_home}"
                )
        if not mechanisms:
            cls._sealed_home = cls.__module__
