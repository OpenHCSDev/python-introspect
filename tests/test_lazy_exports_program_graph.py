"""Regression tests for PEP 562 lazy_exports static binding & ProgramGraph public_reexports."""

from __future__ import annotations

from pathlib import Path

from python_introspect import ProgramGraph, extract_module_import_bindings


def test_lazy_exports_populates_import_bindings_and_public_reexports(tmp_path: Path) -> None:
    pkg = tmp_path / "sample_pkg"
    pkg.mkdir()
    init_src = """from __future__ import annotations

from python_introspect.public_api import lazy_exports

__all__ = list(
    lazy_exports(
        globals(),
        {
            ".stages": ("DatasetStage", "LiveDatasetStage"),
            "sample_pkg.sources": ["InPlaceSource"],
        },
    )
)
"""
    (pkg / "__init__.py").write_text(init_src, encoding="utf-8")
    (pkg / "stages.py").write_text(
        """class DatasetStage:
    def run(self) -> int:
        return 1


class LiveDatasetStage(DatasetStage):
    def run(self) -> int:
        return 2
""",
        encoding="utf-8",
    )
    (pkg / "sources.py").write_text(
        """class InPlaceSource:
    def root_dir(self) -> str:
        return "."
""",
        encoding="utf-8",
    )

    bindings = extract_module_import_bindings(
        init_src,
        module_name="sample_pkg",
        is_package_init=True,
    )
    assert bindings["DatasetStage"] == "sample_pkg.stages.DatasetStage"
    assert bindings["LiveDatasetStage"] == "sample_pkg.stages.LiveDatasetStage"
    assert bindings["InPlaceSource"] == "sample_pkg.sources.InPlaceSource"

    graph = ProgramGraph.build(
        tmp_path,
        subtrees=(pkg,),
        include_tests=False,
        cache_dir=tmp_path / "cache",
    )
    assert {
        "sample_pkg.stages.DatasetStage",
        "sample_pkg.stages.LiveDatasetStage",
        "sample_pkg.sources.InPlaceSource",
    }.issubset(graph.public_reexports)
    assert graph.compute_dead_classes() == ()
    init_mod = graph.modules_by_name["sample_pkg"]
    assert init_mod.has_explicit_all is True
    assert init_mod.explicit_all == frozenset(
        {"DatasetStage", "LiveDatasetStage", "InPlaceSource"}
    )
    assert "sample_pkg.stages" not in init_mod.top_level_imported_modules
    assert "sample_pkg.stages" in init_mod.imported_modules
