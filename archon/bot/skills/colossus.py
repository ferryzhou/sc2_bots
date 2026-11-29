"""Isolated Colossus micro skill.

Core behaviors:
- Target clumped light units along the perpendicular Thermal Lance beam line for maximum splash + low-HP finishes.
- Stay at max beam range (7, or 9 with Extended Thermal Lance) behind friendly frontline using pathing-grid-safe kiting.
- Evade melee threats and anti-air hunters (Vikings, Corruptors, Void Rays, Tempests).
"""

import math

from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.position import Point2
from sc2.unit import Unit

from bot.skills.base import UnitSkill, can_shoot_target, effective_range
from bot.types import SkillContext

ANTI_COLOSSUS_AIR = {UnitID.VIKINGFIGHTER, UnitID.CORRUPTOR, UnitID.VOIDRAY, UnitID.TEMPEST}
LIGHT_SWARM_BONUS: dict[UnitID, float] = {
    UnitID.MARINE: 36.0,
    UnitID.HYDRALISK: 34.0,
    UnitID.ZERGLING: 28.0,
    UnitID.BANELING: 32.0,
    UnitID.ZEALOT: 26.0,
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
    for t in threats:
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

    # Mildly bias retreat toward shelter behind friendly frontline if available
    if shelter_bias is not None:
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


def _pick_splash_target(unit: Unit, ground_enemies: list[Unit]) -> Unit | None:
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
                beam_splash_val += 1.5 if o.is_light else 0.9

        in_range = 48.0 if dist <= rng + 0.15 else -10.0 * (dist - rng)
        hp_max = max(1.0, float(e.health_max + e.shield_max))
        hp_frac = float(e.health + e.shield) / hp_max
        low_hp_bonus = 20.0 * (1.0 - hp_frac)
        type_bonus = LIGHT_SWARM_BONUS.get(e.type_id, 0.0)
        light_bonus = 10.0 if e.is_light else 0.0

        score = in_range + type_bonus + light_bonus + low_hp_bonus + 18.0 * beam_splash_val - 1.4 * dist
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

        for u in units:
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
                # Point 3.5 units behind the friendly frontline away from enemy center
                shelter_pt = Point2((fcx, fcy)).towards(Point2((ecx, ecy)), -3.5)

            # Evade dedicated anti-air hunters when weapon on cooldown or shields worn
            if close_hunters and (u.weapon_cooldown > ready_cd or u.shield_percentage < 0.45):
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

            target = _pick_splash_target(u, nearby_ground)
            if target is None:
                closest_g = min(nearby_ground, key=lambda e: u.distance_to(e))
                u.attack(closest_g)
                continue

            dist = u.distance_to(target)
            rng = effective_range(u, target)

            if u.weapon_cooldown <= ready_cd:
                u.attack(target)
                continue

            # Kite back when threats are close enough to endanger the Colossus
            close_threats: list[Unit] = []
            for e in nearby_ground:
                e_rng = effective_range(e, u)
                danger_dist = e_rng + (2.5 if e_rng < 2.5 else 1.5)
                if u.shield_percentage < 0.40:
                    danger_dist += 0.8
                if u.distance_to(e) < min(rng - 0.8, danger_dist):
                    close_threats.append(e)

            if close_threats:
                pt = _safe_retreat_point(
                    bot, u, close_threats, distance=2.8, fallback=ctx.retreat_point, shelter_bias=shelter_pt
                )
                u.move(pt)
            elif dist > rng - 0.5:
                # Advance during cooldown so fleeing bio cannot escape out of Thermal Lance range
                u.move(target.position)
            else:
                u.attack(target)

