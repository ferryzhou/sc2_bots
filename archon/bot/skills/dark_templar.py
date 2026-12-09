"""Isolated Dark Templar micro skill.

Core behaviors:
- High-value target assassination: prioritize ground detectors (Missile Turrets, Spore Crawlers,
  Photon Cannons), siege units (Siege Tanks, Lurkers), and high-DPS fragile ranged/bio units
  (Hydralisks, Marines, Ghosts, High Templars, Ravagers) over tanky frontliners.
- Shared per-tick overkill prevention + melee slot spreading so multiple DTs fan out across
  distinct targets instead of overkilling one unit or body-blocking.
- Shadow Stride Blink (EFFECT_SHADOWSTRIDE): defensive Blink out when revealed and wounded,
  offensive flank Blink onto priority ranged/siege/detector targets to close gaps instantly.
- Stutter-step chase during the 1.21s Warp Blade cooldown + AoE danger-zone (including Nova) dodging.
"""

from sc2.ids.ability_id import AbilityId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.ids.upgrade_id import UpgradeId
from sc2.position import Point2
from sc2.unit import Unit

from bot.skills.base import (
    UnitSkill,
    can_shoot_target,
    collect_danger_effects,
    dodge_effect_point,
    effective_range,
    estimate_unit_damage,
    get_tick_damage_ledger,
    is_pathable_or_flyable,
    record_assigned_damage,
    safe_retreat_point,
)
from bot.types import SkillContext

DT_PRIORITY: dict[UnitID, float] = {
    UnitID.MISSILETURRET: 65.0,
    UnitID.SPORECRAWLER: 65.0,
    UnitID.PHOTONCANNON: 65.0,
    UnitID.SIEGETANKSIEGED: 52.0,
    UnitID.LURKERMPBURROWED: 50.0,
    UnitID.HIGHTEMPLAR: 48.0,
    UnitID.GHOST: 48.0,
    UnitID.HYDRALISK: 46.0,
    UnitID.MARINE: 44.0,
    UnitID.SIEGETANK: 44.0,
    UnitID.RAVAGER: 40.0,
    UnitID.IMMORTAL: 36.0,
    UnitID.COLOSSUS: 36.0,
    UnitID.MARAUDER: 32.0,
    UnitID.STALKER: 28.0,
    UnitID.ROACH: 20.0,
    UnitID.SCV: 30.0,
    UnitID.DRONE: 30.0,
    UnitID.PROBE: 30.0,
}

SHADOWSTRIDE_CD = 14.2


def _dt_slot_capacity(enemy: Unit) -> int:
    """Estimate how many DTs can swing at an enemy without excessive body-blocking or overkill."""
    if enemy.type_id in (
        UnitID.SIEGETANKSIEGED,
        UnitID.SIEGETANK,
        UnitID.THOR,
        UnitID.ULTRALISK,
        UnitID.COLOSSUS,
        UnitID.MISSILETURRET,
        UnitID.SPORECRAWLER,
        UnitID.PHOTONCANNON,
    ):
        return 3
    if enemy.type_id in (UnitID.MARINE, UnitID.ZERGLING, UnitID.BANELING, UnitID.SCV, UnitID.DRONE, UnitID.PROBE):
        return 1
    if float(getattr(enemy, "radius", 0.5)) >= 0.7:
        return 2
    return 1 if float(getattr(enemy, "health_max", 100.0) + getattr(enemy, "shield_max", 0.0)) <= 95.0 else 2


def _pick_dt_target(
    unit: Unit,
    pool: list[Unit],
    ledger: dict[int, float],
    assigned_slots: dict[int, int],
    *,
    in_melee_pool: bool,
) -> Unit | None:
    best: Unit | None = None
    best_score = -1e9
    for e in pool:
        dist = unit.distance_to(e)
        rng = effective_range(unit, e)
        est_dmg = estimate_unit_damage(unit, e)
        cur_hp = float(e.health + e.shield)
        hp_max = max(1.0, float(e.health_max + e.shield_max))
        rem_hp = cur_hp - ledger.get(e.tag, 0.0)

        overkill_pen = -300.0 if rem_hp <= 0.0 else 0.0
        finish_bonus = 22.0 if (0.0 < rem_hp <= est_dmg) else 0.0
        cap = _dt_slot_capacity(e)
        slots = assigned_slots.get(e.tag, 0)
        slot_pen = -38.0 * (slots - cap + 1) if slots >= cap else (-8.0 * slots if slots > 0 else 0.0)

        in_range_bonus = 42.0 if dist <= rng + 0.35 else -4.0 * max(0.0, dist - rng)
        hp_frac = max(0.0, rem_hp) / hp_max
        low_hp_bonus = (42.0 if in_melee_pool else 30.0) * (1.0 - hp_frac)
        type_bonus = DT_PRIORITY.get(e.type_id, 10.0)

        score = (
            overkill_pen
            + finish_bonus
            + slot_pen
            + in_range_bonus
            + low_hp_bonus
            + type_bonus
            - (5.5 if in_melee_pool else 2.5) * dist
        )
        if score > best_score:
            best_score = score
            best = e
    return best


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
        # Prune expired blink cooldowns safely (never deleting active tags during split dispatch)
        for tag, ready_at in list(self._blink_ready_at.items()):
            if now >= ready_at + 5.0:
                self._blink_ready_at.pop(tag, None)

        upg_fn = getattr(bot, "already_pending_upgrade", None)
        has_stride = bool(callable(upg_fn) and upg_fn(UpgradeId.DARKTEMPLARBLINKUPGRADE) >= 1.0)
        game_step = float(getattr(getattr(bot, "client", None), "game_step", 4))
        ready_cd = game_step + 2.0
        danger_zones = collect_danger_effects(bot, ctx.enemies, include_novas=True)
        healthy_allies = sum(
            1
            for u in units
            if getattr(u, "shield_percentage", u.shield / max(1.0, u.shield_max)) >= 0.30
        )

        ledger = get_tick_damage_ledger(bot)
        assigned_slots: dict[int, int] = {}

        # Process ready-to-swing DTs first (and closest to enemies first) for accurate overkill spread
        units_sorted = sorted(
            units,
            key=lambda u: (
                getattr(u, "weapon_cooldown", 0.0) > ready_cd,
                min(u.distance_to(e) for e in enemies),
                u.tag,
            ),
        )

        for u in units_sorted:
            # 0. Dodge active AoE danger zones (Corrosive Bile / Psi Storm / Nuke / Nova)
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
            shield_frac = float(getattr(u, "shield_percentage", u.shield / max(1.0, u.shield_max)))
            hp_frac = float(getattr(u, "health_percentage", u.health / max(1.0, u.health_max)))
            w_cd = float(getattr(u, "weapon_cooldown", 0.0))

            threats = [
                e
                for e in nearby
                if getattr(e, "can_attack", True) and u.distance_to(e) <= effective_range(e, u) + 1.8
            ]

            # 1. Defensive Shadow Stride or conditional pull-back when revealed and wounded
            #    (never cancel a ready Warp Blade swing when already in melee range!)
            in_melee_ready = w_cd <= ready_cd and any(
                u.distance_to(e) <= effective_range(u, e) + 0.4 for e in nearby
            )
            if revealed and threats and not in_melee_ready and (shield_frac < 0.22 or hp_frac < 0.65):
                if stride_ready:
                    blink_pt = safe_retreat_point(bot, u, threats, distance=7.5, fallback=ctx.retreat_point, check_midpoint=False)
                    if is_pathable_or_flyable(bot, u, blink_pt):
                        u(AbilityId.EFFECT_SHADOWSTRIDE, blink_pt)
                        self._blink_ready_at[u.tag] = now + SHADOWSTRIDE_CD
                        continue
                # Only retreat on foot if not already trapped inside melee reach of threats
                min_threat_dist = min(u.distance_to(e) for e in threats)
                if healthy_allies >= 2 and shield_frac < 0.15 and w_cd > ready_cd and min_threat_dist >= 2.8:
                    u.move(safe_retreat_point(bot, u, threats, distance=4.5, fallback=ctx.retreat_point))
                    continue

            # Prefer reachable melee target in close combat UNLESS a ground detector is alive
            has_ground_detector = any(
                e.type_id in (UnitID.MISSILETURRET, UnitID.SPORECRAWLER, UnitID.PHOTONCANNON)
                for e in nearby
            )
            melee_now = (
                []
                if has_ground_detector
                else [e for e in nearby if u.distance_to(e) <= effective_range(u, e) + 1.2]
            )
            target = None
            if melee_now:
                target = _pick_dt_target(u, melee_now, ledger, assigned_slots, in_melee_pool=True)
            if target is None:
                target = _pick_dt_target(u, nearby, ledger, assigned_slots, in_melee_pool=False)
            if target is None:
                closest = min(nearby, key=lambda e: u.distance_to(e))
                u.attack(closest)
                continue

            assigned_slots[target.tag] = assigned_slots.get(target.tag, 0) + 1
            dist = u.distance_to(target)
            rng = effective_range(u, target)

            # 2. Offensive Shadow Stride onto priority ranged/siege/detector targets (flank-landing when revealed)
            target_g_rng = float(getattr(target, "ground_range", 0.0))
            if (
                stride_ready
                and shield_frac >= 0.55
                and 3.2 <= dist <= 8.5
                and (target_g_rng >= 4.0 or target.type_id in DT_PRIORITY)
            ):
                if revealed and target_g_rng >= 4.0 and dist <= 7.2:
                    flank_dest = target.position.towards(u.position, -0.5)
                    blink_dest = flank_dest if is_pathable_or_flyable(bot, u, flank_dest) else target.position.towards(u.position, 0.5)
                else:
                    blink_dest = target.position.towards(u.position, 0.5)
                hop = u.position.distance_to(blink_dest)
                if hop > 7.8:
                    blink_dest = u.position.towards(blink_dest, 7.8)
                if is_pathable_or_flyable(bot, u, blink_dest):
                    u(AbilityId.EFFECT_SHADOWSTRIDE, blink_dest)
                    self._blink_ready_at[u.tag] = now + SHADOWSTRIDE_CD
                    continue

            # 3. Stutter-step chase during Warp Blade cooldown so kiting bio/ranged can't escape
            if w_cd > ready_cd and dist > rng + 0.2:
                u.move(target.position)
            else:
                u.attack(target)
                if w_cd <= ready_cd and dist <= rng + 0.35:
                    record_assigned_damage(ledger, target.tag, estimate_unit_damage(u, target))
