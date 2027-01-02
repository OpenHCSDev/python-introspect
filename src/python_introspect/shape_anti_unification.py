"""Nominal-preserving structural AST anti-unification for parameterized sibling template methods.

Discovers cohorts of >=2 non-ancestor classes declaring isomorphic concrete methods that differ
strictly at 1-3 value-constant AST leaves (``str``, ``int``, ``float``, ``bytes``, or homogeneous
constant scalar tuples), hoisting the shared algorithm to ``b = 1`` via typed ``ClassVar`` hooks.

Hard Paper 1 Proposition 3.3 Anti-Goodharting Preconditions:
- Never parameterizes ``bool`` or ``None`` constants (no boolean flag or sentinel switching).
- Never parameterizes constants inside control-flow conditions (``if``, ``while``, ``assert``,
  ``match``, ternary ``IfExp.test``, ``BoolOp``, ``Compare``, or ``not``).
- Requires net positive structural compression (``removable_loc >= 4``) after accounting for
  ``ClassVar`` declarations and mixin/base header lines.
"""

from __future__ import annotations

import ast
import copy
import re
import textwrap
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

_ALLOWED_SCALAR_TYPES = (int, float, str, bytes)
_SANITIZE_SLOT_RE = re.compile(r"[^A-Z0-9]+")


def _scalar_type_tag(value: object) -> str:
    val_type = type(value)
    if val_type is int:
        return "int"
    if val_type is float:
        return "float"
    if val_type is str:
        return "str"
    if val_type is bytes:
        return "bytes"
    return ""


def _constant_expr_type_tag(node: ast.AST) -> str:
    if type(node) is ast.Constant:
        return _scalar_type_tag(node.value)
    if type(node) is ast.UnaryOp and type(node.op) is ast.USub and type(node.operand) is ast.Constant:
        tag = _scalar_type_tag(node.operand.value)
        if tag in ("int", "float"):
            return tag
    if type(node) is ast.Tuple and node.elts and type(node.ctx) is ast.Load:
        elem_tags = [_constant_expr_type_tag(el) for el in node.elts]
        if all(t and t == elem_tags[0] for t in elem_tags):
            return f"tuple[{elem_tags[0]}, ...]"
    return ""


def _unify_slot_annotations(tags: Sequence[str]) -> str:
    tag_set = set(tags)
    if not tag_set or "" in tag_set:
        return ""
    if len(tag_set) == 1:
        return next(iter(tag_set))
    if tag_set == {"int", "float"}:
        return "float"
    if tag_set == {"tuple[int, ...]", "tuple[float, ...]"}:
        return "tuple[float, ...]"
    return ""


def _type_family_bucket(tag: str) -> str:
    if tag in ("int", "float"):
        return "num"
    if tag in ("tuple[int, ...]", "tuple[float, ...]"):
        return "tuple_num"
    return tag


@dataclass(frozen=True, slots=True)
class TemplateSlotSpec:
    """One typed ``ClassVar`` constant slot extracted by AST anti-unification."""

    slot_name: str
    slot_annotation: str
    values_by_class: tuple[tuple[str, str], ...]

    def value_for(self, class_qualname: str) -> str:
        """Return the literal Python expression assigned on ``class_qualname``."""
        for qual, expr_text in self.values_by_class:
            if qual == class_qualname:
                return expr_text
        raise KeyError(class_qualname)

    def classvar_line_for(self, class_qualname: str) -> str:
        """Render ``<slot_name>: ClassVar[<slot_annotation>] = <literal>``."""
        return f"{self.slot_name}: ClassVar[{self.slot_annotation}] = {self.value_for(class_qualname)}"

    def receiver_stub_line(self) -> str:
        """Render ``<slot_name>: ClassVar[<slot_annotation>]`` for ``if TYPE_CHECKING:`` stubs."""
        return f"{self.slot_name}: ClassVar[{self.slot_annotation}]"


@dataclass(frozen=True, slots=True)
class ParameterizedTemplateBundle:
    """Verified cohort of classes sharing one parameterized template method (``b = M -> 1``)."""

    class_qualnames: tuple[str, ...]
    method_name: str
    receiver_name: str
    slots: tuple[TemplateSlotSpec, ...]
    template_method_source: str
    line_count: int
    removable_loc: int
    shared_name_phrase: str = ""

    def render_template_method(self, indent: str = "    ") -> str:
        """Indent the anti-unified template method for insertion into a base or mixin class."""
        return textwrap.indent(self.template_method_source.rstrip(), indent)

    def classvar_lines_for(self, class_qualname: str) -> tuple[str, ...]:
        """Return all ``ClassVar`` assignment lines required on ``class_qualname``."""
        return tuple(slot.classvar_line_for(class_qualname) for slot in self.slots)

    def verify(self) -> None:
        """Verify template syntax and per-class slot completeness."""
        parsed = ast.parse(self.template_method_source)
        if not parsed.body or type(parsed.body[0]) not in (ast.FunctionDef, ast.AsyncFunctionDef):
            raise ValueError("template_method_source must parse to a single function definition")
        if not (1 <= len(self.slots) <= 3):
            raise ValueError("ParameterizedTemplateBundle requires 1..3 value slots")
        for qual in self.class_qualnames:
            for slot in self.slots:
                val_src = slot.value_for(qual)
                val_node = ast.parse(val_src, mode="eval").body
                if not _constant_expr_type_tag(val_node):
                    raise ValueError(f"Non-constant or disallowed slot value {val_src!r} on {qual}")


def _strip_docstring_body(stmts: list[ast.stmt]) -> list[ast.stmt]:
    if (
        len(stmts) >= 2
        and type(stmts[0]) is ast.Expr
        and type(stmts[0].value) is ast.Constant
        and type(stmts[0].value.value) is str
    ):
        return stmts[1:]
    return stmts


def _signature_fingerprint(fn_node: ast.FunctionDef | ast.AsyncFunctionDef) -> tuple[str, str]:
    """Return ``(receiver_param_name, canonical_header_fingerprint)`` or ``('', '')`` if ineligible."""
    all_pos = [*fn_node.args.posonlyargs, *fn_node.args.args]
    if not all_pos:
        return ("", "")
    recv_name = all_pos[0].arg
    if recv_name not in ("self", "cls"):
        return ("", "")
    decs = tuple(ast.unparse(d) for d in fn_node.decorator_list)
    if any("staticmethod" in d or "abstractmethod" in d or ".setter" in d for d in decs):
        return ("", "")
    async_tag = "async" if type(fn_node) is ast.AsyncFunctionDef else "sync"
    args_src = ast.unparse(fn_node.args)
    ret_src = ast.unparse(fn_node.returns) if fn_node.returns is not None else ""
    return (recv_name, f"{async_tag}|{decs!r}|({args_src})->{ret_src}")


def _extract_skeleton_and_leaves(
    stmts: Sequence[ast.stmt],
) -> tuple[str, list[tuple[tuple[int, ...], str, str, str]]]:
    """Build canonical skeleton string and ordered candidate constant leaves.

    Each leaf entry is ``(ast_path, type_tag, unparsed_literal, context_hint)``.
    Constants inside control-flow conditions, type annotations, or boolean/None positions
    remain fixed literals in the skeleton string and are never emitted as candidate leaves.
    """
    tokens: list[str] = []
    leaves: list[tuple[tuple[int, ...], str, str, str]] = []

    def _walk(
        node: ast.AST,
        path: tuple[int, ...],
        *,
        in_control_test: bool,
        in_annotation: bool,
        hint: str,
    ) -> None:
        if not in_control_test and not in_annotation:
            c_tag = _constant_expr_type_tag(node)
            if c_tag:
                fam = _type_family_bucket(c_tag)
                tokens.append(f"__SLOT__({fam})")
                leaves.append((path, c_tag, ast.unparse(node), hint))
                return

        node_cls = type(node)
        tokens.append(node_cls.__name__)
        for f_idx, (field_name, field_val) in enumerate(ast.iter_fields(node)):
            if field_name in ("lineno", "col_offset", "end_lineno", "end_col_offset", "type_comment"):
                continue
            child_control = in_control_test or (
                (node_cls in (ast.If, ast.IfExp, ast.While, ast.Assert) and field_name == "test")
                or (node_cls is ast.Match and field_name == "subject")
                or (node_cls is ast.match_case and field_name == "guard")
                or node_cls in (ast.BoolOp, ast.Compare)
                or (node_cls is ast.UnaryOp and type(getattr(node, "op", None)) is ast.Not)
            )
            child_ann = in_annotation or field_name in ("annotation", "returns", "type_params")
            next_hint = hint
            if isinstance(node, ast.keyword) and isinstance(node.arg, str):
                next_hint = node.arg
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                next_hint = node.target.id
            elif (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
            ):
                next_hint = node.targets[0].id

            if type(field_val) is list:
                tokens.append(f"{field_name}[{len(field_val)}]")
                for item_idx, item in enumerate(field_val):
                    if isinstance(item, ast.AST):
                        _walk(
                            item,
                            (*path, f_idx, item_idx),
                            in_control_test=child_control,
                            in_annotation=child_ann,
                            hint=next_hint,
                        )
                    else:
                        tokens.append(repr(item))
            elif isinstance(field_val, ast.AST):
                tokens.append(field_name)
                _walk(
                    field_val,
                    (*path, f_idx),
                    in_control_test=child_control,
                    in_annotation=child_ann,
                    hint=next_hint,
                )
            else:
                tokens.append(f"{field_name}={field_val!r}")

    for s_idx, stmt in enumerate(stmts):
        _walk(stmt, (s_idx,), in_control_test=False, in_annotation=False, hint="")
    return ("|".join(tokens), leaves)


def _replace_paths_in_stmts(
    stmts: list[ast.stmt],
    path_to_attr: Mapping[tuple[int, ...], tuple[str, str]],
) -> list[ast.stmt]:
    cloned = copy.deepcopy(stmts)

    def _mutate(node: ast.AST, path: tuple[int, ...]) -> ast.AST:
        if path in path_to_attr:
            recv_name, slot_name = path_to_attr[path]
            return ast.Attribute(
                value=ast.Name(id=recv_name, ctx=ast.Load()),
                attr=slot_name,
                ctx=ast.Load(),
            )
        for f_idx, (field_name, field_val) in enumerate(ast.iter_fields(node)):
            if type(field_val) is list:
                new_list = [
                    _mutate(item, (*path, f_idx, item_idx)) if isinstance(item, ast.AST) else item
                    for item_idx, item in enumerate(field_val)
                ]
                setattr(node, field_name, new_list)
            elif isinstance(field_val, ast.AST):
                setattr(node, field_name, _mutate(field_val, (*path, f_idx)))
        return node

    out: list[ast.stmt] = []
    for s_idx, st in enumerate(cloned):
        mutated = ast.fix_missing_locations(_mutate(st, (s_idx,)))
        if isinstance(mutated, ast.stmt):
            out.append(mutated)
    return out


def _derive_slot_name(
    method_name: str,
    slot_index: int,
    hint: str,
    forbidden_names: frozenset[str],
) -> str:
    clean_method = _SANITIZE_SLOT_RE.sub("_", method_name.upper()).strip("_") or "METHOD"
    clean_hint = _SANITIZE_SLOT_RE.sub("_", hint.upper()).strip("_")
    base = (
        f"_{clean_method}_{clean_hint}"
        if clean_hint and clean_hint not in ("SELF", "CLS", "VALUE", "VAL", "X")
        else f"_{clean_method}_SLOT_{slot_index}"
    )
    cand = base
    suffix = 2
    while cand in forbidden_names:
        cand = f"{base}_{suffix}"
        suffix += 1
    return cand


def compute_parameterized_template_bundles_for_methods(
    candidates: Sequence[tuple[str, str, str]],
    *,
    existing_member_names_by_class: Mapping[str, frozenset[str]] = {},
    shared_phrases_by_extent: Mapping[tuple[str, ...], str] = {},
    max_slots: int = 3,
    min_removable_loc: int = 4,
) -> tuple[ParameterizedTemplateBundle, ...]:
    """Discover anti-unified ``ParameterizedTemplateBundle`` records across ``(qualname, method_name, source)``.

    Callers pass only root non-ancestor writable classes per method cohort.
    """
    by_method_sig: dict[
        tuple[str, str, str, str],
        list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef, int, list[tuple[tuple[int, ...], str, str, str]]]],
    ] = defaultdict(list)

    for qual, method_name, raw_source in candidates:
        if method_name.startswith("__") and method_name.endswith("__"):
            continue
        dedented = textwrap.dedent(raw_source).strip()
        raw_lines = [
            ln.strip()
            for ln in dedented.splitlines()[1:]
            if ln.strip() and not ln.strip().startswith(("#", "'", '"'))
        ]
        if len(raw_lines) < 3:
            continue
        try:
            mod_tree = ast.parse(dedented)
        except SyntaxError:
            continue
        if len(mod_tree.body) != 1 or type(mod_tree.body[0]) not in (
            ast.FunctionDef,
            ast.AsyncFunctionDef,
        ):
            continue
        fn_node = mod_tree.body[0]
        assert isinstance(fn_node, (ast.FunctionDef, ast.AsyncFunctionDef))
        recv_name, sig_fp = _signature_fingerprint(fn_node)
        if not recv_name:
            continue
        core_body = _strip_docstring_body(fn_node.body)
        if len(core_body) < 2 and len(raw_lines) < 4:
            continue
        skel_key, leaves = _extract_skeleton_and_leaves(core_body)
        if not leaves:
            continue
        line_cnt = len(dedented.splitlines())
        by_method_sig[(method_name, recv_name, sig_fp, skel_key)].append(
            (qual, fn_node, line_cnt, leaves)
        )

    bundles: list[ParameterizedTemplateBundle] = []
    for (method_name, recv_name, _sig_fp, _skel_key), group in sorted(by_method_sig.items()):
        if len(group) < 2:
            continue
        group.sort(key=lambda item: item[0])
        leaf_arity = len(group[0][3])
        if any(len(item[3]) != leaf_arity for item in group):
            continue

        quals = tuple(item[0] for item in group)
        forbidden = frozenset(
            name
            for q in quals
            for name in existing_member_names_by_class.get(q, frozenset())
        ) | {method_name}

        # Group differing leaf positions by identical per-class literal value vectors:
        vector_to_positions: dict[tuple[str, ...], list[int]] = defaultdict(list)
        vector_to_tags: dict[tuple[str, ...], list[str]] = defaultdict(list)
        vector_to_hint: dict[tuple[str, ...], str] = {}

        valid_group = True
        for pos_idx in range(leaf_arity):
            val_vec = tuple(item[3][pos_idx][2] for item in group)
            if len(set(val_vec)) == 1:
                continue
            tags = [item[3][pos_idx][1] for item in group]
            unified_ann = _unify_slot_annotations(tags)
            if not unified_ann:
                valid_group = False
                break
            vector_to_positions[val_vec].append(pos_idx)
            vector_to_tags[val_vec].extend(tags)
            if not vector_to_hint.get(val_vec):
                vector_to_hint[val_vec] = group[0][3][pos_idx][3]

        if not valid_group or not (1 <= len(vector_to_positions) <= max_slots):
            continue

        min_lines = min(item[2] for item in group)
        num_slots = len(vector_to_positions)
        rem_loc = (len(quals) - 1) * min_lines - (len(quals) * num_slots + 1)
        if rem_loc < min_removable_loc:
            continue

        taken_names = set(forbidden)
        slots: list[TemplateSlotSpec] = []
        path_to_attr: dict[tuple[int, ...], tuple[str, str]] = {}

        for slot_idx, (val_vec, positions) in enumerate(vector_to_positions.items(), start=1):
            slot_ann = _unify_slot_annotations(vector_to_tags[val_vec])
            if not slot_ann:
                valid_group = False
                break
            slot_name = _derive_slot_name(
                method_name, slot_idx, vector_to_hint.get(val_vec, ""), frozenset(taken_names)
            )
            taken_names.add(slot_name)
            slots.append(
                TemplateSlotSpec(
                    slot_name=slot_name,
                    slot_annotation=slot_ann,
                    values_by_class=tuple(zip(quals, val_vec, strict=True)),
                )
            )
            for pos_idx in positions:
                ast_path = group[0][3][pos_idx][0]
                path_to_attr[ast_path] = (recv_name, slot_name)

        if not valid_group:
            continue

        proto_fn = copy.deepcopy(group[0][1])
        core_body = _strip_docstring_body(proto_fn.body)
        rewritten_core = _replace_paths_in_stmts(core_body, path_to_attr)
        if len(proto_fn.body) > len(core_body):
            proto_fn.body = [proto_fn.body[0], *rewritten_core]
        else:
            proto_fn.body = rewritten_core
        ast.fix_missing_locations(proto_fn)
        template_src = ast.unparse(proto_fn)

        bundle = ParameterizedTemplateBundle(
            class_qualnames=quals,
            method_name=method_name,
            receiver_name=recv_name,
            slots=tuple(slots),
            template_method_source=template_src,
            line_count=min_lines,
            removable_loc=rem_loc,
            shared_name_phrase=shared_phrases_by_extent.get(quals, ""),
        )
        bundle.verify()
        bundles.append(bundle)

    bundles.sort(
        key=lambda b: (
            -int(bool(b.shared_name_phrase)),
            -b.removable_loc,
            -len(b.class_qualnames),
            b.class_qualnames[0],
            b.method_name,
        )
    )
    return tuple(bundles)


__all__ = [
    "ParameterizedTemplateBundle",
    "TemplateSlotSpec",
    "compute_parameterized_template_bundles_for_methods",
]
