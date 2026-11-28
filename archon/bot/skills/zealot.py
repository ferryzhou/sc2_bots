"""Isolated Zealot micro skill.

Core behaviors:
- Prioritize Siege Tanks, ranged bio, and armored/high-DPS backline.
- Avoid chasing air units or trickling ahead of ranged support.
"""

from sc2.ids.unit_typeid import UnitTypeId as UnitID

from bot.skills.base import UnitSkill, can_shoot_target, pick_best_target
from bot.types import SkillContext

ZEALOT_PRIORITY: dict[UnitID, float] = {
    UnitID.SIEGETANKSIEGED: 42.0,
    UnitID.SIEGETANK: 30.0,
    UnitID.IMMORTAL: 26.0,
    UnitID.COLOSSUS: 24.0,
    UnitID.MARAUDER: 20.0,
    UnitID.MARINE: 18.0,
    UnitID.STALKER: 18.0,
    UnitID.HYDRALISK: 22.0,
    UnitID.LURKERMPBURROWED: 25.0,
    UnitID.BANELING: -20.0,  # let ranged units snipe banelings first
}


class ZealotSkill(UnitSkill):
    name = "zealot"
    unit_types = (UnitID.ZEALOT,)

    def execute(self, ctx: SkillContext) -> None:
        units = ctx.units
        if not units:
            return
        ground_enemies = [e for e in ctx.enemies if not e.is_flying and can_shoot_target(units[0], e)]
        if not ground_enemies:
            for u in units:
                if u.distance_to(ctx.target) > 4.0:
                    u.attack(ctx.target)
            return

        for u in units:
            nearby = [e for e in ground_enemies if u.distance_to(e) <= 13.0]
            if not nearby:
                u.attack(ctx.target)
                continue

            target = pick_best_target(
                u,
                nearby,
                priority_bonus=ZEALOT_PRIORITY,
                max_extra_range=11.0,
            )
            if target is not None:
                u.attack(target)
            else:
                u.attack(ctx.target)
