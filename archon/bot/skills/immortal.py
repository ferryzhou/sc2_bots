"""Isolated Immortal micro skill.

Core behaviors:
- Squad-level shared anti-overkill focus-fire on high-value armored ground units
  (Roaches, Marauders, Siege Tanks, Ultralisks, Stalkers).
- Anti-splash separation during weapon cooldown when Siege Tanks, Lurkers, or
  Purification Novas are present so multiple Immortals do not eat stacked splash.
- Stutter-step between shots using `safe_retreat_point` to leverage range advantage vs
  shorter-range threats.
- Barrier-aware, Concussive-Shell-aware retreat: keep firing while Barrier absorbs damage;
  pull back shieldless damaged Immortals safely to drop aggro when not slowed.
"""

import math

from sc2.ids.buff_id import BuffId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.position import Point2
from sc2.unit import Unit

from bot.skills.base import (
    DamageTracker,
    UnitSkill,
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
from bot.types import SkillContext

IMMORTAL_PRIORITY: dict[UnitID, float] = {
    UnitID.SIEGETANKSIEGED: 42.0,
    UnitID.SIEGETANK: 34.0,
    UnitID.ULTRALISK: 36.0,
    UnitID.THOR: 34.0,
    UnitID.COLOSSUS: 32.0,
    UnitID.IMMORTAL: 28.0,
    UnitID.ROACH: 26.0,
    UnitID.MARAUDER: 26.0,
    UnitID.RAVAGER: 22.0,
    UnitID.STALKER: 22.0,
    UnitID.LURKERMPBURROWED: 34.0,
}

SPLASH_THREAT_TYPES = frozenset({
    UnitID.SIEGETANKSIEGED,
    UnitID.LURKERMPBURROWED,
    UnitID.DISRUPTORPHASED,
})


def _has_buff(unit: Unit, buff: BuffId) -> bool:
    fn = getattr(unit, "has_buff", None)
    if callable(fn):
        try:
            return bool(fn(buff))
        except Exception:
            return False
    return False


def _anti_splash_point(
    bot,
    unit: Unit,
    close_allies: list[Unit],
    target: Unit,
    rng: float,
    danger_zones: list[tuple[Point2, float]],
) -> Point2 | None:
    """Step slightly away from clumped ground allies while keeping target in firing range."""
    vx, vy = 0.0, 0.0
    for a in close_allies:
        dx = unit.position.x - a.position.x
        dy = unit.position.y - a.position.y
        d = math.hypot(dx, dy)
        if d < 0.05:
            # Deterministic tag tie-breaker when stacked on exact same coordinate
            ang = ((unit.tag % 8) / 8.0) * 2.0 * math.pi
            vx += math.cos(ang)
            vy += math.sin(ang)
        else:
            w = 1.0 / max(0.3, d)
            vx += (dx / d) * w
            vy += (dy / d) * w

    mag = math.hypot(vx, vy)
    if mag < 1e-4:
        return None
    base_ang = math.atan2(vy / mag, vx / mag)
    u_rad = float(getattr(unit, "radius", 0.75))

    for step_d in (1.6, 1.2):
        for off in (0.0, 0.6, -0.6, 1.2, -1.2):
            ang = base_ang + off
            cand = Point2(
                (unit.position.x + step_d * math.cos(ang), unit.position.y + step_d * math.sin(ang))
            )
            if not is_pathable_or_flyable(bot, unit, cand):
                continue
            if cand.distance_to(target.position) > rng + 0.1:
                continue
            if any(cand.distance_to(pos) <= rad + u_rad + 0.1 for pos, rad in danger_zones):
                continue
            return cand
    return None


class ImmortalSkill(UnitSkill):
    name = "immortal"
    unit_types = (UnitID.IMMORTAL,)

    def __init__(self) -> None:
        self._dmg_tracker = DamageTracker()

    def execute(self, ctx: SkillContext) -> None:
        units = list(ctx.units)
        if not units:
            return
        ground_enemies = [e for e in ctx.enemies if not e.is_flying and can_shoot_target(units[0], e)]
        if not ground_enemies:
            for u in units:
                if u.distance_to(ctx.target) > 4.0:
                    u.attack(ctx.target)
            return

        bot = ctx.bot
        now = float(getattr(bot, "time", 0.0))
        game_step = float(getattr(getattr(bot, "client", None), "game_step", 4))
        ready_cd = game_step + 1.5

        danger_zones = collect_danger_effects(bot, ctx.enemies, include_novas=True)
        self._dmg_tracker.update(units, now, min_delta=3.0, ttl=5.0)

        squad_center = Point2(
            (sum(u.position.x for u in units) / len(units), sum(u.position.y for u in units) / len(units))
        )
        sample_u = units[0]
        dmg_cache: dict[int, float] = {e.tag: estimate_unit_damage(sample_u, e) for e in ground_enemies}
        assigned_damage = get_tick_damage_ledger(bot)

        has_splash_threat = any(
            e.type_id in SPLASH_THREAT_TYPES and any(u.distance_to(e) <= 14.5 for u in units)
            for e in ctx.enemies
        )
        has_warp_prism = any(
            a.type_id in (UnitID.WARPPRISM, UnitID.WARPPRISMPHASING) for a in ctx.allies
        )
        allied_ground = [a for a in ctx.allies if not getattr(a, "is_flying", False)]

        # Process ready-to-fire Immortals first so 50-dmg anti-overkill assignment is exact
        units_sorted = sorted(units, key=lambda s: (s.weapon_cooldown > ready_cd, s.weapon_cooldown, s.tag))

        for u in units_sorted:
            # 0. Immediately sidestep Corrosive Biles / Psi Storms / Nukes / Novas
            if danger_zones:
                dodge_pt = dodge_effect_point(bot, u, danger_zones, ctx.retreat_point)
                if dodge_pt is not None:
                    u.move(dodge_pt)
                    continue

            nearby = [e for e in ground_enemies if u.distance_to(e) <= 13.0]
            if not nearby:
                closest_e = min(ground_enemies, key=lambda e: u.distance_to(e))
                u.attack(closest_e.position)
                continue

            shield_frac = u.shield / max(1.0, u.shield_max)
            hp_frac = u.health / max(1.0, u.health_max)
            barrier_active = _has_buff(u, BuffId.IMMORTALOVERLOAD)
            is_slowed = _has_buff(u, BuffId.DUTCHMARAUDERSLOW)
            recently_hit = self._dmg_tracker.recently_hit(u.tag, now, window=0.70)

            danger_threats = [e for e in nearby if u.distance_to(e) <= effective_range(e, u) + 1.5]

            # Barrier-aware critical pull-back: never flee while Barrier is active; once Barrier
            # is spent and shields drop under focus fire, pull back so healthy allies take aggro.
            # When a Warp Prism is escorting, keep firing so Prism juggle handles rescue without losing range.
            if len(units) > 1 and danger_threats and not barrier_active and not has_warp_prism:
                if shield_frac < 0.05 and hp_frac < 0.55 and recently_hit:
                    pt = safe_retreat_point(bot, u, danger_threats, distance=4.0, fallback=ctx.retreat_point)
                    u.move(pt)
                    continue
                if shield_frac < 0.20 and hp_frac < 0.85 and recently_hit and u.weapon_cooldown > ready_cd and not is_slowed:
                    pt = safe_retreat_point(bot, u, danger_threats, distance=3.4, fallback=ctx.retreat_point)
                    u.move(pt)
                    continue

            target = self._pick_squad_target(u, nearby, squad_center, dmg_cache, assigned_damage)
            if target is None:
                closest_e = min(nearby, key=lambda e: u.distance_to(e))
                u.attack(closest_e)
                continue

            dist = u.distance_to(target)
            rng = effective_range(u, target)

            if u.weapon_cooldown <= ready_cd:
                u.attack(target)
                if dist <= rng + 0.35:
                    record_assigned_damage(assigned_damage, target.tag, dmg_cache[target.tag])
                continue

            # Weapon on cooldown: kite shorter-range threats, pull back if shieldless, or spread vs splash
            shorter_close = [
                e for e in nearby
                if effective_range(e, u) < effective_range(u, e) - 0.5
                and u.distance_to(e) < effective_range(u, e) - 0.55
            ]
            if shorter_close:
                pt = safe_retreat_point(bot, u, shorter_close, distance=2.6, fallback=ctx.retreat_point)
                u.move(pt)
            elif not barrier_active and not has_warp_prism and shield_frac < 0.20 and danger_threats and len(units) > 1 and not is_slowed:
                pt = safe_retreat_point(bot, u, danger_threats, distance=2.8, fallback=ctx.retreat_point)
                u.move(pt)
            elif dist > rng - 0.2:
                u.move(target.position)
            elif has_splash_threat:
                close_allies = [a for a in allied_ground if a.tag != u.tag and u.distance_to(a) < 2.2]
                if close_allies:
                    sep_pt = _anti_splash_point(bot, u, close_allies, target, rng, danger_zones)
                    if sep_pt is not None:
                        u.move(sep_pt)
                        continue
                u.attack(target)
            else:
                u.attack(target)

    @staticmethod
    def _pick_squad_target(
        unit: Unit,
        nearby: list[Unit],
        squad_center: Point2,
        dmg_cache: dict[int, float],
        assigned_damage: dict[int, float],
    ) -> Unit | None:
        best: Unit | None = None
        best_score = -1e9

        for e in nearby:
            dist = unit.distance_to(e)
            rng = effective_range(unit, e)
            if dist > rng + 4.5:
                continue

            hp_max = max(1.0, float(e.health_max + e.shield_max))
            cur_hp = float(e.health + e.shield)
            rem_hp = cur_hp - assigned_damage.get(e.tag, 0.0)

            # Prevent wasting 50-damage Immortal shots on already-lethal targets
            overkill_penalty = -300.0 if rem_hp <= 0.0 else 0.0
            range_score = 60.0 if dist <= rng + 0.15 else -12.0 * (dist - rng)

            hp_frac = max(0.0, rem_hp) / hp_max
            low_hp_score = 52.0 * (1.0 - hp_frac)
            focus_lock_bonus = 18.0 if (0.0 < rem_hp < hp_max - 1.0) else 0.0
            finish_kill_bonus = 16.0 if (0.0 < rem_hp <= dmg_cache[e.tag]) else 0.0

            type_bonus = IMMORTAL_PRIORITY.get(e.type_id, 0.0)
            tag_bonus = 24.0 if getattr(e, "is_armored", False) else 0.0
            dist_penalty = -1.1 * squad_center.distance_to(e) - 0.4 * dist

            score = (
                overkill_penalty
                + range_score
                + low_hp_score
                + focus_lock_bonus
                + finish_kill_bonus
                + type_bonus
                + tag_bonus
                + dist_penalty
            )
            if score > best_score:
                best_score = score
                best = e

        return best
