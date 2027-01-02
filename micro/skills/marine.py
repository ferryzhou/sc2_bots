"""Isolated Terran Marine micro skill built on ``micro/base.py``.

Core behaviors:
- Engagement-timed Stimpack (never double-stim, never suicide low-HP Marines).
- Active AoE danger zone dodging (Corrosive Bile, Psi Storm, Nuke, Disruptor Nova).
- Shared per-tick anti-overkill threat-weighted focus fire (Banelings, casters,
  Medivacs, Siege Tanks, close melee threats; deprioritizes buildings in combat).
- Windup-safe weapon-cooldown stutter-step (kite shorter-range/melee threats with
  Baneling lateral spread, pull wounded Marines back, step forward to maintain concave).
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
    pick_best_target,
    record_assigned_damage,
    safe_retreat_point,
)
from ..types import (
    MicroConfig,
    SkillContext,
    has_buff_name,
    has_upgrade_name,
    make_point,
    resolve_ability,
    type_name,
)

MARINE_PRIORITY: dict[str, float] = {
    "BANELING": 75.0,
    "HIGHTEMPLAR": 40.0,
    "DISRUPTOR": 40.0,
    "MEDIVAC": 38.0,
    "SIEGETANKSIEGED": 32.0,
    "RAVAGER": 26.0,
    "SIEGETANK": 22.0,
    "VIPER": 35.0,
    "INFESTOR": 35.0,
    "WIDOWMINEBURROWED": 30.0,
}

_WORKER_NAMES = frozenset({"PROBE", "SCV", "DRONE"})


class MarineSkill(UnitSkill):
    """Terran Marine contact micro skill with smart Stim, focus fire, and kiting."""

    name = "marine"
    unit_types = ("MARINE",)

    def __init__(self, config: MicroConfig | None = None) -> None:
        self.config = config or MicroConfig()
        self._stim_ready_at: dict[int, float] = {}
        self._dmg_tracker = DamageTracker()
        self._vel_tracker = VelocityTracker()

    def reset(self) -> None:
        self._stim_ready_at.clear()
        self._dmg_tracker.reset()
        self._vel_tracker.reset()

    def _try_stim(self, u: Any, nearby: list[Any], has_stim: bool, now: float) -> bool:
        if not has_stim:
            return False
        if now < self._stim_ready_at.get(u.tag, 0.0):
            return False
        if has_buff_name(u, "STIMPACK"):
            return False
        hp = float(getattr(u, "health", 0.0))
        hp_max = max(1.0, float(getattr(u, "health_max", 45.0)))
        if hp <= self.config.marine_stim_min_hp or (hp / hp_max) <= 0.45:
            return False

        in_stim_range = [e for e in nearby if float(u.distance_to(e)) <= self.config.marine_stim_range]
        combat_in_range = [
            e
            for e in in_stim_range
            if not bool(getattr(e, "is_structure", False)) and type_name(e) not in _WORKER_NAMES
        ]
        workers_in_range = [e for e in in_stim_range if type_name(e) in _WORKER_NAMES]
        if combat_in_range or len(workers_in_range) >= 2:
            u(resolve_ability("EFFECT_STIM_MARINE"))
            self._stim_ready_at[u.tag] = now + self.config.marine_stim_cooldown_s
            return True
        return False

    def _spread_kite_point(
        self,
        bot: Any,
        u: Any,
        threats: list[Any],
        fallback: Any,
        *,
        distance: float = 2.6,
    ) -> Any:
        base_pt = safe_retreat_point(bot, u, threats, distance=distance, fallback=fallback)
        has_bane = any(type_name(e) == "BANELING" for e in threats)
        if not has_bane:
            return base_pt
        dx = float(base_pt.x) - float(u.position.x)
        dy = float(base_pt.y) - float(u.position.y)
        mag = math.hypot(dx, dy)
        if mag < 1e-4:
            return base_pt
        sign = 1.0 if (int(u.tag) % 2 == 0) else -1.0
        px, py = -dy / mag * sign, dx / mag * sign
        spread_pt = make_point(float(base_pt.x) + px * 0.9, float(base_pt.y) + py * 0.9, u.position)
        return spread_pt if is_pathable_or_flyable(bot, u, spread_pt) else base_pt

    def execute(self, ctx: SkillContext) -> None:
        units = list(ctx.units)
        if not units:
            return
        bot = ctx.bot
        danger_zones = collect_danger_effects(bot, ctx.enemies, include_novas=True)
        enemies = [e for e in ctx.enemies if can_shoot_target(units[0], e)]
        if not enemies:
            for u in units:
                if danger_zones:
                    dodge_pt = dodge_effect_point(bot, u, danger_zones, ctx.retreat_point)
                    if dodge_pt is not None:
                        u.move(dodge_pt)
                        continue
                if float(u.distance_to(ctx.target)) > 4.0:
                    u.attack(ctx.target)
            return

        now = float(getattr(bot, "time", 0.0))
        for tag, ready_at in list(self._stim_ready_at.items()):
            if now >= ready_at + 5.0:
                self._stim_ready_at.pop(tag, None)

        has_stim = has_upgrade_name(bot, "STIMPACK")
        game_step = float(getattr(getattr(bot, "client", None), "game_step", 4))

        self._dmg_tracker.update(units, now, min_delta=2.0, ttl=5.0)
        enemy_vel = self._vel_tracker.update(enemies, now, ttl=5.0)
        squad_center = make_point(
            sum(float(u.position.x) for u in units) / len(units),
            sum(float(u.position.y) for u in units) / len(units),
            units[0].position,
        )
        dmg_cache = {e.tag: estimate_unit_damage(units[0], e) for e in enemies}
        assigned_damage = get_tick_damage_ledger(bot)

        # Dispatch ready-to-fire Marines first so anti-overkill ledger stays tight.
        for u in sorted(
            units,
            key=lambda s: (float(getattr(s, "weapon_cooldown", 0.0)), s.tag),
        ):
            nearby = [e for e in enemies if float(u.distance_to(e)) <= 14.0]
            if not nearby:
                closest_e = min(enemies, key=lambda e: float(u.distance_to(e)))
                u.attack(closest_e.position)
                continue

            self._try_stim(u, nearby, has_stim, now)

            if danger_zones:
                dodge_pt = dodge_effect_point(bot, u, danger_zones, ctx.retreat_point)
                if dodge_pt is not None:
                    u.move(dodge_pt)
                    continue

            stimmed = has_buff_name(u, "STIMPACK")
            ready_cd = game_step + (0.8 if stimmed else 1.2)
            w_cd = float(getattr(u, "weapon_cooldown", 0.0))
            hp_frac = float(getattr(u, "health", 0.0)) / max(1.0, float(getattr(u, "health_max", 45.0)))
            recently_hit = self._dmg_tracker.recently_hit(u.tag, now, window=0.65)

            # Build per-unit priority bonus adding urgency for close melee attackers.
            local_bonus = dict(MARINE_PRIORITY)
            for e in nearby:
                ename = type_name(e)
                ed = float(u.distance_to(e))
                if ename == "ZEALOT" and ed <= 4.5:
                    local_bonus[ename] = max(local_bonus.get(ename, 0.0), 32.0)
                elif ename == "ZERGLING" and ed <= 4.0:
                    local_bonus[ename] = max(local_bonus.get(ename, 0.0), 26.0)

            target = pick_best_target(
                u,
                nearby,
                priority_bonus=local_bonus,
                max_extra_range=4.0,
                assigned_damage=assigned_damage,
                shot_dmg_fn=lambda _u, e: dmg_cache.get(e.tag, estimate_unit_damage(_u, e)),
                threat_weight=2.0,
                squad_center=squad_center,
                deprioritize_structures=True,
            )
            if target is None:
                closest_e = min(nearby, key=lambda e: float(u.distance_to(e)))
                u.attack(closest_e)
                continue

            dist = float(u.distance_to(target))
            rng = effective_range(u, target)
            if w_cd <= ready_cd:
                u.attack(target)
                if dist <= rng + 0.35:
                    record_assigned_damage(assigned_damage, target.tag, dmg_cache[target.tag])
                continue

            # Weapon is on cooldown: kite shorter-range/melee threats, pull wounded, or close gap.
            shorter_too_close: list[Any] = []
            danger_threats: list[Any] = []
            for e in nearby:
                if not bool(getattr(e, "can_attack", False)) and type_name(e) != "BANELING":
                    continue
                if not can_shoot_target(e, u) and type_name(e) != "BANELING":
                    continue
                e_rng = effective_range(e, u)
                u_rng = effective_range(u, e)
                e_dist = float(u.distance_to(e))
                if e_dist <= e_rng + 1.5:
                    danger_threats.append(e)
                if e_rng < u_rng - 0.5:
                    buf = (
                        self.config.marine_kite_melee_buffer
                        if e_rng < 2.2
                        else self.config.marine_kite_ranged_buffer
                    )
                    if e_dist < min(u_rng - 0.15, e_rng + buf):
                        shorter_too_close.append(e)

            if shorter_too_close:
                u.move(self._spread_kite_point(bot, u, shorter_too_close, ctx.retreat_point, distance=2.6))
                continue

            if len(units) >= 4 and hp_frac < self.config.marine_wounded_hp_frac and recently_hit and danger_threats:
                u.move(safe_retreat_point(bot, u, danger_threats, distance=2.8, fallback=ctx.retreat_point))
                continue

            target_fleeing = self._vel_tracker.radial_speed(u, target, enemy_vel) > 0.9
            if target_fleeing or dist > rng - 0.25:
                u.move(self._vel_tracker.intercept_point(bot, target, enemy_vel, 0.5))
                continue

            u.attack(target)


__all__ = ["MARINE_PRIORITY", "MarineSkill"]
