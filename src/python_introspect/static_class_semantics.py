"""Static CPython class-construction, C3 MRO, and quotient-soundness semantics.

Provides representation-agnostic static extraction of explicit ``class`` blocks,
module import/re-export bindings (including package ``__init__.py`` ``TYPE_CHECKING``
lazy re-exports), and dynamic class factories (``declare_record``, ``declare_records``,
``declare_member``, ``declare_members``, ``declare_dataclass_member``,
``@register_member``, ``@register_record``, ``make_dataclass``, ``type``,
``new_class``) together with an exact CPython class-creation oracle covering C3
linearization, horizontal MRO lookup conflicts, ``ABCMeta`` ``__abstractmethods__``
activation, ``__dictoffset__`` / ``__slots__`` / ``@cached_property`` layout,
``DeclaredFamily`` / ``AutoRegisterMeta`` / ``__init_subclass__`` registration
contracts, and quotient MRO winner preservation.
"""

from __future__ import annotations

import ast
from abc import ABC, ABCMeta
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import ClassVar

from metaclass_registry import AutoRegisterMeta, MroDispatch, handles
from metaclass_registry.declared_family import DeclaredFamily, FamilyMember, FamilyMeta

from python_introspect.exceptions import IntrospectionError
from python_introspect.nominal import DeclaredChoice, ServesDeclaration, TitledChoice
from python_introspect.nominal.text_digest import TextDigest

_SHARED_FAMILY_META_NAMES: frozenset[str] = frozenset(
    {
        *(
            cls.__name__
            for cls in (
                AutoRegisterMeta,
                DeclaredFamily,
                FamilyMember,
                FamilyMeta,
                ServesDeclaration,
            )
        ),
        "RegisteredFamily",
    }
)

_ABC_META_SHORT_NAMES: frozenset[str] = _SHARED_FAMILY_META_NAMES | frozenset(
    {
        ABC.__name__,
        ABCMeta.__name__,
        "AbstractHooksMeta",
    }
)

_REGISTRATION_SHORT_NAMES: frozenset[str] = _SHARED_FAMILY_META_NAMES | frozenset(
    {
        *(cls.__name__ for cls in (DeclaredChoice, MroDispatch, TitledChoice)),
        "RegisteredEnumMeta",
    }
)

_DYNAMIC_RECORD_CALLEES: frozenset[str] = frozenset({"declare_record", "make_dataclass"})
_DYNAMIC_BATCH_RECORD_CALLEES: frozenset[str] = frozenset({"declare_records"})
_DYNAMIC_MEMBER_CALLEES: frozenset[str] = frozenset(
    {"declare_member", "declare_dataclass_member", "type", "new_class"}
)
_DYNAMIC_BATCH_MEMBER_CALLEES: frozenset[str] = frozenset(
    {"declare_members", "declare_dataclass_members"}
)
_DYNAMIC_MARKER_CALLEES: frozenset[str] = frozenset(
    {"declare_markers", "declare_empty_members"}
)
_DECORATOR_MEMBER_CALLEES: frozenset[str] = frozenset(
    {"register_member", "register_dataclass_member", "register_record"}
)
_UNDERSCORE_DATACLASS_BOOL_KEYS: Mapping[str, str] = {
    "_frozen": "frozen",
    "_slots": "slots",
    "_kw_only": "kw_only",
    "_order": "order",
    "_eq": "eq",
    "_init": "init",
}
_DESCRIPTOR_WRAPPER_CALLEES: frozenset[str] = frozenset(
    {"classmethod", "staticmethod", "property", "cached_property", "abstractmethod"}
)
_KIND_TO_DECORATORS: Mapping[str, tuple[str, ...]] = {
    "classmethod": ("classmethod",),
    "staticmethod": ("staticmethod",),
    "property": ("property",),
    "cached_property": ("cached_property",),
    "abstractmethod": ("abstractmethod",),
    "abstractclassmethod": ("classmethod", "abstractmethod"),
    "abstractproperty": ("property", "abstractmethod"),
}
_TYPE_GUARD_SHORT_NAMES: frozenset[str] = frozenset({"TypeGuard", "TypeIs"})
_PRIMITIVE_SLOTTED_BUILTINS: frozenset[str] = frozenset(
    {"bool", "bytes", "float", "int", "str", "tuple"}
)
_DATACLASS_BOOL_DEFAULTS: Mapping[str, bool] = {
    "frozen": False,
    "slots": False,
    "kw_only": False,
    "order": False,
    "eq": True,
    "init": True,
}


def _short_symbol(symbol: str) -> str:
    return symbol.split("[", 1)[0].strip().rsplit(".", 1)[-1]


class InconsistentC3MroError(IntrospectionError):
    """Raised when a class hierarchy has no consistent CPython C3 linearization."""


class DeclarationForm(DeclaredFamily, affix="Form"):
    """How a nominal class was syntactically declared in Python source."""

    is_dynamic: bool = False


class ExplicitClassForm(DeclarationForm):
    """Standard ``class Name(...):`` statement."""

    is_dynamic = False


class DynamicRecordForm(DeclarationForm):
    """Dynamic record factory (``declare_record``, ``declare_records``, ``make_dataclass``)."""

    is_dynamic = True


class DynamicMemberForm(DeclarationForm):
    """Dynamic member or metaclass call (``declare_member*``, ``@register_member*``, ``type``)."""

    is_dynamic = True


class DataclassPolicy(DeclaredFamily, affix="Policy"):
    """Nominal presence or absence of ``@dataclass`` semantics on a class declaration."""

    is_dataclass: bool = False
    frozen: bool = False
    slots: bool = False
    kw_only: bool = False
    order: bool = False
    eq: bool = True
    init: bool = True

    def emit_decorator(self, existing_decorators: Sequence[str], out: list[str]) -> None:
        """Append ``@dataclass(...)`` line to ``out`` when active and not already present."""
        del existing_decorators, out


@dataclass(frozen=True, slots=True)
class NonDataclassPolicy(DataclassPolicy):
    """Class declaration without ``@dataclass`` generation."""


@dataclass(frozen=True, slots=True)
class DataclassOptions(DataclassPolicy):
    """Active ``@dataclass(...)`` option flags."""

    frozen: bool = False
    slots: bool = False
    kw_only: bool = False
    order: bool = False
    eq: bool = True
    init: bool = True
    is_dataclass: bool = field(default=True, init=False)

    def emit_decorator(self, existing_decorators: Sequence[str], out: list[str]) -> None:
        if any(_short_symbol(dec.split("(", 1)[0]) == "dataclass" for dec in existing_decorators):
            return
        opts: list[str] = []
        if self.frozen:
            opts.append("frozen=True")
        if self.slots:
            opts.append("slots=True")
        if self.kw_only:
            opts.append("kw_only=True")
        if self.order:
            opts.append("order=True")
        if not self.eq:
            opts.append("eq=False")
        if not self.init:
            opts.append("init=False")
        out.append(f"@dataclass({', '.join(opts)})" if opts else "@dataclass")


NON_DATACLASS_POLICY = NonDataclassPolicy()


class SlotsLayout(DeclaredFamily, affix="SlotsLayout"):
    """Nominal ``__slots__`` declaration state on a single class body."""

    is_slotted: bool = False
    slot_names: tuple[str, ...] = ()

    def own_provides_dict(self, dataclass_slots: bool) -> bool:
        """Whether this class itself provides ``__dict__`` storage."""
        return not dataclass_slots

    def emit_slots_line(self, dataclass_slots: bool, out: list[str]) -> None:
        """Append explicit ``__slots__ = (...)`` line to ``out`` when applicable."""
        del dataclass_slots, out


@dataclass(frozen=True, slots=True)
class UnslottedLayout(SlotsLayout):
    """Class body without an explicit ``__slots__`` assignment."""


@dataclass(frozen=True, slots=True)
class DeclaredSlotsLayout(SlotsLayout):
    """Class body declaring ``__slots__ = (...)``."""

    slot_names: tuple[str, ...] = ()
    is_slotted: bool = field(default=True, init=False)

    def own_provides_dict(self, dataclass_slots: bool) -> bool:
        del dataclass_slots
        return "__dict__" in self.slot_names

    def emit_slots_line(self, dataclass_slots: bool, out: list[str]) -> None:
        if dataclass_slots:
            return
        slots_lit = ", ".join(repr(s) for s in self.slot_names)
        if len(self.slot_names) == 1:
            slots_lit += ","
        out.append(f"    __slots__ = ({slots_lit})")


UNSLOTTED_LAYOUT = UnslottedLayout()


@dataclass(frozen=True, slots=True)
class StaticMemberDeclaration(DeclaredFamily, affix="Member"):
    """One member declared directly inside a static class namespace."""

    name: str
    lineno: int
    body_digest: str

    def is_abstract_item(self) -> bool:
        """Whether CPython treats this namespace entry as ``__isabstractmethod__``."""
        return False

    def uses_instance_dict(self) -> bool:
        """Whether this member requires instance ``__dict__`` storage."""
        return False

    def update_positional_dataclass_fields(
        self,
        fields_out: dict[str, tuple[bool, str]],
        owner_sym: str,
    ) -> None:
        """Update inherited positional dataclass field table along MRO."""
        del fields_out, owner_sym

    def emit_registration_reasons(self, owner_qualname: str, out: list[str]) -> None:
        """Append registration contract reasons contributed by this member."""
        del owner_qualname, out

    def emit_lines(self, out: list[str]) -> None:
        """Append canonical 4-space-indented class-body source lines to ``out``."""
        del out


@dataclass(frozen=True, slots=True)
class FieldMember(StaticMemberDeclaration):
    """Annotated class or dataclass field (``name: T [= default]``)."""

    annotation: str = "object"
    has_default: bool = False
    default_expr: str = ""
    is_kw_only: bool = False
    is_classvar: bool = False
    is_initvar: bool = False
    is_init: bool = True

    @classmethod
    def from_parsed(
        cls,
        *,
        name: str,
        lineno: int,
        annotation: str = "object",
        has_default: bool = False,
        default_expr: str = "",
        is_kw_only: bool = False,
        is_init: bool = True,
        digest_source: str = "",
    ) -> FieldMember:
        short_head = _short_symbol(annotation)
        raw_digest = digest_source or (
            f"{name}:{annotation}={default_expr}" if default_expr else f"{name}:{annotation}"
        )
        return cls(
            name=name,
            lineno=lineno,
            body_digest=TextDigest.hex_of(raw_digest),
            annotation=annotation,
            has_default=has_default,
            default_expr=default_expr,
            is_kw_only=is_kw_only,
            is_classvar=short_head == "ClassVar",
            is_initvar=short_head == "InitVar",
            is_init=is_init,
        )

    def _is_non_positional(self) -> bool:
        if not self.is_init:
            return True
        return self.is_classvar or self.is_kw_only

    def update_positional_dataclass_fields(
        self,
        fields_out: dict[str, tuple[bool, str]],
        owner_sym: str,
    ) -> None:
        if self._is_non_positional():
            fields_out.pop(self.name, None)
            return
        fields_out[self.name] = (self.has_default, owner_sym)

    def emit_lines(self, out: list[str]) -> None:
        if self.default_expr:
            out.append(f"    {self.name}: {self.annotation} = {self.default_expr}")
        elif self.has_default:
            out.append(f"    {self.name}: {self.annotation} = None")
        else:
            out.append(f"    {self.name}: {self.annotation}")


@dataclass(frozen=True, slots=True)
class AttributeMember(StaticMemberDeclaration):
    """Unannotated class-body attribute binding (``name = expr``)."""

    value_expr: str = "None"

    def emit_lines(self, out: list[str]) -> None:
        out.append(f"    {self.name} = {self.value_expr}")


@dataclass(frozen=True, slots=True)
class MethodMember(StaticMemberDeclaration):
    """Method or descriptor declared in a class body."""

    signature_text: str = ""
    return_annotation: str = ""
    decorators: tuple[str, ...] = ()
    is_abstract: bool = False
    is_classmethod: bool = False
    is_staticmethod: bool = False
    is_property: bool = False
    is_cached_property: bool = False
    is_async: bool = False
    is_type_guard: bool = False
    handled_types: tuple[str, ...] = ()
    accesses_instance_dict: bool = False
    has_init_subclass_effect: bool = False
    source_text: str = ""

    @classmethod
    def from_parsed(
        cls,
        *,
        name: str,
        lineno: int,
        signature_text: str,
        source_text: str,
        decorators: tuple[str, ...],
        decorator_short_names: set[str],
        accesses_instance_dict: bool,
        return_annotation: str = "",
        is_async: bool = False,
        handled_types: tuple[str, ...] = (),
        has_init_subclass_effect: bool = False,
    ) -> MethodMember:
        return cls(
            name=name,
            lineno=lineno,
            body_digest=TextDigest.hex_of(source_text),
            signature_text=signature_text,
            return_annotation=return_annotation,
            decorators=decorators,
            is_abstract="abstractmethod" in decorator_short_names,
            is_classmethod="classmethod" in decorator_short_names or name == "__init_subclass__",
            is_staticmethod="staticmethod" in decorator_short_names,
            is_property="property" in decorator_short_names,
            is_cached_property="cached_property" in decorator_short_names,
            is_async=is_async,
            is_type_guard=bool(return_annotation)
            and _short_symbol(return_annotation) in _TYPE_GUARD_SHORT_NAMES,
            handled_types=handled_types,
            accesses_instance_dict=accesses_instance_dict,
            has_init_subclass_effect=has_init_subclass_effect,
            source_text=source_text,
        )

    def is_abstract_item(self) -> bool:
        return self.is_abstract

    def uses_instance_dict(self) -> bool:
        return self.is_cached_property or self.accesses_instance_dict

    def emit_registration_reasons(self, owner_qualname: str, out: list[str]) -> None:
        if self.has_init_subclass_effect:
            out.append(f"__init_subclass__({owner_qualname})")
        if self.handled_types:
            out.append(f"@handles({owner_qualname}.{self.name})")

    def emit_lines(self, out: list[str]) -> None:
        for line in self.source_text.splitlines():
            out.append(f"    {line}" if line else "")


@dataclass(frozen=True, slots=True)
class LookupConflict:
    """Horizontal C3 lookup conflict where ``winning_provider`` shadows an incomparable peer."""

    member_name: str
    winning_provider: str
    shadowed_provider: str


@dataclass(frozen=True, slots=True)
class StaticClassDeclaration:
    """Representation-agnostic static description of one nominal Python class."""

    qualname: str
    simple_name: str
    module_name: str
    form: type[DeclarationForm]
    lineno: int
    end_lineno: int
    col_offset: int = 0
    base_exprs: tuple[str, ...] = ()
    explicit_metaclass: str = ""
    class_keywords: tuple[tuple[str, str], ...] = ()
    decorators: tuple[str, ...] = ()
    dataclass_policy: DataclassPolicy = NON_DATACLASS_POLICY
    slots_layout: SlotsLayout = UNSLOTTED_LAYOUT
    members: tuple[StaticMemberDeclaration, ...] = ()
    docstring: str = ""

    @classmethod
    def dynamic(
        cls,
        *,
        module_name: str,
        simple_name: str,
        form: type[DeclarationForm],
        lineno: int,
        end_lineno: int,
        col_offset: int,
        base_exprs: tuple[str, ...] = (),
        class_keywords: tuple[tuple[str, str], ...] = (),
        dataclass_policy: DataclassPolicy = NON_DATACLASS_POLICY,
        members: tuple[StaticMemberDeclaration, ...] = (),
        docstring: str = "",
    ) -> StaticClassDeclaration:
        """Construct a dynamic factory class declaration with consistent slot layout."""
        layout: SlotsLayout = (
            DeclaredSlotsLayout(()) if dataclass_policy.slots else UNSLOTTED_LAYOUT
        )
        return cls(
            qualname=f"{module_name}.{simple_name}",
            simple_name=simple_name,
            module_name=module_name,
            form=form,
            lineno=lineno,
            end_lineno=end_lineno,
            col_offset=col_offset,
            base_exprs=base_exprs,
            class_keywords=class_keywords,
            dataclass_policy=dataclass_policy,
            slots_layout=layout,
            members=members,
            docstring=docstring,
        )

    def member_map(self) -> dict[str, StaticMemberDeclaration]:
        """Return own declared members keyed by attribute name (last declaration wins)."""
        return {member.name: member for member in self.members}

    def own_provides_dict_slot(self) -> bool:
        """Whether this class body itself provides instance ``__dict__`` storage."""
        return self.slots_layout.own_provides_dict(self.dataclass_policy.slots)

    def render_explicit_class(self) -> str:
        """Materialize this declaration into canonical explicit Python ``class`` syntax."""
        lines: list[str] = []
        self.dataclass_policy.emit_decorator(self.decorators, lines)
        for dec in self.decorators:
            lines.append(f"@{dec}")
        header_parts = list(self.base_exprs)
        if self.explicit_metaclass:
            header_parts.append(f"metaclass={self.explicit_metaclass}")
        for kw_name, kw_val in self.class_keywords:
            header_parts.append(f"{kw_name}={kw_val}")
        header_args = f"({', '.join(header_parts)})" if header_parts else ""
        lines.append(f"class {self.simple_name}{header_args}:")
        body_lines: list[str] = []
        if self.docstring:
            body_lines.append(f"    {self.docstring!r}")
        self.slots_layout.emit_slots_line(self.dataclass_policy.slots, body_lines)
        for member in self.members:
            member.emit_lines(body_lines)
        if not body_lines:
            body_lines.append("    pass")
        lines.extend(body_lines)
        return "\n".join(lines)


@dataclass(frozen=True, slots=True)
class StaticResolvedClass:
    """Resolved MRO, conflicts, abstractness, slot layout, and registration facts."""

    declaration: StaticClassDeclaration
    resolved_bases: tuple[str, ...]
    mro: tuple[str, ...] = field()
    uses_abc_meta: bool = False
    effective_abstract_methods: frozenset[str] = frozenset()
    provides_instance_dict: bool = True
    requires_instance_dict: bool = False
    has_registration_contract: bool = False
    registration_reasons: tuple[str, ...] = ()
    member_winners: tuple[tuple[str, str], ...] = ()
    lookup_conflicts: tuple[LookupConflict, ...] = ()
    dataclass_field_order_error: str = ""

    def winner_map(self) -> dict[str, str]:
        """Return ``{member_name: winning_class_qualname}`` along ``self.mro``."""
        return dict(self.member_winners)


class _SingleStringDispatch(MroDispatch):
    """Shared single-string MRO accumulator base."""

    def of(self, node: object) -> str:
        out: list[str] = []
        self.dispatch_sync(node, out)
        return out[0] if out else ""


class _AstNameIdMixin(MroDispatch):
    """Shared ``ast.Name`` identifier extractor mixin."""

    @handles(ast.Name)
    def _name(self, node: ast.Name, out: list[str]) -> object:
        out.append(node.id)
        return MroDispatch.DISCARD


class _AstUnparser(_SingleStringDispatch):
    """Unparse optional AST nodes at the CPython ``ast`` boundary without ``None`` branches."""

    @handles(ast.AST)
    def _ast(self, node: ast.AST, out: list[str]) -> object:
        out.append(ast.unparse(node))
        return MroDispatch.DISCARD


class _CalleeNameExtractor(_SingleStringDispatch, _AstNameIdMixin):
    """Extract the short callee identifier from an ``ast.expr``."""

    @handles(ast.Attribute)
    def _attr(self, node: ast.Attribute, out: list[str]) -> object:
        out.append(node.attr)
        return MroDispatch.DISCARD

    @handles(ast.Call)
    def _call(self, node: ast.Call, out: list[str]) -> object:
        out.append(self.of(node.func))
        return MroDispatch.DISCARD


class _StringScalarExtractor(MroDispatch):
    """Extract ``str`` scalar constants via MRO dispatch."""

    @handles(str)
    def _str(self, value: str, out: list[str]) -> object:
        out.append(value)
        return MroDispatch.DISCARD


class _BoolScalarExtractor(MroDispatch):
    """Extract ``bool`` scalar constants via MRO dispatch."""

    @handles(bool)
    def _bool(self, value: bool, out: list[bool]) -> object:
        out.append(value)
        return MroDispatch.DISCARD


_STR_SCALAR = _StringScalarExtractor()
_BOOL_SCALAR = _BoolScalarExtractor()


class _StringConstantDecoder(_SingleStringDispatch):
    """Extract ``str`` literal values from optional ``ast.expr`` nodes."""

    @handles(ast.Constant)
    def _const(self, node: ast.Constant, out: list[str]) -> object:
        _STR_SCALAR.dispatch_sync(node.value, out)
        return MroDispatch.DISCARD


class _BoolConstantDecoder(MroDispatch):
    """Extract ``bool`` literal values from optional ``ast.expr`` nodes."""

    def of(self, expr: object, default: bool) -> bool:
        out: list[bool] = []
        self.dispatch_sync(expr, out)
        return out[0] if out else default

    @handles(ast.Constant)
    def _const(self, node: ast.Constant, out: list[bool]) -> object:
        _BOOL_SCALAR.dispatch_sync(node.value, out)
        return MroDispatch.DISCARD


class _SequenceElementsExtractor(MroDispatch):
    """Extract elements from tuple/list/set AST literals."""

    def of(self, expr: object) -> tuple[ast.expr, ...]:
        out: list[ast.expr] = []
        self.dispatch_sync(expr, out)
        return tuple(out)

    @handles(ast.Tuple, ast.List, ast.Set)
    def _seq(self, node: ast.Tuple | ast.List | ast.Set, out: list[ast.expr]) -> object:
        out.extend(node.elts)
        return MroDispatch.DISCARD


class _AssignTargetsExtractor(_AstNameIdMixin):
    """Extract bound variable identifiers from assignment target expressions."""

    def targets_of(self, expr: object) -> tuple[str, ...]:
        out: list[str] = []
        self.dispatch_sync(expr, out)
        return tuple(out)

    @handles(ast.Tuple, ast.List)
    def _seq(self, node: ast.Tuple | ast.List, out: list[str]) -> object:
        for elt in node.elts:
            out.extend(self.targets_of(elt))
        return MroDispatch.DISCARD


class _DictEntriesExtractor(MroDispatch):
    """Extract ``(string_key, value_expr)`` pairs from an ``ast.Dict`` literal."""

    def of(self, expr: object) -> tuple[tuple[str, ast.expr], ...]:
        out: list[tuple[str, ast.expr]] = []
        self.dispatch_sync(expr, out)
        return tuple(out)

    @handles(ast.Dict)
    def _dict(self, node: ast.Dict, out: list[tuple[str, ast.expr]]) -> object:
        for key_node, val_node in zip(node.keys, node.values):
            key_str = _STR_CONST.of(key_node)
            if key_str:
                out.append((key_str, val_node))
        return MroDispatch.DISCARD


_UNPARSE = _AstUnparser()
_CALLEE = _CalleeNameExtractor()
_STR_CONST = _StringConstantDecoder()
_BOOL_CONST = _BoolConstantDecoder()
_SEQ = _SequenceElementsExtractor()
_TARGETS = _AssignTargetsExtractor()
_DICT_ENTRIES = _DictEntriesExtractor()


def _is_vars_receiver_call(node: ast.Call, receiver_name: str) -> bool:
    if _CALLEE.of(node.func) != "vars":
        return False
    return len(node.args) == 1 and ast.unparse(node.args[0]) == receiver_name


class _BodyInspector(MroDispatch):
    """Inspect method AST subtrees for ``self.__dict__`` or ``vars(self)`` reads/writes."""

    def accesses_node_instance_dict(self, root: ast.AST, receiver_name: str) -> bool:
        found: list[bool] = []
        for child in ast.walk(root):
            self.dispatch_sync(child, receiver_name, found)
            if found:
                return True
        return False

    def accesses_instance_dict(self, statements: Sequence[ast.stmt], receiver_name: str) -> bool:
        return any(self.accesses_node_instance_dict(stmt, receiver_name) for stmt in statements)

    @handles(ast.Attribute)
    def _attr(self, node: ast.Attribute, receiver_name: str, found: list[bool]) -> object:
        if node.attr == "__dict__" and ast.unparse(node.value) == receiver_name:
            found.append(True)
        return MroDispatch.DISCARD

    @handles(ast.Call)
    def _call(self, node: ast.Call, receiver_name: str, found: list[bool]) -> object:
        if _is_vars_receiver_call(node, receiver_name):
            found.append(True)
        return MroDispatch.DISCARD


_BODY_INSPECTOR = _BodyInspector()


def _decode_bases_expr(expr: ast.expr) -> tuple[str, ...]:
    seq = _SEQ.of(expr)
    if seq:
        return tuple(ast.unparse(e) for e in seq)
    unparsed = ast.unparse(expr)
    if unparsed in ("()", "[]", "None"):
        return ()
    return (unparsed,)


_DEFAULT_FIELD_KEYS: frozenset[str] = frozenset({"default", "default_factory"})


class _FieldCallDecoder(MroDispatch):
    """Extract ``(has_default, is_kw_only, is_init)`` from optional ``field(...)`` expressions."""

    def decode(self, expr: object, default_kw_only: bool) -> tuple[bool, bool, bool]:
        out: list[tuple[bool, bool, bool]] = []
        self.dispatch_sync(expr, default_kw_only, out)
        return out[0] if out else (False, default_kw_only, True)

    @handles(ast.Call)
    def _call(
        self,
        call: ast.Call,
        default_kw_only: bool,
        out: list[tuple[bool, bool, bool]],
    ) -> object:
        if _CALLEE.of(call.func) != "field":
            out.append((True, default_kw_only, True))
            return MroDispatch.DISCARD
        kw_map = {kw.arg: kw.value for kw in call.keywords if kw.arg}
        has_def = bool(call.args or (_DEFAULT_FIELD_KEYS & kw_map.keys()))
        kw_o = _BOOL_CONST.of(kw_map["kw_only"], default_kw_only) if "kw_only" in kw_map else default_kw_only
        is_in = _BOOL_CONST.of(kw_map["init"], True) if "init" in kw_map else True
        out.append((has_def, kw_o, is_in))
        return MroDispatch.DISCARD

    @handles(ast.expr)
    def _expr(
        self,
        expr: ast.expr,
        default_kw_only: bool,
        out: list[tuple[bool, bool, bool]],
    ) -> object:
        del expr
        out.append((True, default_kw_only, True))
        return MroDispatch.DISCARD


_FIELD_CALL_DECODER = _FieldCallDecoder()


class _IsDictNode(MroDispatch):
    """Nominal predicate testing whether an AST expression is an ``ast.Dict``."""

    def of(self, expr: object) -> bool:
        out: list[bool] = []
        self.dispatch_sync(expr, out)
        return bool(out)

    @handles(ast.Dict)
    def _dict(self, node: ast.Dict, out: list[bool]) -> object:
        del node
        out.append(True)
        return MroDispatch.DISCARD


_IS_DICT_NODE = _IsDictNode()


class _DynamicMethodValueDecoder(MroDispatch):
    """Decode ``lambda`` and descriptor-wrapped ``lambda`` values into ``MethodMember``."""

    def decode(self, name: str, expr: ast.expr, *, lineno: int) -> list[MethodMember]:
        wrappers: list[str] = []
        lambdas: list[ast.Lambda] = []
        self.dispatch_sync(expr, wrappers, lambdas)
        if not lambdas:
            return []
        lam = lambdas[0]
        dec_tuple = tuple(wrappers)
        dec_set = set(dec_tuple)
        is_static = "staticmethod" in dec_set
        args_text = ast.unparse(lam.args)
        sig_line = f"def {name}({args_text})"
        body_expr = ast.unparse(lam.body)
        dec_lines = [f"@{d}" for d in dec_tuple]
        source_text = "\n".join([*dec_lines, f"{sig_line}:", f"    return {body_expr}"])
        receiver = lam.args.args[0].arg if lam.args.args else "self"
        accesses_dict = (not is_static) and _BODY_INSPECTOR.accesses_node_instance_dict(
            lam.body, receiver
        )
        return [
            MethodMember.from_parsed(
                name=name,
                lineno=lineno,
                signature_text=sig_line,
                source_text=source_text,
                decorators=dec_tuple,
                decorator_short_names=dec_set,
                accesses_instance_dict=accesses_dict,
            )
        ]

    @handles(ast.Lambda)
    def _on_lambda(
        self,
        node: ast.Lambda,
        wrappers: list[str],
        lambdas: list[ast.Lambda],
    ) -> object:
        del wrappers
        lambdas.append(node)
        return MroDispatch.DISCARD

    @handles(ast.Call)
    def _on_call(
        self,
        node: ast.Call,
        wrappers: list[str],
        lambdas: list[ast.Lambda],
    ) -> object:
        callee = _CALLEE.of(node.func)
        if callee in _DESCRIPTOR_WRAPPER_CALLEES and len(node.args) == 1:
            wrappers.append(callee)
            self.dispatch_sync(node.args[0], wrappers, lambdas)
        return MroDispatch.DISCARD


_DYNAMIC_METHOD_DECODER = _DynamicMethodValueDecoder()


def _decode_field_specs_expr(
    spec_expr: ast.expr,
    *,
    lineno: int,
    kw_only: bool,
) -> tuple[FieldMember, ...]:
    fields_out: list[FieldMember] = []
    for item in _SEQ.of(spec_expr):
        parts = _SEQ.of(item)
        if not parts:
            s_name = _STR_CONST.of(item)
            if s_name:
                fields_out.append(
                    FieldMember.from_parsed(name=s_name, lineno=lineno, is_kw_only=kw_only)
                )
            continue
        f_name = _STR_CONST.of(parts[0])
        if not f_name:
            continue
        ann = (_STR_CONST.of(parts[1]) or ast.unparse(parts[1])) if len(parts) >= 2 else "object"
        has_third = len(parts) >= 3
        def_expr = ast.unparse(parts[2]) if has_third else ""
        if has_third:
            has_def, field_kw_only, field_is_init = _FIELD_CALL_DECODER.decode(parts[2], kw_only)
        else:
            has_def, field_kw_only, field_is_init = (False, kw_only, True)
        fields_out.append(
            FieldMember.from_parsed(
                name=f_name,
                lineno=lineno,
                annotation=ann,
                has_default=has_def,
                default_expr=def_expr,
                is_kw_only=field_kw_only,
                is_init=field_is_init,
            )
        )
    return tuple(fields_out)


@dataclass(slots=True)
class _SpecParseState:
    """Mutable accumulator shared across factory keyword lists and batch spec dicts."""

    lineno: int
    bool_flags: dict[str, bool]
    bases: tuple[str, ...] = ()
    has_explicit_bases: bool = False
    class_keywords: tuple[tuple[str, str], ...] = ()
    docstring: str = ""
    method_kind: str = ""
    method_wrap: str = ""
    annotations: dict[str, str] = field(default_factory=dict)
    raw_field_exprs: list[ast.expr] = field(default_factory=list)
    attributes: list[AttributeMember] = field(default_factory=list)
    methods: list[MethodMember] = field(default_factory=list)

    def record_member_value(self, key: str, val: ast.expr) -> None:
        decoded_methods = _DYNAMIC_METHOD_DECODER.decode(key, val, lineno=self.lineno)
        if decoded_methods:
            self.methods.extend(decoded_methods)
            return
        unparsed = ast.unparse(val)
        self.attributes.append(
            AttributeMember(
                name=key,
                lineno=self.lineno,
                body_digest=TextDigest.hex_of(f"{key}={unparsed}"),
                value_expr=unparsed,
            )
        )


class _SpecKeyRule(DeclaredFamily, affix="KeyRule"):
    """Nominal handler for one special factory keyword or batch-dict entry key."""

    handled_keys: ClassVar[frozenset[str]] = frozenset()
    _BY_KEY: ClassVar[dict[str, _SpecKeyRule]] = {}

    def __init_subclass__(cls) -> None:
        super().__init_subclass__()
        if cls.handled_keys:
            inst = cls()
            for key in cls.handled_keys:
                _SpecKeyRule._BY_KEY[key] = inst

    def apply(self, state: _SpecParseState, key: str, value: ast.expr) -> None:
        """Apply ``(key, value)`` onto ``state``."""
        del state, key, value


class _BasesKeyRule(_SpecKeyRule):
    handled_keys = frozenset({"_bases", "bases"})

    def apply(self, state: _SpecParseState, key: str, value: ast.expr) -> None:
        del key
        if ast.unparse(value) == "None":
            return
        state.has_explicit_bases = True
        state.bases = _decode_bases_expr(value)


class _ClassKwKeyRule(_SpecKeyRule):
    handled_keys = frozenset({"_class_kw"})

    def apply(self, state: _SpecParseState, key: str, value: ast.expr) -> None:
        del key
        state.class_keywords = tuple((ck, ast.unparse(cv)) for ck, cv in _DICT_ENTRIES.of(value))


class _FieldsKeyRule(_SpecKeyRule):
    handled_keys = frozenset({"fields"})

    def apply(self, state: _SpecParseState, key: str, value: ast.expr) -> None:
        del key
        state.raw_field_exprs.append(value)


class _DocKeyRule(_SpecKeyRule):
    handled_keys = frozenset({"_doc"})

    def apply(self, state: _SpecParseState, key: str, value: ast.expr) -> None:
        del key
        doc = _STR_CONST.of(value)
        if doc:
            state.docstring = doc


class _KindKeyRule(_SpecKeyRule):
    handled_keys = frozenset({"_kind"})

    def apply(self, state: _SpecParseState, key: str, value: ast.expr) -> None:
        del key
        state.method_kind = _STR_CONST.of(value)


class _WrapKeyRule(_SpecKeyRule):
    handled_keys = frozenset({"_wrap"})

    def apply(self, state: _SpecParseState, key: str, value: ast.expr) -> None:
        del key
        unparsed = ast.unparse(value)
        if unparsed != "None":
            state.method_wrap = unparsed


class _AnnKeyRule(_SpecKeyRule):
    handled_keys = frozenset({"_ann"})

    def apply(self, state: _SpecParseState, key: str, value: ast.expr) -> None:
        del key
        for ann_key, ann_val in _DICT_ENTRIES.of(value):
            state.annotations[ann_key] = _STR_CONST.of(ann_val) or ast.unparse(ann_val)


class _NamespaceKeyRule(_SpecKeyRule):
    handled_keys = frozenset({"namespace"})

    def apply(self, state: _SpecParseState, key: str, value: ast.expr) -> None:
        del key
        for ns_key, ns_val in _DICT_ENTRIES.of(value):
            if ns_key != "__slots__":
                state.record_member_value(ns_key, ns_val)


@dataclass(frozen=True, slots=True)
class _DecodedSpecEntries:
    """Unified decoded specification for factory keywords or batch dict entries."""

    frozen: bool
    slots: bool
    kw_only: bool
    order: bool
    eq: bool
    init: bool
    bases: tuple[str, ...]
    has_explicit_bases: bool
    class_keywords: tuple[tuple[str, str], ...]
    docstring: str
    method_kind: str
    method_wrap: str
    keyword_fields: tuple[FieldMember, ...]
    attributes: tuple[AttributeMember, ...]
    methods: tuple[MethodMember, ...]

    @classmethod
    def from_pairs(
        cls,
        pairs: Sequence[tuple[str, ast.expr]],
        *,
        lineno: int,
        default_frozen: bool = False,
        default_kw_only: bool = False,
        shared_bases: tuple[str, ...] = (),
        accept_bool_flags: bool = True,
    ) -> _DecodedSpecEntries:
        flags = dict(_DATACLASS_BOOL_DEFAULTS)
        flags["frozen"] = default_frozen
        flags["kw_only"] = default_kw_only
        state = _SpecParseState(lineno=lineno, bool_flags=flags, bases=shared_bases)
        for key, val in pairs:
            if key in _UNDERSCORE_DATACLASS_BOOL_KEYS:
                flag_name = _UNDERSCORE_DATACLASS_BOOL_KEYS[key]
                state.bool_flags[flag_name] = _BOOL_CONST.of(val, state.bool_flags[flag_name])
            elif accept_bool_flags and key in state.bool_flags:
                state.bool_flags[key] = _BOOL_CONST.of(val, state.bool_flags[key])
            elif key in _SpecKeyRule._BY_KEY:
                _SpecKeyRule._BY_KEY[key].apply(state, key, val)
            else:
                state.record_member_value(key, val)
        kw_only_final = state.bool_flags["kw_only"]
        kw_fields_list: list[FieldMember] = []
        if state.raw_field_exprs:
            kw_fields_list.extend(
                _decode_field_specs_expr(
                    state.raw_field_exprs[-1], lineno=lineno, kw_only=kw_only_final
                )
            )
        remaining_attrs = list(state.attributes)
        if state.annotations:
            attr_by_name = {a.name: a for a in remaining_attrs}
            consumed_names: set[str] = set()
            for ann_name, ann_type in state.annotations.items():
                has_match = ann_name in attr_by_name
                val_expr = attr_by_name[ann_name].value_expr if has_match else ""
                if has_match:
                    consumed_names.add(ann_name)
                kw_fields_list.append(
                    FieldMember.from_parsed(
                        name=ann_name,
                        lineno=lineno,
                        annotation=ann_type,
                        has_default=has_match,
                        default_expr=val_expr,
                        is_kw_only=kw_only_final,
                    )
                )
            remaining_attrs = [a for a in remaining_attrs if a.name not in consumed_names]
        return cls(
            frozen=state.bool_flags["frozen"],
            slots=state.bool_flags["slots"],
            kw_only=kw_only_final,
            order=state.bool_flags["order"],
            eq=state.bool_flags["eq"],
            init=state.bool_flags["init"],
            bases=state.bases,
            has_explicit_bases=state.has_explicit_bases,
            class_keywords=state.class_keywords,
            docstring=state.docstring,
            method_kind=state.method_kind,
            method_wrap=state.method_wrap,
            keyword_fields=tuple(kw_fields_list),
            attributes=tuple(remaining_attrs),
            methods=tuple(state.methods),
        )

    @classmethod
    def from_keywords(
        cls,
        keywords: Sequence[ast.keyword],
        *,
        lineno: int,
        default_frozen: bool = False,
    ) -> _DecodedSpecEntries:
        pairs = [(kw.arg, kw.value) for kw in keywords if kw.arg]
        return cls.from_pairs(pairs, lineno=lineno, default_frozen=default_frozen)

    @classmethod
    def from_batch_entry(
        cls,
        entry_expr: ast.expr,
        *,
        shared_bases: tuple[str, ...],
        lineno: int,
        kw_only: bool,
        default_frozen: bool = True,
    ) -> _DecodedSpecEntries:
        seq_elts = _SEQ.of(entry_expr)
        if len(seq_elts) == 2 and _IS_DICT_NODE.of(seq_elts[1]):
            kw_decoded = cls.from_pairs(
                _DICT_ENTRIES.of(seq_elts[1]),
                lineno=lineno,
                default_frozen=default_frozen,
                default_kw_only=kw_only,
                shared_bases=shared_bases,
                accept_bool_flags=False,
            )
            spec_fields = _decode_field_specs_expr(
                seq_elts[0], lineno=lineno, kw_only=kw_decoded.kw_only
            )
            return cls(
                frozen=kw_decoded.frozen,
                slots=kw_decoded.slots,
                kw_only=kw_decoded.kw_only,
                order=kw_decoded.order,
                eq=kw_decoded.eq,
                init=kw_decoded.init,
                bases=kw_decoded.bases,
                has_explicit_bases=kw_decoded.has_explicit_bases,
                class_keywords=kw_decoded.class_keywords,
                docstring=kw_decoded.docstring,
                method_kind=kw_decoded.method_kind,
                method_wrap=kw_decoded.method_wrap,
                keyword_fields=(*spec_fields, *kw_decoded.keyword_fields),
                attributes=kw_decoded.attributes,
                methods=kw_decoded.methods,
            )
        pairs = _DICT_ENTRIES.of(entry_expr)
        if not pairs and not _IS_DICT_NODE.of(entry_expr):
            return cls(
                frozen=default_frozen,
                slots=False,
                kw_only=kw_only,
                order=False,
                eq=True,
                init=True,
                bases=shared_bases,
                has_explicit_bases=False,
                class_keywords=(),
                docstring="",
                method_kind="",
                method_wrap="",
                keyword_fields=_decode_field_specs_expr(
                    entry_expr, lineno=lineno, kw_only=kw_only
                ),
                attributes=(),
                methods=(),
            )
        return cls.from_pairs(
            pairs,
            lineno=lineno,
            default_frozen=default_frozen,
            default_kw_only=kw_only,
            shared_bases=shared_bases,
            accept_bool_flags=False,
        )

    def select_fields(
        self,
        positional_args: Sequence[ast.expr],
        spec_index: int,
        *,
        lineno: int,
    ) -> tuple[FieldMember, ...]:
        """Decode positional field tuple at ``spec_index`` or fall back to ``fields=`` keyword."""
        if len(positional_args) > spec_index:
            return (
                *_decode_field_specs_expr(
                    positional_args[spec_index], lineno=lineno, kw_only=self.kw_only
                ),
                *self.keyword_fields,
            )
        return self.keyword_fields

    def to_dataclass_options(self) -> DataclassOptions:
        return DataclassOptions(
            frozen=self.frozen,
            slots=self.slots,
            kw_only=self.kw_only,
            order=self.order,
            eq=self.eq,
            init=self.init,
        )


class _DataclassDecoratorDecoder(MroDispatch):
    """Decode ``@dataclass`` vs ``@dataclass(...)`` decorator list."""

    def from_decorators(self, decorators: Sequence[ast.expr]) -> DataclassPolicy:
        for dec in decorators:
            if _CALLEE.of(dec) == "dataclass":
                out: list[DataclassOptions] = []
                self.dispatch_sync(dec, out)
                return out[0] if out else DataclassOptions()
        return NON_DATACLASS_POLICY

    @handles(ast.Call)
    def _call(self, dec: ast.Call, out: list[DataclassOptions]) -> object:
        decoded = _DecodedSpecEntries.from_keywords(dec.keywords, lineno=dec.lineno)
        out.append(decoded.to_dataclass_options())
        return MroDispatch.DISCARD


class _HandlesDecoratorDecoder(MroDispatch):
    """Extract ``@handles(T1, T2)`` nominal target type expressions."""

    def extract(self, decorators: Sequence[ast.expr]) -> tuple[str, ...]:
        out: list[str] = []
        for dec in decorators:
            self.dispatch_sync(dec, out)
        return tuple(out)

    @handles(ast.Call)
    def _call(self, dec: ast.Call, out: list[str]) -> object:
        if _CALLEE.of(dec.func) == "handles":
            for arg in dec.args:
                out.append(ast.unparse(arg))
        return MroDispatch.DISCARD


_DATACLASS_DECODER = _DataclassDecoratorDecoder()
_HANDLES_DECODER = _HandlesDecoratorDecoder()


def _is_noop_init_subclass(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for idx, stmt in enumerate(fn.body):
        unparsed = ast.unparse(stmt).strip()
        if idx == 0 and unparsed.startswith(("'", '"')):
            continue
        if unparsed in ("pass", "..."):
            continue
        if unparsed.startswith(("super().__init_subclass__(", "super(")):
            continue
        return False
    return True


def _build_method_member(
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
    *,
    is_async: bool,
    override_name: str = "",
    strip_decorators: bool = False,
    method_kind: str = "",
    method_wrap: str = "",
) -> MethodMember:
    effective_name = override_name if override_name else fn.name
    active_decorators = () if strip_decorators else tuple(fn.decorator_list)
    extra_decs: list[str] = []
    if method_wrap:
        extra_decs.append(method_wrap)
    extra_decs.extend(_KIND_TO_DECORATORS.get(method_kind, ()))
    dec_strings = (*extra_decs, *(ast.unparse(d) for d in active_decorators))
    dec_short_names = {
        *(_short_symbol(d.split("(", 1)[0]) for d in extra_decs),
        *(_CALLEE.of(d) for d in active_decorators),
    }
    is_staticmethod = "staticmethod" in dec_short_names
    return_ann = _UNPARSE.of(fn.returns)
    receiver_name = fn.args.args[0].arg if fn.args.args else "self"
    accesses_dict = (not is_staticmethod) and _BODY_INSPECTOR.accesses_instance_dict(
        fn.body, receiver_name
    )
    prefix = "async def" if is_async else "def"
    ret_suffix = f" -> {return_ann}" if return_ann else ""
    sig_line = f"{prefix} {effective_name}({ast.unparse(fn.args)}){ret_suffix}"
    needs_synthesis = bool(override_name or extra_decs)
    if strip_decorators or needs_synthesis:
        dec_prefix = "\n".join(f"@{d}" for d in dec_strings)
        body_src = "\n".join(
            f"    {line}" for stmt in fn.body for line in ast.unparse(stmt).splitlines()
        )
        fn_block = f"{sig_line}:\n{body_src}" if body_src else f"{sig_line}:\n    pass"
        source_text = f"{dec_prefix}\n{fn_block}" if dec_prefix else fn_block
    else:
        source_text = ast.unparse(fn)
    return MethodMember.from_parsed(
        name=effective_name,
        lineno=fn.lineno,
        signature_text=sig_line,
        source_text=source_text,
        decorators=dec_strings,
        decorator_short_names=dec_short_names,
        accesses_instance_dict=accesses_dict,
        return_annotation=return_ann,
        is_async=is_async,
        handled_types=_HANDLES_DECODER.extract(active_decorators),
        has_init_subclass_effect=effective_name == "__init_subclass__"
        and not _is_noop_init_subclass(fn),
    )


class _SlotsExprDecoder(MroDispatch):
    """Decode optional ``__slots__`` RHS AST expressions into ``SlotsLayout``."""

    def decode(self, expr: object, out: list[SlotsLayout]) -> None:
        self.dispatch_sync(expr, out)

    @handles(ast.expr)
    def _on_expr(self, expr: ast.expr, out: list[SlotsLayout]) -> object:
        single = _STR_CONST.of(expr)
        if single:
            out.append(DeclaredSlotsLayout((single,)))
            return MroDispatch.DISCARD
        names = tuple(s for item in _SEQ.of(expr) if (s := _STR_CONST.of(item)))
        out.append(DeclaredSlotsLayout(names))
        return MroDispatch.DISCARD


_SLOTS_DECODER = _SlotsExprDecoder()


class _ClassBodyScanner(MroDispatch):
    """Extract members, ``__slots__``, and nested classes from a ``ClassDef`` body."""

    def scan(
        self,
        cls_node: ast.ClassDef,
        *,
        module_name: str,
        qual_prefix: str,
        default_kw_only: bool,
    ) -> tuple[
        tuple[StaticMemberDeclaration, ...],
        SlotsLayout,
        list[StaticClassDeclaration],
    ]:
        members: list[StaticMemberDeclaration] = []
        layouts: list[SlotsLayout] = [UNSLOTTED_LAYOUT]
        nested: list[StaticClassDeclaration] = []
        kw_only_state = [default_kw_only]
        for stmt in cls_node.body:
            self.dispatch_sync(
                stmt,
                module_name,
                qual_prefix,
                kw_only_state,
                members,
                layouts,
                nested,
            )
        return tuple(members), layouts[-1], nested

    @handles(ast.AnnAssign)
    def _on_ann_assign(
        self,
        stmt: ast.AnnAssign,
        module_name: str,
        qual_prefix: str,
        kw_only_state: list[bool],
        members: list[StaticMemberDeclaration],
        layouts: list[SlotsLayout],
        nested: list[StaticClassDeclaration],
    ) -> object:
        del module_name, qual_prefix, nested
        targets = _TARGETS.targets_of(stmt.target)
        if len(targets) != 1:
            return MroDispatch.DISCARD
        name = targets[0]
        ann_text = ast.unparse(stmt.annotation)
        if name == "__slots__":
            _SLOTS_DECODER.decode(stmt.value, layouts)
            return MroDispatch.DISCARD
        short_head = _short_symbol(ann_text)
        if short_head == "KW_ONLY":
            kw_only_state[0] = True
            return MroDispatch.DISCARD
        default_expr = _UNPARSE.of(stmt.value)
        has_default, is_field_kw_only, is_field_init = _FIELD_CALL_DECODER.decode(
            stmt.value, kw_only_state[0]
        )
        members.append(
            FieldMember.from_parsed(
                name=name,
                lineno=stmt.lineno,
                annotation=ann_text,
                has_default=has_default,
                default_expr=default_expr,
                is_kw_only=is_field_kw_only,
                is_init=is_field_init,
                digest_source=ast.unparse(stmt),
            )
        )
        return MroDispatch.DISCARD

    @handles(ast.Assign)
    def _on_assign(
        self,
        stmt: ast.Assign,
        module_name: str,
        qual_prefix: str,
        kw_only_state: list[bool],
        members: list[StaticMemberDeclaration],
        layouts: list[SlotsLayout],
        nested: list[StaticClassDeclaration],
    ) -> object:
        del module_name, qual_prefix, kw_only_state, nested
        val_expr = ast.unparse(stmt.value)
        for target in stmt.targets:
            for name in _TARGETS.targets_of(target):
                if name == "__slots__":
                    _SLOTS_DECODER.decode(stmt.value, layouts)
                else:
                    members.append(
                        AttributeMember(
                            name=name,
                            lineno=stmt.lineno,
                            body_digest=TextDigest.hex_of(f"{name}={val_expr}"),
                            value_expr=val_expr,
                        )
                    )
        return MroDispatch.DISCARD

    @handles(ast.FunctionDef)
    def _on_fn(
        self,
        stmt: ast.FunctionDef,
        module_name: str,
        qual_prefix: str,
        kw_only_state: list[bool],
        members: list[StaticMemberDeclaration],
        layouts: list[SlotsLayout],
        nested: list[StaticClassDeclaration],
    ) -> object:
        del module_name, qual_prefix, kw_only_state, layouts, nested
        members.append(_build_method_member(stmt, is_async=False))
        return MroDispatch.DISCARD

    @handles(ast.AsyncFunctionDef)
    def _on_async_fn(
        self,
        stmt: ast.AsyncFunctionDef,
        module_name: str,
        qual_prefix: str,
        kw_only_state: list[bool],
        members: list[StaticMemberDeclaration],
        layouts: list[SlotsLayout],
        nested: list[StaticClassDeclaration],
    ) -> object:
        del module_name, qual_prefix, kw_only_state, layouts, nested
        members.append(_build_method_member(stmt, is_async=True))
        return MroDispatch.DISCARD

    @handles(ast.ClassDef)
    def _on_nested_class(
        self,
        stmt: ast.ClassDef,
        module_name: str,
        qual_prefix: str,
        kw_only_state: list[bool],
        members: list[StaticMemberDeclaration],
        layouts: list[SlotsLayout],
        nested: list[StaticClassDeclaration],
    ) -> object:
        del kw_only_state, members, layouts
        nested.extend(_extract_classdef(stmt, module_name=module_name, parent_qualname=qual_prefix))
        return MroDispatch.DISCARD


_BODY_SCANNER = _ClassBodyScanner()


def _extract_classdef(
    node: ast.ClassDef,
    *,
    module_name: str,
    parent_qualname: str = "",
) -> list[StaticClassDeclaration]:
    qualname = f"{parent_qualname}.{node.name}" if parent_qualname else f"{module_name}.{node.name}"
    dc_policy = _DATACLASS_DECODER.from_decorators(node.decorator_list)
    explicit_metaclass = ""
    class_keywords: list[tuple[str, str]] = []
    for kw in node.keywords:
        if kw.arg == "metaclass":
            explicit_metaclass = ast.unparse(kw.value)
        elif kw.arg:
            class_keywords.append((kw.arg, ast.unparse(kw.value)))
    members, slots_layout, nested = _BODY_SCANNER.scan(
        node,
        module_name=module_name,
        qual_prefix=qualname,
        default_kw_only=dc_policy.kw_only,
    )
    if dc_policy.slots and not slots_layout.is_slotted:
        slots_layout = DeclaredSlotsLayout(())
    decl = StaticClassDeclaration(
        qualname=qualname,
        simple_name=node.name,
        module_name=module_name,
        form=ExplicitClassForm,
        lineno=node.lineno,
        end_lineno=node.end_lineno or node.lineno,
        col_offset=node.col_offset,
        base_exprs=tuple(ast.unparse(b) for b in node.bases),
        explicit_metaclass=explicit_metaclass,
        class_keywords=tuple(class_keywords),
        decorators=tuple(ast.unparse(d) for d in node.decorator_list),
        dataclass_policy=dc_policy,
        slots_layout=slots_layout,
        members=members,
        docstring=ast.get_docstring(node, clean=False) or "",
    )
    return [decl, *nested]


class _FactoryCallScanner(MroDispatch):
    """Decode dynamic class-factory ``ast.Call`` expressions."""

    @handles(ast.Call)
    def _on_call(
        self,
        call: ast.Call,
        targets: tuple[str, ...],
        lineno: int,
        end_lineno: int,
        col_offset: int,
        module_name: str,
        found: list[StaticClassDeclaration],
    ) -> object:
        callee = _CALLEE.of(call.func)
        if callee in _DYNAMIC_RECORD_CALLEES:
            self._decode_single_record(
                callee, call, targets, lineno, end_lineno, col_offset, module_name, found
            )
        elif callee in _DYNAMIC_MEMBER_CALLEES:
            self._decode_single_member(
                callee, call, targets, lineno, end_lineno, col_offset, module_name, found
            )
        elif callee in _DYNAMIC_BATCH_RECORD_CALLEES:
            self._decode_batch_records(
                call, lineno, end_lineno, col_offset, module_name, found
            )
        elif callee in _DYNAMIC_BATCH_MEMBER_CALLEES:
            self._decode_batch_members(
                callee, call, lineno, end_lineno, col_offset, module_name, found
            )
        elif callee in _DYNAMIC_MARKER_CALLEES:
            self._decode_markers(
                callee, call, lineno, end_lineno, col_offset, module_name, found
            )
        return MroDispatch.DISCARD

    def _resolve_target_name(
        self,
        arg_exprs: Sequence[ast.expr],
        index: int,
        targets: tuple[str, ...],
    ) -> str:
        if len(arg_exprs) > index:
            lit = _STR_CONST.of(arg_exprs[index])
            if lit:
                return lit
        return targets[0] if len(targets) == 1 else ""

    def _decode_single_record(
        self,
        callee: str,
        call: ast.Call,
        targets: tuple[str, ...],
        lineno: int,
        end_lineno: int,
        col_offset: int,
        module_name: str,
        found: list[StaticClassDeclaration],
    ) -> None:
        name = self._resolve_target_name(call.args, 0, targets)
        if not name:
            return
        is_make_dc = callee == "make_dataclass"
        decoded = _DecodedSpecEntries.from_keywords(
            call.keywords, lineno=lineno, default_frozen=not is_make_dc
        )
        field_members = decoded.select_fields(call.args, 1 if is_make_dc else 2, lineno=lineno)
        found.append(
            StaticClassDeclaration.dynamic(
                module_name=module_name,
                simple_name=name,
                form=DynamicRecordForm,
                lineno=lineno,
                end_lineno=end_lineno,
                col_offset=col_offset,
                base_exprs=decoded.bases,
                class_keywords=decoded.class_keywords,
                dataclass_policy=decoded.to_dataclass_options(),
                members=(*field_members, *decoded.attributes, *decoded.methods),
                docstring=decoded.docstring,
            )
        )

    def _decode_single_member(
        self,
        callee: str,
        call: ast.Call,
        targets: tuple[str, ...],
        lineno: int,
        end_lineno: int,
        col_offset: int,
        module_name: str,
        found: list[StaticClassDeclaration],
    ) -> None:
        if callee in ("type", "new_class"):
            if len(call.args) < 2:
                return
            name = self._resolve_target_name(call.args, 0, targets)
            if not name:
                return
            ns_entries = _DICT_ENTRIES.of(call.args[2]) if len(call.args) >= 3 else ()
            ns_state = _SpecParseState(lineno=lineno, bool_flags=dict(_DATACLASS_BOOL_DEFAULTS))
            for k, v in ns_entries:
                if k != "__slots__":
                    ns_state.record_member_value(k, v)
            found.append(
                StaticClassDeclaration.dynamic(
                    module_name=module_name,
                    simple_name=name,
                    form=DynamicMemberForm,
                    lineno=lineno,
                    end_lineno=end_lineno,
                    col_offset=col_offset,
                    base_exprs=_decode_bases_expr(call.args[1]),
                    members=(*ns_state.attributes, *ns_state.methods),
                )
            )
            return

        if len(call.args) < 2:
            return
        name = self._resolve_target_name(call.args, 1, targets)
        if not name:
            return
        is_dc = callee == "declare_dataclass_member"
        decoded = _DecodedSpecEntries.from_keywords(
            call.keywords, lineno=lineno, default_frozen=is_dc
        )
        bases = decoded.bases if decoded.has_explicit_bases else (ast.unparse(call.args[0]),)
        field_members = (
            decoded.select_fields(call.args, 3, lineno=lineno)
            if is_dc
            else decoded.keyword_fields
        )
        policy: DataclassPolicy = decoded.to_dataclass_options() if is_dc else NON_DATACLASS_POLICY
        found.append(
            StaticClassDeclaration.dynamic(
                module_name=module_name,
                simple_name=name,
                form=DynamicMemberForm,
                lineno=lineno,
                end_lineno=end_lineno,
                col_offset=col_offset,
                base_exprs=bases,
                class_keywords=decoded.class_keywords,
                dataclass_policy=policy,
                members=(*field_members, *decoded.attributes, *decoded.methods),
                docstring=decoded.docstring,
            )
        )

    def _decode_batch_records(
        self,
        call: ast.Call,
        lineno: int,
        end_lineno: int,
        col_offset: int,
        module_name: str,
        found: list[StaticClassDeclaration],
    ) -> None:
        decoded = _DecodedSpecEntries.from_keywords(
            call.keywords, lineno=lineno, default_frozen=True
        )
        if len(call.args) == 2:
            shared_bases = decoded.bases
            spec_dict = call.args[1]
        elif len(call.args) >= 3:
            shared_bases = (ast.unparse(call.args[0]),)
            spec_dict = call.args[2]
        else:
            return
        for cls_name, entry_expr in _DICT_ENTRIES.of(spec_dict):
            entry = _DecodedSpecEntries.from_batch_entry(
                entry_expr,
                shared_bases=shared_bases,
                lineno=lineno,
                kw_only=decoded.kw_only,
                default_frozen=decoded.frozen,
            )
            found.append(
                StaticClassDeclaration.dynamic(
                    module_name=module_name,
                    simple_name=cls_name,
                    form=DynamicRecordForm,
                    lineno=lineno,
                    end_lineno=end_lineno,
                    col_offset=col_offset,
                    base_exprs=entry.bases,
                    class_keywords=entry.class_keywords,
                    dataclass_policy=entry.to_dataclass_options(),
                    members=(*entry.keyword_fields, *entry.attributes, *entry.methods),
                    docstring=entry.docstring,
                )
            )

    def _decode_batch_members(
        self,
        callee: str,
        call: ast.Call,
        lineno: int,
        end_lineno: int,
        col_offset: int,
        module_name: str,
        found: list[StaticClassDeclaration],
    ) -> None:
        if len(call.args) < 3:
            return
        is_dc = callee == "declare_dataclass_members"
        shared_bases = (ast.unparse(call.args[0]),)
        for cls_name, entry_expr in _DICT_ENTRIES.of(call.args[2]):
            entry = _DecodedSpecEntries.from_batch_entry(
                entry_expr,
                shared_bases=shared_bases,
                lineno=lineno,
                kw_only=False,
                default_frozen=is_dc,
            )
            policy: DataclassPolicy = entry.to_dataclass_options() if is_dc else NON_DATACLASS_POLICY
            found.append(
                StaticClassDeclaration.dynamic(
                    module_name=module_name,
                    simple_name=cls_name,
                    form=DynamicMemberForm,
                    lineno=lineno,
                    end_lineno=end_lineno,
                    col_offset=col_offset,
                    base_exprs=entry.bases,
                    class_keywords=entry.class_keywords,
                    dataclass_policy=policy,
                    members=(*entry.keyword_fields, *entry.attributes, *entry.methods),
                    docstring=entry.docstring,
                )
            )

    def _decode_markers(
        self,
        callee: str,
        call: ast.Call,
        lineno: int,
        end_lineno: int,
        col_offset: int,
        module_name: str,
        found: list[StaticClassDeclaration],
    ) -> None:
        decoded = _DecodedSpecEntries.from_keywords(
            call.keywords, lineno=lineno, default_frozen=False
        )
        if callee == "declare_empty_members":
            if len(call.args) < 3:
                return
            default_bases: tuple[str, ...] = (ast.unparse(call.args[0]),)
            names_expr = call.args[2]
        else:
            if len(call.args) < 2:
                return
            default_bases = ()
            names_expr = call.args[1]
        bases = decoded.bases if decoded.has_explicit_bases else default_bases
        for item in _SEQ.of(names_expr):
            cls_name = _STR_CONST.of(item)
            if cls_name:
                found.append(
                    StaticClassDeclaration.dynamic(
                        module_name=module_name,
                        simple_name=cls_name,
                        form=DynamicMemberForm,
                        lineno=lineno,
                        end_lineno=end_lineno,
                        col_offset=col_offset,
                        base_exprs=bases,
                        class_keywords=decoded.class_keywords,
                    )
                )


class _RegisterDecoratorScanner(MroDispatch):
    """Decode ``@register_member``, ``@register_dataclass_member``, and ``@register_record``."""

    def scan_function(
        self,
        fn: ast.FunctionDef | ast.AsyncFunctionDef,
        *,
        module_name: str,
        is_async: bool,
        found: list[StaticClassDeclaration],
    ) -> None:
        for dec in fn.decorator_list:
            if _CALLEE.of(dec) in _DECORATOR_MEMBER_CALLEES:
                self.dispatch_sync(dec, fn, module_name, is_async, found)

    @handles(ast.Call)
    def _on_call(
        self,
        call: ast.Call,
        fn: ast.FunctionDef | ast.AsyncFunctionDef,
        module_name: str,
        is_async: bool,
        found: list[StaticClassDeclaration],
    ) -> object:
        callee = _CALLEE.of(call.func)
        if callee not in _DECORATOR_MEMBER_CALLEES or len(call.args) < 2:
            return MroDispatch.DISCARD
        is_record = callee == "register_record"
        is_dc = is_record or callee == "register_dataclass_member"
        decoded = _DecodedSpecEntries.from_keywords(
            call.keywords, lineno=fn.lineno, default_frozen=is_dc
        )
        arg0_str = _STR_CONST.of(call.args[0])
        if is_record and arg0_str:
            cls_name = arg0_str
            bases = decoded.bases
            field_members = _decode_field_specs_expr(
                call.args[1], lineno=fn.lineno, kw_only=decoded.kw_only
            )
            method_name = (
                (_STR_CONST.of(call.args[2]) or "__call__")
                if len(call.args) >= 3
                else "__call__"
            )
        else:
            bases = decoded.bases if decoded.has_explicit_bases else (ast.unparse(call.args[0]),)
            cls_name = _STR_CONST.of(call.args[1]) or fn.name
            if is_record:
                field_members = decoded.select_fields(call.args, 2, lineno=fn.lineno)
                method_name = (
                    (_STR_CONST.of(call.args[3]) or "__call__")
                    if len(call.args) >= 4
                    else "__call__"
                )
            else:
                field_members = decoded.keyword_fields
                method_name = (
                    (_STR_CONST.of(call.args[2]) or "__call__")
                    if len(call.args) >= 3
                    else "__call__"
                )
        method_member = _build_method_member(
            fn,
            is_async=is_async,
            override_name=method_name,
            strip_decorators=True,
            method_kind=decoded.method_kind,
            method_wrap=decoded.method_wrap,
        )
        found.append(
            StaticClassDeclaration.dynamic(
                module_name=module_name,
                simple_name=cls_name,
                form=DynamicRecordForm if is_record else DynamicMemberForm,
                lineno=fn.lineno,
                end_lineno=fn.end_lineno or fn.lineno,
                col_offset=fn.col_offset,
                base_exprs=bases,
                class_keywords=decoded.class_keywords,
                dataclass_policy=(
                    decoded.to_dataclass_options() if is_dc else NON_DATACLASS_POLICY
                ),
                members=(*field_members, *decoded.attributes, *decoded.methods, method_member),
                docstring=decoded.docstring,
            )
        )
        return MroDispatch.DISCARD


_FACTORY_CALL_SCANNER = _FactoryCallScanner()
_REGISTER_DECORATOR_SCANNER = _RegisterDecoratorScanner()


class _ModuleTopScanner(MroDispatch):
    """Extract top-level explicit and dynamic nominal class declarations from a module AST."""

    def extract(self, tree: ast.Module, *, module_name: str) -> tuple[StaticClassDeclaration, ...]:
        found: list[StaticClassDeclaration] = []
        for stmt in tree.body:
            self.dispatch_sync(stmt, module_name, found)
        return tuple(found)

    @handles(ast.ClassDef)
    def _on_class(
        self,
        stmt: ast.ClassDef,
        module_name: str,
        found: list[StaticClassDeclaration],
    ) -> object:
        found.extend(_extract_classdef(stmt, module_name=module_name))
        return MroDispatch.DISCARD

    @handles(ast.Assign)
    def _on_assign(
        self,
        stmt: ast.Assign,
        module_name: str,
        found: list[StaticClassDeclaration],
    ) -> object:
        targets = tuple(name for tgt in stmt.targets for name in _TARGETS.targets_of(tgt))
        _FACTORY_CALL_SCANNER.dispatch_sync(
            stmt.value,
            targets,
            stmt.lineno,
            stmt.end_lineno or stmt.lineno,
            stmt.col_offset,
            module_name,
            found,
        )
        return MroDispatch.DISCARD

    @handles(ast.AnnAssign)
    def _on_ann_assign(
        self,
        stmt: ast.AnnAssign,
        module_name: str,
        found: list[StaticClassDeclaration],
    ) -> object:
        _FACTORY_CALL_SCANNER.dispatch_sync(
            stmt.value,
            _TARGETS.targets_of(stmt.target),
            stmt.lineno,
            stmt.end_lineno or stmt.lineno,
            stmt.col_offset,
            module_name,
            found,
        )
        return MroDispatch.DISCARD

    @handles(ast.Expr)
    def _on_expr(
        self,
        stmt: ast.Expr,
        module_name: str,
        found: list[StaticClassDeclaration],
    ) -> object:
        _FACTORY_CALL_SCANNER.dispatch_sync(
            stmt.value,
            (),
            stmt.lineno,
            stmt.end_lineno or stmt.lineno,
            stmt.col_offset,
            module_name,
            found,
        )
        return MroDispatch.DISCARD

    @handles(ast.FunctionDef)
    def _on_fn(
        self,
        stmt: ast.FunctionDef,
        module_name: str,
        found: list[StaticClassDeclaration],
    ) -> object:
        _REGISTER_DECORATOR_SCANNER.scan_function(
            stmt, module_name=module_name, is_async=False, found=found
        )
        return MroDispatch.DISCARD

    @handles(ast.AsyncFunctionDef)
    def _on_async_fn(
        self,
        stmt: ast.AsyncFunctionDef,
        module_name: str,
        found: list[StaticClassDeclaration],
    ) -> object:
        _REGISTER_DECORATOR_SCANNER.scan_function(
            stmt, module_name=module_name, is_async=True, found=found
        )
        return MroDispatch.DISCARD


_MODULE_SCANNER = _ModuleTopScanner()


class _ParseDispatch(MroDispatch):
    """Normalize ``str | ast.Module`` input to ``ast.Module`` without ``isinstance``."""

    def to_module(self, value: str | ast.Module) -> ast.Module:
        out: list[ast.Module] = []
        self.dispatch_sync(value, out)
        return out[0]

    @handles(str)
    def _from_str(self, value: str, out: list[ast.Module]) -> object:
        out.append(ast.parse(value))
        return MroDispatch.DISCARD

    @handles(ast.Module)
    def _from_tree(self, value: ast.Module, out: list[ast.Module]) -> object:
        out.append(value)
        return MroDispatch.DISCARD


_PARSE_DISPATCH = _ParseDispatch()


def extract_module_class_declarations(
    source_or_tree: str | ast.Module,
    *,
    module_name: str,
) -> tuple[StaticClassDeclaration, ...]:
    """Extract all explicit and dynamic nominal class declarations from a Python module."""
    tree = _PARSE_DISPATCH.to_module(source_or_tree)
    return _MODULE_SCANNER.extract(tree, module_name=module_name)


def _resolve_relative_module(
    module_name: str,
    is_package_init: bool,
    level: int,
    target: str,
) -> str:
    if level <= 0:
        return target
    anchor_parts = module_name.split(".") if is_package_init else module_name.split(".")[:-1]
    drop = level - 1
    prefix = anchor_parts[: max(len(anchor_parts) - drop, 0)]
    if target:
        return ".".join([*prefix, target]) if prefix else target
    return ".".join(prefix)



class _StringLiteralReader(MroDispatch):
    """Extract string constant values from AST expressions without isinstance branches."""

    @handles(ast.Constant)
    def _on_constant(self, node: ast.Constant, out: list[str]) -> object:
        val = node.value
        if isinstance(val, str) and val:
            out.append(val)
        return MroDispatch.DISCARD

    def read_str(self, node: ast.expr | None) -> str:
        if node is None:
            return ""
        out: list[str] = []
        self.dispatch_sync(node, out)
        return out[0] if out else ""


_STR_READER = _StringLiteralReader()


class _StringSequenceReader(MroDispatch):
    """Extract tuples of string literals from list/tuple/set AST expressions."""

    @handles(ast.Tuple)
    def _on_tuple(self, node: ast.Tuple, out: list[str]) -> object:
        for elt in node.elts:
            _STR_READER.dispatch_sync(elt, out)
        return MroDispatch.DISCARD

    @handles(ast.List)
    def _on_list(self, node: ast.List, out: list[str]) -> object:
        for elt in node.elts:
            _STR_READER.dispatch_sync(elt, out)
        return MroDispatch.DISCARD

    @handles(ast.Set)
    def _on_set(self, node: ast.Set, out: list[str]) -> object:
        for elt in node.elts:
            _STR_READER.dispatch_sync(elt, out)
        return MroDispatch.DISCARD

    def read_items(self, node: ast.expr | None) -> tuple[str, ...]:
        if node is None:
            return ()
        out: list[str] = []
        self.dispatch_sync(node, out)
        return tuple(out)


_STR_SEQ_READER = _StringSequenceReader()


class _LazyExportsDictReader(MroDispatch):
    """Extract ``{owner_module: (symbol, ...)}`` mappings from ``lazy_exports`` AST dicts."""

    @handles(ast.expr)
    def _other_expr(
        self,
        node: ast.expr,
        module_name: str,
        is_package_init: bool,
        out: dict[str, str],
    ) -> object:
        del node, module_name, is_package_init, out
        return MroDispatch.DISCARD

    @handles(ast.Dict)
    def _on_dict(
        self,
        node: ast.Dict,
        module_name: str,
        is_package_init: bool,
        out: dict[str, str],
    ) -> object:
        for k_node, v_node in zip(node.keys, node.values):
            raw_owner = _STR_READER.read_str(k_node)
            if not raw_owner:
                continue
            level = len(raw_owner) - len(raw_owner.lstrip("."))
            remainder = raw_owner[level:]
            resolved_owner = (
                _resolve_relative_module(module_name, is_package_init, level, remainder)
                if level > 0
                else raw_owner
            )
            for sym in _STR_SEQ_READER.read_items(v_node):
                out[sym] = f"{resolved_owner}.{sym}" if resolved_owner else sym
        return MroDispatch.DISCARD


_LAZY_DICT_READER = _LazyExportsDictReader()
_COLLECTION_WRAPPER_CALLEES: frozenset[str] = frozenset({"list", "tuple", "set", "frozenset"})


class _LazyExportsCallScanner(MroDispatch):
    """Locate ``lazy_exports(globals(), {...})`` calls directly or inside list/tuple wrappers."""

    @handles(ast.expr)
    def _other_expr(
        self,
        node: ast.expr,
        module_name: str,
        is_package_init: bool,
        out: dict[str, str],
    ) -> object:
        del node, module_name, is_package_init, out
        return MroDispatch.DISCARD

    @handles(ast.Call)
    def _on_call(
        self,
        node: ast.Call,
        module_name: str,
        is_package_init: bool,
        out: dict[str, str],
    ) -> object:
        callee = _short_symbol(ast.unparse(node.func))
        if callee in _COLLECTION_WRAPPER_CALLEES and len(node.args) == 1:
            self.dispatch_sync(node.args[0], module_name, is_package_init, out)
            return MroDispatch.DISCARD
        if callee == "lazy_exports":
            dict_arg: ast.expr | None = node.args[1] if len(node.args) >= 2 else None
            if dict_arg is None:
                for kw in node.keywords:
                    if kw.arg == "exports":
                        dict_arg = kw.value
                        break
            if dict_arg is not None:
                _LAZY_DICT_READER.dispatch_sync(dict_arg, module_name, is_package_init, out)
        return MroDispatch.DISCARD


_LAZY_EXPORTS_SCANNER = _LazyExportsCallScanner()


def extract_module_lazy_export_bindings(
    expr: ast.expr | None,
    *,
    module_name: str,
    is_package_init: bool = False,
) -> dict[str, str]:
    """Extract ``{exported_name: qualified_target}`` from a ``lazy_exports(...)`` AST expression."""
    if expr is None:
        return {}
    out: dict[str, str] = {}
    _LAZY_EXPORTS_SCANNER.dispatch_sync(expr, module_name, is_package_init, out)
    return out


class _ImportBindingScanner(MroDispatch):
    """Extract top-level and package ``__init__.py`` ``TYPE_CHECKING`` re-export bindings."""

    def extract(
        self,
        tree: ast.Module,
        *,
        module_name: str,
        is_package_init: bool,
    ) -> dict[str, str]:
        bindings: dict[str, str] = {}
        for stmt in tree.body:
            self.dispatch_sync(stmt, module_name, is_package_init, bindings)
        return bindings

    @handles(ast.Import)
    def _on_import(
        self,
        stmt: ast.Import,
        module_name: str,
        is_package_init: bool,
        bindings: dict[str, str],
    ) -> object:
        del module_name, is_package_init
        for alias in stmt.names:
            root = alias.name.split(".", 1)[0]
            as_name = alias.asname or ""
            local = as_name if as_name else root
            target = alias.name if as_name else root
            bindings[local] = target
        return MroDispatch.DISCARD

    @handles(ast.ImportFrom)
    def _on_import_from(
        self,
        stmt: ast.ImportFrom,
        module_name: str,
        is_package_init: bool,
        bindings: dict[str, str],
    ) -> object:
        raw_mod = stmt.module or ""
        base_mod = _resolve_relative_module(module_name, is_package_init, stmt.level, raw_mod)
        for alias in stmt.names:
            if alias.name == "*":
                continue
            local = alias.asname or alias.name
            bindings[local] = f"{base_mod}.{alias.name}" if base_mod else alias.name
        return MroDispatch.DISCARD

    @handles(ast.If)
    def _on_if(
        self,
        stmt: ast.If,
        module_name: str,
        is_package_init: bool,
        bindings: dict[str, str],
    ) -> object:
        if is_package_init and _short_symbol(ast.unparse(stmt.test)) == "TYPE_CHECKING":
            for inner in stmt.body:
                self.dispatch_sync(inner, module_name, is_package_init, bindings)
        return MroDispatch.DISCARD

    @handles(ast.Assign)
    def _on_assign(
        self,
        stmt: ast.Assign,
        module_name: str,
        is_package_init: bool,
        bindings: dict[str, str],
    ) -> object:
        bindings.update(
            extract_module_lazy_export_bindings(
                stmt.value,
                module_name=module_name,
                is_package_init=is_package_init,
            )
        )
        return MroDispatch.DISCARD

    @handles(ast.AnnAssign)
    def _on_ann_assign(
        self,
        stmt: ast.AnnAssign,
        module_name: str,
        is_package_init: bool,
        bindings: dict[str, str],
    ) -> object:
        bindings.update(
            extract_module_lazy_export_bindings(
                stmt.value,
                module_name=module_name,
                is_package_init=is_package_init,
            )
        )
        return MroDispatch.DISCARD

    @handles(ast.Expr)
    def _on_expr(
        self,
        stmt: ast.Expr,
        module_name: str,
        is_package_init: bool,
        bindings: dict[str, str],
    ) -> object:
        bindings.update(
            extract_module_lazy_export_bindings(
                stmt.value,
                module_name=module_name,
                is_package_init=is_package_init,
            )
        )
        return MroDispatch.DISCARD


_IMPORT_SCANNER = _ImportBindingScanner()


def extract_module_import_bindings(
    source_or_tree: str | ast.Module,
    *,
    module_name: str,
    is_package_init: bool = False,
) -> dict[str, str]:
    """Extract module import bindings, including ``if TYPE_CHECKING:`` re-exports in ``__init__.py``."""
    tree = _PARSE_DISPATCH.to_module(source_or_tree)
    return _IMPORT_SCANNER.extract(
        tree,
        module_name=module_name,
        is_package_init=is_package_init,
    )


def compute_c3_mro(
    target: str,
    parents_of: Mapping[str, Sequence[str]],
    *,
    opaque_externals: frozenset[str] | set[str] = frozenset(),
) -> tuple[str, ...]:
    """Compute exact CPython C3 method-resolution order for ``target``."""
    memo: dict[str, tuple[str, ...]] = {}
    visiting: set[str] = set()

    def linearize(symbol: str) -> tuple[str, ...]:
        if symbol in memo:
            return memo[symbol]
        if symbol in visiting:
            raise InconsistentC3MroError(f"Inheritance cycle involving {symbol!r}")
        visiting.add(symbol)
        parents: list[str] = []
        if symbol in parents_of:
            parents = [p for p in parents_of[symbol] if p and p != "object"]
        if not parents:
            visiting.remove(symbol)
            res = (symbol, "object") if symbol != "object" else ("object",)
            memo[symbol] = res
            return res
        sequences: list[list[str]] = [list(linearize(p)) for p in parents]
        sequences.append([*parents, "object"])
        merged: list[str] = [symbol]
        while True:
            non_empty = [seq for seq in sequences if seq]
            if not non_empty:
                break
            chosen = ""
            for seq in non_empty:
                candidate = seq[0]
                if all(candidate not in other[1:] for other in non_empty):
                    chosen = candidate
                    break
            if not chosen:
                ext_syms = {
                    item
                    for seq in non_empty
                    for item in seq
                    if item in opaque_externals
                }
                if len(ext_syms) < 2:
                    visiting.remove(symbol)
                    raise InconsistentC3MroError(
                        f"Cannot create a consistent C3 method resolution order for {symbol!r}"
                    )
                chosen = next(
                    (seq[0] for seq in non_empty if seq[0] != "object" and seq[0] not in ext_syms),
                    next((seq[0] for seq in non_empty if seq[0] != "object"), "object"),
                )
                if chosen not in merged:
                    merged.append(chosen)
                for seq in non_empty:
                    while chosen in seq:
                        seq.remove(chosen)
                continue
            merged.append(chosen)
            for seq in non_empty:
                if seq[0] == chosen:
                    seq.pop(0)
        visiting.remove(symbol)
        result = tuple(merged)
        memo[symbol] = result
        return result

    return linearize(target)


def _resolve_base_symbol(
    module_name: str,
    base_expr: str,
    declarations: Mapping[str, StaticClassDeclaration],
    by_simple_in_module: Mapping[tuple[str, str], str],
    unique_simple: Mapping[str, str],
    base_resolver: Mapping[tuple[str, str], str],
) -> str:
    stripped = base_expr.split("[", 1)[0].strip()
    if (module_name, stripped) in base_resolver:
        return base_resolver[(module_name, stripped)]
    if stripped in declarations:
        return stripped
    if (module_name, stripped) in by_simple_in_module:
        return by_simple_in_module[(module_name, stripped)]
    short = _short_symbol(stripped)
    if (module_name, short) in base_resolver:
        return base_resolver[(module_name, short)]
    if (module_name, short) in by_simple_in_module:
        return by_simple_in_module[(module_name, short)]
    if short in unique_simple:
        return unique_simple[short]
    return stripped


def _check_dataclass_field_order(
    mro: Sequence[str],
    declarations: Mapping[str, StaticClassDeclaration],
) -> str:
    """Return an error string if inherited positional dataclass fields place non-default after default."""
    head_sym = mro[0]
    if head_sym not in declarations:
        return ""
    target_decl = declarations[head_sym]
    if not target_decl.dataclass_policy.is_dataclass or not target_decl.dataclass_policy.init:
        return ""
    positional_fields: dict[str, tuple[bool, str]] = {}
    for anc_sym in reversed(mro):
        if anc_sym not in declarations:
            continue
        anc = declarations[anc_sym]
        if not anc.dataclass_policy.is_dataclass:
            continue
        for member in anc.members:
            member.update_positional_dataclass_fields(positional_fields, anc_sym)
    seen_default_field = ""
    for f_name, (has_def, owner_sym) in positional_fields.items():
        if has_def:
            if not seen_default_field:
                seen_default_field = f"{owner_sym}.{f_name}"
        elif seen_default_field:
            return (
                f"non-default positional dataclass field {owner_sym}.{f_name!r} "
                f"follows default field {seen_default_field!r}"
            )
    return ""


def _compute_lookup_conflicts(
    mro: Sequence[str],
    winners: Mapping[str, str],
    mros: Mapping[str, tuple[str, ...]],
    own_members_by_class: Mapping[str, Mapping[str, StaticMemberDeclaration]],
) -> tuple[LookupConflict, ...]:
    """Detect horizontal C3 lookup conflicts where a winner shadows an incomparable differing peer."""
    conflicts: list[LookupConflict] = []
    for member_name, winner_sym in sorted(winners.items()):
        winner_mro = set(mros[winner_sym]) if winner_sym in mros else {winner_sym}
        winner_digest = own_members_by_class[winner_sym][member_name].body_digest
        for anc in mro:
            if anc in winner_mro or anc not in own_members_by_class:
                continue
            anc_own = own_members_by_class[anc]
            if member_name not in anc_own:
                continue
            if anc_own[member_name].body_digest != winner_digest:
                conflicts.append(
                    LookupConflict(
                        member_name=member_name,
                        winning_provider=winner_sym,
                        shadowed_provider=anc,
                    )
                )
    return tuple(conflicts)


def _mro_member_is_abstract(
    mro: Sequence[str],
    member_name: str,
    own_members_by_class: Mapping[str, Mapping[str, StaticMemberDeclaration]],
) -> bool:
    for anc in mro:
        if anc not in own_members_by_class:
            continue
        own = own_members_by_class[anc]
        if member_name in own:
            return own[member_name].is_abstract_item()
    return True


def _is_abc_metaclass_name(metaclass_expr: str) -> bool:
    if not metaclass_expr:
        return False
    short = _short_symbol(metaclass_expr)
    return short in _ABC_META_SHORT_NAMES or short.endswith("Meta")


def resolve_static_class_graph(
    declarations: Mapping[str, StaticClassDeclaration],
    *,
    base_resolver: Mapping[tuple[str, str], str] = {},
    external_mros: Mapping[str, Sequence[str]] = {},
    external_registration_bases: frozenset[str] = frozenset(),
) -> dict[str, StaticResolvedClass]:
    """Resolve full C3 MROs and CPython class-creation invariants across ``declarations``."""
    by_simple_in_module: dict[tuple[str, str], str] = {}
    simple_buckets: dict[str, list[str]] = {}
    own_members_by_class: dict[str, dict[str, StaticMemberDeclaration]] = {}
    for qual, decl in declarations.items():
        by_simple_in_module[(decl.module_name, decl.simple_name)] = qual
        simple_buckets.setdefault(decl.simple_name, []).append(qual)
        own_members_by_class[qual] = decl.member_map()
    unique_simple = {s: qs[0] for s, qs in simple_buckets.items() if len(qs) == 1}

    parents_of: dict[str, tuple[str, ...]] = {
        ext_sym: tuple(x for x in ext_seq if x not in (ext_sym, "object"))
        for ext_sym, ext_seq in external_mros.items()
    }
    for qual, decl in declarations.items():
        parents_of[qual] = tuple(
            _resolve_base_symbol(
                decl.module_name,
                b_expr,
                declarations,
                by_simple_in_module,
                unique_simple,
                base_resolver,
            )
            for b_expr in decl.base_exprs
            if _short_symbol(b_expr) != "Generic"
        )

    opaque_externals = frozenset(
        base_q
        for bases in parents_of.values()
        for base_q in bases
        if base_q != "object" and base_q not in declarations
    )
    mros: dict[str, tuple[str, ...]] = {
        qual: compute_c3_mro(qual, parents_of, opaque_externals=opaque_externals)
        for qual in declarations
    }

    uses_abc: dict[str, bool] = {}
    for qual in declarations:
        mro = mros[qual]
        anc_is_abc = any(_short_symbol(anc) in _ABC_META_SHORT_NAMES for anc in mro)
        anc_meta_is_abc = any(
            anc in declarations and _is_abc_metaclass_name(declarations[anc].explicit_metaclass)
            for anc in mro
        )
        uses_abc[qual] = anc_is_abc or anc_meta_is_abc

    abstract_cache: dict[str, frozenset[str]] = {}

    def compute_abstracts(sym: str) -> frozenset[str]:
        if sym in abstract_cache:
            return abstract_cache[sym]
        if sym not in declarations or not uses_abc[sym]:
            abstract_cache[sym] = frozenset()
            return frozenset()
        own_map = own_members_by_class[sym]
        active: set[str] = {name for name, m in own_map.items() if m.is_abstract_item()}
        base_seq: Sequence[str] = ()
        if sym in parents_of:
            base_seq = parents_of[sym]
        for base_sym in base_seq:
            for inherited_abs in compute_abstracts(base_sym):
                if _mro_member_is_abstract(mros[sym], inherited_abs, own_members_by_class):
                    active.add(inherited_abs)
        res = frozenset(active)
        abstract_cache[sym] = res
        return res

    resolved: dict[str, StaticResolvedClass] = {}
    for qual, decl in declarations.items():
        mro = mros[qual]
        provides_dict = False
        requires_dict = False
        reg_reasons: list[str] = []
        winners: dict[str, str] = {}

        if (
            decl.explicit_metaclass
            and _short_symbol(decl.explicit_metaclass) in _REGISTRATION_SHORT_NAMES
        ):
            reg_reasons.append(f"metaclass={decl.explicit_metaclass}")
        if decl.class_keywords:
            kw_names = ",".join(k for k, _ in decl.class_keywords)
            reg_reasons.append(f"class_keywords({kw_names})")

        for anc in mro:
            if anc == "object":
                continue
            if _short_symbol(anc) in _REGISTRATION_SHORT_NAMES:
                reg_reasons.append(f"inherits({anc})")
            if anc not in declarations:
                if anc in external_registration_bases:
                    reg_reasons.append(f"external_registration({anc})")
                if _short_symbol(anc) not in _PRIMITIVE_SLOTTED_BUILTINS:
                    provides_dict = True
                continue
            anc_decl = declarations[anc]
            if anc_decl.own_provides_dict_slot():
                provides_dict = True
            if (
                anc_decl.explicit_metaclass
                and _short_symbol(anc_decl.explicit_metaclass) in _REGISTRATION_SHORT_NAMES
            ):
                reg_reasons.append(f"ancestor_metaclass({anc}:{anc_decl.explicit_metaclass})")
            for m in anc_decl.members:
                if m.name not in winners:
                    winners[m.name] = anc
                if m.uses_instance_dict():
                    requires_dict = True
                m.emit_registration_reasons(anc, reg_reasons)

        dedup_reasons = tuple(dict.fromkeys(reg_reasons))
        resolved[qual] = StaticResolvedClass(
            declaration=decl,
            resolved_bases=parents_of[qual],
            mro=mro,
            uses_abc_meta=uses_abc[qual],
            effective_abstract_methods=compute_abstracts(qual),
            provides_instance_dict=provides_dict,
            requires_instance_dict=requires_dict,
            has_registration_contract=bool(dedup_reasons),
            registration_reasons=dedup_reasons,
            member_winners=tuple(sorted(winners.items())),
            lookup_conflicts=_compute_lookup_conflicts(mro, winners, mros, own_members_by_class),
            dataclass_field_order_error=_check_dataclass_field_order(mro, declarations),
        )

    downward_dict_req: dict[str, bool] = {q: r.requires_instance_dict for q, r in resolved.items()}
    for r in resolved.values():
        if r.requires_instance_dict:
            for anc in r.mro:
                if anc in downward_dict_req:
                    downward_dict_req[anc] = True
    for qual, r in list(resolved.items()):
        if downward_dict_req[qual] and not r.requires_instance_dict:
            resolved[qual] = StaticResolvedClass(
                declaration=r.declaration,
                resolved_bases=r.resolved_bases,
                mro=r.mro,
                uses_abc_meta=r.uses_abc_meta,
                effective_abstract_methods=r.effective_abstract_methods,
                provides_instance_dict=r.provides_instance_dict,
                requires_instance_dict=True,
                has_registration_contract=r.has_registration_contract,
                registration_reasons=r.registration_reasons,
                member_winners=r.member_winners,
                lookup_conflicts=r.lookup_conflicts,
                dataclass_field_order_error=r.dataclass_field_order_error,
            )
    return resolved


def verify_class_quotient_soundness(
    before_graph: Mapping[str, StaticResolvedClass],
    after_graph: Mapping[str, StaticResolvedClass],
    *,
    quotient_map: Mapping[str, str] = {},
) -> tuple[str, ...]:
    """Verify CPython runtime class-semantics equivalence under ``quotient_map`` (``S -> T``)."""

    def project(sym: str) -> str:
        cur = sym
        seen: set[str] = set()
        while cur in quotient_map and cur not in seen:
            seen.add(cur)
            cur = quotient_map[cur]
        return cur

    violations: list[str] = []
    for qual, after_cls in sorted(after_graph.items()):
        if after_cls.dataclass_field_order_error:
            violations.append(f"{qual}: {after_cls.dataclass_field_order_error}")
        if after_cls.requires_instance_dict and not after_cls.provides_instance_dict:
            violations.append(
                f"{qual}: requires instance __dict__ (@cached_property or self.__dict__) "
                f"but post-transform slotted MRO omits __dict__"
            )
        if qual not in before_graph:
            if after_cls.lookup_conflicts:
                for conf in after_cls.lookup_conflicts:
                    violations.append(
                        f"{qual}.{conf.member_name}: new class introduces unresolved horizontal "
                        f"C3 lookup conflict ({conf.winning_provider} shadows {conf.shadowed_provider})"
                    )
            continue
        before_cls = before_graph[qual]
        newly_abstract = after_cls.effective_abstract_methods - before_cls.effective_abstract_methods
        if newly_abstract:
            names = ", ".join(sorted(newly_abstract))
            violations.append(
                f"{qual}: concrete/less-abstract class gained active ABCMeta.__abstractmethods__ ({names})"
            )
        before_projected_conflicts = {
            (c.member_name, project(c.winning_provider), project(c.shadowed_provider))
            for c in before_cls.lookup_conflicts
        }
        for conf in after_cls.lookup_conflicts:
            key = (conf.member_name, conf.winning_provider, conf.shadowed_provider)
            if key not in before_projected_conflicts:
                violations.append(
                    f"{qual}.{conf.member_name}: transform introduced horizontal C3 lookup conflict "
                    f"({conf.winning_provider} shadows {conf.shadowed_provider})"
                )
        after_winners = after_cls.winner_map()
        for member_name, winner_before in before_cls.member_winners:
            expected_winner = project(winner_before)
            if member_name not in after_winners:
                violations.append(
                    f"{qual}.{member_name}: member lost after transform (was owned by {winner_before})"
                )
            elif after_winners[member_name] != expected_winner:
                violations.append(
                    f"{qual}.{member_name}: MRO winner shifted from {winner_before} "
                    f"(projected {expected_winner}) to {after_winners[member_name]}"
                )
    return tuple(violations)


__all__ = [
    "NON_DATACLASS_POLICY",
    "UNSLOTTED_LAYOUT",
    "AttributeMember",
    "DataclassOptions",
    "DataclassPolicy",
    "DeclarationForm",
    "DeclaredSlotsLayout",
    "DynamicMemberForm",
    "DynamicRecordForm",
    "ExplicitClassForm",
    "FieldMember",
    "InconsistentC3MroError",
    "LookupConflict",
    "MethodMember",
    "NonDataclassPolicy",
    "SlotsLayout",
    "StaticClassDeclaration",
    "StaticMemberDeclaration",
    "StaticResolvedClass",
    "UnslottedLayout",
    "compute_c3_mro",
    "extract_module_class_declarations",
    "extract_module_import_bindings",
    "extract_module_lazy_export_bindings",
    "resolve_static_class_graph",
    "verify_class_quotient_soundness",
]
