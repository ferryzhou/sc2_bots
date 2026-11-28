"""Isolated Probe defense/evacuation skill."""

from sc2.ids.unit_typeid import UnitTypeId as UnitID

from bot.skills.base import UnitSkill, step_away_point
from bot.types import SkillContext


class ProbeSkill(UnitSkill):
    name = "probe"
    unit_types = (UnitID.PROBE,)

    def execute(self, ctx: SkillContext) -> None:
        probes = ctx.units
        if not probes or not ctx.enemies:
            return
        threats = [e for e in ctx.enemies if e.can_attack_ground and e.type_id not in {UnitID.PROBE, UnitID.SCV, UnitID.DRONE}]
        if not threats:
            return
        for p in probes:
            close = [t for t in threats if p.distance_to(t) <= 6.5]
            if close and (p.shield_percentage < 0.6 or p.health_percentage < 0.9):
                p.move(step_away_point(p, close, distance=6.0, fallback=ctx.retreat_point))
