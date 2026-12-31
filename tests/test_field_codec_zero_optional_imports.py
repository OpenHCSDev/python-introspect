"""Verify FieldCodec encodes/decodes without importing absent optional libs and unboxes loaded numpy scalars."""

from __future__ import annotations

from dataclasses import dataclass
import json
import subprocess
import sys

import pytest

import python_introspect.nominal.field_codec as field_codec
from python_introspect.nominal import DeclaredRecord


@dataclass(frozen=True)
class SampleMetricRecord(DeclaredRecord):
    step: int
    score: float


def test_cold_subprocess_roundtrip_without_numpy_or_pydantic_loaded() -> None:
    probe = "\n".join(
        (
            "import sys",
            "from dataclasses import dataclass",
            "from python_introspect.nominal import DeclaredRecord",
            "@dataclass(frozen=True)",
            "class ProbeRecord(DeclaredRecord):",
            "    count: int",
            "encoded = ProbeRecord(count=3).to_wire()",
            "decoded = ProbeRecord.from_wire(encoded)",
            "assert decoded == ProbeRecord(count=3)",
            "assert 'numpy' not in sys.modules",
            "assert 'pydantic' not in sys.modules",
        )
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_field_codec_unboxes_loaded_numpy_scalars_to_stdlib_json_primitives() -> None:
    np = pytest.importorskip("numpy")
    unboxed_int = field_codec._unbox_numpy_value(np.int64(7))
    unboxed_float = field_codec._unbox_numpy_value(np.float64(0.25))
    assert json.dumps({"i": unboxed_int, "f": unboxed_float}) == '{"i": 7, "f": 0.25}'
    record = SampleMetricRecord(step=int(np.int64(7)), score=float(np.float64(0.25)))
    assert record.to_wire() == {"step": 7, "score": 0.25}
