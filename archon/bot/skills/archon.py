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
    estimate_unit_damage,
    get_tick_damage_ledger,
    is_pathable_or_flyable,
    record_assigned_damage,
    safe_retreat_point,
)
from bot.types import SkillContext

ARCHON_BONUS: dict[UnitID, float] = {
    UnitID.ZEALOT: 30.0,
    UnitID.ZERGLING: 28.0,
    UnitID.BANELING: 42.0,
    UnitID.HYDRALISK: 34.0,
    UnitID.MARINE: 32.0,
    UnitID.MUTALISK: 42.0,
    UnitID.PHOENIX: 32.0,
    UnitID.VOIDRAY: 28.0,
    UnitID.HIGHTEMPLAR: 32.0,
    UnitID.ARCHON: 24.0,
}

SPLASH_SPREAD_THREATS = {
    UnitID.BANELING,
    UnitID.SIEGETANKSIEGED,
    UnitID.LURKERMPBURROWED,
    UnitID.DISRUPTORPHASED,
}


def _pick_archon_target(
    unit: Unit,
    enemies: list[Unit],
    assigned_damage: dict[int, float] | None = None,
) -> Unit | None:
    best: Unit | None = None
    best_score = -1e9
    ledger = assigned_damage or {}
    for e in enemies:
        dist = unit.distance_to(e)
        rng = effective_range(unit, e)
        if dist > rng + 8.0:
            continue

        cur_hp = float(e.health + e.shield)
        rem_hp = cur_hp - ledger.get(e.tag, 0.0)

        # Archon splash hits within ~1.1-1.25 radius; only count live neighbors to avoid overkill
        live_clump = 0.0
        for o in enemies:
            if o.tag == e.tag or o.distance_to(e) > 1.6:
                continue
            if float(o.health + o.shield) - ledger.get(o.tag, 0.0) > 0.0:
                live_clump += 1.3 if o.is_biological else 0.8

        if rem_hp <= 0.0 and live_clump <= 0.0:
            overkill_pen = -5.0
        elif rem_hp <= 0.0:
            overkill_pen = -2.0
        else:
            overkill_pen = 0.0

        # Pre-detonation Baneling snipe from 3-range before contact
        bane_snipe = (
            48.0
            if (e.type_id == UnitID.BANELING and 2.0 < dist <= rng + 0.5 and rem_hp > 0.0)
            else 0.0
        )

        in_range = 48.0 if dist <= rng + 0.2 else -9.0 * (dist - rng)
        bio_bonus = 20.0 if e.is_biological else 0.0
        hp_frac = max(0.0, rem_hp) / max(1.0, float(e.health_max + e.shield_max))
        low_hp = 24.0 * (1.0 - hp_frac)
        score = (
            overkill_pen
            + in_range
            + bio_bonus
            + ARCHON_BONUS.get(e.type_id, 0.0)
            + bane_snipe
            + 18.0 * live_clump
            + low_hp
            - 2.0 * dist
        )
        if score > best_score:
            best_score = score
            best = e
    return best


def _anti_splash_spread_point(
    bot,
    unit: Unit,
    allies: list[Unit],
    splash_threats: list[Unit],
) -> Point2 | None:
    """Step apart from stacked allies and approaching Banelings/splash threats on cooldown."""
    close_allies = [
        a for a in allies if a.tag != unit.tag and not a.is_flying and a.distance_to(unit) < 3.4
    ]
    close_banes = [
        e for e in splash_threats if e.type_id == UnitID.BANELING and unit.distance_to(e) <= 5.5
    ]
    if not close_allies and not close_banes:
        return None

    vx, vy = 0.0, 0.0
    for a in close_allies:
        dx = unit.position.x - a.position.x
        dy = unit.position.y - a.position.y
        d = math.hypot(dx, dy)
        if d < 0.05:
            dx, dy, d = (1.0 if unit.tag % 2 == 0 else -1.0), 0.3, 1.04
        w = 1.0 / max(0.3, d)
        vx += (dx / d) * w
        vy += (dy / d) * w
    for b in close_banes:
        dx = unit.position.x - b.position.x
        dy = unit.position.y - b.position.y
        d = math.hypot(dx, dy)
        if d > 0.05:
            w = 1.4 / max(0.4, d)
            vx += (dx / d) * w
            vy += (dy / d) * w

    mag = math.hypot(vx, vy)
    if mag < 1e-4:
        return None
    cand = Point2((unit.position.x + 2.2 * (vx / mag), unit.position.y + 2.2 * (vy / mag)))
    return cand if is_pathable_or_flyable(bot, unit, cand) else None


class ArchonSkill(UnitSkill):
    name = "archon"
    unit_types = (UnitID.ARCHON,)

    def execute(self, ctx: SkillContext) -> None:
        units = list(ctx.units)
        if not units:
            return
        enemies = [e for e in ctx.enemies if can_shoot_target(units[0], e)]
        bot = ctx.bot
        danger_zones = collect_danger_effects(bot, ctx.enemies, include_novas=True)
        if not enemies:
            for u in units:
                if danger_zones:
                    dodge_pt = dodge_effect_point(bot, u, danger_zones, ctx.retreat_point)
                    if dodge_pt is not None:
                        u.move(dodge_pt)
                        continue
                if u.distance_to(ctx.target) > 4.0:
                    u.attack(ctx.target)
            return

        game_step = float(getattr(getattr(bot, "client", None), "game_step", 4))
        ready_cd = game_step + 2.0

        healthy_allies = sum(1 for a in ctx.allies if a.can_attack and a.shield_percentage > 0.28)
        ledger = get_tick_damage_ledger(bot)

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
                    pt = safe_retreat_point(bot, u, shooters, distance=4.5, fallback=ctx.retreat_point)
                    u.move(pt)
                    continue

            target = _pick_archon_target(u, nearby, assigned_damage=ledger)
            if target is not None:
                dist = u.distance_to(target)
                rng = effective_range(u, target)
                if u.weapon_cooldown <= ready_cd and dist <= rng + 0.35:
                    record_assigned_damage(
                        ledger,
                        target.tag,
                        estimate_unit_damage(u, target),
                        splash_enemies=nearby,
                        splash_center=target.position,
                        splash_radius=0.40,
                    )
                    u.attack(target)
                    continue

                splash_threats = [
                    e for e in nearby if e.type_id in SPLASH_SPREAD_THREATS and u.distance_to(e) <= 7.0
                ]
                if u.weapon_cooldown > ready_cd and splash_threats:
                    spread_pt = _anti_splash_spread_point(bot, u, units, splash_threats)
                    if spread_pt is not None:
                        u.move(spread_pt)
                        continue

                # Aggressively advance during cooldown so kiting bio/air cannot escape 3-range splash
                if u.weapon_cooldown > ready_cd and dist > rng * 0.65:
                    u.move(target.position)
                else:
                    u.attack(target)
            else:
                u.attack(ctx.target)
