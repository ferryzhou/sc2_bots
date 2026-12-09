"""Isolated Carrier micro skill (SkyToss Interceptor leash kiting).

Core behaviors:
- Interceptor leash kiting: engage at 8.0 launch range, then glide back to 10.5-12.0 leash
  range away from shorter-range anti-air (Corruptors, Vikings, Hydralisks, Marines, Stalkers)
  so Interceptors deal continuous DPS while Carriers take minimal return fire.
- Squad focus-fire prioritizing anti-air threats (Corruptors, Vikings, Void Rays, Hydras, Marines).
- Wounded Carrier shield-preservation pull-back + automatic Interceptor rebuilding when minerals allow.
"""

from sc2.ids.ability_id import AbilityId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.position import Point2

from bot.skills.base import (
    UnitSkill,
    can_shoot_target,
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

CARRIER_PRIORITY: dict[UnitID, float] = {
    UnitID.CORRUPTOR: 44.0,
    UnitID.VIKINGFIGHTER: 42.0,
    UnitID.VOIDRAY: 40.0,
    UnitID.TEMPEST: 42.0,
    UnitID.BATTLECRUISER: 40.0,
    UnitID.CARRIER: 38.0,
    UnitID.HYDRALISK: 38.0,
    UnitID.MARINE: 34.0,
    UnitID.STALKER: 32.0,
    UnitID.THOR: 38.0,
    UnitID.MUTALISK: 34.0,
    UnitID.QUEEN: 28.0,
}

LAUNCH_RANGE = 8.0
LEASH_MAX_RANGE = 10.8


class CarrierSkill(UnitSkill):
    name = "carrier"
    unit_types = (UnitID.CARRIER,)

    def __init__(self) -> None:
        self._launched_at: dict[int, float] = {}

    def execute(self, ctx: SkillContext) -> None:
        units = list(ctx.units)
        if not units:
            return
        bot = ctx.bot
        now = float(getattr(bot, "time", 0.0))
        minerals = float(getattr(bot, "minerals", 0.0))
        danger_zones = collect_danger_effects(bot)

        enemies = [e for e in ctx.enemies if can_shoot_target(units[0], e)]
        if not enemies:
            for u in units:
                dodge_pt = dodge_effect_point(bot, u, danger_zones, ctx.retreat_point)
                if dodge_pt is not None:
                    u.move(dodge_pt)
                elif u.distance_to(ctx.target) > 6.0:
                    u.attack(ctx.target)
            return

        game_step = float(getattr(getattr(bot, "client", None), "game_step", 4))
        ready_cd = game_step + 1.5
        ledger = get_tick_damage_ledger(bot)
        cx = sum(u.position.x for u in units) / len(units)
        cy = sum(u.position.y for u in units) / len(units)
        squad_center = Point2((cx, cy))

        # Shared squad focus target on closest injured AA threat near the fleet so Interceptors
        # delete enemies sequentially without wasting travel time chasing kiting backliners.
        squad_nearby = [e for e in enemies if e.distance_to(squad_center) <= 13.0]
        focus_target = None
        if squad_nearby:
            focus_target = max(
                squad_nearby,
                key=lambda e: (
                    CARRIER_PRIORITY.get(e.type_id, 10.0)
                    + (24.0 if e.can_attack_air else 0.0)
                    + 55.0 * (1.0 - (e.health + e.shield) / max(1.0, e.health_max + e.shield_max))
                    - 5.5 * e.distance_to(squad_center)
                ),
            )

        healthy_allies = sum(1 for u in units if u.shield_percentage >= 0.25)

        for u in units:
            # Auto-queue Interceptors in real ladder games when minerals allow
            if minerals >= 15.0 and len(getattr(u, "orders", ())) < 2 and hasattr(u, "build_progress"):
                try:
                    if getattr(u, "cargo_used", 8) < 8:
                        u(AbilityId.BUILD_INTERCEPTORS)
                except Exception:
                    pass

            dodge_pt = dodge_effect_point(bot, u, danger_zones, ctx.retreat_point)
            if dodge_pt is not None:
                u.move(dodge_pt)
                continue

            nearby = [e for e in enemies if u.distance_to(e) <= 16.0]
            if not nearby:
                closest = min(enemies, key=lambda e: u.distance_to(e))
                u.attack(closest.position)
                continue

            aa_threats = [
                e
                for e in nearby
                if e.can_attack_air and u.distance_to(e) <= effective_range(e, u) + 1.6
            ]
            # 1. Pull focused Carrier out of AA fire while healthy Carriers hold
            if (
                healthy_allies >= 1
                and u.shield_percentage < 0.20
                and u.health_percentage < 0.85
                and aa_threats
            ):
                u.move(
                    safe_retreat_point(
                        bot, u, aa_threats, distance=5.5, fallback=ctx.retreat_point, shelter_bias=ctx.retreat_point
                    )
                )
                continue

            if focus_target is not None and u.distance_to(focus_target) <= LAUNCH_RANGE + 1.8:
                target = focus_target
            else:
                target = pick_best_target(
                    u,
                    nearby,
                    priority_bonus=CARRIER_PRIORITY,
                    max_extra_range=4.5,
                )
            if target is None:
                u.attack(ctx.target)
                continue

            dist = u.distance_to(target)
            rng = effective_range(u, target)
            w_cd = float(getattr(u, "weapon_cooldown", 0.0))

            # 2. Tight Interceptor leash kiting: attack at <=8.6 to launch Interceptors, then glide
            #    back briefly only while inside leash range so Interceptors never recall.
            #    Never glide backwards against longer-range air AA (Vikings/Tempests, air_range>=9)
            #    while healthy—pressing in keeps Interceptors latched and prevents 45s kiting stalls.
            since_launch = now - self._launched_at.get(u.tag, -10.0)
            if dist <= LAUNCH_RANGE + 0.6 and since_launch > 2.6:
                self._launched_at[u.tag] = now
                since_launch = 0.0

            outranged_aa = any(float(getattr(e, "air_range", 0.0) or 0.0) >= 9.0 for e in aa_threats)
            if (
                not (outranged_aa and u.shield_percentage >= 0.40)
                and 0.4 <= since_launch <= 2.0
                and aa_threats
                and dist < LEASH_MAX_RANGE - 0.8
            ):
                u.move(
                    safe_retreat_point(
                        bot, u, aa_threats, distance=2.6, fallback=ctx.retreat_point, shelter_bias=ctx.retreat_point
                    )
                )
            else:
                if w_cd <= ready_cd and dist <= rng + 0.35:
                    record_assigned_damage(ledger, target.tag, estimate_unit_damage(u, target))
                u.attack(target)
