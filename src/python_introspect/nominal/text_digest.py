"""One identity and encoding for exact UTF-8 text content."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Callable, cast

from metaclass_registry import MroDispatch, handles
from typing_extensions import Self

from python_introspect.nominal.field_codec import Sha256Text


class _Utf8Content(MroDispatch):
    """UTF-8 byte extraction without foreign isinstance checks."""

    @classmethod
    def to_bytes(cls, content: str | bytes) -> bytes:
        handler = cast(Callable[[object], bytes], cls.handler_for(content.__class__))
        return handler(content)

    @handles(str)
    @staticmethod
    def from_text(content: str) -> bytes:
        return content.encode("utf-8")

    @handles(bytes)
    @staticmethod
    def from_bytes(content: bytes) -> bytes:
        return content


@dataclass(frozen=True, slots=True)
class TextDigest:
    """Validated lowercase SHA-256 digest of exact UTF-8 text or raw bytes."""

    value: str

    def __post_init__(self) -> None:
        Sha256Text.decode(self.value)

    @classmethod
    def hex_of(cls, content: str | bytes) -> str:
        return hashlib.sha256(_Utf8Content.to_bytes(content)).hexdigest()

    @classmethod
    def of(cls, text: str) -> Self:
        return cls(cls.hex_of(text))

    def matches(self, text: str) -> bool:
        return self == self.of(text)
