"""Isolated Immortal micro skill.

Core behaviors:
- Focus-fire high-value armored ground units (Roaches, Marauders, Siege Tanks, Stalkers, Ultralisks).
- Stutter-step between shots (Immortal has long reload; maximize range advantage vs short-range units).
- Pull back slightly once shields are depleted so Barrier / allies absorb hits.
"""

from sc2.ids.unit_typeid import UnitTypeId as UnitID

from bot.skills.base import UnitSkill, can_shoot_target, effective_range, pick_best_target, step_away_point
from bot.types import SkillContext

IMMORTAL_PRIORITY: dict[UnitID, float] = {
    UnitID.SIEGETANKSIEGED: 40.0,
    UnitID.SIEGETANK: 32.0,
    UnitID.ULTRALISK: 36.0,
    UnitID.THOR: 34.0,
    UnitID.COLOSSUS: 32.0,
    UnitID.IMMORTAL: 28.0,
    UnitID.ROACH: 26.0,
    UnitID.MARAUDER: 26.0,
    UnitID.STALKER: 22.0,
    UnitID.LURKERMPBURROWED: 32.0,
}


class ImmortalSkill(UnitSkill):
    name = "immortal"
    unit_types = (UnitID.IMMORTAL,)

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
            nearby = [e for e in ground_enemies if u.distance_to(e) <= 12.0]
            if not nearby:
                u.attack(ctx.target)
                continue

            target = pick_best_target(
                u,
                nearby,
                priority_bonus=IMMORTAL_PRIORITY,
                prefer_armored=True,
                max_extra_range=4.0,
            )
            if target is None:
                u.attack(ctx.target)
                continue

            dist = u.distance_to(target)
            rng = effective_range(u, target)

            if u.weapon_cooldown <= 2.0:
                u.attack(target)
                continue

            enemy_rng = max(target.ground_range, 1.0) + u.radius + target.radius
            if (enemy_rng < rng - 0.5 and dist < rng - 0.5) or u.shield_percentage < 0.25:
                u.move(step_away_point(u, nearby, distance=2.6, fallback=ctx.retreat_point))
            elif dist > rng:
                u.move(target.position)
            else:
                u.attack(target)
