from dataclasses import dataclass, field
import math
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
from typing import Annotated, ClassVar, Generic, TypeVar

import pytest
from metaclass_registry.declared_family import DeclaredFamily

from python_introspect.nominal import (
    Absorbs,
    AbsolutePathText,
    AcceptsNull,
    Accumulates,
    BoundedText,
    CapturedJson,
    CapturedJsonArray,
    CapturedJsonObject,
    DeclaredError,
    ErrorRecord,
    ExternalJsonShape,
    FieldCodec,
    FrozenRecordMember,
    Id128,
    IdentifierText,
    JsonShapeFamily,
    JsonShapeMember,
    JsonValue,
    MalformedRecord,
    GitCommitText,
    TimestampText,
    NominalSpelling,
    NominalText,
    NullMember,
    NullWireValue,
    PathText,
    PresentMember,
    RecordMember,
    RecordProblems,
    RecordWireValue,
    RecordedTimestamp,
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
    SubclassUnion,
    TaggedRecordMember,
    TaggedUnion,
    TextDigest,
    UnitFuture,
    UnitTask,
    ViewExclusion,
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
        return FieldCodec.value_decoder(type(None)) if hasattr(FieldCodec, "value_decoder") else None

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

    assert issubclass(InternalBase, Sealed)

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
