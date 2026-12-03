"""Isolated Adept micro skill.

Core behaviors:
- Focus-fires Light ground targets (Zerglings, Marines, Zealots, Workers, Hydralisks)
  where Adepts deal 22 bonus damage (2-shotting Zerglings) with low-HP execution.
- Kites back on weapon cooldown against close melee threats (dist <= 3.0) so Adepts
  shoot safely from behind Zealots and Shield Batteries without getting surrounded.
"""

from sc2.ids.unit_typeid import UnitTypeId as UnitID

from bot.skills.base import UnitSkill, step_away_point
from bot.types import SkillContext

LIGHT_PRIORITY_TARGETS = {
    UnitID.ZERGLING,
    UnitID.BANELING,
    UnitID.MARINE,
    UnitID.HYDRALISK,
    UnitID.ZEALOT,
    UnitID.ADEPT,
    UnitID.REAPER,
    UnitID.PROBE,
    UnitID.DRONE,
    UnitID.SCV,
}


class AdeptSkill(UnitSkill):
    name = "adept"
    unit_types = (UnitID.ADEPT,)

    def execute(self, ctx: SkillContext) -> None:
        adepts = ctx.units
        if not adepts:
            return

        ground_enemies = [
            e
            for e in ctx.enemies
            if not e.is_flying and (not e.is_cloaked or e.is_revealed)
        ]

        for adept in adepts:
            if not ground_enemies:
                if adept.distance_to(ctx.target) > 3.5:
                    adept.attack(ctx.target)
                continue

            close_melee = [
                e
                for e in ground_enemies
                if e.can_attack_ground and e.ground_range <= 2.0 and adept.distance_to(e) <= 3.2
            ]

            # Kite back on weapon cooldown away from melee threats (or when low shield)
            if close_melee and (adept.weapon_cooldown > 0 or adept.shield_percentage < 0.25):
                safe = step_away_point(adept, close_melee, distance=3.0, fallback=ctx.retreat_point)
                adept.move(safe)
                continue

            # Prefer Light ground targets in range (bonus 22 dmg -> 2-shots Zerglings)
            in_range = [e for e in ground_enemies if adept.target_in_range(e, bonus_distance=0.5)]
            if in_range:
                light_in_range = [e for e in in_range if e.type_id in LIGHT_PRIORITY_TARGETS]
                pool = light_in_range or in_range
                target = min(pool, key=lambda e: (e.health + e.shield, adept.distance_to(e)))
                adept.attack(target)
                continue

            # Otherwise engage closest light/low-hp target near us or advance to objective
            nearby = [e for e in ground_enemies if adept.distance_to(e) <= 12.0]
            if nearby:
                target = min(
                    nearby,
                    key=lambda e: (0 if e.type_id in LIGHT_PRIORITY_TARGETS else 1, adept.distance_to(e), e.health + e.shield),
                )
                adept.attack(target)
                continue
            if adept.distance_to(ctx.target) > 3.5:
                adept.attack(ctx.target)
