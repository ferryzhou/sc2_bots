"""Unified priority budget allocator and decomposed Protoss macro planner."""

from ares.behaviors.macro import (
    AutoSupply,
    BuildWorkers,
    ExpansionController,
    GasBuildingController,
    Mining,
    ProductionController,
    ProtossStaticDefence,
    SpawnController,
    UpgradeController,
)
from ares.behaviors.macro.macro_plan import MacroPlan
from ares.consts import ID, TIME_ORDER_COMMENCED, WORKER_TYPES
from loguru import logger
from sc2.data import Race
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.ids.upgrade_id import UpgradeId
from sc2.position import Point2

from bot.consts import (
    ARMY_COMP,
    BUILD_ORDER_DEADLINE,
    BUILD_ORDER_SUPPLY_CAP,
    COMMON_UNIT_IGNORE_TYPES,
    DESIRED_UPGRADES,
    EMERGENCY_COMP,
    IMMORTAL_COMP,
    UPGRADES_AFTER,
    ZEALOT_IMMORTAL_COMP,
)

ZEALOT_DUMP_COMP: dict[UnitID, dict] = {
    UnitID.ZEALOT: {"proportion": 1.0, "priority": 0}
}


class MacroMixin:
    """Decomposed macro planner orchestrating supply, tech, economy, and gateways."""

    def _check_build_order_watchdog(self) -> None:
        """Force handoff from opening runner if stalled or breached in main."""
        if self.build_order_runner.build_completed:
            return
        cyber_stalled = (
            self.time >= 90.0
            and bool(self.structures(UnitID.GATEWAY).ready)
            and not self.structure_present_or_pending(UnitID.CYBERNETICSCORE)
            and (self.minerals >= 150 or self._emergency)
        )
        in_main_breach = any(
            s.distance_to(self.start_location) < 26.0
            and s.type_id in (UnitID.PHOTONCANNON, UnitID.BUNKER, UnitID.PYLON)
            for s in self.enemy_structures
        ) or (
            sum(
                1
                for u in self.enemy_units
                if not u.is_memory
                and u.type_id not in WORKER_TYPES
                and u.type_id not in COMMON_UNIT_IGNORE_TYPES
                and u.distance_to(self.start_location) < 24.0
            )
            >= 2
        )
        has_cyber = bool(self.structure_present_or_pending(UnitID.CYBERNETICSCORE))
        emergency_handoff = self._emergency and in_main_breach and has_cyber
        defense_stalled = (
            self._defense_opening
            and has_cyber
            and (self.time >= 115.0 or self.minerals >= 240)
        )
        if (
            self.time > BUILD_ORDER_DEADLINE
            or self.supply_used >= BUILD_ORDER_SUPPLY_CAP
            or cyber_stalled
            or emergency_handoff
            or defense_stalled
        ):
            logger.warning(
                f"{self.time_formatted} build-order watchdog: forcing "
                f"handoff to macro (t={self.time:.0f} supply={self.supply_used})"
            )
            self.build_order_runner.set_build_completed()

    def _select_macro_comp(
        self, enemy_cannons_near_home: bool
    ) -> dict[UnitID, dict]:
        """Select active army composition for emergency, all-in, or standard macro."""
        if not self._emergency:
            return ARMY_COMP if self._all_in_read else self._choose_army_comp()
        emerg_air = self._enemy_air_supply()
        emerg_armored = self._enemy_armored_light_supply()[0]
        emerg_stalkers = self._unit_total(UnitID.STALKER)
        enemy_dict = self.mediator.get_enemy_army_dict
        enemy_zealots = len(enemy_dict[UnitID.ZEALOT])
        enemy_marauders = len(enemy_dict[UnitID.MARAUDER])
        enemy_has_stargate = any(
            s.type_id in (UnitID.STARGATE, UnitID.FLEETBEACON)
            for s in self.enemy_structures
        )
        if (
            emerg_air >= 4.0 or (enemy_has_stargate and emerg_armored < 8.0)
        ) and (emerg_air >= emerg_armored or emerg_stalkers < 8):
            return ARMY_COMP
        if self.structures(UnitID.ROBOTICSFACILITY).ready and (
            emerg_armored >= 6.0
            or enemy_marauders >= 1
            or getattr(self.mediator, "get_enemy_marauder_rush", False)
            or enemy_cannons_near_home
        ):
            return IMMORTAL_COMP
        if (
            not self.structures(UnitID.CYBERNETICSCORE).ready
            and bool(self.structures(UnitID.GATEWAY).ready)
        ):
            return ZEALOT_DUMP_COMP
        if enemy_marauders >= 1 and self.time < 300.0 and emerg_air < 4.0:
            return ZEALOT_IMMORTAL_COMP
        prefer_stalker = (
            (self._defense_opening and enemy_marauders == 0)
            or (self.enemy_race == Race.Terran and enemy_marauders == 0)
            or (
                self.structures(UnitID.CYBERNETICSCORE).ready
                and (
                    enemy_cannons_near_home
                    or (
                        self.enemy_race == Race.Protoss
                        and enemy_zealots >= 2
                        and self.time < 300.0
                    )
                )
            )
        )
        return ARMY_COMP if prefer_stalker else self._emergency_comp

    def _need_emergency_robo(
        self,
        gates_total: int,
        emerg_army_supply: float,
        enemy_cannons_near_home: bool,
    ) -> bool:
        """True when an emergency hold needs its first RoboticsFacility."""
        if not (
            self._emergency
            and self.structures(UnitID.CYBERNETICSCORE).ready
            and not self.structures(UnitID.ROBOTICSFACILITY)
        ):
            return False
        enemy_dict = self.mediator.get_enemy_army_dict
        early_marauder_threat = (
            len(enemy_dict[UnitID.MARAUDER]) >= 1
            or (
                self.time < 210.0
                and any(
                    s.type_id == UnitID.BARRACKSTECHLAB
                    for s in self.enemy_structures
                )
            )
        )
        return (
            (self.time >= 180.0 and gates_total >= 4 and emerg_army_supply >= 8.0)
            or (
                early_marauder_threat
                and self.vespene >= 100
            )
            or (
                gates_total >= 2
                and emerg_army_supply >= 10.0
                and self.vespene >= 175
                and self._enemy_armored_light_supply()[0] >= 4.0
            )
            or (
                enemy_cannons_near_home
                and gates_total >= 2
                and emerg_army_supply >= 4.0
                and self.vespene >= 100
            )
            or (
                self.time >= 195.0
                and len(self.townhalls) >= 2
                and emerg_army_supply >= 4.0
                and self.enemy_race in (Race.Terran, Race.Protoss, Race.Random)
                and (
                    not self._serious_home_threat()
                    or (gates_total >= 2 and self.vespene >= 175)
                )
            )
        )

    def _plan_supply_and_pylons(
        self,
        macro_plan: MacroPlan,
        prod_base: Point2,
        need_urgent_3x3: bool,
        has_prod_3x3: bool,
        has_any_3x3: bool,
    ) -> None:
        """Add AutoSupply, extra midgame supply buffer Pylons, and 3x3 matrix Pylons."""
        pend_pylons = self.already_pending(UnitID.PYLON) + (
            1 if self.not_started_but_in_building_tracker(UnitID.PYLON) else 0
        )
        eff_supply_left = self.supply_left + 15 * self.already_pending(UnitID.NEXUS)
        if eff_supply_left < 10 and pend_pylons == 0:
            macro_plan.add(AutoSupply(base_location=prod_base))
        if (
            self.supply_cap < 200
            and self.supply_used >= 44
            and self.minerals >= 100
        ):
            bay_bonus = (
                2
                if (
                    self.structure_present_or_pending(UnitID.ROBOTICSBAY)
                    or self.structure_present_or_pending(UnitID.FLEETBEACON)
                )
                else 0
            )
            supply_buf = min(
                8,
                3
                + len(self.townhalls.ready)
                + bay_bonus,
            )
            if self.supply_left < supply_buf and pend_pylons == 0:
                pylon_base = (
                    prod_base
                    if pend_pylons == 0 or len(self.townhalls.ready) <= 1
                    else self.townhalls.ready.furthest_to(prod_base).position
                )
                self._queue_structure(
                    macro_plan, pylon_base, UnitID.PYLON, production=False
                )
        if pend_pylons == 0 and (
            (self.minerals >= 350 and not has_prod_3x3 and self.supply_left < 16)
            or (need_urgent_3x3 and self.minerals >= 100 and not has_any_3x3)
        ):
            self._queue_structure(
                macro_plan, prod_base, UnitID.PYLON, production=True
            )

    def _plan_urgent_core_structures(
        self,
        macro_plan: MacroPlan,
        prod_base: Point2,
        has_prod_3x3: bool,
        need_cyber_rebuild: bool,
        need_detection_robo: bool,
        reserve_m: int,
        reserve_g: int,
    ) -> tuple[bool, int, int]:
        """Queue lost CyberneticsCore rebuilds and urgent detection Robos."""
        hold_cyber_m = False
        if need_cyber_rebuild:
            self._queue_structure(
                macro_plan,
                prod_base,
                UnitID.CYBERNETICSCORE,
                to_count=1,
                production=has_prod_3x3,
            )
            hold_cyber_m = not (
                self._emergency
                and bool(self._home_threat())
                and self._army_supply() < 4.0
                and bool(self.structures(UnitID.GATEWAY).ready.idle)
            )
            if hold_cyber_m:
                reserve_m = max(reserve_m, 150)
        if need_detection_robo:
            self._queue_structure(
                macro_plan,
                prod_base,
                UnitID.ROBOTICSFACILITY,
                to_count=1,
                production=has_prod_3x3,
            )
            reserve_m, reserve_g = max(reserve_m, 175), max(reserve_g, 100)
        # Rush RoboticsFacility -> Chrono-Boosted Immortals on Marauder rush
        enemy_marauders = len(
            self.mediator.get_enemy_army_dict[UnitID.MARAUDER]
        )
        if (
            self.enemy_race == Race.Terran
            and self.time < 300.0
            and (
                getattr(self.mediator, "get_enemy_marauder_rush", False)
                or enemy_marauders >= 1
            )
            and self.structures(UnitID.CYBERNETICSCORE).ready
            and not self.structure_present_or_pending(UnitID.ROBOTICSFACILITY)
        ):
            self._queue_structure(
                macro_plan,
                prod_base,
                UnitID.ROBOTICSFACILITY,
                to_count=1,
                production=has_prod_3x3,
            )
            reserve_m, reserve_g = max(reserve_m, 175), max(reserve_g, 100)
        return hold_cyber_m, reserve_m, reserve_g

    def _should_posthold_expand(self, emerg_army_supply: float) -> bool:
        """True when a 1-base defense hold is won and ready to take the Natural."""
        if (
            not (self._emergency or self._all_in_read)
            or len(self.townhalls) >= 2
            or self.already_pending(UnitID.NEXUS)
        ):
            return False
        static_contain = self._fortified_static_supply(self.start_location, 42.0)
        if static_contain >= 6.0:
            return False
        if self._won_the_hold():
            return True
        home_threat_pos = self._home_threat()
        near_sup = (
            sum(
                self.calculate_supply_cost(u.type_id)
                for u in self.enemy_units
                if self._is_real_enemy_combat(u)
                and any(u.distance_to(th) < 22.0 for th in self.townhalls)
            )
            if home_threat_pos is not None
            else 0.0
        ) + static_contain
        if (
            self.enemy_race == Race.Terran
            and self.time >= 240.0
            and bool(self.structures(UnitID.ROBOTICSFACILITY))
            and (self._unit_total(UnitID.IMMORTAL) >= 1 or emerg_army_supply >= 10.0)
            and static_contain == 0.0
            and (home_threat_pos is None or near_sup < 0.75 * emerg_army_supply)
        ):
            return True
        if self.time < 360.0 or emerg_army_supply < 14.0:
            return False
        if home_threat_pos is None and static_contain == 0.0:
            return True
        return emerg_army_supply >= 16.0 and near_sup < 0.35 * emerg_army_supply

    def _plan_emergency_tech_and_spawns(
        self,
        macro_plan: MacroPlan,
        comp: dict[UnitID, dict],
        prod_base: Point2,
        has_prod_3x3: bool,
        gates_total: int,
        emerg_army_supply: float,
        enemy_cannons_near_home: bool,
        need_emergency_robo: bool,
        need_detection_robo: bool,
        reserve_m: int,
        reserve_g: int,
    ) -> tuple[int, int]:
        """Queue ramp batteries, emergency Robo/Twilight, and emergency spawns."""
        ramp_top = self.main_base_ramp.top_center
        ramp_batteries = sum(
            1
            for s in self.structures(UnitID.SHIELDBATTERY)
            if s.distance_to(ramp_top) < 10.0
            or s.distance_to(self.start_location) < 17.0
        )
        want_batteries = (
            2
            if (
                (enemy_cannons_near_home or self._enemy_air_supply() >= 4.0)
                and emerg_army_supply >= 6.0
            )
            else 1
        )
        if (
            len(self.townhalls.ready) <= 1
            and self.structures(UnitID.CYBERNETICSCORE).ready
            and ramp_batteries < want_batteries
            and not self.already_pending(UnitID.SHIELDBATTERY)
            and not self.not_started_but_in_building_tracker(UnitID.SHIELDBATTERY)
        ):
            self._queue_structure(
                macro_plan,
                self.start_location,
                UnitID.SHIELDBATTERY,
                closest_to=ramp_top,
                production=False,
            )

        if need_emergency_robo and not need_detection_robo and self.vespene >= 100:
            self._queue_structure(
                macro_plan,
                prod_base,
                UnitID.ROBOTICSFACILITY,
                to_count=1,
                production=has_prod_3x3,
            )
            if not self._home_threat() or (
                emerg_army_supply >= 4.0 and gates_total >= 2 and self.vespene >= 175
            ):
                reserve_m, reserve_g = max(reserve_m, 175), max(reserve_g, 100)
        elif (
            self.time >= 260.0
            and gates_total >= 3
            and emerg_army_supply >= 14.0
            and bool(self.structures(UnitID.ROBOTICSFACILITY))
            and self._can_queue_unique(UnitID.TWILIGHTCOUNCIL)
            and self.minerals - reserve_m >= 150
            and self.vespene - reserve_g >= 100
        ):
            self._queue_structure(
                macro_plan,
                prod_base,
                UnitID.TWILIGHTCOUNCIL,
                to_count=1,
                production=has_prod_3x3,
            )

        free_m, free_g = self.minerals - reserve_m, self.vespene - reserve_g
        gw_comp = self._strip_non_gateway_comp(comp)
        if (reserve_m == 0 and reserve_g == 0) or (free_m >= 125 and free_g >= 50):
            macro_plan.add(SpawnController(gw_comp))
        elif free_m >= 100 and UnitID.ZEALOT in gw_comp:
            macro_plan.add(SpawnController(ZEALOT_DUMP_COMP))
        return free_m, free_g

    def _queue_front_shield_battery(
        self, macro_plan: MacroPlan, want_count: int
    ) -> None:
        """Queue a Shield Battery at the front-most ready Nexus without extra Pylons."""
        if (
            not self.townhalls.ready
            or self.already_pending(UnitID.SHIELDBATTERY)
            or self.not_started_but_in_building_tracker(UnitID.SHIELDBATTERY)
        ):
            return
        front_th = min(
            self.townhalls.ready,
            key=lambda th: th.distance_to(self.game_info.map_center),
        )
        if (
            self.structures(UnitID.SHIELDBATTERY)
            .closer_than(14.0, front_th)
            .amount
            < want_count
        ):
            self._queue_structure(
                macro_plan,
                front_th.position,
                UnitID.SHIELDBATTERY,
                closest_to=front_th.position.towards(
                    self.game_info.map_center, 5.0
                ),
                production=False,
            )

    def _plan_emergency_macro(
        self,
        macro_plan: MacroPlan,
        comp: dict[UnitID, dict],
        prod_base: Point2,
        has_prod_3x3: bool,
        gates_total: int,
        emerg_army_supply: float,
        enemy_cannons_near_home: bool,
        need_emergency_robo: bool,
        need_detection_robo: bool,
        hold_cyber_m: bool,
        obs_m: int,
        reserve_m: int,
        reserve_g: int,
    ) -> None:
        """Coordinate emergency tech/spawns with worker caps, gas, and defensive gates."""
        early_gate_priority = (
            bool(self.structures(UnitID.GATEWAY).ready.idle)
            and emerg_army_supply < 12.0
            and self.minerals < 225
        )
        free_m, _ = self._plan_emergency_tech_and_spawns(
            macro_plan,
            comp,
            prod_base,
            has_prod_3x3,
            gates_total,
            emerg_army_supply,
            enemy_cannons_near_home,
            need_emergency_robo,
            need_detection_robo,
            reserve_m,
            reserve_g,
        )

        pause_probes = (
            (hold_cyber_m and self.minerals < 175 and self.workers.amount >= 14)
            or (
                self._need_detection
                and (need_detection_robo or obs_m > 0)
                and (self.minerals < 200 or self.vespene < 100)
                and self.workers.amount >= 8
            )
            or (
                bool(self._home_threat())
                and emerg_army_supply < 8.0
                and self.workers.amount >= 16
            )
            or (
                reserve_m >= 150
                and self.minerals < reserve_m
                and self.workers.amount >= 20
            )
        )
        if not pause_probes:
            cap = (
                34
                if (len(self.townhalls.ready) >= 2 and not self._defense_opening)
                else 28
            )
            macro_plan.add(BuildWorkers(to_count=min(cap, 22 * len(self.townhalls))))

        _, pend_gates, cur_total_gates = self._gate_counts()
        if free_m >= 75:
            if self.structures(UnitID.CYBERNETICSCORE).amount > 0:
                if self.time < 210.0 and emerg_army_supply < 8.0:
                    emerg_gas = 1
                elif self.vespene >= 100 or self.supply_workers < 32:
                    emerg_gas = 2
                else:
                    emerg_gas = min(4, len(self.townhalls) * 2)
                if not early_gate_priority or self.gas_buildings.amount < 2:
                    macro_plan.add(GasBuildingController(to_count=emerg_gas))
            early_1base_cap = (
                len(self.townhalls) <= 1 and self.time < 240.0 and cur_total_gates >= 3
            )
            if (
                free_m >= 150
                and not early_gate_priority
                and self.supply_left >= 2
                and not early_1base_cap
            ):
                macro_plan.add(
                    ProductionController(
                        comp,
                        base_location=prod_base,
                        add_production_at_bank=(275, 0),
                    )
                )

        gate_min_m = (
            175
            if (
                cur_total_gates < 3
                and self.structures(UnitID.CYBERNETICSCORE).amount > 0
                and self.workers.amount >= 16
            )
            else (200 if (len(self.townhalls) >= 2 and cur_total_gates < 4) else 300)
        )
        if free_m >= gate_min_m and not early_gate_priority and self.supply_left >= 2:
            target_gates = (
                3
                if (len(self.townhalls) <= 1 and self.time < 240.0)
                else min(8, max(4, 3 * len(self.townhalls)))
            )
            if cur_total_gates < target_gates and pend_gates < 2:
                self._queue_structure(
                    macro_plan, prod_base, UnitID.GATEWAY, production=has_prod_3x3
                )
        bat_time = 135.0 if self.enemy_race == Race.Terran else 165.0
        if (
            (len(self.townhalls.ready) >= 2 or (self.time >= bat_time and self.structures(UnitID.CYBERNETICSCORE).ready))
            and free_m >= 100
            and not early_gate_priority
            and (not self._home_threat() or self.structures(UnitID.SHIELDBATTERY).amount < 2)
        ):
            marauder_def = self.enemy_race == Race.Terran and (
                getattr(self.mediator, "get_enemy_marauder_rush", False)
                or len(self.mediator.get_enemy_army_dict[UnitID.MARAUDER]) >= 1
            )
            want_bats = 2 if (len(self.townhalls.ready) <= 1 or marauder_def) else 1
            self._queue_front_shield_battery(macro_plan, want_bats)

    def _desired_worker_target(
        self, army_supply: float, two_base_hold: bool
    ) -> int:
        """Compute target Probe count, staging workers during 2-base anti-all-in hold."""
        if two_base_hold:
            if army_supply < 16.0:
                return 28
            if army_supply < 26.0:
                return 34
            return (
                44
                if (self.time >= 330.0 and not self._serious_home_threat())
                else 38
            )
        bonus = 6 if (len(self.townhalls) >= 3 and self.time >= 420.0) else 0
        return min(80, 22 * len(self.townhalls) + bonus)

    def _plan_workers_and_expansions(
        self,
        macro_plan: MacroPlan,
        army_supply: float,
        two_base_hold: bool,
        reserve_m: int = 0,
    ) -> tuple[int, bool]:
        """Queue Probes and natural/3rd/4th expansions, returning `(desired_bases, need_expand)`."""
        saving_for_tech_unit = (
            reserve_m >= 400
            and self.minerals >= 300
            and self.minerals < reserve_m
            and self.workers.amount >= 22
        )
        if not (
            (self._serious_home_threat() and self.supply_workers >= 36)
            or saving_for_tech_unit
        ):
            macro_plan.add(
                BuildWorkers(
                    to_count=self._desired_worker_target(
                        army_supply, two_base_hold
                    )
                )
            )

        desired_bases = self._desired_bases(army_supply)
        rebuild_nat = (
            len(self.townhalls) < 2
            and self.time >= 300.0
            and army_supply >= 14.0
            and not self._serious_home_threat()
        )
        minor_poke_only = (
            len(self.townhalls) == 2
            and self.time >= 315.0
            and army_supply >= 14.0
            and self._effective_threat_supply(
                self._home_threat_units(include_workers=False)
            )
            < 12.0
        )
        need_expand = (
            (
                rebuild_nat
                or (
                    not self._all_in_read
                    and not self._emergency
                    and not (self.time < 300.0 and self._enemy_proxy_aggression())
                    and (not self._serious_home_threat() or minor_poke_only)
                )
            )
            and len(self.townhalls) < desired_bases
            and not self.already_pending(UnitID.NEXUS)
        )
        if need_expand:
            macro_plan.add(
                ExpansionController(to_count=desired_bases, max_pending=1)
            )
        return desired_bases, need_expand

    def _plan_primary_tech_branch(
        self,
        macro_plan: MacroPlan,
        comp: dict[UnitID, dict],
        prod_base: Point2,
        has_prod_3x3: bool,
        can_pause: bool,
        want_robo: bool,
        reserve_m: int,
        reserve_g: int,
    ) -> tuple[int, int]:
        """Queue primary Robo #1 / Stargate / FleetBeacon / RoboBay / ThermalLance."""
        sgs_now = self.structures(UnitID.STARGATE).amount
        pend_sgs = self.already_pending(UnitID.STARGATE)
        target_sgs = 3 if (len(self.townhalls) >= 4 and self.vespene >= 250) else 2
        anti_siege_tp = self._want_anti_siege_tempests()
        banshees = len(self.mediator.get_enemy_army_dict[UnitID.BANSHEE])
        if want_robo and not self.structures(UnitID.ROBOTICSFACILITY):
            self._queue_structure(
                macro_plan,
                prod_base,
                UnitID.ROBOTICSFACILITY,
                to_count=1,
                production=has_prod_3x3,
            )
            if can_pause and self.vespene >= 50:
                reserve_m, reserve_g = max(reserve_m, 175), max(reserve_g, 100)
        elif (
            UnitID.VOIDRAY in comp
            or anti_siege_tp
            or (banshees >= 1 and len(self.townhalls) >= 2)
        ) and self._can_queue_unique(UnitID.STARGATE):
            self._queue_structure(
                macro_plan,
                prod_base,
                UnitID.STARGATE,
                to_count=1,
                production=has_prod_3x3,
            )
            if can_pause and self.vespene >= 75:
                reserve_m, reserve_g = max(reserve_m, 175), max(reserve_g, 150)
        elif (
            (self._seen_capital_air or anti_siege_tp)
            and bool(self.structures(UnitID.STARGATE).ready)
            and len(self.townhalls) >= 2
            and self._can_queue_unique(UnitID.FLEETBEACON)
        ):
            self._queue_structure(
                macro_plan,
                prod_base,
                UnitID.FLEETBEACON,
                to_count=1,
                production=self._tech_slot_is_prod(prod_base, has_prod_3x3),
            )
            if can_pause and self.vespene >= 50:
                reserve_m, reserve_g = max(reserve_m, 300), max(reserve_g, 200)
        elif (
            (UnitID.VOIDRAY in comp or anti_siege_tp)
            and len(self.townhalls) >= 3
            and (
                (not self._seen_capital_air and not anti_siege_tp)
                or self.structure_present_or_pending(UnitID.FLEETBEACON)
                or (
                    self._seen_capital_air
                    and self.minerals >= 300
                    and self.vespene >= 250
                )
            )
            and sgs_now + pend_sgs < (2 if anti_siege_tp and UnitID.VOIDRAY not in comp else target_sgs)
            and pend_sgs < (2 if self._seen_capital_air else 1)
            and not self.not_started_but_in_building_tracker(UnitID.STARGATE)
            and self.vespene >= 150
        ):
            self._queue_structure(
                macro_plan, prod_base, UnitID.STARGATE, production=has_prod_3x3
            )
            if can_pause:
                reserve_m, reserve_g = max(reserve_m, 175), max(reserve_g, 150)
        elif (
            (
                UnitID.COLOSSUS in comp
                or (
                    len(self.townhalls) >= 2
                    and (
                        len(self.mediator.get_enemy_army_dict[UnitID.SWARMHOSTMP])
                        + len(self.mediator.get_enemy_army_dict[UnitID.SWARMHOSTBURROWEDMP])
                        >= 1
                        or len(self.mediator.get_enemy_army_dict[UnitID.LOCUSTMP]) >= 4
                    )
                )
                or (
                    len(self.townhalls) >= 3
                    and self.structure_present_or_pending(UnitID.STARGATE)
                    and self._enemy_armored_light_supply()[1] >= 10.0
                )
                or (
                    self.enemy_race == Race.Terran and len(self.townhalls) >= 3
                    and self._unit_total(UnitID.IMMORTAL) >= 2 and self._enemy_air_supply() < 20.0
                )
            )
            and self.structures(UnitID.ROBOTICSFACILITY).ready
            and not self.structures(UnitID.ROBOTICSBAY)
        ):
            self._queue_structure(
                macro_plan,
                prod_base,
                UnitID.ROBOTICSBAY,
                to_count=1,
                production=has_prod_3x3,
            )
            if can_pause and self.vespene >= 75:
                reserve_m, reserve_g = max(reserve_m, 175), max(reserve_g, 150)
        elif (
            UnitID.COLOSSUS in comp
            and can_pause
            and self.structures(UnitID.ROBOTICSBAY).ready.idle
            and self._unit_total(UnitID.COLOSSUS) >= 1
            and self._upgrade_needed(UpgradeId.EXTENDEDTHERMALLANCE)
            and self.vespene >= 100
        ):
            reserve_m, reserve_g = max(reserve_m, 150), max(reserve_g, 150)
        return reserve_m, reserve_g

    def _plan_scaling_and_late_tech(
        self,
        macro_plan: MacroPlan,
        comp: dict[UnitID, dict],
        prod_base: Point2,
        has_prod_3x3: bool,
        need_expand: bool,
        can_pause: bool,
        army_supply: float,
        reserve_m: int,
        reserve_g: int,
    ) -> tuple[int, int]:
        """Queue TwilightCouncil -> 2nd/3rd RoboticsFacility -> TemplarArchives."""
        twi_ready = (self.time >= 205.0 and len(self.townhalls.ready) >= 2) or (
            self.enemy_race == Race.Terran and self.time >= 175.0 and len(self.townhalls) >= 2
        )
        if (
            not need_expand and twi_ready and bool(self.structures(UnitID.ROBOTICSFACILITY))
            and self._can_queue_unique(UnitID.TWILIGHTCOUNCIL)
            and not self._serious_home_threat() and army_supply >= 6.0 and self.vespene >= 75
        ):
            self._queue_structure(
                macro_plan,
                prod_base,
                UnitID.TWILIGHTCOUNCIL,
                to_count=1,
                production=self._tech_slot_is_prod(prod_base, has_prod_3x3),
            )
            if reserve_m == 0 and can_pause:
                reserve_m, reserve_g = 150, max(reserve_g, 100)

        want_multi_robo = UnitID.VOIDRAY not in comp and (
            UnitID.IMMORTAL in comp
            or UnitID.COLOSSUS in comp
            or (
                self._enemy_armored_light_supply()[0] >= 10.0
                and self._enemy_air_supply() < 16.0
            )
        )
        robos_now = self.structures(UnitID.ROBOTICSFACILITY).amount
        pend_robos = self.already_pending(UnitID.ROBOTICSFACILITY)
        target_robos = 1
        if (
            len(self.townhalls.ready) >= 2
            and self.supply_workers >= 44
            and (self.time >= 360.0 or len(self.townhalls) >= 3)
            and (army_supply >= 28.0 or self.vespene >= 450)
        ) or (
            self.enemy_race == Race.Terran
            and len(self.townhalls) >= 3
            and bool(self.structures(UnitID.ROBOTICSBAY))
            and self.supply_workers >= 36
        ):
            target_robos = 2
        if (
            len(self.townhalls) >= 4 and (army_supply >= 48.0 or self.vespene >= 500)
        ) or (
            len(self.townhalls) >= 3
            and self.supply_workers >= 66
            and army_supply >= 60.0
            and self.vespene >= 500
        ):
            target_robos = 3
        if (
            not need_expand
            and want_multi_robo
            and not (
                len(self.mediator.get_enemy_army_dict[UnitID.BANSHEE]) >= 1
                and not self.structures(UnitID.STARGATE)
            )
            and robos_now >= 1
            and not self.structures(UnitID.ROBOTICSFACILITY).ready.idle
            and robos_now + pend_robos < target_robos
            and pend_robos == 0
            and not self.not_started_but_in_building_tracker(UnitID.ROBOTICSFACILITY)
            and not self._serious_home_threat()
            and (
                self.vespene >= 275
                or (self.vespene >= 125 and self.minerals - reserve_m >= 325)
            )
        ):
            self._queue_structure(
                macro_plan,
                prod_base,
                UnitID.ROBOTICSFACILITY,
                production=has_prod_3x3,
            )
            if self.vespene >= 275 and reserve_m == 0 and can_pause:
                reserve_m, reserve_g = 175, max(reserve_g, 100)

        ed = self.mediator.get_enemy_army_dict
        enemy_archons, enemy_mutas = len(ed[UnitID.ARCHON]), len(ed[UnitID.MUTALISK])
        has_sh = (
            len(ed[UnitID.SWARMHOSTMP]) + len(ed[UnitID.SWARMHOSTBURROWEDMP]) >= 1
            or len(ed[UnitID.LOCUSTMP]) >= 4
        )
        urgent_archon = enemy_archons >= 2 or enemy_mutas >= 5
        gas_float_ta = (
            self.vespene >= 350 and self.time >= 360.0 and len(self.townhalls.ready) >= 3 and army_supply >= 16.0
        )
        if (
            (not need_expand or enemy_mutas >= 5)
            and (UnitID.VOIDRAY not in comp or has_sh)
            and (self.time >= 390.0 or urgent_archon or gas_float_ta)
            and len(self.townhalls.ready) >= (2 if enemy_mutas >= 5 else 3)
            and army_supply >= (16.0 if gas_float_ta else (18.0 if enemy_mutas >= 5 else 26.0))
            and (robos_now + pend_robos >= 2 or urgent_archon or gas_float_ta or has_sh)
            and (urgent_archon or has_sh or not self.structures(UnitID.ROBOTICSBAY) or self._unit_total(UnitID.COLOSSUS) >= 2)
            and bool(self.structures(UnitID.TWILIGHTCOUNCIL).ready)
            and self._can_queue_unique(UnitID.TEMPLARARCHIVE)
            and (not self._serious_home_threat() or enemy_mutas >= 5)
            and (self.vespene >= 225 or enemy_archons >= 1 or enemy_mutas >= 5)
        ):
            self._queue_structure(
                macro_plan,
                prod_base,
                UnitID.TEMPLARARCHIVE,
                to_count=1,
                production=self._tech_slot_is_prod(prod_base, has_prod_3x3),
            )
            if reserve_m == 0 and can_pause and self.vespene >= 150:
                reserve_m, reserve_g = 150, max(reserve_g, 150)
        return reserve_m, reserve_g

    def _plan_tech_progression(
        self,
        macro_plan: MacroPlan,
        comp: dict[UnitID, dict],
        prod_base: Point2,
        has_prod_3x3: bool,
        need_expand: bool,
        army_supply: float,
        reserve_m: int,
        reserve_g: int,
    ) -> tuple[int, int]:
        """Coordinate expansion reservation, tech structures, and Twilight/Forge reserves."""
        can_pause = not self._serious_home_threat() or army_supply >= 20.0
        robo_t = 115.0 if self.enemy_race == Race.Terran else 165.0
        macro_robo_ready = (
            (len(self.townhalls) >= 2 or (self.enemy_race == Race.Terran and self.time >= 115.0))
            and self.time >= robo_t
            and self.supply_workers >= 20
            and self.vespene >= 100
            and self._enemy_air_supply() < 8.0
        )
        want_robo = (
            UnitID.IMMORTAL in comp or UnitID.COLOSSUS in comp or macro_robo_ready
        )
        has_robo = bool(self.structures(UnitID.ROBOTICSFACILITY))
        urgent_tech = (
            (want_robo and not has_robo and self.vespene >= 250 and len(self.townhalls) >= 2)
            or (
                UnitID.COLOSSUS in comp
                and bool(self.structures(UnitID.ROBOTICSFACILITY).ready)
                and not self.structures(UnitID.ROBOTICSBAY)
                and self.vespene >= 250
                and len(self.townhalls) >= 2
            )
            or (
                (self._seen_capital_air or self._want_anti_siege_tempests())
                and (
                    not self.structure_present_or_pending(UnitID.STARGATE)
                    or (
                        bool(self.structures(UnitID.STARGATE).ready)
                        and len(self.townhalls) >= 3
                        and not self.structure_present_or_pending(UnitID.FLEETBEACON)
                    )
                )
            )
        )
        if need_expand and not urgent_tech:
            reserve_m = max(reserve_m, 400)

        if self._unexpanded_two_base_hold and not self._need_detection and has_robo:
            min_army = 12.0
        elif macro_robo_ready and not has_robo:
            min_army = 2.0
        else:
            min_army = 6.0
        if (
            (not need_expand or urgent_tech)
            and not self._all_in_read
            and (not self._serious_home_threat() or army_supply >= 16.0)
            and army_supply >= min_army
            and self.structures(UnitID.CYBERNETICSCORE).ready
        ):
            reserve_m, reserve_g = self._plan_primary_tech_branch(
                macro_plan,
                comp,
                prod_base,
                has_prod_3x3,
                can_pause,
                want_robo,
                reserve_m,
                reserve_g,
            )
            reserve_m, reserve_g = self._plan_scaling_and_late_tech(
                macro_plan,
                comp,
                prod_base,
                has_prod_3x3,
                need_expand,
                can_pause,
                army_supply,
                reserve_m,
                reserve_g,
            )

        next_twi = self._next_twilight_upgrade()
        if (
            bool(self.structures(UnitID.TWILIGHTCOUNCIL).ready.idle)
            and next_twi is not None
            and self.vespene >= 100
            and army_supply >= 10.0
            and not self._serious_home_threat()
        ):
            twi_cost = 150 if next_twi == UpgradeId.BLINKTECH else 100
            reserve_m, reserve_g = max(reserve_m, twi_cost), max(reserve_g, twi_cost)

        if (
            bool(self.structures(UnitID.FORGE).ready.idle)
            and self._upgrade_needed(UpgradeId.PROTOSSGROUNDWEAPONSLEVEL1)
            and self.time >= 280.0
            and self.vespene >= 100
            and army_supply >= 12.0
            and not self._serious_home_threat()
        ):
            reserve_m, reserve_g = max(reserve_m, 100), max(reserve_g, 100)

        fresh_upg_bldg = any(
            info.get(ID) in (UnitID.FORGE, UnitID.TWILIGHTCOUNCIL)
            and self.time - info.get(TIME_ORDER_COMMENCED, 0.0) < 15.0
            for info in self.mediator.get_building_tracker_dict.values()
        )
        if reserve_m == 0 and fresh_upg_bldg and not self._serious_home_threat():
            reserve_m = max(reserve_m, 150)
        return reserve_m, reserve_g

    def _plan_gateway_floor_and_upgrades(
        self,
        macro_plan: MacroPlan,
        prod_base: Point2,
        has_prod_3x3: bool,
        army_supply: float,
        two_base_hold: bool,
        reserve_m: int,
        reserve_g: int,
    ) -> tuple[int, int, int]:
        """Enforce saturation-driven Gateway floor and queue Forge/UpgradeController."""
        _, pend_gates, total_gates = self._gate_counts()
        min_gates = 0
        if (
            len(self.townhalls) >= 2
            and self.structures(UnitID.CYBERNETICSCORE).ready
            and not self._all_in_read
        ):
            w, r_ths = self.supply_workers, len(self.townhalls.ready)
            if w >= 66 and r_ths >= 4:
                min_gates = 11
            elif w >= 54 and r_ths >= 3:
                min_gates = 9
            elif w >= 40:
                min_gates = 7
            elif w >= 28:
                min_gates = 5
            elif w >= 20:
                min_gates = 3
            if two_base_hold:
                min_gates = max(min_gates, 6 if w >= 33 else (5 if w >= 27 else 0))

        need_floor_gate = total_gates < min_gates and pend_gates == 0
        if (
            need_floor_gate
            and not self.not_started_but_in_building_tracker(UnitID.GATEWAY)
            and self.minerals - reserve_m >= 150
        ):
            self._queue_structure(
                macro_plan, prod_base, UnitID.GATEWAY, production=has_prod_3x3
            )
        if (
            need_floor_gate
            and reserve_m == 0
            and not self._serious_home_threat()
            and army_supply >= 8.0
        ):
            reserve_m = 150

        free_m, free_g = self.minerals - reserve_m, self.vespene - reserve_g
        if (
            self.time > UPGRADES_AFTER
            and army_supply >= 16
            and (len(self.townhalls.ready) < 2 or total_gates >= 3)
            and not self._all_in_read
            and (not self._home_threat() or army_supply >= 28.0)
            and reserve_m == 0
        ):
            macro_plan.add(
                UpgradeController(
                    upgrade_list=list(DESIRED_UPGRADES),
                    base_location=prod_base,
                    prioritize=(
                        free_g >= 100
                        and army_supply >= 22.0
                        and not self._serious_home_threat()
                    ),
                )
            )
            if (
                len(self.townhalls) >= 3
                and total_gates >= 5
                and self.time > 480.0
                and army_supply >= 32.0
                and (
                    not self.structures(UnitID.ROBOTICSBAY)
                    or self._unit_total(UnitID.COLOSSUS) >= 2
                )
                and not self._serious_home_threat()
                and self.structures(UnitID.FORGE).amount == 1
                and not self.already_pending(UnitID.FORGE)
                and not self.not_started_but_in_building_tracker(UnitID.FORGE)
                and free_m >= 200
            ):
                self._queue_structure(
                    macro_plan, prod_base, UnitID.FORGE, to_count=2
                )
        return reserve_m, free_m, free_g

    @staticmethod
    def _strip_non_gateway_comp(comp: dict[UnitID, dict]) -> dict[UnitID, dict]:
        """Strip Robo/Stargate entries so SpawnController never stalls Gateways."""
        gw_only = {
            k: v
            for k, v in comp.items()
            if k not in (UnitID.IMMORTAL, UnitID.COLOSSUS, UnitID.VOIDRAY)
        }
        gw_sum = sum(v["proportion"] for v in gw_only.values())
        if gw_only and gw_sum > 0:
            return {
                k: {"proportion": v["proportion"] / gw_sum, "priority": v["priority"]}
                for k, v in gw_only.items()
            }
        return dict(comp)

    def _build_gateway_spawn_comp(
        self, comp: dict[UnitID, dict], obs_m: int, robo_u_m: int, free_g: int
    ) -> dict[UnitID, dict]:
        """Strip Robo/Stargate entries and inject HighTemplar share for Archons."""
        spawn_comp = self._strip_non_gateway_comp(comp)
        enemy_dict = self.mediator.get_enemy_army_dict
        arm_g, light_g = self._enemy_armored_light_supply()
        heavy_arm_no_bio = (
            arm_g >= 12.0
            and light_g < 10.0
            and arm_g >= 2.2 * max(light_g, 1.0)
            and len(enemy_dict[UnitID.MUTALISK]) < 5
            and len(enemy_dict[UnitID.ARCHON]) < 2
        )
        want_storm_ht = (
            (
                UpgradeId.PSISTORMTECH in self.state.upgrades
                or self.already_pending_upgrade(UpgradeId.PSISTORMTECH) >= 0.4
            )
            and self.units(UnitID.HIGHTEMPLAR).amount < 4
            and free_g >= 150
        )
        if (
            bool(self.structures(UnitID.TEMPLARARCHIVE).ready)
            and (UnitID.VOIDRAY not in comp or want_storm_ht)
            and not (obs_m or robo_u_m)
            and not heavy_arm_no_bio
            and not (
                len(enemy_dict[UnitID.CYCLONE]) >= 4
                and len(enemy_dict[UnitID.MARINE]) < 12
            )
            and (
                want_storm_ht
                or (
                    free_g >= 200
                    and self.units(UnitID.ARCHON).amount < 8
                    and (
                        not self.structures(UnitID.ROBOTICSFACILITY).ready.idle
                        or free_g >= 300
                        or len(enemy_dict[UnitID.ARCHON]) >= 2
                        or len(enemy_dict[UnitID.MUTALISK]) >= 5
                    )
                )
            )
        ):
            ht_share = 0.30 if want_storm_ht else 0.24
            spawn_comp = {
                k: {
                    "proportion": v["proportion"] * (1.0 - ht_share),
                    "priority": v["priority"] + 1,
                }
                for k, v in spawn_comp.items()
            }
            spawn_comp[UnitID.HIGHTEMPLAR] = {"proportion": ht_share, "priority": 0}
        if (
            bool(self.structures(UnitID.CYBERNETICSCORE).ready)
            and not (obs_m or robo_u_m)
            and self._army_supply() >= 14.0
            and self._unit_total(UnitID.SENTRY) < 1
            and free_g >= 100
        ):
            s_share = 0.12
            spawn_comp = {
                k: {
                    "proportion": v["proportion"] * (1.0 - s_share),
                    "priority": v["priority"] + 1,
                }
                for k, v in spawn_comp.items()
            }
            spawn_comp[UnitID.SENTRY] = {"proportion": s_share, "priority": 0}
        return spawn_comp

    def _plan_gateway_spawns_and_scaling(
        self,
        macro_plan: MacroPlan,
        comp: dict[UnitID, dict],
        prod_base: Point2,
        has_prod_3x3: bool,
        army_supply: float,
        two_base_hold: bool,
        obs_m: int,
        robo_u_m: int,
        reserve_m: int,
        reserve_g: int,
        free_m: int,
        free_g: int,
    ) -> None:
        """Queue Gateway/WarpGate unit spawns, ProductionController, and surplus Gateways."""
        spawn_comp = self._build_gateway_spawn_comp(comp, obs_m, robo_u_m, free_g)
        enemy_dict = self.mediator.get_enemy_army_dict
        anti_zealot_splash = (
            len(enemy_dict[UnitID.COLOSSUS]) >= 2
            or len(enemy_dict[UnitID.ARCHON]) >= 2
        )
        phasing_prisms = self.units(UnitID.WARPPRISMPHASING).ready
        spawn_target = (
            phasing_prisms.first.position
            if (phasing_prisms and not self._serious_home_threat())
            else None
        )
        if (reserve_m == 0 and reserve_g == 0) or (free_m >= 125 and free_g >= 50):
            macro_plan.add(SpawnController(spawn_comp, spawn_target=spawn_target))
        elif (
            free_m >= 100
            and UnitID.ZEALOT in spawn_comp
            and (
                (free_m >= 350 and not anti_zealot_splash)
                or free_m >= 700
                or self.units(UnitID.ZEALOT).amount
                <= max(self.units(UnitID.STALKER).amount + 4, 8)
            )
        ) or (
            free_m >= 200
            and not anti_zealot_splash
            and self.units(UnitID.ZEALOT).amount < 4
            and self.units(UnitID.STALKER).amount < 10
            and self.units.of_type({UnitID.IMMORTAL, UnitID.COLOSSUS}).amount >= 2
        ):
            macro_plan.add(
                SpawnController(ZEALOT_DUMP_COMP, spawn_target=spawn_target)
            )

        if reserve_m == 0 or free_m >= 150:
            macro_plan.add(ProductionController(comp, base_location=prod_base))

        _, pend_gates, total_gates = self._gate_counts()
        if free_m >= 200:
            per_base = (
                3 * len(self.townhalls)
                if (army_supply >= 36.0 or two_base_hold)
                else 2 * len(self.townhalls) + 1
            )
            if total_gates < min(14, max(4, per_base)) and pend_gates < 2:
                self._queue_structure(
                    macro_plan, prod_base, UnitID.GATEWAY, production=has_prod_3x3
                )

    def _plan_static_defense_and_gas(
        self,
        macro_plan: MacroPlan,
        prod_base: Point2,
        army_supply: float,
        two_base_hold: bool,
        need_expand: bool,
        desired_bases: int,
        free_m: int,
    ) -> None:
        """Queue natural hold batteries, anti-harass Forge/Cannons, surplus bases, and gas."""
        total_gates = self._gate_total()
        if (
            two_base_hold
            and len(self.townhalls.ready) >= 2
            and total_gates >= 4
            and free_m >= 100
        ):
            self._queue_front_shield_battery(macro_plan, 2)
        elif (
            self.enemy_race == Race.Terran
            and 145.0 <= self.time < 300.0
            and bool(self.structures(UnitID.CYBERNETICSCORE).ready)
            and free_m >= 100
        ):
            self._queue_front_shield_battery(macro_plan, 1)

        early_gate_priority = (
            bool(self.structures(UnitID.GATEWAY).ready.idle)
            and army_supply < 12.0
            and self.minerals < 225
        )
        enemy_dict = self.mediator.get_enemy_army_dict
        want_harass_cannon = any(
            enemy_dict[uid]
            for uid in (
                UnitID.BANSHEE,
                UnitID.ORACLE,
                UnitID.DARKTEMPLAR,
                UnitID.MUTALISK,
            )
        ) or any(
            s.type_id in (UnitID.STARPORTTECHLAB, UnitID.DARKSHRINE)
            for s in self.enemy_structures
        )
        if (
            want_harass_cannon
            and len(self.townhalls.ready) >= 2
            and army_supply >= 8.0
            and free_m >= 150
            and self._can_queue_unique(UnitID.FORGE)
        ):
            self._queue_structure(
                macro_plan,
                prod_base,
                UnitID.FORGE,
                to_count=1,
                production=self._tech_slot_is_prod(prod_base),
            )

        want_base_cannon = (
            bool(self.structures(UnitID.FORGE).ready) and want_harass_cannon
        )
        cannons_per_base = (
            2
            if (want_base_cannon and len(self.townhalls.ready) >= 3 and free_m >= 300)
            else (1 if want_base_cannon else 0)
        )
        bat_per_base = (
            1
            if self.structures(UnitID.SHIELDBATTERY).amount < len(self.townhalls) + 1
            else 0
        )
        need_first_pvt_bat = (
            self.enemy_race == Race.Terran
            and len(self.townhalls.ready) >= 2
            and self.structures(UnitID.CYBERNETICSCORE).ready
            and self.structures(UnitID.SHIELDBATTERY).amount == 0
        )
        if (
            (not early_gate_priority or need_first_pvt_bat)
            and free_m >= (150 if want_base_cannon else 100)
            and (not self._home_threat() or want_base_cannon or need_first_pvt_bat)
            and (cannons_per_base > 0 or bat_per_base > 0)
        ):
            if want_base_cannon or len(self.townhalls.ready) >= 3:
                macro_plan.add(
                    ProtossStaticDefence(
                        pylons_per_base=1,
                        photon_cannons_per_base=cannons_per_base,
                        shield_batteries_per_base=bat_per_base,
                    )
                )
            elif bat_per_base > 0:
                self._queue_front_shield_battery(macro_plan, 1)
        if (
            not self._all_in_read
            and not self._emergency
            and not need_expand
            and not two_base_hold
            and free_m >= 400
            and not self._home_threat()
        ):
            extra = 1 if (free_m >= 700 and army_supply >= 32.0) else 0
            macro_plan.add(
                ExpansionController(
                    to_count=min(6, desired_bases + extra), max_pending=1
                )
            )
        gas_cap = self._desired_gas_buildings()
        if (
            (not early_gate_priority or self.gas_buildings.amount < 2)
            and (free_m >= 75 or self.vespene < 150)
            and self.vespene < 350
        ):
            macro_plan.add(GasBuildingController(to_count=gas_cap))

    def _plan_anti_harass_cannons(
        self,
        macro_plan: MacroPlan,
        prod_base: Point2,
        army_supply: float,
        reserve_m: int,
        free_m: int,
    ) -> tuple[int, int]:
        """Prioritize anti-harass Forge & mineral-line Photon Cannons ahead of gateway spawns."""
        enemy_dict = self.mediator.get_enemy_army_dict
        want_harass = any(
            enemy_dict[uid]
            for uid in (
                UnitID.BANSHEE,
                UnitID.ORACLE,
                UnitID.DARKTEMPLAR,
                UnitID.MUTALISK,
            )
        ) or any(
            s.type_id in (UnitID.STARPORTTECHLAB, UnitID.DARKSHRINE)
            for s in self.enemy_structures
        )
        ready_ths = self.townhalls.ready
        if not (want_harass and len(ready_ths) >= 2 and army_supply >= 8.0):
            return reserve_m, free_m
        if self._can_queue_unique(UnitID.FORGE):
            self._queue_structure(
                macro_plan,
                prod_base,
                UnitID.FORGE,
                to_count=1,
                production=self._tech_slot_is_prod(prod_base),
            )
            reserve_m = max(reserve_m, 150)
            return reserve_m, self.minerals - reserve_m
        if (
            not self.structures(UnitID.FORGE).ready
            or self.already_pending(UnitID.PHOTONCANNON)
            or self.not_started_but_in_building_tracker(UnitID.PHOTONCANNON)
        ):
            return reserve_m, free_m
        target_per_base = (
            2
            if (
                (len(ready_ths) >= 3 and self.minerals >= 350)
                or (len(enemy_dict[UnitID.BANSHEE]) >= 3 and self.time >= 420.0)
            )
            else 1
        )
        cannons = self.structures(UnitID.PHOTONCANNON)
        if cannons.amount >= min(6, target_per_base * len(ready_ths)):
            return reserve_m, free_m
        for th in ready_ths:
            if cannons.closer_than(16.0, th).amount < target_per_base:
                self._queue_structure(
                    macro_plan,
                    th.position,
                    UnitID.PHOTONCANNON,
                    closest_to=th.position,
                    production=False,
                )
                reserve_m = max(reserve_m, 150)
                return reserve_m, self.minerals - reserve_m
        return reserve_m, free_m

    def _plan_standard_macro(
        self,
        macro_plan: MacroPlan,
        comp: dict[UnitID, dict],
        prod_base: Point2,
        has_prod_3x3: bool,
        obs_m: int,
        robo_u_m: int,
        reserve_m: int,
        reserve_g: int,
    ) -> None:
        """Execute standard / 2-base-hold macro budget allocation in priority order."""
        army_supply = self._army_supply()
        two_base_hold = self._unexpanded_two_base_hold
        desired_bases, need_expand = self._plan_workers_and_expansions(
            macro_plan, army_supply, two_base_hold, reserve_m
        )
        reserve_m, reserve_g = self._plan_tech_progression(
            macro_plan,
            comp,
            prod_base,
            has_prod_3x3,
            need_expand,
            army_supply,
            reserve_m,
            reserve_g,
        )
        reserve_m, free_m, free_g = self._plan_gateway_floor_and_upgrades(
            macro_plan,
            prod_base,
            has_prod_3x3,
            army_supply,
            two_base_hold,
            reserve_m,
            reserve_g,
        )
        reserve_m, free_m = self._plan_anti_harass_cannons(
            macro_plan, prod_base, army_supply, reserve_m, free_m
        )
        self._plan_gateway_spawns_and_scaling(
            macro_plan,
            comp,
            prod_base,
            has_prod_3x3,
            army_supply,
            two_base_hold,
            obs_m,
            robo_u_m,
            reserve_m,
            reserve_g,
            free_m,
            free_g,
        )
        self._plan_static_defense_and_gas(
            macro_plan,
            prod_base,
            army_supply,
            two_base_hold,
            need_expand,
            desired_bases,
            free_m,
        )

    def _expand_save_flags(self, army_supply: float) -> tuple[bool, bool]:
        """Return `(saving_for_expand, nat_expand_ready)` for completed macro."""
        minor_poke = (
            len(self.townhalls) == 2
            and self.time >= 315.0
            and army_supply >= 14.0
            and self._effective_threat_supply(
                self._home_threat_units(include_workers=False)
            )
            < 12.0
        )
        nat_ready = (
            len(self.townhalls) == 1
            and self.enemy_race == Race.Terran
            and (
                self._enemy_has_expanded
                or (bool(self.structures(UnitID.ROBOTICSFACILITY)) and army_supply >= 6.0)
            )
        )
        floor = 0.0 if (nat_ready and self._enemy_has_expanded) else (
            6.0 if nat_ready else (14.0 if (len(self.townhalls) == 2 and self.time >= 315.0) else 16.0)
        )
        min_floor = 0 if (nat_ready and self._enemy_has_expanded) else (100 if nat_ready else 250)
        saving = (
            not self._emergency
            and not self._all_in_read
            and (not self._serious_home_threat() or minor_poke)
            and army_supply >= floor
            and len(self.townhalls) < min(5, self._desired_bases(army_supply))
            and not self.already_pending(UnitID.NEXUS)
            and min_floor <= self.minerals < 675
        )
        return saving, nat_ready

    def _build_completed_macro_plan(
        self,
        macro_plan: MacroPlan,
        prod_base: Point2,
        enemy_cannons_near_home: bool,
    ) -> int:
        """Populate `macro_plan` after opening completion; returns `robo_u_g`."""
        comp = self._select_macro_comp(enemy_cannons_near_home)
        has_gate = bool(
            self.structures(UnitID.GATEWAY).ready
            or self.structures(UnitID.WARPGATE).ready
        )
        need_cyber_rebuild = has_gate and not self.structure_present_or_pending(
            UnitID.CYBERNETICSCORE
        )
        gates_total, army_supply = self._gate_total(), self._army_supply()
        need_emerg_robo = self._need_emergency_robo(
            gates_total, army_supply, enemy_cannons_near_home
        )
        need_det_robo = (
            self._need_detection
            and self.structures(UnitID.CYBERNETICSCORE).ready
            and not self.structures(UnitID.ROBOTICSFACILITY)
        )
        need_urgent_3x3 = need_cyber_rebuild or need_det_robo or need_emerg_robo
        has_prod_3x3 = self._has_psionic_3x3_slot(prod_base, True)
        has_any_3x3 = has_prod_3x3 or self._has_psionic_3x3_slot(prod_base, False)

        self._plan_supply_and_pylons(
            macro_plan, prod_base, need_urgent_3x3, has_prod_3x3, has_any_3x3
        )
        saving_for_expand, nat_expand_ready = self._expand_save_flags(army_supply)
        posthold_expand = self._should_posthold_expand(army_supply)
        saving_for_fleet_beacon = (
            (self._seen_capital_air or self._want_anti_siege_tempests())
            and bool(self.structures(UnitID.STARGATE).ready)
            and len(self.townhalls) >= 2
            and not self.structure_present_or_pending(UnitID.FLEETBEACON)
            and not self._emergency
            and not self._home_threat()
            and army_supply >= 16.0
        )
        obs_m, obs_g, robo_u_m, robo_u_g, sg_u_m, sg_u_g = (
            self._train_priority_units(
                comp,
                saving_for_expand=saving_for_expand
                or saving_for_fleet_beacon
                or posthold_expand,
            )
        )
        reserve_m, reserve_g = max(obs_m, robo_u_m, sg_u_m), max(
            obs_g, robo_u_g, sg_u_g
        )
        if posthold_expand or (
            saving_for_expand
            and (
                nat_expand_ready
                or (len(self.townhalls) == 2 and not self._home_threat())
            )
        ):
            reserve_m = max(reserve_m, 400)
        hold_cyber_m, reserve_m, reserve_g = self._plan_urgent_core_structures(
            macro_plan,
            prod_base,
            has_prod_3x3,
            need_cyber_rebuild,
            need_det_robo,
            reserve_m,
            reserve_g,
        )

        if posthold_expand:
            if not self._posthold_logged:
                self._posthold_logged = True
                logger.warning(
                    f"{self.time_formatted} POST-HOLD: won the defense, "
                    f"converting - taking the natural"
                )
            macro_plan.add(ExpansionController(to_count=2, max_pending=1))
        elif self._emergency:
            self._plan_emergency_macro(
                macro_plan,
                comp,
                prod_base,
                has_prod_3x3,
                gates_total,
                army_supply,
                enemy_cannons_near_home,
                need_emerg_robo,
                need_det_robo,
                hold_cyber_m,
                obs_m,
                reserve_m,
                reserve_g,
            )
        else:
            self._plan_standard_macro(
                macro_plan,
                comp,
                prod_base,
                has_prod_3x3,
                obs_m,
                robo_u_m,
                reserve_m,
                reserve_g,
            )
        return robo_u_g

    def _desired_workers_per_gas(self) -> int:
        """Throttle gas workers earlier so mineral saturation isn't starved by gas banks."""
        if len(self.townhalls) <= 1 and self.vespene >= 300 and self.minerals < 200:
            return 0
        if self.vespene > 600 or (len(self.townhalls) <= 1 and self.vespene >= 200):
            return 1
        if self.vespene > 350:
            return 2
        return 3

    def _desired_gas_buildings(self) -> int:
        """Cap Assimilators by worker saturation instead of immediately saturating 2 per Nexus."""
        w = self.supply_workers
        max_by_bases = len(self.townhalls) * 2
        if (
            len(self.mediator.get_enemy_army_dict[UnitID.REAPER]) >= 2
            and self._unit_total(UnitID.STALKER) < 8
        ):
            return min(2, max_by_bases)
        if w < 32:
            return min(2, max_by_bases)
        if w < 52:
            return min(4, max_by_bases)
        if w < 66:
            return min(6, max_by_bases)
        return min(8, max_by_bases)

    def _macro(self) -> None:
        """Top-level macro coordinator run every step."""
        self._check_build_order_watchdog()
        self.register_behavior(
            Mining(
                workers_per_gas=self._desired_workers_per_gas(),
                vespene_boost=False,
                flee_at_health_perc=0.75,
                weight_safety_limit=8.0,
            )
        )

        prod_base = self._production_base()
        self._morph_archons(prod_base)
        self._repair_unpowered_building_targets(prod_base)
        macro_plan = MacroPlan()
        enemy_cannons_near_home = any(
            s.type_id == UnitID.PHOTONCANNON
            and s.distance_to(self.start_location) < 42.0
            for s in self.enemy_structures
        )

        robo_u_g = 0
        if self.build_order_runner.build_completed:
            robo_u_g = self._build_completed_macro_plan(
                macro_plan, prod_base, enemy_cannons_near_home
            )
        else:
            fallback_comp = (
                EMERGENCY_COMP
                if (
                    self._emergency
                    and not self.structures(UnitID.CYBERNETICSCORE).ready
                )
                else ARMY_COMP
            )
            macro_plan.add(SpawnController(fallback_comp))

        self._research_warpgate()
        self._research_thermal_lance()
        self._research_psistorm()
        if (
            robo_u_g == 0
            or self.vespene - robo_u_g >= 100
            or bool(self.structures(UnitID.TWILIGHTCOUNCIL).ready.idle)
        ):
            self._research_forge_and_twilight()
        self.register_behavior(macro_plan)
        self._chrono_production()
