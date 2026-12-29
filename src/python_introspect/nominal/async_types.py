"""Shared nominal type aliases for unit-valued asyncio primitives."""

from __future__ import annotations

import asyncio
from typing import TypeAlias

UnitTask: TypeAlias = asyncio.Task[None]
UnitFuture: TypeAlias = asyncio.Future[None]
