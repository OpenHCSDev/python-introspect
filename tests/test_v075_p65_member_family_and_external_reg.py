"""Regression tests for P65 SubclassTypeChoices + FieldCodec type[T], MemberFamily FieldCodec, and pure-AST VIRTUAL_ENV external registration."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

import pytest

from python_introspect import SubclassTypeChoices, declared_annotation_choices
from metaclass_registry.declared_family import DeclaredFamily
from python_introspect.nominal import DeclaredRecord, FieldCodec
from python_introspect.program_graph import ProgramGraph


class _AbstractRung(ABC):
    @abstractmethod
    def scale(self) -> int: ...


class _CompactRung(_AbstractRung):
    def scale(self) -> int:
        return 350


class _SmallRung(_AbstractRung):
    def scale(self) -> int:
        return 800


@dataclass(frozen=True)
class _HydrationModel(ABC):
    @abstractmethod
    def weight(self) -> float: ...


@dataclass(frozen=True)
class _CoupledHydration(_HydrationModel):
    bridge: float = 0.5

    def weight(self) -> float:
        return self.bridge


@dataclass(frozen=True)
class _DryHydration(_HydrationModel):
    def weight(self) -> float:
        return 0.0


class _SplitPolicy(DeclaredFamily, affix="Split", declared_name=None):
    @abstractmethod
    def holdout(self) -> float: ...


@dataclass(frozen=True)
class _RatioSplit(_SplitPolicy, declared_name="ratio"):
    frac: float = 0.2

    def holdout(self) -> float:
        return self.frac


@dataclass(frozen=True)
class _DockEnvelope(DeclaredRecord):
    hydration: _HydrationModel = _CoupledHydration(0.75)
    rung: type[_AbstractRung] = _CompactRung
    split: _SplitPolicy = _RatioSplit(0.25)


def test_p65_type_annotation_choices_and_field_codec_roundtrip() -> None:
    choices = declared_annotation_choices(type[_AbstractRung])
    assert isinstance(choices, SubclassTypeChoices)
    assert set(choices.choices()) == {_CompactRung, _SmallRung}
    assert choices.choice_for_label(_CompactRung.__qualname__) is _CompactRung

    env = _DockEnvelope(hydration=_CoupledHydration(bridge=0.42), rung=_SmallRung)
    wire = FieldCodec.encode_record(env)
    assert wire["hydration"] == {"_CoupledHydration": {"bridge": 0.42}}
    assert wire["rung"] == _SmallRung.__qualname__
    assert wire["split"] == {"kind": "ratio", "frac": 0.25}
    roundtripped = FieldCodec.decode(_DockEnvelope, wire)
    assert roundtripped == env

    rung_schema = FieldCodec.value_schema(type[_AbstractRung])
    assert rung_schema["type"] == "string"
    enum_vals = rung_schema["enum"]
    assert isinstance(enum_vals, list)
    assert set(enum_vals) == {_CompactRung.__qualname__, _SmallRung.__qualname__}


def test_program_graph_pure_ast_venv_external_metaclass_registration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_venv = tmp_path / "ext_venv"
    ext_sp = fake_venv / "lib" / "python3.12" / "site-packages" / "ext_kernel"
    ext_sp.mkdir(parents=True)
    (ext_sp / "__init__.py").write_text(
        "from python_introspect.public_api import lazy_exports\n"
        "__all__ = lazy_exports(globals(), {'.axes': ('Axis', 'AxisFamily')})\n",
        encoding="utf-8",
    )
    (ext_sp / "axes.py").write_text(
        "from metaclass_registry import AutoRegisterMeta\n"
        "class AxisMeta(AutoRegisterMeta):\n"
        "    pass\n"
        "class Axis(metaclass=AxisMeta):\n"
        "    pass\n"
        "class AxisFamilyMeta(AutoRegisterMeta):\n"
        "    pass\n"
        "class AxisFamily(metaclass=AxisFamilyMeta):\n"
        "    pass\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("VIRTUAL_ENV", str(fake_venv))

    app_repo = tmp_path / "downstream_repo"
    pkg = app_repo / "my_app"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("from .domain import MolecularDocking\n__all__ = ['MolecularDocking']\n", encoding="utf-8")
    (pkg / "domain.py").write_text(
        "from ext_kernel import Axis, AxisFamily\n"
        "class MolecularDocking(AxisFamily):\n"
        "    class Complex(Axis):\n"
        "        pass\n",
        encoding="utf-8",
    )
    graph = ProgramGraph.build(app_repo, subtrees=(pkg,))
    assert graph.resolved_classes["my_app.domain.MolecularDocking"].has_registration_contract
    assert graph.resolved_classes["my_app.domain.MolecularDocking.Complex"].has_registration_contract


class _StandaloneConcreteLeaf:
    pass


def test_bare_type_and_non_family_leaves_do_not_hijack_choices_or_crash_on_metaclasses() -> None:
    from python_introspect.choices import declared_annotation_choices, type_annotation_choices
    from python_introspect.jsonable import ConcreteSubclasses, SubclassTypeChoices

    for non_family in (object, type, int, str, Exception, Path, _StandaloneConcreteLeaf):
        assert type_annotation_choices(non_family) is None
    assert declared_annotation_choices(type) is None
    assert declared_annotation_choices(type[object]) is None
    assert declared_annotation_choices(type[Exception]) is None
    assert declared_annotation_choices(type[_StandaloneConcreteLeaf]) is None
    assert SubclassTypeChoices(object).choices() == ()
    metaclass_children = ConcreteSubclasses(type).members()
    assert len(metaclass_children) > 0
