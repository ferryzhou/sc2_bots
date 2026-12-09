"""Isolated Warp Prism micro skill (6-range pickup & Immortal/Archon/Colossus juggle).

Core behaviors:
- 6-range rescue pickup (LOAD_WARPPRISM) of wounded or cooldown-focused high-value ground units
  (Immortals, Colossi, Archons, High Templar, Disruptors, Stalkers) to reset enemy focus-fire.
- Smooth juggle cycle: glide away from threats for ~0.65s while weapon cooldown ticks down inside
  the Prism, then unload (UNLOADALLAT_WARPPRISM) onto safe ground for an immediate fresh volley.
- Emergency unload if the Prism itself is critically threatened by AA + automatic un-phasing
  (MORPH_WARPPRISMTRANSPORTMODE) when a Phasing Prism is under threat.
"""

import math

from sc2.ids.ability_id import AbilityId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.position import Point2
from sc2.unit import Unit

from bot.skills.base import (
    UnitSkill,
    collect_danger_effects,
    dodge_effect_point,
    effective_range,
    is_pathable_or_flyable,
    safe_retreat_point,
    step_away_point,
)
from bot.types import SkillContext

PICKUP_PRIORITY: dict[UnitID, float] = {
    UnitID.IMMORTAL: 50.0,
    UnitID.COLOSSUS: 48.0,
    UnitID.ARCHON: 46.0,
    UnitID.DISRUPTOR: 44.0,
    UnitID.HIGHTEMPLAR: 42.0,
    UnitID.STALKER: 26.0,
    UnitID.ADEPT: 22.0,
    UnitID.ZEALOT: 18.0,
}

CARGO_SIZE: dict[UnitID, int] = {
    UnitID.COLOSSUS: 8,
    UnitID.IMMORTAL: 4,
    UnitID.ARCHON: 4,
    UnitID.DISRUPTOR: 4,
    UnitID.STALKER: 2,
    UnitID.ADEPT: 2,
    UnitID.ZEALOT: 2,
    UnitID.HIGHTEMPLAR: 2,
    UnitID.DARKTEMPLAR: 2,
    UnitID.SENTRY: 2,
}

JUGGLE_VIP_TYPES = {UnitID.IMMORTAL, UnitID.COLOSSUS, UnitID.ARCHON, UnitID.DISRUPTOR}
PICKUP_SEARCH_RANGE = 8.5
JUGGLE_HOLD_S = 0.65

_DROP_ANGLES_RAD: tuple[float, ...] = tuple(
    math.radians(deg) for deg in (0, 30, -30, 60, -60, 90, -90, 120, -120)
)


def _pick_pickup_candidate(
    prism: Unit,
    ground_allies: list[Unit],
    enemies: list[Unit],
    cargo_left: int,
    claimed_pickups: set[int],
    *,
    has_aa: bool = False,
) -> Unit | None:
    best_ally: Unit | None = None
    best_score = -1e9
    juggle_shield_thresh = 0.55
    vip_needs_pickup = any(
        a.type_id in JUGGLE_VIP_TYPES
        and prism.distance_to(a) <= PICKUP_SEARCH_RANGE
        and (a.shield_percentage < 0.55 or a.health_percentage < 0.68)
        for a in ground_allies
        if a.tag not in claimed_pickups
    )
    for a in ground_allies:
        if a.tag in claimed_pickups:
            continue
        if (
            vip_needs_pickup
            and a.type_id in (UnitID.ZEALOT, UnitID.ADEPT)
            and a.health_percentage >= 0.45
        ):
            continue
        size = CARGO_SIZE.get(a.type_id, 2)
        if size > cargo_left:
            continue
        dist = prism.distance_to(a)
        if dist > PICKUP_SEARCH_RANGE:
            continue
        threatened = any(
            e.can_attack_ground and a.distance_to(e) <= effective_range(e, a) + 1.6
            for e in enemies
        )
        if not threatened:
            continue

        shield_rescue_thresh = 0.35 if a.type_id == UnitID.ARCHON else 0.20
        wounded_rescue = a.shield_percentage < shield_rescue_thresh or a.health_percentage < 0.68
        juggle_ready = (
            a.type_id in JUGGLE_VIP_TYPES
            and a.weapon_cooldown > 5.0
            and a.shield_percentage < juggle_shield_thresh
        )
        if not (wounded_rescue or juggle_ready):
            continue

        prio = PICKUP_PRIORITY.get(a.type_id, 15.0) + (20.0 if a.type_id in JUGGLE_VIP_TYPES else 0.0)
        urgency = 45.0 * (1.0 - a.health_percentage) + 30.0 * (1.0 - a.shield_percentage)
        score = prio + urgency - 2.0 * dist
        if score > best_score:
            best_score = score
            best_ally = a
    return best_ally


def _safe_unload_point(
    bot,
    prism: Unit,
    enemies: list[Unit],
    ground_danger_zones: list[tuple[Point2, float]],
    fallback: Point2,
) -> Point2:
    """Pick a pathable ground unload point outside AoE dangers and at safe standoff from melee/Roach threats."""
    ground_threats = [
        e for e in enemies if not e.is_flying and e.can_attack_ground and prism.distance_to(e) <= 12.0
    ]
    melee_or_roach = [
        e for e in ground_threats if float(getattr(e, "ground_range", 0.0)) <= 4.5
    ]

    pos_pathable = is_pathable_or_flyable(bot, False, prism.position)
    in_danger = bool(
        ground_danger_zones
        and any(prism.position.distance_to(pos) <= r + 1.0 for pos, r in ground_danger_zones)
    )
    near_melee = any(prism.distance_to(e.position) < 4.5 for e in melee_or_roach)
    if pos_pathable and not in_danger and not near_melee:
        return prism.position

    if not ground_threats and not ground_danger_zones:
        return prism.position if pos_pathable else fallback

    ref_threats = melee_or_roach or ground_threats
    cands: list[Point2] = [prism.position]
    if ref_threats:
        cx = sum(t.position.x for t in ref_threats) / len(ref_threats)
        cy = sum(t.position.y for t in ref_threats) / len(ref_threats)
        dx = prism.position.x - cx
        dy = prism.position.y - cy
        base_ang = math.atan2(dy, dx) if (abs(dx) + abs(dy)) > 1e-4 else 0.0
        dists = (2.5,) if not ground_danger_zones else (2.5, 3.5)
        for dist_try in dists:
            for off in _DROP_ANGLES_RAD:
                ang = base_ang + off
                cands.append(
                    Point2((prism.position.x + dist_try * math.cos(ang), prism.position.y + dist_try * math.sin(ang)))
                )
    elif ground_danger_zones:
        dodge_pt = dodge_effect_point(bot, prism, ground_danger_zones, fallback)
        if dodge_pt is not None:
            cands.append(dodge_pt)

    best_pt: Point2 | None = None
    best_score = -1e9
    for cand in cands:
        if not is_pathable_or_flyable(bot, False, cand):
            continue
        if ground_danger_zones and any(cand.distance_to(pos) <= r + 1.0 for pos, r in ground_danger_zones):
            continue
        min_melee = min((cand.distance_to(e.position) for e in melee_or_roach), default=8.0)
        min_ground = min((cand.distance_to(e.position) for e in ground_threats), default=10.0)
        standoff_bonus = 25.0 if min_melee >= 5.5 else 4.0 * min_melee
        score = standoff_bonus + 1.5 * min(min_ground, 10.0) - 0.6 * prism.distance_to(cand)
        if score > best_score:
            best_score = score
            best_pt = cand

    if best_pt is not None:
        return best_pt
    return prism.position if is_pathable_or_flyable(bot, False, prism.position) else fallback


def _safe_aa_retreat(
    bot,
    unit: Unit,
    threats: list[Unit],
    distance: float,
    fallback: Point2,
) -> Point2:
    """Retreat straight away from AA threats when flyable, else steer via safe_retreat_point."""
    cand = step_away_point(unit, threats, distance=distance, fallback=fallback)
    if is_pathable_or_flyable(bot, unit, cand):
        return cand
    return safe_retreat_point(bot, unit, threats, distance=distance, fallback=fallback)


class WarpPrismSkill(UnitSkill):
    name = "warp_prism"
    unit_types = (UnitID.WARPPRISM, UnitID.WARPPRISMPHASING)

    def __init__(self) -> None:
        self._picked_at: dict[int, float] = {}
        self._drop_cd: dict[int, float] = {}

    def execute(self, ctx: SkillContext) -> None:
        units = list(ctx.units)
        if not units:
            return

        bot = ctx.bot
        now = float(getattr(bot, "time", 0.0))
        enemies = [e for e in ctx.enemies if not (getattr(e, "is_cloaked", False) and not getattr(e, "is_revealed", True))]
        ground_allies = [
            a
            for a in ctx.allies
            if not a.is_flying
            and a.type_id not in (UnitID.PROBE, UnitID.OBSERVER, UnitID.DISRUPTORPHASED)
        ]

        air_danger_zones = collect_danger_effects(bot)
        if not enemies:
            for u in units:
                if u.type_id == UnitID.WARPPRISMPHASING:
                    continue
                if air_danger_zones:
                    dodge_pt = dodge_effect_point(bot, u, air_danger_zones, ctx.retreat_point)
                    if dodge_pt is not None:
                        u.move(dodge_pt)
                        continue
                if getattr(u, "cargo_used", 0) > 0:
                    drop_pt = (
                        u.position
                        if is_pathable_or_flyable(bot, False, u.position)
                        else ctx.retreat_point
                    )
                    u(AbilityId.UNLOADALLAT_WARPPRISM, drop_pt)
                elif ground_allies:
                    anchor = max(ground_allies, key=lambda a: PICKUP_PRIORITY.get(a.type_id, 10.0))
                    if u.distance_to(anchor) > 4.0:
                        u.move(anchor.position)
                elif u.distance_to(ctx.target) > 5.0:
                    u.move(ctx.target)
            return

        ground_danger_zones = collect_danger_effects(bot, ctx.enemies, include_novas=True)
        has_any_aa = any(e.can_attack_air for e in enemies)
        ecx = sum(e.position.x for e in enemies) / len(enemies)
        ecy = sum(e.position.y for e in enemies) / len(enemies)
        enemy_center = Point2((ecx, ecy))
        claimed_pickups: set[int] = set()

        for u in units:
            aa_threats = [
                e
                for e in enemies
                if e.can_attack_air and u.distance_to(e) <= effective_range(e, u) + 2.4
            ]

            # 0. Un-phase a Phasing Prism if threatened by AA or needed for combat rescue
            if u.type_id == UnitID.WARPPRISMPHASING:
                if aa_threats or ground_allies:
                    u(AbilityId.MORPH_WARPPRISMTRANSPORTMODE)
                continue

            # 0b. Dodge incoming Biles/Storms/Nukes
            if air_danger_zones:
                dodge_pt = dodge_effect_point(bot, u, air_danger_zones, ctx.retreat_point)
                if dodge_pt is not None:
                    u.move(dodge_pt)
                    continue

            cargo_used = int(getattr(u, "cargo_used", 0))
            cargo_max = int(getattr(u, "cargo_max", 8))
            cargo_left = max(0, cargo_max - cargo_used)

            # 1. Manage carried cargo: glide back briefly so enemy focus resets, then drop cleanly
            if cargo_used > 0:
                held_for = now - self._picked_at.get(u.tag, now)
                prism_critical = u.shield_percentage < 0.15 and u.health_percentage < 0.65 and bool(aa_threats)
                ground_threats = [
                    e for e in enemies if not e.is_flying and u.distance_to(e) <= effective_range(e, u) + 1.8
                ]

                if (
                    not prism_critical
                    and not has_any_aa
                    and held_for < JUGGLE_HOLD_S
                    and cargo_left >= 2
                    and now >= self._drop_cd.get(u.tag, 0.0)
                ):
                    critical_second = [
                        a for a in ground_allies
                        if u.distance_to(a) <= 5.5
                        and (a.health_percentage < 0.60 or a.shield_percentage < 0.15)
                    ]
                    if critical_second:
                        second_ally = _pick_pickup_candidate(
                            u, critical_second, enemies, cargo_left, claimed_pickups, has_aa=False
                        )
                        if second_ally is not None:
                            u(AbilityId.LOAD_WARPPRISM, second_ally)
                            claimed_pickups.add(second_ally.tag)
                            continue

                if prism_critical or held_for >= JUGGLE_HOLD_S or (not ground_threats and not aa_threats):
                    drop_pt = u.position
                    if ground_danger_zones and any(
                        u.position.distance_to(pos) <= r + 1.0 for pos, r in ground_danger_zones
                    ):
                        drop_pt = _safe_unload_point(
                            bot, u, enemies, ground_danger_zones, ctx.retreat_point
                        )
                    if not is_pathable_or_flyable(bot, False, drop_pt):
                        drop_pt = _safe_unload_point(
                            bot, u, enemies, ground_danger_zones, ctx.retreat_point
                        )
                        if not is_pathable_or_flyable(bot, False, drop_pt):
                            drop_pt = ctx.retreat_point
                    u(AbilityId.UNLOADALLAT_WARPPRISM, drop_pt)
                    self._drop_cd[u.tag] = now + 0.50
                else:
                    if aa_threats:
                        u.move(_safe_aa_retreat(bot, u, aa_threats, distance=3.5, fallback=ctx.retreat_point))
                    else:
                        retreat_src = ground_threats or enemies
                        u.move(safe_retreat_point(bot, u, retreat_src, distance=3.5, fallback=ctx.retreat_point))
                continue

            # 2. If Prism itself is critically wounded by AA, pull back safely
            if u.shield_percentage < 0.15 and u.health_percentage < 0.65 and aa_threats:
                u.move(_safe_aa_retreat(bot, u, aa_threats, distance=6.0, fallback=ctx.retreat_point))
                continue

            # 3. 6-range rescue pickup / Immortal-Archon-Colossus juggle
            if cargo_left >= 2 and now >= self._drop_cd.get(u.tag, 0.0):
                best_ally = _pick_pickup_candidate(
                    u, ground_allies, enemies, cargo_left, claimed_pickups, has_aa=bool(aa_threats)
                )
                if best_ally is not None:
                    u(AbilityId.LOAD_WARPPRISM, best_ally)
                    self._picked_at[u.tag] = now
                    claimed_pickups.add(best_ally.tag)
                    continue

            # 4. Shadow our highest-value ground VIP safely behind them (inside 6-range pickup!)
            if aa_threats and u.shield_percentage < 0.50:
                u.move(_safe_aa_retreat(bot, u, aa_threats, distance=4.5, fallback=ctx.retreat_point))
            elif ground_allies:
                vip = max(
                    ground_allies,
                    key=lambda a: (
                        PICKUP_PRIORITY.get(a.type_id, 10.0)
                        + (25.0 if a.type_id in JUGGLE_VIP_TYPES else 0.0)
                        - 0.5 * u.distance_to(a)
                    ),
                )
                shadow_pt = vip.position.towards(enemy_center, -3.5)
                if u.distance_to(shadow_pt) > 1.8:
                    u.move(shadow_pt)
            elif u.distance_to(ctx.target) > 6.0:
                u.move(ctx.target)
