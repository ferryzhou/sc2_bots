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
    DamageTracker,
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

MOTHERSHIP_PRIORITY: dict[UnitID, float] = {
    UnitID.RAVEN: 65.0,
    UnitID.OVERSEER: 65.0,
    UnitID.OBSERVER: 65.0,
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

DETECTOR_TYPES: frozenset[UnitID] = frozenset(
    {
        UnitID.RAVEN,
        UnitID.OVERSEER,
        UnitID.OBSERVER,
        UnitID.MISSILETURRET,
        UnitID.SPORECRAWLER,
        UnitID.PHOTONCANNON,
    }
)

TIMEWARP_CAST_RANGE = 9.0
TIMEWARP_RADIUS = 3.5


def _pick_timewarp_point(
    bot,
    unit: Unit,
    enemies: list[Unit],
    active_tws: list[Point2],
    vel_tracker: VelocityTracker,
    vel: dict[int, tuple[float, float]],
) -> Point2 | None:
    """Select the densest enemy combat cluster within Time Warp cast range (with light velocity lead)."""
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
            lead_vx = sum(vel.get(o.tag, (0.0, 0.0))[0] for o in cluster) / len(cluster)
            lead_vy = sum(vel.get(o.tag, (0.0, 0.0))[1] for o in cluster) / len(cluster)
            raw_center = Point2((cx, cy))
            center = Point2((cx + lead_vx * 0.25, cy + lead_vy * 0.25))
            if not is_pathable_or_flyable(bot, False, center) or unit.distance_to(center) > TIMEWARP_CAST_RANGE:
                center = raw_center
            if unit.distance_to(center) <= TIMEWARP_CAST_RANGE + 1.2:
                best_count = len(cluster)
                best_pt = center
    return best_pt if best_count >= 2 else None


class MothershipSkill(UnitSkill):
    name = "mothership"
    unit_types = (UnitID.MOTHERSHIP,)

    def __init__(self) -> None:
        self._recent_tws: list[tuple[Point2, float]] = []
        self._dmg_tracker = DamageTracker()
        self._vel_tracker = VelocityTracker()

    def execute(self, ctx: SkillContext) -> None:
        units = list(ctx.units)
        if not units:
            return
        bot = ctx.bot
        now = float(getattr(bot, "time", 0.0))
        self._dmg_tracker.update(units, now, min_delta=2.0)
        danger_zones = collect_danger_effects(bot)

        enemies = [e for e in ctx.enemies if can_shoot_target(units[0], e)]
        if not enemies:
            for u in units:
                dodge_pt = dodge_effect_point(bot, u, danger_zones, ctx.retreat_point)
                if dodge_pt is not None:
                    u.move(dodge_pt)
                elif u.distance_to(ctx.target) > 5.0:
                    u.attack(ctx.target)
            return

        vel = self._vel_tracker.update(enemies, now)
        self._recent_tws = [(pt, ts) for pt, ts in self._recent_tws if now - ts <= 10.5]
        active_tws = [pt for pt, _ in self._recent_tws]

        game_step = float(getattr(getattr(bot, "client", None), "game_step", 4))
        ready_cd = game_step + 1.5
        ledger = get_tick_damage_ledger(bot)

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

        # Keep Cloaking Field (radius 5.0) covering our combat fleet:
        # behind ground units (-2.4) to avoid ground AA, tighter (-1.2) over flying SkyToss fleets.
        has_ground_allies = any(not a.is_flying for a in combat_allies)
        cloak_offset = -2.4 if has_ground_allies else -1.2
        retreat_shield = 0.72 if has_ground_allies else 0.28
        cloak_anchor = (
            army_center.towards(enemy_center, cloak_offset)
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

            dodge_pt = dodge_effect_point(bot, u, danger_zones, ctx.retreat_point)
            if dodge_pt is not None:
                u.move(dodge_pt)
                continue

            energy = float(getattr(u, "energy", 0.0))

            # 0. Cast Time Warp on the densest enemy combat cluster (-50% move & attack speed)
            if energy >= 100.0:
                tw_pt = _pick_timewarp_point(bot, u, enemies, active_tws, self._vel_tracker, vel)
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
            w_cd = float(getattr(u, "weapon_cooldown", 0.0))

            # 1. Preserve Mothership (and its Cloaking Field) under heavy AA pressure:
            #    keep firing when weapon is ready and shields >= retreat_shield, kite back on
            #    cooldown or when shields drop below threshold.
            if aa_threats and (u.shield_percentage < retreat_shield or w_cd > ready_cd):
                if (
                    cloak_anchor is not None
                    and cloak_anchor.distance_to(enemy_center) > u.distance_to(enemy_center) + 0.4
                    and u.shield_percentage >= 0.35
                ):
                    u.move(cloak_anchor)
                else:
                    u.move(
                        safe_retreat_point(
                            bot,
                            u,
                            aa_threats,
                            distance=4.5,
                            fallback=ctx.retreat_point,
                            shelter_bias=cloak_anchor,
                        )
                    )
                continue

            # 2. Focus-fire enemy detectors first (Raven, Overseer, Observer), then AA threats
            #    in range — stepping slightly for detectors when air-only or not under AA fire.
            detector_extra = 2.0 if (u.shield_percentage >= 0.50 and (not has_ground_allies or not aa_threats)) else 0.5
            in_range_or_detector = [
                e
                for e in enemies
                if u.distance_to(e) <= effective_range(u, e) + (detector_extra if e.type_id in DETECTOR_TYPES else 0.5)
            ]
            if in_range_or_detector:
                target = pick_best_target(
                    u,
                    in_range_or_detector,
                    priority_bonus=MOTHERSHIP_PRIORITY,
                    max_extra_range=2.2,
                    assigned_damage=ledger,
                    shot_dmg_fn=estimate_unit_damage,
                    threat_weight=1.2,
                )
                if target is not None:
                    dist = u.distance_to(target)
                    rng = effective_range(u, target)
                    if w_cd <= ready_cd and dist <= rng + 0.35:
                        record_assigned_damage(ledger, target.tag, estimate_unit_damage(u, target))
                    u.attack(target)
                    continue

            if cloak_anchor is not None:
                if u.distance_to(cloak_anchor) > 1.2:
                    u.move(cloak_anchor)
                continue

            nearby = [e for e in enemies if u.distance_to(e) <= 14.0]
            target = (
                pick_best_target(
                    u,
                    nearby,
                    priority_bonus=MOTHERSHIP_PRIORITY,
                    max_extra_range=5.0,
                    assigned_damage=ledger,
                    shot_dmg_fn=estimate_unit_damage,
                )
                if nearby
                else None
            )
            if target is not None:
                dist = u.distance_to(target)
                rng = effective_range(u, target)
                if w_cd <= ready_cd and dist <= rng + 0.35:
                    record_assigned_damage(ledger, target.tag, estimate_unit_damage(u, target))
                u.attack(target)
            else:
                u.attack(ctx.target)
