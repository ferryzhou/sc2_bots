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
    DamageTracker,
    UnitSkill,
    collect_danger_effects,
    dodge_effect_point,
    effective_range,
    estimate_unit_damage,
    get_tick_damage_ledger,
    pick_best_target,
    record_assigned_damage,
    safe_retreat_point,
)
from bot.types import SkillContext

ORACLE_GROUND_PRIORITY: dict[UnitID, float] = {
    UnitID.MARINE: 56.0,
    UnitID.HYDRALISK: 58.0,
    UnitID.BANELING: 42.0,
    UnitID.GHOST: 48.0,
    UnitID.HIGHTEMPLAR: 40.0,
    UnitID.ZERGLING: 34.0,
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
        self._dmg_tracker = DamageTracker()

    def execute(self, ctx: SkillContext) -> None:
        units = list(ctx.units)
        if not units:
            return

        bot = ctx.bot
        now = float(getattr(bot, "time", 0.0))
        self._dmg_tracker.update(units, now, min_delta=2.0)
        self._recent_revs = [(pt, ts) for pt, ts in self._recent_revs if now - ts <= 13.0]
        danger_zones = collect_danger_effects(bot)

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
                dodge_pt = dodge_effect_point(bot, u, danger_zones, ctx.retreat_point)
                if dodge_pt is not None:
                    u.move(dodge_pt)
                elif u.has_buff(BuffId.ORACLEWEAPON):
                    u(AbilityId.BEHAVIOR_PULSARBEAMOFF)
                elif u.distance_to(ctx.target) > 5.0:
                    u.move(ctx.target)
            return

        game_step = float(getattr(getattr(bot, "client", None), "game_step", 4))
        ready_cd = game_step + 1.5
        ledger = get_tick_damage_ledger(bot)

        healthy_allies = sum(1 for u in units if u.shield_percentage >= 0.35)
        cx = sum(u.position.x for u in units) / len(units)
        cy = sum(u.position.y for u in units) / len(units)
        squad_center = Point2((cx, cy))

        for u in sorted(
            units,
            key=lambda t: (
                float(getattr(t, "weapon_cooldown", 0.0)) > ready_cd,
                float(getattr(t, "weapon_cooldown", 0.0)),
                t.tag,
            ),
        ):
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

            # 0b. Dodge AoE effects (Biles, Psi Storms, Nukes)
            dodge_pt = dodge_effect_point(bot, u, danger_zones, ctx.retreat_point)
            if dodge_pt is not None:
                u.move(dodge_pt)
                continue

            aa_threats = [
                e
                for e in ctx.enemies
                if e.can_attack_air and u.distance_to(e) <= effective_range(e, u) + 1.6
            ]

            # 1. Pull actively focused Oracle out of AA fire BEFORE HP is shredded; its 5.6 speed
            #    breaks enemy focus-fire cleanly so it re-enters once aggro switches off.
            recently_hit = self._dmg_tracker.recently_hit(u.tag, now, window=0.55)
            if (
                healthy_allies >= 1
                and aa_threats
                and (
                    (recently_hit and u.shield_percentage < 0.48)
                    or (u.shield_percentage < 0.14 and u.health_percentage < 0.90)
                )
            ):
                u.move(safe_retreat_point(bot, u, aa_threats, distance=4.5, fallback=ctx.retreat_point))
                continue

            # 2. Engage ground targets with Pulsar Beam (36 DPS vs Light) + overkill prevention
            nearby_ground = [e for e in visible_ground if u.distance_to(e) <= 13.0]
            if nearby_ground:
                target = pick_best_target(
                    u,
                    nearby_ground,
                    priority_bonus=ORACLE_GROUND_PRIORITY,
                    prefer_light=True,
                    max_extra_range=8.0,
                    assigned_damage=ledger,
                    shot_dmg_fn=estimate_unit_damage,
                    threat_weight=2.0,
                    squad_center=squad_center,
                )
                if target is not None:
                    dist = u.distance_to(target)
                    rng = effective_range(u, target)
                    if not beam_on:
                        if energy >= 26.0 and dist <= 7.0:
                            u(AbilityId.BEHAVIOR_PULSARBEAMON)
                        elif energy < 26.0:
                            if aa_threats:
                                u.move(safe_retreat_point(bot, u, aa_threats, distance=5.5, fallback=ctx.retreat_point))
                        else:
                            u.move(target.position)
                        continue

                    if beam_on and dist <= rng + 0.35 and float(getattr(u, "weapon_cooldown", 0.0)) <= ready_cd:
                        record_assigned_damage(ledger, target.tag, estimate_unit_damage(u, target))
                    u.attack(target)
                    continue

            # 3. No nearby ground targets: deactivate beam to save energy and evade AA
            if beam_on:
                u(AbilityId.BEHAVIOR_PULSARBEAMOFF)
            elif aa_threats:
                u.move(safe_retreat_point(bot, u, aa_threats, distance=5.0, fallback=ctx.retreat_point))
            elif visible_ground:
                closest_g = min(visible_ground, key=lambda e: u.distance_to(e))
                u.move(closest_g.position)
            elif hidden_enemies:
                closest_h = min(hidden_enemies, key=lambda e: u.distance_to(e))
                u.move(closest_h.position)
