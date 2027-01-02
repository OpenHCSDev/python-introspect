"""Unified stat-cached repository ProgramGraph, G^req admission blanket, and 7-tier Rung-5 ledger."""

from __future__ import annotations

import ast
import hashlib
import importlib
import os
import pickle
import re
import sys
import time
from collections import Counter, defaultdict, deque
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field, replace
from pathlib import Path

from .relation_factorization import (
    ExactSearchLimitExceeded,
    ExactSearchLimits,
    RequiredRelation,
    extents_are_laminar,
    factor_laminar_relation,
    pairwise_crossing_deficit,
)
from .shape_anti_unification import (
    ParameterizedTemplateBundle,
    compute_parameterized_template_bundles_for_methods,
)
from .static_class_semantics import (
    _REGISTRATION_SHORT_NAMES,
    AttributeMember,
    FieldMember,
    InconsistentC3MroError,
    MethodMember,
    StaticClassDeclaration,
    StaticMemberDeclaration,
    StaticResolvedClass,
    _short_symbol,
    extract_module_class_declarations,
    extract_module_import_bindings,
    extract_module_lazy_export_bindings,
    resolve_static_class_graph,
    verify_class_quotient_soundness,
)

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib  # type: ignore[import-not-found]


@dataclass(frozen=True, slots=True)
class StratumSpec:
    """Downward-closed architectural stratum declared in ``pyproject.toml``."""

    name: str
    modules: tuple[str, ...]
    allows: frozenset[str]

    def owns_module(self, dotted_module: str) -> bool:
        return any(
            dotted_module == prefix or dotted_module.startswith(f"{prefix}.")
            for prefix in self.modules
        )

    @classmethod
    def load_from_pyproject(cls, root: Path) -> tuple[StratumSpec, ...]:
        pyproject = root / "pyproject.toml"
        if not pyproject.is_file():
            return ()
        raw = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        tool_cfg = raw.get("tool", {})
        if not isinstance(tool_cfg, Mapping):
            return ()
        owner_cfg = tool_cfg.get("python-introspect")
        if not isinstance(owner_cfg, Mapping) or "strata" not in owner_cfg:
            owner_cfg = tool_cfg.get("nominal-refactor-advisor", {})
        if not isinstance(owner_cfg, Mapping):
            return ()
        strata_cfg = owner_cfg.get("strata", {})
        if not isinstance(strata_cfg, Mapping):
            return ()
        specs: list[StratumSpec] = []
        for s_name, entry in strata_cfg.items():
            if not isinstance(entry, Mapping):
                continue
            raw_mods = entry.get("modules", ())
            raw_allows = entry.get("allows", ())
            mods = tuple(str(m) for m in raw_mods) if isinstance(raw_mods, list) else ()
            allows = (
                frozenset(str(a) for a in raw_allows)
                if isinstance(raw_allows, list)
                else frozenset()
            )
            specs.append(cls(name=str(s_name), modules=mods, allows=allows))
        return tuple(specs)

    @staticmethod
    def find_stratum(
        strata: Sequence[StratumSpec],
        dotted_module: str,
    ) -> StratumSpec | None:
        best: StratumSpec | None = None
        best_len = -1
        for spec in strata:
            for prefix in spec.modules:
                if (dotted_module == prefix or dotted_module.startswith(f"{prefix}.")) and len(
                    prefix
                ) > best_len:
                    best = spec
                    best_len = len(prefix)
        return best


@dataclass(frozen=True, slots=True)
class StrataPolicy:
    """Repository architectural strata DAG loaded from ``pyproject.toml``."""

    strata: tuple[StratumSpec, ...] = ()

    @classmethod
    def from_pyproject(cls, root: Path) -> StrataPolicy:
        return cls(StratumSpec.load_from_pyproject(root))

    def stratum_of(self, dotted_module: str) -> StratumSpec | None:
        return StratumSpec.find_stratum(self.strata, dotted_module)


_CACHE_SCHEMA_VERSION = "python-introspect-pg-v7"


def default_program_graph_cache_dir() -> Path:
    """Return the shared XDG/home cache directory for ProgramGraph shards and tools."""
    xdg_raw = os.environ.get("XDG_CACHE_HOME", "").strip()
    base = Path(xdg_raw).expanduser() if xdg_raw else (Path.home() / ".cache")
    return (base / "nominal-refactor-advisor").resolve()


_EXCLUDED_DIR_NAMES: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        ".venv",
        "__pycache__",
        "_build",
        "build",
        "dist",
        "node_modules",
        "site-packages",
        "venv",
    }
)
_EXCEPTION_ROOT_SHORT_NAMES: frozenset[str] = frozenset(
    {
        "ArithmeticError",
        "AssertionError",
        "AttributeError",
        "BaseException",
        "EOFError",
        "Exception",
        "ImportError",
        "KeyError",
        "LookupError",
        "NotImplementedError",
        "OSError",
        "RuntimeError",
        "TypeError",
        "ValueError",
    }
)
_PASSIVE_ANCESTOR_SHORT_NAMES: frozenset[str] = frozenset(
    {
        "ABC",
        "ABCMeta",
        "AutoRegisterMeta",
        "DeclaredFamily",
        "Enum",
        "FamilyMember",
        "FamilyMeta",
        "Generic",
        "IntEnum",
        "MroDispatch",
        "Protocol",
        "ServesDeclaration",
        "StrEnum",
        "bytes",
        "dict",
        "float",
        "frozenset",
        "int",
        "list",
        "object",
        "set",
        "str",
        "tuple",
    }
)
_GENERIC_ROOT_PARENTS: frozenset[str] = frozenset(
    {
        "",
        "ABC",
        "abc.ABC",
        "AutoRegisterMeta",
        "DeclaredFamily",
        "builtins.object",
        "metaclass_registry.AutoRegisterMeta",
        "metaclass_registry.declared_family.DeclaredFamily",
        "object",
    }
)
_BROAD_EXCEPTION_NAMES: frozenset[str] = frozenset({"BaseException", "Exception"})
_TRIVIAL_METHOD_BODIES: frozenset[str] = frozenset({"pass", "...", "return", "return None"})
_DUNDER_SKIP_FACTORING: frozenset[str] = frozenset(
    {
        "__annotations__",
        "__doc__",
        "__init__",
        "__init_subclass__",
        "__module__",
        "__new__",
        "__post_init__",
        "__qualname__",
        "__slots__",
    }
)
_CONTAINER_MUTATOR_METHODS: frozenset[str] = frozenset(
    {
        "add",
        "append",
        "clear",
        "discard",
        "extend",
        "insert",
        "pop",
        "remove",
        "setdefault",
        "update",
    }
)
_DYNAMIC_BASE_ARG0_CALLEES: frozenset[str] = frozenset(
    {
        "declare_dataclass_member",
        "declare_dataclass_members",
        "declare_empty_members",
        "declare_member",
        "declare_members",
        "register_dataclass_member",
        "register_member",
    }
)
_BUILTIN_OR_META_ATTRS: frozenset[str] = frozenset(
    {
        "__annotations__",
        "__bases__",
        "__call__",
        "__class__",
        "__dataclass_fields__",
        "__declared_name__",
        "__dict__",
        "__doc__",
        "__eq__",
        "__family_root__",
        "__format__",
        "__hash__",
        "__init__",
        "__init_subclass__",
        "__match_args__",
        "__module__",
        "__mro__",
        "__name__",
        "__ne__",
        "__new__",
        "__post_init__",
        "__qualname__",
        "__registry__",
        "__registry_config__",
        "__registry_key__",
        "__repr__",
        "__sizeof__",
        "__slots__",
        "__str__",
        "__subclasshook__",
        "_REGISTRY",
        "DISCARD",
        "all_registered",
        "by_key",
        "create",
        "declared_name",
        "dispatch",
        "dispatch_async",
        "dispatch_for",
        "dispatch_mro",
        "dispatch_sync",
        "get",
        "get_registered",
        "items",
        "keys",
        "lookup_mro",
        "all_members",
        "choices",
        "iter_members",
        "member_named",
        "members",
        "members_with",
        "names",
        "mro",
        "registered_classes",
        "registered_keys",
        "registry",
        "resolve",
        "resolve_registered",
        "values",
    }
)
_REGISTRY_QUERY_ATTRS: frozenset[str] = frozenset(
    {
        "__registry__",
        "__subclasses__",
        "_LAWS",
        "_OPERATIONS",
        "_REGISTRY",
        "_VERBS",
        "_members",
        "all_members",
        "all_registered",
        "by_key",
        "choices",
        "create",
        "get_registered",
        "iter_members",
        "member_named",
        "member_or_default",
        "member_selected",
        "members",
        "members_with",
        "names",
        "recorded_member",
        "registered_classes",
        "registered_keys",
        "registered_laws",
        "registered_operations",
        "registered_verbs",
        "registry",
        "resolve",
        "resolve_registered",
        "sql_choices",
    }
)
_SAFE_EXTERNAL_MRO_MODULES: frozenset[str] = frozenset(
    {
        "abc",
        "argparse",
        "ast",
        "builtins",
        "collections.abc",
        "contextlib",
        "dataclasses",
        "enum",
        "http.server",
        "io",
        "logging",
        "metaclass_registry",
        "metaclass_registry.declared_family",
        "pathlib",
        "pycodify",
        "python_introspect",
        "socketserver",
        "typing",
        "unittest",
    }
)
_ALLOWED_CLOSED_EXTERNAL_ANCESTORS: frozenset[str] = frozenset(
    {
        "ABC",
        "abc.ABC",
        "AutoRegisterMeta",
        "DeclaredFamily",
        "FamilyMember",
        "FamilyMeta",
        "Generic",
        "MroDispatch",
        "ServesDeclaration",
        "builtins.object",
        "metaclass_registry.AutoRegisterMeta",
        "metaclass_registry.MroDispatch",
        "metaclass_registry.declared_family.DeclaredFamily",
        "object",
        "typing.Generic",
    }
)
_CLOSED_EXTERNAL_SHORT_NAMES: frozenset[str] = frozenset(
    {
        "ABC",
        "AutoRegisterMeta",
        "DeclaredFamily",
        "FamilyMember",
        "FamilyMeta",
        "Generic",
        "MroDispatch",
        "ServesDeclaration",
        "object",
    }
)
_NON_DOMAIN_CLASS_KEYWORDS: frozenset[str] = frozenset(
    {"abstract", "declared_name", "metaclass", "register"}
)
_CUDA_SINK_CALLEES: frozenset[str] = frozenset(
    {"cpu", "cuda", "empty_cache", "item", "numpy", "pin_memory", "synchronize"}
)
_DISK_SINK_CALLEES: frozenset[str] = frozenset(
    {
        "mkdir",
        "open",
        "read_bytes",
        "read_text",
        "rename",
        "replace",
        "rmtree",
        "touch",
        "unlink",
        "write_bytes",
        "write_text",
    }
)
_DISK_QUALIFIED_PREFIXES: tuple[str, ...] = (
    "json.dump",
    "json.load",
    "os.remove",
    "os.unlink",
    "pickle.dump",
    "pickle.load",
    "shutil.copy",
    "shutil.move",
    "shutil.rmtree",
    "sqlite3.connect",
    "tarfile.open",
    "torch.load",
    "torch.save",
    "zipfile.ZipFile",
)
_PROC_QUALIFIED_PREFIXES: tuple[str, ...] = (
    "os.popen",
    "os.system",
    "subprocess.Popen",
    "subprocess.call",
    "subprocess.check_call",
    "subprocess.check_output",
    "subprocess.run",
)
_NET_QUALIFIED_PREFIXES: tuple[str, ...] = (
    "httpx.",
    "requests.",
    "socket.create_connection",
    "urllib.request.urlopen",
)


def _short_name(symbol: str) -> str:
    return symbol.split("[", 1)[0].strip().rsplit(".", 1)[-1]


def _short_ann(ann: str) -> str:
    return ann.split("[", 1)[0].strip().rsplit(".", 1)[-1]


def _digest_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _extract_type_exprs(node: ast.expr) -> tuple[str, ...]:
    if isinstance(node, ast.Name):
        return (node.id,)
    if isinstance(node, ast.Attribute):
        return (ast.unparse(node),)
    if isinstance(node, ast.Tuple):
        return tuple(item for elt in node.elts for item in _extract_type_exprs(elt))
    if isinstance(node, ast.BinOp):
        return (*_extract_type_exprs(node.left), *_extract_type_exprs(node.right))
    return ()


def _short_callee_of(node: ast.expr) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _extract_annotation_identifiers(annotation_text: str) -> tuple[str, ...]:
    if not annotation_text.strip():
        return ()
    try:
        expr = ast.parse(annotation_text, mode="eval").body
    except SyntaxError:
        return ()
    found: list[str] = []
    for sub in ast.walk(expr):
        if isinstance(sub, ast.Name) and sub.id[:1].isupper():
            found.append(sub.id)
        elif isinstance(sub, ast.Attribute) and sub.attr[:1].isupper():
            found.append(ast.unparse(sub))
    return tuple(dict.fromkeys(found))


def _is_constant_literal_expr(expr: ast.expr | None) -> bool:
    if expr is None or isinstance(expr, ast.Constant):
        return True
    if isinstance(expr, ast.UnaryOp) and isinstance(
        expr.op, (ast.UAdd, ast.USub, ast.Invert, ast.Not)
    ):
        return _is_constant_literal_expr(expr.operand)
    if isinstance(expr, (ast.Tuple, ast.List, ast.Set)):
        return all(_is_constant_literal_expr(e) for e in expr.elts)
    if isinstance(expr, ast.Dict):
        return all(
            k is not None and _is_constant_literal_expr(k) and _is_constant_literal_expr(v)
            for k, v in zip(expr.keys, expr.values)
        )
    return False


_CAMEL_WORD_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z]|\d|$)|[A-Z][a-z0-9]*|[0-9]+")
_GENERIC_NAME_STOP_TOKENS: frozenset[str] = frozenset(
    {"ABC", "Abstract", "Base", "Child", "Class", "Impl", "Leaf", "Mixin", "Object"}
)


def split_camel_phrase_tokens(simple_name: str) -> tuple[str, ...]:
    """Tokenize a CamelCase class name into domain words (preserving digit suffixes like ``Rung1``)."""
    cleaned = simple_name.lstrip("_")
    if not cleaned:
        return ()
    raw = _CAMEL_WORD_RE.findall(cleaned)
    merged: list[str] = []
    for tok in raw:
        if tok.isdigit() and merged:
            merged[-1] = merged[-1] + tok
        else:
            merged.append(tok)
    return tuple(merged)


def _contains_token_subseq(seq: tuple[str, ...], sub: tuple[str, ...]) -> bool:
    n_sub = len(sub)
    if n_sub == 0 or n_sub > len(seq):
        return False
    return any(seq[idx : idx + n_sub] == sub for idx in range(len(seq) - n_sub + 1))


def _infer_shared_classname_phrase(
    ext_quals: AbstractSet[str],
    tokens_by_qual: Mapping[str, tuple[str, ...]],
    phrase_holder_counts: Mapping[tuple[str, ...], int],
) -> str:
    if len(ext_quals) < 2:
        return ""
    ordered_quals = sorted(ext_quals)
    seqs = [tokens_by_qual.get(q, ()) for q in ordered_quals]
    if any(not s for s in seqs):
        return ""
    lead = seqs[0]
    ext_size = len(ext_quals)

    def _spec(sub: tuple[str, ...]) -> float:
        denom = max(phrase_holder_counts.get(sub, ext_size), ext_size)
        return ext_size / denom

    candidates: set[tuple[str, ...]] = set()
    max_span = min(4, len(lead))
    for i in range(len(lead)):
        for span in range(1, max_span + 1):
            if i + span > len(lead):
                break
            sub = lead[i : i + span]
            if all(t in _GENERIC_NAME_STOP_TOKENS for t in sub):
                continue
            if len("".join(sub)) < 4:
                continue
            if all(_contains_token_subseq(other, sub) for other in seqs[1:]):
                candidates.add(sub)

    if not candidates:
        return ""

    refined: set[tuple[str, ...]] = set()
    for sub in candidates:
        cur = sub
        while len(cur) > 1 and cur[0] in _GENERIC_NAME_STOP_TOKENS and len("".join(cur[1:])) >= 4:
            cur = cur[1:]
        while len(cur) > 1 and cur[-1] in _GENERIC_NAME_STOP_TOKENS and len("".join(cur[:-1])) >= 4:
            cur = cur[:-1]
        # Trim lower-specificity boundary container words (e.g. Rung1Tier -> Rung1 when Tier is shared outside ext)
        changed = True
        while changed and len(cur) > 1:
            changed = False
            cur_spec = _spec(cur)
            if (
                cur[-1] in ("Tier", "Node", "Item", "Task", "Entry")
                and len("".join(cur[:-1])) >= 4
                and _spec((cur[-1],)) < cur_spec
                and _spec(cur[:-1]) >= cur_spec
            ):
                cur = cur[:-1]
                changed = True
        if not all(t in _GENERIC_NAME_STOP_TOKENS for t in cur) and len("".join(cur)) >= 4:
            refined.add(cur)

    if not refined:
        return ""

    def _rank(sub: tuple[str, ...]) -> tuple[float, int, int, int, str]:
        spec = _spec(sub)
        n_sub = len(sub)
        all_prefix = all(s[:n_sub] == sub for s in seqs)
        all_suffix = all(s[-n_sub:] == sub for s in seqs)
        pos_bonus = 3 if all_prefix else (2 if all_suffix else 1)
        joined = "".join(sub)
        return (round(spec, 6), pos_bonus, n_sub, len(joined), joined)

    best = max(refined, key=_rank)
    return "".join(best)


def is_zero_arg_constant_method(member: MethodMember) -> bool:
    if member.is_abstract:
        return False
    try:
        mod_ast = ast.parse(member.source_text)
    except SyntaxError:
        return False
    if len(mod_ast.body) != 1 or not isinstance(
        mod_ast.body[0], (ast.FunctionDef, ast.AsyncFunctionDef)
    ):
        return False
    fn = mod_ast.body[0]
    if fn.args.vararg or fn.args.kwarg or fn.args.kwonlyargs:
        return False
    pos = [*fn.args.posonlyargs, *fn.args.args]
    if member.is_staticmethod:
        if pos:
            return False
    elif len(pos) != 1 or pos[0].arg not in ("self", "cls"):
        return False
    stmts = [
        st
        for idx, st in enumerate(fn.body)
        if not (
            idx == 0
            and isinstance(st, ast.Expr)
            and isinstance(st.value, ast.Constant)
            and isinstance(st.value.value, str)
        )
    ]
    if not stmts:
        return True
    if len(stmts) != 1:
        return False
    only = stmts[0]
    if isinstance(only, ast.Pass):
        return True
    if (
        isinstance(only, ast.Expr)
        and isinstance(only.value, ast.Constant)
        and only.value.value is Ellipsis
    ):
        return True
    if isinstance(only, ast.Return):
        return _is_constant_literal_expr(only.value)
    return False


def _is_direct_param_passthrough(
    call: ast.Call,
    param_names: frozenset[str],
) -> bool:
    forwarded: set[str] = set()
    for arg in call.args:
        inner = arg.value if isinstance(arg, ast.Starred) else arg
        if not isinstance(inner, ast.Name) or inner.id not in param_names:
            return False
        forwarded.add(inner.id)
    for kw in call.keywords:
        if not isinstance(kw.value, ast.Name) or kw.value.id not in param_names:
            return False
        if kw.arg is not None and kw.arg != kw.value.id:
            return False
        forwarded.add(kw.value.id)
    return forwarded == param_names


def _method_uses_cls_nominal_identity(
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
    cls_param: str,
) -> bool:
    for sub in ast.walk(fn):
        if isinstance(sub, ast.Call):
            c_short = _short_callee_of(sub.func)
            if c_short in ("isinstance", "issubclass") and len(sub.args) >= 2:
                if any(
                    isinstance(n, ast.Name) and n.id == cls_param for n in ast.walk(sub.args[1])
                ):
                    return True
            elif (
                isinstance(sub.func, ast.Attribute)
                and sub.func.attr in ("get", "setdefault")
                and sub.args
                and isinstance(sub.args[0], ast.Name)
                and sub.args[0].id == cls_param
            ):
                return True
        elif isinstance(sub, ast.Subscript):
            if isinstance(sub.slice, ast.Name) and sub.slice.id == cls_param:
                return True
        elif isinstance(sub, ast.Compare) and any(
            isinstance(op, (ast.Is, ast.IsNot)) for op in sub.ops
        ):
            operands = [sub.left, *sub.comparators]
            if any(isinstance(op_e, ast.Name) and op_e.id == cls_param for op_e in operands):
                return True
    return False


def _detect_forwarding_method(
    class_qualname: str,
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
) -> tuple[AstPatternSite, ...]:
    if (fn.name.startswith("__") and fn.name.endswith("__")) or fn.name.startswith("visit_"):
        return ()
    if any(
        _short_name(ast.unparse(d).split("(", 1)[0]) == "abstractmethod" for d in fn.decorator_list
    ):
        return ()
    stmts = [
        s
        for i, s in enumerate(fn.body)
        if not (i == 0 and ast.unparse(s).strip().startswith(("'", '"')))
    ]
    if (
        len(stmts) != 1
        or not isinstance(stmts[0], (ast.Return, ast.Expr))
        or stmts[0].value is None
    ):
        return ()
    val = stmts[0].value
    if not isinstance(val, ast.Call) or not isinstance(val.func, ast.Attribute):
        return ()
    all_pos = [*fn.args.posonlyargs, *fn.args.args]
    if not all_pos:
        return ()
    receiver = all_pos[0].arg
    param_names = frozenset(
        [
            *(a.arg for a in all_pos[1:]),
            *(a.arg for a in fn.args.kwonlyargs),
            *([fn.args.vararg.arg] if fn.args.vararg else []),
            *([fn.args.kwarg.arg] if fn.args.kwarg else []),
        ]
    )
    outer = val.func
    if (
        isinstance(outer.value, ast.Attribute)
        and isinstance(outer.value.value, ast.Name)
        and outer.value.value.id == receiver
        and not outer.value.attr.startswith("__")
        and outer.attr == fn.name
        and _is_direct_param_passthrough(val, param_names)
    ):
        return (
            AstPatternSite(
                kind="forwarding_method",
                lineno=fn.lineno,
                end_lineno=fn.end_lineno or fn.lineno,
                owner_symbol=class_qualname,
                primary_name=fn.name,
                secondary_name=outer.value.attr,
                related_symbols=(outer.attr,),
            ),
        )
    return ()


def _detect_getter_setter_slop(
    class_qualname: str,
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
) -> tuple[AstPatternSite, ...]:
    """Paper 1 Prop. 4.22: detect trivial Java-style ``get_x`` / ``set_x`` wrapper methods."""
    if isinstance(fn, ast.AsyncFunctionDef) or fn.decorator_list:
        return ()
    if fn.args.vararg or fn.args.kwarg or fn.args.kwonlyargs or fn.args.defaults:
        return ()
    pos = [a.arg for a in (*fn.args.posonlyargs, *fn.args.args)]
    if not pos or pos[0] != "self":
        return ()
    stmts = [
        st
        for idx, st in enumerate(fn.body)
        if not (
            idx == 0
            and isinstance(st, ast.Expr)
            and isinstance(st.value, ast.Constant)
            and isinstance(st.value.value, str)
        )
    ]
    if len(stmts) != 1:
        return ()
    only = stmts[0]
    if fn.name.startswith("get_") and len(fn.name) > 4 and len(pos) == 1:
        stem = fn.name[4:].lstrip("_")
        if (
            stem
            and isinstance(only, ast.Return)
            and isinstance(only.value, ast.Attribute)
            and isinstance(only.value.value, ast.Name)
            and only.value.value.id == "self"
            and only.value.attr.lstrip("_") == stem
        ):
            return (
                AstPatternSite(
                    kind="getter_setter_slop",
                    lineno=fn.lineno,
                    end_lineno=fn.end_lineno or fn.lineno,
                    owner_symbol=class_qualname,
                    primary_name=fn.name,
                    secondary_name=only.value.attr,
                    related_symbols=("getter",),
                ),
            )
    elif fn.name.startswith("set_") and len(fn.name) > 4 and len(pos) == 2:
        stem = fn.name[4:].lstrip("_")
        param = pos[1]
        if (
            stem
            and isinstance(only, ast.Assign)
            and len(only.targets) == 1
            and isinstance(only.targets[0], ast.Attribute)
            and isinstance(only.targets[0].value, ast.Name)
            and only.targets[0].value.id == "self"
            and only.targets[0].attr.lstrip("_") == stem
            and isinstance(only.value, ast.Name)
            and only.value.id == param
        ):
            return (
                AstPatternSite(
                    kind="getter_setter_slop",
                    lineno=fn.lineno,
                    end_lineno=fn.end_lineno or fn.lineno,
                    owner_symbol=class_qualname,
                    primary_name=fn.name,
                    secondary_name=only.targets[0].attr,
                    related_symbols=("setter",),
                ),
            )
    return ()


def _init_subclass_performs_registration(member: MethodMember) -> bool:
    """Return False when ``__init_subclass__`` is validation-only and never mutates a registry."""
    try:
        tree = ast.parse(member.source_text)
    except SyntaxError:
        return True
    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store):
            return True
        if isinstance(node, ast.Call):
            callee = _short_callee_of(node.func)
            if callee in ("add", "append", "setdefault", "update") or "register" in callee.lower():
                return True
            if callee == "setattr" and len(node.args) >= 3:
                return True
    return False


def _audit_broad_handler(
    handler: ast.ExceptHandler, owner_symbol: str = ""
) -> tuple[AstPatternSite, ...]:
    caught = ast.unparse(handler.type) if handler.type is not None else "BaseException"
    if handler.type is not None and _short_name(caught) not in _BROAD_EXCEPTION_NAMES:
        return ()
    err_name = handler.name or ""
    for stmt in handler.body:
        for child in ast.walk(stmt):
            if isinstance(child, ast.Raise):
                return ()
            if err_name and isinstance(child, ast.Call):
                arg_names = {
                    n.id
                    for arg in (*child.args, *(kw.value for kw in child.keywords))
                    for n in ast.walk(arg)
                    if isinstance(n, ast.Name)
                }
                if err_name in arg_names:
                    callee = _short_callee_of(child.func)
                    head = ast.unparse(child.func).split(".", 1)[0]
                    if (
                        callee[:1].isupper()
                        or head[:1].isupper()
                        or callee in ("exception", "error", "warning", "add_note")
                    ):
                        return ()
    return (
        AstPatternSite(
            kind="broad_swallow",
            lineno=handler.lineno,
            end_lineno=handler.end_lineno or handler.lineno,
            owner_symbol=owner_symbol,
            primary_name=caught,
            secondary_name="broad exception caught without re-raise or nominal error carrier",
        ),
    )


def _extract_loop_drained_self_dict(loop_iter: ast.expr) -> str:
    cur = loop_iter
    if (
        isinstance(cur, ast.Call)
        and isinstance(cur.func, ast.Name)
        and cur.func.id in ("list", "tuple", "reversed")
        and len(cur.args) == 1
    ):
        cur = cur.args[0]
    if (
        isinstance(cur, ast.Call)
        and isinstance(cur.func, ast.Attribute)
        and cur.func.attr in ("values", "items")
        and not cur.args
        and isinstance(cur.func.value, ast.Attribute)
        and isinstance(cur.func.value.value, ast.Name)
        and cur.func.value.value.id == "self"
    ):
        return cur.func.value.attr
    return ""


def _audit_deferred_callback_collisions(
    class_qualname: str,
    cls_node: ast.ClassDef,
) -> tuple[AstPatternSite, ...]:
    methods = [
        st for st in cls_node.body if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    drained_dicts: set[str] = set()
    for fn in methods:
        for sub in ast.walk(fn):
            if isinstance(sub, (ast.For, ast.AsyncFor)):
                d_attr = _extract_loop_drained_self_dict(sub.iter)
                if not d_attr:
                    continue
                target_vars = {n.id for n in ast.walk(sub.target) if isinstance(n, ast.Name)}
                invokes_cb = any(
                    isinstance(c, ast.Call)
                    and isinstance(c.func, ast.Name)
                    and c.func.id in target_vars
                    for st_b in sub.body
                    for c in ast.walk(st_b)
                )
                if invokes_cb:
                    drained_dicts.add(d_attr)
    if not drained_dicts:
        return ()

    keyed_producers: dict[str, tuple[str, int, str]] = {}
    for fn in methods:
        pos_args = [a.arg for a in (*fn.args.posonlyargs, *fn.args.args)]
        if len(pos_args) < 2 or pos_args[0] != "self":
            continue
        param_idx = {p: idx for idx, p in enumerate(pos_args[1:])}
        for sub in ast.walk(fn):
            if (
                isinstance(sub, ast.Assign)
                and len(sub.targets) == 1
                and isinstance(sub.targets[0], ast.Subscript)
            ):
                sub_t = sub.targets[0]
                if (
                    isinstance(sub_t.value, ast.Attribute)
                    and isinstance(sub_t.value.value, ast.Name)
                    and sub_t.value.value.id == "self"
                    and sub_t.value.attr in drained_dicts
                    and isinstance(sub_t.slice, ast.Name)
                    and sub_t.slice.id in param_idx
                ):
                    keyed_producers[fn.name] = (
                        sub_t.value.attr,
                        param_idx[sub_t.slice.id],
                        sub_t.slice.id,
                    )

    sites: list[AstPatternSite] = []
    for fn in methods:
        seen_keys: dict[tuple[str, str], int] = {}
        for st in fn.body:
            hit_pair: tuple[str, str] | None = None
            if (
                isinstance(st, ast.Assign)
                and len(st.targets) == 1
                and isinstance(st.targets[0], ast.Subscript)
            ):
                sub_t = st.targets[0]
                if (
                    isinstance(sub_t.value, ast.Attribute)
                    and isinstance(sub_t.value.value, ast.Name)
                    and sub_t.value.value.id == "self"
                    and sub_t.value.attr in drained_dicts
                    and isinstance(sub_t.slice, ast.Constant)
                    and isinstance(sub_t.slice.value, (str, int))
                ):
                    hit_pair = (sub_t.value.attr, repr(sub_t.slice.value))
            elif (
                isinstance(st, ast.Expr)
                and isinstance(st.value, ast.Call)
                and isinstance(st.value.func, ast.Attribute)
                and isinstance(st.value.func.value, ast.Name)
                and st.value.func.value.id == "self"
                and st.value.func.attr in keyed_producers
            ):
                d_attr, k_idx, k_pname = keyed_producers[st.value.func.attr]
                k_expr: ast.expr | None = (
                    st.value.args[k_idx] if k_idx < len(st.value.args) else None
                )
                if k_expr is None:
                    for kw in st.value.keywords:
                        if kw.arg == k_pname:
                            k_expr = kw.value
                            break
                if isinstance(k_expr, ast.Constant) and isinstance(k_expr.value, (str, int)):
                    hit_pair = (d_attr, repr(k_expr.value))
            if hit_pair is not None:
                if hit_pair in seen_keys:
                    sites.append(
                        AstPatternSite(
                            kind="deferred_callback_collision",
                            lineno=st.lineno,
                            end_lineno=st.end_lineno or st.lineno,
                            owner_symbol=f"{class_qualname}.{fn.name}",
                            primary_name=hit_pair[0],
                            secondary_name=hit_pair[1],
                        )
                    )
                else:
                    seen_keys[hit_pair] = st.lineno

        for sub in ast.walk(fn):
            if isinstance(sub, (ast.For, ast.AsyncFor, ast.While)):
                for inner in ast.walk(sub):
                    loop_pair: tuple[str, str, int] | None = None
                    if (
                        isinstance(inner, ast.Assign)
                        and len(inner.targets) == 1
                        and isinstance(inner.targets[0], ast.Subscript)
                    ):
                        st_t = inner.targets[0]
                        if (
                            isinstance(st_t.value, ast.Attribute)
                            and isinstance(st_t.value.value, ast.Name)
                            and st_t.value.value.id == "self"
                            and st_t.value.attr in drained_dicts
                            and isinstance(st_t.slice, ast.Constant)
                            and isinstance(st_t.slice.value, (str, int))
                        ):
                            loop_pair = (
                                st_t.value.attr,
                                repr(st_t.slice.value),
                                inner.lineno,
                            )
                    elif (
                        isinstance(inner, ast.Call)
                        and isinstance(inner.func, ast.Attribute)
                        and isinstance(inner.func.value, ast.Name)
                        and inner.func.value.id == "self"
                        and inner.func.attr in keyed_producers
                    ):
                        d_attr, k_idx, k_pname = keyed_producers[inner.func.attr]
                        k_expr = inner.args[k_idx] if k_idx < len(inner.args) else None
                        if k_expr is None:
                            for kw in inner.keywords:
                                if kw.arg == k_pname:
                                    k_expr = kw.value
                                    break
                        if isinstance(k_expr, ast.Constant) and isinstance(
                            k_expr.value, (str, int)
                        ):
                            loop_pair = (d_attr, repr(k_expr.value), inner.lineno)
                    if loop_pair is not None:
                        sites.append(
                            AstPatternSite(
                                kind="deferred_callback_collision",
                                lineno=loop_pair[2],
                                end_lineno=loop_pair[2],
                                owner_symbol=f"{class_qualname}.{fn.name}",
                                primary_name=loop_pair[0],
                                secondary_name=loop_pair[1],
                            )
                        )
    return tuple(dict.fromkeys(sites))


def _classify_sink_call(func_text: str, short_callee: str) -> str:
    if short_callee in _CUDA_SINK_CALLEES or func_text.startswith("torch.cuda."):
        return "cuda"
    if short_callee == "to" and ".to" in func_text:
        return "cuda"
    if any(func_text.startswith(p) for p in _PROC_QUALIFIED_PREFIXES):
        return "proc"
    if any(func_text.startswith(p) for p in _NET_QUALIFIED_PREFIXES):
        return "net"
    if short_callee in _DISK_SINK_CALLEES or any(
        func_text.startswith(p) for p in _DISK_QUALIFIED_PREFIXES
    ):
        return "disk"
    return ""


def _single_nominal_annotation(ann_node: ast.expr | None) -> str:
    if ann_node is None:
        return ""
    raw = ast.unparse(ann_node).strip()
    if not raw or "|" in raw:
        return ""
    head = raw.split("[", 1)[0].strip()
    short_head = _short_name(head)
    if short_head in ("type", "Type") and "[" in raw and raw.endswith("]"):
        inner = raw.split("[", 1)[1][:-1].strip()
        if "|" in inner or "," in inner:
            return ""
        raw = inner
        head = raw.split("[", 1)[0].strip()
        short_head = _short_name(head)
    if short_head in (
        "Any",
        "Callable",
        "ClassVar",
        "Final",
        "Iterable",
        "Iterator",
        "Literal",
        "Mapping",
        "Optional",
        "Protocol",
        "Sequence",
        "Union",
        "bool",
        "bytes",
        "dict",
        "float",
        "frozenset",
        "int",
        "list",
        "object",
        "set",
        "str",
        "tuple",
    ):
        return ""
    return head if short_head[:1].isupper() else ""


@dataclass(frozen=True, slots=True)
class FunctionFact:
    """Indexed module function, class method, or nested function with call and loop-sink edges."""

    qualname: str
    name: str
    enclosing_class: str
    lineno: int
    end_lineno: int
    signature_text: str
    return_annotation: str
    is_method: bool
    is_nested: bool
    calls: tuple[tuple[str, int, bool], ...]
    direct_sinks: tuple[tuple[str, str, int, bool], ...]


@dataclass(frozen=True, slots=True)
class TypedAttributeSite:
    """Indexed attribute read/write with statically inferred receiver class when available."""

    attr_name: str
    lineno: int
    is_write: bool
    in_loop: bool
    receiver_expr: str
    receiver_type: str
    enclosing_symbol: str


@dataclass(frozen=True, slots=True)
class TypeSwitchSite:
    """An ``isinstance`` / ``issubclass`` / ``match`` class-pattern dispatch site."""

    lineno: int
    end_lineno: int
    enclosing_class: str
    enclosing_function: str
    subject_expr: str
    tested_types: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class AstPatternSite:
    """Unified AST structural observation (``forwarding_method``, ``callable_slot``, ``side_table``, ``broad_swallow``)."""

    kind: str
    lineno: int
    end_lineno: int
    owner_symbol: str
    primary_name: str
    secondary_name: str = ""
    related_symbols: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CapabilityKey:
    """Hashable structural identity of one concrete class member implementation."""

    name: str
    member_kind: str
    body_digest: str
    line_count: int
    rendered_source: str


@dataclass(frozen=True, slots=True)
class SharedCapabilityBundle:
    """Closed biclique ``(class_qualnames, capabilities)`` of unfactored shared implementations."""

    class_qualnames: tuple[str, ...]
    capabilities: tuple[CapabilityKey, ...]
    d_down: int
    e_excess: int
    is_crossing_product: bool
    removable_loc: int
    shared_name_phrase: str = ""
    is_field_bundle: bool = False
    gap_is_exact: bool = True


@dataclass(frozen=True, slots=True)
class ClassCompressionCluster:
    """Unified nominal cluster across TOSEM Paper 1 Rung-5 class-compression tiers."""

    tier: str
    subkind: str
    anchor_qualname: str
    auxiliary_names: tuple[str, ...]
    member_qualnames: tuple[str, ...]
    removable_qualnames: tuple[str, ...]
    removable_loc: int


@dataclass(frozen=True, slots=True)
class RemovableClassLedger:
    """Pairwise-disjoint 7-tier structural class-compression ledger across ``ProgramGraph``."""

    dead_qualnames: tuple[str, ...]
    duplicate_clusters: tuple[ClassCompressionCluster, ...]
    single_consumer_pairs: tuple[tuple[str, str], ...]
    cartesian_clusters: tuple[ClassCompressionCluster, ...]
    data_leaf_clusters: tuple[ClassCompressionCluster, ...]
    single_owner_clusters: tuple[ClassCompressionCluster, ...]
    mirror_clusters: tuple[ClassCompressionCluster, ...]
    biclique_bundles: tuple[SharedCapabilityBundle, ...]
    empty_combiner_clusters: tuple[ClassCompressionCluster, ...] = ()
    template_bundles: tuple[ParameterizedTemplateBundle, ...] = ()

    @property
    def duplicate_qualnames(self) -> tuple[str, ...]:
        return tuple(q for c in self.duplicate_clusters for q in c.removable_qualnames)

    @property
    def single_consumer_qualnames(self) -> tuple[str, ...]:
        return tuple(p for p, _ in self.single_consumer_pairs)

    @property
    def cartesian_qualnames(self) -> tuple[str, ...]:
        return tuple(q for c in self.cartesian_clusters for q in c.removable_qualnames)

    @property
    def data_leaf_qualnames(self) -> tuple[str, ...]:
        return tuple(q for c in self.data_leaf_clusters for q in c.removable_qualnames)

    @property
    def single_owner_qualnames(self) -> tuple[str, ...]:
        return tuple(q for c in self.single_owner_clusters for q in c.removable_qualnames)

    @property
    def empty_combiner_qualnames(self) -> tuple[str, ...]:
        return tuple(q for c in self.empty_combiner_clusters for q in c.removable_qualnames)

    @property
    def mirror_removable_qualnames(self) -> tuple[str, ...]:
        return tuple(q for c in self.mirror_clusters for q in c.removable_qualnames)

    @property
    def removable_qualnames(self) -> frozenset[str]:
        return frozenset(
            (
                *self.dead_qualnames,
                *self.duplicate_qualnames,
                *self.single_consumer_qualnames,
                *self.empty_combiner_qualnames,
                *self.cartesian_qualnames,
                *self.data_leaf_qualnames,
                *self.single_owner_qualnames,
                *self.mirror_removable_qualnames,
            )
        )


@dataclass(frozen=True, slots=True)
class ParsedModule:
    """Single-pass static index of one Python source file."""

    path: Path
    repo_root: Path
    rel_path: str
    module_name: str
    is_package_init: bool
    is_writable: bool
    is_test: bool
    source: str
    line_count: int
    declarations: tuple[StaticClassDeclaration, ...]
    import_bindings: Mapping[str, str]
    imported_modules: frozenset[str]
    top_level_imported_modules: frozenset[str]
    import_lines: Mapping[str, int]
    has_star_import: bool
    explicit_all: frozenset[str]
    has_explicit_all: bool
    functions: tuple[FunctionFact, ...]
    name_uses: Mapping[str, tuple[int, ...]]
    non_base_name_uses: Mapping[str, tuple[int, ...]]
    type_annotation_uses: Mapping[str, tuple[int, ...]]
    qualified_uses: Mapping[str, tuple[int, ...]]
    non_base_qualified_uses: Mapping[str, tuple[int, ...]]
    symbol_use_owners: Mapping[str, frozenset[str]]
    singleton_bindings: Mapping[str, str]
    attribute_reads: Mapping[str, tuple[int, ...]]
    attribute_writes: Mapping[str, tuple[int, ...]]
    typed_attributes: tuple[TypedAttributeSite, ...]
    class_instance_attrs: Mapping[str, frozenset[str]]
    nominal_admissions: frozenset[str]
    type_switches: tuple[TypeSwitchSite, ...]
    pattern_sites: tuple[AstPatternSite, ...]
    type_test_uses: Mapping[str, tuple[int, ...]] = field(default_factory=dict)

    def sites_of_kind(self, kind: str) -> tuple[AstPatternSite, ...]:
        return tuple(s for s in self.pattern_sites if s.kind == kind)


class _ModuleDeepIndexer(ast.NodeVisitor):
    """Single-pass AST visitor collecting references, functions, typed attributes, and switches."""

    def __init__(self, module_name: str, is_package_init: bool) -> None:
        self.module_name = module_name
        self.is_package_init = is_package_init
        self.name_uses: dict[str, list[int]] = defaultdict(list)
        self.non_base_name_uses: dict[str, list[int]] = defaultdict(list)
        self.type_annotation_uses: dict[str, list[int]] = defaultdict(list)
        self.type_test_uses: dict[str, list[int]] = defaultdict(list)
        self.qualified_uses: dict[str, list[int]] = defaultdict(list)
        self.non_base_qualified_uses: dict[str, list[int]] = defaultdict(list)
        self.symbol_use_owners: dict[str, set[str]] = defaultdict(set)
        self.singleton_bindings: dict[str, str] = {}
        self.attribute_reads: dict[str, list[int]] = defaultdict(list)
        self.attribute_writes: dict[str, list[int]] = defaultdict(list)
        self.typed_attributes: list[TypedAttributeSite] = []
        self.class_instance_attrs: dict[str, set[str]] = defaultdict(set)
        self.imported_modules: set[str] = set()
        self.top_level_imported_modules: set[str] = set()
        self.import_aliases: set[str] = set()
        self.import_lines: dict[str, int] = {}
        self.has_star_import: bool = False
        self.explicit_all: set[str] = set()
        self.has_explicit_all: bool = False
        self.functions: list[FunctionFact] = []
        self.nominal_admissions: set[str] = set()
        self.type_switches: list[TypeSwitchSite] = []
        self.pattern_sites: list[AstPatternSite] = []
        self._class_stack: list[str] = []
        self._func_stack: list[str] = []
        self._func_qual_stack: list[str] = []
        self._class_bases_stack: list[tuple[str, ...]] = []
        self._top_assign_lhs: str = ""
        self._base_expr_depth: int = 0
        self._annotation_depth: int = 0
        self._type_test_depth: int = 0
        self._direct_callee_or_attr_head: set[int] = set()
        self._type_checking_depth: int = 0
        self._loop_depth: int = 0
        self._func_calls_stack: list[list[tuple[str, int, bool]]] = []
        self._func_sinks_stack: list[list[tuple[str, str, int, bool]]] = []
        self._scope_var_types: list[dict[str, str]] = [{}]
        self._type_param_scopes: list[dict[str, str]] = [{}]

    def _collect_type_params(self, type_params: Sequence[object]) -> dict[str, str]:
        tp_map: dict[str, str] = {}
        for tp in type_params:
            if sys.version_info >= (3, 12) and isinstance(tp, ast.TypeVar):
                if tp.bound is not None:
                    self._visit_annotation(tp.bound)
                    tp_map[tp.name] = _single_nominal_annotation(tp.bound)
                else:
                    tp_map[tp.name] = ""
            elif hasattr(tp, "name"):
                tp_name = getattr(tp, "name", "")
                if isinstance(tp_name, str) and tp_name:
                    tp_map[tp_name] = ""
        return tp_map

    def _resolve_inferred_nominal_type(self, raw_type: str) -> str:
        if not raw_type:
            return ""
        for tp_scope in reversed(self._type_param_scopes):
            if raw_type in tp_scope:
                return tp_scope[raw_type]
        return raw_type

    def _resolve_rel(self, level: int, target: str) -> str:
        if level <= 0:
            return target
        parts = (
            self.module_name.split(".")
            if self.is_package_init
            else self.module_name.split(".")[:-1]
        )
        prefix = parts[: max(len(parts) - (level - 1), 0)]
        return ".".join([*prefix, target]) if (prefix and target) else (target or ".".join(prefix))

    def _current_enclosing_symbol(self) -> str:
        if self._func_qual_stack:
            return self._func_qual_stack[-1]
        if self._class_stack:
            return self._class_stack[-1]
        return self.module_name

    def _current_owner_tag(self) -> str:
        if self._class_stack:
            return f"cls:{self._class_stack[-1]}"
        if self._func_qual_stack:
            return f"fn:{self._func_qual_stack[-1]}"
        if self._top_assign_lhs:
            return f"bind:{self._top_assign_lhs}"
        return f"mod:{self.module_name}"

    def _lookup_var_type(self, var_name: str) -> str:
        for scope in reversed(self._scope_var_types):
            if var_name in scope:
                return scope[var_name]
        return ""

    def _visit_annotation(self, ann: ast.expr) -> None:
        self._annotation_depth += 1
        self.visit(ann)
        self._annotation_depth -= 1

    def visit_Import(self, node: ast.Import) -> None:
        is_top_load = (
            not self._func_stack and not self._class_stack and self._type_checking_depth == 0
        )
        for alias in node.names:
            self.imported_modules.add(alias.name)
            if is_top_load:
                self.top_level_imported_modules.add(alias.name)
            elif self._func_stack:
                self.pattern_sites.append(
                    AstPatternSite(
                        kind="local_import",
                        lineno=node.lineno,
                        end_lineno=node.end_lineno or node.lineno,
                        owner_symbol=self._current_enclosing_symbol(),
                        primary_name=alias.name,
                    )
                )
            self.import_lines.setdefault(alias.name, node.lineno)
            self.import_aliases.add(alias.asname or alias.name.split(".", 1)[0])

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        is_top_load = (
            not self._func_stack and not self._class_stack and self._type_checking_depth == 0
        )
        base = self._resolve_rel(node.level, node.module or "")
        if base:
            self.imported_modules.add(base)
            if is_top_load:
                self.top_level_imported_modules.add(base)
            self.import_lines.setdefault(base, node.lineno)
            sub_cands: list[str] = []
            for alias in node.names:
                if alias.name == "*":
                    self.has_star_import = True
                else:
                    cand = f"{base}.{alias.name}"
                    self.imported_modules.add(cand)
                    if is_top_load:
                        self.top_level_imported_modules.add(cand)
                    sub_cands.append(cand)
                    self.import_lines.setdefault(cand, node.lineno)
                    self.import_aliases.add(alias.asname or alias.name)
            if self._func_stack:
                self.pattern_sites.append(
                    AstPatternSite(
                        kind="local_import",
                        lineno=node.lineno,
                        end_lineno=node.end_lineno or node.lineno,
                        owner_symbol=self._current_enclosing_symbol(),
                        primary_name=base,
                        related_symbols=tuple(sub_cands),
                    )
                )
        elif any(alias.name == "*" for alias in node.names):
            self.has_star_import = True

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        if self._class_stack and not self._func_stack:
            self.class_instance_attrs[self._class_stack[-1]].add(node.name)
        qual = (
            f"{self._class_stack[-1]}.{node.name}"
            if self._class_stack
            else f"{self.module_name}.{node.name}"
        )
        bases = tuple(_short_name(ast.unparse(b)) for b in node.bases)
        for d in node.decorator_list:
            self.visit(d)
        self._base_expr_depth += 1
        for b in node.bases:
            self.visit(b)
        self._base_expr_depth -= 1
        cls_tp_map = self._collect_type_params(getattr(node, "type_params", ()))
        for kw in node.keywords:
            self.visit(kw.value)
        self._class_stack.append(qual)
        self._class_bases_stack.append(bases)
        self._type_param_scopes.append(cls_tp_map)
        self._scope_var_types.append({})
        self.pattern_sites.extend(_audit_deferred_callback_collisions(qual, node))
        for stmt in node.body:
            self.visit(stmt)
        self._scope_var_types.pop()
        self._type_param_scopes.pop()
        self._class_bases_stack.pop()
        self._class_stack.pop()

    def _visit_function(
        self,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
    ) -> None:
        ret_ann = ast.unparse(node.returns) if node.returns is not None else ""
        short_ret = _short_name(ret_ann)
        is_tg = short_ret in ("TypeGuard", "TypeIs")
        if is_tg and "[" in ret_ann:
            inner = ret_ann.split("[", 1)[1].rsplit("]", 1)[0]
            self.nominal_admissions.add(inner.strip())

        is_method = bool(self._class_stack) and not self._func_stack
        is_nested = bool(self._func_stack)
        if self._func_qual_stack:
            fn_qual = f"{self._func_qual_stack[-1]}.{node.name}"
        elif self._class_stack:
            fn_qual = f"{self._class_stack[-1]}.{node.name}"
        else:
            fn_qual = f"{self.module_name}.{node.name}"

        if is_method and self._type_checking_depth > 0:
            self.class_instance_attrs[self._class_stack[-1]].add(node.name)
        for dec in node.decorator_list:
            if isinstance(dec, ast.Call) and _short_callee_of(dec.func) == "handles":
                self.visit(dec.func)
                self._type_test_depth += 1
                for arg in dec.args:
                    for t in _extract_type_exprs(arg):
                        self.nominal_admissions.add(t)
                    self.visit(arg)
                self._type_test_depth -= 1
                for kw in dec.keywords:
                    self.visit(kw.value)
            else:
                self.visit(dec)

        fn_tp_map = self._collect_type_params(getattr(node, "type_params", ()))
        self._type_param_scopes.append(fn_tp_map)

        for default in (
            *node.args.defaults,
            *(d for d in node.args.kw_defaults if d is not None),
        ):
            self.visit(default)

        local_types: dict[str, str] = {}
        all_pos = [*node.args.posonlyargs, *node.args.args]
        if is_method and all_pos and all_pos[0].arg in ("self", "cls"):
            local_types[all_pos[0].arg] = self._class_stack[-1]

        all_arg_nodes = [
            *all_pos,
            *node.args.kwonlyargs,
            *([node.args.vararg] if node.args.vararg else []),
            *([node.args.kwarg] if node.args.kwarg else []),
        ]
        if is_method:
            self._class_stack.append(self._class_stack[-1])
        else:
            self._func_qual_stack.append(fn_qual)
        for arg_node in all_arg_nodes:
            if arg_node.annotation is not None:
                self._visit_annotation(arg_node.annotation)
                inferred = self._resolve_inferred_nominal_type(
                    _single_nominal_annotation(arg_node.annotation)
                )
                if inferred and arg_node.arg not in local_types:
                    local_types[arg_node.arg] = inferred
        if node.returns is not None:
            self._visit_annotation(node.returns)
        if is_method:
            self._class_stack.pop()
            self.pattern_sites.extend(_detect_forwarding_method(self._class_stack[-1], node))
            self.pattern_sites.extend(_detect_getter_setter_slop(self._class_stack[-1], node))
            if (
                all_pos
                and all_pos[0].arg == "cls"
                and _method_uses_cls_nominal_identity(node, "cls")
            ):
                self.pattern_sites.append(
                    AstPatternSite(
                        kind="cls_nominal_dispatch",
                        lineno=node.lineno,
                        end_lineno=node.end_lineno or node.lineno,
                        owner_symbol=self._class_stack[-1],
                        primary_name=node.name,
                    )
                )
        else:
            self._func_qual_stack.pop()

        prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
        ret_suffix = f" -> {ret_ann}" if ret_ann else ""
        sig_txt = f"{prefix} {node.name}({ast.unparse(node.args)}){ret_suffix}"

        saved_loop = self._loop_depth
        self._loop_depth = 0
        self._func_stack.append(node.name)
        self._func_qual_stack.append(fn_qual)
        self._func_calls_stack.append([])
        self._func_sinks_stack.append([])
        self._scope_var_types.append(local_types)

        for stmt in node.body:
            self.visit(stmt)

        self._scope_var_types.pop()
        self._type_param_scopes.pop()
        calls = tuple(self._func_calls_stack.pop())
        sinks = tuple(self._func_sinks_stack.pop())
        self._func_qual_stack.pop()
        self._func_stack.pop()
        self._loop_depth = saved_loop

        self.functions.append(
            FunctionFact(
                qualname=fn_qual,
                name=node.name,
                enclosing_class=self._class_stack[-1] if self._class_stack else "",
                lineno=node.lineno,
                end_lineno=node.end_lineno or node.lineno,
                signature_text=sig_txt,
                return_annotation=ret_ann,
                is_method=is_method,
                is_nested=is_nested,
                calls=calls,
                direct_sinks=sinks,
            )
        )

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_function(node)

    def _visit_loop_node(self, node: ast.AST) -> None:
        self._loop_depth += 1
        self.generic_visit(node)
        self._loop_depth -= 1

    def visit_For(self, node: ast.For) -> None:
        self._visit_loop_node(node)

    def visit_AsyncFor(self, node: ast.AsyncFor) -> None:
        self._visit_loop_node(node)

    def visit_While(self, node: ast.While) -> None:
        self._visit_loop_node(node)

    def visit_ListComp(self, node: ast.ListComp) -> None:
        self._visit_loop_node(node)

    def visit_SetComp(self, node: ast.SetComp) -> None:
        self._visit_loop_node(node)

    def visit_DictComp(self, node: ast.DictComp) -> None:
        self._visit_loop_node(node)

    def visit_GeneratorExp(self, node: ast.GeneratorExp) -> None:
        self._visit_loop_node(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if self._class_stack and not self._func_stack and isinstance(node.target, ast.Name):
            fname = node.target.id
            if self._type_checking_depth > 0:
                self.class_instance_attrs[self._class_stack[-1]].add(fname)
            ann_txt = ast.unparse(node.annotation)
            if fname.startswith(("_fn_", "_m_")) or (
                fname.startswith("_") and "Callable[" in ann_txt
            ):
                self.pattern_sites.append(
                    AstPatternSite(
                        kind="callable_slot",
                        lineno=node.lineno,
                        end_lineno=node.end_lineno or node.lineno,
                        owner_symbol=self._class_stack[-1],
                        primary_name=fname,
                        secondary_name="callable_field",
                    )
                )
        elif self._func_stack and isinstance(node.target, ast.Name):
            inferred = self._resolve_inferred_nominal_type(
                _single_nominal_annotation(node.annotation)
            )
            if inferred:
                self._scope_var_types[-1][node.target.id] = inferred
        self._check_top_side_table_or_all([node.target], node.value, node.lineno, node.end_lineno)
        top_lhs = (
            node.target.id
            if (
                not self._class_stack and not self._func_stack and isinstance(node.target, ast.Name)
            )
            else ""
        )
        if top_lhs and isinstance(node.value, ast.Call):
            c_short = _short_callee_of(node.value.func)
            if c_short[:1].isupper():
                self.singleton_bindings[top_lhs] = ast.unparse(node.value.func)
        self.visit(node.target)
        prev_lhs = self._top_assign_lhs
        self._top_assign_lhs = top_lhs
        self._visit_annotation(node.annotation)
        if node.value is not None:
            self.visit(node.value)
        self._top_assign_lhs = prev_lhs

    def visit_Assign(self, node: ast.Assign) -> None:
        if (
            self._class_stack
            and not self._func_stack
            and any(b in ("Enum", "IntEnum", "StrEnum") for b in self._class_bases_stack[-1])
            and any(isinstance(child, ast.Lambda) for child in ast.walk(node.value))
        ):
            tname = ast.unparse(node.targets[0])
            self.pattern_sites.append(
                AstPatternSite(
                    kind="callable_slot",
                    lineno=node.lineno,
                    end_lineno=node.end_lineno or node.lineno,
                    owner_symbol=self._class_stack[-1],
                    primary_name=tname,
                    secondary_name="enum_lambda_variant",
                )
            )
        if (
            self._func_stack
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and isinstance(node.value, ast.Call)
        ):
            var_name = node.targets[0].id
            callee_short = _short_callee_of(node.value.func)
            if callee_short[:1].isupper() and var_name not in self._scope_var_types[-1]:
                self._scope_var_types[-1][var_name] = ast.unparse(node.value.func)
        self._check_top_side_table_or_all(node.targets, node.value, node.lineno, node.end_lineno)
        top_lhs = (
            node.targets[0].id
            if (
                not self._class_stack
                and not self._func_stack
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
            )
            else ""
        )
        if top_lhs and isinstance(node.value, ast.Call):
            c_short = _short_callee_of(node.value.func)
            if c_short[:1].isupper():
                self.singleton_bindings[top_lhs] = ast.unparse(node.value.func)
        for t in node.targets:
            self.visit(t)
        prev_lhs = self._top_assign_lhs
        self._top_assign_lhs = top_lhs
        self.visit(node.value)
        self._top_assign_lhs = prev_lhs

    def _check_top_side_table_or_all(
        self,
        targets: Sequence[ast.expr],
        value: ast.expr | None,
        lineno: int,
        end_lineno: int | None,
    ) -> None:
        if value is None or self._class_stack or self._func_stack:
            return
        lazy_map = extract_module_lazy_export_bindings(
            value,
            module_name=self.module_name,
            is_package_init=self.is_package_init,
        )
        if lazy_map:
            for target_fqn in lazy_map.values():
                owner_mod = target_fqn.rpartition(".")[0]
                if owner_mod:
                    self.imported_modules.add(owner_mod)
        if len(targets) == 1 and isinstance(targets[0], ast.Name):
            tname = targets[0].id
            if tname == "__all__" and lazy_map:
                self.has_explicit_all = True
                self.explicit_all.update(lazy_map.keys())
            elif tname == "__all__" and isinstance(value, (ast.List, ast.Tuple, ast.Set)):
                self.has_explicit_all = True
                for elt in value.elts:
                    if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                        self.explicit_all.add(elt.value)
            elif isinstance(value, ast.Dict) and len(value.keys) >= 2:
                class_keys: list[str] = []
                for k in value.keys:
                    if k is not None:
                        extracted = _extract_type_exprs(k)
                        if len(extracted) == 1 and _short_name(extracted[0])[:1].isupper():
                            class_keys.append(extracted[0])
                if len(class_keys) >= 2 and len(class_keys) == len(value.keys):
                    self.pattern_sites.append(
                        AstPatternSite(
                            kind="side_table",
                            lineno=lineno,
                            end_lineno=end_lineno or lineno,
                            owner_symbol=self.module_name,
                            primary_name=tname,
                            related_symbols=tuple(class_keys),
                        )
                    )

    def visit_Expr(self, node: ast.Expr) -> None:
        if not self._class_stack and not self._func_stack:
            lazy_map = extract_module_lazy_export_bindings(
                node.value,
                module_name=self.module_name,
                is_package_init=self.is_package_init,
            )
            for target_fqn in lazy_map.values():
                owner_mod = target_fqn.rpartition(".")[0]
                if owner_mod:
                    self.imported_modules.add(owner_mod)
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        if self._annotation_depth > 0 and isinstance(node.value, str) and node.value.strip():
            try:
                parsed_ann = ast.parse(node.value, mode="eval").body
            except SyntaxError:
                return
            owner = self._current_owner_tag()
            for sub in ast.walk(parsed_ann):
                if isinstance(sub, ast.Name):
                    self.name_uses[sub.id].append(node.lineno)
                    if self._base_expr_depth == 0:
                        self.non_base_name_uses[sub.id].append(node.lineno)
                        self.symbol_use_owners[sub.id].add(owner)
                    self.type_annotation_uses[sub.id].append(node.lineno)

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            return
        self.name_uses[node.id].append(node.lineno)
        if self._base_expr_depth == 0:
            self.non_base_name_uses[node.id].append(node.lineno)
            self.symbol_use_owners[node.id].add(self._current_owner_tag())
        if self._annotation_depth > 0:
            self.type_annotation_uses[node.id].append(node.lineno)
        elif self._base_expr_depth == 0:
            if self._type_test_depth > 0:
                self.type_test_uses[node.id].append(node.lineno)
            elif node.id[:1].isupper() and id(node) not in self._direct_callee_or_attr_head:
                self.pattern_sites.append(
                    AstPatternSite(
                        kind="bare_value_ref",
                        lineno=node.lineno,
                        end_lineno=node.lineno,
                        owner_symbol=self._current_enclosing_symbol(),
                        primary_name=node.id,
                    )
                )

    def visit_Attribute(self, node: ast.Attribute) -> None:
        is_write = isinstance(node.ctx, (ast.Store, ast.Del))
        head_ident = ""
        cur_val: ast.expr = node.value
        while isinstance(cur_val, ast.Attribute):
            cur_val = cur_val.value
        if isinstance(cur_val, ast.Name):
            head_ident = cur_val.id
        if head_ident and head_ident in self.import_aliases and not is_write:
            unparsed_full = ast.unparse(node)
            self.qualified_uses[unparsed_full].append(node.lineno)
            if self._base_expr_depth == 0:
                self.non_base_qualified_uses[unparsed_full].append(node.lineno)
                self.symbol_use_owners[unparsed_full].add(self._current_owner_tag())
            if self._annotation_depth > 0:
                self.type_annotation_uses[unparsed_full].append(node.lineno)
            elif self._base_expr_depth == 0:
                if self._type_test_depth > 0:
                    self.type_test_uses[unparsed_full].append(node.lineno)
                elif node.attr[:1].isupper() and id(node) not in self._direct_callee_or_attr_head:
                    self.pattern_sites.append(
                        AstPatternSite(
                            kind="bare_value_ref",
                            lineno=node.lineno,
                            end_lineno=node.lineno,
                            owner_symbol=self._current_enclosing_symbol(),
                            primary_name=unparsed_full,
                        )
                    )
        elif node.attr[:1].isupper() and not is_write:
            self.name_uses[node.attr].append(node.lineno)
            if self._base_expr_depth == 0:
                self.non_base_name_uses[node.attr].append(node.lineno)
                self.symbol_use_owners[node.attr].add(self._current_owner_tag())
            if self._annotation_depth > 0:
                self.type_annotation_uses[node.attr].append(node.lineno)
            elif self._base_expr_depth == 0 and self._type_test_depth > 0:
                self.type_test_uses[node.attr].append(node.lineno)

        if is_write:
            self.attribute_writes[node.attr].append(node.lineno)
            if (
                self._class_stack
                and isinstance(node.value, ast.Name)
                and node.value.id in ("self", "cls")
            ):
                self.class_instance_attrs[self._class_stack[-1]].add(node.attr)
        else:
            self.attribute_reads[node.attr].append(node.lineno)

        recv_expr = ast.unparse(node.value)
        recv_type = ""
        if isinstance(node.value, ast.Name):
            if node.value.id not in self.import_aliases:
                recv_type = self._lookup_var_type(node.value.id)
                if not recv_type and node.value.id[:1].isupper():
                    recv_type = node.value.id
        elif isinstance(node.value, ast.Call):
            c_short = _short_callee_of(node.value.func)
            if c_short[:1].isupper():
                recv_type = ast.unparse(node.value.func)

        self.typed_attributes.append(
            TypedAttributeSite(
                attr_name=node.attr,
                lineno=node.lineno,
                is_write=is_write,
                in_loop=self._loop_depth > 0,
                receiver_expr=recv_expr,
                receiver_type=recv_type,
                enclosing_symbol=self._current_enclosing_symbol(),
            )
        )
        self._direct_callee_or_attr_head.add(id(node.value))
        self.visit(node.value)

    def visit_Dict(self, node: ast.Dict) -> None:
        for k_node, v_node in zip(node.keys, node.values):
            if k_node is not None:
                self.visit(k_node)
            is_bases_key = isinstance(k_node, ast.Constant) and k_node.value in (
                "_bases",
                "bases",
            )
            if is_bases_key:
                self._base_expr_depth += 1
                self.visit(v_node)
                self._base_expr_depth -= 1
            else:
                self.visit(v_node)

    def visit_Call(self, node: ast.Call) -> None:
        self._direct_callee_or_attr_head.add(id(node.func))
        callee = _short_callee_of(node.func)
        func_txt = ast.unparse(node.func)
        in_loop = self._loop_depth > 0
        if self._func_calls_stack:
            self._func_calls_stack[-1].append((func_txt, node.lineno, in_loop))
            sink_cat = _classify_sink_call(func_txt, callee)
            if sink_cat:
                self._func_sinks_stack[-1].append((sink_cat, func_txt, node.lineno, in_loop))

        if callee in ("isinstance", "issubclass") and len(node.args) >= 2:
            for t in _extract_type_exprs(node.args[1]):
                self.nominal_admissions.add(t)
            self.visit(node.func)
            self.visit(node.args[0])
            self._type_test_depth += 1
            self.visit(node.args[1])
            self._type_test_depth -= 1
            for extra_arg in node.args[2:]:
                self.visit(extra_arg)
            for kw in node.keywords:
                self.visit(kw.value)
            return

        if (
            callee in ("handler_for", "handler_names_for", "resolved_handler_names", "project_type")
            and node.args
        ):
            for t in _extract_type_exprs(node.args[0]):
                self.nominal_admissions.add(t)
            self.visit(node.func)
            self._type_test_depth += 1
            self.visit(node.args[0])
            self._type_test_depth -= 1
            for extra_arg in node.args[1:]:
                self.visit(extra_arg)
            for kw in node.keywords:
                self.visit(kw.value)
            return

        if callee == "_build_nominal_lookup" and len(node.args) >= 2:
            self.visit(node.func)
            self.visit(node.args[0])
            self._type_test_depth += 1
            for extra_arg in node.args[1:]:
                for t in _extract_type_exprs(extra_arg):
                    self.nominal_admissions.add(t)
                self.visit(extra_arg)
            self._type_test_depth -= 1
            for kw in node.keywords:
                self.visit(kw.value)
            return

        if (
            callee in ("getattr", "hasattr")
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
            and isinstance(node.args[1].value, str)
        ):
            attr_lit = node.args[1].value
            if attr_lit and not attr_lit.startswith("__"):
                recv_node = node.args[0]
                recv_t = ""
                if isinstance(recv_node, ast.Name) and recv_node.id not in self.import_aliases:
                    recv_t = self._lookup_var_type(recv_node.id)
                    if not recv_t and recv_node.id[:1].isupper():
                        recv_t = recv_node.id
                elif isinstance(recv_node, ast.Call):
                    c_sh = _short_callee_of(recv_node.func)
                    if c_sh[:1].isupper():
                        recv_t = ast.unparse(recv_node.func)
                if recv_t:
                    self.pattern_sites.append(
                        AstPatternSite(
                            kind="silent_fallback",
                            lineno=node.lineno,
                            end_lineno=node.end_lineno or node.lineno,
                            owner_symbol=self._current_enclosing_symbol(),
                            primary_name=attr_lit,
                            secondary_name=callee,
                            related_symbols=(recv_t, ast.unparse(recv_node)),
                        )
                    )

        if callee in _DYNAMIC_BASE_ARG0_CALLEES and node.args:
            self.visit(node.func)
            self._base_expr_depth += 1
            self.visit(node.args[0])
            self._base_expr_depth -= 1
            for arg in node.args[1:]:
                self.visit(arg)
            for kw in node.keywords:
                if kw.arg in ("_bases", "bases"):
                    self._base_expr_depth += 1
                    self.visit(kw.value)
                    self._base_expr_depth -= 1
                else:
                    self.visit(kw.value)
            return

        if callee in ("declare_record", "declare_records", "register_record") and (
            node.args or node.keywords
        ):
            self.visit(node.func)
            if callee == "declare_records" and len(node.args) >= 3:
                self._base_expr_depth += 1
                self.visit(node.args[0])
                self._base_expr_depth -= 1
                for arg in node.args[1:]:
                    self.visit(arg)
            else:
                for arg in node.args:
                    self.visit(arg)
            for kw in node.keywords:
                if kw.arg in ("_bases", "bases"):
                    self._base_expr_depth += 1
                    self.visit(kw.value)
                    self._base_expr_depth -= 1
                else:
                    self.visit(kw.value)
            return

        self.generic_visit(node)

    def visit_If(self, node: ast.If) -> None:
        if ast.unparse(node.test).rsplit(".", 1)[-1] == "TYPE_CHECKING":
            self.visit(node.test)
            self._type_checking_depth += 1
            for stmt in node.body:
                self.visit(stmt)
            self._type_checking_depth -= 1
            for stmt in node.orelse:
                self.visit(stmt)
            return
        subject, chain_types, last_end = self._collect_isinstance_ladder(node)
        if len(chain_types) >= 2:
            self.type_switches.append(
                TypeSwitchSite(
                    lineno=node.lineno,
                    end_lineno=last_end,
                    enclosing_class=self._class_stack[-1] if self._class_stack else "",
                    enclosing_function=self._func_stack[-1] if self._func_stack else "",
                    subject_expr=subject,
                    tested_types=tuple(dict.fromkeys(chain_types)),
                )
            )
            self.visit(node.test)
            for stmt in node.body:
                self.visit(stmt)
            cur: ast.If | None = node
            while cur is not None:
                if len(cur.orelse) == 1 and isinstance(cur.orelse[0], ast.If):
                    nxt = cur.orelse[0]
                    self.visit(nxt.test)
                    for s in nxt.body:
                        self.visit(s)
                    cur = nxt
                else:
                    for s in cur.orelse:
                        self.visit(s)
                    cur = None
            return
        if len(chain_types) == 1 and self._class_stack:
            self.type_switches.append(
                TypeSwitchSite(
                    lineno=node.lineno,
                    end_lineno=last_end,
                    enclosing_class=self._class_stack[-1],
                    enclosing_function=self._func_stack[-1] if self._func_stack else "",
                    subject_expr=subject,
                    tested_types=tuple(chain_types),
                )
            )
        # Control-flow type narrowing for positive `if isinstance/issubclass(x, T):`
        pos_subj, pos_types = self._extract_isinstance_test(node.test)
        if pos_subj.isidentifier() and len(pos_types) == 1:
            narrowed = self._resolve_inferred_nominal_type(pos_types[0])
            self.visit(node.test)
            if narrowed:
                self._scope_var_types.append({pos_subj: narrowed})
            for stmt in node.body:
                self.visit(stmt)
            if narrowed:
                self._scope_var_types.pop()
            for stmt in node.orelse:
                self.visit(stmt)
            return
        # Guard narrowing for `if not isinstance/issubclass(x, T): raise/return`
        if (
            isinstance(node.test, ast.UnaryOp)
            and isinstance(node.test.op, ast.Not)
            and not node.orelse
            and node.body
            and isinstance(node.body[-1], (ast.Raise, ast.Return, ast.Continue, ast.Break))
        ):
            neg_subj, neg_types = self._extract_isinstance_test(node.test.operand)
            if neg_subj.isidentifier() and len(neg_types) == 1:
                narrowed = self._resolve_inferred_nominal_type(neg_types[0])
                self.visit(node.test)
                for stmt in node.body:
                    self.visit(stmt)
                if narrowed:
                    self._scope_var_types[-1][neg_subj] = narrowed
                return
        self.generic_visit(node)

    def visit_Assert(self, node: ast.Assert) -> None:
        self.generic_visit(node)
        subj, types = self._extract_isinstance_test(node.test)
        if subj.isidentifier() and len(types) == 1:
            narrowed = self._resolve_inferred_nominal_type(types[0])
            if narrowed:
                self._scope_var_types[-1][subj] = narrowed

    def _collect_isinstance_ladder(self, root_if: ast.If) -> tuple[str, list[str], int]:
        subject = ""
        collected: list[str] = []
        last_end = root_if.end_lineno or root_if.lineno
        cur: ast.If | None = root_if
        while cur is not None:
            sub, types = self._extract_isinstance_test(cur.test)
            if not types:
                break
            if not subject:
                subject = sub
            elif sub != subject:
                break
            collected.extend(types)
            last_end = cur.end_lineno or cur.lineno
            if len(cur.orelse) == 1 and isinstance(cur.orelse[0], ast.If):
                cur = cur.orelse[0]
            else:
                cur = None
        return subject, collected, last_end

    def _extract_isinstance_test(self, test: ast.expr) -> tuple[str, tuple[str, ...]]:
        if (
            isinstance(test, ast.Call)
            and _short_callee_of(test.func) in ("isinstance", "issubclass")
            and len(test.args) >= 2
        ):
            return ast.unparse(test.args[0]), _extract_type_exprs(test.args[1])
        if (
            isinstance(test, ast.Compare)
            and len(test.ops) == 1
            and isinstance(test.ops[0], ast.Is)
            and isinstance(test.left, ast.Call)
            and _short_callee_of(test.left.func) == "type"
            and test.left.args
        ):
            return ast.unparse(test.left.args[0]), _extract_type_exprs(test.comparators[0])
        return "", ()

    def visit_Match(self, node: ast.Match) -> None:
        subj = ast.unparse(node.subject)
        cls_types: list[str] = []
        for case in node.cases:
            for child in ast.walk(case.pattern):
                if isinstance(child, ast.MatchClass):
                    for t in _extract_type_exprs(child.cls):
                        self.nominal_admissions.add(t)
                        cls_types.append(t)
        if len(cls_types) >= 2:
            self.type_switches.append(
                TypeSwitchSite(
                    lineno=node.lineno,
                    end_lineno=node.end_lineno or node.lineno,
                    enclosing_class=self._class_stack[-1] if self._class_stack else "",
                    enclosing_function=self._func_stack[-1] if self._func_stack else "",
                    subject_expr=subj,
                    tested_types=tuple(dict.fromkeys(cls_types)),
                )
            )
        self.generic_visit(node)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.type is not None:
            for t in _extract_type_exprs(node.type):
                self.nominal_admissions.add(t)
                self.pattern_sites.append(
                    AstPatternSite(
                        kind="except_type",
                        lineno=node.lineno,
                        end_lineno=node.end_lineno or node.lineno,
                        owner_symbol=self._current_enclosing_symbol(),
                        primary_name=t,
                    )
                )
        self.pattern_sites.extend(
            _audit_broad_handler(node, owner_symbol=self._current_enclosing_symbol())
        )
        self.generic_visit(node)


_EXTERNAL_MEMBERS_MEMO: dict[str, frozenset[str]] = {}
_PARSED_MODULE_CACHE: dict[tuple[str, int, int, str], ParsedModule] = {}
_DECL_IMPORTS_CACHE: dict[
    tuple[str, bool, str], tuple[tuple[StaticClassDeclaration, ...], Mapping[str, str]]
] = {}
_EXTERNAL_MRO_MEMO: dict[tuple[tuple[str, ...], str], tuple[tuple[str, ...], frozenset[str]] | None] = {}
_EXTERNAL_MOD_CACHE: dict[tuple[tuple[str, ...], str], tuple[dict[str, StaticClassDeclaration], Mapping[str, str]] | None] = {}


def _collect_external_search_roots(primary_root: Path | None = None) -> tuple[Path, ...]:
    candidates: list[Path] = []
    venv_env = os.environ.get("VIRTUAL_ENV", "").strip()
    if venv_env:
        vp = Path(venv_env)
        if vp.is_dir():
            candidates.extend(sorted(vp.glob("lib/python*/site-packages")))
            win_sp = vp / "Lib" / "site-packages"
            if win_sp.is_dir():
                candidates.append(win_sp)
    for entry in sys.path:
        if not entry:
            continue
        p = Path(entry)
        if p.is_dir() and ("site-packages" in p.parts or "dist-packages" in p.parts):
            candidates.append(p)
    expanded: list[Path] = []
    seen: set[Path] = set()
    excl = primary_root.resolve() if primary_root is not None else None
    for sp in candidates:
        rsp = sp.resolve()
        if rsp not in seen and rsp != excl:
            seen.add(rsp)
            expanded.append(rsp)
        for pth in sorted(sp.glob("*.pth")):
            try:
                lines = pth.read_text(encoding="utf-8", errors="ignore").splitlines()
            except OSError:
                continue
            for raw in lines:
                line = raw.strip()
                if not line or line.startswith(("#", "import ")):
                    continue
                cand = (sp / line).resolve() if not Path(line).is_absolute() else Path(line).resolve()
                if cand.is_dir() and cand not in seen and cand != excl:
                    seen.add(cand)
                    expanded.append(cand)
    return tuple(expanded)


def _extract_decl_and_imports_cached(
    source: str,
    *,
    module_name: str,
    is_package_init: bool,
) -> tuple[tuple[StaticClassDeclaration, ...], Mapping[str, str]]:
    key = (module_name, is_package_init, _digest_text(source))
    cached = _DECL_IMPORTS_CACHE.get(key)
    if cached is not None:
        return cached
    tree = ast.parse(source)
    decls = extract_module_class_declarations(tree, module_name=module_name)
    bindings = extract_module_import_bindings(
        tree, module_name=module_name, is_package_init=is_package_init
    )
    pair = (decls, bindings)
    if len(_DECL_IMPORTS_CACHE) < 16384:
        _DECL_IMPORTS_CACHE[key] = pair
    return pair


def _load_external_ast_module(
    mod_name: str,
    roots: tuple[Path, ...],
    roots_key: tuple[str, ...],
) -> tuple[dict[str, StaticClassDeclaration], Mapping[str, str]] | None:
    ckey = (roots_key, mod_name)
    if ckey in _EXTERNAL_MOD_CACHE:
        return _EXTERNAL_MOD_CACHE[ckey]
    parts = mod_name.split(".")
    found_path: Path | None = None
    is_pkg = False
    for root in roots:
        pkg_init = root.joinpath(*parts, "__init__.py")
        if pkg_init.is_file():
            found_path = pkg_init
            is_pkg = True
            break
        mod_py = root.joinpath(*parts[:-1], f"{parts[-1]}.py") if len(parts) > 1 else (root / f"{parts[0]}.py")
        if mod_py.is_file():
            found_path = mod_py
            is_pkg = False
            break
    if found_path is None:
        _EXTERNAL_MOD_CACHE[ckey] = None
        return None
    try:
        src = found_path.read_text(encoding="utf-8")
        decls, bindings = _extract_decl_and_imports_cached(
            src, module_name=mod_name, is_package_init=is_pkg
        )
    except (OSError, SyntaxError, ValueError):
        _EXTERNAL_MOD_CACHE[ckey] = None
        return None
    res = ({d.qualname: d for d in decls}, bindings)
    _EXTERNAL_MOD_CACHE[ckey] = res
    return res


def _resolve_external_ast_class(
    sym: str,
    roots: tuple[Path, ...],
    roots_key: tuple[str, ...],
    *,
    depth: int = 0,
) -> tuple[str, StaticClassDeclaration, str, Mapping[str, str]] | None:
    if depth > 12 or "." not in sym:
        return None
    parts = sym.split(".")
    for split_at in range(len(parts) - 1, 0, -1):
        mod_name = ".".join(parts[:split_at])
        rem = parts[split_at:]
        loaded = _load_external_ast_module(mod_name, roots, roots_key)
        if loaded is None:
            continue
        decls_by_qual, bindings = loaded
        cand_qual = f"{mod_name}.{'.'.join(rem)}"
        if cand_qual in decls_by_qual:
            return (cand_qual, decls_by_qual[cand_qual], mod_name, bindings)
        head = rem[0]
        if head in bindings and bindings[head] != sym:
            redirected = bindings[head] if len(rem) == 1 else f"{bindings[head]}.{'.'.join(rem[1:])}"
            return _resolve_external_ast_class(redirected, roots, roots_key, depth=depth + 1)
    return None


def _decl_carries_registration_ast(
    qual: str,
    decl: StaticClassDeclaration,
    mod_name: str,
    bindings: Mapping[str, str],
    roots: tuple[Path, ...],
    roots_key: tuple[str, ...],
    *,
    meta_depth: int = 0,
) -> bool:
    if _short_symbol(qual) in _REGISTRATION_SHORT_NAMES:
        return True
    if decl.class_keywords:
        return True
    if any(m.name == "__init_subclass__" for m in decl.members):
        return True
    if decl.explicit_metaclass and meta_depth <= 4:
        m_clean = decl.explicit_metaclass.split("[", 1)[0].strip()
        if _short_symbol(m_clean) in _REGISTRATION_SHORT_NAMES:
            return True
        m_sym = bindings.get(m_clean, f"{mod_name}.{m_clean}" if "." not in m_clean else m_clean)
        resolved_meta = _resolve_external_ast_class(m_sym, roots, roots_key)
        if resolved_meta is not None:
            mq, mdecl, mmod, mbind = resolved_meta
            if _decl_carries_registration_ast(
                mq, mdecl, mmod, mbind, roots, roots_key, meta_depth=meta_depth + 1
            ):
                return True
            for mb in mdecl.base_exprs:
                mb_clean = mb.split("[", 1)[0].strip()
                if _short_symbol(mb_clean) in _REGISTRATION_SHORT_NAMES:
                    return True
                mb_sym = mbind.get(mb_clean, f"{mmod}.{mb_clean}" if "." not in mb_clean else mb_clean)
                sub_meta = _resolve_external_ast_class(mb_sym, roots, roots_key)
                if sub_meta is not None and _decl_carries_registration_ast(
                    sub_meta[0], sub_meta[1], sub_meta[2], sub_meta[3], roots, roots_key, meta_depth=meta_depth + 1
                ):
                    return True
    return False


def _lookup_safe_external_mro(
    target_sym: str,
    roots: tuple[Path, ...],
    roots_key: tuple[str, ...],
) -> tuple[tuple[str, ...], frozenset[str]] | None:
    mkey = (roots_key, target_sym)
    if mkey in _EXTERNAL_MRO_MEMO:
        return _EXTERNAL_MRO_MEMO[mkey]
    if "." not in target_sym:
        _EXTERNAL_MRO_MEMO[mkey] = None
        return None

    # 1. Pure-AST resolution across VIRTUAL_ENV & site-packages (zero runtime imports)
    ast_hit = _resolve_external_ast_class(target_sym, roots, roots_key)
    if ast_hit is not None:
        chain: list[str] = [target_sym]
        reg_set: set[str] = set()
        queue: list[tuple[str, StaticClassDeclaration, str, Mapping[str, str]]] = [ast_hit]
        visited: set[str] = set()
        while queue:
            cur_qual, cur_decl, cur_mod, cur_bind = queue.pop(0)
            if cur_qual in visited:
                continue
            visited.add(cur_qual)
            if cur_qual not in chain:
                chain.append(cur_qual)
            has_reg = _decl_carries_registration_ast(
                cur_qual, cur_decl, cur_mod, cur_bind, roots, roots_key
            )
            for b_expr in cur_decl.base_exprs:
                b_clean = b_expr.split("[", 1)[0].strip()
                if not b_clean or b_clean == "object":
                    continue
                if _short_symbol(b_clean) in _REGISTRATION_SHORT_NAMES:
                    has_reg = True
                b_sym = cur_bind.get(
                    b_clean,
                    f"{cur_mod}.{b_clean}" if "." not in b_clean else b_clean,
                )
                b_hit = _resolve_external_ast_class(b_sym, roots, roots_key)
                if b_hit is not None:
                    queue.append(b_hit)
                elif b_sym not in chain:
                    chain.append(b_sym)
            if has_reg:
                reg_set.add(cur_qual)
                if cur_qual == ast_hit[0]:
                    reg_set.add(target_sym)
        if any(r in visited for r in reg_set):
            reg_set.add(target_sym)
            reg_set.add(ast_hit[0])
        chain.append("object")
        out = (tuple(dict.fromkeys(chain)), frozenset(reg_set))
        _EXTERNAL_MRO_MEMO[mkey] = out
        return out

    # 2. Safe stdlib / foundational fallback
    mod_name, attr_name = target_sym.rsplit(".", 1)
    top_pkg = mod_name.split(".", 1)[0]
    if (
        mod_name not in _SAFE_EXTERNAL_MRO_MODULES
        and top_pkg not in _SAFE_EXTERNAL_MRO_MODULES
        and mod_name not in sys.modules
    ):
        _EXTERNAL_MRO_MEMO[mkey] = None
        return None
    try:
        mod_obj = sys.modules.get(mod_name) or importlib.import_module(mod_name)
        cls_obj = getattr(mod_obj, attr_name, None)
    except (ImportError, AttributeError, TypeError, ValueError, OSError):
        _EXTERNAL_MRO_MEMO[mkey] = None
        return None
    if not isinstance(cls_obj, type):
        _EXTERNAL_MRO_MEMO[mkey] = None
        return None
    rt_chain: list[str] = []
    rt_regs: set[str] = set()
    for anc in cls_obj.__mro__:
        if anc is object:
            rt_chain.append("object")
            continue
        anc_name = anc.__qualname__ if anc.__module__ == "builtins" else f"{anc.__module__}.{anc.__qualname__}"
        rt_chain.append(anc_name)
        has_reg_meta = any(
            m.__name__ in ("AutoRegisterMeta", "DeclaredFamily")
            for m in type(anc).__mro__
        )
        has_custom_hook = "__init_subclass__" in anc.__dict__ and anc is not object
        if has_reg_meta or has_custom_hook:
            rt_regs.add(anc_name)
            if anc is cls_obj:
                rt_regs.add(target_sym)
    out_rt = (tuple(dict.fromkeys([target_sym, *rt_chain])), frozenset(rt_regs))
    _EXTERNAL_MRO_MEMO[mkey] = out_rt
    return out_rt



def _discover_external_mros(
    modules: Sequence[ParsedModule],
    first_party_quals: frozenset[str],
    *,
    primary_root: Path | None = None,
) -> tuple[dict[str, tuple[str, ...]], frozenset[str]]:
    roots = _collect_external_search_roots(primary_root)
    roots_key = tuple(str(r) for r in roots)
    ext_mros: dict[str, tuple[str, ...]] = {}
    reg_acc: set[str] = set()
    for mod in modules:
        for decl in mod.declarations:
            for b_expr in decl.base_exprs:
                clean = b_expr.split("[", 1)[0].strip()
                target = mod.import_bindings.get(clean, clean)
                if not target or target in first_party_quals or target in ext_mros:
                    continue
                hit = _lookup_safe_external_mro(target, roots, roots_key)
                if hit is not None:
                    ext_mros[target] = hit[0]
                    reg_acc.update(hit[1])
    return ext_mros, frozenset(reg_acc)


def _safe_external_attr_set(c: type) -> frozenset[str]:
    raw = (set(dir(c)) | set(dir(type(c)))) - {"__getattr__", "__getattribute__"}
    if c not in (object, type):
        if "__getattr__" in c.__dict__:
            raw.add("__getattr__")
        if "__getattribute__" in c.__dict__:
            raw.add("__getattribute__")
    meta = type(c)
    if meta not in (object, type) and "__getattr__" in meta.__dict__:
        raw.add("__getattr__")
    return frozenset(raw)


def _lookup_external_class_members(target_sym: str) -> frozenset[str]:
    if target_sym in _EXTERNAL_MEMBERS_MEMO:
        return _EXTERNAL_MEMBERS_MEMO[target_sym]
    if "." not in target_sym:
        _EXTERNAL_MEMBERS_MEMO[target_sym] = frozenset()
        return frozenset()
    mod_name, attr_name = target_sym.rsplit(".", 1)
    top_pkg = mod_name.split(".", 1)[0]
    if (
        mod_name not in _SAFE_EXTERNAL_MRO_MODULES
        and top_pkg not in _SAFE_EXTERNAL_MRO_MODULES
        and mod_name not in sys.modules
    ):
        _EXTERNAL_MEMBERS_MEMO[target_sym] = frozenset()
        return frozenset()
    try:
        mod_obj = sys.modules.get(mod_name) or importlib.import_module(mod_name)
        cls_obj = getattr(mod_obj, attr_name, None)
    except (ImportError, AttributeError, TypeError, ValueError, OSError):
        _EXTERNAL_MEMBERS_MEMO[target_sym] = frozenset()
        return frozenset()
    if not isinstance(cls_obj, type):
        _EXTERNAL_MEMBERS_MEMO[target_sym] = frozenset()
        return frozenset()
    combined: set[str] = set(_safe_external_attr_set(cls_obj))
    for anc in cls_obj.__mro__:
        combined.update(_safe_external_attr_set(anc))
    frozen = frozenset(combined)
    _EXTERNAL_MEMBERS_MEMO[target_sym] = frozen
    return frozen


def _resolve_static_class_graph_fault_tolerant(
    declarations: Mapping[str, StaticClassDeclaration],
    *,
    base_resolver: Mapping[tuple[str, str], str],
    external_mros: Mapping[str, Sequence[str]],
    external_registration_bases: frozenset[str] = frozenset(),
) -> tuple[dict[str, StaticResolvedClass], frozenset[str]]:
    try:
        return (
            resolve_static_class_graph(
                declarations,
                base_resolver=base_resolver,
                external_mros=external_mros,
                external_registration_bases=external_registration_bases,
            ),
            frozenset(),
        )
    except InconsistentC3MroError:
        sanitized = dict(declarations)
        culprits: set[str] = set()
        for _ in range(min(len(sanitized), 64)):
            try:
                return (
                    resolve_static_class_graph(
                        sanitized,
                        base_resolver=base_resolver,
                        external_mros=external_mros,
                        external_registration_bases=external_registration_bases,
                    ),
                    frozenset(culprits),
                )
            except InconsistentC3MroError as exc:
                msg = str(exc)
                culprit = ""
                if "'" in msg:
                    parts = msg.split("'")
                    for candidate in parts[1::2]:
                        if candidate in sanitized and sanitized[candidate].base_exprs:
                            culprit = candidate
                            break
                if not culprit:
                    break
                culprits.add(culprit)
                sanitized[culprit] = replace(sanitized[culprit], base_exprs=())
        return (
            resolve_static_class_graph(
                {q: replace(d, base_exprs=()) for q, d in sanitized.items()},
                base_resolver={},
                external_mros={},
            ),
            frozenset(sanitized),
        )


def _default_disk_cache_dir() -> Path:
    explicit = os.environ.get("NRA_CACHE_HOME")
    if explicit:
        return Path(explicit) / "program-graph"
    xdg = os.environ.get("XDG_CACHE_HOME")
    if xdg:
        return Path(xdg) / "nominal-refactor-advisor" / "program-graph"
    return Path.home() / ".cache" / "nominal-refactor-advisor" / "program-graph"


def _repo_cache_shard_path(repo_root: Path, cache_dir: Path | None) -> Path | None:
    resolved_root = repo_root.resolve()
    if cache_dir is None:
        root_str = str(resolved_root)
        if root_str.startswith("/tmp/") or "pytest-of-" in root_str:
            return None
        base_dir = _default_disk_cache_dir()
    else:
        base_dir = cache_dir.resolve()
    pi_ver = "0.7.2"
    key = f"{_CACHE_SCHEMA_VERSION}:{pi_ver}:{resolved_root}"
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
    return base_dir / f"repo_{digest}.pkl"


def _load_repo_disk_shard(
    shard_path: Path | None,
) -> dict[str, tuple[int, int, str, ParsedModule]]:
    if shard_path is None or not shard_path.is_file():
        return {}
    try:
        with shard_path.open("rb") as fh:
            loaded = pickle.load(fh)
        if isinstance(loaded, dict):
            return loaded
    except (
        OSError,
        EOFError,
        pickle.UnpicklingError,
        AttributeError,
        ImportError,
        TypeError,
        ValueError,
    ):
        return {}
    return {}


def _save_repo_disk_shard(
    shard_path: Path | None,
    entries: dict[str, tuple[int, int, str, ParsedModule]],
) -> None:
    if shard_path is None or not entries:
        return
    try:
        shard_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = shard_path.with_suffix(f".{os.getpid()}.tmp")
        with tmp.open("wb") as fh:
            pickle.dump(entries, fh, protocol=pickle.HIGHEST_PROTOCOL)
        tmp.replace(shard_path)
    except OSError:
        return


def _infer_module_name(root: Path, file_path: Path) -> tuple[str, bool]:
    rel = file_path.relative_to(root) if file_path.is_relative_to(root) else Path(file_path.name)
    parts = list(rel.with_suffix("").parts)
    if parts and parts[0] == "src" and len(parts) > 1:
        parts = parts[1:]
    is_init = bool(parts) and parts[-1] == "__init__"
    if is_init:
        parts = parts[:-1]
    mod_name = ".".join(parts) if parts else root.name.replace("-", "_")
    return mod_name, is_init


def _is_importable_dotted_module(dotted: str) -> bool:
    return bool(dotted) and all(part.isidentifier() for part in dotted.split("."))


def _is_test_rel_path(rel_path: str) -> bool:
    parts = Path(rel_path).parts
    if any(
        p
        in (
            "tests",
            "test",
            "testing",
            "benchmarks",
            "fixtures",
            "examples",
            "docs",
            "validation",
        )
        or "-" in p
        for p in parts[:-1]
    ):
        return True
    stem = Path(rel_path).stem
    return stem.startswith("test_") or stem.endswith("_test") or stem == "conftest"


def _parse_module_source(
    repo_root: Path,
    resolved_path: Path,
    source: str,
    *,
    is_writable: bool,
) -> ParsedModule | None:
    resolved_root = repo_root.resolve()
    rel_path = (
        str(resolved_path.relative_to(resolved_root))
        if resolved_path.is_relative_to(resolved_root)
        else str(resolved_path)
    )
    mod_name, is_init = _infer_module_name(resolved_root, resolved_path)
    is_test = _is_test_rel_path(rel_path)

    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None

    decls = extract_module_class_declarations(tree, module_name=mod_name)
    bindings = extract_module_import_bindings(tree, module_name=mod_name, is_package_init=is_init)
    deep = _ModuleDeepIndexer(module_name=mod_name, is_package_init=is_init)
    deep.visit(tree)

    return ParsedModule(
        path=resolved_path,
        repo_root=resolved_root,
        rel_path=rel_path,
        module_name=mod_name,
        is_package_init=is_init,
        is_writable=is_writable,
        is_test=is_test,
        source=source,
        line_count=len(source.splitlines()),
        declarations=decls,
        import_bindings=bindings,
        imported_modules=frozenset(deep.imported_modules),
        top_level_imported_modules=frozenset(deep.top_level_imported_modules),
        import_lines=dict(deep.import_lines),
        has_star_import=deep.has_star_import,
        explicit_all=frozenset(deep.explicit_all),
        has_explicit_all=deep.has_explicit_all,
        functions=tuple(deep.functions),
        name_uses={k: tuple(v) for k, v in deep.name_uses.items()},
        non_base_name_uses={k: tuple(v) for k, v in deep.non_base_name_uses.items()},
        type_annotation_uses={k: tuple(v) for k, v in deep.type_annotation_uses.items()},
        qualified_uses={k: tuple(v) for k, v in deep.qualified_uses.items()},
        non_base_qualified_uses={k: tuple(v) for k, v in deep.non_base_qualified_uses.items()},
        symbol_use_owners={k: frozenset(v) for k, v in deep.symbol_use_owners.items()},
        singleton_bindings=dict(deep.singleton_bindings),
        attribute_reads={k: tuple(v) for k, v in deep.attribute_reads.items()},
        attribute_writes={k: tuple(v) for k, v in deep.attribute_writes.items()},
        typed_attributes=tuple(deep.typed_attributes),
        class_instance_attrs={k: frozenset(v) for k, v in deep.class_instance_attrs.items()},
        nominal_admissions=frozenset(deep.nominal_admissions),
        type_switches=tuple(deep.type_switches),
        pattern_sites=tuple(deep.pattern_sites),
        type_test_uses={k: tuple(v) for k, v in deep.type_test_uses.items()},
    )


def _with_writable_flag(pm: ParsedModule, is_writable: bool) -> ParsedModule:
    return pm if pm.is_writable == is_writable else replace(pm, is_writable=is_writable)


def _parse_repo_files_cached(
    repo_root: Path,
    files: Sequence[Path],
    *,
    is_writable: bool,
    source_overrides: Mapping[Path, str],
    use_cache: bool,
    cache_dir: Path | None,
) -> tuple[list[ParsedModule], int, int]:
    resolved_root = repo_root.resolve()
    shard_path = _repo_cache_shard_path(resolved_root, cache_dir) if use_cache else None
    disk_shard = _load_repo_disk_shard(shard_path) if use_cache else {}
    updated_shard = dict(disk_shard)
    dirty_shard = False
    hits = 0
    misses = 0
    modules: list[ParsedModule] = []

    for fp in files:
        resolved_fp = fp.resolve()
        if resolved_fp in source_overrides:
            override_src = source_overrides[resolved_fp]
            if not override_src:
                continue
            pm = _parse_module_source(
                resolved_root, resolved_fp, override_src, is_writable=is_writable
            )
            if pm is not None:
                modules.append(pm)
            misses += 1
            continue

        try:
            st = resolved_fp.stat()
        except OSError:
            continue
        mod_name, _ = _infer_module_name(resolved_root, resolved_fp)
        mem_key = (str(resolved_fp), st.st_mtime_ns, st.st_size, mod_name)
        if use_cache and mem_key in _PARSED_MODULE_CACHE:
            hits += 1
            modules.append(_with_writable_flag(_PARSED_MODULE_CACHE[mem_key], is_writable))
            continue

        disk_entry = disk_shard.get(str(resolved_fp)) if use_cache else None
        if (
            disk_entry is not None
            and disk_entry[0] == st.st_mtime_ns
            and disk_entry[1] == st.st_size
            and disk_entry[2] == mod_name
        ):
            cached_pm = disk_entry[3]
            _PARSED_MODULE_CACHE[mem_key] = cached_pm
            hits += 1
            modules.append(_with_writable_flag(cached_pm, is_writable))
            continue

        try:
            source = resolved_fp.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        pm = _parse_module_source(resolved_root, resolved_fp, source, is_writable=is_writable)
        if pm is None:
            continue
        misses += 1
        if use_cache:
            _PARSED_MODULE_CACHE[mem_key] = pm
            updated_shard[str(resolved_fp)] = (st.st_mtime_ns, st.st_size, mod_name, pm)
            dirty_shard = True
        modules.append(pm)

    if use_cache and dirty_shard:
        _save_repo_disk_shard(shard_path, updated_shard)
    return modules, hits, misses


def _discover_python_files(root: Path, subtrees: Sequence[Path] = ()) -> list[Path]:
    if root.is_file() and root.suffix == ".py":
        return [root.resolve()]
    targets = list(subtrees) if subtrees else [root]
    found: list[Path] = []
    seen: set[Path] = set()
    for target in targets:
        resolved_t = target.resolve()
        if resolved_t.is_file() and resolved_t.suffix == ".py":
            if resolved_t not in seen:
                seen.add(resolved_t)
                found.append(resolved_t)
            continue
        if not resolved_t.is_dir():
            continue
        for p in sorted(resolved_t.rglob("*.py")):
            rel_parts = p.relative_to(resolved_t).parts[:-1]
            if any(part in _EXCLUDED_DIR_NAMES or part.startswith(".") for part in rel_parts):
                continue
            rp = p.resolve()
            if rp not in seen:
                seen.add(rp)
                found.append(rp)
    return found


def _infer_repo_root(target: Path) -> Path:
    cur = target.resolve()
    if cur.is_file():
        cur = cur.parent
    for anc in (cur, *cur.parents):
        if (anc / "pyproject.toml").is_file() or (anc / ".git").exists():
            return anc
    return cur


class ProgramGraph:
    """Single canonical multi-repo Python declaration, MRO, reference, and Rung-5 gap graph."""

    def __init__(
        self,
        *,
        primary_root: Path,
        modules: Sequence[ParsedModule],
        strata: Sequence[StratumSpec],
        sibling_roots: Sequence[Path] = (),
        mutate_siblings: bool = False,
        cache_hits: int = 0,
        cache_misses: int = 0,
        load_seconds: float = 0.0,
    ) -> None:
        self.primary_root = primary_root.resolve()
        self.sibling_roots: tuple[Path, ...] = tuple(r.resolve() for r in sibling_roots)
        self.mutate_siblings = mutate_siblings
        self.cache_hits = cache_hits
        self.cache_misses = cache_misses
        self.load_seconds = load_seconds
        self.modules: tuple[ParsedModule, ...] = tuple(modules)
        self.strata: tuple[StratumSpec, ...] = tuple(strata)
        self.modules_by_name: dict[str, ParsedModule] = {m.module_name: m for m in self.modules}
        self.modules_by_path: dict[Path, ParsedModule] = {m.path: m for m in self.modules}

        self.declarations: dict[str, StaticClassDeclaration] = {}
        self.class_module: dict[str, ParsedModule] = {}
        self.classes_by_short_name: dict[str, list[str]] = defaultdict(list)
        self.functions_by_qualname: dict[str, tuple[ParsedModule, FunctionFact]] = {}
        self.functions_by_short_name: dict[str, list[tuple[ParsedModule, FunctionFact]]] = (
            defaultdict(list)
        )
        for mod in self.modules:
            for decl in mod.declarations:
                self.declarations[decl.qualname] = decl
                self.class_module[decl.qualname] = mod
                self.classes_by_short_name[decl.simple_name].append(decl.qualname)
            for fn in mod.functions:
                self.functions_by_qualname[fn.qualname] = (mod, fn)
                self.functions_by_short_name[fn.name].append((mod, fn))

        self._external_mros: dict[str, tuple[str, ...]]
        self._external_reg_bases: frozenset[str]
        self._external_mros, self._external_reg_bases = _discover_external_mros(
            self.modules, frozenset(self.declarations), primary_root=self.primary_root
        )
        base_resolver = self._build_base_resolver()
        self.resolved_classes, self.preexisting_c3_culprits = (
            _resolve_static_class_graph_fault_tolerant(
                self.declarations,
                base_resolver=base_resolver,
                external_mros=self._external_mros,
            external_registration_bases=self._external_reg_bases,
            )
        )

        self.direct_subclasses_of: dict[str, list[str]] = defaultdict(list)
        self.subclasses_of: dict[str, list[str]] = defaultdict(list)
        for qual, rcls in self.resolved_classes.items():
            for base_q in rcls.resolved_bases:
                self.direct_subclasses_of[base_q].append(qual)
            for anc_q in rcls.mro[1:]:
                if anc_q != "object":
                    self.subclasses_of[anc_q].append(qual)

        self.global_name_use_counts: dict[str, int] = defaultdict(int)
        self.global_non_base_use_counts: dict[str, int] = defaultdict(int)
        self.prod_name_use_counts: dict[str, int] = defaultdict(int)
        self.qual_use_counts: dict[str, int] = defaultdict(int)
        self.qual_non_base_use_counts: dict[str, int] = defaultdict(int)
        self.qual_external_type_ann_counts: dict[str, int] = defaultdict(int)
        self.qual_type_test_counts: dict[str, int] = defaultdict(int)
        self.qual_prod_owners: dict[str, set[str]] = defaultdict(set)
        self.qual_prod_modules: dict[str, set[str]] = defaultdict(set)
        self.queried_registry_receivers: set[str] = set()
        self.subclasses_enumerated_roots: set[str] = set()
        self.global_registry_attr_reads: set[str] = set()
        self.cross_module_imported_symbols: set[str] = set()
        self.global_nominal_admissions: set[str] = set()
        self.public_reexports: set[str] = set()

        for mod in self.modules:
            local_explicit_spans: dict[str, tuple[int, int]] = {
                d.qualname: (d.lineno, d.end_lineno)
                for d in mod.declarations
                if not d.form.is_dynamic
            }
            for name, lines in mod.name_uses.items():
                self.global_name_use_counts[name] += len(lines)
                if not mod.is_test:
                    self.prod_name_use_counts[name] += len(lines)
                self._credit_symbol_uses(
                    mod, name, lines, local_explicit_spans, self.qual_use_counts
                )
            for name, lines in mod.non_base_name_uses.items():
                self.global_non_base_use_counts[name] += len(lines)
                self._credit_symbol_uses(
                    mod,
                    name,
                    lines,
                    local_explicit_spans,
                    self.qual_non_base_use_counts,
                )
            for q_expr, lines in mod.qualified_uses.items():
                self._credit_symbol_uses(
                    mod, q_expr, lines, local_explicit_spans, self.qual_use_counts
                )
            for q_expr, lines in mod.non_base_qualified_uses.items():
                self._credit_symbol_uses(
                    mod,
                    q_expr,
                    lines,
                    local_explicit_spans,
                    self.qual_non_base_use_counts,
                )
            for ann_expr, lines in mod.type_annotation_uses.items():
                self._credit_symbol_uses(
                    mod,
                    ann_expr,
                    lines,
                    local_explicit_spans,
                    self.qual_external_type_ann_counts,
                )
            for tt_expr, lines in mod.type_test_uses.items():
                self._credit_symbol_uses(
                    mod,
                    tt_expr,
                    lines,
                    local_explicit_spans,
                    self.qual_type_test_counts,
                )
            for reg_attr in mod.attribute_reads:
                if reg_attr in _REGISTRY_QUERY_ATTRS:
                    self.global_registry_attr_reads.add(reg_attr)
            for t_site in mod.typed_attributes:
                if (
                    not t_site.is_write
                    and t_site.attr_name in _REGISTRY_QUERY_ATTRS
                    and t_site.receiver_type
                ):
                    rq = self.resolve_symbol(mod.module_name, t_site.receiver_type)
                    if rq in self.declarations:
                        self.queried_registry_receivers.add(rq)
                        if t_site.attr_name == "__subclasses__":
                            self.subclasses_enumerated_roots.add(rq)
            for decl_item in mod.declarations:
                for mem_item in decl_item.members:
                    if isinstance(mem_item, MethodMember) and mem_item.handled_types:
                        for raw_ht in mem_item.handled_types:
                            resolved_ht = self.resolve_symbol(mod.module_name, raw_ht)
                            if resolved_ht in self.declarations:
                                self.global_nominal_admissions.add(resolved_ht)
            for cls_disp_site in mod.sites_of_kind("cls_nominal_dispatch"):
                root_disp_q = cls_disp_site.owner_symbol
                if root_disp_q in self.declarations:
                    self.global_nominal_admissions.add(root_disp_q)
                    self.global_nominal_admissions.update(self.subclasses_of.get(root_disp_q, ()))

            if not mod.is_test:
                # Expand module-local singleton bindings `CONST = Helper()` to consumers of `CONST`
                expanded_bind_owners: dict[str, set[str]] = {}
                for b_name in mod.singleton_bindings:
                    expanded_bind_owners[b_name] = {
                        o for o in mod.symbol_use_owners.get(b_name, ()) if o != f"bind:{b_name}"
                    }
                for raw_sym, owners in mod.symbol_use_owners.items():
                    resolved_sym = self.resolve_symbol(mod.module_name, raw_sym)
                    if resolved_sym not in self.declarations:
                        continue
                    self.qual_prod_modules[resolved_sym].add(mod.module_name)
                    for owner in owners:
                        if owner == f"cls:{resolved_sym}":
                            continue
                        if owner.startswith("bind:"):
                            b_lhs = owner.removeprefix("bind:")
                            sub_owners = expanded_bind_owners.get(b_lhs, set())
                            if sub_owners:
                                self.qual_prod_owners[resolved_sym].update(sub_owners)
                            else:
                                self.qual_prod_owners[resolved_sym].add(f"mod:{mod.module_name}")
                        else:
                            self.qual_prod_owners[resolved_sym].add(owner)

            for raw_adm in mod.nominal_admissions:
                resolved_adm = self.resolve_symbol(mod.module_name, raw_adm)
                if resolved_adm in self.declarations:
                    self.global_nominal_admissions.add(resolved_adm)
                else:
                    short_adm = _short_name(raw_adm)
                    cands = self.classes_by_short_name.get(short_adm, ())
                    if len(cands) == 1:
                        self.global_nominal_admissions.add(cands[0])
                    elif mod.has_star_import and cands:
                        self.global_nominal_admissions.update(cands)

            for bound_target in mod.import_bindings.values():
                self.cross_module_imported_symbols.add(bound_target)
            if mod.is_package_init:
                for local_sym, target_sym in mod.import_bindings.items():
                    if not mod.has_explicit_all or local_sym in mod.explicit_all:
                        resolved_exp = self._follow_reexports(target_sym)
                        if (
                            resolved_exp in self.declarations
                            or resolved_exp in self.functions_by_qualname
                        ):
                            self.public_reexports.add(resolved_exp)
                if mod.has_explicit_all:
                    for sym in mod.explicit_all:
                        cand = f"{mod.module_name}.{sym}"
                        if cand in self.declarations or cand in self.functions_by_qualname:
                            self.public_reexports.add(cand)

        bare_val_set: set[str] = set()
        for mod_item in self.modules:
            for bsite in mod_item.sites_of_kind("bare_value_ref"):
                resolved_b = self.resolve_symbol(mod_item.module_name, bsite.primary_name)
                if resolved_b in self.declarations:
                    bare_val_set.add(resolved_b)
        self.bare_class_value_refs: frozenset[str] = frozenset(bare_val_set)
        self._family_member_cache: dict[str, frozenset[str]] = {}
        self._behavioral_cache: dict[str, bool] = {}
        self._live_reg_root_cache: dict[str, bool] = {}
        self._top_import_reach_cache: dict[str, frozenset[str]] = {}
        self._baseline_quotient_violations_cache: frozenset[str] | None = None
        self._genuine_reg_cache: dict[str, bool] = {}
        self._ledger_cache: RemovableClassLedger | None = None

    def stratum_of(self, dotted_module: str) -> StratumSpec | None:
        return StratumSpec.find_stratum(self.strata, dotted_module)

    def can_module_import_top_level(self, src_module: str, dst_module: str) -> bool:
        """Return True when ``src_module`` can top-level import ``dst_module`` without cycle or stratum violation."""
        if src_module == dst_module:
            return True
        if self.top_level_import_reaches(dst_module, src_module):
            return False
        s_src = self.stratum_of(src_module)
        s_dst = self.stratum_of(dst_module)
        return not (
            s_src is not None
            and s_dst is not None
            and s_src.name != s_dst.name
            and s_dst.name not in s_src.allows
        )

    def top_level_import_reaches(self, src_module: str, dst_module: str) -> bool:
        """Return True when ``src_module`` can reach ``dst_module`` via module-load-time imports."""
        if src_module == dst_module:
            return True
        cached = self._top_import_reach_cache.get(src_module)
        if cached is None:
            visited: set[str] = set()
            queue: deque[str] = deque([src_module])
            while queue:
                cur = queue.popleft()
                cur_mod = self.modules_by_name.get(cur)
                if cur_mod is None:
                    continue
                for imp in cur_mod.top_level_imported_modules:
                    if imp in self.modules_by_name and imp != cur and imp not in visited:
                        visited.add(imp)
                        queue.append(imp)
            cached = frozenset(visited)
            self._top_import_reach_cache[src_module] = cached
        return dst_module in cached

    def _credit_symbol_uses(
        self,
        mod: ParsedModule,
        raw_expr: str,
        lines: tuple[int, ...],
        local_explicit_spans: Mapping[str, tuple[int, int]],
        dest: dict[str, int],
    ) -> None:
        resolved = self.resolve_symbol(mod.module_name, raw_expr)
        if resolved in self.declarations:
            span = local_explicit_spans.get(resolved)
            if span is not None:
                lo, hi = span
                cnt = sum(1 for ln in lines if not (lo <= ln <= hi))
            else:
                cnt = len(lines)
            if cnt > 0:
                dest[resolved] += cnt
            return
        short = _short_name(raw_expr)
        cands = self.classes_by_short_name.get(short, ())
        if not cands:
            return
        if mod.has_star_import:
            for c_qual in cands:
                dest[c_qual] += len(lines)
            return
        if "." not in raw_expr and short not in mod.import_bindings:
            for c_qual in cands:
                if self.class_module[c_qual].module_name in mod.imported_modules:
                    dest[c_qual] += len(lines)

    @classmethod
    def build(
        cls,
        target: Path,
        *,
        subtrees: Sequence[Path] = (),
        sibling_roots: Sequence[Path] = (),
        include_tests: bool = True,
        mutate_siblings: bool = False,
        use_cache: bool = True,
        cache_dir: Path | None = None,
        source_overrides: Mapping[Path, str] = {},
    ) -> ProgramGraph:
        t0 = time.perf_counter()
        primary_root = _infer_repo_root(target)
        scan_subtrees: list[Path] = []
        if subtrees:
            scan_subtrees = [p.resolve() for p in subtrees]
        elif target.resolve() != primary_root:
            scan_subtrees = [target.resolve()]

        resolved_overrides = {p.resolve(): src for p, src in source_overrides.items()}
        primary_files = _discover_python_files(primary_root, scan_subtrees)
        primary_mods, hits, misses = _parse_repo_files_cached(
            primary_root,
            primary_files,
            is_writable=True,
            source_overrides=resolved_overrides,
            use_cache=use_cache,
            cache_dir=cache_dir,
        )
        parsed_modules: list[ParsedModule] = [
            pm for pm in primary_mods if include_tests or not pm.is_test
        ]
        seen_paths = {m.path for m in parsed_modules}

        resolved_sib_roots: list[Path] = []
        for sib in sibling_roots:
            sib_root = _infer_repo_root(sib)
            resolved_sib_roots.append(sib_root)
            sib_sub = [sib.resolve()] if sib.resolve() != sib_root else ()
            sib_files = [
                fp
                for fp in _discover_python_files(sib_root, sib_sub)
                if fp.resolve() not in seen_paths
            ]
            sib_mods, s_hits, s_misses = _parse_repo_files_cached(
                sib_root,
                sib_files,
                is_writable=mutate_siblings,
                source_overrides=resolved_overrides,
                use_cache=use_cache,
                cache_dir=cache_dir,
            )
            hits += s_hits
            misses += s_misses
            for pm in sib_mods:
                if (include_tests and mutate_siblings) or not pm.is_test:
                    parsed_modules.append(pm)
                    seen_paths.add(pm.path)

        strata = StratumSpec.load_from_pyproject(primary_root)
        elapsed = time.perf_counter() - t0
        return cls(
            primary_root=primary_root,
            modules=parsed_modules,
            strata=strata,
            sibling_roots=resolved_sib_roots,
            mutate_siblings=mutate_siblings,
            cache_hits=hits,
            cache_misses=misses,
            load_seconds=elapsed,
        )

    def owning_repo_root(self, file_path: Path) -> Path:
        resolved = file_path.resolve()
        existing = self.modules_by_path.get(resolved)
        if existing is not None:
            return existing.repo_root
        best = self.primary_root
        best_len = -1
        for candidate in (self.primary_root, *self.sibling_roots):
            if resolved.is_relative_to(candidate) and len(str(candidate)) > best_len:
                best = candidate
                best_len = len(str(candidate))
        return best

    def dotted_module_for_path(self, file_path: Path) -> tuple[str, bool, Path]:
        owner = self.owning_repo_root(file_path)
        mod_name, is_init = _infer_module_name(owner, file_path.resolve())
        return mod_name, is_init, owner

    def with_file_overrides(self, overrides: Mapping[Path, str]) -> ProgramGraph:
        resolved_overrides = {p.resolve(): src for p, src in overrides.items()}
        updated: list[ParsedModule] = []
        seen_paths: set[Path] = set()
        for mod in self.modules:
            seen_paths.add(mod.path)
            if mod.path in resolved_overrides:
                new_src = resolved_overrides[mod.path]
                if not new_src:
                    continue
                pm = _parse_module_source(
                    mod.repo_root, mod.path, new_src, is_writable=mod.is_writable
                )
                if pm is not None:
                    updated.append(pm)
            else:
                updated.append(mod)
        for path, new_src in resolved_overrides.items():
            if path not in seen_paths and new_src:
                owner = self.owning_repo_root(path)
                writable = owner == self.primary_root or self.mutate_siblings
                pm = _parse_module_source(owner, path, new_src, is_writable=writable)
                if pm is not None:
                    updated.append(pm)
        return ProgramGraph(
            primary_root=self.primary_root,
            modules=updated,
            strata=self.strata,
            sibling_roots=self.sibling_roots,
            mutate_siblings=self.mutate_siblings,
        )

    def resolve_classes_with_overrides(
        self,
        overrides: Mapping[Path, str],
    ) -> tuple[dict[str, StaticClassDeclaration], dict[str, StaticResolvedClass]]:
        """Fast MRO/class-resolution oracle pass skipping ``_ModuleDeepIndexer`` on unchanged files."""
        resolved_overrides = {p.resolve(): src for p, src in overrides.items()}
        decls_by_qual: dict[str, StaticClassDeclaration] = {}
        mod_decls: list[tuple[str, tuple[StaticClassDeclaration, ...]]] = []
        bindings_by_mod: dict[str, Mapping[str, str]] = {}
        classes_by_short: dict[str, list[str]] = defaultdict(list)
        seen_paths: set[Path] = set()

        for mod in self.modules:
            seen_paths.add(mod.path)
            if mod.path in resolved_overrides:
                new_src = resolved_overrides[mod.path]
                if not new_src:
                    continue
                d_seq, b_map = _extract_decl_and_imports_cached(
                    new_src,
                    module_name=mod.module_name,
                    is_package_init=mod.is_package_init,
                )
            else:
                d_seq = mod.declarations
                b_map = mod.import_bindings
            bindings_by_mod[mod.module_name] = b_map
            mod_decls.append((mod.module_name, d_seq))
            for d in d_seq:
                decls_by_qual[d.qualname] = d
                classes_by_short[d.simple_name].append(d.qualname)

        for path, new_src in resolved_overrides.items():
            if path not in seen_paths and new_src:
                mod_name, is_init, _ = self.dotted_module_for_path(path)
                d_seq, b_map = _extract_decl_and_imports_cached(
                    new_src,
                    module_name=mod_name,
                    is_package_init=is_init,
                )
                bindings_by_mod[mod_name] = b_map
                mod_decls.append((mod_name, d_seq))
                for d in d_seq:
                    decls_by_qual[d.qualname] = d
                    classes_by_short[d.simple_name].append(d.qualname)

        def _follow(sym: str) -> str:
            cur = sym
            seen: set[str] = set()
            while cur not in seen and cur not in decls_by_qual and "." in cur:
                seen.add(cur)
                m_part, a_part = cur.rsplit(".", 1)
                b_map = bindings_by_mod.get(m_part)
                if b_map is None or a_part not in b_map:
                    break
                cur = b_map[a_part]
            return cur

        def _resolve_sym(m_name: str, raw_expr: str) -> str:
            clean = raw_expr.split("[", 1)[0].strip()
            if not clean:
                return ""
            if clean in decls_by_qual:
                return clean
            local_c = f"{m_name}.{clean}"
            if local_c in decls_by_qual:
                return local_c
            b_map = bindings_by_mod.get(m_name)
            if b_map is not None:
                if clean in b_map:
                    return _follow(b_map[clean])
                if "." in clean:
                    head, rest = clean.split(".", 1)
                    if head in b_map:
                        return _follow(f"{b_map[head]}.{rest}")
            followed = _follow(clean)
            if followed in decls_by_qual or "." in clean:
                return followed
            cands = classes_by_short.get(_short_name(clean), ())
            return cands[0] if len(cands) == 1 else followed

        resolver: dict[tuple[str, str], str] = {}
        for m_name, d_seq in mod_decls:
            for d in d_seq:
                for b_expr in d.base_exprs:
                    stripped = b_expr.split("[", 1)[0].strip()
                    res = _resolve_sym(m_name, stripped)
                    if res:
                        resolver[(m_name, stripped)] = res

        if self.preexisting_c3_culprits:
            for c_q in self.preexisting_c3_culprits:
                if c_q in decls_by_qual:
                    decls_by_qual[c_q] = replace(decls_by_qual[c_q], base_exprs=())
        resolved_map = resolve_static_class_graph(
            decls_by_qual,
            base_resolver=resolver,
            external_mros=self._external_mros,
            external_registration_bases=self._external_reg_bases,
        )
        return decls_by_qual, resolved_map

    def baseline_quotient_violations(self) -> frozenset[str]:
        if self._baseline_quotient_violations_cache is None:
            self._baseline_quotient_violations_cache = frozenset(
                verify_class_quotient_soundness(self.resolved_classes, self.resolved_classes)
            )
        return self._baseline_quotient_violations_cache

    def _follow_reexports(self, symbol: str) -> str:
        cur = symbol
        seen: set[str] = set()
        while cur not in seen and cur not in self.declarations and "." in cur:
            seen.add(cur)
            mod_part, attr_part = cur.rsplit(".", 1)
            if mod_part not in self.modules_by_name:
                break
            mod = self.modules_by_name[mod_part]
            if attr_part in mod.import_bindings:
                cur = mod.import_bindings[attr_part]
            else:
                break
        return cur

    def resolve_symbol(self, module_name: str, raw_expr: str) -> str:
        clean = raw_expr.split("[", 1)[0].strip()
        if not clean:
            return ""
        if clean in self.declarations:
            return clean
        local_cand = f"{module_name}.{clean}"
        if local_cand in self.declarations:
            return local_cand
        mod = self.modules_by_name.get(module_name)
        if mod is not None:
            if clean in mod.import_bindings:
                return self._follow_reexports(mod.import_bindings[clean])
            if "." in clean:
                parts = clean.split(".")
                for split_at in range(len(parts) - 1, 0, -1):
                    prefix = ".".join(parts[:split_at])
                    if prefix in mod.import_bindings:
                        suffix = ".".join(parts[split_at:])
                        return self._follow_reexports(f"{mod.import_bindings[prefix]}.{suffix}")
        followed = self._follow_reexports(clean)
        if followed in self.declarations or "." in clean:
            return followed
        short = _short_name(clean)
        candidates = self.classes_by_short_name.get(short, ())
        return candidates[0] if len(candidates) == 1 else followed

    def _build_base_resolver(self) -> dict[tuple[str, str], str]:
        resolver: dict[tuple[str, str], str] = {}
        for mod in self.modules:
            for decl in mod.declarations:
                for b_expr in decl.base_exprs:
                    stripped = b_expr.split("[", 1)[0].strip()
                    resolved = self.resolve_symbol(mod.module_name, stripped)
                    if resolved:
                        resolver[(mod.module_name, stripped)] = resolved
        return resolver

    @staticmethod
    def default_cache_dir() -> Path:
        """Return the shared XDG/home cache directory for ProgramGraph shards."""
        xdg_raw = os.environ.get("XDG_CACHE_HOME", "").strip()
        base = Path(xdg_raw).expanduser() if xdg_raw else (Path.home() / ".cache")
        return (base / "nominal-refactor-advisor").resolve()

    def shortest_top_level_import_path(
        self,
        src_module: str,
        target_modules: AbstractSet[str],
    ) -> tuple[str, ...]:
        """Return shortest module-load-time import chain from ``src_module`` to any target (or top-level root), else ``()``."""
        if src_module in target_modules or src_module.split(".", 1)[0] in target_modules:
            return (src_module,)
        parents: dict[str, str | None] = {src_module: None}
        queue: deque[str] = deque([src_module])
        while queue:
            cur = queue.popleft()
            cur_mod = self.modules_by_name.get(cur)
            if cur_mod is None:
                continue
            for imp in sorted(cur_mod.top_level_imported_modules):
                root_pkg = imp.split(".", 1)[0]
                if imp in target_modules or root_pkg in target_modules:
                    chain: list[str] = [imp]
                    node: str | None = cur
                    while node is not None:
                        chain.append(node)
                        node = parents[node]
                    chain.reverse()
                    return tuple(chain)
                if imp in self.modules_by_name and imp not in parents:
                    parents[imp] = cur
                    queue.append(imp)
        return ()

    def class_has_dynamic_metaclass_getattr(self, qualname: str) -> bool:
        """Return True if ``qualname`` or an MRO ancestor uses a metaclass with ``__getattr__``."""
        rcls = self.resolved_classes.get(qualname)
        if rcls is None:
            return False
        for anc in rcls.mro:
            anc_decl = self.declarations.get(anc)
            if anc_decl is None or not anc_decl.explicit_metaclass:
                continue
            anc_mod = self.class_module[anc]
            meta_q = self.resolve_symbol(anc_mod.module_name, anc_decl.explicit_metaclass)
            meta_rcls = self.resolved_classes.get(meta_q)
            if meta_rcls is not None:
                for m_anc in meta_rcls.mro:
                    m_decl = self.declarations.get(m_anc)
                    if m_decl is not None and (
                        "__getattr__" in m_decl.member_map()
                        or "__getattribute__" in m_decl.member_map()
                    ):
                        return True
            elif _short_name(anc_decl.explicit_metaclass) not in (
                "ABCMeta",
                "AutoRegisterMeta",
                "EnumMeta",
                "EnumType",
                "type",
            ):
                return True
        return False

    def is_first_party_class(self, qualname: str) -> bool:
        return qualname in self.declarations

    def is_writable_prod_class(self, qualname: str) -> bool:
        mod = self.class_module.get(qualname)
        return mod is not None and mod.is_writable and not mod.is_test

    def has_closed_first_party_mro(self, qualname: str) -> bool:
        rcls = self.resolved_classes.get(qualname)
        if rcls is None:
            return False
        for anc in rcls.mro:
            if anc in self.declarations:
                anc_decl = self.declarations[anc]
                anc_mod = self.class_module[anc]
                for raw_b in anc_decl.base_exprs:
                    resolved_b = self.resolve_symbol(anc_mod.module_name, raw_b)
                    if (
                        resolved_b not in self.declarations
                        and resolved_b not in _ALLOWED_CLOSED_EXTERNAL_ANCESTORS
                        and _short_name(raw_b) not in _CLOSED_EXTERNAL_SHORT_NAMES
                        and _short_name(resolved_b) not in _CLOSED_EXTERNAL_SHORT_NAMES
                    ):
                        return False
                continue
            if (
                anc in _ALLOWED_CLOSED_EXTERNAL_ANCESTORS
                or _short_name(anc) in _CLOSED_EXTERNAL_SHORT_NAMES
            ):
                continue
            return False
        return True

    def has_closed_first_party_family(self, qualname: str) -> bool:
        """Return True when ``qualname`` and all its subclasses have closed first-party MROs."""
        if not self.has_closed_first_party_mro(qualname):
            return False
        return all(
            self.has_closed_first_party_mro(sub_q) for sub_q in self.subclasses_of.get(qualname, ())
        )

    def family_declared_members(self, qualname: str) -> frozenset[str]:
        cached = self._family_member_cache.get(qualname)
        if cached is not None:
            return cached
        rcls = self.resolved_classes.get(qualname)
        if rcls is None:
            return frozenset()
        related: set[str] = set(rcls.mro)
        for sub_q in self.subclasses_of.get(qualname, ()):
            sub_rcls = self.resolved_classes.get(sub_q)
            if sub_rcls is not None:
                related.update(sub_rcls.mro)
            else:
                related.add(sub_q)
        members: set[str] = set(_BUILTIN_OR_META_ATTRS)
        for cls_q in related:
            decl = self.declarations.get(cls_q)
            if decl is not None:
                for m in decl.members:
                    members.add(m.name)
                for s_name in decl.slots_layout.slot_names:
                    members.add(s_name)
            else:
                members.update(_lookup_external_class_members(cls_q))
            c_mod = self.class_module.get(cls_q)
            if c_mod is not None:
                members.update(c_mod.class_instance_attrs.get(cls_q, ()))
        frozen = frozenset(members)
        self._family_member_cache[qualname] = frozen
        return frozen

    def is_exception_lineage(self, qualname: str) -> bool:
        rcls = self.resolved_classes.get(qualname)
        if rcls is None:
            return _short_name(qualname) in _EXCEPTION_ROOT_SHORT_NAMES
        return any(_short_name(anc) in _EXCEPTION_ROOT_SHORT_NAMES for anc in rcls.mro)

    def has_behavioral_computation(self, qualname: str) -> bool:
        cached = self._behavioral_cache.get(qualname)
        if cached is not None:
            return cached
        decl = self.declarations.get(qualname)
        if decl is None:
            return False
        result = any(
            isinstance(m, MethodMember) and not is_zero_arg_constant_method(m) for m in decl.members
        )
        self._behavioral_cache[qualname] = result
        return result

    def has_direct_nominal_type_test(self, qualname: str) -> bool:
        return qualname in self.global_nominal_admissions

    def _has_external_domain_registry_base(self, qualname: str) -> bool:
        rcls = self.resolved_classes.get(qualname)
        if rcls is None:
            return False
        for anc in rcls.mro[1:]:
            if anc in self.declarations:
                continue
            short = _short_name(anc)
            if short in _PASSIVE_ANCESTOR_SHORT_NAMES or short in _EXCEPTION_ROOT_SHORT_NAMES:
                continue
            return True
        return False

    def _decl_opts_out_of_registration(self, decl: StaticClassDeclaration) -> bool:
        kw_map = dict(decl.class_keywords)
        return (
            kw_map.get("register") == "False"
            or kw_map.get("abstract") == "True"
            or kw_map.get("declared_name") == "None"
        )

    def has_genuine_registration_contract(self, qualname: str) -> bool:
        cached = self._genuine_reg_cache.get(qualname)
        if cached is not None:
            return cached
        rcls = self.resolved_classes.get(qualname)
        if rcls is None:
            return False
        if any(
            k not in _NON_DOMAIN_CLASS_KEYWORDS
            for anc in rcls.mro
            if anc in self.declarations
            for k, _ in self.declarations[anc].class_keywords
        ):
            self._genuine_reg_cache[qualname] = True
            return True
        if not rcls.has_registration_contract:
            self._genuine_reg_cache[qualname] = False
            return False
        genuine = False
        for reason in rcls.registration_reasons:
            if reason.startswith("init_subclass(") or "__init_subclass__" in reason:
                for anc in rcls.mro:
                    anc_decl = self.declarations.get(anc)
                    if anc_decl is None:
                        continue
                    hook_m = anc_decl.member_map().get("__init_subclass__")
                    if isinstance(hook_m, MethodMember) and _init_subclass_performs_registration(
                        hook_m
                    ):
                        genuine = True
                        break
            else:
                genuine = True
            if genuine:
                break
        self._genuine_reg_cache[qualname] = genuine
        return genuine

    def is_cargo_cult_declared_family_root(self, qualname: str) -> bool:
        """Paper 1 §3.3 & §6.7: DeclaredFamily/AutoRegisterMeta root with <=1 child & 0 registry consumers."""
        if not self.is_writable_prod_class(qualname) or qualname in self.public_reexports:
            return False
        decl = self.declarations[qualname]
        directly_declares_registry = any(
            _short_name(b) in ("DeclaredFamily", "AutoRegisterMeta") for b in decl.base_exprs
        ) or _short_name(decl.explicit_metaclass) in (
            "DeclaredFamily",
            "AutoRegisterMeta",
        )
        if not directly_declares_registry:
            return False
        descendants = self.subclasses_of.get(qualname, ())
        concrete_descendants = [
            sub_q
            for sub_q in descendants
            if not self._decl_opts_out_of_registration(self.declarations[sub_q])
            and not (
                self.resolved_classes[sub_q].uses_abc_meta
                and self.resolved_classes[sub_q].effective_abstract_methods
            )
        ]
        if len(concrete_descendants) >= 2:
            return False
        has_domain_kw = any(k not in _NON_DOMAIN_CLASS_KEYWORDS for k, _ in decl.class_keywords)
        if len(concrete_descendants) == 1 and has_domain_kw:
            child_q = concrete_descendants[0]
            if (
                self.qual_non_base_use_counts.get(qualname, 0) > 0
                or self.qual_non_base_use_counts.get(child_q, 0) > 0
                or child_q in self.public_reexports
            ):
                return False
        family_nodes = (qualname, *descendants)
        if any(node in self.queried_registry_receivers for node in family_nodes):
            return False
        for node in family_nodes:
            n_decl = self.declarations.get(node)
            if n_decl is not None:
                hook_m = n_decl.member_map().get("__init_subclass__")
                if isinstance(hook_m, MethodMember) and _init_subclass_performs_registration(
                    hook_m
                ):
                    return False
        c_mod = self.class_module[qualname]
        return not any(attr in c_mod.attribute_reads for attr in _REGISTRY_QUERY_ATTRS)

    def is_live_registration_tree(self, qualname: str) -> bool:
        rcls = self.resolved_classes.get(qualname)
        if rcls is None:
            return False
        has_kw_hook = any(
            k not in _NON_DOMAIN_CLASS_KEYWORDS
            for anc in rcls.mro
            if anc in self.declarations
            for k, _ in self.declarations[anc].class_keywords
        )
        if not self.has_genuine_registration_contract(qualname) and not has_kw_hook:
            return False
        if self._has_external_domain_registry_base(qualname):
            return True
        fp_reg_ancs = [
            anc
            for anc in reversed(rcls.mro)
            if anc in self.declarations
            and (
                self.has_genuine_registration_contract(anc)
                or any(
                    k not in _NON_DOMAIN_CLASS_KEYWORDS
                    for k, _ in self.declarations[anc].class_keywords
                )
            )
        ]
        root_q = fp_reg_ancs[0] if fp_reg_ancs else qualname
        if self.is_cargo_cult_declared_family_root(root_q):
            return False
        cached = self._live_reg_root_cache.get(root_q)
        if cached is not None:
            return cached
        tree_nodes = (root_q, *self.subclasses_of.get(root_q, ()))
        is_live = any(
            node in self.public_reexports or self.qual_non_base_use_counts.get(node, 0) > 0
            for node in tree_nodes
        )
        self._live_reg_root_cache[root_q] = is_live
        return is_live

    def is_live_registered_plugin(
        self,
        qualname: str,
        dead_subclasses: frozenset[str] = frozenset(),
    ) -> bool:
        rcls = self.resolved_classes.get(qualname)
        if rcls is None:
            return False
        decl = rcls.declaration
        if [c for c in self.direct_subclasses_of.get(qualname, ()) if c not in dead_subclasses]:
            return False
        if self._decl_opts_out_of_registration(decl):
            return False
        if any(_short_name(b) == "ABC" for b in decl.base_exprs) or (
            rcls.uses_abc_meta and rcls.effective_abstract_methods
        ):
            return False
        if any(k == "affix" for k, _ in decl.class_keywords):
            return False
        has_kw_hook = any(
            k not in _NON_DOMAIN_CLASS_KEYWORDS
            for anc in rcls.mro
            if anc in self.declarations
            for k, _ in self.declarations[anc].class_keywords
        )
        if has_kw_hook and self._has_external_domain_registry_base(qualname):
            return True
        if not self.has_genuine_registration_contract(qualname) and not has_kw_hook:
            return False
        return self.is_live_registration_tree(qualname)

    def is_subclasses_enumerated_member(
        self,
        qualname: str,
        dead_ancestors: frozenset[str] = frozenset(),
    ) -> bool:
        rcls = self.resolved_classes.get(qualname)
        if rcls is None:
            return False
        if qualname in self.subclasses_enumerated_roots and self.subclasses_of.get(qualname):
            return True
        return any(
            anc in self.subclasses_enumerated_roots and anc not in dead_ancestors
            for anc in rcls.mro[1:]
        )

    def has_nominal_identity_obligation(self, qualname: str) -> bool:
        rcls = self.resolved_classes.get(qualname)
        if rcls is None:
            return True
        if qualname in self.public_reexports or self.has_direct_nominal_type_test(qualname):
            return True
        if self.is_subclasses_enumerated_member(qualname):
            return True
        if any(
            k not in _NON_DOMAIN_CLASS_KEYWORDS for k, _ in rcls.declaration.class_keywords
        ) and (
            self.is_live_registration_tree(qualname)
            or bool(self.direct_subclasses_of.get(qualname))
        ):
            return True
        if self.is_exception_lineage(qualname) and (
            len(self.subclasses_of.get(qualname, ())) >= 1
            or self.qual_use_counts.get(qualname, 0) > 0
        ):
            return True
        return self.is_live_registered_plugin(qualname)

    def find_classes_matching(self, query: str) -> tuple[str, ...]:
        if query in self.declarations:
            return (query,)
        if query in self.classes_by_short_name:
            return tuple(sorted(self.classes_by_short_name[query]))
        suffix = f".{query}"
        return tuple(sorted(q for q in self.declarations if q.endswith(suffix)))

    def find_functions_matching(self, query: str) -> tuple[tuple[ParsedModule, FunctionFact], ...]:
        if query in self.functions_by_qualname:
            return (self.functions_by_qualname[query],)
        if query in self.functions_by_short_name:
            return tuple(self.functions_by_short_name[query])
        suffix = f".{query}"
        return tuple(
            pair for q, pair in sorted(self.functions_by_qualname.items()) if q.endswith(suffix)
        )

    def _member_capability_key(self, member: StaticMemberDeclaration) -> CapabilityKey | None:
        if member.name in _DUNDER_SKIP_FACTORING:
            return None
        lines: list[str] = []
        member.emit_lines(lines)
        rendered = "\n".join(lines)
        if isinstance(member, MethodMember):
            if member.is_abstract:
                return None
            body_lines = [
                ln.strip()
                for ln in member.source_text.splitlines()[1:]
                if ln.strip() and not ln.strip().startswith(("'", '"'))
            ]
            if len(body_lines) <= 1 and (not body_lines or body_lines[0] in _TRIVIAL_METHOD_BODIES):
                return None
        return CapabilityKey(
            name=member.name,
            member_kind=type(member).__name__,
            body_digest=member.body_digest,
            line_count=max(len(lines), 1),
            rendered_source=rendered,
        )

    def compute_dead_classes(self) -> tuple[str, ...]:
        dead: list[str] = []
        dead_set: set[str] = set()
        changed = True
        while changed:
            changed = False
            for qual in sorted(self.resolved_classes):
                if qual in dead_set or not self.is_writable_prod_class(qual):
                    continue
                if [c for c in self.direct_subclasses_of.get(qual, ()) if c not in dead_set]:
                    continue
                if self.qual_non_base_use_counts.get(qual, 0) > 0:
                    continue
                if qual in self.public_reexports or self.has_direct_nominal_type_test(qual):
                    continue
                if self.is_live_registered_plugin(qual, frozenset(dead_set)):
                    continue
                if self.is_subclasses_enumerated_member(qual, frozenset(dead_set)):
                    continue
                dead_set.add(qual)
                dead.append(qual)
                changed = True
        return tuple(dead)

    def compute_quotient_equivalence_groups(
        self,
        excluded: frozenset[str] = frozenset(),
    ) -> tuple[ClassCompressionCluster, ...]:
        buckets: dict[tuple[object, ...], list[str]] = defaultdict(list)
        for qual, rcls in sorted(self.resolved_classes.items()):
            if qual in excluded or not self.is_writable_prod_class(qual):
                continue
            decl = rcls.declaration
            if not decl.members and not rcls.resolved_bases:
                continue
            if [c for c in self.direct_subclasses_of.get(qual, ()) if c not in excluded]:
                continue
            if self.has_direct_nominal_type_test(qual) or self.is_exception_lineage(qual):
                continue
            if any(k not in ("metaclass", "register") for k, _ in decl.class_keywords):
                continue
            c_mod = self.class_module[qual]
            if not _is_importable_dotted_module(c_mod.module_name):
                continue
            if decl.qualname != f"{c_mod.module_name}.{decl.simple_name}":
                continue
            has_non_object_base = bool(rcls.resolved_bases) and rcls.resolved_bases != ("object",)
            has_generic_base = any(_short_name(b) == "Generic" for b in decl.base_exprs)
            reg_disc = (
                decl.simple_name
                if (
                    has_non_object_base
                    or has_generic_base
                    or self.is_live_registered_plugin(qual)
                    or (rcls.has_registration_contract and self.is_live_registration_tree(qual))
                )
                else ""
            )
            dc_sig = (
                decl.dataclass_policy.is_dataclass,
                decl.dataclass_policy.frozen,
                decl.dataclass_policy.slots,
                decl.dataclass_policy.kw_only,
                decl.dataclass_policy.order,
            )
            slots_sig = (decl.slots_layout.is_slotted, decl.slots_layout.slot_names)
            mem_sig = tuple((m.name, type(m).__name__, m.body_digest) for m in decl.members)
            key = (
                rcls.resolved_bases,
                decl.explicit_metaclass,
                decl.class_keywords,
                dc_sig,
                slots_sig,
                mem_sig,
                reg_disc,
            )
            buckets[key].append(qual)

        clusters: list[ClassCompressionCluster] = []
        for members in buckets.values():
            if len(members) < 2:
                continue
            ordered = sorted(
                members,
                key=lambda q: (
                    -(1 if q in self.public_reexports else 0),
                    -self.qual_use_counts.get(q, 0),
                    q,
                ),
            )
            canonical = ordered[0]
            dups = tuple(q for q in ordered[1:] if q not in self.public_reexports)
            if not dups:
                continue
            rem_loc = sum(
                max(self.declarations[d].end_lineno - self.declarations[d].lineno + 1, 2)
                for d in dups
            )
            clusters.append(
                ClassCompressionCluster(
                    tier="duplicate",
                    subkind="extensional_equivalence",
                    anchor_qualname=canonical,
                    auxiliary_names=(),
                    member_qualnames=tuple(ordered),
                    removable_qualnames=dups,
                    removable_loc=rem_loc,
                )
            )
        clusters.sort(
            key=lambda c: (
                -len(c.removable_qualnames),
                -c.removable_loc,
                c.anchor_qualname,
            )
        )
        return tuple(clusters)

    def is_uninstantiated_single_consumer(
        self,
        qual: str,
        child_q: str,
    ) -> bool:
        """Paper 1 Prop. 4.23(2) & Thm. 4.8: 1-child base with 0 instantiations/runtime value uses."""
        rcls = self.resolved_classes.get(qual)
        child_rcls = self.resolved_classes.get(child_q)
        if rcls is None or child_rcls is None:
            return False
        decl = rcls.declaration
        if (
            qual in self.public_reexports
            or self.is_exception_lineage(qual)
            or any(k not in _NON_DOMAIN_CLASS_KEYWORDS for k, _ in decl.class_keywords)
        ):
            return False
        non_base = self.qual_non_base_use_counts.get(qual, 0)
        if non_base == 0:
            return not self.has_direct_nominal_type_test(qual)
        pure_type_uses = self.qual_external_type_ann_counts.get(
            qual, 0
        ) + self.qual_type_test_counts.get(qual, 0)
        return non_base == pure_type_uses

    def compute_single_consumer_collapses(
        self,
        excluded: frozenset[str] = frozenset(),
    ) -> tuple[tuple[str, str], ...]:
        pairs: list[tuple[str, str]] = []
        for qual, rcls in sorted(self.resolved_classes.items()):
            if qual in excluded or not self.is_writable_prod_class(qual):
                continue
            all_direct_children = self.direct_subclasses_of.get(qual, ())
            if len(all_direct_children) != 1:
                continue
            child_q = all_direct_children[0]
            if child_q in excluded or not self.is_writable_prod_class(child_q):
                continue
            if not self.is_uninstantiated_single_consumer(qual, child_q):
                continue
            decl = rcls.declaration
            child_rcls = self.resolved_classes[child_q]
            child_decl = child_rcls.declaration
            p_mod = self.class_module[qual]
            c_mod = self.class_module[child_q]
            if (
                decl.qualname != f"{p_mod.module_name}.{decl.simple_name}"
                or child_decl.qualname != f"{c_mod.module_name}.{child_decl.simple_name}"
            ):
                continue
            if (
                not rcls.uses_abc_meta
                and child_rcls.uses_abc_meta
                and any(isinstance(m, MethodMember) and m.is_abstract for m in decl.members)
            ):
                continue
            has_instance_fields = any(
                isinstance(m, FieldMember) and "ClassVar" not in m.annotation for m in decl.members
            )
            if has_instance_fields and decl.dataclass_policy != child_decl.dataclass_policy:
                continue
            if child_decl.form.is_dynamic and (decl.members or len(decl.base_exprs) > 1):
                continue
            if (
                p_mod.module_name != c_mod.module_name
                and self.qual_non_base_use_counts.get(qual, 0) > 0
            ):
                blocked_by_dag = False
                for ref_m in self.modules:
                    if not ref_m.is_writable or ref_m.module_name == c_mod.module_name:
                        continue
                    if ref_m.module_name == p_mod.module_name:
                        uses_outside = any(
                            ln < max(decl.lineno - 2, 1) or ln > decl.end_lineno
                            for ln in p_mod.name_uses.get(decl.simple_name, ())
                        )
                    else:
                        uses_outside = decl.simple_name in ref_m.import_bindings or any(
                            self._follow_reexports(bt) == qual
                            for bt in ref_m.import_bindings.values()
                        )
                    if uses_outside and not self.can_module_import_top_level(
                        ref_m.module_name, c_mod.module_name
                    ):
                        blocked_by_dag = True
                        break
                if blocked_by_dag:
                    continue
            pairs.append((qual, child_q))
        return tuple(pairs)

    def compute_empty_multi_child_combiners(
        self,
        excluded: frozenset[str] = frozenset(),
    ) -> tuple[ClassCompressionCluster, ...]:
        """Unreferenced empty intermediate base-combiner/tier classes with >=2 writable subclasses."""
        clusters: list[ClassCompressionCluster] = []
        for qual, rcls in sorted(self.resolved_classes.items()):
            if qual in excluded or not self.is_writable_prod_class(qual):
                continue
            decl = rcls.declaration
            if decl.form.is_dynamic or decl.explicit_metaclass:
                continue
            if any(k not in _NON_DOMAIN_CLASS_KEYWORDS for k, _ in decl.class_keywords):
                continue
            non_slot_members = [m for m in decl.members if m.name != "__slots__"]
            if non_slot_members:
                continue
            c_mod = self.class_module[qual]
            if c_mod.class_instance_attrs.get(qual):
                continue
            non_obj_bases = [
                b.strip() for b in decl.base_exprs if b.strip() and b.strip() != "object"
            ]
            if not non_obj_bases:
                continue
            if not any(
                _short_name(b) not in _PASSIVE_ANCESTOR_SHORT_NAMES for b in non_obj_bases
            ) or any(
                _short_name(b) in ("AutoRegisterMeta", "DeclaredFamily") for b in non_obj_bases
            ):
                continue
            if (
                qual in self.public_reexports
                or self.is_exception_lineage(qual)
                or self.has_direct_nominal_type_test(qual)
                or qual in self.queried_registry_receivers
                or self.qual_non_base_use_counts.get(qual, 0) > 0
            ):
                continue
            live_children = sorted(
                c for c in self.direct_subclasses_of.get(qual, ()) if c not in excluded
            )
            if len(live_children) < 2:
                continue
            # Paper 1 Fig. 7 (p. 18): preserve declared multi-parent combinations whenShared(B1..Bk) saves header edges (k * n > k + n)
            k_bases = len(non_obj_bases)
            n_kids = len(live_children)
            if k_bases >= 2 and (k_bases * n_kids > k_bases + n_kids):
                continue
            if not all(
                self.is_writable_prod_class(c) and not self.declarations[c].form.is_dynamic
                for c in live_children
            ):
                continue
            if decl.dataclass_policy.is_dataclass and not all(
                self.declarations[c].dataclass_policy == decl.dataclass_policy
                for c in live_children
            ):
                continue
            rem_loc = max(decl.end_lineno - decl.lineno + 1, 2)
            clusters.append(
                ClassCompressionCluster(
                    tier="single_consumer",
                    subkind="empty_multi_child_combiner",
                    anchor_qualname=live_children[0],
                    auxiliary_names=tuple(live_children),
                    member_qualnames=(qual, *live_children),
                    removable_qualnames=(qual,),
                    removable_loc=rem_loc,
                )
            )
        return tuple(clusters)

    def _is_active_behavioral_or_queried_plugin(self, qual: str) -> bool:
        decl = self.declarations.get(qual)
        if decl is None or decl.form.is_dynamic or not self.is_live_registered_plugin(qual):
            return False
        rcls = self.resolved_classes[qual]
        fp_ancs = [anc for anc in rcls.mro[1:] if anc in self.declarations]
        if any(
            anc in self.queried_registry_receivers or self.has_behavioral_computation(anc)
            for anc in fp_ancs
        ):
            return True
        for parent_q in rcls.resolved_bases:
            if any(
                self.has_behavioral_computation(sib)
                for sib in self.direct_subclasses_of.get(parent_q, ())
                if sib != qual
            ):
                return True
        return bool(
            self.global_registry_attr_reads
            & {
                "member_named",
                "member_or_default",
                "member_selected",
                "recorded_member",
                "members_with",
            }
        ) and any(_short_name(anc) in ("DeclaredFamily", "FamilyMember") for anc in rcls.mro[1:])

    def _is_zero_computation_leaf_candidate(
        self,
        qual: str,
        excluded: frozenset[str],
    ) -> bool:
        if qual in excluded or not self.is_writable_prod_class(qual):
            return False
        if [c for c in self.direct_subclasses_of.get(qual, ()) if c not in excluded]:
            return False
        if (
            qual in self.public_reexports
            or self.is_exception_lineage(qual)
            or self.has_direct_nominal_type_test(qual)
            or self.is_subclasses_enumerated_member(qual)
            or self.qual_external_type_ann_counts.get(qual, 0) > 0
        ):
            return False
        decl = self.declarations[qual]
        if any(k not in ("metaclass", "register") for k, _ in decl.class_keywords):
            return False
        if self.has_behavioral_computation(qual):
            return False
        return not any(isinstance(m, FieldMember) and not m.has_default for m in decl.members)

    def compute_cartesian_product_clusters(
        self,
        excluded: frozenset[str] = frozenset(),
    ) -> tuple[ClassCompressionCluster, ...]:
        clusters: list[ClassCompressionCluster] = []
        claimed: set[str] = set()

        def _is_affixed_or_queried_nominal_plugin(q_cand: str) -> bool:
            rc = self.resolved_classes[q_cand]
            if self._has_external_domain_registry_base(q_cand):
                return True
            if any(_short_name(a) in ("BaseModel", "WireModel") for a in rc.mro):
                return True
            if not self.is_live_registered_plugin(q_cand):
                return False
            return any(
                anc in self.queried_registry_receivers
                or self.qual_external_type_ann_counts.get(anc, 0) > 0
                or any(
                    k not in _NON_DOMAIN_CLASS_KEYWORDS
                    for k, _ in self.declarations[anc].class_keywords
                )
                for anc in rc.mro[1:]
                if anc in self.declarations
            )

        multi_leaves: dict[str, tuple[str, ...]] = {}
        base_to_leaves: dict[str, list[str]] = defaultdict(list)
        for qual, rcls in sorted(self.resolved_classes.items()):
            if (
                not self._is_zero_computation_leaf_candidate(qual, excluded)
                or qual in self.public_reexports
                or bool(rcls.declaration.members)
                or _is_affixed_or_queried_nominal_plugin(qual)
            ):
                continue
            fp_bases = tuple(b for b in rcls.resolved_bases if b in self.declarations)
            if len(fp_bases) >= 2:
                multi_leaves[qual] = fp_bases
                for b_q in fp_bases:
                    base_to_leaves[b_q].append(qual)

        visited_leaves: set[str] = set()
        for seed_q in sorted(multi_leaves):
            if seed_q in visited_leaves:
                continue
            comp_leaves: list[str] = []
            comp_bases: set[str] = set()
            q_bfs: deque[str] = deque([seed_q])
            visited_leaves.add(seed_q)
            while q_bfs:
                cur_l = q_bfs.popleft()
                comp_leaves.append(cur_l)
                for b_q in multi_leaves[cur_l]:
                    comp_bases.add(b_q)
                    for nxt_l in base_to_leaves[b_q]:
                        if nxt_l not in visited_leaves:
                            visited_leaves.add(nxt_l)
                            q_bfs.append(nxt_l)
            reused_axes = [
                b_q
                for b_q in sorted(comp_bases)
                if sum(1 for l_q in comp_leaves if b_q in multi_leaves[l_q]) >= 2
            ]
            if len(comp_leaves) < 4 or len(reused_axes) < 4:
                continue
            reused_set = frozenset(reused_axes)
            leaf_axes = {l_q: frozenset(multi_leaves[l_q]) & reused_set for l_q in comp_leaves}
            rect_leaves: set[str] = set()
            rect_axes: set[str] = set()
            for idx_x1, x1 in enumerate(reused_axes):
                for x2 in reused_axes[idx_x1 + 1 :]:
                    only_x1 = [
                        l_q
                        for l_q in comp_leaves
                        if x1 in leaf_axes[l_q] and x2 not in leaf_axes[l_q]
                    ]
                    only_x2 = [
                        l_q
                        for l_q in comp_leaves
                        if x2 in leaf_axes[l_q] and x1 not in leaf_axes[l_q]
                    ]
                    if len(only_x1) < 2 or len(only_x2) < 2:
                        continue
                    shared_ys = [
                        y_q
                        for y_q in reused_axes
                        if y_q not in (x1, x2)
                        and any(y_q in leaf_axes[l_q] for l_q in only_x1)
                        and any(y_q in leaf_axes[l_q] for l_q in only_x2)
                    ]
                    if len(shared_ys) < 2:
                        continue
                    for idx_y1, y1 in enumerate(shared_ys):
                        for y2 in shared_ys[idx_y1 + 1 :]:
                            c11 = [
                                l_q
                                for l_q in only_x1
                                if y1 in leaf_axes[l_q] and y2 not in leaf_axes[l_q]
                            ]
                            c12 = [
                                l_q
                                for l_q in only_x1
                                if y2 in leaf_axes[l_q] and y1 not in leaf_axes[l_q]
                            ]
                            c21 = [
                                l_q
                                for l_q in only_x2
                                if y1 in leaf_axes[l_q] and y2 not in leaf_axes[l_q]
                            ]
                            c22 = [
                                l_q
                                for l_q in only_x2
                                if y2 in leaf_axes[l_q] and y1 not in leaf_axes[l_q]
                            ]
                            if c11 and c12 and c21 and c22:
                                rect_leaves.update((*c11, *c12, *c21, *c22))
                                rect_axes.update((x1, x2, y1, y2))
            if len(rect_leaves) < 4:
                continue
            ordered_leaves = tuple(sorted(rect_leaves))
            ordered_axes = tuple(sorted(rect_axes))
            claimed.update(ordered_leaves)
            rem_loc = sum(
                max(self.declarations[q].end_lineno - self.declarations[q].lineno + 1, 1)
                for q in ordered_leaves
            )
            clusters.append(
                ClassCompressionCluster(
                    tier="cartesian",
                    subkind="multi_base_grid",
                    anchor_qualname=ordered_axes[0],
                    auxiliary_names=ordered_axes,
                    member_qualnames=ordered_leaves,
                    removable_qualnames=ordered_leaves,
                    removable_loc=rem_loc,
                )
            )

        delta_buckets: dict[tuple[tuple[str, str, str], ...], list[tuple[str, str]]] = defaultdict(
            list
        )
        for qual, rcls in sorted(self.resolved_classes.items()):
            if (
                qual in claimed
                or qual in self.public_reexports
                or not self._is_zero_computation_leaf_candidate(qual, excluded)
                or _is_affixed_or_queried_nominal_plugin(qual)
                or len(rcls.resolved_bases) != 1
            ):
                continue
            base_q = rcls.resolved_bases[0]
            if base_q not in self.declarations:
                continue
            decl = rcls.declaration
            if not decl.members:
                continue
            delta_sig = tuple(
                sorted((m.name, type(m).__name__, m.body_digest) for m in decl.members)
            )
            delta_buckets[delta_sig].append((qual, base_q))

        for delta_sig, entries in delta_buckets.items():
            distinct_bases = sorted({b_q for _, b_q in entries})
            if len(distinct_bases) < 2 or len(distinct_bases) * 2 < len(entries):
                continue
            ordered_leaves = tuple(sorted(q for q, _ in entries))
            rem_loc = sum(
                max(self.declarations[q].end_lineno - self.declarations[q].lineno + 1, 1)
                for q in ordered_leaves
            )
            clusters.append(
                ClassCompressionCluster(
                    tier="cartesian",
                    subkind="constant_delta_wrappers",
                    anchor_qualname=distinct_bases[0],
                    auxiliary_names=(
                        *tuple(f"delta:{item[0]}" for item in delta_sig),
                        *tuple(distinct_bases),
                    ),
                    member_qualnames=ordered_leaves,
                    removable_qualnames=ordered_leaves,
                    removable_loc=rem_loc,
                )
            )

        clusters.sort(
            key=lambda c: (
                -len(c.removable_qualnames),
                -c.removable_loc,
                c.member_qualnames[0],
            )
        )
        return tuple(clusters)

    def compute_data_leaf_families(
        self,
        excluded: frozenset[str] = frozenset(),
    ) -> tuple[ClassCompressionCluster, ...]:
        by_named_parent: dict[str, list[str]] = defaultdict(list)
        by_root_schema: dict[tuple[str, tuple[str, ...]], list[str]] = defaultdict(list)

        for qual, rcls in sorted(self.resolved_classes.items()):
            if (
                not self._is_zero_computation_leaf_candidate(qual, excluded)
                or self._is_active_behavioral_or_queried_plugin(qual)
                or len(rcls.resolved_bases) > 1
            ):
                continue
            if any(isinstance(m, MethodMember) for m in rcls.declaration.members):
                continue
            if not rcls.declaration.members and not rcls.declaration.form.is_dynamic:
                continue
            is_dc_lineage = any(
                self.declarations[a].dataclass_policy.is_dataclass
                for a in rcls.mro
                if a in self.declarations
            )
            if (
                not rcls.declaration.form.is_dynamic
                and not is_dc_lineage
                and bool(self.qual_prod_owners.get(qual))
            ):
                continue
            parent_q = rcls.resolved_bases[0] if rcls.resolved_bases else "object"
            decl = rcls.declaration
            if parent_q not in _GENERIC_ROOT_PARENTS and _short_name(parent_q) not in (
                "ABC",
                "DeclaredFamily",
                "AutoRegisterMeta",
                "object",
            ):
                by_named_parent[parent_q].append(qual)
            else:
                mod_name = self.class_module[qual].module_name
                m_keys = tuple(sorted(m.name for m in decl.members))
                by_root_schema[(mod_name, m_keys)].append(qual)

        clusters: list[ClassCompressionCluster] = []
        for parent_q, leaves in by_named_parent.items():
            if len(leaves) < 2:
                continue
            ordered = tuple(sorted(leaves))
            removable = ordered if parent_q in self.declarations else ordered[1:]
            if not removable:
                continue
            all_keys = tuple(
                sorted({m.name for q in ordered for m in self.declarations[q].members})
            )
            rem_loc = sum(
                max(self.declarations[q].end_lineno - self.declarations[q].lineno + 1, 1)
                for q in removable
            )
            clusters.append(
                ClassCompressionCluster(
                    tier="data_leaf",
                    subkind="named_parent",
                    anchor_qualname=parent_q,
                    auxiliary_names=all_keys,
                    member_qualnames=ordered,
                    removable_qualnames=removable,
                    removable_loc=rem_loc,
                )
            )

        for (mod_name, m_keys), leaves in by_root_schema.items():
            if len(leaves) < 2:
                continue
            if not m_keys and not all(self.declarations[q].form.is_dynamic for q in leaves):
                continue
            ordered = tuple(sorted(leaves))
            removable = ordered[1:]
            rem_loc = sum(
                max(self.declarations[q].end_lineno - self.declarations[q].lineno + 1, 1)
                for q in removable
            )
            clusters.append(
                ClassCompressionCluster(
                    tier="data_leaf",
                    subkind=f"root:{mod_name}",
                    anchor_qualname="object",
                    auxiliary_names=m_keys,
                    member_qualnames=ordered,
                    removable_qualnames=removable,
                    removable_loc=rem_loc,
                )
            )

        clusters.sort(
            key=lambda c: (
                -len(c.removable_qualnames),
                -c.removable_loc,
                c.anchor_qualname,
            )
        )
        return tuple(clusters)

    def _is_foldable_single_owner_slice(self, qual: str, host_q: str) -> bool:
        """Verify S in C/T has 1:1 host lifetime or intra-method local scope (not 1-to-N collection or independent value record)."""
        s_decl = self.declarations[qual]
        h_decl = self.declarations[host_q]
        h_mod = self.class_module[host_q]
        s_simple = s_decl.simple_name

        # Must not escape host's public method signatures or return annotations
        for fn in h_mod.functions:
            if fn.enclosing_class == host_q and not fn.name.startswith("_"):
                if s_simple in _extract_annotation_identifiers(fn.return_annotation):
                    return False
                if s_simple in fn.signature_text:
                    return False

        # Must not be stored in a 1-to-N collection field on host_q
        collection_prefixes = (
            "list[",
            "tuple[",
            "dict[",
            "set[",
            "frozenset[",
            "deque[",
            "Sequence[",
            "Mapping[",
            "MutableMapping[",
            "Iterable[",
            "Iterator[",
            "Collection[",
        )
        host_typed_fields = [
            m
            for m in h_decl.members
            if isinstance(m, FieldMember)
            and s_simple in _extract_annotation_identifiers(m.annotation)
        ]
        if len(host_typed_fields) > 1:
            return False
        if any(any(cp in m.annotation for cp in collection_prefixes) for m in host_typed_fields):
            return False

        try:
            h_tree = ast.parse(h_mod.source)
        except SyntaxError:
            return False
        h_cls: ast.ClassDef | None = None
        for node in ast.walk(h_tree):
            if (
                isinstance(node, ast.ClassDef)
                and node.name == h_decl.simple_name
                and node.lineno == h_decl.lineno
            ):
                h_cls = node
                break
        if h_cls is None:
            return False

        # Walk host class AST: reject loop/comprehension 1-to-N construction, returns/yields of S, or multi-field ownership
        loop_types = (
            ast.For,
            ast.AsyncFor,
            ast.While,
            ast.ListComp,
            ast.SetComp,
            ast.DictComp,
            ast.GeneratorExp,
        )
        self_store_attrs: set[str] = set()
        local_store_count = 0
        total_ctor_calls = 0

        def _walk_host(cur: ast.AST, in_loop: bool, in_method: str) -> bool:
            nonlocal local_store_count, total_ctor_calls
            next_loop = in_loop or isinstance(cur, loop_types)
            if isinstance(cur, ast.ClassDef) and cur is not h_cls:
                return True
            if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef)):
                in_method = cur.name
            if isinstance(cur, (ast.Return, ast.Yield, ast.YieldFrom)) and cur.value is not None:
                for sub in ast.walk(cur.value):
                    if isinstance(sub, ast.Call) and _short_callee_of(sub.func) == s_simple:
                        return False
            if isinstance(cur, ast.Call) and _short_callee_of(cur.func) == s_simple:
                if next_loop:
                    return False
                total_ctor_calls += 1
            if (
                isinstance(cur, (ast.Assign, ast.AnnAssign))
                and cur.value is not None
                and isinstance(cur.value, ast.Call)
                and _short_callee_of(cur.value.func) == s_simple
            ):
                targets = cur.targets if isinstance(cur, ast.Assign) else [cur.target]
                for tgt in targets:
                    if (
                        isinstance(tgt, ast.Attribute)
                        and isinstance(tgt.value, ast.Name)
                        and tgt.value.id == "self"
                    ):
                        if in_method not in ("__init__", "__post_init__"):
                            return False
                        self_store_attrs.add(tgt.attr)
                    elif isinstance(tgt, ast.Name) and in_method:
                        local_store_count += 1
                    else:
                        return False
            for child in ast.iter_child_nodes(cur):
                if not _walk_host(child, next_loop, in_method):
                    return False
            return True

        if not _walk_host(h_cls, False, ""):
            return False
        if total_ctor_calls == 0:
            return False
        # Sub-form (a): intra-method local carrier dataclass (0 methods, assigned only to local var(s), never stored on self)
        s_methods = [m for m in s_decl.members if isinstance(m, MethodMember)]
        if not s_methods and s_decl.dataclass_policy.is_dataclass:
            return not self_store_attrs and local_store_count == total_ctor_calls
        # Sub-form (b): 1:1 owned helper component stored on exactly 1 self.<attr> in __init__
        if len(self_store_attrs) == 1 and total_ctor_calls == 1 and local_store_count == 0:
            h_winners = set(self.resolved_classes[host_q].winner_map()) - {"object"}
            s_non_dunder = {
                m.name
                for m in s_decl.members
                if not (m.name.startswith("__") and m.name.endswith("__"))
            }
            return not bool(s_non_dunder & h_winners)
        return False

    def compute_single_owner_slice_clusters(
        self,
        excluded: frozenset[str] = frozenset(),
    ) -> tuple[ClassCompressionCluster, ...]:
        """Paper 1 Thm. 4.3 (e_H > 0), Prop. 4.19 & Fig. 10: stateless namespaces, S in C/T slices, and W(r: T) wrappers."""
        method_owner_counts: Counter[str] = Counter()
        for q_cand, r_cand in self.resolved_classes.items():
            if q_cand in excluded or not self.is_writable_prod_class(q_cand):
                continue
            for m_cand in r_cand.declaration.members:
                if isinstance(m_cand, MethodMember) and not m_cand.name.startswith("__"):
                    method_owner_counts[m_cand.name] += 1

        clusters: list[ClassCompressionCluster] = []
        for qual, rcls in sorted(self.resolved_classes.items()):
            if qual in excluded or not self.is_writable_prod_class(qual):
                continue
            if self.direct_subclasses_of.get(qual):
                continue
            c_mod_check = self.class_module[qual]
            if (
                rcls.declaration.qualname
                != f"{c_mod_check.module_name}.{rcls.declaration.simple_name}"
            ):
                continue
            if (
                qual in self.public_reexports
                or self.has_direct_nominal_type_test(qual)
                or self.is_exception_lineage(qual)
                or self.is_live_registered_plugin(qual)
            ):
                continue
            decl = rcls.declaration
            if any(
                m.name.startswith("visit_")
                or m.name in ("__get__", "__set__", "__set_name__", "__enter__", "__exit__")
                for m in decl.members
            ):
                continue
            c_mod = self.class_module[qual]
            rem_loc = max(decl.end_lineno - decl.lineno + 1, 2)

            # 4.6a: Zero-state procedure namespace class (0 instance fields, 0 self.<state> accesses, 0 bases, non-polymorphic methods)
            decl_methods = [m for m in decl.members if isinstance(m, MethodMember)]
            decl_consts = [
                m
                for m in decl.members
                if isinstance(m, AttributeMember)
                or (isinstance(m, FieldMember) and "ClassVar" in m.annotation and m.has_default)
            ]
            own_member_names = frozenset(m.name for m in decl.members)
            only_methods = (
                bool(decl_methods)
                and not decl.dataclass_policy.is_dataclass
                and len(decl_methods) + len(decl_consts) == len(decl.members)
            )
            has_dunder_method = any(
                m.name.startswith("__") and m.name.endswith("__") for m in decl_methods
            )
            has_inst_write = bool(c_mod.class_instance_attrs.get(qual))
            accesses_self_state = False
            if only_methods and not has_dunder_method and not has_inst_write:
                for m_item in decl_methods:
                    try:
                        m_tree = ast.parse(m_item.source_text)
                    except SyntaxError:
                        accesses_self_state = True
                        break
                    if any(
                        isinstance(sub, ast.Attribute)
                        and isinstance(sub.value, ast.Name)
                        and sub.value.id in ("self", "cls")
                        and sub.attr not in own_member_names
                        for sub in ast.walk(m_tree)
                    ):
                        accesses_self_state = True
                        break
            if (
                only_methods
                and not has_dunder_method
                and not has_inst_write
                and not accesses_self_state
                and qual not in self.bare_class_value_refs
                and (not rcls.resolved_bases or rcls.resolved_bases == ("object",))
                and all(method_owner_counts[m.name] == 1 for m in decl_methods)
            ):
                clusters.append(
                    ClassCompressionCluster(
                        tier="single_owner",
                        subkind="stateless_namespace",
                        anchor_qualname=c_mod.module_name,
                        auxiliary_names=(),
                        member_qualnames=(qual,),
                        removable_qualnames=(qual,),
                        removable_loc=rem_loc,
                    )
                )
                continue

            # 4.6b: Unique nominal class dominator S in C/T with 1:1 lifetime isomorphism (Paper 1 Thm. 4.6)
            owners = self.qual_prod_owners.get(qual, set())
            cls_owners = {
                o.removeprefix("cls:")
                for o in owners
                if o.startswith("cls:") and o.removeprefix("cls:") != qual
            }
            non_cls_owners = {o for o in owners if not o.startswith("cls:")}
            if (
                len(cls_owners) == 1
                and not non_cls_owners
                and not decl.form.is_dynamic
                and not decl.explicit_metaclass
                and not decl.class_keywords
                and (not rcls.resolved_bases or rcls.resolved_bases == ("object",))
                and all(
                    method_owner_counts[m.name] == 1
                    for m in decl_methods
                    if not m.name.startswith("__")
                )
            ):
                host_q = next(iter(cls_owners))
                if self.is_writable_prod_class(host_q) and self._is_foldable_single_owner_slice(
                    qual, host_q
                ):
                    clusters.append(
                        ClassCompressionCluster(
                            tier="single_owner",
                            subkind="single_owner_slice",
                            anchor_qualname=host_q,
                            auxiliary_names=(),
                            member_qualnames=(qual,),
                            removable_qualnames=(qual,),
                            removable_loc=rem_loc,
                        )
                    )
                    continue

            # 4.6c: Single-receiver ephemeral action wrapper W(r: T) ->> T (sole field r: T, zero extra state)
            own_fields = [m for m in decl.members if isinstance(m, FieldMember)]
            inst_attrs = c_mod.class_instance_attrs.get(qual, frozenset())
            if (
                self.has_behavioral_computation(qual)
                and self.qual_external_type_ann_counts.get(qual, 0) == 0
                and (not rcls.resolved_bases or rcls.resolved_bases == ("object",))
            ):
                fp_targets: set[str] = set()
                if len(own_fields) == 1 and not (inst_attrs - {own_fields[0].name}):
                    direct_ann = ""
                    try:
                        direct_ann = _single_nominal_annotation(
                            ast.parse(own_fields[0].annotation, mode="eval").body
                        )
                    except SyntaxError:
                        direct_ann = ""
                    if direct_ann:
                        resolved_t = self.resolve_symbol(c_mod.module_name, direct_ann)
                        if resolved_t != qual and self.is_writable_prod_class(resolved_t):
                            fp_targets.add(resolved_t)
                elif not own_fields and len(inst_attrs) <= 1:
                    init_m = decl.member_map().get("__init__")
                    if isinstance(init_m, MethodMember):
                        init_ast: ast.stmt | None = None
                        try:
                            init_ast = ast.parse(init_m.source_text).body[0]
                        except (SyntaxError, IndexError):
                            init_ast = None
                        if isinstance(init_ast, ast.FunctionDef) and len(init_ast.body) == 1:
                            pos_p = [*init_ast.args.posonlyargs, *init_ast.args.args]
                            st0 = init_ast.body[0]
                            is_pure_store = (
                                isinstance(st0, ast.Assign)
                                and len(st0.targets) == 1
                                and isinstance(st0.targets[0], ast.Attribute)
                                and isinstance(st0.targets[0].value, ast.Name)
                                and st0.targets[0].value.id == "self"
                                and isinstance(st0.value, ast.Name)
                            ) or (
                                isinstance(st0, ast.AnnAssign)
                                and isinstance(st0.target, ast.Attribute)
                                and isinstance(st0.target.value, ast.Name)
                                and st0.target.value.id == "self"
                                and isinstance(st0.value, ast.Name)
                            )
                            if (
                                is_pure_store
                                and len(pos_p) == 2
                                and pos_p[0].arg == "self"
                                and not init_ast.args.kwonlyargs
                                and not init_ast.args.vararg
                                and not init_ast.args.kwarg
                                and pos_p[1].annotation is not None
                            ):
                                direct_ann = _single_nominal_annotation(pos_p[1].annotation)
                                if direct_ann:
                                    resolved_t = self.resolve_symbol(c_mod.module_name, direct_ann)
                                    if resolved_t != qual and self.is_writable_prod_class(
                                        resolved_t
                                    ):
                                        fp_targets.add(resolved_t)
                if len(fp_targets) == 1:
                    target_q = next(iter(fp_targets))
                    clusters.append(
                        ClassCompressionCluster(
                            tier="single_owner",
                            subkind="single_receiver_wrapper",
                            anchor_qualname=target_q,
                            auxiliary_names=(),
                            member_qualnames=(qual,),
                            removable_qualnames=(qual,),
                            removable_loc=rem_loc,
                        )
                    )
        return tuple(clusters)

    def compute_semantic_mirror_matches(
        self,
        excluded: frozenset[str] = frozenset(),
    ) -> tuple[ClassCompressionCluster, ...]:
        clusters: list[ClassCompressionCluster] = []
        reported_mirrors: set[str] = set()
        first_party_all = set(self.declarations)

        # 1. Exact pure field-carrier clones (all arities >=1, zero magic caps)
        pure_buckets: dict[tuple[tuple[str, str], ...], list[str]] = defaultdict(list)
        for qual, rcls in sorted(self.resolved_classes.items()):
            if qual in excluded or not self.is_writable_prod_class(qual):
                continue
            decl = rcls.declaration
            if not decl.members or not all(isinstance(m, FieldMember) for m in decl.members):
                continue
            f_sig = tuple(
                sorted(
                    (m.name, _short_ann(m.annotation))
                    for m in decl.members
                    if isinstance(m, FieldMember) and not m.name.startswith("_")
                )
            )
            if f_sig:
                pure_buckets[f_sig].append(qual)

        for f_sig, holders in sorted(pure_buckets.items(), key=lambda kv: (-len(kv[1]), kv[0])):
            if len(holders) < 2:
                continue
            ordered = sorted(
                holders,
                key=lambda q: (
                    -len(self.subclasses_of.get(q, ())),
                    -self.qual_use_counts.get(q, 0),
                    q,
                ),
            )
            canon_q = ordered[0]
            rcls_canon = self.resolved_classes[canon_q]
            anc_canon = (set(rcls_canon.mro) & first_party_all) - {canon_q}
            f_names = tuple(n for n, _ in f_sig)
            for mirror_q in ordered[1:]:
                if mirror_q in reported_mirrors:
                    continue
                rcls_m = self.resolved_classes[mirror_q]
                if canon_q in rcls_m.mro or mirror_q in anc_canon:
                    continue
                common_ancs = set(rcls_m.mro) & anc_canon
                inherited_fields = {
                    (m.name, _short_ann(m.annotation))
                    for anc_q in common_ancs
                    for m in self.declarations[anc_q].members
                    if isinstance(m, FieldMember)
                }
                if set(f_sig) <= inherited_fields:
                    continue
                reported_mirrors.add(mirror_q)
                can_remove = (
                    mirror_q not in self.public_reexports
                    and not self.has_direct_nominal_type_test(mirror_q)
                    and not self.is_exception_lineage(mirror_q)
                )
                decl_m = rcls_m.declaration
                rem_loc = max(decl_m.end_lineno - decl_m.lineno + 1, len(f_sig))
                clusters.append(
                    ClassCompressionCluster(
                        tier="mirror",
                        subkind=f"{len(f_sig)}/{len(f_sig)}",
                        anchor_qualname=canon_q,
                        auxiliary_names=f_names,
                        member_qualnames=(mirror_q,),
                        removable_qualnames=(mirror_q,) if can_remove else (),
                        removable_loc=rem_loc,
                    )
                )

        # 2. General multi-field parallel DTO / record mirrors (zero holder-count ceiling!)
        field_sets: dict[str, frozenset[tuple[str, str]]] = {}
        inverted: dict[tuple[str, str], list[str]] = defaultdict(list)
        for qual, rcls in sorted(self.resolved_classes.items()):
            if (
                qual in excluded
                or qual in reported_mirrors
                or not self.is_writable_prod_class(qual)
            ):
                continue
            fset = frozenset(
                (m.name, _short_ann(m.annotation))
                for m in rcls.declaration.members
                if isinstance(m, FieldMember) and not m.name.startswith("_")
            )
            if len(fset) >= 2:
                field_sets[qual] = fset
                for pair in fset:
                    inverted[pair].append(qual)

        for qual in sorted(field_sets):
            if qual in reported_mirrors:
                continue
            fset = field_sets[qual]
            counts: Counter[str] = Counter()
            for pair in fset:
                for other_q in inverted[pair]:
                    if other_q > qual and other_q not in reported_mirrors:
                        counts[other_q] += 1

            rcls_a = self.resolved_classes[qual]
            anc_a = set(rcls_a.mro) & first_party_all
            for other_q, _ in counts.most_common():
                if other_q in reported_mirrors:
                    continue
                other_fset = field_sets[other_q]
                rcls_b = self.resolved_classes[other_q]
                anc_b = set(rcls_b.mro) & first_party_all
                if qual in anc_b or other_q in anc_a:
                    continue
                common_ancs = (anc_a & anc_b) - {qual, other_q}
                inherited_shared = {
                    (m.name, _short_ann(m.annotation))
                    for anc_q in common_ancs
                    for m in self.declarations[anc_q].members
                    if isinstance(m, FieldMember)
                }
                unfactored = (fset & other_fset) - inherited_shared
                shared_cnt = len(unfactored)
                smaller = min(len(fset), len(other_fset))
                larger = max(len(fset), len(other_fset))
                # Exact subset (shared_cnt == smaller and smaller >= 3) or at most 1 unshared extra field on >= 4-field DTOs
                is_exact_or_near_projection = (
                    shared_cnt == smaller and smaller >= 3 and smaller * 2 >= larger
                ) or (shared_cnt >= 4 and smaller - shared_cnt <= 1)
                if not is_exact_or_near_projection:
                    continue
                reported_mirrors.add(other_q)
                can_remove = (
                    other_fset <= fset
                    and not self.has_behavioral_computation(other_q)
                    and other_q not in self.public_reexports
                    and not self.has_direct_nominal_type_test(other_q)
                    and not self.direct_subclasses_of.get(other_q)
                )
                shared_names = tuple(sorted(n for n, _ in unfactored))
                clusters.append(
                    ClassCompressionCluster(
                        tier="mirror",
                        subkind=f"{shared_cnt}/{smaller}",
                        anchor_qualname=qual,
                        auxiliary_names=shared_names,
                        member_qualnames=(other_q,),
                        removable_qualnames=(other_q,) if can_remove else (),
                        removable_loc=shared_cnt,
                    )
                )

        return tuple(clusters)

    def compute_biclique_bundles(
        self,
        excluded: frozenset[str] = frozenset(),
    ) -> tuple[SharedCapabilityBundle, ...]:
        method_cap_to_classes: dict[CapabilityKey, set[str]] = defaultdict(set)
        field_cap_to_classes: dict[tuple[bool, CapabilityKey], set[str]] = defaultdict(set)
        tokens_by_qual: dict[str, tuple[str, ...]] = {}
        phrase_holder_counts: Counter[tuple[str, ...]] = Counter()

        for qual, decl in self.declarations.items():
            if not self.is_writable_prod_class(qual):
                continue
            toks = split_camel_phrase_tokens(decl.simple_name)
            tokens_by_qual[qual] = toks
            seen_ngrams: set[tuple[str, ...]] = set()
            max_span = min(4, len(toks))
            for i in range(len(toks)):
                for span in range(1, max_span + 1):
                    if i + span <= len(toks):
                        seen_ngrams.add(toks[i : i + span])
            for ng in seen_ngrams:
                phrase_holder_counts[ng] += 1

        for qual, rcls in self.resolved_classes.items():
            if qual in excluded or not self.is_writable_prod_class(qual):
                continue
            decl = rcls.declaration
            for m in decl.members:
                is_instance_dc_field = (
                    isinstance(m, FieldMember)
                    and "ClassVar" not in m.annotation
                    and decl.dataclass_policy.is_dataclass
                )
                if is_instance_dc_field and not decl.dataclass_policy.kw_only:
                    continue
                cap = self._member_capability_key(m)
                if cap is None:
                    continue
                if is_instance_dc_field:
                    field_cap_to_classes[(decl.dataclass_policy.frozen, cap)].add(qual)
                else:
                    method_cap_to_classes[cap].add(qual)

        unfactored_extents: dict[tuple[bool, frozenset[str]], list[CapabilityKey]] = defaultdict(
            list
        )
        for cap, holders in method_cap_to_classes.items():
            if len(holders) < 2:
                continue
            roots = {
                h
                for h in holders
                if not any(anc in holders and anc != h for anc in self.resolved_classes[h].mro[1:])
            }
            if len(roots) >= 2:
                unfactored_extents[(False, frozenset(roots))].append(cap)

        for (_is_frozen, cap), holders in field_cap_to_classes.items():
            if len(holders) < 2:
                continue
            roots = {
                h
                for h in holders
                if not any(anc in holders and anc != h for anc in self.resolved_classes[h].mro[1:])
            }
            if len(roots) >= 2:
                unfactored_extents[(True, frozenset(roots))].append(cap)

        if not unfactored_extents:
            return ()

        ordered_keys = sorted(
            unfactored_extents.keys(),
            key=lambda item: (int(item[0]), -len(item[1]), sorted(item[1])),
        )
        participating = frozenset().union(*(ext for _, ext in ordered_keys))

        # Construct RequiredRelation including real primary-lineage ancestor scopes that cross
        # any unfactored extent (Paper 1 Props. 4.1-4.2 & Thm. 4.3, zero heuristic counters).
        rel_extents: dict[str, frozenset[str]] = {}
        bundle_impl_keys: dict[tuple[bool, frozenset[str]], tuple[str, ...]] = {}
        max_bundle_caps = max(len(v) for v in unfactored_extents.values())
        for b_idx, key_pair in enumerate(ordered_keys):
            caps_sorted = tuple(sorted(unfactored_extents[key_pair], key=lambda c: c.name))
            impl_names = tuple(f"cap:{b_idx}:{c_idx}:{c.name}" for c_idx, c in enumerate(caps_sorted))
            bundle_impl_keys[key_pair] = impl_names
            for impl_name in impl_names:
                rel_extents[impl_name] = key_pair[1]

        lineage_candidates: dict[str, frozenset[str]] = {}
        for q in sorted(participating):
            for anc_q in self.resolved_classes[q].mro[1:]:
                short_anc = _short_name(anc_q)
                if (
                    anc_q in ("object", "builtins.object")
                    or short_anc in _PASSIVE_ANCESTOR_SHORT_NAMES
                    or short_anc in ("AutoRegisterMeta", "DeclaredFamily", "FamilyMember")
                    or anc_q in lineage_candidates
                ):
                    continue
                if anc_q in self.declarations:
                    full_desc = {
                        d
                        for d in self.subclasses_of.get(anc_q, ())
                        if self.is_writable_prod_class(d)
                    }
                    if self.is_writable_prod_class(anc_q):
                        full_desc.add(anc_q)
                    in_part = full_desc & participating
                    outside = sorted(full_desc - participating)[:8]
                    witness_ext = frozenset(in_part | set(outside))
                else:
                    in_part = {
                        p_q
                        for p_q in participating
                        if anc_q in self.resolved_classes[p_q].mro[1:]
                    }
                    witness_ext = frozenset(in_part | {f"__ext_base__:{anc_q}"})
                if len(witness_ext) >= 2 and any(
                    (witness_ext & ext) and (ext - witness_ext) and (witness_ext - ext)
                    for _, ext in ordered_keys
                ):
                    lineage_candidates[anc_q] = witness_ext

        lineage_weight = min(max(max_bundle_caps + 1, 2), 8)
        for l_idx, (anc_q, w_ext) in enumerate(sorted(lineage_candidates.items())):
            for rep_i in range(lineage_weight):
                rel_extents[f"lineage:{l_idx}:{rep_i}:{anc_q}"] = w_ext

        all_rel_extents = list(rel_extents.values())
        residual_by_impl: dict[str, int] = defaultdict(int)
        exact_by_bundle: dict[tuple[bool, frozenset[str]], bool] = {
            kp: True for kp in ordered_keys
        }

        if not extents_are_laminar(all_rel_extents):
            # Solve connected components independently so one large component never downgrades disjoint exact components
            cons_to_impls: dict[str, list[str]] = defaultdict(list)
            for ikey, iext in rel_extents.items():
                for c_q in iext:
                    cons_to_impls[c_q].append(ikey)
            seen_impls: set[str] = set()
            comp_limits = ExactSearchLimits()
            for seed_i in sorted(rel_extents):
                if seed_i in seen_impls:
                    continue
                comp_i: set[str] = {seed_i}
                comp_c: set[str] = set()
                q_bfs: deque[str] = deque([seed_i])
                seen_impls.add(seed_i)
                while q_bfs:
                    cur_i = q_bfs.popleft()
                    for c_q in rel_extents[cur_i]:
                        if c_q not in comp_c:
                            comp_c.add(c_q)
                            for nxt_i in cons_to_impls[c_q]:
                                if nxt_i not in seen_impls:
                                    seen_impls.add(nxt_i)
                                    comp_i.add(nxt_i)
                                    q_bfs.append(nxt_i)
                comp_sub_map = {ik: rel_extents[ik] for ik in sorted(comp_i)}
                if extents_are_laminar(list(comp_sub_map.values())):
                    continue
                comp_rel = RequiredRelation.from_extents(comp_sub_map)
                try:
                    repair = factor_laminar_relation(comp_rel, limits=comp_limits)
                    for rp in repair.residual.pairs:
                        residual_by_impl[rp.implementation_key] += 1
                except ExactSearchLimitExceeded:
                    comp_exts = list(comp_sub_map.values())
                    for kp in ordered_keys:
                        b_keys = bundle_impl_keys[kp]
                        if b_keys and b_keys[0] in comp_i:
                            exact_by_bundle[kp] = False
                            max_pw = max(
                                (pairwise_crossing_deficit(kp[1], other_e) for other_e in comp_exts),
                                default=0,
                            )
                            if max_pw > 0:
                                for bk in b_keys:
                                    residual_by_impl[bk] = max_pw

        bundles: list[SharedCapabilityBundle] = []
        for key_pair in ordered_keys:
            is_field_bundle, ext = key_pair
            caps = tuple(sorted(unfactored_extents[key_pair], key=lambda c: c.name))
            shared_phrase = _infer_shared_classname_phrase(
                ext, tokens_by_qual, phrase_holder_counts
            )
            total_duplicated_pairs = (len(ext) - 1) * len(caps)
            raw_d_down = sum(residual_by_impl.get(ik, 0) for ik in bundle_impl_keys[key_pair])
            d_down = min(raw_d_down, total_duplicated_pairs)
            is_crossing = d_down > 0
            e_excess = max(total_duplicated_pairs - d_down, 0)
            gap_exact = exact_by_bundle[key_pair]
            cap_lines = sum(c.line_count for c in caps)
            rem_loc = (len(ext) - 1) * cap_lines - 2
            admit = (
                (
                    len(caps) >= 2
                    or (len(caps) >= 1 and (len(ext) >= 3 or bool(shared_phrase) or is_crossing))
                )
                if is_field_bundle
                else (
                    rem_loc >= 4
                    or len(caps) >= 2
                    or (cap_lines >= 3 and is_crossing)
                    or (bool(shared_phrase) and (cap_lines >= 2 or len(ext) >= 3))
                    or (
                        cap_lines >= 2
                        and any(self.declarations[q].simple_name.endswith("Mixin") for q in ext)
                    )
                )
            )
            if admit:
                bundles.append(
                    SharedCapabilityBundle(
                        class_qualnames=tuple(sorted(ext)),
                        capabilities=caps,
                        d_down=d_down,
                        e_excess=e_excess,
                        is_crossing_product=is_crossing,
                        removable_loc=max(rem_loc, 1),
                        shared_name_phrase=shared_phrase,
                        is_field_bundle=is_field_bundle,
                        gap_is_exact=gap_exact,
                    )
                )
        bundles.sort(
            key=lambda b: (
                -int(b.is_crossing_product),
                -int(bool(b.shared_name_phrase)),
                -b.removable_loc,
                -len(b.class_qualnames),
                b.class_qualnames[0],
            )
        )
        return tuple(bundles)

    def compute_removable_class_ledger(self) -> RemovableClassLedger:
        """Compute the cached pairwise-disjoint 7-tier Rung-5 class compression ledger."""
        if self._ledger_cache is not None:
            return self._ledger_cache

        dead = self.compute_dead_classes()
        excl_1 = frozenset(dead)

        dup_clusters = self.compute_quotient_equivalence_groups(excluded=excl_1)
        excl_2 = excl_1 | frozenset(q for c in dup_clusters for q in c.removable_qualnames)

        single_pairs = self.compute_single_consumer_collapses(excluded=excl_2)
        excl_3a = excl_2 | frozenset(p for p, _ in single_pairs)

        empty_combiners = self.compute_empty_multi_child_combiners(excluded=excl_3a)
        excl_3 = excl_3a | frozenset(q for c in empty_combiners for q in c.removable_qualnames)

        cartesian = self.compute_cartesian_product_clusters(excluded=excl_3)
        excl_4 = excl_3 | frozenset(q for c in cartesian for q in c.removable_qualnames)

        data_leaves = self.compute_data_leaf_families(excluded=excl_4)
        excl_5 = excl_4 | frozenset(q for c in data_leaves for q in c.removable_qualnames)

        single_owners = self.compute_single_owner_slice_clusters(excluded=excl_5)
        excl_6 = excl_5 | frozenset(q for c in single_owners for q in c.removable_qualnames)

        mirrors = self.compute_semantic_mirror_matches(excluded=excl_6)

        bicliques = self.compute_biclique_bundles(excluded=excl_5)
        templates = self.compute_parameterized_template_bundles(
            excluded=excl_5,
            existing_bicliques=bicliques,
        )

        self._ledger_cache = RemovableClassLedger(
            dead_qualnames=dead,
            duplicate_clusters=dup_clusters,
            single_consumer_pairs=single_pairs,
            cartesian_clusters=cartesian,
            data_leaf_clusters=data_leaves,
            single_owner_clusters=single_owners,
            mirror_clusters=mirrors,
            biclique_bundles=bicliques,
            empty_combiner_clusters=empty_combiners,
            template_bundles=templates,
        )
        return self._ledger_cache

    def compute_parameterized_template_bundles(
        self,
        excluded: frozenset[str] = frozenset(),
        *,
        existing_bicliques: Sequence[SharedCapabilityBundle] | None = None,
    ) -> tuple[ParameterizedTemplateBundle, ...]:
        """Discover non-boolean, Proposition 3.3-safe parameterized template method cohorts."""
        bicliques = (
            existing_bicliques
            if existing_bicliques is not None
            else self.compute_biclique_bundles(excluded=excluded)
        )
        already_exact_pairs: set[tuple[str, str]] = {
            (q, cap.name)
            for b in bicliques
            if not b.is_field_bundle
            for q in b.class_qualnames
            for cap in b.capabilities
        }
        tokens_by_qual: dict[str, tuple[str, ...]] = {}
        phrase_holder_counts: Counter[tuple[str, ...]] = Counter()
        existing_members: dict[str, frozenset[str]] = {}

        by_method_name: dict[str, list[tuple[str, MethodMember]]] = defaultdict(list)
        for qual, rcls in sorted(self.resolved_classes.items()):
            if qual in excluded or not self.is_writable_prod_class(qual):
                continue
            decl = rcls.declaration
            toks = split_camel_phrase_tokens(decl.simple_name)
            tokens_by_qual[qual] = toks
            seen_ng: set[tuple[str, ...]] = set()
            for i in range(len(toks)):
                for span in range(1, min(4, len(toks)) + 1):
                    if i + span <= len(toks):
                        seen_ng.add(toks[i : i + span])
            for ng in seen_ng:
                phrase_holder_counts[ng] += 1
            existing_members[qual] = frozenset(rcls.winner_map())
            for m in decl.members:
                if (
                    isinstance(m, MethodMember)
                    and not m.is_abstract
                    and not (m.name.startswith("__") and m.name.endswith("__"))
                    and (qual, m.name) not in already_exact_pairs
                ):
                    by_method_name[m.name].append((qual, m))

        method_candidates: list[tuple[str, str, str]] = []
        for method_name, entries in sorted(by_method_name.items()):
            if len(entries) < 2:
                continue
            holder_set = {q for q, _ in entries}
            for qual, m_obj in entries:
                if any(
                    anc in holder_set and anc != qual
                    for anc in self.resolved_classes[qual].mro[1:]
                ):
                    continue
                method_candidates.append((qual, method_name, m_obj.source_text))

        if len(method_candidates) < 2:
            return ()

        prelim = compute_parameterized_template_bundles_for_methods(
            method_candidates,
            existing_member_names_by_class=existing_members,
        )
        if not prelim:
            return ()
        phrases: dict[tuple[str, ...], str] = {
            b.class_qualnames: _infer_shared_classname_phrase(
                frozenset(b.class_qualnames), tokens_by_qual, phrase_holder_counts
            )
            for b in prelim
        }
        return compute_parameterized_template_bundles_for_methods(
            method_candidates,
            existing_member_names_by_class=existing_members,
            shared_phrases_by_extent=phrases,
        )
