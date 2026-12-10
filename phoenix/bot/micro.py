"""Decomposed unit combat micro, target selection, Blink/VoidRay abilities, and staging."""

from typing import Optional

import numpy as np
from ares.behaviors.combat import CombatManeuver
from ares.behaviors.combat.individual import (
    AMove,
    AttackTarget,
    KeepUnitSafe,
    PathUnitToTarget,
    ShootTargetInRange,
    StutterUnitBack,
    StutterUnitForward,
)
from ares.consts import ALL_STRUCTURES, WORKER_TYPES, UnitTreeQueryType
from cython_extensions import (
    cy_closest_to,
    cy_in_attack_range,
    cy_pick_enemy_target,
)
from sc2.ids.ability_id import AbilityId
from sc2.ids.buff_id import BuffId
from sc2.ids.effect_id import EffectId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.ids.upgrade_id import UpgradeId
from sc2.position import Point2
from sc2.unit import Unit
from sc2.units import Units

from bot.consts import (
    CAPITAL_AIR_TYPES,
    COMMON_UNIT_IGNORE_TYPES,
    HIGH_PRIORITY_AIR_SUPPORT,
    KEY_AIR_SUPPORT_TYPES,
    SIEGE_BLINK_TARGETS,
    SIEGE_PRIORITY_TYPES,
    STATIC_DEFENSE_WEIGHTS,
    TOWNHALL_TYPES,
    WIDOW_MINE_TYPES,
)


class MicroMixin:
    """Staging/retreat control and decomposed per-unit combat micro."""

    def _oracle_harass_target(
        self, oracle: Unit, enemy_aa: list[Unit]
    ) -> Point2:
        """Pick the least-defended enemy townhall (preferring expansions over main) for SCV harass."""
        enemy_ths = self.enemy_structures.of_type(
            {
                UnitID.COMMANDCENTER,
                UnitID.ORBITALCOMMAND,
                UnitID.PLANETARYFORTRESS,
                UnitID.NEXUS,
                UnitID.HATCHERY,
                UnitID.LAIR,
                UnitID.HIVE,
            }
        ).filter(lambda s: s.type_id != UnitID.PLANETARYFORTRESS)
        if enemy_ths:
            # Prefer expansions with fewest nearby AA units/turrets
            return min(
                enemy_ths,
                key=lambda th: (
                    sum(1 for a in enemy_aa if a.distance_to(th) < 11.0),
                    0 if th.distance_to(self.enemy_start_locations[0]) > 10.0 else 1,
                    th.distance_to(oracle),
                ),
            ).position
        return self.enemy_start_locations[0]

    def _micro_oracles(self, all_forces: Units) -> None:
        """Control Oracles: shred Marauders/ground rushes at home, reveal cloak, harass SCVs."""
        oracles = self.units(UnitID.ORACLE)
        if not oracles:
            return
        air_grid: np.ndarray = self.mediator.get_air_grid
        home_ground = self.enemy_units.filter(
            lambda u: not u.is_flying
            and not u.is_memory
            and u.type_id not in WORKER_TYPES
            and u.type_id not in COMMON_UNIT_IGNORE_TYPES
            and any(u.distance_to(th) < 32.0 for th in self.townhalls)
        )
        enemy_aa = [
            u
            for u in self.enemy_units
            if u.can_attack_air and not u.is_memory and not u.is_hallucination
        ] + [
            s
            for s in self.enemy_structures
            if s.can_attack_air and s.build_progress >= 0.85
        ]
        cloaked_near = [
            u
            for u in self.enemy_units
            if (u.is_cloaked or u.is_burrowed)
            and not u.is_memory
            and not u.has_buff(BuffId.ORACLEREVELATION)
        ]
        enemy_workers = self.enemy_units.filter(
            lambda u: u.type_id in WORKER_TYPES and not u.is_memory
        )

        for oracle in oracles:
            beam_on = oracle.has_buff(BuffId.ORACLEWEAPON)
            close_aa = [
                e for e in enemy_aa if e.distance_to(oracle) < max(e.air_range, 6.0) + 1.8
            ]
            # 1. Reveal nearby cloaked/burrowed threats (e.g. Banshees, Widow Mines)
            if oracle.energy >= 25 and cloaked_near:
                rev_target = min(cloaked_near, key=lambda e: e.distance_to(oracle))
                if rev_target.distance_to(oracle) <= 10.0:
                    oracle(AbilityId.ORACLEREVELATION_ORACLEREVELATION, rev_target.position)
                    continue

            # 2. Defend home ground threats (especially Marauders, which cannot shoot up)
            if home_ground:
                non_aa = [u for u in home_ground if not u.can_attack_air]
                pool = non_aa or list(home_ground)
                close_pool = [u for u in pool if u.distance_to(oracle) <= 5.5]
                target = (
                    min(close_pool, key=lambda u: (u.health + u.shield, u.distance_to(oracle)))
                    if close_pool
                    else min(pool, key=lambda u: u.distance_to(oracle))
                )
                if oracle.shield_percentage < 0.35 or (
                    len(close_aa) >= 3 and oracle.shield_percentage < 0.65
                ):
                    if beam_on:
                        oracle(AbilityId.BEHAVIOR_PULSARBEAMOFF)
                        continue
                    m = CombatManeuver()
                    m.add(KeepUnitSafe(unit=oracle, grid=air_grid))
                    self.register_behavior(m)
                    continue
                if not beam_on:
                    if target.distance_to(oracle) <= 4.3 and oracle.energy >= 45:
                        oracle(AbilityId.BEHAVIOR_PULSARBEAMON)
                    elif oracle.energy >= 45:
                        oracle.move(target.position)
                    else:
                        # Recharge safely outside AA until >=45 energy (25 cast + 20 firing)
                        m = CombatManeuver()
                        m.add(KeepUnitSafe(unit=oracle, grid=air_grid))
                        self.register_behavior(m)
                    continue
                oracle.attack(target)
                continue

            # 3. Harass enemy workers when healthy and safe from AA
            retreat = (
                oracle.shield_percentage < 0.50
                or (not beam_on and oracle.energy < 45)
                or (beam_on and oracle.energy < 8)
                or len(close_aa) >= 2
                or any(
                    e.type_id == UnitID.MISSILETURRET and e.distance_to(oracle) < 8.8
                    for e in close_aa
                )
            )
            if retreat:
                if beam_on:
                    oracle(AbilityId.BEHAVIOR_PULSARBEAMOFF)
                    continue
                m = CombatManeuver()
                m.add(PathUnitToTarget(unit=oracle, grid=air_grid, target=self.start_location))
                self.register_behavior(m)
                continue

            if enemy_workers:
                close_w = [w for w in enemy_workers if w.distance_to(oracle) <= 5.5]
                target_w = (
                    min(close_w, key=lambda w: (w.health, w.distance_to(oracle)))
                    if close_w
                    else min(enemy_workers, key=lambda w: w.distance_to(oracle))
                )
                if not beam_on:
                    if target_w.distance_to(oracle) <= 4.3 and oracle.energy >= 45:
                        oracle(AbilityId.BEHAVIOR_PULSARBEAMON)
                    else:
                        m = CombatManeuver()
                        m.add(PathUnitToTarget(unit=oracle, grid=air_grid, target=target_w.position))
                        self.register_behavior(m)
                    continue
                oracle.attack(target_w)
                continue

            if beam_on:
                oracle(AbilityId.BEHAVIOR_PULSARBEAMOFF)
                continue
            harass_pos = self._oracle_harass_target(oracle, enemy_aa)
            m = CombatManeuver()
            m.add(PathUnitToTarget(unit=oracle, grid=air_grid, target=harass_pos))
            self.register_behavior(m)

    def _micro_high_templars(self, forces: Units) -> None:
        """Cast Psionic Storm on dense enemy clusters and keep High Templars safe behind army."""
        hts = [
            u
            for u in self.units(UnitID.HIGHTEMPLAR).ready
            if not u.is_using_ability(
                {AbilityId.MORPH_ARCHON, AbilityId.ARCHON_WARP_TARGET}
            )
        ]
        if not hts:
            return
        has_storm = UpgradeId.PSISTORMTECH in self.state.upgrades
        active_storms: list[Point2] = [
            pos
            for eff in self.state.effects
            if eff.id == EffectId.PSISTORMPERSISTENT
            for pos in eff.positions
        ]
        enemies = self.enemy_units.filter(
            lambda u: not u.is_memory
            and not u.is_hallucination
            and u.type_id not in ALL_STRUCTURES
            and u.type_id not in WORKER_TYPES
            and u.type_id not in COMMON_UNIT_IGNORE_TYPES
        )
        anchor = (
            forces.center.towards(self.start_location, 4.5)
            if forces
            else self.start_location
        )
        for ht in hts:
            if has_storm and ht.energy >= 75 and enemies:
                in_cast = enemies.closer_than(12.0, ht)
                best_pos: Optional[Point2] = None
                best_score = 0.0
                for cand in in_cast:
                    if any(cand.distance_to(sp) < 2.6 for sp in active_storms):
                        continue
                    score = sum(
                        1.5
                        if (
                            e.is_biological
                            or e.type_id
                            in (UnitID.MEDIVAC, UnitID.BANSHEE, UnitID.LOCUSTMP)
                        )
                        else 1.0
                        for e in in_cast
                        if e.distance_to(cand) <= 1.8
                    )
                    if score > best_score:
                        best_score = score
                        best_pos = cand.position
                if best_pos is not None and best_score >= 2.5:
                    ht(AbilityId.PSISTORM_PSISTORM, best_pos)
                    active_storms.append(best_pos)
                    continue
            if ht.energy >= 50 and enemies:
                fb_targets = [
                    e
                    for e in enemies.closer_than(10.0, ht)
                    if getattr(e, "energy", 0)
                    >= (60 if e.type_id in (UnitID.RAVEN, UnitID.MEDIVAC) else 75)
                ]
                if fb_targets:
                    best_fb = max(fb_targets, key=lambda e: e.energy)
                    ht(AbilityId.FEEDBACK_FEEDBACK, best_fb)
                    continue
            close_threats = (
                [
                    e
                    for e in enemies
                    if e.distance_to(ht)
                    < (13.5 if e.type_id == UnitID.SIEGETANKSIEGED else 6.5)
                ]
                if enemies
                else []
            )
            if close_threats:
                nearest = min(close_threats, key=lambda e: e.distance_to(ht))
                ht.move(ht.position.towards(nearest.position, -3.5))
            elif ht.distance_to(anchor) > 4.0:
                ht.move(anchor)

    def _micro_sentries(self, forces: Units) -> None:
        """Cast Guardian Shield when ranged combat begins and keep Sentries safe behind army."""
        sentries = self.units(UnitID.SENTRY).ready
        if not sentries:
            return
        enemies = self.enemy_units.filter(
            lambda u: not u.is_memory
            and not u.is_hallucination
            and u.type_id not in ALL_STRUCTURES
            and u.type_id not in WORKER_TYPES
            and u.type_id not in COMMON_UNIT_IGNORE_TYPES
        )
        anchor = (
            forces.center.towards(self.start_location, 3.0)
            if forces
            else self.start_location
        )
        shield_active = any(
            s.has_buff(BuffId.GUARDIANSHIELD) for s in sentries
        )
        for sentry in sentries:
            if (
                not shield_active
                and sentry.energy >= 75
                and enemies
                and forces
                and enemies.closest_distance_to(sentry) <= 9.5
                and sum(1 for f in forces if f.distance_to(sentry) <= 6.0) >= 3
            ):
                sentry(AbilityId.GUARDIANSHIELD_GUARDIANSHIELD)
                shield_active = True
                continue
            close_threats = [
                e for e in enemies if e.distance_to(sentry) < 6.0
            ] if enemies else []
            if close_threats:
                nearest = min(close_threats, key=lambda e: e.distance_to(sentry))
                sentry.move(sentry.position.towards(nearest.position, -3.0))
            elif sentry.distance_to(anchor) > 3.5:
                sentry.move(anchor)

    def _stage_or_retreat_forces(
        self, forces: Units, enemy_army: Units
    ) -> None:
        """Stage at front Nexus (or inside Main on 1 base) while firing on retreat."""
        ready_th = self.townhalls.ready
        if len(ready_th) >= 2 and not self._emergency:
            front_th = min(
                ready_th, key=lambda th: th.distance_to(self.game_info.map_center)
            )
            rally = front_th.position.towards(self.game_info.map_center, 6.0)
        else:
            ramp_back = (
                4.5
                if self._fortified_static_supply(
                    self.main_base_ramp.bottom_center, 22.0
                )
                >= 3.0
                else 2.5
            )
            cand = self.main_base_ramp.top_center.towards(
                self.start_location, ramp_back
            )
            rally = (
                cand
                if self.in_pathing_grid(cand)
                else self.start_location.towards(
                    self.main_base_ramp.top_center, 6.0
                )
            )

        grid: np.ndarray = self.mediator.get_ground_grid
        air_grid: np.ndarray = self.mediator.get_air_grid
        attackable_enemy = enemy_army.filter(
            lambda u: not (u.is_cloaked or u.is_burrowed) or u.is_revealed
        )
        robo_forces = forces.of_type(
            {UnitID.IMMORTAL, UnitID.COLOSSUS, UnitID.ARCHON}
        )
        rear_robo = (
            max(robo_forces, key=lambda r: r.distance_to(rally))
            if robo_forces
            else None
        )
        if rear_robo is not None and rear_robo.distance_to(rally) <= 14.0:
            rear_robo = None

        for unit in forces:
            maneuver = CombatManeuver()
            has_action = False
            if attackable_enemy and (
                in_range := cy_in_attack_range(unit, attackable_enemy)
            ):
                caps_r = [u for u in in_range if u.type_id in CAPITAL_AIR_TYPES]
                targets = (
                    [min(caps_r, key=lambda u: u.health + u.shield)]
                    if caps_r
                    else in_range
                )
                self._try_prismatic_alignment(unit, targets)
                maneuver.add(ShootTargetInRange(unit=unit, targets=targets))
                has_action = True

            dest_rally = rally
            if (
                rear_robo is not None
                and unit.type_id in (UnitID.STALKER, UnitID.ZEALOT)
                and unit.distance_to(rally) + 6.0 < rear_robo.distance_to(rally)
                and unit.distance_to(rear_robo) < 18.0
            ):
                dest_rally = rear_robo.position.towards(rally, 4.0)
            if unit.distance_to(dest_rally) > 8.0:
                maneuver.add(
                    PathUnitToTarget(
                        unit=unit,
                        grid=air_grid if unit.is_flying else grid,
                        target=dest_rally,
                    )
                )
                maneuver.add(AMove(unit=unit, target=dest_rally))
                has_action = True
            if has_action:
                self.register_behavior(maneuver)

    def _try_peel_aligned_voidrays(
        self,
        unit: Unit,
        attackable_units: Units,
        forces: Units,
        grid: np.ndarray,
        maneuver: CombatManeuver,
    ) -> bool:
        """Disengage armored units from Prismatic-Aligned Void Rays in open field."""
        if not (unit.is_armored and attackable_units):
            return False
        aligned_vrs = attackable_units.filter(
            lambda u: u.type_id == UnitID.VOIDRAY
            and u.has_buff(BuffId.VOIDRAYSWARMDAMAGEBOOST)
            and u.distance_to(unit) < 8.5
        )
        if not (
            aligned_vrs
            and forces(UnitID.STALKER).amount < 3 * len(aligned_vrs)
            and not any(
                any(v.distance_to(th) < 22.0 for th in self.townhalls)
                or any(v.distance_to(s) < 9.5 for s in self.structures.ready)
                for v in aligned_vrs
            )
            and not any(
                unit.distance_to(b) < 7.0 and b.energy >= 20
                for b in self.structures(UnitID.SHIELDBATTERY).ready
            )
        ):
            return False
        safe = self.mediator.find_closest_safe_spot(
            from_pos=unit.position, grid=grid
        )
        if self._can_blink(unit) and aligned_vrs.closest_distance_to(unit) < 6.5:
            self._queue_blink(unit, unit.position.towards(safe, 8.0), maneuver)
        else:
            maneuver.add(KeepUnitSafe(unit=unit, grid=grid))
        self.register_behavior(maneuver)
        return True

    def _shoot_best_in_range(
        self,
        unit: Unit,
        attackable_units: Units,
        all_close: Units,
        maneuver: CombatManeuver,
    ) -> bool:
        """Queue highest-priority weapon shot in range; returns `in_range_unit`."""
        in_range = cy_in_attack_range(unit, attackable_units)
        if not in_range:
            if close_in_range := cy_in_attack_range(unit, all_close):
                maneuver.add(ShootTargetInRange(unit=unit, targets=close_in_range))
            return False

        if combat := [u for u in in_range if u.type_id not in WORKER_TYPES]:
            in_range = combat

        uid = unit.type_id
        if uid == UnitID.TEMPEST:
            free_spawns = {
                UnitID.LOCUSTMP,
                UnitID.LOCUSTMPFLYING,
                UnitID.BROODLING,
                UnitID.INTERCEPTOR,
            }
            if non_free := [u for u in in_range if u.type_id not in free_spawns]:
                in_range = non_free
            elif all_close:
                key_structs = cy_in_attack_range(
                    unit,
                    all_close.filter(
                        lambda s: s.type_id
                        in (
                            UnitID.HATCHERY,
                            UnitID.LAIR,
                            UnitID.HIVE,
                            UnitID.SPINECRAWLER,
                            UnitID.SPORECRAWLER,
                            UnitID.PHOTONCANNON,
                            UnitID.BUNKER,
                            UnitID.PLANETARYFORTRESS,
                            UnitID.NEXUS,
                            UnitID.COMMANDCENTER,
                            UnitID.ORBITALCOMMAND,
                        )
                    ),
                )
                if key_structs:
                    maneuver.add(
                        ShootTargetInRange(unit=unit, targets=key_structs)
                    )
                    return True
        caps = [u for u in in_range if u.type_id in CAPITAL_AIR_TYPES]
        siege = (
            [u for u in in_range if u.type_id in SIEGE_PRIORITY_TYPES]
            if (
                not caps
                and uid
                in (UnitID.IMMORTAL, UnitID.STALKER, UnitID.VOIDRAY, UnitID.TEMPEST)
            )
            else []
        )
        air_sup = (
            [u for u in in_range if u.type_id in KEY_AIR_SUPPORT_TYPES]
            if (
                not caps
                and not siege
                and uid
                in (UnitID.STALKER, UnitID.VOIDRAY, UnitID.TEMPEST, UnitID.PHOENIX)
            )
            else []
        )
        if caps:
            targets = [min(caps, key=lambda u: u.health + u.shield)]
        elif siege:
            targets = [min(siege, key=lambda u: u.health + u.shield)]
        elif air_sup:
            targets = [
                min(
                    air_sup,
                    key=lambda u: (
                        0 if u.type_id in HIGH_PRIORITY_AIR_SUPPORT else 1,
                        u.health + u.shield,
                    ),
                )
            ]
        elif uid == UnitID.ARCHON and (
            bio := [u for u in in_range if u.is_biological]
        ):
            targets = bio
        elif uid == UnitID.IMMORTAL and (
            arm := [u for u in in_range if u.is_armored]
        ):
            targets = arm
        elif uid == UnitID.STALKER and (
            reapers := [u for u in in_range if u.type_id == UnitID.REAPER]
        ):
            targets = [min(reapers, key=lambda u: u.health)]
        else:
            targets = in_range

        self._try_prismatic_alignment(unit, targets)
        maneuver.add(ShootTargetInRange(unit=unit, targets=targets))
        return True

    def _filter_reachable_units(
        self,
        unit: Unit,
        attackable_units: Units,
        target: Point2,
        defending_home: bool,
        threatening_static: list[Unit],
    ) -> Units:
        """Filter attackable enemy units that `unit` can safely reach and engage."""
        wep_range = max(unit.ground_range, unit.air_range)
        reachable = attackable_units.filter(
            lambda u: (
                unit.can_attack_air if u.is_flying else unit.can_attack_ground
            )
            and (
                u.distance_to(unit) <= wep_range + unit.radius + u.radius + 0.5
                or (
                    (
                        not defending_home
                        or u.distance_to(target) <= 16.0
                        or any(u.distance_to(th) <= 22.0 for th in self.townhalls)
                    )
                    and not (
                        u.type_id in (UnitID.HELLION, UnitID.REAPER)
                        and u.distance_to(target) > 24.0
                        and all(u.distance_to(th) > 24.0 for th in self.townhalls)
                    )
                    and (
                        not threatening_static
                        or all(
                            u.position.towards(
                                unit.position,
                                min(
                                    u.distance_to(unit),
                                    wep_range + unit.radius + u.radius - 0.2,
                                ),
                            ).distance_to(rs)
                            >= 8.9
                            for rs in threatening_static
                        )
                    )
                )
            )
            and (
                (not u.is_flying)
                or unit.is_flying
                or u.distance_to(unit)
                <= unit.air_range + unit.radius + u.radius + 0.5
                or self._ground_engage_pos(
                    u.position,
                    unit.position,
                    max(unit.air_range + unit.radius + u.radius - 0.35, 1.5),
                )
                is not None
            )
        )
        combat_reachable = reachable.filter(lambda u: u.type_id not in WORKER_TYPES)
        return combat_reachable if combat_reachable else reachable

    def _filter_close_structures(
        self,
        unit: Unit,
        all_close: Units,
        forces: Units,
        target: Point2,
        defending_home: bool,
        threatening_static: list[Unit],
    ) -> Units:
        """Filter nearby enemy structures safe for `unit` to attack."""
        wep_range = max(unit.ground_range, unit.air_range)
        ready_cannons = (
            [
                s
                for s in all_close
                if s.build_progress >= 1.0
                and s.type_id
                in (UnitID.PHOTONCANNON, UnitID.BUNKER, UnitID.PLANETARYFORTRESS)
            ]
            if (
                unit.type_id == UnitID.ZEALOT
                and UpgradeId.CHARGE not in self.state.upgrades
                and len(forces) < 8
            )
            else []
        )
        return all_close.filter(
            lambda u: u.type_id in ALL_STRUCTURES
            and u.type_id != UnitID.AUTOTURRET
            and (
                not defending_home
                or u.distance_to(target) <= 18.0
                or any(u.distance_to(th) <= 24.0 for th in self.townhalls)
            )
            and (unit.can_attack_air if u.is_flying else unit.can_attack_ground)
            and all(u.distance_to(rc) > 7.5 for rc in ready_cannons)
            and (
                not threatening_static
                or u.distance_to(unit) <= wep_range + unit.radius + u.radius + 0.3
                or all(
                    u.position.towards(
                        unit.position,
                        min(
                            u.distance_to(unit),
                            wep_range + unit.radius + u.radius - 0.2,
                        ),
                    ).distance_to(rs)
                    >= 8.9
                    for rs in threatening_static
                )
            )
        )

    def _select_engagement_target(
        self,
        unit: Unit,
        reachable_units: Units,
        structures_close: Units,
        only_enemy_units: Units,
    ) -> Optional[Unit]:
        """Choose best engagement target from reachable enemy units or structures."""
        if not reachable_units:
            return (
                cy_pick_enemy_target(structures_close) if structures_close else None
            )
        uid = unit.type_id
        caps = (
            [
                u
                for u in reachable_units
                if u.type_id in CAPITAL_AIR_TYPES
                and (
                    unit.is_flying
                    or u.distance_to(unit) <= 8.5
                    or sum(
                        1
                        for e in only_enemy_units
                        if e.type_id
                        in (UnitID.SIEGETANKSIEGED, UnitID.LURKERMPBURROWED)
                        and e.distance_to(u) < 12.5
                    )
                    < 2
                )
            ]
            if uid in (UnitID.STALKER, UnitID.VOIDRAY, UnitID.TEMPEST)
            else []
        )
        if caps:
            return min(caps, key=lambda u: u.health + u.shield)
        if uid == UnitID.STALKER:
            raiders = [
                u
                for u in reachable_units
                if u.type_id in (UnitID.VOIDRAY, UnitID.BANSHEE, UnitID.ORACLE)
                and any(u.distance_to(th) < 24.0 for th in self.townhalls)
            ]
            if raiders:
                return min(raiders, key=lambda u: u.health + u.shield)
        if uid == UnitID.ARCHON:
            if bio := [u for u in reachable_units if u.is_biological]:
                return min(bio, key=lambda u: u.distance_to(unit))
        return cy_pick_enemy_target(reachable_units)

    def _handle_no_reachable_target(
        self,
        unit: Unit,
        only_enemy_units: Units,
        unrevealed_threats: Units,
        threatening_static: list[Unit],
        target: Point2,
        grid: np.ndarray,
        clean_grid: np.ndarray,
        maneuver: CombatManeuver,
    ) -> None:
        """Keep `unit` safe or advance cleanly when nearby enemies aren't reachable."""
        exposed_to_air = not unit.can_attack_air and any(
            u.is_flying
            and (
                u.can_attack_ground or u.type_id in (UnitID.BANSHEE, UnitID.ORACLE)
            )
            and u.distance_to(unit) < 8.5
            for u in only_enemy_units
        )
        exposed_to_aa = unit.type_id == UnitID.PHOENIX and any(
            u.can_attack_air
            and u.distance_to(unit) < max(u.air_range, 6.0) + 3.0
            for u in only_enemy_units
        )
        if (
            exposed_to_air
            or exposed_to_aa
            or (
                unrevealed_threats
                and unrevealed_threats.closest_distance_to(unit) < 8.0
            )
            or (unit.shield_percentage < 0.15 and unit.health_percentage < 0.75)
        ):
            maneuver.add(KeepUnitSafe(unit=unit, grid=grid))
            return
        safe_dest = target
        if threatening_static and any(
            target.distance_to(rs) < 9.0 for rs in threatening_static
        ):
            safe_dest = (
                self.main_base_ramp.top_center.towards(self.start_location, 3.0)
                if len(self.townhalls.ready) <= 1
                else self.start_location
            )
        maneuver.add(PathUnitToTarget(unit=unit, grid=clean_grid, target=safe_dest))
        if safe_dest == target:
            maneuver.add(AMove(unit=unit, target=safe_dest))

    def _apply_hold_leash(
        self,
        unit: Unit,
        enemy_target: Unit,
        hold_pos: Point2,
        hold_height: float,
        in_range_unit: bool,
        grid: np.ndarray,
        maneuver: CombatManeuver,
    ) -> bool:
        """Enforce defensive ramp/plateau leash when `hold_pos` is active."""
        unit_h = self.get_terrain_height(unit.position)
        enemy_h = self.get_terrain_height(enemy_target.position)
        if unit.distance_to(hold_pos) > 5.5 or unit_h < hold_height - 4.0:
            maneuver.add(PathUnitToTarget(unit=unit, grid=grid, target=hold_pos))
            self.register_behavior(maneuver)
            return True
        if (
            not enemy_target.is_flying and enemy_h < hold_height - 4.0
        ) or enemy_target.distance_to(hold_pos) > 8.5:
            if unit.shield_percentage < 0.2:
                maneuver.add(KeepUnitSafe(unit=unit, grid=grid))
            elif unit.distance_to(hold_pos) > 3.0:
                maneuver.add(
                    PathUnitToTarget(unit=unit, grid=grid, target=hold_pos)
                )
            elif in_range_unit:
                maneuver.add(KeepUnitSafe(unit=unit, grid=grid))
            self.register_behavior(maneuver)
            return True
        return False

    def _find_offensive_blink_pos(
        self,
        unit: Unit,
        enemy_target: Unit,
        hold_pos: Optional[Point2],
        is_shredded: bool,
        is_locked_on: bool,
        only_enemy_units: Units,
        observers: Units,
        forces: Units,
    ) -> Optional[Point2]:
        """Return safe offensive Blink destination onto isolated siege/capital targets."""
        if not (
            self._can_blink(unit)
            and hold_pos is None
            and not is_shredded
            and not is_locked_on
            and unit.shield_percentage >= 0.65
            and (
                enemy_target.type_id in SIEGE_BLINK_TARGETS
                or (
                    enemy_target.type_id == UnitID.BATTLECRUISER
                    and enemy_target.health_percentage < 0.65
                )
            )
        ):
            return None
        dist = unit.distance_to(enemy_target)
        if not (6.5 <= dist <= 13.5):
            return None
        blink_pos = unit.position.towards(
            enemy_target.position, min(8.0, dist - 2.5)
        )
        if not self.in_pathing_grid(blink_pos):
            return None
        cloaked_near = any(
            (e.is_cloaked or e.is_burrowed)
            and e.type_id not in WIDOW_MINE_TYPES
            and e.distance_to(blink_pos) < 10.5
            for e in only_enemy_units
        )
        if cloaked_near and not any(
            obs.distance_to(blink_pos) < 10.0 for obs in observers
        ):
            return None
        ally_support = sum(1 for f in forces if f.distance_to(unit) < 9.0)
        sieged_tanks = sum(
            1
            for e in only_enemy_units
            if e.type_id == UnitID.SIEGETANKSIEGED
            and e.distance_to(blink_pos) < 13.5
        )
        if sieged_tanks >= 2 and ally_support < 4 * sieged_tanks:
            return None
        escorts = sum(
            1
            for e in only_enemy_units
            if e.tag != enemy_target.tag
            and e.type_id not in WORKER_TYPES
            and e.distance_to(blink_pos) < 6.5
        )
        if escorts >= 4 and ally_support <= escorts + 2:
            return None
        return blink_pos

    def _clamp_to_map(self, pos: Point2) -> Point2:
        """Clamp a retreat point strictly inside map bounds so pathfind never crashes."""
        gi = getattr(self, "game_info", None)
        if gi is None or getattr(gi, "map_size", None) is None:
            return pos
        w, h = gi.map_size.width, gi.map_size.height
        return Point2((max(2.0, min(w - 2.0, pos.x)), max(2.0, min(h - 2.0, pos.y))))

    def _maneuver_phoenix(
        self,
        unit: Unit,
        enemy_target: Unit,
        only_enemy_units: Units,
        is_locked_on: bool,
        air_grid: np.ndarray,
        maneuver: CombatManeuver,
    ) -> None:
        """Keep Phoenixes out of Viking/ground-AA range, hunt Banshees/Ravens, and lift Cyclones."""
        if is_locked_on:
            cyclones = only_enemy_units.of_type(UnitID.CYCLONE)
            away = (
                self._clamp_to_map(
                    unit.position.towards(cyclones.closest_to(unit).position, -10.0)
                )
                if cyclones
                else self.start_location
            )
            maneuver.add(PathUnitToTarget(unit=unit, grid=air_grid, target=away))
            return
        vikings = [
            e
            for e in only_enemy_units
            if e.type_id == UnitID.VIKINGFIGHTER and e.distance_to(unit) < 10.5
        ]
        ground_aa = [
            e
            for e in only_enemy_units
            if e.type_id in (UnitID.MARINE, UnitID.CYCLONE, UnitID.THOR, UnitID.WIDOWMINE)
            and e.distance_to(unit) < 8.5
        ]
        aa_structs = [
            s
            for s in self.enemy_structures
            if s.can_attack_air and s.build_progress >= 0.9 and s.distance_to(unit) < 9.0
        ]
        prey = [
            e
            for e in only_enemy_units
            if e.type_id
            in (
                UnitID.BANSHEE,
                UnitID.MEDIVAC,
                UnitID.RAVEN,
                UnitID.LIBERATOR,
                UnitID.ORACLE,
                UnitID.MUTALISK,
            )
            and (not e.is_cloaked or e.is_revealed)
            and e.distance_to(unit) < 16.0
        ]
        heavy_ground_aa = [
            e
            for e in ground_aa
            if e.type_id in (UnitID.CYCLONE, UnitID.THOR, UnitID.WIDOWMINE)
        ]
        too_much_aa = (
            bool(heavy_ground_aa)
            or bool(aa_structs)
            or len(ground_aa) >= 4
            or (bool(ground_aa) and (unit.shield_percentage < 0.35 or not prey))
        )
        if vikings or (
            too_much_aa
            and not any(p.distance_to(unit) <= 6.2 and p.health_percentage < 0.6 for p in prey)
        ):
            threats = vikings or heavy_ground_aa or ground_aa or aa_structs
            closest = min(threats, key=lambda e: e.distance_to(unit))
            away = self._clamp_to_map(unit.position.towards(closest.position, -6.5))
            maneuver.add(PathUnitToTarget(unit=unit, grid=air_grid, target=away))
            return
        if unit.energy >= 50 and not vikings and not ground_aa:
            lift_cands = [
                e
                for e in only_enemy_units
                if e.type_id in (UnitID.CYCLONE, UnitID.SIEGETANK, UnitID.IMMORTAL)
                and not e.is_flying
                and e.distance_to(unit) <= 5.5
            ]
            if lift_cands:
                unit(AbilityId.GRAVITONBEAM_GRAVITONBEAM, min(lift_cands, key=lambda e: e.distance_to(unit)))
                return
        if prey:
            best_prey = min(prey, key=lambda p: (p.health + p.shield, p.distance_to(unit)))
            if best_prey.type_id == UnitID.MUTALISK and unit.distance_to(best_prey) <= 5.5:
                maneuver.add(StutterUnitBack(unit=unit, target=best_prey, grid=air_grid))
            elif unit.distance_to(best_prey) <= 7.0:
                maneuver.add(AttackTarget(unit=unit, target=best_prey))
            else:
                maneuver.add(PathUnitToTarget(unit=unit, grid=air_grid, target=best_prey.position))
            return
        maneuver.add(KeepUnitSafe(unit=unit, grid=air_grid))

    def _maneuver_tempest(
        self,
        unit: Unit,
        enemy_target: Unit,
        own_range: float,
        in_range_unit: bool,
        air_grid: np.ndarray,
        maneuver: CombatManeuver,
    ) -> bool:
        """Keep Tempests outside Viking/AA threat range and pure-kite during 2.36s cooldown."""
        aa_threats = [
            e
            for e in self.enemy_units
            if e.can_attack_air
            and not e.is_memory
            and e.distance_to(unit) < max(e.air_range, 7.0) + 3.2
        ] + [
            s
            for s in self.enemy_structures
            if s.can_attack_air
            and s.build_progress >= 0.9
            and s.distance_to(unit) < max(s.air_range, 7.0) + 2.5
        ]
        if aa_threats:
            closest_aa = min(aa_threats, key=lambda e: e.distance_to(unit))
            if unit.weapon_cooldown > 0 or closest_aa.type_id == UnitID.VIKINGFIGHTER:
                away = self._clamp_to_map(
                    unit.position.towards(closest_aa.position, -6.0)
                )
                maneuver.add(PathUnitToTarget(unit=unit, grid=air_grid, target=away))
            else:
                maneuver.add(
                    StutterUnitBack(unit=unit, target=closest_aa, grid=air_grid)
                )
            return True
        return (
            in_range_unit
            or unit.distance_to(enemy_target)
            <= own_range + unit.radius + enemy_target.radius
        )

    def _maneuver_ranged_combat(
        self,
        unit: Unit,
        enemy_target: Unit,
        in_range_unit: bool,
        target: Point2,
        grid: np.ndarray,
        clean_grid: np.ndarray,
        air_grid: np.ndarray,
        maneuver: CombatManeuver,
        under_siege_tank: bool = False,
    ) -> None:
        """Stutter-step or path ranged ground/air units onto `enemy_target`."""
        own_range = (
            unit.air_range if enemy_target.is_flying else unit.ground_range
        )
        enemy_range = (
            enemy_target.air_range if unit.is_flying else enemy_target.ground_range
        )
        if unit.type_id == UnitID.CARRIER:
            if unit.distance_to(enemy_target) <= 8.0:
                maneuver.add(AttackTarget(unit=unit, target=enemy_target))
            else:
                maneuver.add(
                    PathUnitToTarget(
                        unit=unit, grid=air_grid, target=enemy_target.position
                    )
                )
            return
        if unit.type_id == UnitID.TEMPEST:
            if self._maneuver_tempest(
                unit, enemy_target, own_range, in_range_unit, air_grid, maneuver
            ):
                return
        if (
            enemy_target.type_id
            in (
                UnitID.PLANETARYFORTRESS,
                UnitID.PHOTONCANNON,
                UnitID.BUNKER,
                UnitID.SPINECRAWLER,
                UnitID.SPORECRAWLER,
            )
            and unit.distance_to(enemy_target)
            <= own_range + unit.radius + enemy_target.radius
        ):
            return
        if (
            in_range_unit
            and (not under_siege_tank or unit.type_id == UnitID.COLOSSUS)
            and enemy_target.type_id not in ALL_STRUCTURES
            and (
                enemy_target.type_id != UnitID.BATTLECRUISER
                or unit.type_id == UnitID.TEMPEST
            )
            and 0.0 < enemy_range <= own_range + 0.5
        ):
            maneuver.add(
                StutterUnitBack(
                    unit=unit,
                    target=enemy_target,
                    grid=air_grid if unit.is_flying else grid,
                )
            )
            return
        if not in_range_unit and enemy_target.is_flying and not unit.is_flying:
            flyer_dest = self._ground_engage_pos(
                enemy_target.position,
                unit.position,
                max(unit.air_range + unit.radius + enemy_target.radius - 0.35, 1.5),
            )
            if flyer_dest is None:
                maneuver.add(
                    PathUnitToTarget(unit=unit, grid=clean_grid, target=target)
                )
            elif (
                flyer_dest != enemy_target.position
                or abs(
                    self.get_terrain_height(unit.position)
                    - self.get_terrain_height(flyer_dest)
                )
                > 4.0
            ):
                maneuver.add(
                    PathUnitToTarget(unit=unit, grid=clean_grid, target=flyer_dest)
                )
                maneuver.add(AMove(unit=unit, target=flyer_dest))
            else:
                maneuver.add(StutterUnitForward(unit=unit, target=enemy_target))
            return
        if not in_range_unit and (
            abs(
                self.get_terrain_height(unit.position)
                - self.get_terrain_height(enemy_target.position)
            )
            > 4.0
            or not self.in_pathing_grid(enemy_target.position)
        ):
            ramp_dest = (
                enemy_target.position
                if self.in_pathing_grid(enemy_target.position)
                else target
            )
            maneuver.add(
                PathUnitToTarget(unit=unit, grid=clean_grid, target=ramp_dest)
            )
            return
        maneuver.add(StutterUnitForward(unit=unit, target=enemy_target))

    def _maneuver_zealot(
        self,
        unit: Unit,
        enemy_target: Unit,
        only_enemy_units: Units,
        unrevealed_threats: Units,
        forces: Units,
        grid: np.ndarray,
        maneuver: CombatManeuver,
    ) -> None:
        """Steer Zealots away from unrevealed Lurkers and sync with Robo vs Sieged Tanks."""
        lurker_blind = unrevealed_threats and any(
            t.type_id == UnitID.LURKERMPBURROWED
            and (t.distance_to(unit) < 10.5 or t.distance_to(enemy_target) < 9.5)
            for t in unrevealed_threats
        )
        if lurker_blind:
            maneuver.add(KeepUnitSafe(unit=unit, grid=grid))
            return
        if unit.distance_to(enemy_target) > 11.0 and (
            robo_allies := forces.of_type({UnitID.COLOSSUS, UnitID.IMMORTAL})
        ):
            sieged_near = sum(
                1
                for e in only_enemy_units
                if e.type_id == UnitID.SIEGETANKSIEGED
                and e.distance_to(enemy_target) < 12.0
            )
            front_robo = cy_closest_to(enemy_target.position, robo_allies)
            if (
                sieged_near >= 2
                and front_robo.distance_to(enemy_target) > 16.0
                and unit.distance_to(front_robo) > 8.0
                and unit.distance_to(enemy_target) + 4.0
                < front_robo.distance_to(enemy_target)
            ):
                maneuver.add(
                    PathUnitToTarget(
                        unit=unit,
                        grid=grid,
                        target=front_robo.position.towards(
                            enemy_target.position, 4.0
                        ),
                    )
                )
                return
        if enemy_target.type_id == UnitID.CYCLONE and unit.distance_to(enemy_target) > 4.5:
            other_ground = [
                e
                for e in only_enemy_units
                if not e.is_flying
                and e.type_id != UnitID.CYCLONE
                and e.distance_to(unit) < 8.5
            ]
            if other_ground:
                maneuver.add(
                    AMove(
                        unit=unit,
                        target=min(other_ground, key=lambda e: e.distance_to(unit)).position,
                    )
                )
                return
            if UpgradeId.CHARGE not in self.state.upgrades and unit.distance_to(enemy_target) > 6.5:
                maneuver.add(KeepUnitSafe(unit=unit, grid=grid))
                return
        maneuver.add(AMove(unit=unit, target=enemy_target.position))

    def _retreat_to_battery(
        self, unit: Unit, grid: np.ndarray, maneuver: CombatManeuver
    ) -> bool:
        """Pull a low-shield ground unit into a nearby energized Shield Battery."""
        near_bats = [
            b
            for b in self.structures(UnitID.SHIELDBATTERY).ready
            if b.energy >= 10 and b.distance_to(unit) < 16.0
        ]
        if not near_bats:
            return False
        bat = min(near_bats, key=lambda b: b.distance_to(unit))
        if unit.distance_to(bat) <= 4.5:
            return False
        maneuver.add(PathUnitToTarget(unit=unit, grid=grid, target=bat.position))
        return True

    def _maneuver_locked_on(
        self,
        unit: Unit,
        only_enemy_units: Units,
        forces: Units,
        grid: np.ndarray,
        air_grid: np.ndarray,
        maneuver: CombatManeuver,
    ) -> bool:
        """Break Cyclone Lock-On via Warp Prism pickup, Battery retreat, or tether flee."""
        prisms = self.units(UnitID.WARPPRISM).ready
        if not unit.is_flying and prisms and unit.type_id != UnitID.COLOSSUS:
            near_p = prisms.closest_to(unit)
            if near_p.distance_to(unit) <= 10.0:
                maneuver.add(PathUnitToTarget(unit=unit, grid=grid, target=near_p.position))
                return True
        if not unit.is_flying and self._retreat_to_battery(unit, grid, maneuver):
            return True
        cyclones = only_enemy_units.of_type(UnitID.CYCLONE)
        closest_cyc = cyclones.closest_to(unit) if cyclones else None
        if (
            closest_cyc is None
            or unit.distance_to(closest_cyc) >= 7.0
            or unit.shield_percentage < 0.70
            or len(forces) < 4
        ):
            away = (
                unit.position.towards(closest_cyc.position, -10.0)
                if closest_cyc is not None
                else self.start_location
            )
            if not unit.is_flying and not self.in_pathing_grid(away):
                away = self.start_location
            maneuver.add(
                PathUnitToTarget(
                    unit=unit, grid=air_grid if unit.is_flying else grid, target=away
                )
            )
            return True
        return False

    def _screen_tempests_vs_siege(
        self,
        unit: Unit,
        only_enemy_units: Units,
        forces: Units,
        grid: np.ndarray,
        maneuver: CombatManeuver,
    ) -> bool:
        """Hold ground army under our Tempests at 14.8 range vs >=3 Sieged Tanks."""
        if unit.is_flying:
            return False
        sieged = [e for e in only_enemy_units if e.type_id == UnitID.SIEGETANKSIEGED]
        if len(sieged) < 3:
            return False
        near_tempests = [
            f
            for f in forces
            if f.type_id == UnitID.TEMPEST and f.distance_to(unit) < 22.0
        ]
        if len(near_tempests) < 2:
            return False
        non_tank_close = any(
            e.type_id != UnitID.SIEGETANKSIEGED
            and e.type_id not in WORKER_TYPES
            and e.distance_to(unit) < 9.5
            for e in only_enemy_units
        )
        if non_tank_close:
            return False
        closest_tank = min(sieged, key=lambda e: e.distance_to(unit))
        if closest_tank.distance_to(unit) > 15.5:
            return False
        maneuver.add(ShootTargetInRange(unit=unit, targets=only_enemy_units))
        screen_pos = self._clamp_to_map(
            closest_tank.position.towards(unit.position, 14.8)
        )
        maneuver.add(PathUnitToTarget(unit=unit, grid=grid, target=screen_pos))
        return True

    def _maneuver_engaged_unit(
        self,
        unit: Unit,
        enemy_target: Unit,
        in_range_unit: bool,
        only_enemy_units: Units,
        unrevealed_threats: Units,
        observers: Units,
        forces: Units,
        target: Point2,
        hold_pos: Optional[Point2],
        grid: np.ndarray,
        clean_grid: np.ndarray,
        air_grid: np.ndarray,
        maneuver: CombatManeuver,
    ) -> None:
        """Dispatch per-unit combat movement (Zealot, Archon, VoidRay, Blink, Lock-On, ranged)."""
        is_shredded = unit.has_buff(BuffId.RAVENSHREDDERMISSILEARMORREDUCTION)
        is_locked_on = unit.has_buff(BuffId.LOCKON)
        uid = unit.type_id

        if uid == UnitID.ZEALOT:
            self._maneuver_zealot(
                unit,
                enemy_target,
                only_enemy_units,
                unrevealed_threats,
                forces,
                grid,
                maneuver,
            )
            return
        if uid == UnitID.ARCHON:
            maneuver.add(
                KeepUnitSafe(unit=unit, grid=grid)
                if (unit.shield_percentage < 0.08 and len(forces) >= 3)
                else StutterUnitForward(unit=unit, target=enemy_target)
            )
            return
        if uid == UnitID.PHOENIX:
            self._maneuver_phoenix(
                unit, enemy_target, only_enemy_units, is_locked_on, air_grid, maneuver
            )
            return
        if uid == UnitID.VOIDRAY:
            retreat_vr = (
                unit.shield_percentage < 0.15 and unit.health_percentage < 0.65
            ) or is_locked_on
            maneuver.add(
                KeepUnitSafe(unit=unit, grid=air_grid)
                if retreat_vr
                else AMove(unit=unit, target=enemy_target.position)
            )
            return

        if self._can_blink(unit) and (
            is_locked_on or unit.shield_percentage < (0.55 if is_shredded else 0.3)
        ):
            safe = self.mediator.find_closest_safe_spot(
                from_pos=unit.position, grid=grid
            )
            self._queue_blink(unit, unit.position.towards(safe, 8.0), maneuver)
            return
        if blink_pos := self._find_offensive_blink_pos(
            unit,
            enemy_target,
            hold_pos,
            is_shredded,
            is_locked_on,
            only_enemy_units,
            observers,
            forces,
        ):
            self._queue_blink(unit, blink_pos, maneuver)
            return
        if is_locked_on and self._maneuver_locked_on(
            unit, only_enemy_units, forces, grid, air_grid, maneuver
        ):
            return
        under_siege_tank = not unit.is_flying and any(
            e.type_id == UnitID.SIEGETANKSIEGED and e.distance_to(unit) <= 13.5
            for e in only_enemy_units
        )
        bat_thresh = 0.65 if (not self._commenced_attack and self.time < 300.0) else 0.35
        if not unit.is_flying and unit.shield_percentage < bat_thresh and not under_siege_tank and self._retreat_to_battery(unit, grid, maneuver):
            return
        if (
            unit.shield_percentage < 0.1
            and unit.health_percentage < 0.75
            and (not under_siege_tank or uid == UnitID.COLOSSUS)
        ) or (is_shredded and unit.shield_percentage < 0.7):
            maneuver.add(KeepUnitSafe(unit=unit, grid=grid))
            return
        if self._screen_tempests_vs_siege(
            unit, only_enemy_units, forces, grid, maneuver
        ):
            return

        self._maneuver_ranged_combat(
            unit,
            enemy_target,
            in_range_unit,
            target,
            grid,
            clean_grid,
            air_grid,
            maneuver,
            under_siege_tank=under_siege_tank,
        )

    def _march_with_cohesion(
        self,
        unit: Unit,
        forces: Units,
        target: Point2,
        hold_pos: Optional[Point2],
        front_robo: Optional[Unit],
        escort_obs: Optional[Unit],
        grid: np.ndarray,
        air_grid: np.ndarray,
        maneuver: CombatManeuver,
    ) -> None:
        """Advance unengaged units toward `target` while maintaining deathball cohesion."""
        move_target, uid = target, unit.type_id
        if uid in (UnitID.VOIDRAY, UnitID.TEMPEST) and (
            ground_forces := forces.filter(lambda f: not f.is_flying)
        ):
            front_ground = cy_closest_to(target, ground_forces)
            if (
                unit.distance_to(target) + 4.0 < front_ground.distance_to(target)
                and unit.distance_to(front_ground) > 7.0
            ):
                move_target = front_ground.position.towards(target, 2.0)
        elif (
            hold_pos is None
            and uid in (UnitID.IMMORTAL, UnitID.COLOSSUS, UnitID.ARCHON)
            and (
                aa_forces := forces.of_type(
                    {UnitID.STALKER, UnitID.VOIDRAY, UnitID.TEMPEST}
                )
            )
        ):
            front_aa = cy_closest_to(target, aa_forces)
            nearest_aa = cy_closest_to(unit.position, aa_forces)
            if (
                unit.distance_to(target) + 6.0 < front_aa.distance_to(target)
                and unit.distance_to(nearest_aa) > 10.0
            ):
                move_target = nearest_aa.position
        elif (
            front_robo is not None
            and uid in (UnitID.STALKER, UnitID.ZEALOT, UnitID.PHOENIX, UnitID.TEMPEST)
            and unit.distance_to(target) + (6.0 if unit.is_flying else 8.0)
            < front_robo.distance_to(target)
            and unit.distance_to(front_robo) > (8.0 if unit.is_flying else 10.0)
        ):
            move_target = front_robo.position.towards(
                target, 1.0 if unit.is_flying else 4.0
            )
        elif (
            escort_obs is not None
            and uid in (UnitID.STALKER, UnitID.ZEALOT)
            and unit.distance_to(target) + 10.0 < escort_obs.distance_to(target)
            and 12.0 < unit.distance_to(escort_obs) < 35.0
        ):
            move_target = escort_obs.position.towards(target, 6.0)

        maneuver.add(
            PathUnitToTarget(
                unit=unit,
                grid=air_grid if unit.is_flying else grid,
                target=move_target,
            )
        )
        maneuver.add(AMove(unit=unit, target=move_target))

    def _threatening_static_for(
        self, unit: Unit, outside_ready_static: list[Unit]
    ) -> list[Unit]:
        """Return ready enemy static defenses that `unit` should not walk into."""
        res = (
            [
                rs
                for rs in outside_ready_static
                if (
                    rs.type_id in (UnitID.PHOTONCANNON, UnitID.BUNKER)
                    if unit.is_flying
                    else True
                )
            ]
            if (outside_ready_static and unit.type_id != UnitID.TEMPEST)
            else []
        )
        has_long_range = (
            self.supply_used < 160
            and self.units.of_type({UnitID.TEMPEST, UnitID.CARRIER}).ready.amount >= 3
        )
        if (
            (not self._commenced_attack or has_long_range)
            and not unit.is_flying
            and unit.ground_range < 8.0
        ):
            spines = [
                s
                for s in self.enemy_structures
                if s.build_progress >= 0.9
                and s.type_id == UnitID.SPINECRAWLER
                and s.distance_to(self.start_location) > 18.0
            ]
            extra = list(spines) if len(spines) >= 3 else []
            extra.extend(
                s
                for s in self.enemy_structures
                if s.build_progress >= 0.9
                and s.type_id == UnitID.PLANETARYFORTRESS
                and s.distance_to(self.start_location) > 18.0
            )
            if extra:
                res = list({s.tag: s for s in (*res, *extra)}.values())
        return res

    def _early_air_or_cloak_safety(
        self,
        unit: Unit,
        observers: Units,
        grid: np.ndarray,
        air_grid: np.ndarray,
        maneuver: CombatManeuver,
    ) -> bool:
        """Keep Phoenixes clear of Vikings and pull blind ground units away from Cloaked Banshees."""
        if unit.type_id == UnitID.PHOENIX:
            if unit.has_buff(BuffId.LOCKON):
                cycs = [e for e in self.enemy_units if not e.is_memory and e.type_id == UnitID.CYCLONE]
                away = (
                    self._clamp_to_map(unit.position.towards(cycs[0].position, -12.0))
                    if cycs
                    else self.start_location
                )
                maneuver.add(PathUnitToTarget(unit=unit, grid=air_grid, target=away))
                return True
            aa_bad = [
                e
                for e in self.enemy_units
                if not e.is_memory
                and (
                    (e.type_id == UnitID.VIKINGFIGHTER and e.distance_to(unit) < 12.0)
                    or (e.type_id == UnitID.CYCLONE and e.distance_to(unit) < 9.5)
                )
            ]
            if aa_bad:
                closest = min(aa_bad, key=lambda e: e.distance_to(unit))
                away = self._clamp_to_map(unit.position.towards(closest.position, -7.0))
                maneuver.add(PathUnitToTarget(unit=unit, grid=air_grid, target=away))
                return True
        elif unit.type_id == UnitID.TEMPEST:
            viks = [
                e
                for e in self.enemy_units
                if not e.is_memory
                and (
                    (e.type_id == UnitID.VIKINGFIGHTER and e.distance_to(unit) < 12.5)
                    or (
                        e.type_id in (UnitID.CYCLONE, UnitID.THOR, UnitID.BATTLECRUISER)
                        and e.distance_to(unit) < 10.5
                    )
                )
            ]
            if viks and (unit.weapon_cooldown > 0 or unit.shield_percentage < 0.55):
                closest = min(viks, key=lambda e: e.distance_to(unit))
                away = self._clamp_to_map(unit.position.towards(closest.position, -7.5))
                maneuver.add(PathUnitToTarget(unit=unit, grid=air_grid, target=away))
                return True
        elif unit.type_id in (UnitID.STALKER, UnitID.ZEALOT, UnitID.SENTRY):
            blind_banshees = [
                e
                for e in self.enemy_units
                if not e.is_memory
                and e.type_id == UnitID.BANSHEE
                and e.is_cloaked
                and not e.is_revealed
                and e.distance_to(unit) < 8.5
                and not any(obs.distance_to(e) < 10.5 for obs in observers)
            ]
            if blind_banshees:
                dest = (
                    observers.closest_to(unit).position
                    if observers
                    else self.start_location
                )
                maneuver.add(PathUnitToTarget(unit=unit, grid=grid, target=dest))
                return True
        return False

    def _step_unit_micro(
        self,
        unit: Unit,
        all_close: Units,
        forces: Units,
        observers: Units,
        target: Point2,
        hold_pos: Optional[Point2],
        hold_height: float,
        defending_home: bool,
        outside_ready_static: list[Unit],
        front_robo: Optional[Unit],
        escort_obs: Optional[Unit],
        grid: np.ndarray,
        clean_grid: np.ndarray,
        air_grid: np.ndarray,
    ) -> None:
        """Execute one combat step for `unit`."""
        maneuver = CombatManeuver()
        if self._early_air_or_cloak_safety(unit, observers, grid, air_grid, maneuver):
            self.register_behavior(maneuver)
            return
        if not all_close:
            self._march_with_cohesion(
                unit,
                forces,
                target,
                hold_pos,
                front_robo,
                escort_obs,
                grid,
                air_grid,
                maneuver,
            )
            self.register_behavior(maneuver)
            return

        only_enemy_units = all_close.filter(
            lambda u: u.type_id not in ALL_STRUCTURES or u.type_id == UnitID.AUTOTURRET
        )
        attackable_units = only_enemy_units.filter(
            lambda u: not (u.is_cloaked or u.is_burrowed) or u.is_revealed
        )
        if self._try_peel_aligned_voidrays(
            unit, attackable_units, forces, grid, maneuver
        ):
            return

        in_range_unit = self._shoot_best_in_range(
            unit, attackable_units, all_close, maneuver
        )
        threatening_static = self._threatening_static_for(
            unit, outside_ready_static
        )
        reachable_units = self._filter_reachable_units(
            unit, attackable_units, target, defending_home, threatening_static
        )
        structures_close = self._filter_close_structures(
            unit, all_close, forces, target, defending_home, threatening_static
        )
        enemy_target = self._select_engagement_target(
            unit, reachable_units, structures_close, only_enemy_units
        )
        unrevealed_threats = only_enemy_units.filter(
            lambda u: (u.is_cloaked or u.is_burrowed) and not u.is_revealed
        )
        if enemy_target is None:
            self._handle_no_reachable_target(
                unit,
                only_enemy_units,
                unrevealed_threats,
                threatening_static,
                target,
                grid,
                clean_grid,
                maneuver,
            )
            self.register_behavior(maneuver)
            return
        if hold_pos is not None and self._apply_hold_leash(
            unit, enemy_target, hold_pos, hold_height, in_range_unit, grid, maneuver
        ):
            return

        self._maneuver_engaged_unit(
            unit,
            enemy_target,
            in_range_unit,
            only_enemy_units,
            unrevealed_threats,
            observers,
            forces,
            target,
            hold_pos,
            grid,
            clean_grid,
            air_grid,
            maneuver,
        )
        self.register_behavior(maneuver)

    def _micro(
        self,
        forces: Units,
        target: Point2,
        hold_pos: Optional[Point2] = None,
    ) -> None:
        """Prepare shared spatial context and step per-unit combat micro."""
        defending_home = bool(self._home_threat()) and any(
            target.distance_to(th) < 35.0 for th in self.townhalls
        )
        near_enemy: dict[int, Units] = self.mediator.get_units_in_range(
            start_points=forces,
            distances=15,
            query_tree=UnitTreeQueryType.AllEnemy,
            return_as_dict=True,
        )
        grid: np.ndarray = self.mediator.get_ground_grid
        clean_grid: np.ndarray = self.mediator.get_cached_ground_grid
        air_grid: np.ndarray = self.mediator.get_air_grid
        hold_height = (
            self.get_terrain_height(hold_pos) if hold_pos is not None else 0.0
        )
        robo_units = forces.of_type(
            {UnitID.COLOSSUS, UnitID.IMMORTAL, UnitID.ARCHON}
        )
        front_robo = (
            cy_closest_to(target, robo_units)
            if (hold_pos is None and robo_units)
            else None
        )
        observers = self.units(UnitID.OBSERVER)
        escort_obs = (
            cy_closest_to(target, observers)
            if (
                hold_pos is None
                and self._need_detection
                and self._commenced_attack
                and observers
            )
            else None
        )
        outside_ready_static = (
            [
                s
                for s in self.enemy_structures
                if s.build_progress >= 0.9
                and s.type_id in STATIC_DEFENSE_WEIGHTS
                and all(s.distance_to(th) > 15.0 for th in self.townhalls)
                and all(
                    s.distance_to(own_s) > 8.2 for own_s in self.structures.ready
                )
            ]
            if not self._commenced_attack
            else []
        )

        for unit in forces:
            all_close = near_enemy[unit.tag].filter(
                lambda u: not u.is_memory
                and not u.is_hallucination
                and u.type_id not in COMMON_UNIT_IGNORE_TYPES
            )
            self._step_unit_micro(
                unit,
                all_close,
                forces,
                observers,
                target,
                hold_pos,
                hold_height,
                defending_home,
                outside_ready_static,
                front_robo,
                escort_obs,
                grid,
                clean_grid,
                air_grid,
            )

    def _dispatch_home_phoenix_interceptors(self, forces: Units) -> Units:
        """Peel Phoenixes to intercept visible Banshees raiding our bases."""
        phxs = forces(UnitID.PHOENIX)
        if not phxs or not self.townhalls:
            return forces
        home_banshees = [
            e
            for e in self.enemy_units(UnitID.BANSHEE)
            if not e.is_memory
            and any(e.distance_to(th) < 32.0 for th in self.townhalls)
        ]
        if not home_banshees:
            return forces
        target_b = min(
            home_banshees,
            key=lambda b: min(b.distance_to(th) for th in self.townhalls),
        )
        self._micro(phxs, target=target_b.position)
        phx_tags = {p.tag for p in phxs}
        return forces.filter(lambda u: u.tag not in phx_tags)

    def _dispatch_chargelot_runby(self, forces: Units) -> Units:
        """Peel a 4-Chargelot harass squad to raid undefended enemy expansions."""
        if (
            UpgradeId.CHARGE not in self.state.upgrades
            or self._emergency
            or self._serious_home_threat()
            or len(self.townhalls) < 3
        ):
            self._runby_tags.clear()
            return forces
        zealots = forces(UnitID.ZEALOT)
        live_tags = {z.tag for z in zealots}
        self._runby_tags &= live_tags
        if not self._runby_tags and len(zealots) >= 6:
            # Pick the 3 Zealots closest to enemy start for the runby
            picked = sorted(
                zealots, key=lambda z: z.distance_to(self.enemy_start_locations[0])
            )[:3]
            self._runby_tags = {z.tag for z in picked}
        if not self._runby_tags:
            return forces
        enemy_ths = self.enemy_structures.of_type(
            {
                UnitID.COMMANDCENTER,
                UnitID.ORBITALCOMMAND,
                UnitID.NEXUS,
                UnitID.HATCHERY,
                UnitID.LAIR,
                UnitID.HIVE,
            }
        )
        enemy_combat = [
            u
            for u in self.enemy_units
            if not u.is_memory
            and u.type_id not in WORKER_TYPES
            and u.type_id not in COMMON_UNIT_IGNORE_TYPES
        ]
        if enemy_ths:
            soft_ths = [
                th
                for th in enemy_ths
                if not any(
                    e.type_id in (UnitID.SIEGETANK, UnitID.SIEGETANKSIEGED)
                    and e.distance_to(th) < 14.0
                    for e in enemy_combat
                )
            ]
            pool = soft_ths or list(enemy_ths)
            runby_target = min(
                pool,
                key=lambda th: (
                    sum(1 for e in enemy_combat if e.distance_to(th) < 14.0),
                    0 if th.distance_to(self.enemy_start_locations[0]) > 10.0 else 1,
                    th.distance_to(self.enemy_start_locations[0]),
                ),
            ).position
        else:
            runby_target = self.enemy_start_locations[0]
        grid = self.mediator.get_ground_grid
        for z in zealots:
            if z.tag in self._runby_tags:
                near_workers = [
                    w
                    for w in self.enemy_units
                    if not w.is_memory
                    and w.type_id in WORKER_TYPES
                    and w.distance_to(z) < 10.0
                ]
                if near_workers:
                    z.attack(min(near_workers, key=lambda w: z.distance_to(w)))
                elif z.distance_to(runby_target) > 10.0:
                    maneuver = CombatManeuver()
                    maneuver.add(PathUnitToTarget(unit=z, grid=grid, target=runby_target))
                    maneuver.add(AMove(unit=z, target=runby_target))
                    self.register_behavior(maneuver)
                else:
                    z.attack(runby_target)
        return forces.filter(lambda u: u.tag not in self._runby_tags)

    def _dispatch_cleanup_scouts(
        self, forces: Units, main_target: Point2
    ) -> Units:
        """When hunting hidden buildings, peel 3 fast units to sweep distinct expansions."""
        if (
            self.enemy_structures
            or self.time < 360.0
            or len(forces) < 12
        ):
            return forces
        unseen_exps = [
            p
            for p in self.expansion_locations_list
            if not self.is_visible(p) and p.distance_to(main_target) > 12.0
        ]
        if not unseen_exps:
            return forces
        fast = [
            u
            for u in forces
            if u.type_id in (UnitID.STALKER, UnitID.ZEALOT)
        ]
        if len(fast) < 6:
            return forces
        # Deterministic rotation every 15s so scouts fan out across unseen bases.
        offset = int(self.time // 15) % len(unseen_exps)
        rotated = unseen_exps[offset:] + unseen_exps[:offset]
        scout_tags: set[int] = set()
        for scout, dest in zip(fast[-3:], rotated[:3]):
            scout_tags.add(scout.tag)
            scout.attack(dest)
        return forces.filter(lambda u: u.tag not in scout_tags)

    def _micro_dark_templars(self, all_forces: Units) -> None:
        """Split Dark Templars to raid enemy mineral lines or slice undetected invaders."""
        dts = all_forces(UnitID.DARKTEMPLAR)
        if not dts:
            return
        det_types = {
            UnitID.RAVEN,
            UnitID.MISSILETURRET,
            UnitID.OBSERVER,
            UnitID.OVERSEER,
            UnitID.PHOTONCANNON,
            UnitID.SPORECRAWLER,
        }
        detectors = [
            u
            for u in list(self.enemy_units) + list(self.enemy_structures)
            if not u.is_memory and u.type_id in det_types
        ]
        enemy_ths = sorted(
            self.enemy_structures.of_type(TOWNHALL_TYPES),
            key=lambda s: (
                0 if s.type_id != UnitID.PLANETARYFORTRESS else 1,
                -s.distance_to(self.enemy_start_locations[0]),
            ),
        )
        targets: list[Point2] = [s.position for s in enemy_ths]
        if self.mediator.get_enemy_nat not in targets:
            targets.append(self.mediator.get_enemy_nat)
        if self.enemy_start_locations[0] not in targets:
            targets.append(self.enemy_start_locations[0])
        grid = self.mediator.get_ground_grid
        home_ground = [
            u
            for u in self.enemy_units
            if not u.is_memory
            and not u.is_flying
            and u.type_id not in WORKER_TYPES
            and any(u.distance_to(th) < 24.0 for th in self.townhalls)
        ]
        for idx, dt in enumerate(dts):
            near_det = [d for d in detectors if d.distance_to(dt) < 11.5]
            near_ground = [
                u
                for u in self.enemy_units
                if not u.is_memory and not u.is_flying and u.distance_to(dt) < 12.0
            ]
            if near_det and (near_ground or dt.shield_percentage < 0.75):
                closest_det = min(near_det, key=lambda d: d.distance_to(dt))
                dt.move(dt.position.towards(closest_det.position, -6.0))
                continue
            if self._serious_home_threat() and home_ground:
                tgt = min(home_ground, key=lambda u: u.distance_to(dt))
                if not any(d.distance_to(tgt) < 11.0 for d in detectors):
                    dt.attack(tgt)
                    continue
            workers = [u for u in near_ground if u.type_id in WORKER_TYPES]
            if workers:
                dt.attack(min(workers, key=lambda w: w.distance_to(dt)))
                continue
            combat = [
                u for u in near_ground if u.type_id not in COMMON_UNIT_IGNORE_TYPES
            ]
            if combat:
                dt.attack(min(combat, key=lambda e: e.distance_to(dt)))
                continue
            dest = targets[idx % len(targets)]
            near_structs = [
                s
                for s in self.enemy_structures
                if not s.is_memory and s.distance_to(dt) < 10.0
            ]
            if near_structs and dt.distance_to(dest) < 14.0:
                dt.attack(min(near_structs, key=lambda s: s.distance_to(dt)))
            else:
                maneuver = CombatManeuver()
                maneuver.add(PathUnitToTarget(unit=dt, grid=grid, target=dest))
                maneuver.add(AMove(unit=dt, target=dest))
                self.register_behavior(maneuver)
