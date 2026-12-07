"""Isolated Oracle micro skill.

Core behaviors:
- Priority Revelation on unrevealed cloaked/burrowed threats (Dark Templar, Banshees, Lurkers,
  Widow Mines) without casting duplicate overlapping Revelations.
- Smart Pulsar Beam energy management: activate BEHAVIOR_PULSARBEAMON only when engaging ground
  targets within range (<=5.8), and deactivate BEHAVIOR_PULSARBEAMOFF when disengaging or out of range.
- Light-ground focus-fire (36 DPS vs Light) with fast 5.6-speed pull-back when shields break.
"""

from sc2.ids.ability_id import AbilityId
from sc2.ids.buff_id import BuffId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.position import Point2

from bot.skills.base import (
    UnitSkill,
    effective_range,
    pick_best_target,
    step_away_point,
)
from bot.types import SkillContext

ORACLE_GROUND_PRIORITY: dict[UnitID, float] = {
    UnitID.MARINE: 42.0,
    UnitID.HYDRALISK: 42.0,
    UnitID.BANELING: 40.0,
    UnitID.GHOST: 40.0,
    UnitID.HIGHTEMPLAR: 40.0,
    UnitID.ZERGLING: 36.0,
    UnitID.ADEPT: 34.0,
    UnitID.ZEALOT: 32.0,
    UnitID.SCV: 36.0,
    UnitID.DRONE: 36.0,
    UnitID.PROBE: 36.0,
    UnitID.LURKERMPBURROWED: 38.0,
}

REVELATION_RANGE = 9.0


class OracleSkill(UnitSkill):
    name = "oracle"
    unit_types = (UnitID.ORACLE,)

    def __init__(self) -> None:
        self._recent_revs: list[tuple[Point2, float]] = []
        self._rev_cd: dict[int, float] = {}

    def execute(self, ctx: SkillContext) -> None:
        units = list(ctx.units)
        if not units:
            return

        bot = ctx.bot
        now = float(getattr(bot, "time", 0.0))
        self._recent_revs = [(pt, ts) for pt, ts in self._recent_revs if now - ts <= 13.0]

        hidden_enemies = [
            e
            for e in ctx.enemies
            if (getattr(e, "is_cloaked", False) or getattr(e, "is_burrowed", False))
            and not getattr(e, "is_revealed", True)
        ]
        visible_ground = [
            e
            for e in ctx.enemies
            if not e.is_flying
            and not (getattr(e, "is_cloaked", False) and not getattr(e, "is_revealed", True))
        ]
        if not visible_ground and not hidden_enemies:
            for u in units:
                if u.has_buff(BuffId.ORACLEWEAPON):
                    u(AbilityId.BEHAVIOR_PULSARBEAMOFF)
                elif u.distance_to(ctx.target) > 5.0:
                    u.move(ctx.target)
            return

        healthy_allies = sum(1 for u in units if u.shield_percentage >= 0.30)
        cx = sum(u.position.x for u in units) / len(units)
        cy = sum(u.position.y for u in units) / len(units)
        squad_center = Point2((cx, cy))

        # Shared squad focus target (lowest-HP AA/Light ground threat near flock) so Oracles
        # delete Marines/Hydras sequentially and rapidly cut incoming anti-air DPS.
        squad_ground = [e for e in visible_ground if e.distance_to(squad_center) <= 12.0]
        focus_ground = None
        if squad_ground:
            focus_ground = max(
                squad_ground,
                key=lambda e: (
                    ORACLE_GROUND_PRIORITY.get(e.type_id, 10.0)
                    + (26.0 if e.can_attack_air else 0.0)
                    + (18.0 if e.is_light else 0.0)
                    + 55.0 * (1.0 - (e.health + e.shield) / max(1.0, e.health_max + e.shield_max))
                    - 4.0 * e.distance_to(squad_center)
                ),
            )

        for u in units:
            energy = float(getattr(u, "energy", 0.0))
            beam_on = u.has_buff(BuffId.ORACLEWEAPON)

            # 0. Cast Revelation on unrevealed cloaked/burrowed threats (DTs, Banshees, Lurkers)
            if hidden_enemies and energy >= 25.0 and now >= self._rev_cd.get(u.tag, 0.0):
                unrev = [
                    e
                    for e in hidden_enemies
                    if u.distance_to(e) <= REVELATION_RANGE + 2.0
                    and not any(e.position.distance_to(p) <= 5.5 for p, _ in self._recent_revs)
                ]
                if unrev:
                    best_hid = min(unrev, key=lambda e: u.distance_to(e))
                    u(AbilityId.ORACLEREVELATION_ORACLEREVELATION, best_hid.position)
                    self._recent_revs.append((best_hid.position, now))
                    self._rev_cd[u.tag] = now + 1.0
                    continue

            aa_threats = [
                e
                for e in ctx.enemies
                if e.can_attack_air and u.distance_to(e) <= effective_range(e, u) + 1.6
            ]

            # 1. Pull focused Oracle out of AA fire immediately when shields break (keep beam ON
            #    so we don't waste a tick or 25 energy re-activating when re-engaging).
            if (
                healthy_allies >= 1
                and u.shield_percentage < 0.25
                and u.health_percentage < 0.95
                and aa_threats
            ):
                u.move(step_away_point(u, aa_threats, distance=6.5, fallback=ctx.retreat_point))
                continue

            # 2. Engage ground targets with Pulsar Beam (36 DPS vs Light)
            nearby_ground = [e for e in visible_ground if u.distance_to(e) <= 13.0]
            if nearby_ground:
                if focus_ground is not None and u.distance_to(focus_ground) <= 6.2:
                    target = focus_ground
                else:
                    target = pick_best_target(
                        u,
                        nearby_ground,
                        priority_bonus=ORACLE_GROUND_PRIORITY,
                        prefer_light=True,
                        max_extra_range=8.0,
                    )
                if target is not None:
                    dist = u.distance_to(target)
                    if not beam_on:
                        if energy >= 26.0 and dist <= 6.2:
                            u(AbilityId.BEHAVIOR_PULSARBEAMON)
                            continue
                        if energy < 26.0:
                            # Out of Pulsar Beam energy: stay safe away from AA
                            if aa_threats:
                                u.move(step_away_point(u, aa_threats, distance=6.0, fallback=ctx.retreat_point))
                            continue
                    u.attack(target)
                    continue

            # 3. No nearby ground targets: deactivate beam to save energy and evade AA
            if beam_on:
                u(AbilityId.BEHAVIOR_PULSARBEAMOFF)
            elif aa_threats:
                u.move(step_away_point(u, aa_threats, distance=5.5, fallback=ctx.retreat_point))
            elif visible_ground:
                closest_g = min(visible_ground, key=lambda e: u.distance_to(e))
                u.move(closest_g.position)
            elif hidden_enemies:
                closest_h = min(hidden_enemies, key=lambda e: u.distance_to(e))
                u.move(closest_h.position)
