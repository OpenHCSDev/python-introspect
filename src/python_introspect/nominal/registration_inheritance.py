"""Declaration-owned inheritance of omitted registration metadata."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Generic, Protocol, TypeVar

from typing_extensions import Self

_RegT = TypeVar("_RegT")
_AppliesT = TypeVar("_AppliesT", bound="AppliesOverPrevious")


class RegistrationInheritance(ABC, Generic[_RegT]):
    @classmethod
    @abstractmethod
    def apply(cls, incoming: _RegT, previous: _RegT) -> _RegT: ...


class PredicateInheritance(RegistrationInheritance[_RegT]):
    @classmethod
    def apply(cls, incoming: _RegT, previous: _RegT) -> _RegT:
        return previous if cls.inherits(incoming) else incoming

    @classmethod
    @abstractmethod
    def inherits(cls, incoming: object) -> bool: ...


class InheritEmpty(PredicateInheritance[_RegT]):
    @classmethod
    def inherits(cls, incoming: object) -> bool:
        return not incoming


class InheritPrevious(PredicateInheritance[_RegT]):
    @classmethod
    def inherits(cls, incoming: object) -> bool:
        del incoming
        return True


class AppliesOverPrevious(Protocol):
    def applied(self, previous: Self, /) -> Self: ...


class InheritApplied(RegistrationInheritance[_AppliesT]):
    """The incoming value owns what it keeps of the previous one."""

    @classmethod
    def apply(cls, incoming: _AppliesT, previous: _AppliesT) -> _AppliesT:
        return incoming.applied(previous)
