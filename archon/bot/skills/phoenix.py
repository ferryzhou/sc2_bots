"""Isolated Phoenix micro skill.

Core behaviors:
- Focus-fire priority light/support air targets (Banshees, Mutalisks, Oracles, Ravens, Medivacs, Warp Prisms).
- Pull wounded Phoenixes away from anti-air fire (Marines, Vikings, Hydras, Stalkers, Turrets) so shields regenerate.
- When air is clear and multiple Phoenixes are together, lift high-value non-massive ground targets
  (Siege Tanks, Immortals, Ghosts, Ravagers) with Graviton Beam while allies shoot them down.
"""

from sc2.ids.ability_id import AbilityId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.position import Point2

from bot.skills.base import UnitSkill, can_shoot_target, effective_range, pick_best_target, step_away_point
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


class PhoenixSkill(UnitSkill):
    name = "phoenix"
    unit_types = (UnitID.PHOENIX,)

    def __init__(self) -> None:
        self._lift_cd: dict[int, float] = {}

    def execute(self, ctx: SkillContext) -> None:
        units = list(ctx.units)
        if not units:
            return

        now = ctx.bot.time
        air_enemies = [e for e in ctx.enemies if e.is_flying and can_shoot_target(units[0], e)]
        cx = sum(u.position.x for u in units) / len(units)
        cy = sum(u.position.y for u in units) / len(units)
        squad_center = Point2((cx, cy))

        # Shared squad focus target on light/high-priority air so Phoenixes delete threats sequentially
        focus_air = None
        if air_enemies:
            squad_air = [e for e in air_enemies if e.distance_to(squad_center) <= 15.0]
            if squad_air:
                focus_air = max(
                    squad_air,
                    key=lambda e: (
                        PHOENIX_AIR_PRIORITY.get(e.type_id, 10.0)
                        + (24.0 if e.is_light else 0.0)
                        + 50.0 * (1.0 - (e.health + e.shield) / max(1.0, e.health_max + e.shield_max))
                        - 2.5 * e.distance_to(squad_center)
                    ),
                )

        enemy_by_tag = {e.tag: e for e in ctx.enemies}
        channeling_tags: set[int] = set()
        for u in units:
            if u.orders and u.orders[0].ability.id == AbilityId.GRAVITONBEAM_GRAVITONBEAM:
                tgt = enemy_by_tag.get(u.orders[0].target)
                if tgt is not None and (tgt.is_flying or u.distance_to(tgt) <= 5.2):
                    channeling_tags.add(u.tag)

        lifted_tags: set[int] = set()
        max_lifters = max(1, len(units) // 2)
        healthy_allies = sum(1 for u in units if u.shield_percentage >= 0.20 or u.health_percentage >= 0.70)

        game_step = float(getattr(getattr(ctx.bot, "client", None), "game_step", 4))
        ready_cd = game_step + 1.5

        for u in units:
            # 0. Never interrupt a Phoenix actively channeling Graviton Beam on a lifted target
            if u.tag in channeling_tags:
                continue

            # 1. Pull wounded Phoenix out of enemy AA fire if other Phoenixes can keep fighting.
            #    Use a tight margin when Phoenix outranges the threat so wounded Phoenixes can keep
            #    shooting at max range instead of disengaging completely.
            aa_threats = [
                e
                for e in ctx.enemies
                if e.can_attack_air
                and u.distance_to(e) <= effective_range(e, u) + (0.6 if effective_range(u, e) > effective_range(e, u) + 0.4 else 1.8)
            ]
            if (
                healthy_allies >= 1
                and u.shield_percentage < 0.22
                and u.health_percentage < 0.75
                and aa_threats
            ):
                outranges_all = all(effective_range(u, e) > effective_range(e, u) + 0.4 for e in aa_threats)
                retreat_dist = 2.6 if outranges_all else 6.0
                u.move(step_away_point(u, aa_threats, distance=retreat_dist, fallback=ctx.retreat_point))
                continue

            # 2. Engage air threats (including enemy units currently lifted by Graviton Beam)
            nearby_air = [e for e in air_enemies if u.distance_to(e) <= 15.0]
            if nearby_air:
                if focus_air is not None and u.distance_to(focus_air) <= effective_range(u, focus_air) + 4.5:
                    target = focus_air
                else:
                    target = pick_best_target(
                        u,
                        nearby_air,
                        priority_bonus=PHOENIX_AIR_PRIORITY,
                        prefer_light=True,
                        max_extra_range=6.0,
                    )
                if target is not None:
                    t_dist = u.distance_to(target)
                    t_rng = effective_range(u, target)
                    # Pro Phoenix move-shoot kiting: keep firing on cooldown while stepping just outside
                    # shorter-range enemy AA (Mutalisks, Corruptors with Anion Pulse-Crystals, Marines)
                    # without flying past our own weapon range and losing DPS uptime.
                    kite_threats = [
                        e
                        for e in ctx.enemies
                        if e.can_attack_air
                        and (
                            (not e.is_flying and u.distance_to(e) <= effective_range(e, u) + 1.4)
                            or (
                                e.is_flying
                                and e.type_id != UnitID.PHOENIX
                                and u.distance_to(e) <= effective_range(e, u) + 0.6
                            )
                        )
                    ]
                    if kite_threats and u.weapon_cooldown > ready_cd and t_dist <= t_rng - 0.15:
                        u.move(step_away_point(u, kite_threats, distance=2.2, fallback=ctx.retreat_point))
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
                u.move(step_away_point(u, aa_threats, distance=5.5, fallback=ctx.retreat_point))
            elif u.distance_to(ctx.target) > 5.0:
                u.move(ctx.target)
