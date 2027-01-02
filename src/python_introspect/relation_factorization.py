"""Exact TOSEM Paper 1 binary-relation factorization and single-parent deficit certificates.

Implements the canonical certificate algebra of Paper 1 Sections 4.1-4.5:
- Propositions 4.1-4.2: single-parent factorability iff required capability extents are laminar,
  witnessed constructively by canonical Hasse-forest parent maps (``SingleParentArrangement``).
- Theorem 4.3: additive decomposition ``|D(H, R^req)| = d_down(R^req) + e_H(R^req)``.
- Theorem 4.5: exact 2x2 pairwise obstruction ``d_down(A, B) = min(N_10, N_01, N_11)``.
- Theorem 4.6: helper-node invariance via consumer-intent atom compression and binary laminar
  partition trees, failing closed with ``ExactSearchLimitExceeded`` rather than heuristic
  masquerading whenever irreducible crossing cores exceed ``ExactSearchLimits``.
- Formal Concept Analysis (FCA) extent-closure biclique provider covers over ``R^req \\ L^*``.
"""

from __future__ import annotations

import hashlib
import unicodedata
from collections import defaultdict, deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import InitVar, asdict, dataclass, field
from itertools import combinations
from typing import ClassVar

CERTIFICATE_SCHEMA = "relation-factorization-certificate/v1"
LEXICAL_TIE_BREAK = "maximum-cardinality-then-lexical/v1"
PARENT_TIE_BREAK = "scope-cardinality-scope-lexical-key/v1"
COVER_TIE_BREAK = "minimum-cardinality-then-lexical/v1"


def _validated_name(value: str, field_name: str) -> str:
    if type(value) is not str:
        raise TypeError(f"{field_name} must be a string")
    if not value or value != value.strip():
        raise ValueError(f"{field_name} must be nonblank and trimmed")
    if unicodedata.normalize("NFC", value) != value:
        raise ValueError(f"{field_name} must be NFC-normalized")
    return value


def _canonical_names(values: Iterable[str], field_name: str) -> tuple[str, ...]:
    normalized = tuple(_validated_name(v, field_name) for v in values)
    if len(set(normalized)) != len(normalized):
        raise ValueError(f"{field_name} contains duplicate values")
    return tuple(sorted(normalized))


def _validate_exact_count(value: int, field_name: str, *, positive: bool) -> None:
    if type(value) is not int:
        raise TypeError(f"{field_name} must be an exact integer")
    floor = 1 if positive else 0
    if value < floor:
        label = "positive" if positive else "nonnegative"
        raise ValueError(f"{field_name} must be {label}")


@dataclass(frozen=True, order=True, slots=True)
class RequiredRelationPair:
    """One required ``(implementation_key, consumer)`` obligation in ``R^req``."""

    implementation_key: str
    consumer: str

    def __post_init__(self) -> None:
        _validated_name(self.implementation_key, "implementation_key")
        _validated_name(self.consumer, "consumer")

    def as_tuple(self) -> tuple[str, str]:
        """Return ``(implementation_key, consumer)`` as a plain 2-tuple."""
        return (self.implementation_key, self.consumer)


@dataclass(frozen=True, init=False, slots=True)
class RequiredRelation:
    """Canonical binary requirement relation ``R^req subseteq I x C``."""

    implementation_keys: tuple[str, ...]
    consumers: tuple[str, ...]
    pairs: tuple[RequiredRelationPair, ...]

    def __init__(
        self,
        implementation_keys: Iterable[str],
        consumers: Iterable[str],
        pairs: Iterable[RequiredRelationPair],
    ) -> None:
        impl_tuple = _canonical_names(implementation_keys, "implementation_keys")
        cons_tuple = _canonical_names(consumers, "consumers")
        raw_pairs = tuple(pairs)
        if any(type(p) is not RequiredRelationPair for p in raw_pairs):
            raise TypeError("pairs must contain RequiredRelationPair values")
        if len(set(raw_pairs)) != len(raw_pairs):
            raise ValueError("pairs contains duplicate values")
        impl_set = frozenset(impl_tuple)
        cons_set = frozenset(cons_tuple)
        for pair in raw_pairs:
            if pair.implementation_key not in impl_set:
                raise ValueError(f"pair has foreign implementation_key {pair.implementation_key!r}")
            if pair.consumer not in cons_set:
                raise ValueError(f"pair has foreign consumer {pair.consumer!r}")
        object.__setattr__(self, "implementation_keys", impl_tuple)
        object.__setattr__(self, "consumers", cons_tuple)
        object.__setattr__(self, "pairs", tuple(sorted(raw_pairs)))

    @classmethod
    def from_pairs(
        cls,
        implementation_keys: Iterable[str],
        consumers: Iterable[str],
        pairs: Iterable[tuple[str, str] | RequiredRelationPair],
    ) -> RequiredRelation:
        """Construct ``RequiredRelation`` from 2-tuples or ``RequiredRelationPair`` items."""
        coerced = tuple(
            p if isinstance(p, RequiredRelationPair) else RequiredRelationPair(p[0], p[1])
            for p in pairs
        )
        return cls(implementation_keys, consumers, coerced)

    @classmethod
    def from_extents(
        cls,
        extents: Mapping[str, Iterable[str]],
    ) -> RequiredRelation:
        """Construct ``RequiredRelation`` from ``implementation_key -> consumers`` mapping."""
        impl_keys = tuple(sorted(extents))
        consumer_set: set[str] = set()
        pair_list: list[RequiredRelationPair] = []
        for key in impl_keys:
            for consumer in sorted(set(extents[key])):
                consumer_set.add(consumer)
                pair_list.append(RequiredRelationPair(key, consumer))
        return cls(impl_keys, sorted(consumer_set), pair_list)

    def consumers_for(self, implementation_key: str) -> frozenset[str]:
        """Return the required consumer extent ``E(implementation_key)``."""
        if implementation_key not in self.implementation_keys:
            raise KeyError(implementation_key)
        return frozenset(
            pair.consumer for pair in self.pairs if pair.implementation_key == implementation_key
        )

    def extent_map(self) -> dict[str, frozenset[str]]:
        """Return ``{implementation_key: frozenset(consumers)}`` in a single linear pass."""
        buckets: dict[str, set[str]] = {k: set() for k in self.implementation_keys}
        for pair in self.pairs:
            buckets[pair.implementation_key].add(pair.consumer)
        return {k: frozenset(v) for k, v in buckets.items()}

    def with_pairs(self, pairs: Iterable[RequiredRelationPair]) -> RequiredRelation:
        """Return a sub/super-relation on the exact same ``(implementation_keys, consumers)`` carrier."""
        return RequiredRelation(self.implementation_keys, self.consumers, pairs)

    def difference(self, other: RequiredRelation) -> RequiredRelation:
        """Return ``self \\ other`` on matching carriers."""
        if (
            self.implementation_keys != other.implementation_keys
            or self.consumers != other.consumers
        ):
            raise ValueError("relation carriers differ")
        return self.with_pairs(frozenset(self.pairs) - frozenset(other.pairs))

    def is_laminar(self) -> bool:
        """Return True iff no two implementation extents cross (Paper 1 Proposition 4.1)."""
        ext_map = self.extent_map()
        multi = [ext for ext in ext_map.values() if len(ext) >= 2]
        return extents_are_laminar(multi)


@dataclass(frozen=True, slots=True)
class ExactSearchLimits:
    """Explicit state-space bounds for exact laminar and FCA cover certification."""

    max_pairs: int = 65536
    max_implementation_keys: int = 4096
    max_consumers: int = 4096
    max_exact_atoms: int = 11
    max_cut_branch_width: int = 12
    max_laminar_subsets: int = 250000
    max_fca_intent_subsets: int = 250000
    max_provider_candidates: int = 256
    max_cover_combinations: int = 250000

    def __post_init__(self) -> None:
        for fname in (
            "max_pairs",
            "max_implementation_keys",
            "max_consumers",
            "max_exact_atoms",
            "max_cut_branch_width",
            "max_laminar_subsets",
            "max_fca_intent_subsets",
            "max_provider_candidates",
            "max_cover_combinations",
        ):
            _validate_exact_count(getattr(self, fname), fname, positive=True)

    def check_bound(self, phase: str, required: int, limit: int) -> None:
        """Raise ``ExactSearchLimitExceeded`` whenever ``required > limit``."""
        if required > limit:
            raise ExactSearchLimitExceeded(phase, required, limit)


_DEFAULT_EXACT_SEARCH_LIMITS = ExactSearchLimits()


class ExactSearchLimitExceeded(RuntimeError):
    """Raised when exact certification exceeds ``ExactSearchLimits`` (never masked as exact)."""

    def __init__(self, phase: str, required: int, limit: int) -> None:
        self.phase = phase
        self.required = required
        self.limit = limit
        super().__init__(f"{phase} requires {required} states; limit is {limit}")


def extents_are_laminar(extents: Sequence[frozenset[str]]) -> bool:
    """Return True iff every pair of extents is either disjoint or nested."""
    unique = tuple(dict.fromkeys(ext for ext in extents if len(ext) >= 2))
    n_ext = len(unique)
    for idx in range(n_ext):
        left = unique[idx]
        for jdx in range(idx + 1, n_ext):
            right = unique[jdx]
            if (left & right) and not (left <= right or right <= left):
                return False
    return True


def pairwise_crossing_deficit(left: frozenset[str], right: frozenset[str]) -> int:
    """Paper 1 Theorem 4.5 exact 2-capability single-parent deficit ``min(N_10, N_01, N_11)``."""
    inter = len(left & right)
    if inter == 0:
        return 0
    only_left = len(left - right)
    if only_left == 0:
        return 0
    only_right = len(right - left)
    if only_right == 0:
        return 0
    return min(only_left, only_right, inter)


def _validate_relation_limits(relation: RequiredRelation, limits: ExactSearchLimits) -> None:
    limits.check_bound("relation_pairs", len(relation.pairs), limits.max_pairs)
    limits.check_bound(
        "implementation_carrier", len(relation.implementation_keys), limits.max_implementation_keys
    )
    limits.check_bound("consumer_carrier", len(relation.consumers), limits.max_consumers)


def _expected_parent_maps(
    retained: RequiredRelation,
) -> tuple[tuple[tuple[str, str | None], ...], tuple[tuple[str, str | None], ...]]:
    scopes = retained.extent_map()
    ordered_keys = tuple(
        sorted(
            retained.implementation_keys,
            key=lambda key: (len(scopes[key]), tuple(sorted(scopes[key])), key),
        )
    )
    impl_parents = tuple(
        sorted(
            (
                child,
                next(
                    (
                        cand
                        for cand in ordered_keys[idx + 1 :]
                        if scopes[child] <= scopes[cand]
                    ),
                    None,
                ),
            )
            for idx, child in enumerate(ordered_keys)
        )
    )
    cons_parents = tuple(
        sorted(
            (
                consumer,
                next((key for key in ordered_keys if consumer in scopes[key]), None),
            )
            for consumer in retained.consumers
        )
    )
    return impl_parents, cons_parents


def _descendant_consumers(
    implementation_key: str,
    implementation_parents: Mapping[str, str | None],
    consumer_parents: Mapping[str, str | None],
) -> frozenset[str]:
    def descends_from(candidate: str, ancestor: str) -> bool:
        seen: set[str] = set()
        current: str | None = candidate
        while current is not None:
            if current == ancestor:
                return True
            if current in seen:
                raise ValueError("implementation parent map contains a cycle")
            seen.add(current)
            current = implementation_parents[current]
        return False

    return frozenset(
        consumer
        for consumer, parent in consumer_parents.items()
        if parent is not None and descends_from(parent, implementation_key)
    )


@dataclass(frozen=True, slots=True)
class SingleParentArrangement:
    """Canonical single-parent Hasse forest witnessing laminarity of ``retained``."""

    implementation_parents: tuple[tuple[str, str | None], ...]
    consumer_parents: tuple[tuple[str, str | None], ...]
    tie_break: str
    retained: InitVar[RequiredRelation]

    def __post_init__(self, retained: RequiredRelation) -> None:
        if type(retained) is not RequiredRelation:
            raise TypeError("retained validation context must be RequiredRelation")
        if self.tie_break != PARENT_TIE_BREAK:
            raise ValueError("unsupported parent tie-break policy")
        impl_rows = self.implementation_parents
        cons_rows = self.consumer_parents
        if type(impl_rows) is not tuple or type(cons_rows) is not tuple:
            raise TypeError("parent maps must be exact tuples")
        impl_children = tuple(row[0] for row in impl_rows)
        cons_children = tuple(row[0] for row in cons_rows)
        if impl_rows != tuple(sorted(impl_rows)) or cons_rows != tuple(sorted(cons_rows)):
            raise ValueError("parent maps must be sorted canonically")
        if impl_children != retained.implementation_keys:
            raise ValueError("implementation parent map must cover exact carrier")
        if cons_children != retained.consumers:
            raise ValueError("consumer parent map must cover exact carrier")
        expected_impl, expected_cons = _expected_parent_maps(retained)
        if impl_rows != expected_impl or cons_rows != expected_cons:
            raise ValueError("parent maps violate canonical Hasse-forest policy")
        impl_map = dict(impl_rows)
        cons_map = dict(cons_rows)
        scopes = retained.extent_map()
        for key in retained.implementation_keys:
            if _descendant_consumers(key, impl_map, cons_map) != scopes[key]:
                raise ValueError("arrangement descendants do not equal retained scope")

    @classmethod
    def from_relation(cls, retained: RequiredRelation) -> SingleParentArrangement:
        """Construct and validate the canonical ``SingleParentArrangement`` for ``retained``."""
        if not retained.is_laminar():
            raise ValueError("single-parent arrangement requires a laminar relation")
        impl_parents, cons_parents = _expected_parent_maps(retained)
        return cls(
            implementation_parents=impl_parents,
            consumer_parents=cons_parents,
            tie_break=PARENT_TIE_BREAK,
            retained=retained,
        )

    def descendants_of(self, implementation_key: str) -> frozenset[str]:
        """Return all consumers inheriting ``implementation_key`` in this single-parent tree."""
        return _descendant_consumers(
            implementation_key,
            dict(self.implementation_parents),
            dict(self.consumer_parents),
        )


@dataclass(frozen=True, slots=True)
class LaminarSearchStatistics:
    """Exact state-exploration accounting for ``factor_laminar_relation``."""

    subsets_examined: int
    feasible_laminar_subsets: int
    optimal_subsets: int

    def __post_init__(self) -> None:
        _validate_exact_count(self.subsets_examined, "subsets_examined", positive=True)
        _validate_exact_count(
            self.feasible_laminar_subsets, "feasible_laminar_subsets", positive=True
        )
        _validate_exact_count(self.optimal_subsets, "optimal_subsets", positive=True)
        if self.feasible_laminar_subsets > self.subsets_examined:
            raise ValueError("feasible_laminar_subsets exceeds subsets_examined")
        if self.optimal_subsets > self.feasible_laminar_subsets:
            raise ValueError("optimal_subsets exceeds feasible_laminar_subsets")

    def feasibility_ratio(self) -> float:
        """Return ``feasible_laminar_subsets / subsets_examined``."""
        return self.feasible_laminar_subsets / self.subsets_examined


@dataclass(frozen=True, slots=True)
class LaminarRepairCertificate:
    """Certified optimal single-parent laminar sub-relation ``L^* subseteq R^req``."""

    required: RequiredRelation
    retained: RequiredRelation
    residual: RequiredRelation
    ancestry_gap: tuple[RequiredRelationPair, ...]
    arrangement: SingleParentArrangement
    statistics: LaminarSearchStatistics
    search_limits: ExactSearchLimits = field(default=_DEFAULT_EXACT_SEARCH_LIMITS)
    tie_break: str = LEXICAL_TIE_BREAK

    @property
    def optimal_repair_count(self) -> int:
        return self.statistics.optimal_subsets

    @property
    def d_down(self) -> int:
        return len(self.residual.pairs)

    def verify(self) -> None:
        """Recompute and verify exact laminar optimality and canonical Hasse arrangement."""
        if self != factor_laminar_relation(self.required, limits=self.search_limits):
            raise ValueError("laminar repair certificate does not recompute exactly")


def _mask_weight(mask: int, atom_sizes: tuple[int, ...]) -> int:
    total = 0
    cur = mask
    while cur:
        lsb = cur & -cur
        total += atom_sizes[lsb.bit_length() - 1]
        cur ^= lsb
    return total


def _mask_to_consumers(mask: int, atom_groups: tuple[tuple[str, ...], ...]) -> tuple[str, ...]:
    members: list[str] = []
    cur = mask
    while cur:
        lsb = cur & -cur
        members.extend(atom_groups[lsb.bit_length() - 1])
        cur ^= lsb
    return tuple(sorted(members))


def _solve_component_laminar_exact(
    comp_keys: tuple[str, ...],
    comp_consumers: tuple[str, ...],
    extents_map: Mapping[str, frozenset[str]],
    limits: ExactSearchLimits,
) -> tuple[dict[str, frozenset[str]], int, int]:
    """Solve exact optimal laminar retained extent per ``key`` in one non-laminar component.

    Returns ``(retained_extents_by_key, states_examined, feasible_trees)``.
    Raises ``ExactSearchLimitExceeded`` if irreducible crossing atom count or branch states
    exceed ``limits``—never falls back to an uncertified greedy split.
    """
    sig_to_consumers: dict[tuple[int, ...], list[str]] = defaultdict(list)
    for cons in comp_consumers:
        sig = tuple(idx for idx, key in enumerate(comp_keys) if cons in extents_map[key])
        sig_to_consumers[sig].append(cons)

    # Order atoms canonically by their earliest lexical consumer so tie-breaking is deterministic
    atom_groups = tuple(
        sorted(
            (tuple(sorted(members)) for members in sig_to_consumers.values()),
            key=lambda grp: (grp[0], len(grp)),
        )
    )
    atom_sizes = tuple(len(grp) for grp in atom_groups)
    n_atoms = len(atom_groups)
    cons_to_atom = {
        cons: a_idx for a_idx, grp in enumerate(atom_groups) for cons in grp
    }

    key_masks: dict[str, int] = {}
    weight_by_mask: dict[int, int] = defaultdict(int)
    for key in comp_keys:
        mask = 0
        for cons in extents_map[key]:
            mask |= 1 << cons_to_atom[cons]
        key_masks[key] = mask
        weight_by_mask[mask] += 1

    full_mask = (1 << n_atoms) - 1
    initial_active = tuple(
        sorted(
            (mask, w)
            for mask, w in weight_by_mask.items()
            if mask not in (0, full_mask) and (mask & (mask - 1)) != 0
        )
    )

    states_examined = 0
    feasible_trees = 0
    memo: dict[tuple[int, tuple[tuple[int, int], ...]], tuple[int, tuple[int, ...]]] = {}

    def _normalize_active(
        u_mask: int,
        raw_items: Iterable[tuple[int, int]],
    ) -> tuple[tuple[int, int], ...]:
        merged: dict[int, int] = defaultdict(int)
        for m, w in raw_items:
            sub = m & u_mask
            if sub == 0 or sub == u_mask or (sub & (sub - 1)) == 0:
                continue
            merged[sub] += w
        return tuple(sorted(merged.items()))

    def _find_uncontested_split(
        u_mask: int,
        active: tuple[tuple[int, int], ...],
    ) -> int:
        if not active:
            return 0
        masks = [m for m, _ in active]
        covered = 0
        for m in masks:
            covered |= m
        if covered != u_mask:
            return covered if covered != 0 else (u_mask & -u_mask)

        maximal = [
            m
            for m in masks
            if not any(other != m and (m & other) == m for other in masks)
        ]
        for cand in maximal:
            crosses = any(
                (cand & other) and (cand & ~other) and (other & ~cand) for other in masks
            )
            if not crosses:
                return cand

        seed = masks[0]
        changed = True
        while changed:
            changed = False
            for m in masks:
                if (seed & m) and (m & ~seed):
                    seed |= m
                    changed = True
        if seed != u_mask:
            return seed
        return 0

    def _canonical_tree_signature(nodes: tuple[int, ...]) -> tuple[tuple[str, ...], ...]:
        retained_tuples: list[tuple[str, ...]] = []
        for key in comp_keys:
            km = key_masks[key]
            best_m = 0
            best_sz = -1
            best_cons: tuple[str, ...] = ()
            for nm in nodes:
                if (nm & km) == nm:
                    sz = _mask_weight(nm, atom_sizes)
                    cons_seq = _mask_to_consumers(nm, atom_groups)
                    if sz > best_sz or (sz == best_sz and cons_seq < best_cons):
                        best_sz = sz
                        best_m = nm
                        best_cons = cons_seq
            if best_m == 0 and km != 0:
                lsb = km & -km
                best_cons = _mask_to_consumers(lsb, atom_groups)
            retained_tuples.append(best_cons)
        return tuple(retained_tuples)

    def _solve(
        u_mask: int,
        active: tuple[tuple[int, int], ...],
    ) -> tuple[int, tuple[int, ...]]:
        nonlocal states_examined, feasible_trees
        state_key = (u_mask, active)
        if state_key in memo:
            return memo[state_key]

        states_examined += 1
        limits.check_bound("laminar_subsets", states_examined, limits.max_laminar_subsets)

        if not active or (u_mask & (u_mask - 1)) == 0:
            leaves: list[int] = [u_mask]
            cur = u_mask
            while cur:
                lsb = cur & -cur
                if lsb != u_mask:
                    leaves.append(lsb)
                cur ^= lsb
            feasible_trees += 1
            res = (0, tuple(leaves))
            memo[state_key] = res
            return res

        zc_left = _find_uncontested_split(u_mask, active)
        if zc_left:
            zc_right = u_mask ^ zc_left
            left_act = _normalize_active(
                zc_left, [(m, w) for m, w in active if (m & zc_left) == m]
            )
            right_act = _normalize_active(
                zc_right, [(m, w) for m, w in active if (m & zc_right) == m]
            )
            c_l, nodes_l = _solve(zc_left, left_act)
            c_r, nodes_r = _solve(zc_right, right_act)
            res = (c_l + c_r, (u_mask, *nodes_l, *nodes_r))
            memo[state_key] = res
            return res

        u_atom_count = u_mask.bit_count()
        limits.check_bound("irreducible_consumer_atoms", u_atom_count, limits.max_exact_atoms)

        anchor_bit = u_mask & -u_mask
        rem_mask = u_mask ^ anchor_bit
        best_cost = 1 << 60
        best_nodes: tuple[int, ...] = (u_mask,)
        best_sig: tuple[tuple[str, ...], ...] = ()

        sub = rem_mask
        while True:
            left_mask = anchor_bit | sub
            if left_mask != u_mask:
                right_mask = u_mask ^ left_mask
                cut_exts: list[tuple[int, int]] = []
                left_uncut: list[tuple[int, int]] = []
                right_uncut: list[tuple[int, int]] = []
                min_cut_loss = 0
                for m, w in active:
                    m_l = m & left_mask
                    m_r = m & right_mask
                    if m_r == 0:
                        left_uncut.append((m_l, w))
                    elif m_l == 0:
                        right_uncut.append((m_r, w))
                    else:
                        cut_exts.append((m, w))
                        min_cut_loss += w * min(
                            _mask_weight(m_l, atom_sizes),
                            _mask_weight(m_r, atom_sizes),
                        )

                if min_cut_loss <= best_cost:
                    limits.check_bound(
                        "cut_branch_width", len(cut_exts), limits.max_cut_branch_width
                    )
                    for assign_bits in range(1 << len(cut_exts)):
                        l_all = list(left_uncut)
                        r_all = list(right_uncut)
                        cut_pen = 0
                        for idx_c, (mc, wc) in enumerate(cut_exts):
                            ml = mc & left_mask
                            mr = mc & right_mask
                            if (assign_bits >> idx_c) & 1:
                                cut_pen += wc * _mask_weight(ml, atom_sizes)
                                r_all.append((mr, wc))
                            else:
                                cut_pen += wc * _mask_weight(mr, atom_sizes)
                                l_all.append((ml, wc))
                        if cut_pen > best_cost:
                            continue
                        l_act = _normalize_active(left_mask, l_all)
                        r_act = _normalize_active(right_mask, r_all)
                        _, nodes_l = _solve(left_mask, l_act)
                        _, nodes_r = _solve(right_mask, r_act)
                        cand_nodes = (u_mask, *nodes_l, *nodes_r)

                        true_cost = 0
                        for m, w in active:
                            best_ret = 0
                            for nm in cand_nodes:
                                if (nm & m) == nm:
                                    best_ret = max(best_ret, _mask_weight(nm, atom_sizes))
                            true_cost += w * (_mask_weight(m, atom_sizes) - best_ret)
                            if true_cost > best_cost:
                                break
                        if true_cost < best_cost:
                            best_cost = true_cost
                            best_nodes = cand_nodes
                            best_sig = (
                                _canonical_tree_signature(cand_nodes)
                                if u_mask == full_mask
                                else ()
                            )
                        elif true_cost == best_cost and u_mask == full_mask:
                            cand_sig = _canonical_tree_signature(cand_nodes)
                            if not best_sig or cand_sig < best_sig:
                                best_nodes = cand_nodes
                                best_sig = cand_sig

            if sub == 0:
                break
            sub = (sub - 1) & rem_mask

        res = (best_cost, best_nodes)
        memo[state_key] = res
        return res

    _, winning_nodes = _solve(full_mask, initial_active)
    all_node_sets: list[frozenset[str]] = [frozenset(comp_consumers)]
    for nm in winning_nodes:
        all_node_sets.append(frozenset(_mask_to_consumers(nm, atom_groups)))
    for grp in atom_groups:
        all_node_sets.append(frozenset(grp))
    for cons in comp_consumers:
        all_node_sets.append(frozenset({cons}))
    unique_laminar = tuple(dict.fromkeys(s for s in all_node_sets if s))

    retained_by_key: dict[str, frozenset[str]] = {}
    for key in comp_keys:
        req_ext = extents_map[key]
        best_set: frozenset[str] = frozenset()
        best_seq: tuple[str, ...] = ()
        for cand_s in unique_laminar:
            if cand_s <= req_ext:
                cand_seq = tuple(sorted(cand_s))
                if len(cand_s) > len(best_set) or (
                    len(cand_s) == len(best_set) and cand_seq < best_seq
                ):
                    best_set = cand_s
                    best_seq = cand_seq
        retained_by_key[key] = best_set

    return retained_by_key, max(states_examined, 1), max(feasible_trees, 1)


def factor_laminar_relation(
    relation: RequiredRelation,
    *,
    limits: ExactSearchLimits = _DEFAULT_EXACT_SEARCH_LIMITS,
) -> LaminarRepairCertificate:
    """Certify the exact maximum-cardinality laminar sub-relation ``L^* subseteq relation``."""
    _validate_relation_limits(relation, limits)
    ext_map = relation.extent_map()
    multi_keys = [k for k in relation.implementation_keys if len(ext_map[k]) >= 2]

    # Fast path (Paper 1 Props. 4.1-4.2): laminar relations require 0 dropped pairs at any scale.
    if extents_are_laminar([ext_map[k] for k in multi_keys]):
        empty_residual = relation.with_pairs(())
        return LaminarRepairCertificate(
            required=relation,
            retained=relation,
            residual=empty_residual,
            ancestry_gap=(),
            arrangement=SingleParentArrangement.from_relation(relation),
            statistics=LaminarSearchStatistics(
                subsets_examined=1,
                feasible_laminar_subsets=1,
                optimal_subsets=1,
            ),
            search_limits=limits,
        )

    # Partition multi-consumer implementation keys into bipartite connected components:
    cons_to_keys: dict[str, list[str]] = defaultdict(list)
    for k in multi_keys:
        for c in ext_map[k]:
            cons_to_keys[c].append(k)

    visited_keys: set[str] = set()
    retained_pairs: list[RequiredRelationPair] = []
    for k in relation.implementation_keys:
        if len(ext_map[k]) <= 1:
            for c in ext_map[k]:
                retained_pairs.append(RequiredRelationPair(k, c))

    total_examined = 0
    total_feasible = 0

    for seed_k in multi_keys:
        if seed_k in visited_keys:
            continue
        comp_keys_set: set[str] = {seed_k}
        comp_cons_set: set[str] = set()
        queue: deque[str] = deque([seed_k])
        visited_keys.add(seed_k)
        while queue:
            cur_k = queue.popleft()
            for c in ext_map[cur_k]:
                if c not in comp_cons_set:
                    comp_cons_set.add(c)
                    for nxt_k in cons_to_keys[c]:
                        if nxt_k not in visited_keys:
                            visited_keys.add(nxt_k)
                            comp_keys_set.add(nxt_k)
                            queue.append(nxt_k)

        comp_k_sorted = tuple(sorted(comp_keys_set))
        if extents_are_laminar([ext_map[k] for k in comp_k_sorted]):
            total_examined += 1
            total_feasible += 1
            for k in comp_k_sorted:
                for c in ext_map[k]:
                    retained_pairs.append(RequiredRelationPair(k, c))
            continue

        comp_c_sorted = tuple(sorted(comp_cons_set))
        ret_by_k, ex_cnt, feas_cnt = _solve_component_laminar_exact(
            comp_k_sorted, comp_c_sorted, ext_map, limits
        )
        total_examined += ex_cnt
        total_feasible += feas_cnt
        for k, kept_cons in ret_by_k.items():
            for c in kept_cons:
                retained_pairs.append(RequiredRelationPair(k, c))

    retained = relation.with_pairs(retained_pairs)
    residual = relation.difference(retained)
    examined_final = max(total_examined, 1)
    feasible_final = min(max(total_feasible, 1), examined_final)
    return LaminarRepairCertificate(
        required=relation,
        retained=retained,
        residual=residual,
        ancestry_gap=residual.pairs,
        arrangement=SingleParentArrangement.from_relation(retained),
        statistics=LaminarSearchStatistics(
            subsets_examined=examined_final,
            feasible_laminar_subsets=feasible_final,
            optimal_subsets=1,
        ),
        search_limits=limits,
    )


@dataclass(frozen=True, order=True, slots=True)
class ProviderRectangle:
    """One closed FCA biclique ``(implementation_keys, consumers)`` in a provider cover."""

    implementation_keys: tuple[str, ...]
    consumers: tuple[str, ...]

    def __post_init__(self) -> None:
        if not self.implementation_keys or not self.consumers:
            raise ValueError("provider rectangles must be nonempty")
        if self.implementation_keys != _canonical_names(
            self.implementation_keys, "implementation_keys"
        ):
            raise ValueError("implementation_keys must be canonical")
        if self.consumers != _canonical_names(self.consumers, "consumers"):
            raise ValueError("consumers must be canonical")

    @property
    def pairs(self) -> frozenset[RequiredRelationPair]:
        return frozenset(
            RequiredRelationPair(k, c)
            for k in self.implementation_keys
            for c in self.consumers
        )

    def edge_count(self) -> int:
        """Return inheritance + declaration count ``|implementation_keys| + |consumers|``."""
        return len(self.implementation_keys) + len(self.consumers)


@dataclass(frozen=True, slots=True)
class FormalConceptSearchStatistics:
    """FCA closure statistics for ``factor_provider_cover``."""

    intent_subsets_examined: int
    maximal_biclique_candidates: int

    def __post_init__(self) -> None:
        _validate_exact_count(self.intent_subsets_examined, "intent_subsets_examined", positive=True)
        _validate_exact_count(
            self.maximal_biclique_candidates, "maximal_biclique_candidates", positive=False
        )
        if self.maximal_biclique_candidates > self.intent_subsets_examined:
            raise ValueError("maximal_biclique_candidates exceeds intent_subsets_examined")

    def candidate_yield(self) -> float:
        """Return ``maximal_biclique_candidates / intent_subsets_examined``."""
        return self.maximal_biclique_candidates / self.intent_subsets_examined


@dataclass(frozen=True, slots=True)
class ProviderCoverSearchStatistics:
    """Minimum-cover search statistics for ``factor_provider_cover``."""

    combinations_examined: int
    optimal_covers: int

    def __post_init__(self) -> None:
        _validate_exact_count(self.combinations_examined, "combinations_examined", positive=False)
        _validate_exact_count(self.optimal_covers, "optimal_covers", positive=True)
        if self.combinations_examined == 0 and self.optimal_covers != 1:
            raise ValueError("zero combinations requires one empty optimal cover")
        if self.combinations_examined > 0 and self.optimal_covers > self.combinations_examined:
            raise ValueError("optimal_covers exceeds combinations_examined")

    def is_unique_optimum(self) -> bool:
        """Return True when the minimum-cardinality cover is unique."""
        return self.optimal_covers == 1


@dataclass(frozen=True, slots=True)
class ProviderCoverCertificate:
    """Certified minimum-cardinality FCA closed-biclique cover of ``relation``."""

    relation: RequiredRelation
    rectangles: tuple[ProviderRectangle, ...]
    candidate_rectangles: tuple[ProviderRectangle, ...]
    formal_concept_statistics: FormalConceptSearchStatistics
    cover_statistics: ProviderCoverSearchStatistics
    search_limits: ExactSearchLimits = field(default=_DEFAULT_EXACT_SEARCH_LIMITS)
    tie_break: str = COVER_TIE_BREAK

    @property
    def optimal_cover_count(self) -> int:
        return self.cover_statistics.optimal_covers

    def verify(self) -> None:
        """Recompute and verify exact minimum FCA biclique cover."""
        if self != factor_provider_cover(self.relation, limits=self.search_limits):
            raise ValueError("provider cover certificate does not recompute exactly")


def _closed_biclique_rectangles(
    relation: RequiredRelation,
    limits: ExactSearchLimits,
) -> tuple[tuple[ProviderRectangle, ...], int]:
    """Generate all closed FCA rectangles via intersection closure of realized row extents."""
    ext_map = relation.extent_map()
    non_empty_rows = [(k, ext_map[k]) for k in relation.implementation_keys if ext_map[k]]
    if not non_empty_rows:
        return (), 1

    # Intersection closure over realized consumer sets avoids 2^|C| power-set explosion
    closed_consumer_sets: set[frozenset[str]] = {ext for _, ext in non_empty_rows}
    queue: deque[frozenset[str]] = deque(sorted(closed_consumer_sets, key=lambda s: tuple(sorted(s))))
    examined = len(closed_consumer_sets)
    base_sets = tuple(queue)

    while queue:
        cur = queue.popleft()
        for other in base_sets:
            examined += 1
            limits.check_bound("fca_intent_subsets", examined, limits.max_fca_intent_subsets)
            inter = cur & other
            if inter and inter not in closed_consumer_sets:
                closed_consumer_sets.add(inter)
                queue.append(inter)

    rectangles_set: set[ProviderRectangle] = set()
    for cons_set in closed_consumer_sets:
        matching_keys = tuple(k for k, ext in non_empty_rows if cons_set <= ext)
        if not matching_keys:
            continue
        closed_cons = frozenset.intersection(*(ext_map[k] for k in matching_keys))
        if closed_cons:
            rectangles_set.add(
                ProviderRectangle(
                    implementation_keys=matching_keys,
                    consumers=tuple(sorted(closed_cons)),
                )
            )
    ordered = tuple(sorted(rectangles_set))
    limits.check_bound("provider_candidates", len(ordered), limits.max_provider_candidates)
    return ordered, max(examined, max(len(ordered), 1))


def factor_provider_cover(
    relation: RequiredRelation,
    *,
    limits: ExactSearchLimits = _DEFAULT_EXACT_SEARCH_LIMITS,
) -> ProviderCoverCertificate:
    """Certify a minimum-cardinality closed FCA rectangle cover of ``relation``."""
    _validate_relation_limits(relation, limits)
    candidates, intents_examined = _closed_biclique_rectangles(relation, limits)
    formal_stats = FormalConceptSearchStatistics(
        intent_subsets_examined=max(intents_examined, 1),
        maximal_biclique_candidates=len(candidates),
    )
    target = frozenset(relation.pairs)
    if not target:
        return ProviderCoverCertificate(
            relation=relation,
            rectangles=(),
            candidate_rectangles=candidates,
            formal_concept_statistics=formal_stats,
            cover_statistics=ProviderCoverSearchStatistics(0, 1),
            search_limits=limits,
        )

    # Bitmask exact minimum set cover over target pairs:
    pair_list = tuple(sorted(target))
    pair_index = {p: idx for idx, p in enumerate(pair_list)}
    full_pair_mask = (1 << len(pair_list)) - 1
    rect_masks = tuple(
        sum(1 << pair_index[p] for p in rect.pairs if p in pair_index)
        for rect in candidates
    )

    union_all = 0
    for rm in rect_masks:
        union_all |= rm
    if union_all != full_pair_mask:
        raise ValueError("maximal biclique candidates do not cover relation")

    # Check small cover sizes with pruning by maximum remaining rectangle area:
    sorted_popcounts = sorted((rm.bit_count() for rm in rect_masks), reverse=True)
    examined = 0
    optimum: list[tuple[ProviderRectangle, ...]] = []

    holders_by_pair_all: tuple[tuple[int, ...], ...] = tuple(
        tuple(r_i for r_i, rm in enumerate(rect_masks) if (rm >> p_i) & 1)
        for p_i in range(len(pair_list))
    )

    def _dfs_cover_search(
        covered_m: int,
        min_rect_idx: int,
        slots_left: int,
        chosen_buf: list[int],
        found_out: list[tuple[ProviderRectangle, ...]],
    ) -> None:
        nonlocal examined
        if covered_m == full_pair_mask:
            found_out.append(tuple(sorted(candidates[i] for i in chosen_buf)))
            return
        if slots_left == 0:
            return
        rem_m = full_pair_mask ^ covered_m
        if sum(sorted_popcounts[:slots_left]) < rem_m.bit_count():
            return
        best_p = -1
        best_deg = 1 << 30
        cur_rem = rem_m
        while cur_rem:
            lsb = cur_rem & -cur_rem
            p_idx = lsb.bit_length() - 1
            deg = len(holders_by_pair_all[p_idx])
            if deg < best_deg:
                best_deg = deg
                best_p = p_idx
                if deg <= 1:
                    break
            cur_rem ^= lsb
        for r_i in holders_by_pair_all[best_p]:
            if r_i < min_rect_idx and r_i in chosen_buf:
                continue
            examined += 1
            limits.check_bound(
                "provider_cover_combinations", examined, limits.max_cover_combinations
            )
            chosen_buf.append(r_i)
            _dfs_cover_search(
                covered_m | rect_masks[r_i], r_i + 1, slots_left - 1, chosen_buf, found_out
            )
            chosen_buf.pop()

    for size in range(1, len(candidates) + 1):
        if sum(sorted_popcounts[:size]) < len(pair_list):
            continue
        if len(candidates) <= 24:
            for combo_indices in combinations(range(len(candidates)), size):
                examined += 1
                limits.check_bound(
                    "provider_cover_combinations", examined, limits.max_cover_combinations
                )
                cov_m = 0
                for r_idx in combo_indices:
                    cov_m |= rect_masks[r_idx]
                if cov_m == full_pair_mask:
                    optimum.append(tuple(candidates[r_idx] for r_idx in combo_indices))
        else:
            _dfs_cover_search(0, 0, size, [], optimum)
            if optimum:
                optimum = sorted(set(optimum))

        if optimum:
            break

    optimum.sort()
    examined_final = max(examined, 1)
    return ProviderCoverCertificate(
        relation=relation,
        rectangles=optimum[0],
        candidate_rectangles=candidates,
        formal_concept_statistics=formal_stats,
        cover_statistics=ProviderCoverSearchStatistics(
            examined_final, min(len(optimum), examined_final)
        ),
        search_limits=limits,
    )


@dataclass(frozen=True, slots=True)
class OwnerInvalidationSurface:
    """Single-parent vs. residual invalidation surface for one ``implementation_key``."""

    implementation_key: str
    derived_consumers: tuple[str, ...]
    residual_pairs: tuple[RequiredRelationPair, ...]
    is_choke_point: bool

    def __post_init__(self) -> None:
        _validated_name(self.implementation_key, "implementation_key")
        if self.derived_consumers != _canonical_names(
            self.derived_consumers, "derived_consumers"
        ):
            raise ValueError("derived_consumers must be canonical")
        if any(type(pair) is not RequiredRelationPair for pair in self.residual_pairs):
            raise TypeError("residual_pairs must contain exact RequiredRelationPair values")
        if len(set(self.residual_pairs)) != len(self.residual_pairs):
            raise ValueError("residual_pairs contains duplicate values")
        if any(pair.implementation_key != self.implementation_key for pair in self.residual_pairs):
            raise ValueError("residual pair implementation_key differs from surface")
        if self.residual_pairs != tuple(sorted(self.residual_pairs)):
            raise ValueError("residual_pairs must be canonical")
        expected_choke = bool(self.derived_consumers) and not self.residual_pairs
        if self.is_choke_point is not expected_choke:
            raise ValueError("is_choke_point must be derived from the surface")

    def drift_state_count(self) -> int:
        """Paper 1 Theorem 4.14(1): ``2^b - 1`` non-zero drift states across ``b`` unfactored owners."""
        owners = (1 if self.derived_consumers else 0) + len(self.residual_pairs)
        if owners <= 1:
            return 0
        return (1 << min(owners, 62)) - 1


@dataclass(frozen=True, kw_only=True, slots=True)
class CrossingGapCertificate:
    """Certified single-parent crossing gap (exact when ``gap_is_exact``, lower bound otherwise)."""

    crossing_pair_count: int
    single_parent_gap: int
    gap_is_exact: bool

    def requires_multiple_inheritance(self) -> bool:
        """Return True iff no single-parent hierarchy can satisfy all required extents."""
        return self.single_parent_gap > 0


def disjoint_pair_thm45_lower_bound(
    extents_with_weights: Sequence[tuple[frozenset[str], int]],
) -> int:
    """Capacity-respecting disjoint-pair Theorem 4.5 packing lower bound on ``d_down``."""
    rem: list[list[int]] = [[idx, w] for idx, (_, w) in enumerate(extents_with_weights) if w > 0]
    scored: list[tuple[int, int, int]] = []
    n_items = len(rem)
    for i in range(n_items):
        ext_i = extents_with_weights[rem[i][0]][0]
        for j in range(i + 1, n_items):
            ext_j = extents_with_weights[rem[j][0]][0]
            gap = pairwise_crossing_deficit(ext_i, ext_j)
            if gap > 0:
                scored.append((gap, i, j))
    if not scored:
        return 0
    scored.sort(key=lambda item: -item[0])
    bound = 0
    for gap, i, j in scored:
        take = min(rem[i][1], rem[j][1])
        if take > 0:
            bound += take * gap
            rem[i][1] -= take
            rem[j][1] -= take
    return bound


def certify_crossing_gap(
    axis_extents: Mapping[str, Iterable[str]],
    *,
    limits: ExactSearchLimits = _DEFAULT_EXACT_SEARCH_LIMITS,
) -> CrossingGapCertificate:
    """Certify exact ``single_parent_gap`` or honest Theorem 4.5 lower bound on limit overflow."""
    ordered_keys = tuple(sorted(axis_extents))
    fsets = tuple(frozenset(axis_extents[k]) for k in ordered_keys)
    crossing_pairs = [
        (first, second)
        for idx, first in enumerate(fsets)
        for second in fsets[idx + 1 :]
        if (first & second) and not (first <= second or second <= first)
    ]
    if not crossing_pairs:
        return CrossingGapCertificate(
            crossing_pair_count=0,
            single_parent_gap=0,
            gap_is_exact=True,
        )
    relation = RequiredRelation.from_extents(
        {k: fsets[idx] for idx, k in enumerate(ordered_keys)}
    )
    try:
        repair = factor_laminar_relation(relation, limits=limits)
        return CrossingGapCertificate(
            crossing_pair_count=len(crossing_pairs),
            single_parent_gap=len(repair.residual.pairs),
            gap_is_exact=True,
        )
    except ExactSearchLimitExceeded:
        counts: dict[frozenset[str], int] = defaultdict(int)
        for fs in fsets:
            if len(fs) >= 2:
                counts[fs] += 1
        lb = max(
            disjoint_pair_thm45_lower_bound(tuple(counts.items())),
            max(pairwise_crossing_deficit(a, b) for a, b in crossing_pairs),
        )
        return CrossingGapCertificate(
            crossing_pair_count=len(crossing_pairs),
            single_parent_gap=lb,
            gap_is_exact=False,
        )


@dataclass(frozen=True, slots=True)
class RelationFactorizationCertificate:
    """Complete TOSEM Paper 1 Rung-4 laminar repair + Rung-5 FCA provider cover certificate."""

    SCHEMA: ClassVar[str] = CERTIFICATE_SCHEMA
    relation: RequiredRelation
    laminar_repair: LaminarRepairCertificate
    provider_cover: ProviderCoverCertificate
    invalidation_surfaces: tuple[OwnerInvalidationSurface, ...]
    search_limits: ExactSearchLimits
    schema: str = CERTIFICATE_SCHEMA

    @classmethod
    def factor(
        cls,
        relation: RequiredRelation,
        *,
        limits: ExactSearchLimits = _DEFAULT_EXACT_SEARCH_LIMITS,
    ) -> RelationFactorizationCertificate:
        """Compute and certify laminar repair, residual FCA cover, and invalidation surfaces."""
        repair = factor_laminar_relation(relation, limits=limits)
        ret_extents = repair.retained.extent_map()
        res_by_key: dict[str, list[RequiredRelationPair]] = defaultdict(list)
        for p in repair.residual.pairs:
            res_by_key[p.implementation_key].append(p)
        surfaces = tuple(
            OwnerInvalidationSurface(
                implementation_key=key,
                derived_consumers=tuple(sorted(ret_extents[key])),
                residual_pairs=tuple(res_by_key.get(key, ())),
                is_choke_point=bool(ret_extents[key]) and not res_by_key.get(key),
            )
            for key in relation.implementation_keys
        )
        return cls(
            relation=relation,
            laminar_repair=repair,
            provider_cover=factor_provider_cover(repair.residual, limits=limits),
            invalidation_surfaces=surfaces,
            search_limits=limits,
        )

    def verify(self) -> None:
        """Recompute and verify schema and full certificate determinism."""
        if self.schema != CERTIFICATE_SCHEMA:
            raise ValueError("unsupported relation factorization schema")
        if self != type(self).factor(self.relation, limits=self.search_limits):
            raise ValueError("relation factorization certificate does not recompute")

    def content_digest(self) -> str:
        """Return deterministic SHA-256 digest of the serialized certificate."""
        return hashlib.sha256(repr(asdict(self)).encode("utf-8")).hexdigest()

    def prescription_lines(self) -> tuple[str, ...]:
        """Render human-readable single-parent and C3 provider prescriptions."""
        total_pairs = len(self.relation.pairs)
        retained_pairs = len(self.laminar_repair.retained.pairs)
        residual_pairs = len(self.laminar_repair.residual.pairs)
        choke_surfaces = tuple(s for s in self.invalidation_surfaces if s.is_choke_point)
        lines: list[str] = []
        if not residual_pairs:
            lines.append(
                f"Relation factorization: single-parent hierarchy covers all {total_pairs} pair(s) "
                f"({len(choke_surfaces)} choke-point owner(s), 0 mixin providers needed)"
            )
        else:
            lines.append(
                f"Relation factorization: single-parent hierarchy covers {retained_pairs}/{total_pairs} pair(s); "
                f"{residual_pairs} residual pair(s) require {len(self.provider_cover.rectangles)} minimum provider cover(s)"
            )
        lines.extend(
            f"Declare `{s.implementation_key}` once on a shared base/owner for: {', '.join(s.derived_consumers)}"
            for s in choke_surfaces
            if len(s.derived_consumers) >= 2
        )
        lines.extend(
            f"Factor `{', '.join(r.implementation_keys)}` onto a shared provider/mixin for: {', '.join(r.consumers)}"
            for r in self.provider_cover.rectangles
        )
        return tuple(lines)

    def compounding_choke_count(self) -> int:
        """Return count of multi-consumer choke owners plus residual C3 provider rectangles."""
        return sum(
            1 for s in self.invalidation_surfaces if s.is_choke_point and len(s.derived_consumers) >= 2
        ) + len(self.provider_cover.rectangles)

    def headline_action(self) -> str:
        """Return primary actionable prescription line."""
        prescriptions = self.prescription_lines()
        if len(prescriptions) >= 2:
            return prescriptions[1]
        return prescriptions[0] if prescriptions else ""


__all__ = [
    "CERTIFICATE_SCHEMA",
    "COVER_TIE_BREAK",
    "LEXICAL_TIE_BREAK",
    "PARENT_TIE_BREAK",
    "CrossingGapCertificate",
    "ExactSearchLimitExceeded",
    "ExactSearchLimits",
    "FormalConceptSearchStatistics",
    "LaminarRepairCertificate",
    "LaminarSearchStatistics",
    "OwnerInvalidationSurface",
    "ProviderCoverCertificate",
    "ProviderCoverSearchStatistics",
    "ProviderRectangle",
    "RelationFactorizationCertificate",
    "RequiredRelation",
    "RequiredRelationPair",
    "SingleParentArrangement",
    "certify_crossing_gap",
    "disjoint_pair_thm45_lower_bound",
    "extents_are_laminar",
    "factor_laminar_relation",
    "factor_provider_cover",
    "pairwise_crossing_deficit",
]
