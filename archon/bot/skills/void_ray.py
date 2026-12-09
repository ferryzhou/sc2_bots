"""Isolated Void Ray micro skill.

Core behaviors:
- Activate Prismatic Alignment only when engaging armored targets in beam range.
- Focus-fire armored air/ground targets (Void Rays, Corruptors, Battlecruisers, Carriers, Stalkers, Roaches).
- Pull wounded Void Rays back to the rear of the flock so shields survive.
"""

from sc2.ids.ability_id import AbilityId
from sc2.ids.buff_id import BuffId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.position import Point2

from bot.skills.base import (
    DamageTracker,
    UnitSkill,
    VelocityTracker,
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

VOIDRAY_PRIORITY: dict[UnitID, float] = {
    UnitID.VOIDRAY: 32.0,
    UnitID.CORRUPTOR: 34.0,
    UnitID.BATTLECRUISER: 36.0,
    UnitID.CARRIER: 34.0,
    UnitID.TEMPEST: 30.0,
    UnitID.VIKINGFIGHTER: 30.0,
    UnitID.STALKER: 24.0,
    UnitID.ROACH: 22.0,
    UnitID.SIEGETANKSIEGED: 24.0,
    UnitID.THOR: 26.0,
}


class VoidRaySkill(UnitSkill):
    name = "void_ray"
    unit_types = (UnitID.VOIDRAY,)

    def __init__(self) -> None:
        self._align_ready_at: dict[int, float] = {}
        self._dmg_tracker = DamageTracker()
        self._vel_tracker = VelocityTracker()

    def execute(self, ctx: SkillContext) -> None:
        units = list(ctx.units)
        if not units:
            return
        bot = ctx.bot
        now = float(getattr(bot, "time", 0.0))
        self._dmg_tracker.update(units, now, min_delta=2.0)
        danger_zones = collect_danger_effects(bot)

        enemies = [e for e in ctx.enemies if can_shoot_target(units[0], e)]
        if not enemies:
            for u in units:
                dodge_pt = dodge_effect_point(bot, u, danger_zones, ctx.retreat_point)
                if dodge_pt is not None:
                    u.move(dodge_pt)
                elif u.distance_to(ctx.target) > 4.0:
                    u.attack(ctx.target)
            return

        vel = self._vel_tracker.update(enemies, now)
        game_step = float(getattr(getattr(bot, "client", None), "game_step", 4))
        ledger = get_tick_damage_ledger(bot)

        cx = sum(u.position.x for u in units) / len(units)
        cy = sum(u.position.y for u in units) / len(units)
        squad_center = Point2((cx, cy))
        healthy_allies = sum(1 for u in units if u.shield_percentage >= 0.25)

        for u in sorted(units, key=lambda t: (-t.shield_percentage, t.tag)):
            dodge_pt = dodge_effect_point(bot, u, danger_zones, ctx.retreat_point)
            if dodge_pt is not None:
                u.move(dodge_pt)
                continue

            nearby = [e for e in enemies if u.distance_to(e) <= 13.0]
            if not nearby:
                u.attack(ctx.target)
                continue

            aa_threats = [
                e
                for e in nearby
                if e.can_attack_air and u.distance_to(e) <= effective_range(e, u) + 1.5
            ]

            # Speed-aware retreat: only pull a focused Void Ray out of AA fire if escaping
            # out of enemy range is physically possible (or small skirmish where stepping back breaks focus).
            # Against large faster Corruptor swarms, keep continuous beam DPS firing.
            recently_hit = self._dmg_tracker.recently_hit(u.tag, now, window=1.6)
            is_aligned = u.has_buff(BuffId.VOIDRAYSWARMDAMAGEBOOST)
            if (
                healthy_allies >= 1
                and u.shield_percentage < 0.22
                and u.health_percentage < 0.96
                and aa_threats
                and (recently_hit or u.shield_percentage < 0.12)
            ):
                u_spd = float(getattr(u, "real_speed", 3.85) or 3.85)
                max_threat_spd = max(float(getattr(t, "real_speed", 3.5) or 3.5) for t in aa_threats)
                min_threat_dist = min(u.distance_to(t) for t in aa_threats)
                if (max_threat_spd < u_spd + 0.4) or (min_threat_dist > 4.8 and len(nearby) <= 6):
                    u.move(safe_retreat_point(bot, u, aa_threats, distance=5.5, fallback=ctx.retreat_point))
                    continue

            target = pick_best_target(
                u,
                nearby,
                priority_bonus=VOIDRAY_PRIORITY,
                prefer_armored=True,
                max_extra_range=3.5,
                assigned_damage=ledger,
                shot_dmg_fn=estimate_unit_damage,
                threat_weight=1.5,
                squad_center=squad_center,
            )
            if target is None:
                u.attack(ctx.target)
                continue

            dist = u.distance_to(target)
            rng = effective_range(u, target)

            # Activate Prismatic Alignment promptly when armored enemies enter beam range
            committed = sum(1 for e in nearby if u.distance_to(e) <= effective_range(u, e) + 0.8)
            approaching = self._vel_tracker.radial_speed(u, target, vel) <= 0.3
            if (
                target.is_armored
                and (
                    dist <= rng + 0.2
                    or (approaching and dist <= rng + 0.6)
                    or (committed >= 2 and dist <= rng + 0.6)
                )
                and not is_aligned
                and now >= self._align_ready_at.get(u.tag, 0.0)
            ):
                u(AbilityId.EFFECT_VOIDRAYPRISMATICALIGNMENT)
                self._align_ready_at[u.tag] = now + 44.0

            if dist <= rng + 0.25 and float(getattr(u, "weapon_cooldown", 0.0)) <= game_step + 4.5:
                record_assigned_damage(ledger, target.tag, estimate_unit_damage(u, target))

            # Keep continuous beam firing — never cancel beam with mid-shield move orders
            u.attack(target)
