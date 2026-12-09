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
    estimate_unit_damage,
    get_tick_damage_ledger,
    record_assigned_damage,
    safe_retreat_point,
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


def _beam_splash_units(unit: Unit, target: Unit, ground_enemies: list[Unit]) -> list[Unit]:
    """Return enemy units hit along the perpendicular Thermal Lance sweep centered on target."""
    dx = target.position.x - unit.position.x
    dy = target.position.y - unit.position.y
    dist = math.hypot(dx, dy)
    if dist > 0.05:
        rx, ry = dx / dist, dy / dist
    else:
        rx, ry = 1.0, 0.0
    px, py = -ry, rx

    hits: list[Unit] = []
    for o in ground_enemies:
        if o.tag == target.tag:
            continue
        ox = o.position.x - target.position.x
        oy = o.position.y - target.position.y
        perp = abs(ox * px + oy * py)
        para = abs(ox * rx + oy * ry)
        if perp <= 1.75 + o.radius and para <= 0.70 + o.radius:
            hits.append(o)
    return hits


def _pick_splash_target(
    unit: Unit,
    ground_enemies: list[Unit],
    sync_target: Unit | None = None,
    assigned_damage: dict[int, float] | None = None,
) -> Unit | None:
    """Pick the target whose perpendicular Thermal Lance beam hits the highest live enemy cluster."""
    best: Unit | None = None
    best_score = -1e9
    ux0, uy0 = unit.position.x, unit.position.y
    ledger = assigned_damage or {}

    for e in ground_enemies:
        dx = e.position.x - ux0
        dy = e.position.y - uy0
        dist = math.hypot(dx, dy)
        rng = effective_range(unit, e)
        if dist > rng + 3.5:
            continue

        cur_hp = float(e.health + e.shield)
        rem_hp = cur_hp - ledger.get(e.tag, 0.0)

        if dist > 0.05:
            rx, ry = dx / dist, dy / dist
        else:
            rx, ry = 1.0, 0.0
        px, py = -ry, rx

        beam_splash_val = 0.0
        for o in ground_enemies:
            if o.tag == e.tag:
                continue
            o_rem = float(o.health + o.shield) - ledger.get(o.tag, 0.0)
            if o_rem <= 0.0:
                continue
            ox = o.position.x - e.position.x
            oy = o.position.y - e.position.y
            perp = abs(ox * px + oy * py)
            para = abs(ox * rx + oy * ry)
            if perp <= 1.75 + o.radius and para <= 0.70 + o.radius:
                beam_splash_val += 1.6 if o.is_light else 0.9

        if rem_hp <= 0.0 and beam_splash_val <= 0.0:
            overkill_pen = -300.0
        elif rem_hp <= 0.0:
            overkill_pen = -50.0
        else:
            overkill_pen = 0.0

        in_range = 52.0 if dist <= rng + 0.15 else -10.0 * (dist - rng)
        hp_max = max(1.0, float(e.health_max + e.shield_max))
        hp_frac = max(0.0, rem_hp) / hp_max
        low_hp_bonus = 20.0 * (1.0 - hp_frac)
        type_bonus = LIGHT_SWARM_BONUS.get(e.type_id, 0.0)
        light_bonus = 12.0 if e.is_light else 0.0
        # Urgently clear close melee swarms (Zerglings/Zealots) diving onto the Colossus
        close_swarm_bonus = 22.0 if (dist < 5.5 and e.is_light) else 0.0
        # Synchronize 2nd Colossus onto >36 HP cluster while rem_hp > 0; split once lethal-killed
        sync_bonus = (
            28.0
            if (
                sync_target is not None
                and e.tag == sync_target.tag
                and dist <= rng + 0.2
                and rem_hp > 0.0
                and cur_hp > 36.0
            )
            else 0.0
        )

        score = (
            overkill_pen
            + in_range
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

        bot = ctx.bot
        danger_zones = collect_danger_effects(bot, ctx.enemies, include_novas=True)
        if not ground_enemies and not air_hunters:
            for u in units:
                if danger_zones:
                    dodge_pt = dodge_effect_point(bot, u, danger_zones, ctx.retreat_point)
                    if dodge_pt is not None:
                        u.move(dodge_pt)
                        continue
                if u.distance_to(ctx.target) > 5.0:
                    u.attack(ctx.target)
            return

        game_step = float(getattr(getattr(bot, "client", None), "game_step", 4))
        ready_cd = game_step + 2.4

        # Friendly frontline units and anti-air escorts (Stalkers, Phoenixes, Archons, etc.)
        frontline = [
            a for a in ctx.allies
            if not a.is_flying and a.type_id not in (UnitID.COLOSSUS, UnitID.PROBE, UnitID.OBSERVER)
        ]
        friendly_aa = [
            a for a in ctx.allies
            if getattr(a, "can_attack_air", False)
            and a.type_id not in (UnitID.COLOSSUS, UnitID.PROBE, UnitID.OBSERVER)
        ]
        healthy_colossi = sum(1 for c in units if c.shield_percentage >= 0.30)
        sync_target: Unit | None = None
        ledger = get_tick_damage_ledger(bot)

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
            anchor_allies = friendly_aa if (friendly_aa and close_hunters) else (frontline or friendly_aa)
            if anchor_allies and (nearby_ground or close_hunters):
                ref_threats = nearby_ground or close_hunters
                ecx = sum(e.position.x for e in ref_threats) / len(ref_threats)
                ecy = sum(e.position.y for e in ref_threats) / len(ref_threats)
                fcx = sum(a.position.x for a in anchor_allies) / len(anchor_allies)
                fcy = sum(a.position.y for a in anchor_allies) / len(anchor_allies)
                # Shelter tightly (-1.75 behind friendly AA) against Vikings; stay -4.5 behind frontline vs ground swarms
                offset_back = -1.75 if (friendly_aa and close_hunters) else -4.5
                shelter_pt = Point2((fcx, fcy)).towards(Point2((ecx, ecy)), offset_back)

            critically_low = (
                u.shield_percentage < 0.14
                and u.health_percentage < 0.55
                and (healthy_colossi >= 1 or len(frontline) >= 2)
            )
            if not nearby_ground:
                if close_hunters:
                    pt = safe_retreat_point(
                        bot, u, close_hunters, distance=4.0, fallback=ctx.retreat_point, shelter_bias=shelter_pt
                    )
                    u.move(pt)
                else:
                    closest_g = min(ground_enemies, key=lambda e: u.distance_to(e)) if ground_enemies else None
                    u.attack(closest_g.position if closest_g is not None else ctx.target)
                continue

            if close_hunters and critically_low:
                pt = safe_retreat_point(
                    bot, u, close_hunters, distance=4.0, fallback=ctx.retreat_point, shelter_bias=shelter_pt
                )
                u.move(pt)
                continue

            target = _pick_splash_target(u, nearby_ground, sync_target=sync_target, assigned_damage=ledger)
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
                pt = safe_retreat_point(
                    bot, u, immediate_threats, distance=4.2, fallback=ctx.retreat_point, shelter_bias=shelter_pt
                )
                u.move(pt)
                continue

            if u.weapon_cooldown <= ready_cd:
                if dist <= rng + 0.35:
                    beam_hits = _beam_splash_units(u, target, nearby_ground)
                    record_assigned_damage(
                        ledger,
                        target.tag,
                        estimate_unit_damage(u, target),
                        splash_enemies=beam_hits,
                        splash_center=target.position,
                        splash_radius=2.8,
                    )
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
                pt = safe_retreat_point(
                    bot, u, close_threats, distance=3.4, fallback=ctx.retreat_point, shelter_bias=shelter_pt
                )
                u.move(pt)
            elif close_hunters and not friendly_aa:
                pt = safe_retreat_point(
                    bot, u, close_hunters, distance=3.6, fallback=ctx.retreat_point, shelter_bias=shelter_pt
                )
                u.move(pt)
            elif close_hunters and shelter_pt is not None and u.distance_to(shelter_pt) > 2.2:
                # Step into friendly AA umbrella so chasing Vikings fly into Stalker/Phoenix fire
                u.move(shelter_pt)
            elif dist > rng - 0.5:
                # Advance during cooldown so fleeing bio cannot escape out of Thermal Lance range
                u.move(target.position)
            else:
                u.attack(target)
