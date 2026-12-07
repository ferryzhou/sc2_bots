"""Isolated Colossus micro skill.

Core behaviors:
- Target clumped light units along the perpendicular Thermal Lance beam line for maximum splash + low-HP finishes,
  with extra urgency for close melee swarms threatening the Colossus or frontline.
- Stay at max beam range (7, or 9 with Extended Thermal Lance) behind friendly frontline using pathing-grid-safe kiting,
  starting kiting early enough against fast melee swarms (Zerglings/Zealots) to prevent surrounds.
- Evade anti-air hunters (Vikings, Corruptors, Void Rays, Tempests) and preserve wounded Colossi.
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

ANTI_COLOSSUS_AIR = {UnitID.VIKINGFIGHTER, UnitID.CORRUPTOR, UnitID.VOIDRAY, UnitID.TEMPEST}
LIGHT_SWARM_BONUS: dict[UnitID, float] = {
    UnitID.MARINE: 38.0,
    UnitID.HYDRALISK: 36.0,
    UnitID.ZERGLING: 32.0,
    UnitID.BANELING: 36.0,
    UnitID.ZEALOT: 28.0,
    UnitID.ADEPT: 26.0,
    UnitID.GHOST: 28.0,
    UnitID.MARAUDER: 16.0,
}

_SEARCH_ANGLES_RAD: tuple[float, ...] = tuple(
    math.radians(deg) for deg in (0, 30, -30, 60, -60, 90, -90, 120, -120)
)


def _safe_retreat_point(
    bot,
    unit: Unit,
    threats: list[Unit],
    distance: float,
    fallback: Point2,
    shelter_bias: Point2 | None = None,
) -> Point2:
    """Compute a pathable retreat point weighted away from closest threats (Colossi can walk cliffs)."""
    if not threats:
        return fallback

    vx = 0.0
    vy = 0.0
    tx_sum = 0.0
    ty_sum = 0.0
    for t in threats:
        tx_sum += t.position.x
        ty_sum += t.position.y
        dx = unit.position.x - t.position.x
        dy = unit.position.y - t.position.y
        d = math.hypot(dx, dy)
        if d < 0.05:
            continue
        t_rng = effective_range(t, unit)
        margin = max(0.5, d - t_rng + 1.5)
        w = 1.0 / (margin * margin)
        vx += (dx / d) * w
        vy += (dy / d) * w

    threat_center = Point2((tx_sum / len(threats), ty_sum / len(threats)))
    mag = math.hypot(vx, vy)
    if mag < 1e-4:
        dx = fallback.x - unit.position.x
        dy = fallback.y - unit.position.y
        mag = math.hypot(dx, dy)
        if mag < 1e-4:
            return fallback
        ux, uy = dx / mag, dy / mag
    else:
        ux, uy = vx / mag, vy / mag

    # Only bias toward shelter behind friendly frontline if shelter is actually safer than our current position
    if shelter_bias is not None and shelter_bias.distance_to(threat_center) > unit.position.distance_to(threat_center):
        sdx = shelter_bias.x - unit.position.x
        sdy = shelter_bias.y - unit.position.y
        smag = math.hypot(sdx, sdy)
        if smag > 0.5:
            bx = ux * 0.78 + (sdx / smag) * 0.22
            by = uy * 0.78 + (sdy / smag) * 0.22
            bmag = math.hypot(bx, by)
            if bmag > 1e-4:
                ux, uy = bx / bmag, by / bmag

    base_angle = math.atan2(uy, ux)
    for dist_try in (distance, distance * 0.65):
        best_pt: Point2 | None = None
        best_fb_dist = 1e9
        for idx, offset in enumerate(_SEARCH_ANGLES_RAD):
            ang = base_angle + offset
            cand = Point2(
                (unit.position.x + dist_try * math.cos(ang), unit.position.y + dist_try * math.sin(ang))
            )
            if not bot.in_pathing_grid(cand):
                continue
            if idx == 0:
                return cand
            fb_dist = cand.distance_to(fallback)
            if fb_dist < best_fb_dist:
                best_fb_dist = fb_dist
                best_pt = cand
            if idx % 2 == 0 and best_pt is not None:
                return best_pt
        if best_pt is not None:
            return best_pt

    return fallback


def _pick_splash_target(
    unit: Unit, ground_enemies: list[Unit], sync_target: Unit | None = None
) -> Unit | None:
    """Pick the target whose perpendicular Thermal Lance beam hits the highest weighted enemy cluster."""
    best: Unit | None = None
    best_score = -1e9
    ux0, uy0 = unit.position.x, unit.position.y

    for e in ground_enemies:
        dx = e.position.x - ux0
        dy = e.position.y - uy0
        dist = math.hypot(dx, dy)
        rng = effective_range(unit, e)
        if dist > rng + 3.5:
            continue

        # Unit ray from Colossus to target and perpendicular beam sweep axis
        if dist > 0.05:
            rx, ry = dx / dist, dy / dist
        else:
            rx, ry = 1.0, 0.0
        px, py = -ry, rx

        beam_splash_val = 0.0
        for o in ground_enemies:
            if o.tag == e.tag:
                continue
            ox = o.position.x - e.position.x
            oy = o.position.y - e.position.y
            perp = abs(ox * px + oy * py)
            para = abs(ox * rx + oy * ry)
            if perp <= 1.75 + o.radius and para <= 0.70 + o.radius:
                beam_splash_val += 1.6 if o.is_light else 0.9

        in_range = 52.0 if dist <= rng + 0.15 else -10.0 * (dist - rng)
        hp_max = max(1.0, float(e.health_max + e.shield_max))
        hp_frac = float(e.health + e.shield) / hp_max
        low_hp_bonus = 20.0 * (1.0 - hp_frac)
        type_bonus = LIGHT_SWARM_BONUS.get(e.type_id, 0.0)
        light_bonus = 12.0 if e.is_light else 0.0
        # Urgently clear close melee swarms (Zerglings/Zealots) diving onto the Colossus
        close_swarm_bonus = 22.0 if (dist < 5.5 and e.is_light) else 0.0
        # Synchronize 2nd Colossus onto same >40 HP cluster (Combat Shield Marines / Hydras) to delete before Medivac heal
        sync_bonus = (
            28.0
            if (sync_target is not None and e.tag == sync_target.tag and dist <= rng + 0.2 and (e.health + e.shield) > 40.0)
            else 0.0
        )

        score = (
            in_range
            + type_bonus
            + light_bonus
            + low_hp_bonus
            + close_swarm_bonus
            + sync_bonus
            + 20.0 * beam_splash_val
            - 1.4 * dist
        )
        if score > best_score:
            best_score = score
            best = e

    return best


class ColossusSkill(UnitSkill):
    name = "colossus"
    unit_types = (UnitID.COLOSSUS,)

    def execute(self, ctx: SkillContext) -> None:
        units = list(ctx.units)
        if not units:
            return
        ground_enemies = [e for e in ctx.enemies if not e.is_flying and can_shoot_target(units[0], e)]
        air_hunters = [e for e in ctx.enemies if e.type_id in ANTI_COLOSSUS_AIR]

        if not ground_enemies and not air_hunters:
            for u in units:
                if u.distance_to(ctx.target) > 5.0:
                    u.attack(ctx.target)
            return

        bot = ctx.bot
        game_step = float(getattr(getattr(bot, "client", None), "game_step", 4))
        ready_cd = game_step + 2.4

        # Friendly frontline units (Zealots, Stalkers, Immortals) to shelter behind
        frontline = [
            a for a in ctx.allies
            if not a.is_flying and a.type_id not in (UnitID.COLOSSUS, UnitID.PROBE, UnitID.OBSERVER)
        ]
        healthy_colossi = sum(1 for c in units if c.shield_percentage >= 0.30)
        sync_target: Unit | None = None
        danger_zones = collect_danger_effects(bot)

        for u in units:
            if danger_zones:
                dodge_pt = dodge_effect_point(bot, u, danger_zones, ctx.retreat_point)
                if dodge_pt is not None:
                    u.move(dodge_pt)
                    continue

            close_hunters = [
                e for e in air_hunters if u.distance_to(e) <= effective_range(e, u) + 2.2
            ]
            nearby_ground = [e for e in ground_enemies if u.distance_to(e) <= 14.5]

            shelter_pt: Point2 | None = None
            if frontline and (nearby_ground or close_hunters):
                ref_threats = close_hunters or nearby_ground
                ecx = sum(e.position.x for e in ref_threats) / len(ref_threats)
                ecy = sum(e.position.y for e in ref_threats) / len(ref_threats)
                fcx = sum(a.position.x for a in frontline) / len(frontline)
                fcy = sum(a.position.y for a in frontline) / len(frontline)
                # Point 4.5 units behind the friendly frontline away from enemy center
                shelter_pt = Point2((fcx, fcy)).towards(Point2((ecx, ecy)), -4.5)

            # Evade dedicated anti-air hunters on weapon cooldown (Colossi at 3.15 speed cannot outrun
            # 3.85-speed Vikings, so keep firing Thermal Lance on ready_cd unless critically low).
            critically_low = u.shield_percentage < 0.12 and u.health_percentage < 0.55 and (healthy_colossi >= 1 or len(frontline) >= 2)
            if close_hunters and (u.weapon_cooldown > ready_cd or critically_low):
                pt = _safe_retreat_point(
                    bot, u, close_hunters, distance=4.0, fallback=ctx.retreat_point, shelter_bias=shelter_pt
                )
                u.move(pt)
                continue

            if not nearby_ground:
                if close_hunters:
                    pt = _safe_retreat_point(
                        bot, u, close_hunters, distance=4.0, fallback=ctx.retreat_point, shelter_bias=shelter_pt
                    )
                    u.move(pt)
                else:
                    closest_g = min(ground_enemies, key=lambda e: u.distance_to(e)) if ground_enemies else None
                    u.attack(closest_g.position if closest_g is not None else ctx.target)
                continue

            target = _pick_splash_target(u, nearby_ground, sync_target=sync_target)
            if target is None:
                closest_g = min(nearby_ground, key=lambda e: u.distance_to(e))
                u.attack(closest_g)
                continue
            if sync_target is None and u.weapon_cooldown <= ready_cd:
                sync_target = target

            dist = u.distance_to(target)
            rng = effective_range(u, target)

            # Wounded Colossus steps back when focused and another Colossus/frontline can hold
            immediate_threats = [
                e for e in nearby_ground if u.distance_to(e) <= effective_range(e, u) + (3.0 if e.ground_range <= 2.0 else 1.8)
            ]
            if (
                u.shield_percentage < 0.15
                and (healthy_colossi >= 1 or len(frontline) >= 2)
                and immediate_threats
                and u.weapon_cooldown > ready_cd
            ):
                pt = _safe_retreat_point(
                    bot, u, immediate_threats, distance=4.2, fallback=ctx.retreat_point, shelter_bias=shelter_pt
                )
                u.move(pt)
                continue

            if u.weapon_cooldown <= ready_cd:
                u.attack(target)
                continue

            # Kite back early against fast melee swarms (Zerglings/Zealots) and close ranged threats
            close_threats: list[Unit] = []
            for e in nearby_ground:
                e_rng = effective_range(e, u)
                danger_dist = e_rng + (4.5 if e_rng < 2.5 else 2.2)
                if u.shield_percentage < 0.45:
                    danger_dist += 1.0
                if u.distance_to(e) < min(rng - 0.5, danger_dist):
                    close_threats.append(e)

            if close_threats:
                pt = _safe_retreat_point(
                    bot, u, close_threats, distance=3.4, fallback=ctx.retreat_point, shelter_bias=shelter_pt
                )
                u.move(pt)
            elif dist > rng - 0.5:
                # Advance during cooldown so fleeing bio cannot escape out of Thermal Lance range
                u.move(target.position)
            else:
                u.attack(target)
