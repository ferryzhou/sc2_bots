"""Isolated Zealot micro skill (extracted from ``archon/bot/skills/zealot.py``).

Core behaviors:
- Charge immediately into enemy lines without pre-engagement move delays.
- Prioritize Siege Tanks and high-value frontline/ranged threats.
- Spread melee assignments by target radius slot capacity to reduce body-blocking.
- Shared per-tick anti-overkill ledger strictly write-gated on melee swing.
- Pull back critically wounded Zealots taking fire when healthy allies are engaged.
- Never issue move commands in melee range that cancel the 2-hit Psi Blades swing.
"""

from __future__ import annotations

from typing import Any

from ..base import (
    DANGER_EFFECT_RADIUS,
    DamageTracker,
    UnitSkill,
    can_shoot_target,
    collect_danger_effects,
    dodge_effect_point,
    effective_range,
    estimate_unit_damage,
    get_tick_damage_ledger,
    record_assigned_damage,
    safe_retreat_point,
)
from ..types import MicroConfig, SkillContext, type_name

ZEALOT_PRIORITY: dict[str, float] = {
    "SIEGETANKSIEGED": 78.0,
    "SIEGETANK": 64.0,
    "IMMORTAL": 28.0,
    "COLOSSUS": 26.0,
    "MARAUDER": 20.0,
    "MARINE": 20.0,
    "STALKER": 18.0,
    "HYDRALISK": 26.0,
    "LURKERMPBURROWED": 32.0,
    "BANELING": -25.0,
}

_NON_RANGED_ALLIES = frozenset(
    {
        "ZEALOT",
        "DARKTEMPLAR",
        "PROBE",
        "OBSERVER",
        "HIGHTEMPLAR",
        "WARPPRISM",
        "WARPPRISMPHASING",
        "DISRUPTOR",
        "DISRUPTORPHASED",
    }
)


def _melee_slot_capacity(enemy: Any) -> int:
    """Estimate how many Zealots can swing at ``enemy`` simultaneously without body-blocking."""
    if type_name(enemy) in ("SIEGETANKSIEGED", "SIEGETANK", "THOR", "ULTRALISK", "COLOSSUS"):
        return 3
    rad = float(getattr(enemy, "radius", 0.5))
    if rad >= 0.7:
        return 3
    if rad >= 0.5:
        return 2
    return 1


class ZealotSkill(UnitSkill):
    """Race-agnostic Zealot skill preserving Charge and non-cancel swing invariants."""

    name = "zealot"
    unit_types = ("ZEALOT",)

    def __init__(self, config: MicroConfig | None = None) -> None:
        self.config = config or MicroConfig()
        self._dmg_tracker = DamageTracker()

    def reset(self) -> None:
        self._dmg_tracker.reset()

    def execute(self, ctx: SkillContext) -> None:
        units = list(ctx.units)
        if not units:
            return
        ground_enemies = [
            e for e in ctx.enemies if not bool(getattr(e, "is_flying", False)) and can_shoot_target(units[0], e)
        ]
        if not ground_enemies:
            for u in units:
                if float(u.distance_to(ctx.target)) > 4.0:
                    u.attack(ctx.target)
            return

        bot = ctx.bot
        now = float(getattr(bot, "time", 0.0))
        game_step = float(getattr(getattr(bot, "client", None), "game_step", 4))
        ready_cd = game_step + 2.0

        self._dmg_tracker.update(units, now, min_delta=2.0, ttl=5.0)
        danger_zones = collect_danger_effects(bot, ctx.enemies, include_novas=True)
        # Never make charging Zealots flee friendly High Templar Psi Storms.
        if danger_zones and any(type_name(a) == "HIGHTEMPLAR" for a in ctx.allies):
            storm_positions: set[tuple[float, float]] = set()
            state = getattr(bot, "state", None)
            for eff in getattr(state, "effects", ()) or ():
                if type_name(getattr(eff, "id", eff)) == "PSISTORMPERSISTENT":
                    for pos in getattr(eff, "positions", ()) or ():
                        storm_positions.add((round(float(pos.x), 2), round(float(pos.y), 2)))
            if storm_positions:
                storm_rad = DANGER_EFFECT_RADIUS["PSISTORMPERSISTENT"]
                danger_zones = [
                    (pos, rad)
                    for pos, rad in danger_zones
                    if not (
                        abs(rad - storm_rad) < 1e-6
                        and (round(float(pos.x), 2), round(float(pos.y), 2)) in storm_positions
                    )
                ]
        ledger = get_tick_damage_ledger(bot)
        has_ranged_allies = any(type_name(a) not in _NON_RANGED_ALLIES for a in ctx.allies)
        healthy_zealots = sum(
            1 for u in units if (float(getattr(u, "health", 0.0)) + float(getattr(u, "shield", 0.0))) >= 70.0
        )

        units_sorted = sorted(
            units,
            key=lambda u: (min(float(u.distance_to(e)) for e in ground_enemies), u.tag),
        )
        assigned_count: dict[int, int] = {}

        for u in units_sorted:
            nearby = [e for e in ground_enemies if float(u.distance_to(e)) <= 15.0]
            if not nearby:
                closest_e = min(ground_enemies, key=lambda e: float(u.distance_to(e)))
                u.attack(closest_e.position)
                continue

            w_cd = float(getattr(u, "weapon_cooldown", 0.0))
            in_melee = any(float(u.distance_to(e)) <= effective_range(u, e) + 0.5 for e in nearby)

            if danger_zones and (w_cd > ready_cd or not in_melee):
                dodge_pt = dodge_effect_point(bot, u, danger_zones, ctx.retreat_point)
                if dodge_pt is not None:
                    u.move(dodge_pt)
                    continue

            recently_hit = self._dmg_tracker.recently_hit(u.tag, now, window=0.65)
            u_shield = float(getattr(u, "shield", 0.0))
            u_health = float(getattr(u, "health", 0.0))
            if (
                not in_melee
                and healthy_zealots >= 2
                and u_shield <= 5.0
                and u_health <= 45.0
                and (recently_hit or u_health <= 30.0)
            ):
                shooters = [e for e in nearby if float(u.distance_to(e)) <= effective_range(e, u) + 1.8]
                if shooters:
                    pt = safe_retreat_point(bot, u, shooters, distance=4.5, fallback=ctx.retreat_point)
                    u.move(pt)
                    continue

            target = self._pick_surround_target(u, nearby, assigned_count, ledger, has_ranged_allies)
            if target is None:
                u.attack(ctx.target)
                continue

            assigned_count[target.tag] = assigned_count.get(target.tag, 0) + 1
            u.attack(target)

            rng = effective_range(u, target)
            if w_cd <= ready_cd and float(u.distance_to(target)) <= rng + 0.35:
                record_assigned_damage(ledger, target.tag, estimate_unit_damage(u, target))

    @staticmethod
    def _pick_surround_target(
        unit: Any,
        nearby: list[Any],
        assigned_count: dict[int, int],
        ledger: dict[int, float],
        has_ranged_allies: bool,
    ) -> Any | None:
        has_combat = any(not bool(getattr(e, "is_structure", False)) for e in nearby)
        best: Any = None
        best_score = -1e9

        for e in nearby:
            dist = float(unit.distance_to(e))
            rng = effective_range(unit, e)
            cap = _melee_slot_capacity(e)
            cur_assigned = assigned_count.get(e.tag, 0)

            slot_penalty = -28.0 * (cur_assigned - cap + 1) if cur_assigned >= cap else 0.0

            hp_max = max(1.0, float(getattr(e, "health_max", 1.0)) + float(getattr(e, "shield_max", 0.0)))
            cur_hp = float(getattr(e, "health", 0.0)) + float(getattr(e, "shield", 0.0))
            rem_hp = cur_hp - ledger.get(e.tag, 0.0)
            overkill_penalty = -18.0 if (rem_hp <= 0.0 and dist <= rng + 0.6) else 0.0

            in_range_bonus = 36.0 if dist <= rng + 0.35 else 0.0
            hp_frac = max(0.0, rem_hp) / hp_max
            low_hp_bonus = 24.0 * (1.0 - hp_frac) if cur_assigned == 0 else 5.0 * (1.0 - hp_frac)

            ename = type_name(e)
            type_bonus = ZEALOT_PRIORITY.get(ename, 0.0)
            if ename == "BANELING" and has_ranged_allies:
                type_bonus -= 20.0
            struct_penalty = -40.0 if (has_combat and getattr(e, "is_structure", False)) else 0.0

            score = (
                overkill_penalty
                + in_range_bonus
                + low_hp_bonus
                + type_bonus
                + struct_penalty
                + slot_penalty
                - 3.6 * dist
            )
            if score > best_score:
                best_score = score
                best = e

        return best


__all__ = ["ZEALOT_PRIORITY", "ZealotSkill"]
