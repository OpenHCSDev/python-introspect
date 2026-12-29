"""Lifecycle membership declared by domain state hierarchies."""

from __future__ import annotations

from typing import TypeVar

_ItemT = TypeVar("_ItemT")


class LifecycleCapability:
    @classmethod
    def require(cls, capability: type[LifecycleCapability], refusal: Exception) -> None:
        if not issubclass(cls, capability):
            raise refusal

    @classmethod
    def items_with(
        cls,
        capability: type[LifecycleCapability],
        *items: _ItemT,
    ) -> tuple[_ItemT, ...]:
        return items if issubclass(cls, capability) else ()


class Settled(LifecycleCapability):
    pass


class Terminal(Settled):
    @classmethod
    def successors(cls) -> tuple[type[LifecycleCapability], ...]:
        return ()


class Failed(LifecycleCapability):
    pass


class Pending(LifecycleCapability):
    pass


class Active(LifecycleCapability):
    pass


class Executing(LifecycleCapability):
    pass


class Unresolved(LifecycleCapability):
    pass


class Deferred(LifecycleCapability):
    pass


class Complete(Settled):
    pass


class Successful(Terminal):
    pass
