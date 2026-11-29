"""Isolated Void Ray micro skill.

Core behaviors:
- Activate Prismatic Alignment only when engaging armored targets in beam range.
- Focus-fire armored air/ground targets (Void Rays, Corruptors, Battlecruisers, Carriers, Stalkers, Roaches).
- Pull wounded Void Rays back to the rear of the flock so shields survive.
"""

from sc2.ids.ability_id import AbilityId
from sc2.ids.buff_id import BuffId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.position import Point2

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
        units = list(ctx.units)
        if not units:
            return
        enemies = [e for e in ctx.enemies if can_shoot_target(units[0], e)]
        if not enemies:
            for u in units:
                if u.distance_to(ctx.target) > 4.0:
                    u.attack(ctx.target)
            return

        now = ctx.bot.time
        cx = sum(u.position.x for u in units) / len(units)
        cy = sum(u.position.y for u in units) / len(units)
        squad_center = Point2((cx, cy))

        # Pick a shared squad focus target (lowest EHP armored threat near the flock)
        # so Void Rays delete enemies sequentially instead of splitting beam DPS.
        squad_nearby = [e for e in enemies if e.distance_to(squad_center) <= 13.0]
        focus_target = None
        if squad_nearby:
            focus_target = max(
                squad_nearby,
                key=lambda e: (
                    VOIDRAY_PRIORITY.get(e.type_id, 0.0)
                    + (22.0 if e.is_armored else 0.0)
                    + 55.0 * (1.0 - (e.health + e.shield) / max(1.0, e.health_max + e.shield_max))
                    - 3.0 * e.distance_to(squad_center)
                ),
            )

        healthy_allies = sum(1 for u in units if u.shield_percentage >= 0.15 or u.health_percentage >= 0.65)

        for u in units:
            nearby = [e for e in enemies if u.distance_to(e) <= 13.0]
            if not nearby:
                u.attack(ctx.target)
                continue

            # Pull critically wounded Void Ray out of AA fire ONLY if healthier allies remain to tank/DPS
            aa_threats = [e for e in nearby if e.can_attack_air and u.distance_to(e) <= effective_range(e, u) + 1.5]
            if (
                healthy_allies >= 1
                and u.shield_percentage < 0.05
                and u.health_percentage < 0.55
                and aa_threats
            ):
                u.move(step_away_point(u, aa_threats, distance=5.5, fallback=ctx.retreat_point))
                continue

            if focus_target is not None and u.distance_to(focus_target) <= effective_range(u, focus_target) + 3.5:
                target = focus_target
            else:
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

            # Activate Prismatic Alignment only when solidly in beam range against committed targets
            # (avoid self-slowing by 25% when chasing a lone fleeing Corruptor at beam edge).
            committed = sum(1 for e in nearby if u.distance_to(e) <= effective_range(u, e) + 0.5)
            if (
                target.is_armored
                and (dist <= rng - 0.8 or (committed >= 2 and dist <= rng + 0.1))
                and not u.has_buff(BuffId.VOIDRAYSWARMDAMAGEBOOST)
                and now >= self._align_ready_at.get(u.tag, 0.0)
            ):
                u(AbilityId.EFFECT_VOIDRAYPRISMATICALIGNMENT)
                self._align_ready_at[u.tag] = now + 44.0

            # Keep continuous beam firing — never cancel beam with mid-shield move orders
            u.attack(target)
