"""Isolated Phoenix micro skill.

Core behaviors:
- Focus-fire priority light/support air targets (Banshees, Mutalisks, Oracles, Ravens, Medivacs, Warp Prisms).
- Pull wounded Phoenixes away from anti-air fire (Marines, Vikings, Hydras, Stalkers, Turrets) so shields regenerate.
- When air is clear and multiple Phoenixes are together, lift high-value non-massive ground targets
  (Siege Tanks, Immortals, Ghosts, Ravagers) with Graviton Beam while allies shoot them down.
"""

import math

from sc2.ids.ability_id import AbilityId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.position import Point2

from bot.skills.base import (
    DamageTracker,
    UnitSkill,
    can_shoot_target,
    collect_danger_effects,
    dodge_effect_point,
    effective_range,
    estimate_unit_damage,
    get_tick_damage_ledger,
    is_pathable_or_flyable,
    pick_best_target,
    record_assigned_damage,
    safe_retreat_point,
)
from bot.types import SkillContext

PHOENIX_AIR_PRIORITY: dict[UnitID, float] = {
    UnitID.BANSHEE: 42.0,
    UnitID.MUTALISK: 40.0,
    UnitID.RAVEN: 38.0,
    UnitID.ORACLE: 38.0,
    UnitID.WARPPRISM: 36.0,
    UnitID.MEDIVAC: 34.0,
    UnitID.PHOENIX: 32.0,
    UnitID.LIBERATOR: 30.0,
    UnitID.LIBERATORAG: 32.0,
    UnitID.VIKINGFIGHTER: 28.0,
    UnitID.VOIDRAY: 26.0,
    UnitID.CORRUPTOR: 26.0,
    UnitID.OVERSEER: 24.0,
    UnitID.OVERLORD: 14.0,
}

GRAVITON_TARGETS: dict[UnitID, float] = {
    UnitID.SIEGETANKSIEGED: 40.0,
    UnitID.SIEGETANK: 36.0,
    UnitID.IMMORTAL: 34.0,
    UnitID.GHOST: 32.0,
    UnitID.RAVAGER: 28.0,
    UnitID.WIDOWMINE: 26.0,
}


def _orbital_kite_point(bot, unit, target, aa_threats, desired_range: float, fallback: Point2) -> Point2:
    """Move tangentially around target while staying inside desired_range and away from threats."""
    dx = unit.position.x - target.position.x
    dy = unit.position.y - target.position.y
    base_ang = math.atan2(dy, dx)
    cands: list[Point2] = []
    for delta in (0.45, -0.45, 0.85, -0.85):
        ang = base_ang + delta
        pt = Point2(
            (
                target.position.x + desired_range * math.cos(ang),
                target.position.y + desired_range * math.sin(ang),
            )
        )
        if is_pathable_or_flyable(bot, unit, pt):
            cands.append(pt)
    if not cands:
        return safe_retreat_point(bot, unit, aa_threats, distance=2.8, fallback=fallback, tangent_bias=True)
    return max(cands, key=lambda c: min(c.distance_to(t.position) for t in aa_threats))


class PhoenixSkill(UnitSkill):
    name = "phoenix"
    unit_types = (UnitID.PHOENIX,)

    def __init__(self) -> None:
        self._lift_cd: dict[int, float] = {}
        self._dmg_tracker = DamageTracker()

    def execute(self, ctx: SkillContext) -> None:
        units = list(ctx.units)
        if not units:
            return

        bot = ctx.bot
        now = float(getattr(bot, "time", 0.0))
        self._dmg_tracker.update(units, now, min_delta=2.0)
        danger_zones = collect_danger_effects(bot)

        air_enemies = [e for e in ctx.enemies if e.is_flying and can_shoot_target(units[0], e)]
        cx = sum(u.position.x for u in units) / len(units)
        cy = sum(u.position.y for u in units) / len(units)
        squad_center = Point2((cx, cy))

        enemy_by_tag = {e.tag: e for e in ctx.enemies}
        channeling_tags: set[int] = set()
        for u in units:
            orders = getattr(u, "orders", ()) or ()
            if orders and getattr(getattr(orders[0], "ability", None), "id", None) == AbilityId.GRAVITONBEAM_GRAVITONBEAM:
                tgt = enemy_by_tag.get(getattr(orders[0], "target", None))
                if tgt is not None and (tgt.is_flying or u.distance_to(tgt) <= 5.2):
                    channeling_tags.add(u.tag)

        lifted_tags: set[int] = set()
        max_lifters = max(1, len(units) // 2)
        healthy_allies = sum(1 for u in units if u.shield_percentage >= 0.20 or u.health_percentage >= 0.70)

        game_step = float(getattr(getattr(bot, "client", None), "game_step", 4))
        ready_cd = game_step + 1.5
        ledger = get_tick_damage_ledger(bot)

        for u in sorted(
            units,
            key=lambda t: (
                float(getattr(t, "weapon_cooldown", 0.0)) > ready_cd,
                float(getattr(t, "weapon_cooldown", 0.0)),
                t.tag,
            ),
        ):
            # 0. Never interrupt a Phoenix actively channeling Graviton Beam on a lifted target
            if u.tag in channeling_tags:
                continue

            # 0b. Dodge AoE effects (Biles, Psi Storms, Nukes)
            dodge_pt = dodge_effect_point(bot, u, danger_zones, ctx.retreat_point)
            if dodge_pt is not None:
                u.move(dodge_pt)
                continue

            # 1. Pull actively focused wounded Phoenix out of enemy AA fire if others can hold.
            aa_threats = [
                e
                for e in ctx.enemies
                if e.can_attack_air
                and u.distance_to(e) <= effective_range(e, u) + (0.8 if effective_range(u, e) > effective_range(e, u) + 0.4 else 1.8)
            ]
            recently_hit = self._dmg_tracker.recently_hit(u.tag, now, window=0.65)
            if (
                healthy_allies >= 1
                and u.shield_percentage < 0.25
                and u.health_percentage < 0.80
                and aa_threats
                and (recently_hit or u.shield_percentage < 0.12)
            ):
                outranges_all = all(effective_range(u, e) > effective_range(e, u) + 0.4 for e in aa_threats)
                retreat_dist = 3.0 if outranges_all else 5.5
                u.move(safe_retreat_point(bot, u, aa_threats, distance=retreat_dist, fallback=ctx.retreat_point))
                continue

            # 2. Engage air threats (including enemy units currently lifted by Graviton Beam)
            nearby_air = [e for e in air_enemies if u.distance_to(e) <= 15.0]
            if nearby_air:
                target = pick_best_target(
                    u,
                    nearby_air,
                    priority_bonus=PHOENIX_AIR_PRIORITY,
                    prefer_light=True,
                    max_extra_range=6.0,
                    assigned_damage=ledger,
                    shot_dmg_fn=estimate_unit_damage,
                    threat_weight=2.0,
                    squad_center=squad_center,
                )
                if target is not None:
                    t_dist = u.distance_to(target)
                    t_rng = effective_range(u, target)
                    if float(getattr(u, "weapon_cooldown", 0.0)) <= ready_cd and t_dist <= t_rng + 0.35:
                        record_assigned_damage(ledger, target.tag, estimate_unit_damage(u, target))

                    # True move-shoot range-holding kite against shorter-range AA (Mutalisk 3,
                    # Corruptor 6 vs 7 with upgrade, Marine 5, Hydra 5-6). Never kite away from
                    # longer-range AA (e.g. 9-range Vikings) when healthy.
                    kite_threats = [
                        e
                        for e in ctx.enemies
                        if e.can_attack_air
                        and effective_range(u, e) >= effective_range(e, u) - 0.1
                        and (
                            (not e.is_flying and u.distance_to(e) <= effective_range(e, u) + 1.4)
                            or (
                                e.is_flying
                                and e.type_id != UnitID.PHOENIX
                                and u.distance_to(e) <= effective_range(e, u) + 1.5
                            )
                        )
                    ]
                    in_enemy_fire = any(
                        u.distance_to(e) <= effective_range(e, u) + 0.65 for e in kite_threats
                    )
                    if kite_threats and (in_enemy_fire or t_dist <= t_rng - 0.35):
                        u.move(
                            safe_retreat_point(
                                bot,
                                u,
                                kite_threats,
                                distance=3.2,
                                fallback=ctx.retreat_point,
                                tangent_bias=True,
                            )
                        )
                    elif kite_threats and t_dist <= t_rng - 0.05:
                        u.move(_orbital_kite_point(bot, u, target, kite_threats, max(1.5, t_rng - 0.3), ctx.retreat_point))
                    else:
                        u.attack(target)
                    continue

            # 3. No nearby air: if we have >= 2 Phoenixes and energy >= 50, lift a high-value ground unit
            #    (or finish off <=3 remaining ground enemies when no friendly ground attackers remain).
            if (
                len(units) >= 2
                and len(channeling_tags) < max_lifters
                and u.shield_percentage >= 0.35
                and u.energy >= 50
                and now >= self._lift_cd.get(u.tag, 0.0)
            ):
                has_ground_allies = any(not a.is_flying and a.can_attack_ground for a in ctx.allies)
                lift_candidates = [
                    e
                    for e in ctx.enemies
                    if (not e.is_flying)
                    and (not e.is_structure)
                    and (not getattr(e, "is_massive", False))
                    and e.tag not in lifted_tags
                    and u.distance_to(e) <= 10.5
                ]
                priority_lifts = [e for e in lift_candidates if e.type_id in GRAVITON_TARGETS]
                cleanup_lifts = (
                    [e for e in lift_candidates if e.can_attack]
                    if (not has_ground_allies and len(ctx.enemies) <= 3)
                    else []
                )
                pool = priority_lifts or cleanup_lifts
                if pool:
                    best_lift = max(
                        pool,
                        key=lambda e: GRAVITON_TARGETS.get(e.type_id, 14.0) - 2.0 * u.distance_to(e),
                    )
                    u(AbilityId.GRAVITONBEAM_GRAVITONBEAM, best_lift)
                    lifted_tags.add(best_lift.tag)
                    channeling_tags.add(u.tag)
                    self._lift_cd[u.tag] = now + 7.5
                    continue

            # 4. Otherwise shadow the main army or hunt distant air threats without diving into AA
            if air_enemies:
                closest_air = min(air_enemies, key=lambda e: u.distance_to(e))
                u.attack(closest_air)
            elif aa_threats:
                u.move(safe_retreat_point(bot, u, aa_threats, distance=5.0, fallback=ctx.retreat_point))
            elif u.distance_to(ctx.target) > 5.0:
                u.move(ctx.target)
