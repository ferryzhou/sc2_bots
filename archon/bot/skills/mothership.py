"""Isolated Mothership micro skill (Time Warp + Cloaking Field + detector sniping).

Core behaviors:
- Cast Time Warp (EFFECT_TIMEWARP, 100 energy, 50% move & attack-speed slow in 4.0 radius)
  onto the densest enemy combat cluster without overlapping active Time Warps.
- Snipe enemy detectors (Raven, Overseer, Observer, Missile Turret, Spore Crawler, Photon Cannon)
  first so friendly units stay protected under the 5.0-radius Cloaking Field.
- Stay positioned over the friendly army centroid to maximize Cloaking Field coverage while
  pulling back if critically low under heavy AA focus-fire.
"""

from sc2.ids.ability_id import AbilityId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.position import Point2
from sc2.unit import Unit

from bot.skills.base import (
    UnitSkill,
    can_shoot_target,
    effective_range,
    pick_best_target,
    step_away_point,
)
from bot.types import SkillContext

MOTHERSHIP_PRIORITY: dict[UnitID, float] = {
    UnitID.RAVEN: 60.0,
    UnitID.OVERSEER: 60.0,
    UnitID.OBSERVER: 60.0,
    UnitID.MISSILETURRET: 55.0,
    UnitID.SPORECRAWLER: 55.0,
    UnitID.PHOTONCANNON: 55.0,
    UnitID.CORRUPTOR: 44.0,
    UnitID.VIKINGFIGHTER: 44.0,
    UnitID.VOIDRAY: 42.0,
    UnitID.TEMPEST: 42.0,
    UnitID.BATTLECRUISER: 40.0,
    UnitID.HYDRALISK: 38.0,
    UnitID.MARINE: 34.0,
    UnitID.STALKER: 32.0,
}

TIMEWARP_CAST_RANGE = 9.0
TIMEWARP_RADIUS = 3.5


def _pick_timewarp_point(
    unit: Unit,
    enemies: list[Unit],
    active_tws: list[Point2],
) -> Point2 | None:
    """Select the densest enemy combat cluster within Time Warp cast range."""
    candidates = [
        e
        for e in enemies
        if e.can_attack
        and unit.distance_to(e) <= TIMEWARP_CAST_RANGE + 2.0
        and not any(e.position.distance_to(t) <= 3.8 for t in active_tws)
    ]
    if len(candidates) < 2:
        return None

    best_pt: Point2 | None = None
    best_count = 0
    for anchor in candidates:
        cluster = [o for o in candidates if o.position.distance_to(anchor.position) <= TIMEWARP_RADIUS]
        if len(cluster) > best_count:
            cx = sum(o.position.x for o in cluster) / len(cluster)
            cy = sum(o.position.y for o in cluster) / len(cluster)
            center = Point2((cx, cy))
            if unit.distance_to(center) <= TIMEWARP_CAST_RANGE + 1.5:
                best_count = len(cluster)
                best_pt = center
    return best_pt if best_count >= 2 else None


class MothershipSkill(UnitSkill):
    name = "mothership"
    unit_types = (UnitID.MOTHERSHIP,)

    def __init__(self) -> None:
        self._recent_tws: list[tuple[Point2, float]] = []

    def execute(self, ctx: SkillContext) -> None:
        units = list(ctx.units)
        if not units:
            return
        enemies = [e for e in ctx.enemies if can_shoot_target(units[0], e)]
        if not enemies:
            for u in units:
                if u.distance_to(ctx.target) > 5.0:
                    u.attack(ctx.target)
            return

        bot = ctx.bot
        now = float(getattr(bot, "time", 0.0))
        self._recent_tws = [(pt, ts) for pt, ts in self._recent_tws if now - ts <= 10.5]
        active_tws = [pt for pt, _ in self._recent_tws]

        combat_allies = [
            a for a in ctx.allies if a.type_id not in (UnitID.MOTHERSHIP, UnitID.PROBE, UnitID.OBSERVER)
        ]
        army_center = (
            Point2(
                (
                    sum(a.position.x for a in combat_allies) / len(combat_allies),
                    sum(a.position.y for a in combat_allies) / len(combat_allies),
                )
            )
            if combat_allies
            else None
        )

        enemy_cx = sum(e.position.x for e in enemies) / len(enemies)
        enemy_cy = sum(e.position.y for e in enemies) / len(enemies)
        enemy_center = Point2((enemy_cx, enemy_cy))

        cloak_anchor = (
            army_center.towards(enemy_center, -3.2)
            if army_center is not None
            else None
        )

        for u in units:
            # Guard in-flight Time Warp cast so subsequent ticks don't cancel it
            if any(
                getattr(o, "ability", None) is not None
                and o.ability.id == AbilityId.EFFECT_TIMEWARP
                for o in getattr(u, "orders", ())
            ):
                continue

            energy = float(getattr(u, "energy", 0.0))

            # 0. Cast Time Warp on the densest enemy combat cluster (-50% move & attack speed)
            if energy >= 100.0:
                tw_pt = _pick_timewarp_point(u, enemies, active_tws)
                if tw_pt is not None:
                    u(AbilityId.EFFECT_TIMEWARP, tw_pt)
                    if u.distance_to(tw_pt) <= TIMEWARP_CAST_RANGE:
                        active_tws.append(tw_pt)
                        self._recent_tws.append((tw_pt, now))
                    continue

            aa_threats = [
                e
                for e in enemies
                if e.can_attack_air and u.distance_to(e) <= effective_range(e, u) + 2.2
            ]

            # 1. If under heavy AA pressure (or on weapon cooldown with AA nearby), kite back
            #    while staying near the Cloaking Field anchor behind our army.
            if aa_threats and (u.shield_percentage < 0.75 or float(getattr(u, "weapon_cooldown", 0.0)) > 0.0):
                retreat_pt = step_away_point(u, aa_threats, distance=4.5, fallback=ctx.retreat_point)
                if (
                    cloak_anchor is not None
                    and cloak_anchor.distance_to(enemy_center) > u.distance_to(enemy_center) + 0.5
                    and u.shield_percentage >= 0.40
                ):
                    u.move(cloak_anchor)
                else:
                    u.move(retreat_pt)
                continue

            # 2. Focus-fire enemy detectors first, then anti-air threats — but when escorting
            #    combat allies, only shoot targets already in weapon range so we never walk
            #    out of our safe cloak-anchor into short-range AA fire.
            in_range = [e for e in enemies if u.distance_to(e) <= effective_range(u, e) + 0.5]
            if in_range:
                target = pick_best_target(
                    u, in_range, priority_bonus=MOTHERSHIP_PRIORITY, max_extra_range=2.0
                )
                if target is not None:
                    u.attack(target)
                    continue

            if cloak_anchor is not None:
                if u.distance_to(cloak_anchor) > 1.2:
                    u.move(cloak_anchor)
                continue

            nearby = [e for e in enemies if u.distance_to(e) <= 14.0]
            target = (
                pick_best_target(u, nearby, priority_bonus=MOTHERSHIP_PRIORITY, max_extra_range=5.0)
                if nearby
                else None
            )
            if target is not None:
                u.attack(target)
            else:
                u.attack(ctx.target)
