"""Isolated Observer micro skill.

Core behaviors:
- Provide detection over cloaked/burrowed threats (Banshees, DTs, Widow Mines, Lurkers).
- Actively stay outside enemy detector + anti-air kill zones (Missile Turrets, Spore Crawlers,
  Photon Cannons, Vikings, Ravens, Overseers) so Observers don't suicide.
- Otherwise shadow the friendly army centroid at a safe trailing offset.
"""

from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.position import Point2

from bot.skills.base import UnitSkill, step_away_point
from bot.types import SkillContext

STATIC_DETECTORS = {
    UnitID.MISSILETURRET,
    UnitID.SPORECRAWLER,
    UnitID.PHOTONCANNON,
}
MOBILE_DETECTORS = {UnitID.RAVEN, UnitID.OVERSEER, UnitID.OBSERVER}
CLOAK_THREATS = {
    UnitID.BANSHEE,
    UnitID.DARKTEMPLAR,
    UnitID.GHOST,
    UnitID.WIDOWMINE,
    UnitID.WIDOWMINEBURROWED,
    UnitID.LURKERMP,
    UnitID.LURKERMPBURROWED,
    UnitID.ROACHBURROWED,
}


class ObserverSkill(UnitSkill):
    name = "observer"
    unit_types = (UnitID.OBSERVER,)

    def execute(self, ctx: SkillContext) -> None:
        observers = ctx.units
        if not observers:
            return

        enemy_structs = getattr(ctx.bot, "enemy_structures", [])
        all_enemies = list(ctx.enemies) + list(enemy_structs)

        # Static AA detectors have 11 detection range and ~7 attack range
        static_det = [e for e in all_enemies if e.type_id in STATIC_DETECTORS]
        mobile_det = [e for e in ctx.enemies if e.type_id in MOBILE_DETECTORS]
        aa_hunters = [e for e in ctx.enemies if e.can_attack_air and e.type_id not in STATIC_DETECTORS]
        cloaked = [
            e for e in ctx.enemies
            if e.is_cloaked or e.is_burrowed or e.type_id in CLOAK_THREATS
        ]

        # Friendly combat centroid for safe trailing
        combat_allies = [a for a in ctx.allies if a.type_id != UnitID.OBSERVER and a.can_attack]
        if combat_allies:
            ax = sum(a.position.x for a in combat_allies) / len(combat_allies)
            ay = sum(a.position.y for a in combat_allies) / len(combat_allies)
            army_center = Point2((ax, ay))
        else:
            army_center = ctx.retreat_point

        for obs in observers:
            # 1. Immediate survival: dodge static anti-air detectors (turrets/spores/cannons)
            danger_static = [d for d in static_det if obs.distance_to(d) < 9.5]
            if danger_static:
                obs.move(step_away_point(obs, danger_static, distance=4.5, fallback=ctx.retreat_point))
                continue

            # 2. If enemy mobile detector + AA shooter are both close, pull back toward army/retreat
            near_det = any(obs.distance_to(d) < 11.0 for d in mobile_det)
            danger_aa = [a for a in aa_hunters if obs.distance_to(a) < (a.air_range + 2.5)] if near_det else []
            if danger_aa:
                obs.move(step_away_point(obs, danger_aa, distance=4.5, fallback=army_center))
                continue

            # 3. Reveal cloaked/burrowed threat from safe detection range (~7.5, detection radius is 11)
            if cloaked:
                closest_cloak = min(cloaked, key=lambda c: obs.distance_to(c))
                dist = obs.distance_to(closest_cloak)
                desired_pos = closest_cloak.position.towards(army_center, 6.5)
                # Ensure desired_pos isn't inside a static detector's attack radius
                if any(desired_pos.distance_to(d.position) < 9.5 for d in static_det):
                    desired_pos = step_away_point(obs, static_det, distance=4.0, fallback=army_center)
                if dist > 8.5 or dist < 5.0:
                    obs.move(desired_pos)
                continue

            # 4. Otherwise shadow friendly army slightly behind the front edge
            shadow_pos = army_center.towards(ctx.retreat_point, 2.5)
            if obs.distance_to(shadow_pos) > 3.5:
                obs.move(shadow_pos)
