"""Isolated Dark Templar micro skill.

Core behaviors:
- High-value target assassination: prioritize ground detectors (Missile Turrets, Spore Crawlers,
  Photon Cannons), siege units (Siege Tanks, Lurkers, Immortals, Colossi), and fragile bio.
- Shadow Stride Blink (EFFECT_SHADOWSTRIDE): defensive Blink out when revealed and wounded,
  offensive Blink onto ranged/siege targets to close gaps without taking kiting volleys.
- Stutter-step chase during the 1.21s Warp Blade cooldown + AoE danger-zone dodging.
"""

from sc2.ids.ability_id import AbilityId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.ids.upgrade_id import UpgradeId
from sc2.position import Point2

from bot.skills.base import (
    UnitSkill,
    can_shoot_target,
    collect_danger_effects,
    dodge_effect_point,
    effective_range,
    pick_best_target,
    step_away_point,
)
from bot.types import SkillContext

DT_PRIORITY: dict[UnitID, float] = {
    UnitID.MISSILETURRET: 55.0,
    UnitID.SPORECRAWLER: 55.0,
    UnitID.PHOTONCANNON: 55.0,
    UnitID.SIEGETANKSIEGED: 48.0,
    UnitID.LURKERMPBURROWED: 46.0,
    UnitID.SIEGETANK: 42.0,
    UnitID.HIGHTEMPLAR: 44.0,
    UnitID.GHOST: 44.0,
    UnitID.IMMORTAL: 38.0,
    UnitID.COLOSSUS: 38.0,
    UnitID.MARAUDER: 34.0,
    UnitID.HYDRALISK: 36.0,
    UnitID.MARINE: 32.0,
    UnitID.STALKER: 30.0,
    UnitID.ROACH: 28.0,
    UnitID.SCV: 30.0,
    UnitID.DRONE: 30.0,
    UnitID.PROBE: 30.0,
}

SHADOWSTRIDE_CD = 14.2


class DarkTemplarSkill(UnitSkill):
    name = "dark_templar"
    unit_types = (UnitID.DARKTEMPLAR,)

    def __init__(self) -> None:
        self._blink_ready_at: dict[int, float] = {}

    def execute(self, ctx: SkillContext) -> None:
        units = list(ctx.units)
        if not units:
            return
        enemies = [e for e in ctx.enemies if can_shoot_target(units[0], e)]
        if not enemies:
            for u in units:
                if u.distance_to(ctx.target) > 4.0:
                    u.attack(ctx.target)
            return

        bot = ctx.bot
        now = float(getattr(bot, "time", 0.0))
        has_stride = bot.already_pending_upgrade(UpgradeId.DARKTEMPLARBLINKUPGRADE) >= 1.0
        game_step = float(getattr(getattr(bot, "client", None), "game_step", 4))
        ready_cd = game_step + 2.0
        danger_zones = collect_danger_effects(bot)
        healthy_allies = sum(1 for u in units if u.shield_percentage >= 0.30)

        for u in units:
            # 0. Dodge active AoE danger zones (Corrosive Bile / Psi Storm / Nuke)
            if danger_zones:
                dodge_pt = dodge_effect_point(bot, u, danger_zones, ctx.retreat_point)
                if dodge_pt is not None:
                    u.move(dodge_pt)
                    continue

            nearby = [e for e in enemies if u.distance_to(e) <= 15.0]
            if not nearby:
                closest = min(enemies, key=lambda e: u.distance_to(e))
                u.attack(closest.position)
                continue

            stride_ready = has_stride and now >= self._blink_ready_at.get(u.tag, 0.0)
            revealed = bool(getattr(u, "is_revealed", False))
            threats = [
                e
                for e in nearby
                if e.can_attack and u.distance_to(e) <= effective_range(e, u) + 1.8
            ]

            # 1. Defensive Shadow Stride or pull-back when revealed and low shields/HP
            #    (never cancel a ready Warp Blade swing when already in melee range!)
            in_melee_ready = u.weapon_cooldown <= ready_cd and any(
                u.distance_to(e) <= effective_range(u, e) + 0.4 for e in nearby
            )
            if revealed and threats and not in_melee_ready and (u.shield_percentage < 0.25 or u.health_percentage < 0.70):
                if stride_ready:
                    blink_pt = step_away_point(u, threats, distance=7.5, fallback=ctx.retreat_point)
                    if bot.in_pathing_grid(blink_pt):
                        u(AbilityId.EFFECT_SHADOWSTRIDE, blink_pt)
                        self._blink_ready_at[u.tag] = now + SHADOWSTRIDE_CD
                        continue
                if healthy_allies >= 1 and u.weapon_cooldown > ready_cd:
                    u.move(step_away_point(u, threats, distance=4.5, fallback=ctx.retreat_point))
                    continue

            # Prefer closest reachable melee target in close combat UNLESS a ground detector is alive
            has_ground_detector = any(
                e.type_id in (UnitID.MISSILETURRET, UnitID.SPORECRAWLER, UnitID.PHOTONCANNON)
                for e in nearby
            )
            melee_now = (
                []
                if has_ground_detector
                else [e for e in nearby if u.distance_to(e) <= effective_range(u, e) + 1.2]
            )
            if melee_now:
                target = max(
                    melee_now,
                    key=lambda e: DT_PRIORITY.get(e.type_id, 10.0)
                    + 45.0 * (1.0 - (e.health + e.shield) / max(1.0, e.health_max + e.shield_max))
                    - 6.0 * u.distance_to(e),
                )
            else:
                target = pick_best_target(
                    u,
                    nearby,
                    priority_bonus=DT_PRIORITY,
                    max_extra_range=15.0,
                )
            if target is None:
                closest = min(nearby, key=lambda e: u.distance_to(e))
                u.attack(closest)
                continue

            dist = u.distance_to(target)
            rng = effective_range(u, target)

            # 2. Offensive Shadow Stride onto priority ranged/siege/detector targets to close gaps instantly
            if (
                stride_ready
                and u.shield_percentage >= 0.55
                and 3.2 <= dist <= 8.5
                and (target.ground_range >= 4.0 or target.type_id in DT_PRIORITY)
            ):
                blink_dest = target.position.towards(u.position, 0.5)
                if bot.in_pathing_grid(blink_dest):
                    u(AbilityId.EFFECT_SHADOWSTRIDE, blink_dest)
                    self._blink_ready_at[u.tag] = now + SHADOWSTRIDE_CD
                    continue

            # 3. Stutter-step chase during Warp Blade cooldown so kiting bio/ranged can't escape
            if u.weapon_cooldown > ready_cd and dist > rng + 0.2:
                u.move(target.position)
            else:
                u.attack(target)
