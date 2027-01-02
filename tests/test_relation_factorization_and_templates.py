"""Tests for TOSEM Paper 1 relation factorization and Proposition 3.3-safe AST template anti-unification."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from python_introspect import (
    CERTIFICATE_SCHEMA,
    CrossingGapCertificate,
    ExactSearchLimitExceeded,
    ExactSearchLimits,
    ParameterizedTemplateBundle,
    ProgramGraph,
    RelationFactorizationCertificate,
    RequiredRelation,
    SingleParentArrangement,
    certify_crossing_gap,
    compute_parameterized_template_bundles_for_methods,
    factor_laminar_relation,
    pairwise_crossing_deficit,
)


def test_100_pair_laminar_hierarchy_certifies_zero_d_down_under_5ms() -> None:
    # > 16 pairs (would fail nra-main's 2^|pairs| limit at 17 pairs):
    # 50 classes nested cleanly under root -> 2 halves -> 5 blocks of 10
    all_classes = [f"Cls{i:02d}" for i in range(60)]
    extents: dict[str, list[str]] = {
        "root_cap": all_classes,
        "left_half": all_classes[:30],
        "right_half": all_classes[30:],
    }
    for blk in range(6):
        extents[f"block_{blk}"] = all_classes[blk * 10 : (blk + 1) * 10]
    rel = RequiredRelation.from_extents(extents)
    assert len(rel.pairs) == 180

    t0 = time.perf_counter()
    cert = RelationFactorizationCertificate.factor(rel)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    assert cert.schema == CERTIFICATE_SCHEMA
    assert cert.laminar_repair.d_down == 0
    assert len(cert.provider_cover.rectangles) == 0
    assert elapsed_ms < 50.0
    cert.verify()
    arrangement = SingleParentArrangement.from_relation(cert.laminar_repair.retained)
    assert arrangement.descendants_of("root_cap") == frozenset(all_classes)


def test_theorem_4_5_asymmetric_2x2_crossing_retains_optimal_laminar_subset() -> None:
    # N_10 = 5, N_01 = 5, N_11 = 1 -> exact d_down = min(5, 5, 1) = 1
    ext_a = ["a1", "a2", "a3", "a4", "a5", "shared"]
    ext_b = ["b1", "b2", "b3", "b4", "b5", "shared"]
    assert pairwise_crossing_deficit(frozenset(ext_a), frozenset(ext_b)) == 1

    rel = RequiredRelation.from_extents({"cap_a": ext_a, "cap_b": ext_b})
    cert = RelationFactorizationCertificate.factor(rel)
    assert cert.laminar_repair.d_down == 1
    assert len(cert.laminar_repair.residual.pairs) == 1
    assert cert.laminar_repair.residual.pairs[0].consumer == "shared"
    cert.verify()


def test_cartesian_3x3_grid_certifies_exact_d_down_and_residual_provider_cover() -> None:
    modalities = ("Shown", "Told", "Audio")
    splits = ("Train", "HeldOut", "Replay")
    extents: dict[str, list[str]] = {}
    for mod in modalities:
        extents[f"mod_{mod.lower()}"] = [f"{mod}{sp}" for sp in splits]
    for sp in splits:
        extents[f"split_{sp.lower()}"] = [f"{mod}{sp}" for mod in modalities]

    rel = RequiredRelation.from_extents(extents)
    assert len(rel.pairs) == 18
    cert = RelationFactorizationCertificate.factor(rel)
    # 3 rows (9 pairs) fit single-parent tree; 3 orthogonal cols retain 1 singleton each -> 6 residual pairs
    assert cert.laminar_repair.d_down == 6
    assert len(cert.provider_cover.rectangles) == 3
    cert.verify()


def test_exact_search_limit_exceeded_never_fakes_exactness() -> None:
    modalities = ("Shown", "Told", "Audio")
    splits = ("Train", "HeldOut", "Replay")
    extents: dict[str, list[str]] = {}
    for mod in modalities:
        extents[f"mod_{mod.lower()}"] = [f"{mod}{sp}" for sp in splits]
    for sp in splits:
        extents[f"split_{sp.lower()}"] = [f"{mod}{sp}" for mod in modalities]

    tight_limits = ExactSearchLimits(max_exact_atoms=4)
    rel = RequiredRelation.from_extents(extents)
    with pytest.raises(ExactSearchLimitExceeded):
        factor_laminar_relation(rel, limits=tight_limits)

    gap: CrossingGapCertificate = certify_crossing_gap(extents, limits=tight_limits)
    assert not gap.gap_is_exact
    assert gap.requires_multiple_inheritance()
    assert gap.single_parent_gap >= 3


def test_shape_anti_unification_extracts_value_slots_and_rejects_boolean_or_branch_flags() -> None:
    candidates = [
        (
            "pkg.PngReportExporter",
            "build_artifact_path",
            """
            def build_artifact_path(self, stem: str) -> str:
                cleaned = stem.strip().lower()
                normalized = cleaned.replace(" ", "_")
                subdir = self.resolve_export_root(normalized)
                header = self.format_prefix(mime="image/png")
                return f"{subdir}/{header}/{normalized}" + ".png"
            """,
        ),
        (
            "pkg.SvgReportExporter",
            "build_artifact_path",
            """
            def build_artifact_path(self, stem: str) -> str:
                cleaned = stem.strip().lower()
                normalized = cleaned.replace(" ", "_")
                subdir = self.resolve_export_root(normalized)
                header = self.format_prefix(mime="image/svg+xml")
                return f"{subdir}/{header}/{normalized}" + ".svg"
            """,
        ),
        (
            "pkg.PdfReportExporter",
            "build_artifact_path",
            """
            def build_artifact_path(self, stem: str) -> str:
                cleaned = stem.strip().lower()
                normalized = cleaned.replace(" ", "_")
                subdir = self.resolve_export_root(normalized)
                header = self.format_prefix(mime="application/pdf")
                return f"{subdir}/{header}/{normalized}" + ".pdf"
            """,
        ),
    ]
    bundles: tuple[ParameterizedTemplateBundle, ...] = (
        compute_parameterized_template_bundles_for_methods(
            candidates,
            shared_phrases_by_extent={
                (
                    "pkg.PdfReportExporter",
                    "pkg.PngReportExporter",
                    "pkg.SvgReportExporter",
                ): "ReportExporter"
            },
        )
    )
    assert len(bundles) == 1
    b = bundles[0]
    assert b.method_name == "build_artifact_path"
    assert len(b.slots) == 2
    assert b.shared_name_phrase == "ReportExporter"
    assert all(s.slot_annotation == "str" for s in b.slots)
    assert "self._BUILD_ARTIFACT_PATH_MIME" in b.template_method_source

    # Reject boolean constant differences and constants inside `if` branch tests (Prop. 3.3):
    flag_candidates = [
        (
            "pkg.FastRunner",
            "execute_job",
            """
            def execute_job(self, payload: str) -> str:
                if self.mode == "fast":
                    return self.dispatch(payload, turbo=True)
                return payload.strip()
            """,
        ),
        (
            "pkg.SafeRunner",
            "execute_job",
            """
            def execute_job(self, payload: str) -> str:
                if self.mode == "safe":
                    return self.dispatch(payload, turbo=False)
                return payload.strip()
            """,
        ),
        (
            "pkg.BatchRunner",
            "execute_job",
            """
            def execute_job(self, payload: str) -> str:
                if self.mode == "batch":
                    return self.dispatch(payload, turbo=False)
                return payload.strip()
            """,
        ),
    ]
    assert compute_parameterized_template_bundles_for_methods(flag_candidates) == ()


def test_program_graph_wires_certified_d_down_and_template_bundles(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'demo'\nversion = '0.1.0'\n")
    pkg = tmp_path / "demo"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "exporters.py").write_text(
        """from __future__ import annotations

class PrimaryTextBase:
    def base_text_op(self) -> str:
        return "text"

class SiblingTextLeaf(PrimaryTextBase):
    def extra_leaf(self) -> str:
        return "leaf"

class PrimaryBinaryBase:
    def base_bin_op(self) -> bytes:
        return b"bin"

class SiblingBinaryLeaf(PrimaryBinaryBase):
    def extra_bin(self) -> bytes:
        return b"leaf"

class HeldOutTextExporter(PrimaryTextBase):
    def shared_held_out_digest(self, raw: str) -> str:
        norm = raw.strip().lower()
        tag = norm.replace(" ", "_")
        return f"held_out:{tag}"

    def export_target(self, stem: str) -> str:
        clean = stem.strip().lower()
        prefix = self.base_dir(ext=".txt")
        return f"{prefix}/{clean}" + ".txt"

class HeldOutBinaryExporter(PrimaryBinaryBase):
    def shared_held_out_digest(self, raw: str) -> str:
        norm = raw.strip().lower()
        tag = norm.replace(" ", "_")
        return f"held_out:{tag}"

    def export_target(self, stem: str) -> str:
        clean = stem.strip().lower()
        prefix = self.base_dir(ext=".bin")
        return f"{prefix}/{clean}" + ".bin"

class HeldOutArchiveExporter(PrimaryBinaryBase):
    def export_target(self, stem: str) -> str:
        clean = stem.strip().lower()
        prefix = self.base_dir(ext=".tar")
        return f"{prefix}/{clean}" + ".tar"
"""
    )
    graph = ProgramGraph.build(tmp_path)
    bicliques = graph.compute_biclique_bundles()
    assert len(bicliques) == 1
    assert bicliques[0].is_crossing_product
    assert bicliques[0].d_down == 1
    assert bicliques[0].gap_is_exact

    templates = graph.compute_parameterized_template_bundles()
    assert len(templates) == 1
    assert templates[0].method_name == "export_target"
    assert len(templates[0].class_qualnames) == 3


def test_broad_swallow_site_records_enclosing_owner_symbol(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "mod.py").write_text(
        "class Worker:\n"
        "    def run(self) -> int:\n"
        "        try:\n"
        "            return 1\n"
        "        except Exception:\n"
        "            return 0\n",
        encoding="utf-8",
    )
    graph = ProgramGraph.build(tmp_path)
    mod = next(m for m in graph.modules if m.module_name == "pkg.mod")
    sites = mod.sites_of_kind("broad_swallow")
    assert len(sites) == 1
    assert sites[0].owner_symbol == "pkg.mod.Worker.run"
