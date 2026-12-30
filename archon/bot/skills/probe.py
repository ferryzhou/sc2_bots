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


# High-lethality mineral-line raiders that shred full-HP Probes before injured-only evacuation can react
CLOAKED_GROUND_SHREDDERS = {
    UnitID.BANSHEE,
    UnitID.DARKTEMPLAR,
    UnitID.LURKERMPBURROWED,
    UnitID.WIDOWMINEBURROWED,
    UnitID.GHOST,
}

PROACTIVE_EVAC_THREATS = NEVER_PULL_AGAINST | CLOAKED_GROUND_SHREDDERS | {
    UnitID.ORACLE,
    UnitID.REAPER,
    UnitID.ADEPT,
    UnitID.ZEALOT,
    UnitID.MARAUDER,
    UnitID.MARINE,
    UnitID.RAVAGER,
    UnitID.MUTALISK,
    UnitID.LIBERATORAG,
    UnitID.VOIDRAY,
    UnitID.BATTLECRUISER,
}


def _find_safe_nexus_retreat(bot, probe, combat_threats) -> object | None:
    """Return the position of the closest friendly ready Nexus with no nearby combat raiders."""
    if bot is None or not getattr(bot, "townhalls", None):
        return None
    ths = getattr(bot.townhalls, "ready", bot.townhalls)
    if not ths:
        return None
    safe = [
        th.position
        for th in ths
        if getattr(th, "is_ready", True)
        and not any(t.distance_to(th.position) <= 13.0 for t in combat_threats)
    ]
    if not safe:
        return None
    return min(safe, key=lambda pos: probe.distance_to(pos))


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

        # L106b: Include unrevealed cloaked shimmers (Banshee/DT/Lurker/Mine) for evacuation even though
        # Probes cannot attack them; keep melee-pull `threats` strictly visible & attackable.
        evac_threats = [
            e
            for e in ctx.enemies
            if e.type_id not in WORKER_TYPES
            and (getattr(e, "can_attack_ground", False) or e.type_id in CLOAKED_GROUND_SHREDDERS)
        ]
        threats = [e for e in ctx.enemies if e.can_attack_ground and (not e.is_cloaked or e.is_revealed)]
        if not evac_threats and not threats:
            return

        ground_defenders = [
            a for a in ctx.allies if a.type_id not in WORKER_TYPES and getattr(a, "can_attack_ground", False)
        ]

        game_time = float(getattr(ctx.bot, "time", 0.0)) if ctx.bot is not None else 0.0
        intruders = [
            e
            for e in threats
            if e.distance_to(ctx.retreat_point) <= 13.0
            and (e.type_id not in WORKER_TYPES or e.distance_to(ctx.retreat_point) <= 9.0)
        ]
        non_worker_intruders = [e for e in intruders if e.type_id not in WORKER_TYPES]
        early_rush_pull_eligible = (
            game_time < 240.0
            and len(probes) <= 24
            and len(non_worker_intruders) <= 10
            and not any(e.type_id in NEVER_PULL_AGAINST for e in evac_threats)
        )

        # 1. Evacuate injured Probes, OR proactively evacuate full-HP Probes threatened by splash/worker-shredders,
        #    unrevealed cloaked raiders (Banshees/DTs), or uncontested mid/late mineral-line raids (L106/L106b).
        for p in probes:
            if p.tag in evacuated_tags:
                continue
            close = [t for t in evac_threats if p.distance_to(t) <= 7.0]
            if not close:
                continue
            is_injured = p.shield_percentage < 0.35 or p.health_percentage < 0.85
            has_unrevealed_cloak = any(getattr(t, "is_cloaked", False) and not getattr(t, "is_revealed", True) for t in close)
            has_splash_or_shredder = has_unrevealed_cloak or any(
                t.type_id in (NEVER_PULL_AGAINST if early_rush_pull_eligible else PROACTIVE_EVAC_THREATS)
                for t in close
            )
            uncontested_raid = False
            if not early_rush_pull_eligible and not has_splash_or_shredder:
                near_raiders = [t for t in evac_threats if p.distance_to(t) <= 7.5]
                if len(near_raiders) >= 3:
                    near_defs = [a for a in ground_defenders if p.distance_to(a) <= 10.0]
                    uncontested_raid = len(near_defs) < max(2, len(near_raiders) // 2)

            if is_injured or has_splash_or_shredder or uncontested_raid:
                safe_nx = _find_safe_nexus_retreat(ctx.bot, p, evac_threats)
                if safe_nx is not None and p.distance_to(safe_nx) > 7.0:
                    p.move(safe_nx)
                elif ctx.bot is not None:
                    p.move(safe_retreat_point(ctx.bot, p, close, distance=6.5, fallback=ctx.retreat_point))
                else:
                    p.move(step_away_point(p, close, distance=6.5, fallback=ctx.retreat_point))
                evacuated_tags.add(p.tag)

        # 2. Generic early-rush defense (<04:00, <=24 probes, <=10 raiders): pull healthy Probes when
        #    intruders enter our main mineral line and our standing defenders are outnumbered (<4).
        #    L106: Never suicide-pull mid/late-game Probes into 22 Lings / 9 Marauders / 7 Ravagers.
        if not early_rush_pull_eligible:
            return
        if len(non_worker_intruders) < 2 and len(intruders) < 3:
            return

        defenders = [a for a in ground_defenders if a.distance_to(ctx.retreat_point) <= 18.0]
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
