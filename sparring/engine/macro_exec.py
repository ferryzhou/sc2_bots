"""Pure-Python macro execution primitives for milestone-driven timings.

Zero ``sc2`` or ``ares`` imports: shared by ``SparringController`` and
``TacticalController`` and independently unit-testable in bare Python.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Callable, Sequence

from .catalog import UPGRADES
from .conditions import GameSnapshot, evaluate_condition
from .enums import PlacementMode, SparringRace
from .schema import ConditionSpec, EconomyConfig, ProductionConfig

_NON_WARPGATE_PROD = frozenset(
    {"GATEWAY", "WARPGATE", "ROBOTICSFACILITY", "STARGATE", "BARRACKS", "FACTORY", "STARPORT"}
)


@dataclass(frozen=True)
class PendingReservation:
    """Single highest-priority unaffordable item reserved in the step budget."""

    key: str
    minerals: int
    vespene: int
    blocks_workers: bool = False
    blocks_army: bool = True
    structure: str | None = None
    placement: PlacementMode | None = None
    placement_offset: float | None = None
    is_expand: bool = False


def _type_name(obj: Any) -> str:
    tid = getattr(obj, "type_id", obj)
    return getattr(tid, "name", str(tid)).upper()


def compute_dynamic_supply_buffer(
    race: SparringRace,
    eco: EconomyConfig,
    snap: GameSnapshot,
    ready_structures: Sequence[Any],
) -> tuple[int, int]:
    """Compute ``(needed_supply_buffer, effective_max_pending)`` from active burn rate."""
    if snap.supply_used < 18:
        return (eco.supply_buffer, eco.max_pending_supply)

    cycle_s = 21.0 if race == SparringRace.TERRAN else 18.0
    worker_burn = (
        snap.bases_ready * (cycle_s / 12.0)
        if snap.workers < eco.target_workers
        else 0.0
    )

    if race == SparringRace.ZERG:
        has_pool = any(_type_name(s) == "SPAWNINGPOOL" for s in ready_structures)
        prod_burn = snap.bases_ready * 2.5 if has_pool else 0.0
    else:
        slots = 0
        for s in ready_structures:
            nm = _type_name(s)
            if nm in _NON_WARPGATE_PROD:
                slots += 1
                if nm in ("BARRACKS", "FACTORY", "STARPORT") and getattr(s, "has_reactor", False):
                    slots += 1
        prod_burn = slots * 1.6

    buf = min(24, max(eco.supply_buffer, int(math.ceil(worker_burn + prod_burn))))
    max_pend = max(eco.max_pending_supply, 2 if buf >= 10 else 1, 3 if buf >= 18 else 1)
    return (buf, max_pend)


def compute_addon_slot_reservations(
    race: SparringRace,
    prod: ProductionConfig,
    snap: GameSnapshot,
    started_count_fn: Callable[[str], int],
    addon_map: dict[tuple[str, Any], str],
    techlab_enum: Any,
    reactor_enum: Any,
) -> dict[str, int]:
    """Return unstarted add-on count needed per Terran production structure."""
    out: dict[str, int] = {}
    if race != SparringRace.TERRAN:
        return out
    for target in prod.structures:
        if not evaluate_condition(target.when, snap):
            continue
        need = 0
        if target.techlab_count is not None:
            tl_name = addon_map.get((target.structure, techlab_enum))
            if tl_name is not None:
                need += max(0, target.techlab_count - started_count_fn(tl_name))
        if target.reactor_count is not None:
            rc_name = addon_map.get((target.structure, reactor_enum))
            if rc_name is not None:
                need += max(0, target.reactor_count - started_count_fn(rc_name))
        if need > 0:
            out[target.structure] = min(1, out.get(target.structure, 0) + need)
    return out


def should_pre_dispatch(
    minerals: float,
    vespene: float,
    cost_m: float,
    cost_g: float,
    mineral_rate_per_s: float,
    walk_dist: float,
    worker_speed: float = 3.8,
    lead_margin_s: float = 1.0,
) -> bool:
    """Return True when a builder should start walking before resources fully arrive."""
    walk_s = walk_dist / max(0.5, worker_speed)
    rate = max(5.0, mineral_rate_per_s)
    m_threshold = max(0.0, cost_m - rate * (walk_s + lead_margin_s))
    g_threshold = max(0.0, cost_g - 25.0)
    return minerals >= m_threshold and vespene >= g_threshold


def extract_trigger_upgrades(cond: ConditionSpec | None) -> list[str]:
    """Recursively collect unique upgrade names referenced by ``cond`` (skipping negations)."""
    seen: set[str] = set()
    ordered: list[str] = []

    def _walk(c: ConditionSpec | None) -> None:
        if c is None:
            return
        for upg in c.has_upgrades:
            u = str(upg).upper()
            if u not in seen:
                seen.add(u)
                ordered.append(u)
        for sub in c.all_of:
            _walk(sub)
        for sub in c.any_of:
            _walk(sub)

    _walk(cond)
    return ordered


def should_pre_march(
    req_upgrades: Sequence[str],
    completed_upgrades: set[str],
    upgrade_progress: dict[str, float],
    lead_s: float,
    army_count: int,
    min_army: int = 4,
) -> bool:
    """Return True when required timing upgrades are within ``lead_s`` of completion."""
    if lead_s <= 0.0 or not req_upgrades or army_count < min_army:
        return False
    any_researching = False
    for upg in req_upgrades:
        if upg in completed_upgrades:
            continue
        prog = float(upgrade_progress.get(upg, 0.0))
        if prog <= 0.0 or prog >= 1.0:
            return False
        spec = UPGRADES.get(upg)
        total_s = spec.research_time_s if spec is not None else 90.0
        rem_s = (1.0 - prog) * total_s
        if rem_s > lead_s:
            return False
        any_researching = True
    return any_researching or all(u in completed_upgrades for u in req_upgrades)


__all__ = [
    "PendingReservation",
    "compute_addon_slot_reservations",
    "compute_dynamic_supply_buffer",
    "extract_trigger_upgrades",
    "should_pre_dispatch",
    "should_pre_march",
]
