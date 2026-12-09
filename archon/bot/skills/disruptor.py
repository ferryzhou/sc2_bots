"""Isolated Disruptor micro skill (controls both Disruptors and Purification Nova orbs).

Core behaviors:
- Staggered Purification Nova firing (1.4s squad stagger) so multiple Disruptors don't waste
  Novas on the same clump and instead punish splits sequentially.
- Friendly-fire-safe Purification Nova orb steering (DISRUPTORPHASED): steers into the densest
  non-flying enemy cluster while avoiding detonating within 1.9 tiles of friendly ground units.
- Safe cooldown kiting: immediately pulls Disruptors behind the friendly frontline while Nova is
  recharging (21.4s CD) and dodges active AoE danger zones.
"""

import math

from sc2.ids.ability_id import AbilityId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.position import Point2
from sc2.unit import Unit

from bot.skills.base import (
    UnitSkill,
    VelocityTracker,
    collect_danger_effects,
    dodge_effect_point,
    effective_range,
    is_pathable_or_flyable,
    safe_retreat_point,
    step_away_point,
)
from bot.types import SkillContext

NOVA_CAST_RANGE = 9.5
NOVA_SIEGE_CAST_RANGE = 12.5
NOVA_COOLDOWN_S = 21.4
NOVA_STAGGER_S = 0.70
NOVA_FRIENDLY_SAFE_DIST = 1.95
NOVA_SPLASH_RADIUS = 1.65

IMMOBILE_SIEGE_TYPES = {UnitID.LURKERMPBURROWED, UnitID.SIEGETANKSIEGED}

NOVA_TARGET_WEIGHT: dict[UnitID, float] = {
    UnitID.MARAUDER: 2.2,
    UnitID.MARINE: 1.4,
    UnitID.SIEGETANKSIEGED: 3.4,
    UnitID.SIEGETANK: 2.2,
    UnitID.GHOST: 2.4,
    UnitID.ROACH: 2.0,
    UnitID.RAVAGER: 2.4,
    UnitID.HYDRALISK: 2.2,
    UnitID.LURKERMPBURROWED: 3.6,
    UnitID.LURKERMP: 2.6,
    UnitID.BANELING: 1.6,
    UnitID.ZERGLING: 0.7,
    UnitID.STALKER: 2.0,
    UnitID.IMMORTAL: 2.6,
    UnitID.COLOSSUS: 2.8,
    UnitID.ARCHON: 2.4,
    UnitID.HIGHTEMPLAR: 2.4,
    UnitID.ZEALOT: 1.5,
}

_EDGE_ANGLES_RAD: tuple[float, ...] = tuple(
    math.radians(deg) for deg in (0, 45, -45, 90, -90, 135, -135, 180)
)


def _lead_enemy_pos(
    bot,
    enemy: Unit,
    vel: dict[int, tuple[float, float]] | None,
    lead_s: float = 0.35,
    origin: Unit | None = None,
) -> Point2:
    if not vel or enemy.type_id in IMMOBILE_SIEGE_TYPES:
        return enemy.position
    vx, vy = vel.get(enemy.tag, (0.0, 0.0))
    if vx == 0.0 and vy == 0.0:
        return enemy.position
    eff_lead = lead_s
    if origin is not None:
        eff_lead = min(lead_s, max(0.06, 0.045 * origin.distance_to(enemy)))
    cand = Point2((enemy.position.x + vx * eff_lead, enemy.position.y + vy * eff_lead))
    return cand if is_pathable_or_flyable(bot, enemy, cand) else enemy.position


def _pick_nova_cluster(
    bot,
    origin: Unit,
    ground_enemies: list[Unit],
    friendly_ground: list[Unit],
    max_dist: float = NOVA_CAST_RANGE,
    min_value: float = 1.8,
    claimed_pts: list[Point2] | None = None,
    dist_weight: float = 0.8,
    vel: dict[int, tuple[float, float]] | None = None,
) -> Point2 | None:
    """Find the highest-value friendly-fire-safe ground cluster for Purification Nova."""
    candidates = [
        e
        for e in ground_enemies
        if not e.is_structure
        and origin.distance_to(e) <= (max(max_dist, NOVA_SIEGE_CAST_RANGE) if e.type_id in IMMOBILE_SIEGE_TYPES else max_dist)
    ]
    if not candidates:
        return None

    claimed = claimed_pts or []
    best_pt: Point2 | None = None
    best_score = -1e9
    pos_map = {e.tag: _lead_enemy_pos(bot, e, vel, lead_s=0.15, origin=origin) for e in candidates}

    for anchor in candidates:
        apos = pos_map[anchor.tag]
        cluster = [
            o
            for o in candidates
            if pos_map[o.tag].distance_to(apos) <= NOVA_SPLASH_RADIUS + 0.25
        ]
        if not cluster:
            continue
        wx = 0.0
        wy = 0.0
        w_sum = 0.0
        for o in cluster:
            p = pos_map[o.tag]
            w = NOVA_TARGET_WEIGHT.get(o.type_id, 1.2)
            wx += p.x * w
            wy += p.y * w
            w_sum += w
        if w_sum < min_value:
            continue
        center = Point2((wx / w_sum, wy / w_sum))
        if not is_pathable_or_flyable(bot, origin, center):
            continue
        # Never detonate a Purification Nova on top of our own ground units
        if any(a.distance_to(center) < NOVA_FRIENDLY_SAFE_DIST for a in friendly_ground):
            continue
        overlap_pen = -25.0 if any(center.distance_to(c) < 2.2 for c in claimed) else 0.0
        score = w_sum * 10.0 + overlap_pen - dist_weight * origin.distance_to(center)
        if score > best_score:
            best_score = score
            best_pt = center
    return best_pt


def _evacuate_orb_point(
    bot,
    orb: Unit,
    friendly_ground: list[Unit],
    fallback: Point2,
) -> Point2:
    """Find a pathable/flyable destination at least NOVA_FRIENDLY_SAFE_DIST from every ground ally."""
    if not friendly_ground:
        return step_away_point(orb, friendly_ground, distance=3.5, fallback=fallback)

    cand = safe_retreat_point(bot, orb, friendly_ground, distance=3.5, fallback=fallback)
    if is_pathable_or_flyable(bot, orb, cand) and all(
        a.distance_to(cand) >= NOVA_FRIENDLY_SAFE_DIST for a in friendly_ground
    ):
        return cand

    best_safe: Point2 | None = None
    best_safe_clear = -1.0
    best_any: Point2 | None = None
    best_any_clear = -1.0
    for dist_try in (2.5, 4.0, 5.5):
        for deg in range(0, 360, 30):
            ang = math.radians(deg)
            pt = Point2((orb.position.x + dist_try * math.cos(ang), orb.position.y + dist_try * math.sin(ang)))
            if not is_pathable_or_flyable(bot, orb, pt):
                continue
            min_clear = min(pt.distance_to(a.position) for a in friendly_ground)
            if min_clear > best_any_clear:
                best_any_clear = min_clear
                best_any = pt
            if min_clear >= NOVA_FRIENDLY_SAFE_DIST and min_clear > best_safe_clear:
                best_safe_clear = min_clear
                best_safe = pt

    if best_safe is not None:
        return best_safe
    if best_any is not None:
        return best_any
    return cand


def _pick_safe_edge_splash(
    bot,
    origin: Unit,
    ground_enemies: list[Unit],
    friendly_ground: list[Unit],
    max_dist: float,
    claimed_pts: list[Point2] | None = None,
    vel: dict[int, tuple[float, float]] | None = None,
) -> Point2 | None:
    """Evaluate edge-offset, angular-offset, and velocity-lead splash points verified safe for ALL allies."""
    claimed = claimed_pts or []
    best_cand: Point2 | None = None
    best_score = -1e9

    for e in ground_enemies:
        if e.is_structure:
            continue
        enemy_max = (
            max_dist
            if (max_dist > NOVA_SIEGE_CAST_RANGE or e.type_id in IMMOBILE_SIEGE_TYPES)
            else min(max_dist, NOVA_CAST_RANGE)
        )
        if origin.distance_to(e) > enemy_max + 1.0:
            continue
        lead_pos = _lead_enemy_pos(bot, e, vel, lead_s=0.35, origin=origin)
        cands: list[Point2] = []

        if friendly_ground:
            nearest_ally = min(friendly_ground, key=lambda a: a.distance_to(e))
            cands.append(e.position.towards(nearest_ally.position, -2.05))
            cands.append(e.position.towards(nearest_ally.position, -1.35))
            if lead_pos != e.position:
                cands.append(lead_pos.towards(nearest_ally.position, -2.05))
                cands.append(lead_pos.towards(nearest_ally.position, -1.35))
            dx = e.position.x - nearest_ally.position.x
            dy = e.position.y - nearest_ally.position.y
            base_ang = math.atan2(dy, dx) if (abs(dx) + abs(dy)) > 1e-4 else 0.0
            for base_pt in (e.position, lead_pos) if lead_pos != e.position else (e.position,):
                for r in (0.9, 1.35):
                    for off in _EDGE_ANGLES_RAD:
                        ang = base_ang + off
                        cands.append(Point2((base_pt.x + r * math.cos(ang), base_pt.y + r * math.sin(ang))))
        else:
            cands.extend([lead_pos, e.position])

        for cand in cands:
            if origin.distance_to(cand) > enemy_max:
                continue
            if not is_pathable_or_flyable(bot, origin, cand):
                continue
            # Strictly verify multi-ally safety before accepting any candidate
            if any(a.distance_to(cand) < NOVA_FRIENDLY_SAFE_DIST for a in friendly_ground):
                continue
            if cand.distance_to(e.position) > NOVA_SPLASH_RADIUS and cand.distance_to(lead_pos) > NOVA_SPLASH_RADIUS:
                continue

            hit_val = sum(
                NOVA_TARGET_WEIGHT.get(o.type_id, 1.2)
                for o in ground_enemies
                if not o.is_structure and o.position.distance_to(cand) <= NOVA_SPLASH_RADIUS
            )
            if hit_val <= 0.0:
                continue
            overlap_pen = -25.0 if any(cand.distance_to(c) < 2.2 for c in claimed) else 0.0
            score = hit_val * 10.0 + overlap_pen - 1.5 * origin.distance_to(cand)
            if score > best_score:
                best_score = score
                best_cand = cand

    return best_cand


class DisruptorSkill(UnitSkill):
    name = "disruptor"
    unit_types = (UnitID.DISRUPTOR, UnitID.DISRUPTORPHASED)

    def __init__(self) -> None:
        self._nova_ready_at: dict[int, float] = {}
        self._casting_until: dict[int, float] = {}
        self._last_nova_at: float = -10.0
        self._vel_tracker = VelocityTracker()

    def execute(self, ctx: SkillContext) -> None:
        units = list(ctx.units)
        if not units:
            return

        disruptors = [u for u in units if u.type_id == UnitID.DISRUPTOR]
        novas = [u for u in units if u.type_id == UnitID.DISRUPTORPHASED]

        ground_enemies = [
            e
            for e in ctx.enemies
            if not e.is_flying
            and e.type_id != UnitID.DISRUPTORPHASED
            and not (e.is_cloaked and not e.is_revealed)
        ]
        friendly_ground = [
            a
            for a in ctx.allies
            if not a.is_flying and a.type_id != UnitID.DISRUPTORPHASED
        ]

        bot = ctx.bot
        now = float(getattr(bot, "time", 0.0))
        vel = self._vel_tracker.update(ground_enemies, now)

        # 1. Steer active Purification Nova orbs into distinct friendly-fire-safe ground clusters
        orb_claimed: list[Point2] = []
        for orb in novas:
            if not ground_enemies:
                if friendly_ground and any(
                    a.distance_to(orb.position) < NOVA_FRIENDLY_SAFE_DIST + 0.8
                    for a in friendly_ground
                ):
                    orb.move(_evacuate_orb_point(bot, orb, friendly_ground, ctx.target))
                continue
            target_pt = _pick_nova_cluster(
                bot,
                orb,
                ground_enemies,
                friendly_ground,
                max_dist=13.5,
                min_value=0.7,
                claimed_pts=orb_claimed,
                dist_weight=4.5,
                vel=vel,
            )
            if target_pt is not None:
                orb.move(target_pt)
                orb_claimed.append(target_pt)
            else:
                edge_pt = _pick_safe_edge_splash(
                    bot,
                    orb,
                    ground_enemies,
                    friendly_ground,
                    max_dist=13.5,
                    claimed_pts=orb_claimed,
                    vel=vel,
                )
                if edge_pt is not None and all(
                    a.distance_to(edge_pt) >= NOVA_FRIENDLY_SAFE_DIST for a in friendly_ground
                ):
                    orb.move(edge_pt)
                    orb_claimed.append(edge_pt)
                else:
                    orb.move(_evacuate_orb_point(bot, orb, friendly_ground, ctx.target))

        if not disruptors:
            return

        danger_zones = collect_danger_effects(bot, ctx.enemies, include_novas=True)
        if not ground_enemies:
            for u in disruptors:
                if now < self._casting_until.get(u.tag, 0.0):
                    continue
                if danger_zones:
                    dodge_pt = dodge_effect_point(bot, u, danger_zones, ctx.retreat_point)
                    if dodge_pt is not None:
                        u.move(dodge_pt)
                        continue
                if u.distance_to(ctx.target) > 6.0:
                    u.move(ctx.target)
            return
        frontline = [
            a
            for a in ctx.allies
            if not a.is_flying
            and a.type_id not in (UnitID.DISRUPTOR, UnitID.DISRUPTORPHASED, UnitID.PROBE, UnitID.OBSERVER)
        ]
        ecx = sum(e.position.x for e in ground_enemies) / len(ground_enemies)
        ecy = sum(e.position.y for e in ground_enemies) / len(ground_enemies)
        enemy_center = Point2((ecx, ecy))

        shelter_pt = ctx.retreat_point
        if frontline:
            fcx = sum(a.position.x for a in frontline) / len(frontline)
            fcy = sum(a.position.y for a in frontline) / len(frontline)
            shelter_pt = Point2((fcx, fcy)).towards(enemy_center, -5.0)

        min_cluster_val = 1.0 if len(ground_enemies) <= 3 else 1.8

        for u in disruptors:
            # While channeling Purification Nova (~2.1s), Disruptor is immobilized
            if now < self._casting_until.get(u.tag, 0.0):
                continue

            # 0. Dodge active AoE danger zones (Corrosive Bile / Psi Storm / Nuke / Nova)
            if danger_zones:
                dodge_pt = dodge_effect_point(bot, u, danger_zones, shelter_pt)
                if dodge_pt is not None:
                    u.move(dodge_pt)
                    continue

            nova_ready = now >= self._nova_ready_at.get(u.tag, 0.0)
            stagger_ok = (now - self._last_nova_at) >= NOVA_STAGGER_S

            # 2. Fire staggered Purification Nova from extended 10.6/12.5 orb-travel range
            if nova_ready and stagger_ok:
                nova_pt = _pick_nova_cluster(
                    bot,
                    u,
                    ground_enemies,
                    friendly_ground,
                    max_dist=NOVA_CAST_RANGE,
                    min_value=min_cluster_val,
                    claimed_pts=orb_claimed,
                    vel=vel,
                )
                if nova_pt is None:
                    nova_pt = _pick_safe_edge_splash(
                        bot,
                        u,
                        ground_enemies,
                        friendly_ground,
                        max_dist=NOVA_SIEGE_CAST_RANGE,
                        claimed_pts=orb_claimed,
                        vel=vel,
                    )
                if nova_pt is not None:
                    u(AbilityId.EFFECT_PURIFICATIONNOVA, nova_pt)
                    self._nova_ready_at[u.tag] = now + NOVA_COOLDOWN_S
                    self._casting_until[u.tag] = now + 2.2
                    self._last_nova_at = now
                    orb_claimed.append(nova_pt)
                    continue

            # 3. Retreat behind frontline on cooldown or when threatened; when Nova is ready,
            #    stay within 13.5 of enemies so siege engagements finish cleanly without timeouts.
            threats = [
                e
                for e in ctx.enemies
                if e.can_attack and u.distance_to(e) <= effective_range(e, u) + 1.8
            ]
            siege_threats = [e for e in threats if e.type_id in IMMOBILE_SIEGE_TYPES]
            if not nova_ready or (
                threats
                and (
                    getattr(u, "health_percentage", 1.0) < 0.65
                    or (
                        siege_threats
                        and (not stagger_ok or getattr(u, "shield_percentage", 1.0) < 0.35)
                    )
                )
            ):
                if threats:
                    u.move(safe_retreat_point(bot, u, threats, distance=5.5, fallback=shelter_pt))
                elif u.distance_to(shelter_pt) > 2.5:
                    u.move(shelter_pt)
            else:
                closest_g = min(ground_enemies, key=lambda e: u.distance_to(e))
                approach_rng = (
                    NOVA_SIEGE_CAST_RANGE - 0.5
                    if closest_g.type_id in IMMOBILE_SIEGE_TYPES
                    else NOVA_CAST_RANGE - 0.5
                )
                if u.distance_to(closest_g) > 13.5 or u.distance_to(closest_g) > approach_rng:
                    u.move(closest_g.position)
                elif threats:
                    u.move(safe_retreat_point(bot, u, threats, distance=4.5, fallback=shelter_pt))
                elif u.distance_to(shelter_pt) > 3.5 and shelter_pt.distance_to(closest_g.position) <= 13.2:
                    u.move(shelter_pt)
