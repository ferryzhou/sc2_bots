"""Isolated Void Ray micro skill.

Core behaviors:
- Activate Prismatic Alignment only when engaging armored targets in beam range.
- Focus-fire armored air/ground targets (Void Rays, Corruptors, Battlecruisers, Carriers, Stalkers, Roaches).
- Pull wounded Void Rays back to the rear of the flock so shields survive.
"""

from sc2.ids.ability_id import AbilityId
from sc2.ids.buff_id import BuffId
from sc2.ids.unit_typeid import UnitTypeId as UnitID

from bot.skills.base import UnitSkill, can_shoot_target, effective_range, pick_best_target, step_away_point
from bot.types import SkillContext

VOIDRAY_PRIORITY: dict[UnitID, float] = {
    UnitID.VOIDRAY: 32.0,
    UnitID.CORRUPTOR: 34.0,
    UnitID.BATTLECRUISER: 36.0,
    UnitID.CARRIER: 34.0,
    UnitID.TEMPEST: 30.0,
    UnitID.VIKINGFIGHTER: 30.0,
    UnitID.STALKER: 24.0,
    UnitID.ROACH: 22.0,
    UnitID.SIEGETANKSIEGED: 24.0,
    UnitID.THOR: 26.0,
}


class VoidRaySkill(UnitSkill):
    name = "void_ray"
    unit_types = (UnitID.VOIDRAY,)

    def __init__(self) -> None:
        self._align_ready_at: dict[int, float] = {}

    def execute(self, ctx: SkillContext) -> None:
        units = ctx.units
        if not units:
            return
        enemies = [e for e in ctx.enemies if can_shoot_target(units[0], e)]
        if not enemies:
            for u in units:
                if u.distance_to(ctx.target) > 4.0:
                    u.attack(ctx.target)
            return

        now = ctx.bot.time
        for u in units:
            nearby = [e for e in enemies if u.distance_to(e) <= 13.0]
            if not nearby:
                u.attack(ctx.target)
                continue

            # Pull critically low Void Ray out of immediate AA fire
            aa_threats = [e for e in nearby if e.can_attack_air and u.distance_to(e) <= effective_range(e, u) + 1.5]
            if u.shield_percentage < 0.15 and u.health_percentage < 0.70 and aa_threats:
                u.move(step_away_point(u, aa_threats, distance=5.0, fallback=ctx.retreat_point))
                continue

            target = pick_best_target(
                u,
                nearby,
                priority_bonus=VOIDRAY_PRIORITY,
                prefer_armored=True,
                max_extra_range=5.0,
            )
            if target is None:
                u.attack(ctx.target)
                continue

            dist = u.distance_to(target)
            rng = effective_range(u, target)

            # Activate Prismatic Alignment when armored target is in beam range
            if (
                target.is_armored
                and dist <= rng + 0.5
                and not u.has_buff(BuffId.VOIDRAYSWARMDAMAGEBOOST)
                and now >= self._align_ready_at.get(u.tag, 0.0)
            ):
                u(AbilityId.EFFECT_VOIDRAYPRISMATICALIGNMENT)
                self._align_ready_at[u.tag] = now + 44.0

            # Avoid over-closing past max beam range against anti-air shooters
            if target.can_attack_air and dist < rng - 1.5 and u.shield_percentage < 0.50:
                u.move(step_away_point(u, [target], distance=2.0, fallback=ctx.retreat_point))
            else:
                u.attack(target)
