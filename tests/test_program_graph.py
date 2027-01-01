from __future__ import annotations

from pathlib import Path

from python_introspect.program_graph import ProgramGraph, StrataPolicy


def test_program_graph_reachability_ignores_type_checking_and_dot_dirs(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        """
[project]
name = "sample-pkg"
version = "0.1.0"

[tool.python-introspect.strata.core]
modules = ["sample_pkg.core"]

[tool.python-introspect.strata.app]
modules = ["sample_pkg.app"]
allows = ["core"]
""".strip()
        + "\n",
        encoding="utf-8",
    )
    pkg = tmp_path / "sample_pkg"
    (pkg / "core").mkdir(parents=True)
    (pkg / "app").mkdir(parents=True)
    (pkg / "__init__.py").write_text(
        "from sample_pkg.core.api import helper\n__all__ = ['helper']\n", encoding="utf-8"
    )
    (pkg / "core" / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "core" / "api.py").write_text(
        """
from typing import TYPE_CHECKING
import json

if TYPE_CHECKING:
    import numpy as np

def helper() -> str:
    return json.dumps({"ok": True})
""".strip()
        + "\n",
        encoding="utf-8",
    )
    (pkg / "app" / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "app" / "main.py").write_text(
        "from sample_pkg import helper\n\ndef run() -> str:\n    return helper()\n",
        encoding="utf-8",
    )
    # Hidden dot-directory must be excluded from discovery (#158553)
    scratch = tmp_path / ".scratch"
    scratch.mkdir()
    (scratch / "bad.py").write_text("class ShouldNotBeIndexed:\n    pass\n", encoding="utf-8")

    policy = StrataPolicy.from_pyproject(tmp_path)
    assert [s.name for s in policy.strata] == ["core", "app"]

    graph = ProgramGraph.build(tmp_path)
    assert "bad.ShouldNotBeIndexed" not in graph.declarations
    assert graph.top_level_import_reaches("sample_pkg.app.main", "sample_pkg.core.api")
    assert graph.shortest_top_level_import_path("sample_pkg.app.main", frozenset({"json"})) == (
        "sample_pkg.app.main",
        "sample_pkg",
        "sample_pkg.core.api",
        "json",
    )
    assert graph.shortest_top_level_import_path("sample_pkg.app.main", frozenset({"numpy"})) == ()
    assert graph.resolve_symbol("sample_pkg.app.main", "helper") == "sample_pkg.core.api.helper"


def test_program_graph_ancestor_affix_and_class_value_leaves(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = 'pkg'\nversion = '0.1.0'\n", encoding="utf-8"
    )
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "families.py").write_text(
        """
from external_lib import ExternalDeclaredBase

class PollScope(ExternalDeclaredBase, declared_name=None):
    pass

class PollView(PollScope, affix="PollView", declared_name=None):
    pass

class OverviewPollView(PollView):
    pass

class AxisKey(ExternalDeclaredBase):
    pass

class ChannelAxis(AxisKey):
    pass

class TimeAxis(AxisKey):
    pass

REQUIRED_AXES = (ChannelAxis, TimeAxis)

class RowEntry(ExternalDeclaredBase, affix="RowEntry", declared_name=None):
    pass

class AlphaRowEntry(RowEntry):
    label = "alpha"

class BetaRowEntry(RowEntry):
    label = "beta"
""".strip()
        + "\n",
        encoding="utf-8",
    )

    graph = ProgramGraph.build(tmp_path)
    assert graph.is_live_registration_tree("pkg.families.OverviewPollView")
    data_clusters = {
        c.anchor_qualname: c.member_qualnames for c in graph.compute_data_leaf_families()
    }
    # Referenced class-value nominal keys (ChannelAxis, TimeAxis) are excluded, while zero-ref dict-row leaves remain candidates
    assert "pkg.families.AxisKey" not in data_clusters
    assert "pkg.families.RowEntry" in data_clusters


def test_cartesian_constant_deltas_preserved_while_registered_value_tokens_excluded(tmp_path):
    from python_introspect.program_graph import ProgramGraph

    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    (tmp_path / "mod.py").write_text(
        "from metaclass_registry import AutoRegisterMeta\n\n"
        "class SolverBase:\n"
        "    def run(self) -> int:\n"
        "        return 1\n\n"
        "class LegitA(SolverBase):\n"
        "    def step_a(self) -> int:\n"
        "        return 2\n\n"
        "class LegitB(SolverBase):\n"
        "    def step_b(self) -> int:\n"
        "        return 3\n\n"
        "class HeldOutA(LegitA):\n"
        "    split = 'held_out'\n\n"
        "class HeldOutB(LegitB):\n"
        "    split = 'held_out'\n\n"
        "class AxisToken(metaclass=AutoRegisterMeta):\n"
        "    __registry_key__ = 'code'\n"
        "    code = ''\n\n"
        "class ZAxis(AxisToken):\n"
        "    code = 'z'\n\n"
        "class ChannelAxis(AxisToken):\n"
        "    code = 'c'\n\n"
        "class DictRowEntry(metaclass=AutoRegisterMeta):\n"
        "    __registry_key__ = 'key'\n"
        "    key = ''\n\n"
        "class RowOne(DictRowEntry):\n"
        "    key = 'one'\n\n"
        "class RowTwo(DictRowEntry):\n"
        "    key = 'two'\n\n"
        "LIVE = (DictRowEntry, AxisToken, HeldOutA, HeldOutB, ZAxis, ChannelAxis)\n",
        encoding="utf-8",
    )
    g = ProgramGraph.build(tmp_path)
    ledger = g.compute_removable_class_ledger()
    assert set(ledger.cartesian_qualnames) == {"mod.HeldOutA", "mod.HeldOutB"}
    dl_quals = {q for c in ledger.data_leaf_clusters for q in c.removable_qualnames}
    assert {"mod.RowOne", "mod.RowTwo"} <= dl_quals
    assert "mod.ZAxis" not in dl_quals and "mod.ChannelAxis" not in dl_quals


def test_program_graph_rung5_completeness_and_incremental_overrides(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "r5"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    mod_file = tmp_path / "mod.py"
    mod_file.write_text(
        """
from metaclass_registry.declared_family import DeclaredFamily

class CargoCultRoot(DeclaredFamily):
    def compute(self) -> int:
        return 1

class SoleCargoImpl(CargoCultRoot):
    def compute(self) -> int:
        return 2

class SingleParent:
    def helper(self) -> int:
        return 10

class SingleChild(SingleParent):
    def run(self) -> int:
        return self.helper()

def accept_typed(x: SingleParent) -> int:
    return x.helper()

class JavaBeanBox:
    def __init__(self, x: int) -> None:
        self._x = x
    def get_x(self) -> int:
        return self._x
    def set_x(self, v: int) -> None:
        self._x = v

class _DynamicNamesMeta(type):
    def __getattr__(cls, name: str) -> str:
        return name

class DynamicTokens(metaclass=_DynamicNamesMeta):
    pass
""".strip()
        + "\n",
        encoding="utf-8",
    )
    g = ProgramGraph.build(tmp_path)
    # 1. Cargo-cult DeclaredFamily root (<=1 descendant, 0 registry queries)
    assert g.is_cargo_cult_declared_family_root("mod.CargoCultRoot")
    assert not g.is_live_registration_tree("mod.CargoCultRoot")

    # 2. Single-consumer parent referenced ONLY in type annotation is collapsible (Prop. 4.23(2))
    assert g.is_uninstantiated_single_consumer("mod.SingleParent", "mod.SingleChild")
    assert ("mod.SingleParent", "mod.SingleChild") in g.compute_single_consumer_collapses()

    # 3. Prop. 4.22 getter/setter wrapper detection
    pm = g.modules_by_name["mod"]
    gs_kinds = {
        s.primary_name: (s.secondary_name, s.related_symbols)
        for s in pm.sites_of_kind("getter_setter_slop")
    }
    assert gs_kinds == {"get_x": ("_x", ("getter",)), "set_x": ("_x", ("setter",))}
    assert ProgramGraph.default_cache_dir().name == "nominal-refactor-advisor"

    # 4. Metaclass __getattr__ detection (#158027)
    assert g.class_has_dynamic_metaclass_getattr("mod.DynamicTokens")

    # 5. Fast O(dirty) resolve_classes_with_overrides & baseline_quotient_violations
    assert g.baseline_quotient_violations() == frozenset()
    decls2, resolved2 = g.resolve_classes_with_overrides(
        {
            mod_file: mod_file.read_text(encoding="utf-8")
            + "\nclass AddedSub(SingleChild):\n    pass\n"
        }
    )
    assert "mod.AddedSub" in decls2
    assert resolved2["mod.AddedSub"].mro[:3] == (
        "mod.AddedSub",
        "mod.SingleChild",
        "mod.SingleParent",
    )
