"""Isolated Disruptor micro skill (controls both Disruptors and Purification Nova orbs).

Core behaviors:
- Staggered Purification Nova firing (1.4s squad stagger) so multiple Disruptors don't waste
  Novas on the same clump and instead punish splits sequentially.
- Friendly-fire-safe Purification Nova orb steering (DISRUPTORPHASED): steers into the densest
  non-flying enemy cluster while avoiding detonating within 1.9 tiles of friendly ground units.
- Safe cooldown kiting: immediately pulls Disruptors behind the friendly frontline while Nova is
  recharging (21.4s CD) and dodges active AoE danger zones.
"""

from sc2.ids.ability_id import AbilityId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.position import Point2
from sc2.unit import Unit

from bot.skills.base import (
    UnitSkill,
    collect_danger_effects,
    dodge_effect_point,
    effective_range,
    step_away_point,
)
from bot.types import SkillContext

NOVA_CAST_RANGE = 9.5
NOVA_SIEGE_CAST_RANGE = 11.5
NOVA_COOLDOWN_S = 21.4
NOVA_STAGGER_S = 0.7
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


def _pick_nova_cluster(
    origin: Unit,
    ground_enemies: list[Unit],
    friendly_ground: list[Unit],
    max_dist: float = NOVA_CAST_RANGE,
    min_value: float = 1.8,
    claimed_pts: list[Point2] | None = None,
    dist_weight: float = 0.8,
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
    for anchor in candidates:
        cluster = [
            o
            for o in candidates
            if o.position.distance_to(anchor.position) <= NOVA_SPLASH_RADIUS + 0.25
        ]
        if not cluster:
            continue
        wx = 0.0
        wy = 0.0
        w_sum = 0.0
        for o in cluster:
            w = NOVA_TARGET_WEIGHT.get(o.type_id, 1.2)
            wx += o.position.x * w
            wy += o.position.y * w
            w_sum += w
        if w_sum < min_value:
            continue
        center = Point2((wx / w_sum, wy / w_sum))
        # Never detonate a Purification Nova on top of our own ground units
        if any(a.distance_to(center) < NOVA_FRIENDLY_SAFE_DIST for a in friendly_ground):
            continue
        overlap_pen = -25.0 if any(center.distance_to(c) < 2.2 for c in claimed) else 0.0
        score = w_sum * 10.0 + overlap_pen - dist_weight * origin.distance_to(center)
        if score > best_score:
            best_score = score
            best_pt = center
    return best_pt


class DisruptorSkill(UnitSkill):
    name = "disruptor"
    unit_types = (UnitID.DISRUPTOR, UnitID.DISRUPTORPHASED)

    def __init__(self) -> None:
        self._nova_ready_at: dict[int, float] = {}
        self._casting_until: dict[int, float] = {}
        self._last_nova_at: float = -10.0

    def execute(self, ctx: SkillContext) -> None:
        units = list(ctx.units)
        if not units:
            return

        disruptors = [u for u in units if u.type_id == UnitID.DISRUPTOR]
        novas = [u for u in units if u.type_id == UnitID.DISRUPTORPHASED]

        ground_enemies = [
            e
            for e in ctx.enemies
            if not e.is_flying and not (e.is_cloaked and not e.is_revealed)
        ]
        friendly_ground = [
            a
            for a in ctx.allies
            if not a.is_flying and a.type_id != UnitID.DISRUPTORPHASED
        ]

        bot = ctx.bot
        now = float(getattr(bot, "time", 0.0))

        # 1. Steer active Purification Nova orbs into distinct friendly-fire-safe ground clusters
        #    (high dist_weight=4.5 ensures orbs commit to close clumps instead of reversing mid-flight)
        orb_claimed: list[Point2] = []
        for orb in novas:
            if not ground_enemies:
                continue
            target_pt = _pick_nova_cluster(
                orb,
                ground_enemies,
                friendly_ground,
                max_dist=13.5,
                min_value=0.7,
                claimed_pts=orb_claimed,
                dist_weight=4.5,
            )
            if target_pt is not None:
                orb.move(target_pt)
                orb_claimed.append(target_pt)
            else:
                # Avoid friendly fire if enemies are hugging allies: steer to safest enemy
                safest_e = max(
                    ground_enemies,
                    key=lambda e: min(
                        (a.distance_to(e) for a in friendly_ground), default=10.0
                    )
                    - 0.3 * orb.distance_to(e),
                )
                if all(a.distance_to(safest_e) >= NOVA_FRIENDLY_SAFE_DIST for a in friendly_ground):
                    orb.move(safest_e.position)
                    orb_claimed.append(safest_e.position)
                else:
                    orb.move(step_away_point(orb, friendly_ground, distance=3.5, fallback=ctx.target))

        if not disruptors:
            return

        if not ground_enemies:
            for u in disruptors:
                if now < self._casting_until.get(u.tag, 0.0):
                    continue
                if u.distance_to(ctx.target) > 6.0:
                    u.move(ctx.target)
            return

        danger_zones = collect_danger_effects(bot)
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

            # 0. Dodge active AoE danger zones
            if danger_zones:
                dodge_pt = dodge_effect_point(bot, u, danger_zones, shelter_pt)
                if dodge_pt is not None:
                    u.move(dodge_pt)
                    continue

            nova_ready = now >= self._nova_ready_at.get(u.tag, 0.0)
            stagger_ok = (now - self._last_nova_at) >= NOVA_STAGGER_S

            # 2. Fire staggered Purification Nova from full 11.5 orb-travel range (outranges Lurkers/Bio)
            if nova_ready and stagger_ok:
                nova_pt = _pick_nova_cluster(
                    u,
                    ground_enemies,
                    friendly_ground,
                    max_dist=NOVA_CAST_RANGE,
                    min_value=min_cluster_val,
                    claimed_pts=orb_claimed,
                )
                if nova_pt is not None:
                    u(AbilityId.EFFECT_PURIFICATIONNOVA, nova_pt)
                    self._nova_ready_at[u.tag] = now + NOVA_COOLDOWN_S
                    self._casting_until[u.tag] = now + 2.2
                    self._last_nova_at = now
                    orb_claimed.append(nova_pt)
                    continue

            # 3. Retreat behind frontline on cooldown or when critically threatened; when Nova is
            #    ready, edge into 11.0 cast range so long-range siege (Lurkers) never traps us in dance.
            threats = [
                e
                for e in ctx.enemies
                if e.can_attack and u.distance_to(e) <= effective_range(e, u) + 1.8
            ]
            if not nova_ready or (threats and getattr(u, "health_percentage", 1.0) < 0.65):
                if threats:
                    u.move(step_away_point(u, threats, distance=5.5, fallback=shelter_pt))
                elif u.distance_to(shelter_pt) > 2.5:
                    u.move(shelter_pt)
            else:
                closest_g = min(ground_enemies, key=lambda e: u.distance_to(e))
                approach_rng = (
                    NOVA_SIEGE_CAST_RANGE - 0.5
                    if closest_g.type_id in IMMOBILE_SIEGE_TYPES
                    else NOVA_CAST_RANGE - 0.5
                )
                if u.distance_to(closest_g) > approach_rng:
                    u.move(closest_g.position)
                elif threats:
                    u.move(step_away_point(u, threats, distance=3.5, fallback=shelter_pt))
                elif u.distance_to(shelter_pt) > 3.5:
                    u.move(shelter_pt)
