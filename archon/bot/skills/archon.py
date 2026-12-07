"""Isolated Archon micro skill.

Core behaviors:
- Splash-focused target selection against clumped biological / light units (Zealots, Marines, Zerglings, Hydralisks, Mutalisks).
- Tank frontline damage with massive shields; pull wounded Archons back before shields break so enemy focus-fire switches to healthier Archons.
- Aggressively advance during weapon cooldown against kiting bio/air so faster units cannot escape Archon's 3-range splash.
"""

import math

from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.position import Point2
from sc2.unit import Unit

from bot.skills.base import (
    UnitSkill,
    can_shoot_target,
    collect_danger_effects,
    dodge_effect_point,
    effective_range,
)
from bot.types import SkillContext

ARCHON_BONUS: dict[UnitID, float] = {
    UnitID.ZEALOT: 30.0,
    UnitID.ZERGLING: 28.0,
    UnitID.BANELING: 36.0,
    UnitID.HYDRALISK: 34.0,
    UnitID.MARINE: 32.0,
    UnitID.MUTALISK: 42.0,
    UnitID.PHOENIX: 32.0,
    UnitID.VOIDRAY: 28.0,
    UnitID.HIGHTEMPLAR: 32.0,
    UnitID.ARCHON: 24.0,
}

_RETREAT_ANGLES_RAD: tuple[float, ...] = tuple(
    math.radians(deg) for deg in (0, 30, -30, 60, -60, 90, -90, 120, -120)
)


def _safe_retreat_point(bot, unit: Unit, threats: list[Unit], distance: float, fallback: Point2) -> Point2:
    if not threats:
        return fallback
    vx, vy = 0.0, 0.0
    for t in threats:
        dx = unit.position.x - t.position.x
        dy = unit.position.y - t.position.y
        d = math.hypot(dx, dy)
        if d < 0.05:
            continue
        w = 1.0 / (d * d)
        vx += (dx / d) * w
        vy += (dy / d) * w
    mag = math.hypot(vx, vy)
    if mag < 1e-4:
        return fallback
    base_angle = math.atan2(vy / mag, vx / mag)
    for dist_try in (distance, distance * 0.65):
        for offset in _RETREAT_ANGLES_RAD:
            ang = base_angle + offset
            cand = Point2(
                (unit.position.x + dist_try * math.cos(ang), unit.position.y + dist_try * math.sin(ang))
            )
            if bot.in_pathing_grid(cand):
                return cand
    return fallback


def _pick_archon_target(unit: Unit, enemies: list[Unit]) -> Unit | None:
    best: Unit | None = None
    best_score = -1e9
    for e in enemies:
        dist = unit.distance_to(e)
        rng = effective_range(unit, e)
        if dist > rng + 8.0:
            continue
        # Archon splash hits within ~1.25 radius; weight bio/high-value neighbors heavily
        clump = sum(
            (1.3 if o.is_biological else 0.8)
            for o in enemies
            if o.tag != e.tag and o.distance_to(e) <= 1.6
        )
        in_range = 48.0 if dist <= rng + 0.2 else -9.0 * (dist - rng)
        bio_bonus = 20.0 if e.is_biological else 0.0
        low_hp = 24.0 * (1.0 - (e.health + e.shield) / max(1.0, e.health_max + e.shield_max))
        score = in_range + bio_bonus + ARCHON_BONUS.get(e.type_id, 0.0) + 18.0 * clump + low_hp - 2.0 * dist
        if score > best_score:
            best_score = score
            best = e
    return best


class ArchonSkill(UnitSkill):
    name = "archon"
    unit_types = (UnitID.ARCHON,)

    def execute(self, ctx: SkillContext) -> None:
        units = list(ctx.units)
        if not units:
            return
        enemies = [e for e in ctx.enemies if can_shoot_target(units[0], e)]
        if not enemies:
            for u in units:
                if u.distance_to(ctx.target) > 4.0:
                    u.attack(ctx.target)
            return

        bot = ctx.bot
        game_step = float(getattr(getattr(bot, "client", None), "game_step", 4))
        ready_cd = game_step + 2.0

        healthy_allies = sum(1 for a in ctx.allies if a.can_attack and a.shield_percentage > 0.28)
        danger_zones = collect_danger_effects(bot)
        for u in units:
            if danger_zones:
                dodge_pt = dodge_effect_point(bot, u, danger_zones, ctx.retreat_point)
                if dodge_pt is not None:
                    u.move(dodge_pt)
                    continue

            nearby = [e for e in enemies if u.distance_to(e) <= 16.0]
            if not nearby:
                closest_any = min(enemies, key=lambda e: u.distance_to(e))
                u.attack(closest_any.position)
                continue

            # Pull back wounded Archon BEFORE its 350 shields shatter (only 10 HP underneath!)
            # unless body-blocked by a melee surround (where moving just cancels splash volleys).
            melee_blocking = sum(
                1 for e in nearby if not e.is_flying and e.ground_range <= 2.0 and u.distance_to(e) <= 2.5
            )
            if u.shield_percentage < 0.18 and healthy_allies >= 1 and melee_blocking < 2:
                shooters = [e for e in nearby if u.distance_to(e) <= effective_range(e, u) + 2.0]
                if shooters and u.weapon_cooldown > ready_cd:
                    pt = _safe_retreat_point(bot, u, shooters, distance=4.5, fallback=ctx.retreat_point)
                    u.move(pt)
                    continue

            target = _pick_archon_target(u, nearby)
            if target is not None:
                rng = effective_range(u, target)
                # Aggressively advance during cooldown so kiting bio/air cannot escape 3-range splash
                if u.weapon_cooldown > ready_cd and u.distance_to(target) > rng * 0.65:
                    u.move(target.position)
                else:
                    u.attack(target)
            else:
                u.attack(ctx.target)
