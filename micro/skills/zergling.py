"""Isolated Zergling micro skill built on ``micro/base.py``.

Core behaviors:
- Sort closest-to-enemy Lings first so frontline units claim natural melee slots.
- Radius-aware slot-capacity target spreading to cut body-blocking and wrap enemies.
- Pathable flank/move-past wrap-around for trailing Lings behind frontliners or
  chasing retreating ranged units.
- Shared per-tick anti-overkill ledger write-gated strictly on melee swing.
- AoE dodging when not mid-swing and brief wounded Ling pullback behind healthy pack.
"""

from __future__ import annotations

import math
from typing import Any

from ..base import (
    DamageTracker,
    UnitSkill,
    VelocityTracker,
    can_shoot_target,
    collect_danger_effects,
    dodge_effect_point,
    effective_range,
    estimate_unit_damage,
    get_tick_damage_ledger,
    is_pathable_or_flyable,
    record_assigned_damage,
    safe_retreat_point,
)
from ..types import MicroConfig, SkillContext, make_point, type_name

ZERGLING_PRIORITY: dict[str, float] = {
    "SIEGETANKSIEGED": 65.0,
    "SIEGETANK": 50.0,
    "IMMORTAL": 30.0,
    "STALKER": 26.0,
    "MARINE": 24.0,
    "MARAUDER": 20.0,
    "PROBE": 18.0,
    "SCV": 18.0,
    "DRONE": 18.0,
    "BANELING": -35.0,
}

_LARGE_SLOT_TYPES = frozenset({"SIEGETANKSIEGED", "SIEGETANK", "IMMORTAL", "COLOSSUS", "THOR", "ULTRALISK"})


def _ling_slot_capacity(enemy: Any) -> int:
    """Estimate how many Zerglings can surround ``enemy`` simultaneously."""
    ename = type_name(enemy)
    if ename in _LARGE_SLOT_TYPES:
        return 6 if ename in ("THOR", "ULTRALISK", "COLOSSUS") else 5
    rad = float(getattr(enemy, "radius", 0.5))
    if rad >= 0.7:
        return 5
    if rad >= 0.5:
        return 4
    return 3


class ZerglingSkill(UnitSkill):
    """Zergling surround/wrap-around contact micro skill."""

    name = "zergling"
    unit_types = ("ZERGLING",)

    def __init__(self, config: MicroConfig | None = None) -> None:
        self.config = config or MicroConfig()
        self._dmg_tracker = DamageTracker()
        self._vel_tracker = VelocityTracker()

    def reset(self) -> None:
        self._dmg_tracker.reset()
        self._vel_tracker.reset()

    def _compute_flank_point(
        self,
        bot: Any,
        u: Any,
        target: Any,
        enemy_vel: dict[int, tuple[float, float]],
    ) -> Any | None:
        """Compute a pathable point just past and laterally offset from a fleeing target."""
        lead_pt = self._vel_tracker.intercept_point(bot, target, enemy_vel, 0.35)
        dx = float(lead_pt.x) - float(u.position.x)
        dy = float(lead_pt.y) - float(u.position.y)
        d = math.hypot(dx, dy)
        if d < 0.2:
            return None
        ux, uy = dx / d, dy / d
        sign = 1.0 if (int(u.tag) % 2 == 0) else -1.0
        px, py = -uy * sign, ux * sign
        past = min(0.55, self.config.ling_surround_past_dist)
        lat = min(0.70, self.config.ling_flank_offset)
        cand = make_point(
            float(lead_pt.x) + ux * past + px * lat,
            float(lead_pt.y) + uy * past + py * lat,
            u.position,
        )
        if is_pathable_or_flyable(bot, u, cand):
            return cand
        alt = make_point(
            float(lead_pt.x) + ux * past - px * lat,
            float(lead_pt.y) + uy * past - py * lat,
            u.position,
        )
        return alt if is_pathable_or_flyable(bot, u, alt) else None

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
        ready_cd = game_step + 1.5

        self._dmg_tracker.update(units, now, min_delta=2.0, ttl=5.0)
        enemy_vel = self._vel_tracker.update(ground_enemies, now, ttl=5.0)
        danger_zones = collect_danger_effects(bot, ctx.enemies, include_novas=True)
        ledger = get_tick_damage_ledger(bot)
        healthy_lings = sum(1 for u in units if float(getattr(u, "health", 0.0)) > self.config.ling_wounded_hp)

        units_sorted = sorted(
            units,
            key=lambda u: (min(float(u.distance_to(e)) for e in ground_enemies), u.tag),
        )
        assigned_count: dict[int, int] = {}

        for u in units_sorted:
            nearby = [e for e in ground_enemies if float(u.distance_to(e)) <= 16.0]
            if not nearby:
                closest_e = min(ground_enemies, key=lambda e: float(u.distance_to(e)))
                u.attack(closest_e.position)
                continue

            w_cd = float(getattr(u, "weapon_cooldown", 0.0))
            in_melee = any(float(u.distance_to(e)) <= effective_range(u, e) + 0.45 for e in nearby)

            if danger_zones and (w_cd > ready_cd or not in_melee):
                dodge_pt = dodge_effect_point(bot, u, danger_zones, ctx.retreat_point)
                if dodge_pt is not None:
                    u.move(dodge_pt)
                    continue

            recently_hit = self._dmg_tracker.recently_hit(u.tag, now, window=0.65)
            u_hp = float(getattr(u, "health", 0.0))
            if not in_melee and healthy_lings >= 4 and u_hp <= self.config.ling_wounded_hp and recently_hit:
                close_threats = [e for e in nearby if float(u.distance_to(e)) <= effective_range(e, u) + 1.8]
                # Only pull back against melee-only threats; running from hitscan ranged wastes DPS.
                if close_threats and all(effective_range(e, u) < 2.0 for e in close_threats):
                    u.move(safe_retreat_point(bot, u, close_threats, distance=3.5, fallback=ctx.retreat_point))
                    continue

            target = self._pick_surround_target(u, nearby, assigned_count, ledger)
            if target is None:
                u.attack(ctx.target)
                continue

            assigned_count[target.tag] = assigned_count.get(target.tag, 0) + 1
            dist = float(u.distance_to(target))
            rng = effective_range(u, target)

            # Never cancel an active melee swing.
            if dist <= rng + 0.45:
                u.attack(target)
                if w_cd <= ready_cd:
                    record_assigned_damage(ledger, target.tag, estimate_unit_damage(u, target))
                continue

            # Only flank/move-past when actively chasing a fleeing ranged enemy.
            if (
                rng + 0.5 < dist <= 3.8
                and not bool(getattr(target, "is_structure", False))
                and effective_range(target, u) >= 2.5
                and self._vel_tracker.radial_speed(u, target, enemy_vel) > 1.35
            ):
                flank_pt = self._compute_flank_point(bot, u, target, enemy_vel)
                if flank_pt is not None:
                    u.move(flank_pt)
                    continue

            u.attack(target)

    @staticmethod
    def _pick_surround_target(
        unit: Any,
        nearby: list[Any],
        assigned_count: dict[int, int],
        ledger: dict[int, float],
    ) -> Any | None:
        has_non_bane_combat = any(
            not bool(getattr(e, "is_structure", False)) and type_name(e) != "BANELING" for e in nearby
        )
        has_combat = any(not bool(getattr(e, "is_structure", False)) for e in nearby)
        best: Any = None
        best_score = -1e9

        for e in nearby:
            dist = float(unit.distance_to(e))
            rng = effective_range(unit, e)
            cap = _ling_slot_capacity(e)
            cur_assigned = assigned_count.get(e.tag, 0)
            slot_penalty = -20.0 * (cur_assigned - cap + 1) if cur_assigned >= cap else 0.0

            hp_max = max(1.0, float(getattr(e, "health_max", 1.0)) + float(getattr(e, "shield_max", 0.0)))
            cur_hp = float(getattr(e, "health", 0.0)) + float(getattr(e, "shield", 0.0))
            rem_hp = cur_hp - ledger.get(e.tag, 0.0)
            overkill_penalty = -14.0 if (rem_hp <= 0.0 and dist <= rng + 0.6) else 0.0

            in_range_bonus = 42.0 if dist <= rng + 0.45 else 0.0
            hp_frac = max(0.0, rem_hp) / hp_max
            low_hp_bonus = 32.0 * (1.0 - hp_frac) if cur_assigned == 0 else 10.0 * (1.0 - hp_frac)

            ename = type_name(e)
            type_bonus = ZERGLING_PRIORITY.get(ename, 0.0)
            if ename == "BANELING" and not has_non_bane_combat:
                type_bonus = 0.0
            struct_penalty = -40.0 if (has_combat and getattr(e, "is_structure", False)) else 0.0

            score = (
                overkill_penalty
                + in_range_bonus
                + low_hp_bonus
                + type_bonus
                + struct_penalty
                + slot_penalty
                - 4.5 * dist
            )
            if score > best_score:
                best_score = score
                best = e

        return best


__all__ = ["ZERGLING_PRIORITY", "ZerglingSkill"]
