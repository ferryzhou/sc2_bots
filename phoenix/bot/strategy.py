"""Macro-strategy decisions: composition, base pacing, engage geometry, and attack state."""

from typing import Optional

from ares.consts import (
    ALL_STRUCTURES,
    LOSS_CLOSE_OR_WORSE,
    TIE_OR_BETTER,
    WORKER_TYPES,
)
from cython_extensions import cy_closest_to
from sc2.data import Race
from sc2.ids.buff_id import BuffId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.ids.upgrade_id import UpgradeId
from sc2.position import Point2
from sc2.unit import Unit
from sc2.units import Units

from bot.consts import (
    AIR_TRIGGER,
    ARMORED_TRIGGER,
    ARMY_COMP,
    CAPITAL_AIR_COMP,
    CAPITAL_AIR_TYPES,
    CHARGELOT_AA_COMP,
    CHARGELOT_CAPITAL_AIR_COMP,
    CHARGELOT_COLOSSUS_COMP,
    CHARGELOT_GROUND_COLOSSUS_COMP,
    CHARGELOT_GROUND_IMMORTAL_COMP,
    CHARGELOT_GROUND_MIXED_COMP,
    CHARGELOT_IMMORTAL_COMP,
    CHARGELOT_LATE_COMP,
    CHARGELOT_MIXED_COMP,
    COLOSSUS_COMP,
    COMMON_UNIT_IGNORE_TYPES,
    HEAVY_SIEGE_TYPES,
    IMMORTAL_COMP,
    LATE_COMP,
    LIGHT_TRIGGER,
    MIXED_ROBO_COMP,
    TOWNHALL_TYPES,
)


class StrategyMixin:
    """Army composition, expansion pacing, base selection, and attack/regroup decisions."""

    def _production_base(self) -> Point2:
        """Return a live, safe base location for macro building placement."""
        ready_th = self.townhalls.ready
        if not ready_th:
            return self.start_location
        if ready_th.closer_than(10.0, self.start_location):
            if len(ready_th) == 1:
                return self.start_location
            enemy_ground_in_main = self.enemy_units.filter(
                lambda u: u.type_id not in WORKER_TYPES
                and u.type_id not in COMMON_UNIT_IGNORE_TYPES
                and not u.is_flying
                and not u.is_memory
                and u.distance_to(self.start_location) < 18.0
            )
            main_pylons = self.structures(UnitID.PYLON).ready.closer_than(
                22.0, self.start_location
            )
            main_has_space = (
                self.structures.closer_than(22.0, self.start_location).amount < 14
                or self._has_psionic_3x3_slot(self.start_location, True)
                or self.mediator.request_building_placement(
                    base_location=self.start_location,
                    structure_type=UnitID.PYLON,
                    within_psionic_matrix=False,
                    reserve_placement=False,
                    production=True,
                )
                is not None
            )
            if (
                self.get_total_supply(enemy_ground_in_main) < 10.0
                and bool(main_pylons)
                and main_has_space
            ):
                return self.start_location
        enemy_combat = self.enemy_units.filter(
            lambda u: u.type_id not in WORKER_TYPES
            and u.type_id not in COMMON_UNIT_IGNORE_TYPES
            and not u.is_memory
        )
        if not enemy_combat:
            return ready_th.closest_to(self.start_location).position
        return max(
            ready_th, key=lambda th: enemy_combat.closest_distance_to(th.position)
        ).position

    @property
    def attack_target(self) -> Point2:
        if self.enemy_structures:
            near_home = self.enemy_structures.filter(
                lambda s: any(s.distance_to(th) < 40.0 for th in self.townhalls)
            )
            if near_home:
                return cy_closest_to(self.start_location, near_home).position
            enemy_ths = self.enemy_structures.of_type(TOWNHALL_TYPES)
            if enemy_ths:
                return cy_closest_to(self.start_location, enemy_ths).position
            return cy_closest_to(
                self.enemy_start_locations[0], self.enemy_structures
            ).position
        if self.time < 240.0:
            return self.enemy_start_locations[0]
        if self.is_visible(self.current_base_target):
            self.current_base_target = next(self.expansions_generator)
        return self.current_base_target

    def _desired_bases(self, army_supply: float) -> int:
        """Healthy target Nexus count based on clock, workers, enemy expansion, and army."""
        target = 2 if (self.time >= 160.0 or self.supply_workers >= 18) else 1
        safe_for_third = (
            self._enemy_has_expanded or self.time >= 285.0 or army_supply >= 20.0
        )
        w = self.supply_workers
        pvp_third_safe = (
            self.enemy_race != Race.Protoss
            or self._unit_total(UnitID.IMMORTAL) >= 2
            or army_supply >= 22.0
            or self.time >= 330.0
        )
        if (
            safe_for_third
            and pvp_third_safe
            and self._gate_total() >= 3
            and (
                (self.time >= 270.0 and w >= 32 and army_supply >= 12.0)
                or (self.time >= 315.0 and w >= 36 and army_supply >= 8.0)
            )
        ):
            target = 3
        if (self.time >= 450.0 and w >= 54 and army_supply >= 52.0) or (
            self.time >= 540.0 and w >= 58 and army_supply >= 36.0
        ):
            target = 4
        if self.time >= 600.0 and w >= 66 and army_supply >= 28.0:
            target = 5
        if self.time >= 480.0 and w >= 54 and army_supply >= 20.0:
            healthy_ths = sum(
                1
                for th in self.townhalls.ready
                if self.mineral_field.closer_than(10.0, th).amount >= 4
            )
            if healthy_ths < 3:
                target = max(target, min(6, len(self.townhalls) + 1))
        return target

    def _choose_army_comp(self) -> dict[UnitID, dict]:
        """Reactive composition matching scouted enemy ground/air/splash mix."""
        armored, light = self._enemy_armored_light_supply()
        air = self._enemy_air_supply()
        enemy_dict = self.mediator.get_enemy_army_dict
        capital_air = sum(
            self.calculate_supply_cost(u.type_id)
            for units in enemy_dict.values()
            for u in units
            if u.type_id in CAPITAL_AIR_TYPES and not u.is_hallucination
        )
        voidray_supply = sum(
            self.calculate_supply_cost(u.type_id)
            for units in enemy_dict.values()
            for u in units
            if u.type_id == UnitID.VOIDRAY and not u.is_hallucination
        )
        has_charge = UpgradeId.CHARGE in self.state.upgrades
        ground = armored + light
        if self._needs_capital_air_transition(enemy_dict, capital_air, ground):
            self._seen_capital_air = True
        swarmhosts = len(enemy_dict[UnitID.SWARMHOSTMP]) + len(
            enemy_dict[UnitID.SWARMHOSTBURROWEDMP]
        )
        if self._seen_capital_air or voidray_supply >= 12.0:
            return (
                CHARGELOT_CAPITAL_AIR_COMP
                if (has_charge and ground >= 8.0 and swarmhosts < 2)
                else CAPITAL_AIR_COMP
            )

        own_aa = (
            2.0 * self._unit_total(UnitID.STALKER)
            + 3.0 * self._unit_total(UnitID.PHOENIX)
            + 4.0 * self._unit_total(UnitID.VOIDRAY)
            + 5.0 * self._unit_total(UnitID.TEMPEST)
            + 6.0 * self._unit_total(UnitID.CARRIER)
            + 4.0 * self.units(UnitID.ARCHON).amount
        )
        air_raiders = (
            len(enemy_dict[UnitID.BANSHEE])
            + len(enemy_dict[UnitID.ORACLE])
            + len(enemy_dict[UnitID.MUTALISK])
        )
        need_more_aa = ground < 8.0 or own_aa < 2.2 * air
        if (
            (air >= AIR_TRIGGER and air > max(armored, light) and need_more_aa)
            or (air >= 9.0 and air >= 0.75 * max(armored, light) and need_more_aa)
            or (air >= 16.0 and air >= 0.5 * ground and need_more_aa)
            or (air >= 6.0 and own_aa < 1.5 * air)
            or (air_raiders >= 2 and own_aa < 1.8 * max(air, 6.0))
        ):
            if len(enemy_dict[UnitID.ULTRALISK]) >= 1 or (
                armored >= 12.0 and own_aa >= 1.5 * air
            ):
                return (
                    CHARGELOT_IMMORTAL_COMP if has_charge else IMMORTAL_COMP
                )
            return (
                CHARGELOT_AA_COMP if (has_charge and ground >= 10.0) else ARMY_COMP
            )

        enemy_colossi = len(enemy_dict[UnitID.COLOSSUS])
        enemy_archons = len(enemy_dict[UnitID.ARCHON])
        low_air = air < 6.0 and enemy_colossi < 2 and enemy_archons < 2
        proactive_colossus = self._proactive_colossus_timing(armored, light)
        want_splash_colossus = proactive_colossus or (
            self.time >= 420.0
            and len(self.townhalls.ready) >= 3
            and self._unit_total(UnitID.IMMORTAL) >= 4
            and (enemy_colossi >= 1 or enemy_archons >= 2)
        )

        if (
            len(enemy_dict[UnitID.CYCLONE]) >= 4
            and len(enemy_dict[UnitID.MARINE]) < 12
        ):
            return CHARGELOT_IMMORTAL_COMP if has_charge else IMMORTAL_COMP

        if armored >= ARMORED_TRIGGER and light >= LIGHT_TRIGGER:
            if not has_charge:
                return MIXED_ROBO_COMP
            return CHARGELOT_GROUND_MIXED_COMP if low_air else CHARGELOT_MIXED_COMP
        if armored >= ARMORED_TRIGGER and armored >= light:
            if want_splash_colossus:
                return CHARGELOT_MIXED_COMP if has_charge else MIXED_ROBO_COMP
            if not has_charge:
                return IMMORTAL_COMP
            return (
                CHARGELOT_GROUND_IMMORTAL_COMP
                if low_air
                else CHARGELOT_IMMORTAL_COMP
            )
        if light >= LIGHT_TRIGGER and light > armored:
            if not has_charge:
                return COLOSSUS_COMP
            return (
                CHARGELOT_GROUND_COLOSSUS_COMP
                if low_air
                else CHARGELOT_COLOSSUS_COMP
            )
        if proactive_colossus:
            return CHARGELOT_MIXED_COMP if has_charge else MIXED_ROBO_COMP
        if enemy_archons >= 2:
            if want_splash_colossus:
                return CHARGELOT_MIXED_COMP if has_charge else MIXED_ROBO_COMP
            return CHARGELOT_IMMORTAL_COMP if has_charge else IMMORTAL_COMP
        if (
            self.time > 300.0
            and len(self.townhalls) >= 2
            and self.supply_workers >= 32
            and self.vespene > 275
        ):
            if (
                self.time >= 450.0
                and len(self.townhalls) >= 3
                and self.units(UnitID.IMMORTAL).amount >= 3
                and self.vespene > 400
            ):
                return CHARGELOT_LATE_COMP if has_charge else LATE_COMP
            return CHARGELOT_IMMORTAL_COMP if has_charge else IMMORTAL_COMP
        return ARMY_COMP

    def _proactive_colossus_timing(self, armored: float, light: float) -> bool:
        """Start RoboticsBay/Colossus early vs PvT Bio and 3-base PvZ."""
        air = self._enemy_air_supply()
        if (
            not self.structures(UnitID.ROBOTICSFACILITY).ready
            or self._unit_total(UnitID.COLOSSUS) >= 2
            or (air >= 6.0 and air > armored + light)
        ):
            return False
        if (
            self.enemy_race == Race.Terran
            and len(self.townhalls) >= 2
            and (
                (self.time >= 270.0 and light >= 4.0)
                or (self.time >= 300.0 and len(self.townhalls) >= 3 and air < 12.0)
                or (self.time >= 330.0 and (armored >= 6.0 or air < 12.0))
            )
        ):
            return True
        return (
            self.enemy_race in (Race.Zerg, Race.Random)
            and self.time >= 310.0
            and len(self.townhalls) >= 3
            and (
                light >= 5.0
                or armored >= 8.0
                or (self.time >= 330.0 and self._enemy_air_supply() < 12.0)
            )
        )

    def _needs_capital_air_transition(
        self, enemy_dict: dict, capital_air: float, ground: float = 0.0
    ) -> bool:
        """True when capital air, Swarm Hosts, or mass Lurkers warrant Stargate/Tempest."""
        lurkers = len(enemy_dict[UnitID.LURKERMP]) + len(
            enemy_dict[UnitID.LURKERMPBURROWED]
        )
        swarmhosts = len(enemy_dict[UnitID.SWARMHOSTMP]) + len(
            enemy_dict[UnitID.SWARMHOSTBURROWEDMP]
        )
        locusts = len(enemy_dict[UnitID.LOCUSTMP]) + len(
            enemy_dict[UnitID.LOCUSTMPFLYING]
        )
        return (
            capital_air >= 6.0
            or swarmhosts >= 1
            or locusts >= 4
            or (
                len(self.townhalls) >= 3
                and (lurkers >= 3 or (lurkers >= 2 and self.time >= 540.0))
            )
            or (
                ground < 24.0
                and any(
                    s.type_id in (UnitID.FUSIONCORE, UnitID.FLEETBEACON)
                    for s in self.enemy_structures
                )
            )
        )

    def _ground_engage_pos(
        self, flyer_pos: Point2, ref_pos: Point2, max_range: float = 6.8
    ) -> Optional[Point2]:
        """Return pathable ground tile within `max_range` of `flyer_pos` on `ref_pos` plateau."""
        ref_h = self.get_terrain_height(ref_pos)
        flyer_pathable = self.in_pathing_grid(flyer_pos)
        if flyer_pathable and abs(self.get_terrain_height(flyer_pos) - ref_h) <= 4.0:
            return flyer_pos

        anchors = [ref_pos] + [
            th.position for th in self.townhalls if th.distance_to(flyer_pos) < 26.0
        ]
        same_level: list[Point2] = []
        any_level: list[Point2] = []
        steps = [
            d
            for d in (2.0, 3.5, 4.8, 5.8, 6.4, max_range)
            if d <= max_range + 1e-6
        ]
        for anc in anchors:
            dist_anc = flyer_pos.distance_to(anc)
            if dist_anc < 0.5:
                continue
            for d in steps:
                if d <= dist_anc + 2.0:
                    cand = flyer_pos.towards(anc, d)
                    if self.in_pathing_grid(cand):
                        bucket = (
                            same_level
                            if abs(self.get_terrain_height(cand) - ref_h) <= 4.0
                            else any_level
                        )
                        bucket.append(cand)

        if not same_level:
            radii = (
                (min(max_range, 5.2), max_range) if max_range > 5.3 else (max_range,)
            )
            dirs = (
                (1.0, 0.0),
                (-1.0, 0.0),
                (0.0, 1.0),
                (0.0, -1.0),
                (0.707, 0.707),
                (0.707, -0.707),
                (-0.707, 0.707),
                (-0.707, -0.707),
            )
            map_w, map_h = (
                self.game_info.map_size.width,
                self.game_info.map_size.height,
            )
            for r in radii:
                for ux, uy in dirs:
                    cand = Point2((flyer_pos.x + ux * r, flyer_pos.y + uy * r))
                    if (
                        0 <= cand.x < map_w
                        and 0 <= cand.y < map_h
                        and self.in_pathing_grid(cand)
                    ):
                        bucket = (
                            same_level
                            if abs(self.get_terrain_height(cand) - ref_h) <= 4.0
                            else any_level
                        )
                        bucket.append(cand)

        if same_level:
            return min(same_level, key=lambda p: p.distance_to(ref_pos))
        if flyer_pathable:
            return flyer_pos
        return (
            min(any_level, key=lambda p: p.distance_to(ref_pos))
            if any_level
            else None
        )

    def _is_engageable_home_raider(self, u: Unit) -> bool:
        """Ignore enemy flyers parked in unreachable void space beyond weapon reach."""
        if not u.is_flying or self.units.of_type(
            {UnitID.VOIDRAY, UnitID.TEMPEST, UnitID.PHOENIX, UnitID.CARRIER}
        ):
            return True
        ref_pos = (
            self.townhalls.closest_to(u).position
            if self.townhalls
            else self.start_location
        )
        if (
            self._ground_engage_pos(u.position, ref_pos, 6.2 + u.radius * 0.4)
            is not None
        ):
            return True
        reach = max(u.ground_range, 6.0) + 1.0
        return any(u.distance_to(w) <= reach for w in self.workers) or any(
            u.distance_to(s) <= reach for s in self.structures
        )

    def _effective_attack_thresholds(self) -> tuple[float, float]:
        """Lanchester staging thresholds for 2-base hold and 3-4 base macro."""
        atk_sup, reg_sup = self._attack_at_supply, self._regroup_below_supply
        if self._unexpanded_two_base_hold and self.supply_used < 180:
            atk_sup = max(atk_sup, 38.0)
        elif self._enemy_has_expanded and self.supply_used < 180:
            if self.time >= 570.0 and len(self.townhalls) >= 4:
                atk_sup, reg_sup = max(atk_sup, 68.0), max(reg_sup, 34.0)
            elif self.time >= 480.0 and len(self.townhalls) >= 3:
                atk_sup, reg_sup = max(atk_sup, 46.0), max(reg_sup, 22.0)
            elif len(self.townhalls) >= 3:
                atk_sup, reg_sup = max(atk_sup, 38.0), max(reg_sup, 18.0)
        return atk_sup, reg_sup

    def _evaluate_push_hazards(
        self,
        forces: Units,
        forces_supply: float,
        enemy_army: Units,
        sim_enemy_army: Units,
        atk_pos: Point2,
    ) -> tuple[bool, bool, bool, bool, bool]:
        """Evaluate shredder armor debuff, cloak blindness, siege tanks, and static fortification."""
        shredded_cnt = sum(
            1
            for u in forces
            if u.has_buff(BuffId.RAVENSHREDDERMISSILEARMORREDUCTION)
        )
        army_shredded = bool(forces) and shredded_cnt >= max(
            4, int(0.35 * len(forces))
        )
        blind_to_cloak = False
        if forces and enemy_army:
            unrevealed_dps = [
                u
                for u in self._unrevealed_non_mine(enemy_army)
                if forces.closest_distance_to(u) < 10.0
            ]
            if unrevealed_dps:
                observers = self.units(UnitID.OBSERVER)
                blind_to_cloak = not any(
                    any(obs.distance_to(u) < 14.0 for obs in observers)
                    for u in unrevealed_dps
                )

        sim_sup = sum(self.calculate_supply_cost(u.type_id) for u in sim_enemy_army)
        vis_sup = sum(self.calculate_supply_cost(u.type_id) for u in enemy_army)
        shredded_retreat = (
            army_shredded
            and bool(enemy_army)
            and forces_supply < 1.8 * max(vis_sup, 1.0)
            and forces.closest_distance_to(enemy_army.center) > 10.0
        )
        heavy_siege = sum(
            1 for u in sim_enemy_army if u.type_id in HEAVY_SIEGE_TYPES
        )
        has_breakers = (
            forces_supply >= 56.0
            or (
                UpgradeId.CHARGE in self.state.upgrades
                and forces(UnitID.ZEALOT).amount >= 6
            )
            or (
                forces_supply >= 48.0
                and forces.of_type(
                    {UnitID.IMMORTAL, UnitID.COLOSSUS, UnitID.ARCHON}
                ).amount
                >= 3
            )
            or forces.of_type(
                {UnitID.VOIDRAY, UnitID.TEMPEST, UnitID.CARRIER}
            ).amount
            >= 2
        )
        enemy_dict = self.mediator.get_enemy_army_dict
        swarmhosts = len(enemy_dict[UnitID.SWARMHOSTMP]) + len(
            enemy_dict[UnitID.SWARMHOSTBURROWEDMP]
        )
        swarmhost_hold = (
            swarmhosts >= 2
            and forces.of_type({UnitID.CARRIER, UnitID.TEMPEST}).amount < 2
            and self.supply_used < 185
        )
        siege_hold = swarmhost_hold or (
            heavy_siege >= 2
            and not has_breakers
            and forces_supply < self._pressure_valve_supply
        )
        static_sup = self._fortified_static_supply(atk_pos, 18.0)
        bypass_static = (
            forces_supply >= self._pressure_valve_supply
            or self.supply_used >= 180
            or forces.of_type({UnitID.TEMPEST, UnitID.CARRIER}).amount >= 2
        )
        fort_hold = (
            static_sup >= 5.0
            and not bypass_static
            and forces_supply < 1.35 * (max(sim_sup, vis_sup) + static_sup)
        )
        fort_abort = (
            static_sup >= 6.0
            and not bypass_static
            and forces_supply < 0.95 * (vis_sup + static_sup)
        )
        return shredded_retreat, blind_to_cloak, siege_hold, fort_hold, fort_abort

    def _update_attack_decision(
        self,
        forces: Units,
        forces_supply: float,
        enemy_army: Units,
        atk_pos: Point2,
    ) -> None:
        """Update `self._commenced_attack` from combat sim and push-hazard gates."""
        sim_enemy_army: Units = self.mediator.get_all_enemy.filter(
            lambda u: u.type_id not in ALL_STRUCTURES
            and self._is_real_enemy_combat(u, allow_memory=True)
        )
        fight = (
            self.mediator.can_win_fight(
                own_units=forces,
                enemy_units=sim_enemy_army,
                workers_do_no_damage=True,
            )
            if (forces and sim_enemy_army)
            else None
        )
        (
            shredded_retreat,
            blind_to_cloak,
            siege_hold,
            fort_hold,
            fort_abort,
        ) = self._evaluate_push_hazards(
            forces, forces_supply, enemy_army, sim_enemy_army, atk_pos
        )
        eff_atk_sup, eff_reg_sup = self._effective_attack_thresholds()
        sim_enemy_sup = sum(
            self.calculate_supply_cost(u.type_id) for u in sim_enemy_army
        )
        known_heavy_siege = sum(
            1 for u in sim_enemy_army if u.type_id in HEAVY_SIEGE_TYPES
        )
        overwhelming_lead = (
            known_heavy_siege == 0
            and sim_enemy_sup >= 6.0
            and forces_supply >= 32.0
            and forces_supply >= 2.2 * sim_enemy_sup
            and (fight is None or fight in TIE_OR_BETTER)
        )
        dominant_push = (
            known_heavy_siege == 0
            and forces_supply >= 22.0
            and forces_supply >= 2.0 * max(sim_enemy_sup, 2.0)
        )

        if self._commenced_attack:
            if (
                (forces_supply < eff_reg_sup and not dominant_push)
                or (
                    fight is not None
                    and fight in LOSS_CLOSE_OR_WORSE
                    and forces_supply < self._pressure_valve_supply
                    and self.supply_used < 180
                )
                or shredded_retreat
                or (blind_to_cloak and forces_supply < self._pressure_valve_supply)
                or (siege_hold and bool(enemy_army))
                or fort_abort
            ):
                self._commenced_attack = False
        elif (
            not (shredded_retreat or blind_to_cloak or siege_hold or fort_hold)
            and (
                forces_supply >= eff_atk_sup
                or overwhelming_lead
                or self.supply_used >= 180
                or (
                    forces_supply >= 18.0
                    and not self._enemy_has_expanded
                    and self._won_the_hold()
                )
            )
            and (
                fight is None
                or fight in TIE_OR_BETTER
                or forces_supply >= self._pressure_valve_supply
            )
            and (not self._all_in_read or self._won_the_hold())
        ):
            self._commenced_attack = True
