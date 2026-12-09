"""Isolated Probe defense & evacuation skill.

Generic early-rush & base-intrusion worker micro:
- Always evacuates injured Probes away from nearby ground threats so they regenerate shields.
- When enemy ground units intrude into our main base while our standing combat army is still
  small (<4 defenders), pulls a proportional squad of healthy Probes (leaving >=4 mining)
  to fight alongside our Zealots/Stalkers and prevent surrounds.
"""

from sc2.ids.unit_typeid import UnitTypeId as UnitID

from bot.skills.base import (
    UnitSkill,
    collect_danger_effects,
    dodge_effect_point,
    safe_retreat_point,
    step_away_point,
)
from bot.types import SkillContext

WORKER_TYPES = {UnitID.PROBE, UnitID.SCV, UnitID.DRONE}
# Units that Probes should never try to melee-fight (high-DPS splash / ranged kite)
NEVER_PULL_AGAINST = {
    UnitID.BANELING,
    UnitID.HELLION,
    UnitID.HELLIONTANK,
    UnitID.SIEGETANK,
    UnitID.SIEGETANKSIEGED,
    UnitID.COLOSSUS,
    UnitID.ARCHON,
    UnitID.LURKERMP,
    UnitID.LURKERMPBURROWED,
    UnitID.WIDOWMINE,
    UnitID.WIDOWMINEBURROWED,
    UnitID.DARKTEMPLAR,
}


class ProbeSkill(UnitSkill):
    name = "probe"
    unit_types = (UnitID.PROBE,)

    def execute(self, ctx: SkillContext) -> None:
        probes = ctx.units
        if not probes or not ctx.enemies:
            return

        danger_zones = (
            collect_danger_effects(ctx.bot, ctx.enemies, include_novas=True)
            if ctx.bot is not None
            else []
        )
        evacuated_tags: set[int] = set()
        if danger_zones:
            for p in probes:
                dodge_pt = dodge_effect_point(ctx.bot, p, danger_zones, ctx.retreat_point)
                if dodge_pt is not None:
                    p.move(dodge_pt)
                    evacuated_tags.add(p.tag)

        threats = [e for e in ctx.enemies if e.can_attack_ground and (not e.is_cloaked or e.is_revealed)]
        if not threats:
            return

        # 1. Always evacuate injured Probes near any combat threat
        combat_threats = [e for e in threats if e.type_id not in WORKER_TYPES]
        for p in probes:
            if p.tag in evacuated_tags:
                continue
            close = [t for t in combat_threats if p.distance_to(t) <= 6.5]
            if close and (p.shield_percentage < 0.35 or p.health_percentage < 0.85):
                if ctx.bot is not None:
                    p.move(safe_retreat_point(ctx.bot, p, close, distance=6.0, fallback=ctx.retreat_point))
                else:
                    p.move(step_away_point(p, close, distance=6.0, fallback=ctx.retreat_point))
                evacuated_tags.add(p.tag)

        # 2. Generic early-rush defense: pull healthy Probes when intruders are inside our
        #    mineral line / main base and our standing defenders are outnumbered (<4 defenders).
        if any(e.type_id in NEVER_PULL_AGAINST for e in threats):
            return

        intruders = [
            e
            for e in threats
            if e.distance_to(ctx.retreat_point) <= 13.0
            and (e.type_id not in WORKER_TYPES or e.distance_to(ctx.retreat_point) <= 9.0)
        ]
        # Ignore a single harmless scout worker
        non_worker_intruders = [e for e in intruders if e.type_id not in WORKER_TYPES]
        if len(non_worker_intruders) < 2 and len(intruders) < 3:
            return

        defenders = [
            a
            for a in ctx.allies
            if a.type_id not in WORKER_TYPES
            and a.can_attack_ground
            and a.distance_to(ctx.retreat_point) <= 18.0
        ]
        if len(defenders) >= 4:
            return

        # Healthy Probes eligible to pull (leave at least 4 Probes mining so production continues)
        healthy = [
            p
            for p in probes
            if p.tag not in evacuated_tags
            and p.shield_percentage >= 0.45
            and p.health_percentage >= 0.9
            and p.distance_to(ctx.retreat_point) <= 16.0
        ]
        max_pull = max(0, len(healthy) - 4)
        desired_pull = min(max_pull, max(4, len(intruders) * 2))
        if desired_pull <= 0:
            return

        anchor = min(intruders, key=lambda e: e.distance_to(ctx.retreat_point))
        healthy.sort(key=lambda p: p.distance_to(anchor))
        for p in healthy[:desired_pull]:
            target = min(intruders, key=lambda e: (p.distance_to(e), e.health + e.shield))
            p.attack(target)
