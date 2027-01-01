"""Pure-Python game-state snapshot, condition evaluator, and phase selector."""

from __future__ import annotations

from dataclasses import dataclass, field

from .schema import ConditionSpec, PhaseConfig


@dataclass
class GameSnapshot:
    """Result-blind state snapshot consumed by conditions and phase transitions."""

    time_s: float = 0.0
    supply_used: int = 0
    supply_cap: int = 0
    supply_left: int = 0
    workers: int = 0
    army_supply: float = 0.0
    minerals: int = 0
    vespene: int = 0
    bases_total: int = 0
    bases_ready: int = 0
    unit_counts: dict[str, int] = field(default_factory=dict)
    structure_counts_ready: dict[str, int] = field(default_factory=dict)
    structure_counts_total: dict[str, int] = field(default_factory=dict)
    completed_upgrades: set[str] = field(default_factory=set)
    pending_upgrades: set[str] = field(default_factory=set)
    opening_complete: bool = False


def evaluate_condition(cond: ConditionSpec | None, snap: GameSnapshot) -> bool:
    """Evaluate a composable ``ConditionSpec`` against ``snap``.

    ``None`` or an empty ``ConditionSpec()`` evaluates to ``True``.
    """
    if cond is None:
        return True

    if cond.min_time_s is not None and snap.time_s < cond.min_time_s:
        return False
    if cond.max_time_s is not None and snap.time_s > cond.max_time_s:
        return False

    if cond.min_supply is not None and snap.supply_used < cond.min_supply:
        return False
    if cond.max_supply is not None and snap.supply_used > cond.max_supply:
        return False

    if cond.min_workers is not None and snap.workers < cond.min_workers:
        return False
    if cond.max_workers is not None and snap.workers > cond.max_workers:
        return False

    if cond.min_army_supply is not None and snap.army_supply < cond.min_army_supply:
        return False
    if cond.max_army_supply is not None and snap.army_supply > cond.max_army_supply:
        return False

    if cond.min_bases is not None and snap.bases_total < cond.min_bases:
        return False
    if cond.max_bases is not None and snap.bases_total > cond.max_bases:
        return False
    if cond.min_ready_bases is not None and snap.bases_ready < cond.min_ready_bases:
        return False

    if cond.min_minerals is not None and snap.minerals < cond.min_minerals:
        return False
    if cond.min_vespene is not None and snap.vespene < cond.min_vespene:
        return False

    if cond.opening_complete is not None and snap.opening_complete != cond.opening_complete:
        return False

    for unit, min_cnt in cond.min_units.items():
        if snap.unit_counts.get(unit, 0) < min_cnt:
            return False
    for unit, max_cnt in cond.max_units.items():
        if snap.unit_counts.get(unit, 0) > max_cnt:
            return False

    for struct in cond.has_structures:
        if snap.structure_counts_ready.get(struct, 0) < 1:
            return False
    for struct in cond.has_structures_started:
        if snap.structure_counts_total.get(struct, 0) < 1:
            return False
    for struct, min_cnt in cond.min_structures.items():
        if snap.structure_counts_total.get(struct, 0) < min_cnt:
            return False

    for upg in cond.has_upgrades:
        if upg not in snap.completed_upgrades:
            return False
    for upg in cond.has_upgrades_started:
        if upg not in snap.completed_upgrades and upg not in snap.pending_upgrades:
            return False

    if cond.all_of and not all(evaluate_condition(c, snap) for c in cond.all_of):
        return False
    if cond.any_of and not any(evaluate_condition(c, snap) for c in cond.any_of):
        return False
    if cond.not_condition is not None and evaluate_condition(cond.not_condition, snap):
        return False

    return True


def select_active_phase(
    phases: list[PhaseConfig],
    current_idx: int | None,
    snap: GameSnapshot,
) -> int | None:
    """Select the active strategy phase index given ``current_idx`` and ``snap``.

    Progression is monotonic forward by default: once entered, a phase remains
    active unless a later phase matches, or the current phase sets
    ``allow_backward=True`` and its ``enter_when`` condition becomes false.
    """
    if not phases:
        return None

    # Allow leaving the current phase if backward transitions are explicitly enabled.
    effective_idx = current_idx
    if (
        effective_idx is not None
        and 0 <= effective_idx < len(phases)
        and phases[effective_idx].allow_backward
        and not evaluate_condition(phases[effective_idx].enter_when, snap)
    ):
        # Fall back to the highest earlier phase whose enter_when holds, else None.
        fallback: int | None = None
        for idx in range(effective_idx - 1, -1, -1):
            if evaluate_condition(phases[idx].enter_when, snap):
                fallback = idx
                break
        effective_idx = fallback

    # Scan forward for the highest later phase whose enter_when is satisfied.
    start = 0 if effective_idx is None else effective_idx + 1
    chosen = effective_idx
    for idx in range(start, len(phases)):
        if evaluate_condition(phases[idx].enter_when, snap):
            chosen = idx
    return chosen


__all__ = ["GameSnapshot", "evaluate_condition", "select_active_phase"]
