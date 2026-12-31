import math
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, ClassVar, Generic, TypeVar

import pytest
from annotated_types import Ge, Gt, Interval, Len, MinLen, Predicate
from metaclass_registry.declared_family import DeclaredFamily

from python_introspect.nominal import (
    AbsolutePathText,
    Absorbs,
    AcceptsNull,
    Accumulates,
    BoundedText,
    CapturedJson,
    CapturedJsonArray,
    CapturedJsonObject,
    DeclaredError,
    DeclaredRecord,
    ErrorRecord,
    ExternalJsonShape,
    FieldCodec,
    FrozenRecordMember,
    GitCommitText,
    Id128,
    IdentifierText,
    JsonShapeFamily,
    JsonShapeMember,
    JsonValue,
    MalformedRecord,
    NominalSpelling,
    NominalText,
    NullMember,
    NullWireValue,
    PathText,
    PresentMember,
    RecordedTimestamp,
    RecordMember,
    RecordProblems,
    ReportedError,
    ReportedFileNotFoundError,
    ReportedKeyError,
    ReportedNotImplementedError,
    ResourcePathText,
    Sealed,
    ServesDeclaration,
    Sha256Text,
    SharedValueDecoding,
    SingleFieldValue,
    SnapshotExclude,
    SnapshotName,
    TaggedRecordMember,
    TaggedUnion,
    TextDigest,
    TimestampText,
    UnitFuture,
    UnitTask,
    WireAbsentNone,
    WireBind,
    WireChoices,
    WireContext,
    WireExclude,
    WireInline,
    WireName,
    WireNullDefault,
    WireOmitDefault,
    WireOrder,
    WireRequired,
    WireTransient,
    projected,
)

T = TypeVar("T")


def test_cold_start_without_pydantic() -> None:
    code = """
import sys
sys.modules["pydantic"] = None
from dataclasses import dataclass
from python_introspect.nominal import FieldCodec

@dataclass(frozen=True)
class Ping:
    host: str
    port: int

raw = FieldCodec.encode_record(Ping("localhost", 5555))
decoded = FieldCodec.decode(Ping, raw)
assert decoded == Ping("localhost", 5555)
schema = FieldCodec.record_schema(Ping)
assert schema["required"] == ["host", "port"]
"""
    repo_src = str(Path(__file__).resolve().parents[1] / "src")
    env = {**os.environ, "PYTHONPATH": repo_src}
    proc = subprocess.run(
        [sys.executable, "-c", code],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_strict_json_parse_and_scalars() -> None:
    assert FieldCodec.parse('{"ok": true, "n": 3}') == {"ok": True, "n": 3}
    assert FieldCodec.parse(b'{"ok": false}') == {"ok": False}

    with pytest.raises(MalformedRecord, match="Duplicate"):
        FieldCodec.parse('{"a": 1, "a": 2}')

    with pytest.raises(MalformedRecord):
        FieldCodec.decode(int, True)
    with pytest.raises(MalformedRecord):
        FieldCodec.decode(float, False)
    assert FieldCodec.decode(float, 7) == 7
    with pytest.raises(MalformedRecord):
        FieldCodec.decode(float, math.nan)
    with pytest.raises(MalformedRecord):
        FieldCodec.decode(JsonValue, {"bad": math.inf})

    encoded_bytes = FieldCodec.encode(b"hello-wire", bytes)
    assert encoded_bytes == "aGVsbG8td2lyZQ=="
    assert FieldCodec.decode(bytes, encoded_bytes) == b"hello-wire"
    assert FieldCodec.value_schema(bytes)["contentEncoding"] == "base64"

    assert FieldCodec.decode(tuple[int, str], [42, "ok"]) == (42, "ok")
    assert FieldCodec.decode(tuple[int, ...], [1, 2, 3]) == (1, 2, 3)
    assert FieldCodec.decode(frozenset[str], ["a", "b"]) == frozenset({"a", "b"})

    pair_map = {1: "one", 2: "two"}
    encoded_pairs = FieldCodec.encode(pair_map, dict[int, str])
    assert encoded_pairs == [[1, "one"], [2, "two"]]
    assert FieldCodec.decode(dict[int, str], encoded_pairs) == pair_map


@dataclass(frozen=True)
class GenericEnvelope(Generic[T]):
    payload: T


@dataclass(frozen=True)
class IntListEnvelope(GenericEnvelope[tuple[int, ...]]):
    tag: str


def test_generic_dataclass_substitution() -> None:
    item = IntListEnvelope(payload=(10, 20, 30), tag="batch")
    wire = FieldCodec.encode_record(item)
    assert wire == {"payload": [10, 20, 30], "tag": "batch"}
    assert FieldCodec.decode(IntListEnvelope, wire) == item


class CustomAttachmentScope(AcceptsNull[object], ExternalJsonShape[object], NullWireValue):
    @classmethod
    def wire_structure(cls, structural: object) -> object:
        del structural
        return (
            FieldCodec.value_decoder(type(None)) if hasattr(FieldCodec, "value_decoder") else None
        )

    @classmethod
    def from_wire(cls, data: object) -> "CustomAttachmentScope":
        FieldCodec.decode(type(None), data)
        return cls()

    @classmethod
    def schema(cls) -> dict[str, JsonValue]:
        return {"type": "null"}


@dataclass(frozen=True)
class NoAttachment(CustomAttachmentScope):
    @classmethod
    def wire_structure(cls, structural: object) -> object:
        from python_introspect.nominal.field_codec import compile_decoder

        del structural
        return compile_decoder(type(None))


class OptionalEndpoint(TaggedUnion, affix="Endpoint"):
    pass


@dataclass(frozen=True, slots=True)
class AbsentEndpoint(NullMember, OptionalEndpoint):
    pass


@dataclass(frozen=True, slots=True)
class TcpEndpoint(PresentMember, TaggedRecordMember, OptionalEndpoint):
    host: str
    port: int


@dataclass(frozen=True, slots=True)
class Coordinates:
    x: int
    y: int


@dataclass(frozen=True)
class ConfiguredJob(RecordMember):
    title: Annotated[str, WireName("job_title"), WireOrder(0)]
    coords: Annotated[Coordinates, WireInline()]
    endpoint: Annotated[OptionalEndpoint, WireAbsentNone()] = field(default_factory=AbsentEndpoint)
    attachment: Annotated[NoAttachment, WireAbsentNone()] = field(default_factory=NoAttachment)
    mode: Annotated[str, WireChoices(lambda: ("fast", "accurate")), WireNullDefault()] = "fast"
    retries: Annotated[int, WireOmitDefault()] = 3
    secret_token: Annotated[str, WireExclude()] = "hidden"
    local_handle: Annotated[object, WireTransient()] = None


def test_directives_inline_and_null_wire_value_omission() -> None:
    job = ConfiguredJob(
        title="train",
        coords=Coordinates(4, 9),
        secret_token="top-secret",
        local_handle=object(),
    )
    encoded = job.to_wire()
    assert encoded == {"job_title": "train", "x": 4, "y": 9, "mode": "fast"}
    assert "secret_token" not in encoded
    assert "endpoint" not in encoded
    assert "attachment" not in encoded
    assert "retries" not in encoded

    decoded = FieldCodec.decode(
        ConfiguredJob,
        {"job_title": "train", "x": 4, "y": 9, "mode": None},
    )
    assert decoded.title == "train"
    assert decoded.coords == Coordinates(4, 9)
    assert decoded.endpoint == AbsentEndpoint()
    assert decoded.attachment == NoAttachment()
    assert decoded.mode == "fast"

    with_tcp = ConfiguredJob(
        title="serve",
        coords=Coordinates(1, 2),
        endpoint=TcpEndpoint("10.0.0.2", 8766),
        retries=5,
    )
    encoded_tcp = with_tcp.to_wire()
    assert encoded_tcp["endpoint"] == {"kind": "tcp", "host": "10.0.0.2", "port": 8766}
    assert encoded_tcp["retries"] == 5
    assert FieldCodec.decode(ConfiguredJob, encoded_tcp).endpoint == TcpEndpoint("10.0.0.2", 8766)

    with pytest.raises(RecordProblems) as exc_info:
        FieldCodec.decode(
            ConfiguredJob,
            {"job_title": "bad", "x": "oops", "y": 1, "mode": "turbo", "bogus": 123},
        )
    problems = exc_info.value.problems
    assert "coords.x" in problems
    assert "mode" in problems
    assert "bogus" in problems


class InlineAction(TaggedUnion, affix="Action"):
    pass


@dataclass(frozen=True, slots=True)
class StartAction(TaggedRecordMember, InlineAction):
    workers: int


@dataclass(frozen=True, slots=True)
class StopAction(TaggedRecordMember, InlineAction):
    graceful: bool = True


@dataclass(frozen=True, slots=True)
class ActionEnvelope:
    request_id: str
    action: Annotated[InlineAction, WireInline()]


def test_inline_declared_family_plan() -> None:
    env = ActionEnvelope("req-1", StartAction(workers=4))
    wire = FieldCodec.encode_record(env)
    assert wire == {"request_id": "req-1", "kind": "start", "workers": 4}
    assert FieldCodec.decode(ActionEnvelope, wire) == env


class DetailViewExclude(WireExclude):
    pass


@dataclass(frozen=True)
class AccountSnapshot:
    user: str
    api_key: Annotated[str, DetailViewExclude(), SnapshotExclude()]
    internal_note: Annotated[str, WireExclude(), SnapshotName("note")] = "n/a"

    @projected(view=WireExclude, name="summary")
    def wire_summary(self) -> str:
        return f"wire:{self.user}"

    @projected(view=WireExclude, name="wire_tag")
    def inherited_tag(self) -> str:
        return "v1"

    @projected(view=DetailViewExclude, name="summary")
    def detail_summary(self) -> str:
        return f"detail:{self.user}"


def test_p108_c3_view_projection_inheritance_and_collision() -> None:
    snap = AccountSnapshot(user="tristan", api_key="secret-123", internal_note="ops")

    wire_proj = FieldCodec.project(snap, WireExclude)
    assert wire_proj == {
        "user": "tristan",
        "summary": "wire:tristan",
        "wire_tag": "v1",
    }

    detail_proj = FieldCodec.project(snap, DetailViewExclude)
    assert detail_proj == {
        "user": "tristan",
        "internal_note": "ops",
        "summary": "detail:tristan",
        "wire_tag": "v1",
    }

    snap_proj = FieldCodec.project(snap, SnapshotExclude)
    assert snap_proj == {"user": "tristan", "note": "ops"}

    @dataclass(frozen=True)
    class ConflictingProjections:
        x: int

        @projected(view=WireExclude, name="dup")
        def first(self) -> int:
            return self.x

        @projected(view=WireExclude, name="dup")
        def second(self) -> int:
            return self.x + 1

    with pytest.raises(TypeError, match="Conflicting projected wire name"):
        FieldCodec.project(ConflictingProjections(1), WireExclude)


class LedgerCell(DeclaredFamily, JsonShapeFamily, JsonShapeMember, affix="Cell"):
    pass


@dataclass(frozen=True, slots=True)
class TextCell(LedgerCell):
    value: str


@dataclass(frozen=True, slots=True)
class CountCell(LedgerCell):
    value: int


@dataclass(frozen=True, slots=True)
class ItemsCell(LedgerCell):
    value: tuple[str, ...]


class SelectiveShape(DeclaredFamily, JsonShapeFamily, affix="Shape"):
    pass


@dataclass(frozen=True, slots=True)
class DictShape(SelectiveShape, JsonShapeMember):
    value: dict[str, int]


def test_json_shape_family_and_captured_json() -> None:
    assert FieldCodec.decode(LedgerCell, "hello") == TextCell("hello")
    assert FieldCodec.decode(LedgerCell, 99) == CountCell(99)
    assert FieldCodec.decode(LedgerCell, ["a", "b"]) == ItemsCell(("a", "b"))
    assert FieldCodec.encode(ItemsCell(("a", "b")), LedgerCell) == ["a", "b"]

    assert FieldCodec.decode(SelectiveShape, {"k": 5}) == DictShape({"k": 5})
    with pytest.raises(MalformedRecord):
        FieldCodec.decode(SelectiveShape, "not-owned")

    with pytest.raises(TypeError, match="Two LedgerCell owners"):

        @dataclass(frozen=True)
        class DuplicateTextCell(LedgerCell):
            value: str

    captured_obj = CapturedJson.capture({"a": 1})
    assert isinstance(captured_obj, CapturedJsonObject)
    assert CapturedJson.capture(captured_obj) is captured_obj
    captured_arr = CapturedJson.capture([1, 2])
    assert isinstance(captured_arr, CapturedJsonArray)


class GrantToken(NominalText):
    pass


class GrantTokenSpelling(NominalSpelling[GrantToken]):
    spelling = re.compile(r"grant_[a-z0-9]{6}")


class CustomPathLike:
    def __init__(self, raw: str) -> None:
        self._raw = raw

    def __fspath__(self) -> str:
        return self._raw


@dataclass(frozen=True)
class ResourceRecord:
    grant_id: Id128
    commit: Annotated[str, GitCommitText]
    digest: Annotated[str, Sha256Text]
    token: GrantToken
    ident: Annotated[str, IdentifierText]
    rel_path: Annotated[str, ResourcePathText]
    fs_path: Annotated[Path, PathText]
    abs_path: Annotated[Path, AbsolutePathText]
    summary: Annotated[str, BoundedText]
    recorded_at: Annotated[RecordedTimestamp, TimestampText]


def test_nominal_text_paths_and_digests() -> None:
    digest = TextDigest.hex_of("openhcs-remote")
    assert digest == TextDigest.hex_of(b"openhcs-remote")
    assert TextDigest.of("openhcs-remote").matches("openhcs-remote")
    rec = ResourceRecord(
        grant_id=Id128("0123456789abcdef0123456789abcdef"),
        commit="ec4222e",
        digest=digest,
        token=GrantToken("grant_abc123"),
        ident="node-01",
        rel_path="models/ckpt.safetensors",
        fs_path=Path("runs/exp1"),
        abs_path=Path.cwd().resolve(),
        summary="single line summary",
        recorded_at=RecordedTimestamp("2026-12-28T21:00:00Z"),
    )
    wire = FieldCodec.encode_record(rec)
    assert FieldCodec.decode(ResourceRecord, wire) == rec
    sample_rel = str(Path("a", "b"))
    assert PathText.encode(CustomPathLike(sample_rel)) == sample_rel

    with pytest.raises(MalformedRecord):
        FieldCodec.decode(Annotated[str, ResourcePathText], "/etc/passwd")
    with pytest.raises(MalformedRecord):
        FieldCodec.decode(Annotated[str, ResourcePathText], "a/../b")
    with pytest.raises(MalformedRecord):
        FieldCodec.decode(Annotated[str, IdentifierText], "has space")
    with pytest.raises(MalformedRecord):
        FieldCodec.decode(GrantToken, "grant_UPPER!")


class QuotaExceededRefusal(DeclaredError, ValueError):
    wire_type: ClassVar[object] = tuple[int]

    @property
    def limit(self) -> int:
        return int(self.args[0])


class RpcRequest(TaggedUnion, affix="Request"):
    pass


@dataclass(frozen=True)
class PingRequest(TaggedRecordMember, RpcRequest):
    host: str

    def execute(self) -> str:
        return "unserved"


class ServedPingRequest(PingRequest, metaclass=ServesDeclaration):
    def execute(self) -> str:
        return f"pong:{self.host}"


def test_errors_serves_declaration_sealed_and_fold() -> None:
    declared_wire = FieldCodec.encode(QuotaExceededRefusal(10), Exception)
    restored_declared = FieldCodec.decode(Exception, declared_wire)
    assert isinstance(restored_declared, QuotaExceededRefusal)
    assert isinstance(restored_declared, ValueError)
    assert restored_declared.limit == 10

    for orig, expected_cls, std_cls in (
        (KeyError("missing"), ReportedKeyError, LookupError),
        (NotImplementedError("todo"), ReportedNotImplementedError, RuntimeError),
        (FileNotFoundError("gone"), ReportedFileNotFoundError, OSError),
    ):
        err_record = ErrorRecord.of(orig)
        restored = FieldCodec.decode(Exception, FieldCodec.encode(orig, Exception))
        assert err_record.error(Exception).args == restored.args
        assert isinstance(restored, ReportedError)
        assert isinstance(restored, expected_cls)
        assert isinstance(restored, std_cls)

    decoded_req = FieldCodec.decode(RpcRequest, {"kind": "ping", "host": "gpu-box"})
    assert isinstance(decoded_req, ServedPingRequest)
    assert decoded_req.execute() == "pong:gpu-box"

    class InternalBase(Sealed):
        pass

    assert Sealed in InternalBase.__mro__

    @dataclass(frozen=True)
    class SumFold(Accumulates):
        total: int

        def including(self, part: "FoldStep") -> "FoldStep":
            assert isinstance(part, SumFold)
            return SumFold(self.total + part.total)

    @dataclass(frozen=True)
    class AbortFold(Absorbs):
        reason: str

    FoldStep = SumFold | AbortFold
    acc: FoldStep = SumFold(2)
    acc = SumFold(5).joined(acc)
    assert acc == SumFold(7)
    acc = AbortFold("stop").joined(acc)
    acc = SumFold(9).joined(acc)
    assert acc == AbortFold("stop")
    assert UnitFuture is not None and UnitTask is not None


def test_context_bind_and_shared_value_decoding() -> None:
    @dataclass(frozen=True, slots=True)
    class SharedNode(FrozenRecordMember):
        label: str

    decoding = SharedValueDecoding()
    try:
        payload = {"label": "shared"}
        first = decoding.decode(SharedNode, payload)
        second = decoding.decode(SharedNode, payload)
        assert first == SharedNode("shared")
        assert second == SharedNode("shared")
    finally:
        decoding.close()

    @dataclass(frozen=True)
    class BoundChild:
        tenant: Annotated[str, WireContext()]
        item: str

    @dataclass(frozen=True)
    class BoundParent:
        tenant_id: str
        child: Annotated[BoundChild, WireBind({"tenant": "tenant_id"})]

    decoded = FieldCodec.decode(
        BoundParent,
        {"tenant_id": "lab-a", "child": {"item": "plate-1"}},
    )
    assert decoded == BoundParent("lab-a", BoundChild(tenant="lab-a", item="plate-1"))

    @dataclass(frozen=True, slots=True)
    class BoxedCount(SingleFieldValue):
        count: Annotated[int, WireRequired()]

    assert FieldCodec.encode(BoxedCount(7), BoxedCount) == 7
    assert FieldCodec.decode(BoxedCount, 7) == BoxedCount(7)


def test_optional_pydantic_integration() -> None:
    pydantic = pytest.importorskip("pydantic")
    from python_introspect.nominal.field_codec import PydanticWireValue

    class SampleModel(pydantic.BaseModel, PydanticWireValue):
        name: str
        score: int

    @dataclass(frozen=True)
    class ModelHolder:
        model: SampleModel

    holder = ModelHolder(SampleModel(name="alpha", score=9))
    wire = FieldCodec.encode_record(holder)
    assert wire == {"model": {"name": "alpha", "score": 9}}
    assert FieldCodec.decode(ModelHolder, wire) == holder


class SampleMode(DeclaredFamily, affix="Mode"):
    pass


class FastMode(SampleMode):
    pass


class SafeMode(SampleMode):
    pass


@dataclass(frozen=True, slots=True)
class _ModeSelectionRecord:
    mode: type[SampleMode] = FastMode


def test_declared_family_class_field_roundtrip_and_schema() -> None:
    record = _ModeSelectionRecord(mode=SafeMode)
    encoded = FieldCodec.encode(record, _ModeSelectionRecord)
    assert encoded == {"mode": "safe"}
    assert FieldCodec.decode(_ModeSelectionRecord, encoded) == record
    schema = FieldCodec.value_schema(_ModeSelectionRecord)
    assert "properties" in schema


NonBlankText = Annotated[str, MinLen(1), Predicate(str.strip)]
PositiveFloat = Annotated[float, Gt(0)]
NonNegativeInt = Annotated[int, Ge(0)]


@dataclass(frozen=True, slots=True)
class _DerivedViewportRecord(DeclaredRecord):
    center: tuple[float, float, float]
    zoom: PositiveFloat
    dims: tuple[NonNegativeInt, ...] = ()


@dataclass(frozen=True, slots=True)
class _DerivedBoundsRecord(DeclaredRecord):
    bounds: tuple[float, float]
    label: NonBlankText = "main"

    def __post_init__(self) -> None:
        if self.bounds[0] >= self.bounds[1]:
            raise ValueError("Lower bound must precede upper bound.")


def test_declared_record_derives_constructor_wire_and_schema_constraints() -> None:
    viewport = _DerivedViewportRecord(center=(0, -2.5, 4.25), zoom=3, dims=[2, 0, 4])
    assert viewport.center == (0.0, -2.5, 4.25)
    assert type(viewport.center[0]) is float
    assert type(viewport.zoom) is float
    assert viewport.dims == (2, 0, 4)

    wire = viewport.to_wire()
    assert wire == {"center": [0.0, -2.5, 4.25], "zoom": 3.0, "dims": [2, 0, 4]}
    assert _DerivedViewportRecord.from_wire(wire) == viewport
    assert _DerivedViewportRecord.decode_wire(
        {"center": (1, 2, 3), "zoom": 2}
    ) == _DerivedViewportRecord(center=(1.0, 2.0, 3.0), zoom=2.0)
    with pytest.raises(MalformedRecord, match="dims"):
        _DerivedViewportRecord.decode_wire(
            {"center": (1, 2, 3), "zoom": 2},
            require_all_fields=True,
        )

    schema = FieldCodec.value_schema(_DerivedViewportRecord)
    props = schema["properties"]
    assert isinstance(props, dict)
    assert props["zoom"] == {"type": "number", "exclusiveMinimum": 0}
    assert props["dims"] == {
        "type": "array",
        "items": {"type": "integer", "minimum": 0},
        "default": [],
    }

    for bad_center in ((0, True, 2), (0, 1, float("nan")), (0, 1, float("inf")), (0, 1)):
        with pytest.raises((TypeError, ValueError)):
            _DerivedViewportRecord(center=bad_center, zoom=1.0)  # type: ignore[arg-type]

    with pytest.raises(TypeError):
        _DerivedViewportRecord(center=(0, 1, 2), zoom=True)
    with pytest.raises(ValueError):
        _DerivedViewportRecord(center=(0, 1, 2), zoom=0)
    with pytest.raises(ValueError):
        _DerivedViewportRecord(center=(0, 1, 2), zoom=1, dims=(2, -1))
    with pytest.raises(MalformedRecord):
        FieldCodec.decode(_DerivedViewportRecord, {"center": [0, 1, 2], "zoom": 0})
    with pytest.raises(MalformedRecord):
        FieldCodec.decode(_DerivedViewportRecord, {"center": [0, 1, 2], "zoom": 1, "dims": [1, -3]})

    bounds = _DerivedBoundsRecord(bounds=(-10, 100), label="intensity")
    assert FieldCodec.decode(_DerivedBoundsRecord, bounds.to_wire()) == bounds
    with pytest.raises(ValueError, match="Lower bound"):
        _DerivedBoundsRecord(bounds=(5, 5))
    with pytest.raises(ValueError):
        _DerivedBoundsRecord(bounds=(0, 5), label="   ")

    interval_type = Annotated[int, Interval(ge=2, lt=10)]
    len_type = Annotated[list[int], Len(1, 3)]
    assert FieldCodec.value_schema(interval_type) == {
        "type": "integer",
        "minimum": 2,
        "exclusiveMaximum": 10,
    }
    assert FieldCodec.value_schema(len_type) == {
        "type": "array",
        "items": {"type": "integer"},
        "minItems": 1,
        "maxItems": 3,
    }
    assert FieldCodec.decode(interval_type, 5) == 5
    with pytest.raises(MalformedRecord):
        FieldCodec.decode(interval_type, 10)
    with pytest.raises(MalformedRecord):
        FieldCodec.decode(len_type, [])


def test_external_json_shape_derives_generic_pydantic_schema_and_validation() -> None:
    pydantic = pytest.importorskip("pydantic")

    adapter = pydantic.TypeAdapter(_DerivedViewportRecord)
    native = _DerivedViewportRecord((1, 2, 3), 2.5, (4, 8))
    assert adapter.validate_python(native) is native
    assert adapter.validate_python({"center": [0, 1, 2], "zoom": 3}) == _DerivedViewportRecord(
        (0, 1, 2), 3
    )
    assert adapter.dump_python(native, mode="json") == {
        "center": [1.0, 2.0, 3.0],
        "zoom": 2.5,
        "dims": [4, 8],
    }
    json_schema = adapter.json_schema()
    assert set(json_schema["properties"]) == {"center", "zoom", "dims"}

    for bad_payload in (
        {"center": [0, True, 2], "zoom": 1},
        {"center": [0, 1, 2], "zoom": True},
        {"center": [0, 1, 2], "zoom": 0},
        {"center": [0, 1, 2], "zoom": 1, "unknown": 9},
    ):
        with pytest.raises(pydantic.ValidationError):
            adapter.validate_python(bad_payload)

    class _OuterModel(pydantic.BaseModel):
        viewport: _DerivedViewportRecord
        bounds: _DerivedBoundsRecord

    outer = _OuterModel.model_validate(
        {
            "viewport": {"center": (0, 1, 2), "zoom": 1.5},
            "bounds": _DerivedBoundsRecord((-5, 5)),
        }
    )
    assert outer.viewport == _DerivedViewportRecord((0.0, 1.0, 2.0), 1.5)
    assert outer.bounds == _DerivedBoundsRecord((-5.0, 5.0))
    assert "viewport" in _OuterModel.model_json_schema()["properties"]


class _SampleToken(NominalText):
    pass


class _SampleTokenSpelling(NominalSpelling[_SampleToken]):
    spelling = re.compile(r"tok_[a-z0-9]+")


@dataclass(frozen=True, slots=True)
class _Rung5UnifiedRecord(DeclaredRecord):
    token: _SampleToken
    mode: type[SampleMode] = FastMode
    weights: tuple[PositiveFloat, NonNegativeInt] = (1.0, 0)
    scores: dict[NonBlankText, NonNegativeInt] = field(default_factory=dict)


def test_native_value_decoder_constraints_and_constructor_admission() -> None:
    import python_introspect.nominal.field_codec as fc_mod

    for deleted_slop in (
        "_ConstrainedDecoder",
        "_ConstructorValueNormalizer",
        "_FloatConstructorNormalizer",
        "_TupleConstructorNormalizer",
        "_PydanticWireIngress",
    ):
        assert deleted_slop not in vars(fc_mod), f"{deleted_slop} should be deleted"

    rec = _Rung5UnifiedRecord(
        token="tok_alpha1",  # type: ignore[arg-type]
        mode="safe",  # type: ignore[arg-type]
        weights=[2, 5],  # type: ignore[arg-type]
        scores={"loss": 3, "acc": 9},
    )
    assert isinstance(rec.token, _SampleToken)
    assert rec.token == "tok_alpha1"
    assert rec.mode is SafeMode
    assert rec.weights == (2.0, 5)
    assert type(rec.weights[0]) is float

    # Fixed-tuple prefixItems schema preserves element constraints
    schema = FieldCodec.value_schema(_Rung5UnifiedRecord)
    props = schema["properties"]
    assert isinstance(props, dict)
    weights_schema = props["weights"]
    assert isinstance(weights_schema, dict)
    assert weights_schema["prefixItems"] == [
        {"type": "number", "exclusiveMinimum": 0},
        {"type": "integer", "minimum": 0},
    ]

    # Constrained decode_keys (selective mapping decode) enforces key & value constraints
    selected = FieldCodec.decode_selected(
        _Rung5UnifiedRecord,
        {
            "token": "tok_alpha1",
            "mode": "fast",
            "weights": [1.5, 2],
            "scores": {"loss": 4, "skip": 99},
        },
        {(_Rung5UnifiedRecord, "scores"): ("loss",)},
        fields=("token", "scores"),
    )
    assert selected.scores == {"loss": 4}

    with pytest.raises(MalformedRecord):
        FieldCodec.decode_selected(
            _Rung5UnifiedRecord,
            {
                "token": "tok_alpha1",
                "scores": {"   ": 4},
            },
            {(_Rung5UnifiedRecord, "scores"): ("   ",)},
            fields=("token", "scores"),
        )
    with pytest.raises(MalformedRecord):
        FieldCodec.decode_selected(
            _Rung5UnifiedRecord,
            {
                "token": "tok_alpha1",
                "scores": {"loss": -1},
            },
            {(_Rung5UnifiedRecord, "scores"): ("loss",)},
            fields=("token", "scores"),
        )

    # Constrained union arm selection encodes & decodes cleanly
    SignedSplit = Annotated[int, Ge(10)] | Annotated[int, Ge(0)]
    assert FieldCodec.encode(15, SignedSplit) == 15
    assert FieldCodec.decode(SignedSplit, 15) == 15
    with pytest.raises(MalformedRecord):
        FieldCodec.decode(SignedSplit, -1)


from python_introspect.nominal import OmittedWireValue


class _SampleAbsent(OmittedWireValue):
    __slots__ = ()


_SAMPLE_ABSENT = _SampleAbsent()


def test_omitted_wire_value_tristate_and_unified_json_value() -> None:
    import python_introspect as pi
    from python_introspect.nominal import (
        ConfigurationRecord,
        DeclaredChoice,
        DeclaredRecord,
        FieldCodec,
        InheritEmpty,
        LifecycleState,
        MalformedRecord,
        Pending,
        SharedJson,
        Successful,
        TitledChoice,
    )
    from python_introspect.nominal import (
        JsonObject as NominalJsonObject,
    )
    from python_introspect.nominal import (
        JsonValue as NominalJsonValue,
    )

    assert pi.JsonValue is NominalJsonValue
    assert pi.JsonObject is NominalJsonObject

    @dataclass(frozen=True, kw_only=True)
    class SparseSummary(DeclaredRecord):
        shape: tuple[int, ...] | _SampleAbsent = _SAMPLE_ABSENT
        spacing: float | None | _SampleAbsent = _SAMPLE_ABSENT
        components: pi.JsonObject | _SampleAbsent = _SAMPLE_ABSENT
        values: tuple[pi.JsonValue, ...] = ()

    empty = SparseSummary()
    assert FieldCodec.encode_record(empty) == {"values": []}

    explicit_null = SparseSummary(shape=[2, 4, 4], spacing=None, components={"well": "A01"})  # type: ignore[arg-type]
    assert explicit_null.shape == (2, 4, 4)
    encoded_null = FieldCodec.encode_record(explicit_null)
    assert encoded_null == {
        "shape": [2, 4, 4],
        "spacing": None,
        "components": {"well": "A01"},
        "values": [],
    }
    decoded_null = SparseSummary.decode_wire(encoded_null)
    assert decoded_null.shape == (2, 4, 4)
    assert decoded_null.spacing is None
    assert decoded_null.components == {"well": "A01"}

    decoded_omitted = SparseSummary.decode_wire({"values": [1, "x", {"nested": True}]})
    assert decoded_omitted.shape is _SAMPLE_ABSENT
    assert decoded_omitted.spacing is _SAMPLE_ABSENT
    assert decoded_omitted.components is _SAMPLE_ABSENT
    assert decoded_omitted.values == (1, "x", {"nested": True})

    with pytest.raises(MalformedRecord):
        SparseSummary.decode_wire({"shape": None, "values": []})

    schema = FieldCodec.record_schema(SparseSummary)
    props = schema["properties"]
    assert isinstance(props, dict)
    assert props["shape"] == {"type": "array", "items": {"type": "integer"}}

    @dataclass(frozen=True, kw_only=True)
    class SampleCfg(ConfigurationRecord):
        retries: int = 3

    @dataclass(frozen=True, kw_only=True)
    class FullCfg(SampleCfg):
        host: str = "localhost"

    updated = SampleCfg(retries=7).applied_to(FullCfg(retries=1, host="remote"))
    assert updated == FullCfg(retries=7, host="remote")
    assert InheritEmpty.apply("", "kept") == "kept"
    assert InheritEmpty.apply("override", "kept") == "override"

    class ModeChoice(DeclaredChoice):
        pass

    class FastChoice(TitledChoice, ModeChoice, declared_name="fast"):
        title = "Fast Mode"

    assert FastChoice.choice_label() == "Fast Mode"

    class JobLifecycle(DeclaredFamily, LifecycleState):
        pass

    class QueuedJob(Pending, JobLifecycle, declared_name="queued"):
        @classmethod
        def successors(cls) -> tuple[type[LifecycleState], ...]:
            return (DoneJob,)

    class DoneJob(Successful, JobLifecycle, declared_name="done"):
        pass

    assert JobLifecycle.transition_table() == {"queued": frozenset({"done"}), "done": frozenset()}

    shared_leaf: dict[str, NominalJsonValue] = {"k": [1, 2]}
    captured = SharedJson.of([shared_leaf, shared_leaf], list[dict[str, NominalJsonValue]])
    assert captured.roots[0] == captured.roots[1]
    assert captured.decode(list[dict[str, NominalJsonValue]]) == [{"k": [1, 2]}, {"k": [1, 2]}]


def test_v053_opaque_union_and_record_member_fits_wire() -> None:
    union_type = Annotated[GrantToken, GrantTokenSpelling] | AbsentEndpoint
    assert [FieldCodec.encode(AbsentEndpoint(), union_type)] == [None]
    assert FieldCodec.decode(union_type, None) == AbsentEndpoint()
    token = GrantToken("grant_abc123")
    assert FieldCodec.encode(token, union_type) == "grant_abc123"
    assert FieldCodec.decode(union_type, "grant_abc123") == token

    outcome_union = ConfiguredJob | IntListEnvelope
    expected_env = IntListEnvelope((1, 2, 3), tag="batch")
    envelope_wire = FieldCodec.encode(expected_env)
    assert FieldCodec.decode(outcome_union, envelope_wire) == expected_env


from python_introspect.nominal import DeclaredChoice, FieldRepresentation


class _SampleDecision(DeclaredChoice):
    pass


class _ApproveDecision(_SampleDecision):
    pass


class _UpperTagWire(FieldRepresentation[str]):
    @classmethod
    def encode(cls, value: str) -> object:
        return value.upper()

    @classmethod
    def decode(cls, value: object) -> str:
        return str(value).lower()

    @classmethod
    def schema(cls) -> dict[str, JsonValue]:
        return {"type": "string"}


def test_choice_class_encode_and_typed_field_representation() -> None:
    encoded_choice: str = FieldCodec.encode(_ApproveDecision)
    assert isinstance(encoded_choice, str)
    assert FieldCodec.decode(type[_SampleDecision], encoded_choice) is _ApproveDecision
    assert _UpperTagWire.encode("abc") == "ABC"
    assert _UpperTagWire.decode("ABC") == "abc"


def test_sequence_number_schemas_and_typed_wire_value() -> None:
    from typing_extensions import Self

    from python_introspect.nominal.field_codec import (
        EnvelopeSequence,
        JsonArray,
        JsonValue,
        ProjectionSequence,
        WireValue,
    )

    assert EnvelopeSequence.schema() == {"type": "integer", "minimum": 1}
    assert ProjectionSequence.schema() == {"type": "integer", "minimum": 0}

    @dataclass(frozen=True)
    class _TaggedItems(JsonArray, WireValue[list[JsonValue]]):
        items: tuple[str, ...]

        def to_wire(self) -> JsonValue:
            return list(self.items)

        @classmethod
        def from_wire(cls, data: list[JsonValue]) -> Self:
            return cls(tuple(str(x) for x in data))

    sample = _TaggedItems(("a", "b"))
    encoded = FieldCodec.encode(sample)
    assert encoded == ["a", "b"]
    assert FieldCodec.decode(_TaggedItems, encoded) == sample


def test_nested_pydantic_external_json_shape_isolates_schema_definitions() -> None:
    from pydantic import BaseModel

    from python_introspect.nominal.field_codec import (
        DeclaredRecord,
        ExternalJsonShape,
        SchemaDefinitions,
    )

    @dataclass(frozen=True)
    class _SharedLeaf(DeclaredRecord):
        alpha: str
        beta: int
        gamma: str
        delta: bool

    @dataclass(frozen=True)
    class _NominalPayload(DeclaredRecord, ExternalJsonShape):
        first: _SharedLeaf
        second: _SharedLeaf
        third: _SharedLeaf
        fourth: _SharedLeaf

    class _PydanticEnvelope(BaseModel):
        payload: _NominalPayload

    outer_schema = SchemaDefinitions.build(lambda: _PydanticEnvelope.model_json_schema())
    assert "properties" in outer_schema
    defs = outer_schema.get("$defs")
    assert isinstance(defs, dict) and len(defs) >= 1
