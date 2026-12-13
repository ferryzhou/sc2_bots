"""Isolated Tempest micro skill (SkyToss long-range siege kiting).

Core behaviors:
- Squad-level anti-overkill focus-fire prioritizing Massive air & siege threats
  (Brood Lords, Carriers, Battlecruisers, Liberators, Colossi, Siege Tanks, Thors, Vikings, Corruptors).
- Standoff kiting during the long 2.36s weapon cooldown to leverage 14-air / 10-ground range
  against shorter-range anti-air (Corruptors, Vikings, Hydralisks, Stalkers, Marines).
- Wounded Tempest shield-preservation pull-back when healthier Tempests can hold the line.
"""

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
    record_assigned_damage,
    safe_retreat_point,
)
from bot.types import SkillContext

TEMPEST_PRIORITY: dict[UnitID, float] = {
    UnitID.BROODLORD: 54.0,
    UnitID.CARRIER: 52.0,
    UnitID.BATTLECRUISER: 52.0,
    UnitID.MOTHERSHIP: 50.0,
    UnitID.TEMPEST: 48.0,
    UnitID.LIBERATORAG: 46.0,
    UnitID.THOR: 46.0,
    UnitID.COLOSSUS: 44.0,
    UnitID.SIEGETANKSIEGED: 44.0,
    UnitID.VIKINGFIGHTER: 42.0,
    UnitID.CORRUPTOR: 42.0,
    UnitID.LIBERATOR: 40.0,
    UnitID.VOIDRAY: 38.0,
    UnitID.HYDRALISK: 30.0,
    UnitID.STALKER: 28.0,
    UnitID.MARINE: 26.0,
}


def _pick_tempest_target(
    unit: Unit,
    enemies: list[Unit],
    squad_center: Point2,
    assigned_damage: dict[int, float],
    *,
    pure_air_army: bool = False,
) -> Unit | None:
    best: Unit | None = None
    best_score = -1e9
    for e in enemies:
        dist = unit.distance_to(e)
        rng = effective_range(unit, e)
        if dist > rng + 6.0:
            continue
        cur_hp = float(e.health + e.shield)
        rem_hp = cur_hp - assigned_damage.get(e.tag, 0.0)
        overkill_pen = -300.0 if rem_hp <= 0.0 else 0.0
        hp_max = max(1.0, float(e.health_max + e.shield_max))
        est_dmg = estimate_unit_damage(unit, e)
        finish_bonus = 14.0 if (0.0 < rem_hp <= est_dmg) else 0.0
        low_hp = 48.0 * (1.0 - max(0.0, rem_hp) / hp_max)
        in_range = 55.0 if dist <= rng + 0.2 else -10.0 * (dist - rng)
        massive_air = 24.0 if (e.is_flying and getattr(e, "is_massive", False)) else 0.0
        type_bonus = TEMPEST_PRIORITY.get(e.type_id, 0.0)

        # Delete fast-closing AA (Corruptors, Vikings, Mutalisks) before they reach Tempest range.
        # When our army is pure air, any enemy AA unit in weapon range outranks ground-only units
        # (e.g. Brood Lords) that cannot damage our fleet at all.
        threat_bonus = 0.0
        if getattr(e, "can_attack_air", False):
            e_rng = effective_range(e, unit)
            if pure_air_army and dist <= rng + 1.0:
                threat_bonus += 48.0
            if dist <= max(10.5, e_rng + 4.5):
                threat_bonus += 18.0 + 3.5 * max(0.0, max(10.5, e_rng + 4.5) - dist)

        score = (
            overkill_pen
            + in_range
            + low_hp
            + finish_bonus
            + massive_air
            + type_bonus
            + threat_bonus
            - 1.2 * squad_center.distance_to(e)
        )
        if score > best_score:
            best_score = score
            best = e
    return best


class TempestSkill(UnitSkill):
    name = "tempest"
    unit_types = (UnitID.TEMPEST,)

    def __init__(self) -> None:
        self._dmg_tracker = DamageTracker()

    def execute(self, ctx: SkillContext) -> None:
        units = list(ctx.units)
        if not units:
            return
        bot = ctx.bot
        now = float(getattr(bot, "time", 0.0))
        self._dmg_tracker.update(units, now, min_delta=2.0)
        danger_zones = collect_danger_effects(bot)

        enemies = [e for e in ctx.enemies if can_shoot_target(units[0], e)]
        if not enemies:
            for u in units:
                dodge_pt = dodge_effect_point(bot, u, danger_zones, ctx.retreat_point)
                if dodge_pt is not None:
                    u.move(dodge_pt)
                elif u.distance_to(ctx.target) > 6.0:
                    u.attack(ctx.target)
            return

        game_step = float(getattr(getattr(bot, "client", None), "game_step", 4))
        ready_cd = game_step + 2.5

        cx = sum(u.position.x for u in units) / len(units)
        cy = sum(u.position.y for u in units) / len(units)
        squad_center = Point2((cx, cy))
        healthy_allies = sum(1 for u in units if u.shield_percentage >= 0.25)
        pure_air_army = all(
            a.is_flying for a in ctx.allies if a.type_id not in (UnitID.PROBE, UnitID.OBSERVER)
        )
        ledger = get_tick_damage_ledger(bot)

        for u in sorted(units, key=lambda t: (t.weapon_cooldown > ready_cd, t.weapon_cooldown, t.tag)):
            dodge_pt = dodge_effect_point(bot, u, danger_zones, ctx.retreat_point)
            if dodge_pt is not None:
                u.move(dodge_pt)
                continue

            nearby = [e for e in enemies if u.distance_to(e) <= 18.0]
            if not nearby:
                closest = min(enemies, key=lambda e: u.distance_to(e))
                u.attack(closest.position)
                continue

            aa_threats = [
                e
                for e in nearby
                if e.can_attack_air and u.distance_to(e) <= effective_range(e, u) + 3.0
            ]

            # 1. Pull actively focused wounded Tempest out of AA fire while healthy Tempests hold
            recently_hit = self._dmg_tracker.recently_hit(u.tag, now, window=0.65)
            if (
                healthy_allies >= 1
                and u.shield_percentage < 0.20
                and u.health_percentage < 0.88
                and aa_threats
                and (recently_hit or u.shield_percentage < 0.10)
            ):
                u.move(safe_retreat_point(bot, u, aa_threats, distance=5.5, fallback=ctx.retreat_point))
                continue

            target = _pick_tempest_target(
                u, nearby, squad_center, ledger, pure_air_army=pure_air_army
            )
            if target is None:
                closest = min(nearby, key=lambda e: u.distance_to(e))
                u.attack(closest)
                continue

            dist = u.distance_to(target)
            rng = effective_range(u, target)

            # 2. Fire window: volley focus target and record anti-overkill damage (write-gated)
            if u.weapon_cooldown <= ready_cd:
                if dist <= rng + 0.35:
                    record_assigned_damage(ledger, target.tag, estimate_unit_damage(u, target))
                u.attack(target)
                continue

            # 3. Cooldown standoff kiting: glide back during 2.36s cooldown away from shorter-range AA
            if aa_threats:
                u.move(safe_retreat_point(bot, u, aa_threats, distance=4.5, fallback=ctx.retreat_point))
            elif dist > rng - 0.5:
                u.move(target.position)
            else:
                u.attack(target)
