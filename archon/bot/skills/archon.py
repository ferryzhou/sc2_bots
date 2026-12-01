"""Isolated Archon micro skill.

Core behaviors:
- Splash-focused target selection against clumped biological / light units (Zealots, Marines, Zerglings, Hydralisks).
- Tank frontline damage with massive shields; pull back briefly only when shields are nearly depleted and healthier allies remain.
"""

from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.unit import Unit

from bot.skills.base import UnitSkill, can_shoot_target, effective_range, step_away_point
from bot.types import SkillContext

ARCHON_BONUS: dict[UnitID, float] = {
    UnitID.ZEALOT: 30.0,
    UnitID.ZERGLING: 30.0,
    UnitID.BANELING: 34.0,
    UnitID.HYDRALISK: 28.0,
    UnitID.MARINE: 28.0,
    UnitID.MUTALISK: 36.0,
    UnitID.PHOENIX: 32.0,
    UnitID.VOIDRAY: 28.0,
    UnitID.HIGHTEMPLAR: 32.0,
    UnitID.ARCHON: 24.0,
}


def _pick_archon_target(unit: Unit, enemies: list[Unit]) -> Unit | None:
    best: Unit | None = None
    best_score = -1e9
    for e in enemies:
        dist = unit.distance_to(e)
        rng = effective_range(unit, e)
        if dist > rng + 6.0:
            continue
        clump = sum(1 for o in enemies if o.tag != e.tag and o.distance_to(e) <= 1.8)
        in_range = 40.0 if dist <= rng + 0.2 else -8.0 * (dist - rng)
        bio_bonus = 18.0 if e.is_biological else 0.0
        low_hp = 20.0 * (1.0 - (e.health + e.shield) / max(1.0, e.health_max + e.shield_max))
        score = in_range + bio_bonus + ARCHON_BONUS.get(e.type_id, 0.0) + 14.0 * clump + low_hp - 2.0 * dist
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

        healthy_allies = sum(1 for a in ctx.allies if a.can_attack and a.shield_percentage > 0.25)
        for u in units:
            nearby = [e for e in enemies if u.distance_to(e) <= 16.0]
            if not nearby:
                closest_any = min(enemies, key=lambda e: u.distance_to(e))
                u.attack(closest_any.position)
                continue

            if u.shield_percentage < 0.08 and healthy_allies >= 2 and u.weapon_cooldown > 2.0:
                u.move(step_away_point(u, nearby, distance=3.5, fallback=ctx.retreat_point))
                continue

            target = _pick_archon_target(u, nearby)
            if target is not None:
                rng = effective_range(u, target)
                # Advance during cooldown so faster bio/air cannot kite out of Archon's 3-range splash
                if u.weapon_cooldown > 4.0 and u.distance_to(target) > rng * 0.75:
                    u.move(target.position)
                else:
                    u.attack(target)
            else:
                u.attack(ctx.target)
