"""Tests for static CPython class-construction, C3 MRO, and quotient soundness."""

from __future__ import annotations

import pytest

from python_introspect import (
    AttributeMember,
    DynamicMemberForm,
    DynamicRecordForm,
    ExplicitClassForm,
    InconsistentC3MroError,
    LookupConflict,
    MethodMember,
    StaticClassDeclaration,
    compute_c3_mro,
    extract_module_class_declarations,
    extract_module_import_bindings,
    resolve_static_class_graph,
    verify_class_quotient_soundness,
)


def _find_decl(
    decls: tuple[StaticClassDeclaration, ...],
    simple_name: str,
) -> StaticClassDeclaration:
    for item in decls:
        if item.simple_name == simple_name:
            return item
    raise KeyError(simple_name)


def test_c3_mro_diamond_and_cycle_rejection() -> None:
    parents = {
        "D": ("B", "C"),
        "B": ("A",),
        "C": ("A",),
        "A": (),
    }
    assert compute_c3_mro("D", parents) == ("D", "B", "C", "A", "object")

    inconsistent = {
        "X": ("A", "B"),
        "Y": ("B", "A"),
        "Z": ("X", "Y"),
    }
    with pytest.raises(InconsistentC3MroError):
        compute_c3_mro("Z", inconsistent)


def test_extract_explicit_and_dynamic_declarations() -> None:
    source = """
from dataclasses import dataclass
from functools import cached_property

@dataclass(frozen=True, kw_only=True)
class ExplicitRec(BaseRec):
    count: int = 0
    label: str = "ok"

    @cached_property
    def summary(self) -> str:
        return f"{self.label}:{self.count}"

Alpha = declare_record("Alpha", __name__, (("x", int), ("y", str, "'hi'")), _bases=(BaseRec,))
Beta, Gamma = declare_records(
    BaseRec,
    __name__,
    {
        "Beta": (("b", float),),
        "Gamma": {"_bases": (BaseRec,), "fields": (("g", int, 1),), "tag": "'g'"},
    },
)
StageOne = declare_member(
    PipelineStage,
    "StageOne",
    __name__,
    _class_kw={"declared_name": "s1"},
    order=1,
)

@register_member(PipelineStage, "StageTwo", "prepare", _class_kw={"declared_name": "s2"})
def StageTwo(self, ctx: object) -> None:
    return None
"""
    decls = extract_module_class_declarations(source, module_name="pkg.mod")
    assert tuple(d.simple_name for d in decls) == (
        "ExplicitRec",
        "Alpha",
        "Beta",
        "Gamma",
        "StageOne",
        "StageTwo",
    )

    exp = _find_decl(decls, "ExplicitRec")
    assert exp.form is ExplicitClassForm
    assert exp.dataclass_policy.is_dataclass is True
    assert exp.dataclass_policy.frozen is True
    assert exp.dataclass_policy.kw_only is True

    alpha = _find_decl(decls, "Alpha")
    assert alpha.form is DynamicRecordForm
    assert "class Alpha(BaseRec):" in alpha.render_explicit_class()
    assert "x: int" in alpha.render_explicit_class()

    gamma = _find_decl(decls, "Gamma")
    assert gamma.form is DynamicRecordForm
    assert "tag" in gamma.member_map()

    stage2 = _find_decl(decls, "StageTwo")
    assert stage2.form is DynamicMemberForm
    prep = stage2.member_map()["prepare"]
    assert isinstance(prep, MethodMember)
    assert prep.name == "prepare"


def test_abc_meta_dormant_abstractmethod_activation_guard() -> None:
    """Plain-type base with @abstractmethod does not activate ABCMeta until copied into ABC (#153920)."""
    before_src = """
from abc import ABC, abstractmethod

class TranscriptPageBounds:
    start: int = 0
    @abstractmethod
    def frames(self) -> tuple[int, ...]: ...

class TranscriptHistorySource(ABC):
    pass

class TranscriptSource(TranscriptPageBounds, TranscriptHistorySource):
    pass
"""
    after_src = """
from abc import ABC, abstractmethod

class TranscriptHistorySource(ABC):
    pass

class TranscriptSource(TranscriptHistorySource):
    start: int = 0
    @abstractmethod
    def frames(self) -> tuple[int, ...]: ...
"""
    before_g = resolve_static_class_graph(
        {d.qualname: d for d in extract_module_class_declarations(before_src, module_name="m")}
    )
    after_g = resolve_static_class_graph(
        {d.qualname: d for d in extract_module_class_declarations(after_src, module_name="m")}
    )

    assert before_g["m.TranscriptSource"].effective_abstract_methods == frozenset()
    assert after_g["m.TranscriptSource"].effective_abstract_methods == frozenset({"frames"})

    violations = verify_class_quotient_soundness(
        before_g,
        after_g,
        quotient_map={"m.TranscriptPageBounds": "m.TranscriptSource"},
    )
    assert any("ABCMeta.__abstractmethods__" in v and "frames" in v for v in violations)


def test_unannotated_assign_shadowing_and_preservation_guard() -> None:
    """Dropping an unannotated ast.Assign class attribute shifts MRO winner (#153969)."""
    before_src = """
class RootFile:
    filename = None

class ConnectorFile(RootFile):
    filename = "grants.json"

class ConnectorCredentialsFile(ConnectorFile):
    pass
"""
    bad_after_src = """
class RootFile:
    filename = None

class ConnectorCredentialsFile(RootFile):
    pass
"""
    good_after_src = """
class RootFile:
    filename = None

class ConnectorCredentialsFile(RootFile):
    filename = "grants.json"
"""
    b_g = resolve_static_class_graph(
        {d.qualname: d for d in extract_module_class_declarations(before_src, module_name="m")}
    )
    bad_g = resolve_static_class_graph(
        {d.qualname: d for d in extract_module_class_declarations(bad_after_src, module_name="m")}
    )
    good_g = resolve_static_class_graph(
        {d.qualname: d for d in extract_module_class_declarations(good_after_src, module_name="m")}
    )

    assert isinstance(b_g["m.ConnectorFile"].declaration.member_map()["filename"], AttributeMember)
    bad_violations = verify_class_quotient_soundness(
        b_g, bad_g, quotient_map={"m.ConnectorFile": "m.ConnectorCredentialsFile"}
    )
    assert any("filename" in v and "MRO winner shifted" in v for v in bad_violations)
    assert (
        verify_class_quotient_soundness(
            b_g, good_g, quotient_map={"m.ConnectorFile": "m.ConnectorCredentialsFile"}
        )
        == ()
    )


def test_slotted_cached_property_dictoffset_guard() -> None:
    """Collapsing an unslotted mixin into a slotted lineage breaks @cached_property (#153433)."""
    before_src = """
from functools import cached_property

class SlottedRoot:
    __slots__ = ("x",)

class CachedMixin:
    @cached_property
    def computed(self) -> int:
        return 42

class Leaf(SlottedRoot, CachedMixin):
    __slots__ = ()
"""
    bad_after_src = """
from functools import cached_property

class SlottedRoot:
    __slots__ = ("x",)

class Leaf(SlottedRoot):
    __slots__ = ()
    @cached_property
    def computed(self) -> int:
        return 42
"""
    b_g = resolve_static_class_graph(
        {d.qualname: d for d in extract_module_class_declarations(before_src, module_name="m")}
    )
    bad_g = resolve_static_class_graph(
        {d.qualname: d for d in extract_module_class_declarations(bad_after_src, module_name="m")}
    )
    assert b_g["m.Leaf"].provides_instance_dict is True
    assert bad_g["m.Leaf"].provides_instance_dict is False
    violations = verify_class_quotient_soundness(
        b_g, bad_g, quotient_map={"m.CachedMixin": "m.Leaf"}
    )
    assert any("requires instance __dict__" in v for v in violations)


def test_registration_contract_and_dataclass_field_order() -> None:
    """Detect MRO registration contracts (#152295/#153868) and dataclass non-default ordering (#153520)."""
    src = """
from dataclasses import dataclass
from metaclass_registry.declared_family import DeclaredFamily

class FormatterFamily(DeclaredFamily, affix="Formatter"):
    pass

class LazyDataclassFormatter(FormatterFamily):
    pass

@dataclass(frozen=True)
class BaseWithDefault:
    alpha: int = 1

@dataclass(frozen=True)
class BrokenChild(BaseWithDefault):
    beta: int

@dataclass(frozen=True, kw_only=True)
class ValidKwOnlyChild(BaseWithDefault):
    beta: int
"""
    g = resolve_static_class_graph(
        {d.qualname: d for d in extract_module_class_declarations(src, module_name="m")}
    )
    assert g["m.LazyDataclassFormatter"].has_registration_contract is True
    assert bool(g["m.BrokenChild"].dataclass_field_order_error) is True
    assert g["m.ValidKwOnlyChild"].dataclass_field_order_error == ""


def test_horizontal_lookup_conflict_detection_and_reconciliation() -> None:
    """Horizontal incomparable C3 overrides report LookupConflict unless reconciled by subtype."""
    src = """
class LeftMixin:
    def run(self) -> int:
        return 1

class RightMixin:
    def run(self) -> int:
        return 2

class ConflictedLeaf(LeftMixin, RightMixin):
    pass

class ReconciledLeaf(LeftMixin, RightMixin):
    def run(self) -> int:
        return 3
"""
    g = resolve_static_class_graph(
        {d.qualname: d for d in extract_module_class_declarations(src, module_name="m")}
    )
    assert g["m.ConflictedLeaf"].lookup_conflicts == (
        LookupConflict(
            member_name="run",
            winning_provider="m.LeftMixin",
            shadowed_provider="m.RightMixin",
        ),
    )
    assert g["m.ReconciledLeaf"].lookup_conflicts == ()


def test_package_init_type_checking_reexport_bindings() -> None:
    """Package __init__.py TYPE_CHECKING imports resolve lazy PEP 562 re-exports (#154769)."""
    init_src = """
import typing
from ._base import Widget

if typing.TYPE_CHECKING:
    from ._checkbox import Checkbox
"""
    bindings = extract_module_import_bindings(
        init_src, module_name="textual.widgets", is_package_init=True
    )
    assert bindings["Widget"] == "textual.widgets._base.Widget"
    assert bindings["Checkbox"] == "textual.widgets._checkbox.Checkbox"
