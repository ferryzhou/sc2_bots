"""Isolated Sentry micro skill.

Core behaviors:
- Non-overlapping Guardian Shield (-2 ranged damage in 4.5 radius) when engaging ranged enemies
  (Marines, Hydralisks, Stalkers, Mutalisks), keeping shielded Sentries positioned over friendly ranged units.
- Smart anti-swarm Force Field placement in front of advancing non-massive ground swarms
  (Zealots, Zerglings, Banelings, Roaches), avoiding stacking Force Fields on the same tile.
- Fragile caster preservation: dodge AoE danger zones, pull wounded Sentries back, and fire
  Disruption Beam safely from behind the frontline.
"""

from sc2.ids.ability_id import AbilityId
from sc2.ids.buff_id import BuffId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.position import Point2
from sc2.unit import Unit

from bot.skills.base import (
    UnitSkill,
    can_shoot_target,
    collect_danger_effects,
    dodge_effect_point,
    effective_range,
    pick_best_target,
    step_away_point,
)
from bot.types import SkillContext

FF_CAST_RANGE = 9.0
FF_OVERLAP_DIST = 2.6
GS_RADIUS = 4.5

FF_TARGET_WEIGHT: dict[UnitID, float] = {
    UnitID.ZEALOT: 1.6,
    UnitID.BANELING: 1.8,
    UnitID.ZERGLING: 0.9,
    UnitID.ROACH: 1.5,
    UnitID.HELLIONTANK: 1.6,
    UnitID.ADEPT: 1.3,
    UnitID.MARINE: 1.0,
    UnitID.HYDRALISK: 1.2,
}


def _pick_forcefield_point(
    unit: Unit,
    enemies: list[Unit],
    allies: list[Unit],
    active_ffs: list[Point2],
    army_center: Point2,
) -> Point2 | None:
    """Place a Force Field just in front of an advancing non-massive ground swarm."""
    # Force Fields are shattered instantly by Massive units (Ultralisk, Archon, Thor, Colossus)
    if any(not e.is_flying and getattr(e, "is_massive", False) and unit.distance_to(e) <= 10.0 for e in enemies):
        return None

    swarm_candidates = [
        e
        for e in enemies
        if not e.is_flying
        and not e.is_structure
        and not getattr(e, "is_massive", False)
        and e.ground_range <= 4.5
        and unit.distance_to(e) <= FF_CAST_RANGE + 1.0
        and e.distance_to(army_center) <= 8.5
    ]
    if len(swarm_candidates) < 2:
        return None

    best_pt: Point2 | None = None
    best_score = -1e9
    for anchor in swarm_candidates:
        cluster = [o for o in swarm_candidates if o.position.distance_to(anchor.position) <= 2.3]
        w_sum = sum(FF_TARGET_WEIGHT.get(o.type_id, 1.0) for o in cluster)
        if w_sum < 2.4:
            continue

        cx = sum(o.position.x for o in cluster) / len(cluster)
        cy = sum(o.position.y for o in cluster) / len(cluster)
        cluster_pt = Point2((cx, cy))
        # Place 0.9 tiles toward our army so the Force Field walls off the approaching swarm
        ff_pt = cluster_pt.towards(army_center, 0.9)

        if unit.distance_to(ff_pt) > FF_CAST_RANGE + 0.5:
            continue
        if any(ff_pt.distance_to(f) <= FF_OVERLAP_DIST for f in active_ffs):
            continue
        # Avoid trapping our own melee units inside the Force Field
        if any(not a.is_flying and a.distance_to(ff_pt) < 1.35 for a in allies):
            continue

        # Prefer blocking the closest threatening clump to our army
        score = w_sum * 10.0 - 2.0 * ff_pt.distance_to(army_center)
        if score > best_score:
            best_score = score
            best_pt = ff_pt

    return best_pt


class SentrySkill(UnitSkill):
    name = "sentry"
    unit_types = (UnitID.SENTRY,)

    def __init__(self) -> None:
        self._recent_ffs: list[tuple[Point2, float]] = []
        self._ff_cd: dict[int, float] = {}
        self._gs_until: dict[int, float] = {}

    def execute(self, ctx: SkillContext) -> None:
        units = list(ctx.units)
        if not units:
            return
        enemies = [e for e in ctx.enemies if not (e.is_cloaked and not e.is_revealed)]
        if not enemies:
            for u in units:
                if u.distance_to(ctx.target) > 4.5:
                    u.attack(ctx.target)
            return

        bot = ctx.bot
        now = float(getattr(bot, "time", 0.0))
        self._recent_ffs = [(pt, ts) for pt, ts in self._recent_ffs if now - ts <= 10.5]
        active_ffs: list[Point2] = [pt for pt, _ in self._recent_ffs]
        danger_zones = collect_danger_effects(bot)

        # Compute friendly ranged/army center so Guardian Shield covers maximum allies
        combat_allies = [
            a for a in ctx.allies if a.type_id not in (UnitID.PROBE, UnitID.OBSERVER)
        ]
        ranged_allies = [
            a
            for a in combat_allies
            if a.type_id != UnitID.SENTRY and (a.ground_range >= 3.0 or a.air_range >= 3.0)
        ]
        anchor_group = ranged_allies or combat_allies or units
        army_center = Point2(
            (
                sum(a.position.x for a in anchor_group) / len(anchor_group),
                sum(a.position.y for a in anchor_group) / len(anchor_group),
            )
        )

        # Track active Guardian Shields across all friendly Sentries
        gs_positions: list[Point2] = [
            u.position
            for u in units
            if u.has_buff(BuffId.GUARDIANSHIELD) or now < self._gs_until.get(u.tag, 0.0)
        ]
        ranged_enemies = [
            e
            for e in enemies
            if e.can_attack and max(float(e.ground_range), float(e.air_range)) >= 3.0
        ]

        for u in units:
            # 0. Dodge active AoE danger zones (Corrosive Bile / Psi Storm / Nuke)
            if danger_zones:
                dodge_pt = dodge_effect_point(bot, u, danger_zones, ctx.retreat_point)
                if dodge_pt is not None:
                    u.move(dodge_pt)
                    continue

            energy = float(getattr(u, "energy", 0.0))
            has_gs = u.has_buff(BuffId.GUARDIANSHIELD) or now < self._gs_until.get(u.tag, 0.0)

            # 1. Pop non-overlapping Guardian Shield when ranged enemies engage our army
            if (
                energy >= 75.0
                and not has_gs
                and ranged_enemies
                and any(u.distance_to(e) <= 12.0 for e in ranged_enemies)
                and not any(u.distance_to(p) <= GS_RADIUS - 0.5 for p in gs_positions)
            ):
                u(AbilityId.GUARDIANSHIELD_GUARDIANSHIELD)
                self._gs_until[u.tag] = now + 10.5
                gs_positions.append(u.position)
                continue

            # 2. Place Force Field in front of advancing non-massive ground swarms
            if energy >= 50.0 and now >= self._ff_cd.get(u.tag, 0.0):
                ff_pt = _pick_forcefield_point(u, enemies, combat_allies, active_ffs, army_center)
                if ff_pt is not None:
                    u(AbilityId.FORCEFIELD_FORCEFIELD, ff_pt)
                    active_ffs.append(ff_pt)
                    self._recent_ffs.append((ff_pt, now))
                    self._ff_cd[u.tag] = now + 0.6
                    continue

            # 3. Pull wounded Sentry out of immediate fire
            threats = [
                e
                for e in enemies
                if e.can_attack and u.distance_to(e) <= effective_range(e, u) + 1.5
            ]
            if u.shield_percentage < 0.25 and threats and len(combat_allies) >= 2:
                u.move(step_away_point(u, threats, distance=4.0, fallback=ctx.retreat_point))
                continue

            # 4. Keep active Guardian Shield centered over our ranged allies
            if has_gs and ranged_allies and u.distance_to(army_center) > 2.4:
                u.move(army_center)
                continue

            # 5. Fire Disruption Beam at best nearby target from safe range
            shootable = [e for e in enemies if can_shoot_target(u, e) and u.distance_to(e) <= 12.0]
            target = pick_best_target(u, shootable, max_extra_range=3.5) if shootable else None
            if target is not None:
                if u.weapon_cooldown > 3.0 and threats and u.distance_to(target) < effective_range(u, target) - 0.5:
                    u.move(step_away_point(u, threats, distance=2.2, fallback=ctx.retreat_point))
                else:
                    u.attack(target)
            elif u.distance_to(army_center) > 3.0:
                u.move(army_center)
            elif u.distance_to(ctx.target) > 5.0:
                u.attack(ctx.target)
