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


def test_classname_phrase_bicliques_empty_combiners_and_abstract_mixin_mro(
    tmp_path: Path,
) -> None:
    from python_introspect import split_camel_phrase_tokens

    assert split_camel_phrase_tokens("HeldOutVisualProbeCard") == (
        "Held",
        "Out",
        "Visual",
        "Probe",
        "Card",
    )
    assert split_camel_phrase_tokens("ShownRung1Tier") == ("Shown", "Rung1", "Tier")
    assert split_camel_phrase_tokens("_HTTP2Compiler") == ("HTTP2", "Compiler")

    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "axes"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    (tmp_path / "axes.py").write_text(
        """
from abc import ABC, abstractmethod
from dataclasses import dataclass

class CompilerBase(ABC):
    @abstractmethod
    def target_split(self) -> str:
        raise NotImplementedError

class ConcreteSplitMixin:
    def target_split(self) -> str:
        return "held_out"

class LeftAlignedCompiler(ConcreteSplitMixin, CompilerBase):
    pass

@dataclass(frozen=True, kw_only=True)
class TrainVisualProbeCard:
    modality: str = "visual"

@dataclass(frozen=True, kw_only=True)
class HeldOutVisualProbeCard:
    visual_dim: int = 64
    split_tag: str = "held_out"
    fold_index: int = 0
    def eval_split(self) -> str:
        return f"{self.split_tag}:{self.fold_index}"

@dataclass(frozen=True, kw_only=True)
class HeldOutAudioProbeCard:
    audio_channels: int = 2
    split_tag: str = "held_out"
    fold_index: int = 0
    def eval_split(self) -> str:
        return f"{self.split_tag}:{self.fold_index}"

class ShownRung1Tier(CompilerBase):
    modality = "shown"
    def rung_label(self) -> str:
        return "rung-1"

class ToldRung1Tier(CompilerBase):
    modality = "told"
    def rung_label(self) -> str:
        return "rung-1"

class ShownRung2Tier(CompilerBase):
    def rung_label(self) -> str:
        return "rung-2"

class EmptyTierCombiner(ConcreteSplitMixin, CompilerBase):
    pass

class CombinerChildA(EmptyTierCombiner):
    def run_a(self) -> int:
        return 1

class CombinerChildB(EmptyTierCombiner):
    def run_b(self) -> int:
        return 2

class PlainActionWrapper:
    def __init__(self, child: CombinerChildA) -> None:
        self._child = child
    def invoke(self) -> int:
        return self._child.run_a() + 1

LIVE = (
    LeftAlignedCompiler,
    TrainVisualProbeCard,
    HeldOutVisualProbeCard,
    HeldOutAudioProbeCard,
    ShownRung1Tier,
    ToldRung1Tier,
    ShownRung2Tier,
    CombinerChildA,
    CombinerChildB,
    PlainActionWrapper,
)
""".strip()
        + "\n",
        encoding="utf-8",
    )

    g = ProgramGraph.build(tmp_path)
    # Concrete mixin left of ABC base satisfying @abstractmethod produces 0 lookup_conflicts
    assert g.resolved_classes["axes.LeftAlignedCompiler"].lookup_conflicts == ()
    assert g.resolved_classes["axes.LeftAlignedCompiler"].effective_abstract_methods == frozenset()

    ledger = g.compute_removable_class_ledger()
    assert ledger.empty_combiner_qualnames == ("axes.EmptyTierCombiner",)
    assert "axes.PlainActionWrapper" in ledger.single_owner_qualnames

    by_kind_and_ext = {
        (b.is_field_bundle, b.class_qualnames): b.shared_name_phrase
        for b in ledger.biclique_bundles
    }
    assert (
        by_kind_and_ext[(True, ("axes.HeldOutAudioProbeCard", "axes.HeldOutVisualProbeCard"))]
        == "HeldOut"
    )
    assert (
        by_kind_and_ext[(False, ("axes.HeldOutAudioProbeCard", "axes.HeldOutVisualProbeCard"))]
        == "HeldOut"
    )
    assert by_kind_and_ext[(False, ("axes.ShownRung1Tier", "axes.ToldRung1Tier"))] == "Rung1"


def test_handles_subclasses_external_mro_and_single_owner_slice_precision(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = 'anti_gh'\nversion = '0.1.0'\n", encoding="utf-8"
    )
    (tmp_path / "demo.py").write_text(
        """
from __future__ import annotations
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING
from metaclass_registry.declared_family import DeclaredFamily
from metaclass_registry.mro_dispatch import MroDispatch, handles
from unknown_ui import ExternalWidget

@dataclass(frozen=True)
class EventBase:
    pass

@dataclass(frozen=True)
class PromptAccepted(EventBase):
    pass

@dataclass(frozen=True)
class StreamSettled(EventBase):
    pass

class EventRouter(MroDispatch):
    @classmethod
    def route(cls, ev: object) -> str:
        return str(cls.handler_for(type(ev))(ev))

    @handles(PromptAccepted)
    @staticmethod
    def on_prompt(ev: PromptAccepted) -> str:
        return "prompt"

    @handles(StreamSettled)
    @staticmethod
    def on_settled(ev: StreamSettled) -> str:
        return "settled"

class StopReason(DeclaredFamily, affix="StopReason"):
    note = ""
    @classmethod
    def select(cls, key: str) -> type[StopReason]:
        return cls.member_named(key)

class EndTurnStopReason(StopReason):
    @classmethod
    def active(cls) -> bool:
        return True

class MaxTokensStopReason(StopReason):
    note = "max"

class RefusalStopReason(StopReason):
    note = "refusal"

class EditingRule:
    @classmethod
    def all_rules(cls) -> list[type[EditingRule]]:
        return list(cls.__subclasses__())

class VimInsertRule(EditingRule):
    pass

class OpenHostMixin:
    if TYPE_CHECKING:
        def post_message(self, msg: str) -> None: ...
    class Mounted:
        pass
    def notify(self) -> type[Mounted]:
        self.post_message("ok")
        return self.Mounted

class ConcreteWidget(OpenHostMixin, ExternalWidget):
    pass

class PrivateMode(StrEnum):
    FAST = "fast"

@dataclass(frozen=True)
class CollectionRow:
    key: str

class PrivateSidecar:
    def compute_bonus(self, x: int) -> int:
        return x + 5

class ServiceHost:
    def __init__(self) -> None:
        self._sidecar = PrivateSidecar()
        self.rows: list[CollectionRow] = []
        self.mode = PrivateMode.FAST

    def run(self, items: list[str]) -> int:
        self.rows = [CollectionRow(k) for k in items]
        return self._sidecar.compute_bonus(len(self.rows))

LIVE = (EventRouter, StopReason, EditingRule, ConcreteWidget, ServiceHost)
""".strip()
        + "\n",
        encoding="utf-8",
    )
    g = ProgramGraph.build(tmp_path)
    # 1. @handles credits G^req nominal admission so PromptAccepted != StreamSettled
    assert g.has_direct_nominal_type_test("demo.PromptAccepted")
    assert g.has_direct_nominal_type_test("demo.StreamSettled")
    ledger = g.compute_removable_class_ledger()
    assert "demo.PromptAccepted" not in ledger.duplicate_qualnames
    assert "demo.MaxTokensStopReason" not in ledger.data_leaf_qualnames
    # 2. __subclasses__() protects VimInsertRule from dead_class
    assert "demo.VimInsertRule" not in ledger.dead_qualnames
    # 3. Live external MroDispatch & DeclaredFamily introspection + nested class + TYPE_CHECKING + closed family
    assert "handler_for" in g.family_declared_members("demo.EventRouter")
    assert "member_named" in g.family_declared_members("demo.StopReason")
    assert "display_label" in g.family_declared_members("demo.StopReason")
    assert "Mounted" in g.family_declared_members("demo.OpenHostMixin")
    assert "post_message" in g.family_declared_members("demo.OpenHostMixin")
    assert not g.has_closed_first_party_family("demo.OpenHostMixin")
    assert g.has_closed_first_party_family("demo.EventRouter")
    # 4. Theorem 4.6 single_owner_slice flags 1:1 PrivateSidecar, NOT StrEnum or 1-to-N CollectionRow
    assert "demo.PrivateSidecar" in ledger.single_owner_qualnames
    assert "demo.PrivateMode" not in ledger.single_owner_qualnames
    assert "demo.CollectionRow" not in ledger.single_owner_qualnames


def test_pep695_type_params_guard_narrowing_and_c3_subclass_cobases(tmp_path: Path) -> None:
    import sys

    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = 'c3_narrow'\nversion = '0.1.0'\n", encoding="utf-8"
    )
    pep695_snippet = (
        """
class UnrelatedDelivery:
    only_unrelated: int = 1

class Outcome:
    @classmethod
    def settle[UnrelatedDelivery](cls, item: UnrelatedDelivery) -> UnrelatedDelivery:
        item.record_step()
        return item
"""
        if sys.version_info >= (3, 12)
        else ""
    )
    (tmp_path / "c3_mod.py").write_text(
        (
            """
from __future__ import annotations
from abc import ABC
"""
            + pep695_snippet
            + """
class ShapeFamily:
    @classmethod
    def _register_shape(cls) -> None:
        pass

class ShapeMember:
    def __init_subclass__(cls) -> None:
        super().__init_subclass__()
        if not issubclass(cls, ShapeFamily):
            raise TypeError("must inherit ShapeFamily")
        cls._register_shape()

class BusGoalsMixin:
    goals: tuple[str, ...] = ()

class CliBus(ABC):
    pass

class LiveComms(BusGoalsMixin, CliBus):
    pass
"""
        ).strip()
        + "\n",
        encoding="utf-8",
    )
    g = ProgramGraph.build(tmp_path)
    mod = g.modules_by_name["c3_mod"]
    attr_sites = {(s.attr_name, s.receiver_type) for s in mod.typed_attributes if not s.is_write}
    if sys.version_info >= (3, 12):
        # Unbound PEP 695 [UnrelatedDelivery] must NOT bind item to class UnrelatedDelivery
        assert ("record_step", "UnrelatedDelivery") not in attr_sites
    # Negative issubclass guard narrows cls to ShapeFamily
    assert ("_register_shape", "ShapeFamily") in attr_sites
    # C3 subclass co-base MRO exposes BusGoalsMixin.goals on CliBus family
    assert "goals" in g.family_declared_members("c3_mod.CliBus")


def test_preserve_nominal_newtypes_collection_wrappers_and_c3_wire_variants(
    tmp_path: Path,
) -> None:
    """Ensure container classes (tuple[T, ...]), NominalText newtypes, external OperationKind tokens, and C3 sum-type variants never get de-nominalized."""
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = 'nom_guard'\nversion = '0.1.0'\n", encoding="utf-8"
    )
    (tmp_path / "nom.py").write_text(
        """
from __future__ import annotations
from dataclasses import dataclass
from typing import ClassVar
from external_fw import OperationKind, WireModel
from metaclass_registry.declared_family import DeclaredFamily

class NominalText(str):
    pass

class CodexPlan(NominalText):
    pass

class BranchName(NominalText):
    pass

class UsageReport(OperationKind):
    pass

class VersionCheck(OperationKind):
    pass

class LineRole(DeclaredFamily, affix="Role"):
    italic: ClassVar[bool] = False
    colour: ClassVar[str] = "fg"

class MutedRole(LineRole):
    colour = "muted"

class AgentRole(LineRole):
    colour = "primary"

class ThinkingRole(MutedRole):
    italic = True

class EmphasisAgentRole(AgentRole):
    italic = True

class TextBody(WireModel):
    def acc(self) -> str:
        return "txt"

class AccumulatedItem:
    pass

class AssistantItem(TextBody, AccumulatedItem):
    wire_tag = "agent"

class PlanItem(TextBody, AccumulatedItem):
    wire_tag = "plan"

class SourceItem:
    def label(self) -> str:
        return "s"

@dataclass(frozen=True)
class SourceCollection:
    sources: tuple[SourceItem, ...]
    def joined(self) -> str:
        return ",".join(s.label() for s in self.sources)

def use_all(plan: CodexPlan, branch: BranchName, role: type[LineRole]) -> tuple[object, ...]:
    col = SourceCollection((SourceItem(),))
    return (plan, branch, role, UsageReport, VersionCheck, ThinkingRole, EmphasisAgentRole, AssistantItem(), PlanItem(), col.joined())
""".strip()
        + "\n",
        encoding="utf-8",
    )
    g = ProgramGraph.build(tmp_path)
    ledger = g.compute_removable_class_ledger()
    assert "nom.SourceCollection" not in ledger.single_owner_qualnames
    assert "nom.CodexPlan" not in ledger.duplicate_qualnames
    assert "nom.BranchName" not in ledger.duplicate_qualnames
    assert "nom.UsageReport" not in ledger.duplicate_qualnames
    assert "nom.VersionCheck" not in ledger.duplicate_qualnames
    assert "nom.ThinkingRole" not in ledger.cartesian_qualnames
    assert "nom.AssistantItem" not in ledger.cartesian_qualnames
    assert "nom.PlanItem" not in ledger.cartesian_qualnames


def test_preserve_virtual_constant_methods_sum_variants_k22_grids_and_null_objects(
    tmp_path: Path,
) -> None:
    """Protect virtual constant-returning overrides, empty sum-type markers, non-K22 mixin chains, nested events, and polymorphic Null-Objects."""
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = 'nom_wave2'\nversion = '0.1.0'\n", encoding="utf-8"
    )
    (tmp_path / "wave2.py").write_text(
        """
from __future__ import annotations
from dataclasses import dataclass
from typing import Generic, TypeVar
from unknown_ui import ExternalButton, Message

T = TypeVar("T")

class RelayEnding:
    def describe(self) -> str:
        return "ended"

class ConnectorClosed(RelayEnding):
    def describe(self) -> str:
        return "the connector closed the observation"

class ObservationRetired(RelayEnding):
    def describe(self) -> str:
        return "the observation was retired"

class SettingChangeResult:
    pass

class ModelChanged(SettingChangeResult):
    pass

class ThinkingChanged(SettingChangeResult):
    pass

@dataclass(frozen=True)
class Applied(Generic[T]):
    value: T

@dataclass(frozen=True)
class AlreadyApplied(Generic[T]):
    value: T

class PendingPhase:
    pass

class PromptPhase:
    pass

class BusOutcome:
    pass

class UnstartedPhase:
    pass

class NotYetSent(PendingPhase, BusOutcome):
    pass

class PromptStarted(PendingPhase, PromptPhase):
    pass

class PromptUnstarted(UnstartedPhase, PromptPhase):
    pass

class SpacedAbove:
    pass

class DockedBottom:
    pass

class GoalCloseButton(SpacedAbove, DockedBottom, ExternalButton):
    pass

class SearchWidget:
    class Requested(Message):
        pass

class JumpWidget:
    class Requested(Message):
        pass

class LiveProjectionOverlay:
    def park_document(self, doc_id: str) -> bool:
        return bool(doc_id)

class NoProjectionOverlay:
    def park_document(self, doc_id: str) -> bool:
        return False

class OverlayHost:
    def __init__(self) -> None:
        self._overlay = NoProjectionOverlay()
    def check(self) -> bool:
        return self._overlay.park_document("a")

LIVE = (
    ConnectorClosed,
    ObservationRetired,
    ModelChanged,
    ThinkingChanged,
    Applied,
    AlreadyApplied,
    NotYetSent,
    PromptStarted,
    PromptUnstarted,
    GoalCloseButton,
    SearchWidget,
    JumpWidget,
    LiveProjectionOverlay,
    OverlayHost,
)
""".strip()
        + "\n",
        encoding="utf-8",
    )
    g = ProgramGraph.build(tmp_path)
    ledger = g.compute_removable_class_ledger()
    assert "wave2.ConnectorClosed" not in ledger.data_leaf_qualnames
    assert "wave2.ObservationRetired" not in ledger.data_leaf_qualnames
    assert "wave2.ModelChanged" not in ledger.data_leaf_qualnames
    assert "wave2.ThinkingChanged" not in ledger.data_leaf_qualnames
    assert "wave2.Applied" not in ledger.duplicate_qualnames
    assert "wave2.AlreadyApplied" not in ledger.duplicate_qualnames
    assert "wave2.SearchWidget.Requested" not in ledger.duplicate_qualnames
    assert "wave2.JumpWidget.Requested" not in ledger.duplicate_qualnames
    assert "wave2.NotYetSent" not in ledger.cartesian_qualnames
    assert "wave2.PromptStarted" not in ledger.cartesian_qualnames
    assert "wave2.GoalCloseButton" not in ledger.cartesian_qualnames
    assert "wave2.NoProjectionOverlay" not in ledger.single_owner_qualnames

    # Paper 1 Fig. 7 declared shared multi-parent combination (k=3, n=2 => k*n=6 > k+n=5) must be preserved
    (tmp_path / "fig7.py").write_text(
        """
class MixA:
    a = 1
class MixB:
    b = 2
class MixC:
    c = 3
class DeclaredSharedBundle(MixA, MixB, MixC):
    pass
class ConsumerOne(DeclaredSharedBundle):
    kind = "one"
class ConsumerTwo(DeclaredSharedBundle):
    kind = "two"
LIVE_FIG7 = (ConsumerOne, ConsumerTwo)
""".strip()
        + "\n",
        encoding="utf-8",
    )
    g_fig7 = ProgramGraph.build(tmp_path)
    assert (
        "fig7.DeclaredSharedBundle"
        not in g_fig7.compute_removable_class_ledger().empty_combiner_qualnames
    )
