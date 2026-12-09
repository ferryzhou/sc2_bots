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
    VelocityTracker,
    can_shoot_target,
    collect_danger_effects,
    dodge_effect_point,
    effective_range,
    estimate_unit_damage,
    get_tick_damage_ledger,
    is_pathable_or_flyable,
    pick_best_target,
    record_assigned_damage,
    safe_retreat_point,
)
from bot.types import SkillContext

import math

FF_CAST_RANGE = 9.0
FF_OVERLAP_DIST = 2.1
GS_RADIUS = 4.5

FF_TARGET_WEIGHT: dict[UnitID, float] = {
    UnitID.ZEALOT: 2.0,
    UnitID.BANELING: 2.2,
    UnitID.ZERGLING: 1.0,
    UnitID.ROACH: 1.7,
    UnitID.HELLIONTANK: 1.8,
    UnitID.ADEPT: 1.4,
    UnitID.MARINE: 1.0,
    UnitID.HYDRALISK: 1.1,
}


def _pick_forcefield_point(
    bot,
    unit: Unit,
    enemies: list[Unit],
    allies: list[Unit],
    active_ffs: list[Point2],
    army_center: Point2,
    vel: dict[int, tuple[float, float]] | None = None,
) -> Point2 | None:
    """Build a contiguous perpendicular Force Field wall tightly in front of approaching ground swarms."""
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
        and unit.distance_to(e) <= FF_CAST_RANGE + 1.5
        and e.distance_to(army_center) <= 10.5
    ]
    if len(swarm_candidates) < 2:
        return None

    # Anchor on the closest threatening melee/short-range cluster (favoring Banelings/Zealots/Roaches)
    swarm_candidates.sort(
        key=lambda e: e.distance_to(army_center) - 0.8 * FF_TARGET_WEIGHT.get(e.type_id, 1.0)
    )
    front_group = swarm_candidates[: min(8, len(swarm_candidates))]
    w_sum = sum(FF_TARGET_WEIGHT.get(o.type_id, 1.0) for o in front_group)
    if w_sum < 2.2:
        return None

    vel_map = vel or {}
    sx = 0.0
    sy = 0.0
    for o in front_group:
        vx, vy = vel_map.get(o.tag, (0.0, 0.0))
        sx += o.position.x + vx * 0.25
        sy += o.position.y + vy * 0.25
    swarm_center = Point2((sx / len(front_group), sy / len(front_group)))

    front_e = min(front_group, key=lambda e: e.distance_to(army_center))
    fvx, fvy = vel_map.get(front_e.tag, (0.0, 0.0))
    front_pos = Point2((front_e.position.x + fvx * 0.25, front_e.position.y + fvy * 0.25))

    dx = swarm_center.x - army_center.x
    dy = swarm_center.y - army_center.y
    mag = math.hypot(dx, dy)
    if mag < 0.5:
        return None
    ux, uy = dx / mag, dy / mag
    px, py = -uy, ux

    # Place wall cleanly ahead of the approaching swarm without dropping it behind the front wave
    wall_dist = max(2.0, min(mag - 1.2, front_pos.distance_to(army_center) - 1.5, mag * 0.68))
    wall_center = Point2((army_center.x + ux * wall_dist, army_center.y + uy * wall_dist))

    for lateral in (0.0, 2.35, -2.35, 4.7, -4.7):
        cand = Point2((wall_center.x + px * lateral, wall_center.y + py * lateral))
        if unit.distance_to(cand) > FF_CAST_RANGE + 0.4:
            continue
        if not is_pathable_or_flyable(bot, unit, cand):
            continue
        if any(cand.distance_to(f) <= FF_OVERLAP_DIST for f in active_ffs):
            continue
        if any(not a.is_flying and a.distance_to(cand) < 1.3 for a in allies):
            continue
        # Place lateral wing Force Fields when enemies are within wing reach
        if lateral != 0.0 and not any(e.distance_to(cand) <= 4.5 for e in swarm_candidates):
            continue
        return cand

    return None


class SentrySkill(UnitSkill):
    name = "sentry"
    unit_types = (UnitID.SENTRY,)

    def __init__(self) -> None:
        self._recent_ffs: list[tuple[Point2, float]] = []
        self._ff_cd: dict[int, float] = {}
        self._gs_until: dict[int, float] = {}
        self._vel_tracker = VelocityTracker()

    def execute(self, ctx: SkillContext) -> None:
        units = list(ctx.units)
        if not units:
            return
        enemies = [e for e in ctx.enemies if not (e.is_cloaked and not e.is_revealed)]
        bot = ctx.bot
        danger_zones = collect_danger_effects(bot, ctx.enemies, include_novas=True)
        if not enemies:
            for u in units:
                if danger_zones:
                    dodge_pt = dodge_effect_point(bot, u, danger_zones, ctx.retreat_point)
                    if dodge_pt is not None:
                        u.move(dodge_pt)
                        continue
                if u.distance_to(ctx.target) > 4.5:
                    u.attack(ctx.target)
            return

        now = float(getattr(bot, "time", 0.0))
        game_step = float(getattr(getattr(bot, "client", None), "game_step", 4))
        ready_cd = game_step + 1.0

        self._recent_ffs = [(pt, ts) for pt, ts in self._recent_ffs if now - ts <= 10.5]
        active_ffs: list[Point2] = [pt for pt, _ in self._recent_ffs]
        vel = self._vel_tracker.update(enemies, now)
        ledger = get_tick_damage_ledger(bot)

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
        enemy_center = Point2(
            (
                sum(e.position.x for e in enemies) / len(enemies),
                sum(e.position.y for e in enemies) / len(enemies),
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
            # 0. Dodge active AoE danger zones (Corrosive Bile / Psi Storm / Nuke / Nova)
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

            # 2. Place Force Field wall in front of advancing non-massive ground swarms
            can_ff = energy >= 50.0 and (not ranged_enemies or bool(gs_positions) or energy >= 125.0)
            if can_ff and now >= self._ff_cd.get(u.tag, 0.0):
                ff_pt = _pick_forcefield_point(
                    bot, u, enemies, combat_allies, active_ffs, army_center, vel=vel
                )
                if ff_pt is not None:
                    u(AbilityId.FORCEFIELD_FORCEFIELD, ff_pt)
                    active_ffs.append(ff_pt)
                    self._recent_ffs.append((ff_pt, now))
                    self._ff_cd[u.tag] = now + 0.55
                    continue

            # 3. Pull wounded Sentry out of immediate fire (keeping GS covering ranged allies)
            threats = [
                e
                for e in enemies
                if e.can_attack and u.distance_to(e) <= effective_range(e, u) + 1.5
            ]
            critically_low = float(getattr(u, "health_percentage", 1.0)) < 0.50
            if u.shield_percentage < 0.25 and threats and len(combat_allies) >= 2:
                if has_gs and ranged_allies and not critically_low:
                    gs_back = army_center.towards(enemy_center, -1.6)
                    u.move(
                        safe_retreat_point(
                            bot, u, threats, distance=2.0, fallback=gs_back, shelter_bias=gs_back
                        )
                    )
                else:
                    u.move(safe_retreat_point(bot, u, threats, distance=4.0, fallback=ctx.retreat_point))
                continue

            # 4. Keep active Guardian Shield centered over our ranged allies
            if has_gs and ranged_allies and u.distance_to(army_center) > 2.8:
                u.move(army_center)
                continue

            # 5. Fire Disruption Beam at best nearby target from safe range (overkill-aware)
            shootable = [e for e in enemies if can_shoot_target(u, e) and u.distance_to(e) <= 12.0]
            target = (
                pick_best_target(u, shootable, max_extra_range=3.5, assigned_damage=ledger)
                if shootable
                else None
            )
            if target is not None:
                dist = u.distance_to(target)
                rng = effective_range(u, target)
                if u.weapon_cooldown <= ready_cd and dist <= rng + 0.35:
                    record_assigned_damage(ledger, target.tag, estimate_unit_damage(u, target))
                    u.attack(target)
                elif u.weapon_cooldown > 3.0 and threats and dist < rng - 0.5:
                    u.move(safe_retreat_point(bot, u, threats, distance=2.2, fallback=ctx.retreat_point))
                else:
                    u.attack(target)
            elif u.distance_to(army_center) > 3.0:
                u.move(army_center)
            elif u.distance_to(ctx.target) > 5.0:
                u.attack(ctx.target)
