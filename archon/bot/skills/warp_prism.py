"""Isolated Warp Prism micro skill (6-range pickup & Immortal/Archon/Colossus juggle).

Core behaviors:
- 6-range rescue pickup (LOAD_WARPPRISM) of wounded or cooldown-focused high-value ground units
  (Immortals, Colossi, Archons, High Templar, Disruptors, Stalkers) to reset enemy focus-fire.
- Smooth juggle cycle: glide away from threats for ~0.65s while weapon cooldown ticks down inside
  the Prism, then unload (UNLOADALLAT_WARPPRISM) onto safe ground for an immediate fresh volley.
- Emergency unload if the Prism itself is critically threatened by AA + automatic un-phasing
  (MORPH_WARPPRISMTRANSPORTMODE) when a Phasing Prism is under threat.
"""

from sc2.ids.ability_id import AbilityId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.position import Point2
from sc2.unit import Unit

from bot.skills.base import (
    UnitSkill,
    effective_range,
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

        if not enemies:
            for u in units:
                if u.type_id == UnitID.WARPPRISMPHASING:
                    continue
                if getattr(u, "cargo_used", 0) > 0:
                    u(AbilityId.UNLOADALLAT_WARPPRISM, u.position)
                elif ground_allies:
                    anchor = max(ground_allies, key=lambda a: PICKUP_PRIORITY.get(a.type_id, 10.0))
                    if u.distance_to(anchor) > 4.0:
                        u.move(anchor.position)
                elif u.distance_to(ctx.target) > 5.0:
                    u.move(ctx.target)
            return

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

            cargo_used = int(getattr(u, "cargo_used", 0))
            cargo_max = int(getattr(u, "cargo_max", 8))
            cargo_left = max(0, cargo_max - cargo_used)

            # 1. Manage carried cargo: glide out of danger for ~0.65s then drop for fresh volley
            if cargo_used > 0:
                held_for = now - self._picked_at.get(u.tag, now)
                prism_critical = u.shield_percentage < 0.15 and u.health_percentage < 0.65 and bool(aa_threats)
                ground_threats = [
                    e for e in enemies if not e.is_flying and u.distance_to(e) <= effective_range(e, u) + 1.8
                ]
                if prism_critical or held_for >= JUGGLE_HOLD_S or (not ground_threats and not aa_threats):
                    drop_pt = u.position
                    if ground_threats or aa_threats:
                        cand = step_away_point(u, ground_threats or aa_threats, distance=2.5, fallback=ctx.retreat_point)
                        if bot.in_pathing_grid(cand):
                            drop_pt = cand
                    u(AbilityId.UNLOADALLAT_WARPPRISM, drop_pt)
                    self._drop_cd[u.tag] = now + 0.55
                else:
                    retreat_src = aa_threats or ground_threats or enemies
                    u.move(step_away_point(u, retreat_src, distance=3.5, fallback=ctx.retreat_point))
                continue

            # 2. If Prism itself is critically wounded by AA, pull back safely
            if u.shield_percentage < 0.15 and u.health_percentage < 0.65 and aa_threats:
                u.move(step_away_point(u, aa_threats, distance=6.0, fallback=ctx.retreat_point))
                continue

            # 3. 6-range rescue pickup / Immortal-Archon-Colossus juggle
            if cargo_left >= 2 and now >= self._drop_cd.get(u.tag, 0.0):
                best_ally: Unit | None = None
                best_score = -1e9
                for a in ground_allies:
                    if a.tag in claimed_pickups:
                        continue
                    size = CARGO_SIZE.get(a.type_id, 2)
                    if size > cargo_left:
                        continue
                    dist = u.distance_to(a)
                    if dist > PICKUP_SEARCH_RANGE:
                        continue
                    threatened = any(
                        e.can_attack_ground and a.distance_to(e) <= effective_range(e, a) + 1.6
                        for e in enemies
                    )
                    if not threatened:
                        continue

                    wounded_rescue = a.shield_percentage < 0.20 or a.health_percentage < 0.68
                    juggle_ready = (
                        a.type_id in JUGGLE_VIP_TYPES
                        and a.weapon_cooldown > 5.0
                        and a.shield_percentage < 0.55
                    )
                    if not (wounded_rescue or juggle_ready):
                        continue

                    prio = PICKUP_PRIORITY.get(a.type_id, 15.0)
                    urgency = 45.0 * (1.0 - a.health_percentage) + 30.0 * (1.0 - a.shield_percentage)
                    score = prio + urgency - 2.0 * dist
                    if score > best_score:
                        best_score = score
                        best_ally = a

                if best_ally is not None:
                    u(AbilityId.LOAD_WARPPRISM, best_ally)
                    self._picked_at[u.tag] = now
                    claimed_pickups.add(best_ally.tag)
                    continue

            # 4. Shadow our highest-value ground VIP ~3.5 tiles behind them (inside 6-range pickup!)
            if aa_threats and u.shield_percentage < 0.50:
                u.move(step_away_point(u, aa_threats, distance=4.5, fallback=ctx.retreat_point))
            elif ground_allies:
                vip = max(
                    ground_allies,
                    key=lambda a: PICKUP_PRIORITY.get(a.type_id, 10.0) - 0.5 * u.distance_to(a),
                )
                shadow_pt = vip.position.towards(enemy_center, -3.5)
                if u.distance_to(shadow_pt) > 1.8:
                    u.move(shadow_pt)
            elif u.distance_to(ctx.target) > 6.0:
                u.move(ctx.target)
