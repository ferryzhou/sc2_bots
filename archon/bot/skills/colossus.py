"""Isolated Colossus micro skill.

Core behaviors:
- Target clumped light units (Marines, Zerglings, Hydras, Zealots) for maximum splash.
- Stay at max beam range (7, or 9 with Extended Thermal Lance) behind frontline.
- Pull back immediately from melee threats and anti-air hunters (Vikings, Corruptors).
"""

from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.unit import Unit

from bot.skills.base import UnitSkill, can_shoot_target, effective_range, step_away_point
from bot.types import SkillContext

ANTI_COLOSSUS_AIR = {UnitID.VIKINGFIGHTER, UnitID.CORRUPTOR, UnitID.VOIDRAY, UnitID.TEMPEST}
LIGHT_SWARM_BONUS: dict[UnitID, float] = {
    UnitID.MARINE: 35.0,
    UnitID.HYDRALISK: 32.0,
    UnitID.ZERGLING: 28.0,
    UnitID.BANELING: 30.0,
    UnitID.ZEALOT: 26.0,
    UnitID.ADEPT: 26.0,
    UnitID.GHOST: 28.0,
}


def _pick_splash_target(unit: Unit, ground_enemies: list[Unit]) -> Unit | None:
    best: Unit | None = None
    best_score = -1e9
    for e in ground_enemies:
        dist = unit.distance_to(e)
        rng = effective_range(unit, e)
        if dist > rng + 3.0:
            continue
        # Count splashable neighbours within 2.0 radius of target
        clump = sum(1 for o in ground_enemies if o.tag != e.tag and o.distance_to(e) <= 2.2)
        in_range = 40.0 if dist <= rng + 0.1 else -10.0 * (dist - rng)
        score = in_range + LIGHT_SWARM_BONUS.get(e.type_id, 0.0) + 12.0 * clump - 1.5 * dist
        if score > best_score:
            best_score = score
            best = e
    return best


class ColossusSkill(UnitSkill):
    name = "colossus"
    unit_types = (UnitID.COLOSSUS,)

    def execute(self, ctx: SkillContext) -> None:
        units = ctx.units
        if not units:
            return
        ground_enemies = [e for e in ctx.enemies if not e.is_flying and can_shoot_target(units[0], e)]
        air_hunters = [e for e in ctx.enemies if e.type_id in ANTI_COLOSSUS_AIR]

        if not ground_enemies and not air_hunters:
            for u in units:
                if u.distance_to(ctx.target) > 5.0:
                    u.attack(ctx.target)
            return

        for u in units:
            close_hunters = [e for e in air_hunters if u.distance_to(e) <= 10.5]
            nearby_ground = [e for e in ground_enemies if u.distance_to(e) <= 13.0]

            # Pull back from dedicated anti-air hunters when weapon on cooldown or low shields
            if close_hunters and (u.weapon_cooldown > 2.0 or u.shield_percentage < 0.35):
                u.move(step_away_point(u, close_hunters, distance=4.0, fallback=ctx.retreat_point))
                continue

            if not nearby_ground:
                u.move(ctx.retreat_point if close_hunters else ctx.target)
                continue

            target = _pick_splash_target(u, nearby_ground)
            if target is None:
                u.attack(ctx.target)
                continue

            dist = u.distance_to(target)
            rng = effective_range(u, target)

            if u.weapon_cooldown <= 2.0:
                u.attack(target)
                continue

            # Kite back whenever enemies get inside comfortable max range
            close_threats = [e for e in nearby_ground if u.distance_to(e) < max(5.5, rng - 1.2)]
            if close_threats:
                u.move(step_away_point(u, close_threats, distance=3.0, fallback=ctx.retreat_point))
            elif dist > rng:
                u.move(target.position)
            else:
                u.attack(target)
