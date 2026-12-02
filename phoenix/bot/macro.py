"""Unified priority budget allocator, Robo/Stargate/Archon production, and upgrades."""

from typing import Optional

from ares.behaviors.macro import (
    AutoSupply,
    BuildStructure,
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
from ares.consts import ID, TARGET, TIME_ORDER_COMMENCED, WORKER_TYPES
from loguru import logger
from sc2.data import Race
from sc2.ids.ability_id import AbilityId
from sc2.ids.buff_id import BuffId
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
    LIGHT_TRIGGER,
    UPGRADES_AFTER,
)


class MacroMixin:
    """Economy, tech progression, unit production, upgrades, and Chrono Boost."""

    def _morph_archons(self, safe_pos: Point2) -> None:
        """Merge ready High Templar pairs into Archons immediately via
        python-sc2's combinable MORPH_ARCHON command, keeping any odd single
        High Templar safely near `safe_pos` until its partner warps in."""
        hts = [
            u
            for u in self.units(UnitID.HIGHTEMPLAR).ready
            if not u.is_using_ability(
                {AbilityId.MORPH_ARCHON, AbilityId.ARCHON_WARP_TARGET}
            )
        ]
        if not hts:
            return
        pair_count = (len(hts) // 2) * 2
        for ht in hts[:pair_count]:
            ht(AbilityId.MORPH_ARCHON)
        if len(hts) > pair_count:
            lone_ht = hts[-1]
            if lone_ht.distance_to(safe_pos) > 12.0:
                lone_ht.move(safe_pos)

    def _train_observers(self, urgent_only: bool = False) -> tuple[int, int]:
        """Train Observers from ready idle Robotics Facilities.

        When `_need_detection` is False (no cloak/burrow scouted), caps total
        non-detection Observers built over a match at 3 and avoids interrupting
        single-Robo Immortal production (fixes 12 Observers lost vs ArchonBot).
        """
        robos = self.structures(UnitID.ROBOTICSFACILITY).ready
        if not robos:
            return (0, 0)
        army_supply = self.supply_used - self.supply_workers
        if self._need_detection:
            want_obs = 3 if (len(robos) >= 2 and army_supply >= 28.0) else 2
        elif self._non_det_observers_made >= 3:
            want_obs = 0
        else:
            want_obs = 1 if (self.time >= 195.0 or self._emergency) else 0

        imm_now = self.units(UnitID.IMMORTAL).amount + self.already_pending(
            UnitID.IMMORTAL
        )
        armored_now = self._enemy_armored_light_supply()[0]
        if urgent_only:
            urgent_cap = (
                2
                if (
                    self._need_detection
                    and (imm_now >= 1 or armored_now < 8.0)
                )
                else (1 if self._need_detection or self._non_det_observers_made == 0 else 0)
            )
            want_obs = min(want_obs, urgent_cap)
        if want_obs == 0:
            return (0, 0)
        obs_total = self.units(UnitID.OBSERVER).amount + self.already_pending(
            UnitID.OBSERVER
        )
        if obs_total >= want_obs:
            return (0, 0)
        idle_robos = robos.idle
        if not idle_robos:
            return (0, 0)
        if (
            not self._need_detection
            and self._non_det_observers_made >= 1
            and armored_now >= 10.0
            and imm_now < 4
            and len(idle_robos) < 2
        ):
            return (0, 0)
        if self.can_afford(UnitID.OBSERVER) and self.supply_left >= 1:
            idle_robos.first.train(UnitID.OBSERVER)
            if not self._need_detection:
                self._non_det_observers_made += 1
            return (0, 0)
        if (
            self.supply_left >= 1
            and obs_total == 0
            and (self._need_detection or (self._non_det_observers_made == 0 and self.vespene >= 35))
        ):
            return (25, 75)
        return (0, 0)

    def _train_robo_units(self, comp: dict[UnitID, dict]) -> tuple[int, int]:
        """Train Colossi / Immortals directly from idle Robotics Facilities
        ahead of SpawnController, returning exact `(reserve_m, reserve_g)`."""
        idle_robos = self.structures(UnitID.ROBOTICSFACILITY).ready.idle
        if not idle_robos:
            return (0, 0)

        stalkers = self.units(UnitID.STALKER).amount + self.already_pending(
            UnitID.STALKER
        )
        immortals = self.units(UnitID.IMMORTAL).amount + self.already_pending(
            UnitID.IMMORTAL
        )
        want_colossus = UnitID.COLOSSUS in comp
        want_immortal = UnitID.IMMORTAL in comp
        if not (want_colossus or want_immortal):
            armored_ground = self._enemy_armored_light_supply()[0]
            air_sup = self._enemy_air_supply()
            emerg_stargate = (
                self._emergency
                and stalkers < 8
                and any(
                    s.type_id in (UnitID.STARGATE, UnitID.FLEETBEACON)
                    for s in self.enemy_structures
                )
            )
            max_fallback_imm = (
                6
                if armored_ground >= 12.0
                else (
                    4
                    if armored_ground >= 6.0
                    else (2 if (air_sup < 8.0 and not emerg_stargate) else 0)
                )
            )
            sg_waiting = UnitID.VOIDRAY in comp and bool(
                self.structures(UnitID.STARGATE).ready.idle
            )
            if (
                stalkers >= 6
                and immortals < max_fallback_imm
                and not sg_waiting
                and self.supply_left >= 4
            ):
                if self.can_afford(UnitID.IMMORTAL):
                    idle_robos.first.train(UnitID.IMMORTAL)
                    self._robo_save_since = 0.0
                    return (0, 0)
                if (
                    (armored_ground >= 6.0 or self.vespene >= 125)
                    and self.vespene >= 100
                    and self.time >= self._robo_save_cooldown_until
                ):
                    if self._robo_save_since == 0.0:
                        self._robo_save_since = self.time
                    elif self.time - self._robo_save_since > 6.0:
                        self._robo_save_since = 0.0
                        self._robo_save_cooldown_until = self.time + 12.0
                        return (0, 0)
                    return (275, 100)
            self._robo_save_since = 0.0
            return (0, 0)

        zealots = self.units(UnitID.ZEALOT).amount + self.already_pending(
            UnitID.ZEALOT
        )
        colossi = self.units(UnitID.COLOSSUS).amount + self.already_pending(
            UnitID.COLOSSUS
        )
        total = max(1, stalkers + zealots + immortals + colossi)

        target_unit: Optional[UnitID] = None
        armored_sup, light_sup = self._enemy_armored_light_supply()
        need_col = (
            want_colossus
            and bool(self.structures(UnitID.ROBOTICSBAY).ready)
            and colossi < 6
            and colossi / total < comp[UnitID.COLOSSUS]["proportion"]
        )
        need_imm = (
            want_immortal
            and immortals < 8
            and immortals / total < comp[UnitID.IMMORTAL]["proportion"]
        )
        if need_col and need_imm:
            if light_sup >= LIGHT_TRIGGER and colossi == 0:
                target_unit = UnitID.COLOSSUS
            elif (
                armored_sup >= 1.5 * max(light_sup, 1.0)
                and immortals < colossi + 2
            ):
                target_unit = UnitID.IMMORTAL
            else:
                col_def = comp[UnitID.COLOSSUS]["proportion"] - colossi / total
                imm_def = comp[UnitID.IMMORTAL]["proportion"] - immortals / total
                target_unit = (
                    UnitID.IMMORTAL
                    if (
                        imm_def > col_def
                        or (imm_def == col_def and armored_sup >= light_sup)
                    )
                    else UnitID.COLOSSUS
                )
        elif need_col:
            target_unit = UnitID.COLOSSUS
        elif (
            want_immortal
            and self.structures(UnitID.ROBOTICSBAY).ready
            and immortals >= 2
            and colossi < 2
            and light_sup >= LIGHT_TRIGGER
        ):
            target_unit = UnitID.COLOSSUS
        elif need_imm:
            target_unit = UnitID.IMMORTAL

        if target_unit is None:
            self._robo_save_since = 0.0
            return (0, 0)

        supply_need = self.calculate_supply_cost(target_unit)
        if self.can_afford(target_unit) and self.supply_left >= supply_need:
            idle_robos.first.train(target_unit)
            self._robo_save_since = 0.0
            return (0, 0)

        army_supply = self.supply_used - self.supply_workers
        min_gas = 120 if target_unit == UnitID.COLOSSUS else 50
        want_save = (
            army_supply >= 12.0
            and (stalkers + zealots) >= 5
            and self.vespene >= min_gas
            and self.supply_left >= supply_need
            and self.time >= self._robo_save_cooldown_until
        )
        if not want_save:
            self._robo_save_since = 0.0
            return (0, 0)
        if self._robo_save_since == 0.0:
            self._robo_save_since = self.time
        elif self.time - self._robo_save_since > 8.0:
            self._robo_save_since = 0.0
            self._robo_save_cooldown_until = self.time + 10.0
            return (0, 0)
        return (
            (300, 200)
            if target_unit == UnitID.COLOSSUS
            else (275, 100)
        )

    def _train_stargate_units(self, comp: dict[UnitID, dict]) -> tuple[int, int]:
        """Train Tempests or Void Rays directly from idle Stargates when
        CAPITAL_AIR_COMP is active."""
        if UnitID.VOIDRAY not in comp:
            self._stargate_save_since = 0.0
            return (0, 0)
        idle_sgs = self.structures(UnitID.STARGATE).ready.idle
        if not idle_sgs:
            self._stargate_save_since = 0.0
            return (0, 0)
        want_tempest = self._seen_capital_air and bool(
            self.structures(UnitID.FLEETBEACON).ready
        )
        sg_unit = UnitID.TEMPEST if want_tempest else UnitID.VOIDRAY
        supply_need = 5 if want_tempest else 4
        if self.can_afford(sg_unit) and self.supply_left >= supply_need:
            idle_sgs.first.train(sg_unit)
            self._stargate_save_since = 0.0
            return (0, 0)
        army_supply = self.supply_used - self.supply_workers
        stalkers = self.units(UnitID.STALKER).amount + self.already_pending(
            UnitID.STALKER
        )
        sg_count = (
            self.units(UnitID.VOIDRAY).amount
            + self.already_pending(UnitID.VOIDRAY)
            + self.units(UnitID.TEMPEST).amount
            + self.already_pending(UnitID.TEMPEST)
        )
        want_save = (
            army_supply >= 8.0
            and stalkers >= 4
            and self.vespene >= 120
            and self.supply_left >= supply_need
            and self.time >= self._stargate_save_cooldown_until
        )
        if not want_save:
            self._stargate_save_since = 0.0
            return (0, 0)
        max_wait = 16.0 if (sg_count < 6 or self.vespene >= 250) else 8.0
        if self._stargate_save_since == 0.0:
            self._stargate_save_since = self.time
        elif self.time - self._stargate_save_since > max_wait:
            self._stargate_save_since = 0.0
            self._stargate_save_cooldown_until = self.time + (
                4.0 if self.vespene >= 250 else 8.0
            )
            return (0, 0)
        return (250, 175) if want_tempest else (250, 150)

    def _repair_unpowered_building_targets(self, prod_base: Point2) -> None:
        """Protect in-transit BuildingManager orders from unpowered tiles and
        shelled outer-expansion tiles."""
        ready_pylons = self.structures(UnitID.PYLON).ready
        tracker = self.mediator.get_building_tracker_dict
        if not tracker:
            return
        enemy_shooters = self.enemy_units.filter(
            lambda u: not u.is_memory
            and not u.is_hallucination
            and u.type_id not in WORKER_TYPES
            and u.type_id not in COMMON_UNIT_IGNORE_TYPES
            and (
                u.can_attack_ground
                or u.type_id
                in (
                    UnitID.ORACLE,
                    UnitID.BANSHEE,
                    UnitID.SIEGETANKSIEGED,
                    UnitID.WIDOWMINEBURROWED,
                    UnitID.LURKERMPBURROWED,
                )
            )
        )
        relocatable = {
            UnitID.GATEWAY,
            UnitID.CYBERNETICSCORE,
            UnitID.ROBOTICSFACILITY,
            UnitID.ROBOTICSBAY,
            UnitID.FORGE,
            UnitID.TWILIGHTCOUNCIL,
            UnitID.TEMPLARARCHIVE,
        }
        cancellable_outer = {
            UnitID.SHIELDBATTERY,
            UnitID.PHOTONCANNON,
            UnitID.ASSIMILATOR,
        }
        for wtag, info in list(tracker.items()):
            sid = info.get(ID)
            target = info.get(TARGET)
            if sid is None or not isinstance(target, Point2):
                continue
            already_placed = any(
                s.distance_to(target) < 1.5 for s in self.structures
            )
            if (
                self.build_order_runner.build_completed
                and not already_placed
                and target.distance_to(self.start_location) >= 18.0
                and (sid in relocatable or sid in cancellable_outer)
            ):
                shellers = [
                    e
                    for e in enemy_shooters
                    if e.distance_to(target) <= max(e.ground_range, 6.5) + 2.5
                ]
                sheller_supply = sum(
                    self.calculate_supply_cost(e.type_id) for e in shellers
                )
                if sheller_supply >= 3.0:
                    if (
                        sid in relocatable
                        and ready_pylons
                        and prod_base.distance_to(target) > 16.0
                    ):
                        safe_slot = self.mediator.request_building_placement(
                            base_location=prod_base,
                            structure_type=sid,
                            within_psionic_matrix=True,
                            production=True,
                        ) or self.mediator.request_building_placement(
                            base_location=prod_base,
                            structure_type=sid,
                            within_psionic_matrix=True,
                            production=False,
                        )
                        if safe_slot is not None:
                            info[TARGET] = safe_slot
                            continue
                    elif sid in cancellable_outer:
                        self.manager_hub.building_manager.remove_unit(wtag)
                        continue
            if (
                not ready_pylons
                or sid in (UnitID.PYLON, UnitID.NEXUS, UnitID.ASSIMILATOR)
                or any(p.distance_to(target) <= 6.2 for p in ready_pylons)
            ):
                continue
            powered = self.mediator.request_building_placement(
                base_location=prod_base,
                structure_type=sid,
                within_psionic_matrix=True,
                production=True,
            ) or self.mediator.request_building_placement(
                base_location=prod_base,
                structure_type=sid,
                within_psionic_matrix=True,
                production=False,
            )
            if powered is not None:
                info[TARGET] = powered

    def _macro(self) -> None:
        cyber_stalled = (
            self.time >= 90.0
            and bool(self.structures(UnitID.GATEWAY).ready)
            and not self.structure_present_or_pending(UnitID.CYBERNETICSCORE)
            and (self.minerals >= 150 or self._emergency)
        )
        in_main_breach = any(
            s.distance_to(self.start_location) < 26.0
            and s.type_id
            in (UnitID.PHOTONCANNON, UnitID.BUNKER, UnitID.PYLON)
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
        emergency_handoff = (
            self._emergency
            and not self._defense_opening
            and in_main_breach
            and bool(self.structure_present_or_pending(UnitID.CYBERNETICSCORE))
        )
        if not self.build_order_runner.build_completed and (
            self.time > BUILD_ORDER_DEADLINE
            or self.supply_used >= BUILD_ORDER_SUPPLY_CAP
            or cyber_stalled
            or emergency_handoff
        ):
            logger.warning(
                f"{self.time_formatted} build-order watchdog: forcing "
                f"handoff to macro (t={self.time:.0f} supply={self.supply_used})"
            )
            self.build_order_runner.set_build_completed()

        workers_per_gas = (
            1 if self.vespene > 1100 else (2 if self.vespene > 650 else 3)
        )
        self.register_behavior(
            Mining(
                workers_per_gas=workers_per_gas,
                vespene_boost=False,
                flee_at_health_perc=0.75,
                weight_safety_limit=8.0,
            )
        )

        prod_base: Point2 = self._production_base()
        self._morph_archons(prod_base)
        self._repair_unpowered_building_targets(prod_base)
        macro_plan: MacroPlan = MacroPlan()
        robo_u_g = 0
        enemy_cannons_near_home = any(
            s.type_id == UnitID.PHOTONCANNON
            and s.distance_to(self.start_location) < 42.0
            for s in self.enemy_structures
        )
        if self.build_order_runner.build_completed:
            if self._emergency:
                emerg_air = self._enemy_air_supply()
                emerg_armored = self._enemy_armored_light_supply()[0]
                emerg_stalkers = (
                    self.units(UnitID.STALKER).amount
                    + self.already_pending(UnitID.STALKER)
                )
                enemy_zealots = len(
                    self.mediator.get_enemy_army_dict[UnitID.ZEALOT]
                )
                enemy_marauders = len(
                    self.mediator.get_enemy_army_dict[UnitID.MARAUDER]
                )
                enemy_has_stargate = any(
                    s.type_id in (UnitID.STARGATE, UnitID.FLEETBEACON)
                    for s in self.enemy_structures
                )
                if (
                    emerg_air >= 4.0
                    or (enemy_has_stargate and emerg_armored < 8.0)
                ) and (emerg_air >= emerg_armored or emerg_stalkers < 8):
                    comp = ARMY_COMP
                elif self.structures(UnitID.ROBOTICSFACILITY).ready and (
                    emerg_armored >= 6.0 or enemy_cannons_near_home
                ):
                    comp = IMMORTAL_COMP
                else:
                    comp = (
                        ARMY_COMP
                        if (
                            (self._defense_opening and enemy_marauders < 2)
                            or (
                                self.enemy_race == Race.Terran
                                and enemy_marauders < 2
                            )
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
                        else self._emergency_comp
                    )
            elif self._all_in_read:
                comp = ARMY_COMP
            else:
                comp = self._choose_army_comp()

            macro_plan.add(AutoSupply(base_location=prod_base))
            if (
                self.supply_cap < 200
                and self.supply_used >= 44
                and self.minerals >= 100
            ):
                pend_pylons = self.already_pending(UnitID.PYLON) + (
                    1
                    if self.not_started_but_in_building_tracker(UnitID.PYLON)
                    else 0
                )
                supply_buf = min(
                    16,
                    4
                    + 2 * len(self.townhalls.ready)
                    + 2 * self.structures(UnitID.ROBOTICSFACILITY).ready.amount,
                )
                if (
                    self.supply_left + 8 * pend_pylons < supply_buf
                    and pend_pylons < 2
                ):
                    pylon_base = (
                        prod_base
                        if pend_pylons == 0 or len(self.townhalls.ready) <= 1
                        else self.townhalls.ready.furthest_to(
                            prod_base
                        ).position
                    )
                    macro_plan.add(
                        BuildStructure(
                            base_location=pylon_base,
                            structure_id=UnitID.PYLON,
                            production=False,
                        )
                    )

            has_gate = bool(
                self.structures(UnitID.GATEWAY).ready
                or self.structures(UnitID.WARPGATE).ready
            )
            need_cyber_rebuild = (
                has_gate
                and not self.structure_present_or_pending(UnitID.CYBERNETICSCORE)
            )
            gates_total = (
                self.structures(UnitID.GATEWAY).amount
                + self.structures(UnitID.WARPGATE).amount
                + self.already_pending(UnitID.GATEWAY)
            )
            emerg_army_supply = self.supply_used - self.supply_workers
            need_emergency_robo = (
                self._emergency
                and self.structures(UnitID.CYBERNETICSCORE).ready
                and not self.structures(UnitID.ROBOTICSFACILITY)
                and (
                    (
                        self.time >= 180.0
                        and gates_total >= 4
                        and emerg_army_supply >= 8.0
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
                        and self.enemy_race
                        in (Race.Terran, Race.Protoss, Race.Random)
                        and (
                            not self._serious_home_threat()
                            or (gates_total >= 2 and self.vespene >= 175)
                        )
                    )
                )
            )
            need_detection_robo = (
                self._need_detection
                and self.structures(UnitID.CYBERNETICSCORE).ready
                and not self.structures(UnitID.ROBOTICSFACILITY)
            )
            need_urgent_3x3 = (
                need_cyber_rebuild
                or need_detection_robo
                or need_emergency_robo
            )
            has_prod_3x3 = (
                self.mediator.request_building_placement(
                    base_location=prod_base,
                    structure_type=UnitID.GATEWAY,
                    within_psionic_matrix=True,
                    reserve_placement=False,
                    production=True,
                )
                is not None
            )
            has_any_3x3 = has_prod_3x3 or (
                self.mediator.request_building_placement(
                    base_location=prod_base,
                    structure_type=UnitID.ROBOTICSFACILITY,
                    within_psionic_matrix=True,
                    reserve_placement=False,
                    production=False,
                )
                is not None
            )

            if (
                not self.already_pending(UnitID.PYLON)
                and not self.not_started_but_in_building_tracker(UnitID.PYLON)
                and (
                    (self.minerals >= 350 and not has_prod_3x3)
                    or (
                        need_urgent_3x3
                        and self.minerals >= 100
                        and not has_any_3x3
                    )
                )
            ):
                macro_plan.add(
                    BuildStructure(
                        base_location=prod_base,
                        structure_id=UnitID.PYLON,
                        production=True,
                    )
                )

            obs_m, obs_g = self._train_observers(urgent_only=True)
            if UnitID.VOIDRAY in comp:
                sg_u_m, sg_u_g = (
                    (0, 0) if obs_m else self._train_stargate_units(comp)
                )
                robo_u_m, robo_u_g = (
                    (0, 0)
                    if (obs_m or sg_u_m)
                    else self._train_robo_units(comp)
                )
            else:
                robo_u_m, robo_u_g = (
                    (0, 0) if obs_m else self._train_robo_units(comp)
                )
                sg_u_m, sg_u_g = (0, 0)
            if not (obs_m or robo_u_m or sg_u_m):
                self._train_observers(urgent_only=False)

            reserve_m = max(obs_m, robo_u_m, sg_u_m)
            reserve_g = max(obs_g, robo_u_g, sg_u_g)

            hold_cyber_m = False
            if need_cyber_rebuild:
                macro_plan.add(
                    BuildStructure(
                        base_location=prod_base,
                        structure_id=UnitID.CYBERNETICSCORE,
                        to_count=1,
                        production=has_prod_3x3,
                    )
                )
                hold_cyber_m = not (
                    self._emergency
                    and (self.supply_used - self.supply_workers) < 6.0
                    and bool(self.structures(UnitID.GATEWAY).ready.idle)
                )
                if hold_cyber_m:
                    reserve_m = max(reserve_m, 150)

            if need_detection_robo:
                macro_plan.add(
                    BuildStructure(
                        base_location=prod_base,
                        structure_id=UnitID.ROBOTICSFACILITY,
                        to_count=1,
                        production=has_prod_3x3,
                    )
                )
                reserve_m = max(reserve_m, 175)
                reserve_g = max(reserve_g, 100)

            home_threat_pos = self._home_threat()
            static_contain_sup = self._fortified_static_supply(
                self.start_location, 42.0
            )
            home_threat_supply = (
                (
                    sum(
                        self.calculate_supply_cost(u.type_id)
                        for u in self.enemy_units
                        if not u.is_memory
                        and not u.is_hallucination
                        and u.type_id not in WORKER_TYPES
                        and u.type_id not in COMMON_UNIT_IGNORE_TYPES
                        and any(
                            u.distance_to(th) < 22.0 for th in self.townhalls
                        )
                    )
                    if home_threat_pos is not None
                    else 0.0
                )
                + static_contain_sup
            )
            posthold_expand = (
                (self._emergency or self._all_in_read)
                and static_contain_sup < 6.0
                and (
                    self._won_the_hold()
                    or (
                        self.time >= 360.0
                        and emerg_army_supply >= 14.0
                        and (
                            (
                                home_threat_pos is None
                                and static_contain_sup == 0.0
                            )
                            or (
                                emerg_army_supply >= 16.0
                                and home_threat_supply < 0.35 * emerg_army_supply
                            )
                        )
                    )
                )
                and len(self.townhalls) < 2
                and not self.already_pending(UnitID.NEXUS)
            )
            if posthold_expand and not self._posthold_logged:
                self._posthold_logged = True
                logger.warning(
                    f"{self.time_formatted} POST-HOLD: won the defense, "
                    f"converting - taking the natural"
                )
            if posthold_expand:
                macro_plan.add(ExpansionController(to_count=2, max_pending=1))
            elif self._emergency:
                early_gate_priority = (
                    bool(self.structures(UnitID.GATEWAY).ready.idle)
                    and (self.supply_used - self.supply_workers) < 12.0
                    and self.minerals < 225
                )
                ramp_top = self.main_base_ramp.top_center
                ramp_batteries = sum(
                    1
                    for s in self.structures(UnitID.SHIELDBATTERY)
                    if s.distance_to(ramp_top) < 10.0
                    or s.distance_to(self.start_location) < 17.0
                )
                want_ramp_batteries = (
                    2
                    if (
                        (
                            enemy_cannons_near_home
                            or self._enemy_air_supply() >= 4.0
                        )
                        and emerg_army_supply >= 6.0
                    )
                    else 1
                )
                if (
                    len(self.townhalls.ready) <= 1
                    and self.structures(UnitID.CYBERNETICSCORE).ready
                    and ramp_batteries < want_ramp_batteries
                    and not self.already_pending(UnitID.SHIELDBATTERY)
                    and not self.not_started_but_in_building_tracker(
                        UnitID.SHIELDBATTERY
                    )
                ):
                    macro_plan.add(
                        BuildStructure(
                            base_location=self.start_location,
                            structure_id=UnitID.SHIELDBATTERY,
                            closest_to=ramp_top,
                            production=False,
                        )
                    )
                if (
                    need_emergency_robo
                    and not need_detection_robo
                    and self.vespene >= 100
                ):
                    macro_plan.add(
                        BuildStructure(
                            base_location=prod_base,
                            structure_id=UnitID.ROBOTICSFACILITY,
                            to_count=1,
                            production=has_prod_3x3,
                        )
                    )
                    if not self._home_threat() or (
                        emerg_army_supply >= 4.0
                        and gates_total >= 2
                        and self.vespene >= 175
                    ):
                        reserve_m = max(reserve_m, 175)
                        reserve_g = max(reserve_g, 100)
                elif (
                    self.time >= 260.0
                    and gates_total >= 3
                    and emerg_army_supply >= 14.0
                    and bool(self.structures(UnitID.ROBOTICSFACILITY))
                    and not self.structure_present_or_pending(
                        UnitID.TWILIGHTCOUNCIL
                    )
                    and not self.not_started_but_in_building_tracker(
                        UnitID.TWILIGHTCOUNCIL
                    )
                    and self.minerals - reserve_m >= 150
                    and self.vespene - reserve_g >= 100
                ):
                    macro_plan.add(
                        BuildStructure(
                            base_location=prod_base,
                            structure_id=UnitID.TWILIGHTCOUNCIL,
                            to_count=1,
                            production=has_prod_3x3,
                        )
                    )

                free_m = self.minerals - reserve_m
                free_g = self.vespene - reserve_g
                if (reserve_m == 0 and reserve_g == 0) or (
                    free_m >= 125 and free_g >= 50
                ):
                    macro_plan.add(SpawnController(comp))
                elif free_m >= 250 and UnitID.ZEALOT in comp:
                    macro_plan.add(
                        SpawnController(
                            {UnitID.ZEALOT: {"proportion": 1.0, "priority": 0}}
                        )
                    )

                pause_emerg_probes = (
                    (
                        hold_cyber_m
                        and self.minerals < 175
                        and self.workers.amount >= 14
                    )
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
                )
                if not pause_emerg_probes:
                    emerg_worker_cap = (
                        34
                        if (
                            len(self.townhalls.ready) >= 2
                            and not self._defense_opening
                        )
                        else 28
                    )
                    macro_plan.add(
                        BuildWorkers(
                            to_count=min(
                                emerg_worker_cap, 22 * len(self.townhalls)
                            )
                        )
                    )
                if free_m >= 75:
                    if self.structures(UnitID.CYBERNETICSCORE).amount > 0:
                        emerg_gas = (
                            1
                            if (self.time < 210.0 and emerg_army_supply < 8.0)
                            else (
                                2
                                if (
                                    self.vespene >= 100
                                    or self.supply_workers < 32
                                )
                                else min(4, len(self.townhalls) * 2)
                            )
                        )
                        if (
                            not early_gate_priority
                            or self.gas_buildings.amount < 2
                        ):
                            macro_plan.add(
                                GasBuildingController(to_count=emerg_gas)
                            )
                    gates_now = (
                        self.structures(UnitID.GATEWAY).amount
                        + self.structures(UnitID.WARPGATE).amount
                        + self.already_pending(UnitID.GATEWAY)
                    )
                    early_1base_cap = (
                        len(self.townhalls) <= 1
                        and self.time < 240.0
                        and gates_now >= 3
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
                gates_emerg_total = (
                    self.structures(UnitID.GATEWAY).amount
                    + self.structures(UnitID.WARPGATE).amount
                    + self.already_pending(UnitID.GATEWAY)
                )
                emerg_gate_min_m = (
                    200
                    if (len(self.townhalls) >= 2 and gates_emerg_total < 4)
                    else 300
                )
                if (
                    free_m >= emerg_gate_min_m
                    and not early_gate_priority
                    and self.supply_left >= 2
                ):
                    gates = (
                        self.structures(UnitID.GATEWAY).amount
                        + self.structures(UnitID.WARPGATE).amount
                    )
                    pending_gates = self.already_pending(UnitID.GATEWAY)
                    target_gates = (
                        3
                        if (len(self.townhalls) <= 1 and self.time < 240.0)
                        else min(8, max(4, 3 * len(self.townhalls)))
                    )
                    if (
                        gates + pending_gates < target_gates
                        and pending_gates < 2
                    ):
                        macro_plan.add(
                            BuildStructure(
                                base_location=prod_base,
                                structure_id=UnitID.GATEWAY,
                                production=has_prod_3x3,
                            )
                        )
                if (
                    len(self.townhalls.ready) >= 2
                    and free_m >= 100
                    and not early_gate_priority
                    and not self._home_threat()
                ):
                    macro_plan.add(
                        ProtossStaticDefence(
                            pylons_per_base=1,
                            photon_cannons_per_base=0,
                            shield_batteries_per_base=1,
                        )
                    )
            else:
                army_supply = self.supply_used - self.supply_workers
                two_base_hold = self._unexpanded_two_base_hold
                if not (
                    self._serious_home_threat() and self.supply_workers >= 36
                ):
                    if two_base_hold and army_supply < 30.0:
                        worker_target = 38
                    else:
                        worker_target = min(
                            80,
                            22 * len(self.townhalls)
                            + (
                                6
                                if (
                                    len(self.townhalls) >= 3
                                    and self.time >= 420.0
                                )
                                else 0
                            ),
                        )
                    macro_plan.add(BuildWorkers(to_count=worker_target))

                desired_bases = self._desired_bases(army_supply)
                need_expand = (
                    not self._all_in_read
                    and not self._serious_home_threat()
                    and len(self.townhalls) < desired_bases
                    and not self.already_pending(UnitID.NEXUS)
                )
                if need_expand:
                    macro_plan.add(
                        ExpansionController(
                            to_count=desired_bases, max_pending=1
                        )
                    )

                can_pause_for_tech = (
                    not self._serious_home_threat() or army_supply >= 20.0
                )
                macro_robo_ready = (
                    len(self.townhalls.ready) >= 2
                    and self.time
                    >= (
                        190.0
                        if self.enemy_race
                        in (Race.Terran, Race.Protoss, Race.Random)
                        else 240.0
                    )
                    and self.supply_workers >= 22
                    and self.vespene >= 100
                    and self._enemy_air_supply() < 8.0
                )
                want_robo = (
                    UnitID.IMMORTAL in comp
                    or UnitID.COLOSSUS in comp
                    or macro_robo_ready
                )
                urgent_first_robo = (
                    want_robo
                    and not self.structures(UnitID.ROBOTICSFACILITY)
                    and self.vespene >= 250
                    and len(self.townhalls) >= 2
                )
                urgent_robo_bay = (
                    UnitID.COLOSSUS in comp
                    and bool(self.structures(UnitID.ROBOTICSFACILITY).ready)
                    and not self.structures(UnitID.ROBOTICSBAY)
                    and self.vespene >= 250
                    and len(self.townhalls) >= 2
                )
                urgent_cap_air = self._seen_capital_air and (
                    not self.structure_present_or_pending(UnitID.STARGATE)
                    or (
                        bool(self.structures(UnitID.STARGATE).ready)
                        and len(self.townhalls) >= 3
                        and not self.structure_present_or_pending(
                            UnitID.FLEETBEACON
                        )
                    )
                )
                urgent_tech = (
                    urgent_first_robo or urgent_robo_bay or urgent_cap_air
                )
                if need_expand and not urgent_tech:
                    reserve_m = max(reserve_m, 400)

                if (
                    (not need_expand or urgent_tech)
                    and not self._all_in_read
                    and (
                        not self._serious_home_threat() or army_supply >= 16.0
                    )
                    and army_supply
                    >= (
                        4.0
                        if (
                            macro_robo_ready
                            and not self.structures(UnitID.ROBOTICSFACILITY)
                        )
                        else 6.0
                    )
                    and self.structures(UnitID.CYBERNETICSCORE).ready
                ):
                    sgs_now = self.structures(UnitID.STARGATE).amount
                    pend_sgs = self.already_pending(UnitID.STARGATE)
                    target_cap_sgs = (
                        3
                        if (len(self.townhalls) >= 4 and self.vespene >= 250)
                        else 2
                    )
                    if want_robo and not self.structures(
                        UnitID.ROBOTICSFACILITY
                    ):
                        macro_plan.add(
                            BuildStructure(
                                base_location=prod_base,
                                structure_id=UnitID.ROBOTICSFACILITY,
                                to_count=1,
                                production=has_prod_3x3,
                            )
                        )
                        if can_pause_for_tech and self.vespene >= 50:
                            reserve_m = max(reserve_m, 175)
                            reserve_g = max(reserve_g, 100)
                    elif (
                        UnitID.VOIDRAY in comp
                        and not self.structures(UnitID.STARGATE)
                        and not pend_sgs
                        and not self.not_started_but_in_building_tracker(
                            UnitID.STARGATE
                        )
                    ):
                        macro_plan.add(
                            BuildStructure(
                                base_location=prod_base,
                                structure_id=UnitID.STARGATE,
                                to_count=1,
                                production=has_prod_3x3,
                            )
                        )
                        if can_pause_for_tech and self.vespene >= 75:
                            reserve_m = max(reserve_m, 175)
                            reserve_g = max(reserve_g, 150)
                    elif (
                        self._seen_capital_air
                        and bool(self.structures(UnitID.STARGATE).ready)
                        and len(self.townhalls) >= 3
                        and not self.structures(UnitID.FLEETBEACON)
                        and not self.already_pending(UnitID.FLEETBEACON)
                        and not self.not_started_but_in_building_tracker(
                            UnitID.FLEETBEACON
                        )
                    ):
                        macro_plan.add(
                            BuildStructure(
                                base_location=prod_base,
                                structure_id=UnitID.FLEETBEACON,
                                to_count=1,
                                production=False,
                            )
                        )
                        if can_pause_for_tech and self.vespene >= 150:
                            reserve_m = max(reserve_m, 300)
                            reserve_g = max(reserve_g, 200)
                    elif (
                        UnitID.VOIDRAY in comp
                        and len(self.townhalls) >= 3
                        and (
                            not self._seen_capital_air
                            or self.structure_present_or_pending(
                                UnitID.FLEETBEACON
                            )
                        )
                        and sgs_now + pend_sgs < target_cap_sgs
                        and pend_sgs == 0
                        and not self.not_started_but_in_building_tracker(
                            UnitID.STARGATE
                        )
                        and self.vespene >= 150
                    ):
                        macro_plan.add(
                            BuildStructure(
                                base_location=prod_base,
                                structure_id=UnitID.STARGATE,
                                production=has_prod_3x3,
                            )
                        )
                        if can_pause_for_tech:
                            reserve_m = max(reserve_m, 175)
                            reserve_g = max(reserve_g, 150)
                    elif (
                        UnitID.COLOSSUS in comp
                        and self.structures(UnitID.ROBOTICSFACILITY).ready
                        and not self.structures(UnitID.ROBOTICSBAY)
                    ):
                        macro_plan.add(
                            BuildStructure(
                                base_location=prod_base,
                                structure_id=UnitID.ROBOTICSBAY,
                                to_count=1,
                                production=has_prod_3x3,
                            )
                        )
                        if can_pause_for_tech and self.vespene >= 75:
                            reserve_m = max(reserve_m, 175)
                            reserve_g = max(reserve_g, 150)
                    elif (
                        UnitID.COLOSSUS in comp
                        and can_pause_for_tech
                        and self.structures(UnitID.ROBOTICSBAY).ready.idle
                        and UpgradeId.EXTENDEDTHERMALLANCE
                        not in self.state.upgrades
                        and not self.already_pending_upgrade(
                            UpgradeId.EXTENDEDTHERMALLANCE
                        )
                        and self.vespene >= 100
                    ):
                        reserve_m = max(reserve_m, 150)
                        reserve_g = max(reserve_g, 150)

                    # Decoupled TwilightCouncil (04:20+).
                    if (
                        not need_expand
                        and self.time >= 260.0
                        and len(self.townhalls.ready) >= 2
                        and bool(self.structures(UnitID.ROBOTICSFACILITY))
                        and not self.structures(UnitID.TWILIGHTCOUNCIL)
                        and not self.already_pending(UnitID.TWILIGHTCOUNCIL)
                        and not self.not_started_but_in_building_tracker(
                            UnitID.TWILIGHTCOUNCIL
                        )
                        and not self._serious_home_threat()
                        and army_supply >= 10.0
                        and self.vespene >= 100
                    ):
                        macro_plan.add(
                            BuildStructure(
                                base_location=prod_base,
                                structure_id=UnitID.TWILIGHTCOUNCIL,
                                to_count=1,
                                production=False,
                            )
                        )
                        if reserve_m == 0 and can_pause_for_tech:
                            reserve_m = 150
                            reserve_g = max(reserve_g, 100)

                    # Gas-floating 2nd/3rd RoboticsFacility reservation FIRST so
                    # TemplarArchives never delays Robo #2 or Charge at 05:45.
                    want_multi_robo = (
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
                        and (self.time >= 345.0 or len(self.townhalls) >= 3)
                        and (army_supply >= 18.0 or self.vespene >= 300)
                    ):
                        target_robos = 2
                    if len(self.townhalls) >= 3 and (
                        army_supply >= 44.0 or self.vespene >= 500
                    ):
                        target_robos = 3
                    if (
                        not need_expand
                        and want_multi_robo
                        and robos_now >= 1
                        and robos_now + pend_robos < target_robos
                        and pend_robos == 0
                        and not self.not_started_but_in_building_tracker(
                            UnitID.ROBOTICSFACILITY
                        )
                        and not self._serious_home_threat()
                        and (
                            self.vespene >= 275
                            or (
                                self.vespene >= 125
                                and self.minerals - reserve_m >= 325
                            )
                        )
                    ):
                        macro_plan.add(
                            BuildStructure(
                                base_location=prod_base,
                                structure_id=UnitID.ROBOTICSFACILITY,
                                production=has_prod_3x3,
                            )
                        )
                        if (
                            self.vespene >= 275
                            and reserve_m == 0
                            and can_pause_for_tech
                        ):
                            reserve_m = 175
                            reserve_g = max(reserve_g, 100)

                    # Decoupled TemplarArchives on 3+ ready bases once Robo #2
                    # and Charge are underway (drains late-game vespene into
                    # Archons via WarpGates without slowing 05:45 Robo #2).
                    enemy_archons_seen = len(
                        self.mediator.get_enemy_army_dict[UnitID.ARCHON]
                    )
                    charge_underway = (
                        UpgradeId.CHARGE in self.state.upgrades
                        or self.already_pending_upgrade(UpgradeId.CHARGE)
                    )
                    if (
                        not need_expand
                        and UnitID.VOIDRAY not in comp
                        and (self.time >= 390.0 or enemy_archons_seen >= 2)
                        and len(self.townhalls.ready) >= 3
                        and army_supply >= 26.0
                        and (robos_now + pend_robos >= 2 or enemy_archons_seen >= 2)
                        and (charge_underway or enemy_archons_seen >= 2)
                        and bool(self.structures(UnitID.TWILIGHTCOUNCIL).ready)
                        and not self.structure_present_or_pending(
                            UnitID.TEMPLARARCHIVE
                        )
                        and not self.not_started_but_in_building_tracker(
                            UnitID.TEMPLARARCHIVE
                        )
                        and not self._serious_home_threat()
                        and (self.vespene >= 225 or enemy_archons_seen >= 1)
                    ):
                        macro_plan.add(
                            BuildStructure(
                                base_location=prod_base,
                                structure_id=UnitID.TEMPLARARCHIVE,
                                to_count=1,
                                production=False,
                            )
                        )
                        if (
                            reserve_m == 0
                            and can_pause_for_tech
                            and self.vespene >= 200
                        ):
                            reserve_m = 150
                            reserve_g = max(reserve_g, 150)

                idle_twi = self.structures(UnitID.TWILIGHTCOUNCIL).ready.idle
                need_blink = (
                    UpgradeId.BLINKTECH not in self.state.upgrades
                    and not self.already_pending_upgrade(UpgradeId.BLINKTECH)
                )
                need_charge = (
                    UpgradeId.BLINKTECH in self.state.upgrades
                    and UpgradeId.CHARGE not in self.state.upgrades
                    and not self.already_pending_upgrade(UpgradeId.CHARGE)
                    and len(self.townhalls) >= 2
                    and (
                        self._enemy_air_supply() < 16.0
                        or self._enemy_armored_light_supply()[0] >= 12.0
                    )
                )
                if (
                    reserve_m == 0
                    and bool(idle_twi)
                    and (need_blink or need_charge)
                    and self.vespene >= 125
                    and army_supply >= 10.0
                    and not self._serious_home_threat()
                ):
                    twi_cost = 150 if need_blink else 100
                    reserve_m = max(reserve_m, twi_cost)
                    reserve_g = max(reserve_g, twi_cost)

                tracker = self.mediator.get_building_tracker_dict
                fresh_upgrade_bldg = any(
                    info.get(ID) in (UnitID.FORGE, UnitID.TWILIGHTCOUNCIL)
                    and self.time - info.get(TIME_ORDER_COMMENCED, 0.0) < 15.0
                    for info in tracker.values()
                )
                if (
                    reserve_m == 0
                    and fresh_upgrade_bldg
                    and not self._serious_home_threat()
                ):
                    reserve_m = max(reserve_m, 150)

                # Tier 5: Saturation-driven Gateway floor (+ 5-6 Gate boost vs
                # unexpanded 1-base opponents on 2 bases).
                cur_gates = (
                    self.structures(UnitID.GATEWAY).amount
                    + self.structures(UnitID.WARPGATE).amount
                )
                pend_gates = self.already_pending(UnitID.GATEWAY)
                min_gates = 0
                if (
                    len(self.townhalls.ready) >= 2
                    and self.structures(UnitID.CYBERNETICSCORE).ready
                    and not self._all_in_read
                ):
                    if (
                        self.supply_workers >= 66
                        and len(self.townhalls.ready) >= 4
                    ):
                        min_gates = 10
                    elif (
                        self.supply_workers >= 52
                        and len(self.townhalls.ready) >= 3
                    ):
                        min_gates = 8
                    elif self.supply_workers >= 38:
                        min_gates = 6
                    elif self.supply_workers >= 29:
                        min_gates = 4
                    elif self.supply_workers >= 24:
                        min_gates = 3
                    if two_base_hold:
                        min_gates = max(
                            min_gates,
                            6
                            if self.supply_workers >= 33
                            else (5 if self.supply_workers >= 27 else 0),
                        )
                need_floor_gate = (
                    cur_gates + pend_gates < min_gates and pend_gates == 0
                )
                if (
                    need_floor_gate
                    and not self.not_started_but_in_building_tracker(
                        UnitID.GATEWAY
                    )
                    and self.minerals - reserve_m >= 150
                ):
                    macro_plan.add(
                        BuildStructure(
                            base_location=prod_base,
                            structure_id=UnitID.GATEWAY,
                            production=has_prod_3x3,
                        )
                    )
                if (
                    need_floor_gate
                    and reserve_m == 0
                    and not self._serious_home_threat()
                    and army_supply >= 8.0
                ):
                    reserve_m = 150

                free_m = self.minerals - reserve_m
                free_g = self.vespene - reserve_g

                if (
                    self.time > UPGRADES_AFTER
                    and army_supply >= 16
                    and (
                        len(self.townhalls.ready) < 2
                        or cur_gates + pend_gates >= 3
                    )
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
                        and cur_gates + pend_gates >= 5
                        and self.time > 360.0
                        and army_supply >= 24.0
                        and not self._serious_home_threat()
                        and self.structures(UnitID.FORGE).amount == 1
                        and not self.already_pending(UnitID.FORGE)
                        and not self.not_started_but_in_building_tracker(
                            UnitID.FORGE
                        )
                        and free_m >= 200
                    ):
                        macro_plan.add(
                            BuildStructure(
                                base_location=prod_base,
                                structure_id=UnitID.FORGE,
                                to_count=2,
                            )
                        )

                gw_only = {
                    k: v
                    for k, v in comp.items()
                    if k
                    not in (
                        UnitID.IMMORTAL,
                        UnitID.COLOSSUS,
                        UnitID.VOIDRAY,
                    )
                }
                gw_sum = sum(v["proportion"] for v in gw_only.values())
                if gw_only and gw_sum > 0:
                    spawn_comp = {
                        k: {
                            "proportion": v["proportion"] / gw_sum,
                            "priority": v["priority"],
                        }
                        for k, v in gw_only.items()
                    }
                else:
                    spawn_comp = dict(comp)

                enemy_dict = self.mediator.get_enemy_army_dict
                want_ht_archons = (
                    bool(self.structures(UnitID.TEMPLARARCHIVE).ready)
                    and UnitID.VOIDRAY not in comp
                    and not (obs_m or robo_u_m)
                    and free_g >= 200
                    and self.units(UnitID.ARCHON).amount < 8
                    and (
                        not self.structures(UnitID.ROBOTICSFACILITY).ready.idle
                        or free_g >= 300
                        or len(enemy_dict[UnitID.ARCHON]) >= 2
                    )
                )
                if want_ht_archons:
                    ht_share = 0.24
                    spawn_comp = {
                        k: {
                            "proportion": v["proportion"] * (1.0 - ht_share),
                            "priority": v["priority"] + 1,
                        }
                        for k, v in spawn_comp.items()
                    }
                    spawn_comp[UnitID.HIGHTEMPLAR] = {
                        "proportion": ht_share,
                        "priority": 0,
                    }

                anti_zealot_splash = (
                    len(enemy_dict[UnitID.COLOSSUS]) >= 2
                    or len(enemy_dict[UnitID.ARCHON]) >= 2
                )
                if (reserve_m == 0 and reserve_g == 0) or (
                    free_m >= 125 and free_g >= 50
                ):
                    macro_plan.add(SpawnController(spawn_comp))
                elif (
                    free_m >= 275
                    and UnitID.ZEALOT in spawn_comp
                    and (
                        (free_m >= 600 and not anti_zealot_splash)
                        or self.units(UnitID.ZEALOT).amount
                        <= self.units(UnitID.STALKER).amount
                    )
                ):
                    macro_plan.add(
                        SpawnController(
                            {UnitID.ZEALOT: {"proportion": 1.0, "priority": 0}}
                        )
                    )

                if reserve_m == 0 or free_m >= 150:
                    macro_plan.add(
                        ProductionController(comp, base_location=prod_base)
                    )

                if free_m >= 350:
                    gates = (
                        self.structures(UnitID.GATEWAY).amount
                        + self.structures(UnitID.WARPGATE).amount
                    )
                    pending_gates = self.already_pending(UnitID.GATEWAY)
                    per_base = (
                        3 * len(self.townhalls)
                        if (army_supply >= 36.0 or two_base_hold)
                        else 2 * len(self.townhalls) + 1
                    )
                    target_gates = min(14, max(4, per_base))
                    if (
                        gates + pending_gates < target_gates
                        and pending_gates < 2
                    ):
                        macro_plan.add(
                            BuildStructure(
                                base_location=prod_base,
                                structure_id=UnitID.GATEWAY,
                                production=has_prod_3x3,
                            )
                        )

                # Front Natural 2nd Shield Battery during 2-base hold vs 1-base
                # opponent (absorbs 5-Rax Stim / 6-Gate Stalker-Adept pushes).
                if (
                    two_base_hold
                    and len(self.townhalls.ready) >= 2
                    and cur_gates + pend_gates >= 4
                    and free_m >= 100
                    and not self.already_pending(UnitID.SHIELDBATTERY)
                    and not self.not_started_but_in_building_tracker(
                        UnitID.SHIELDBATTERY
                    )
                ):
                    front_th = min(
                        self.townhalls.ready,
                        key=lambda th: th.distance_to(
                            self.game_info.map_center
                        ),
                    )
                    if (
                        self.structures(UnitID.SHIELDBATTERY)
                        .closer_than(14.0, front_th)
                        .amount
                        < 2
                    ):
                        macro_plan.add(
                            BuildStructure(
                                base_location=front_th.position,
                                structure_id=UnitID.SHIELDBATTERY,
                                closest_to=front_th.position.towards(
                                    self.game_info.map_center, 5.0
                                ),
                                production=False,
                            )
                        )

                early_gate_priority = (
                    bool(self.structures(UnitID.GATEWAY).ready.idle)
                    and army_supply < 12.0
                    and self.minerals < 225
                )
                want_harass_cannon_tech = (
                    bool(enemy_dict[UnitID.BANSHEE])
                    or bool(enemy_dict[UnitID.ORACLE])
                    or bool(enemy_dict[UnitID.DARKTEMPLAR])
                    or bool(enemy_dict[UnitID.MUTALISK])
                    or any(
                        s.type_id
                        in (UnitID.STARPORTTECHLAB, UnitID.DARKSHRINE)
                        for s in self.enemy_structures
                    )
                )
                if (
                    want_harass_cannon_tech
                    and len(self.townhalls.ready) >= 2
                    and army_supply >= 8.0
                    and free_m >= 150
                    and not self.structure_present_or_pending(UnitID.FORGE)
                    and not self.not_started_but_in_building_tracker(
                        UnitID.FORGE
                    )
                ):
                    macro_plan.add(
                        BuildStructure(
                            base_location=prod_base,
                            structure_id=UnitID.FORGE,
                            to_count=1,
                            production=False,
                        )
                    )
                want_base_cannon = (
                    bool(self.structures(UnitID.FORGE).ready)
                    and want_harass_cannon_tech
                )
                if (
                    not early_gate_priority
                    and free_m >= (150 if want_base_cannon else 100)
                    and (not self._home_threat() or want_base_cannon)
                ):
                    macro_plan.add(
                        ProtossStaticDefence(
                            pylons_per_base=1,
                            photon_cannons_per_base=1 if want_base_cannon else 0,
                            shield_batteries_per_base=1,
                        )
                    )
                if (
                    not self._all_in_read
                    and not need_expand
                    and not two_base_hold
                    and free_m >= 400
                    and not self._home_threat()
                ):
                    extra_expand = (
                        1
                        if (free_m >= 700 and army_supply >= 32.0)
                        else 0
                    )
                    macro_plan.add(
                        ExpansionController(
                            to_count=min(6, desired_bases + extra_expand),
                            max_pending=1,
                        )
                    )
                gas_cap = (
                    2
                    if (self.supply_workers < 30 and self.vespene >= 100)
                    else min(8, len(self.townhalls) * 2)
                )
                if (
                    (not early_gate_priority or self.gas_buildings.amount < 2)
                    and (free_m >= 75 or self.vespene < 150)
                    and self.vespene < 500
                ):
                    macro_plan.add(GasBuildingController(to_count=gas_cap))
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
        if robo_u_g == 0 or self.vespene - robo_u_g >= 150:
            self._research_forge_and_twilight()
        self.register_behavior(macro_plan)
        self._chrono_production()

    async def _fallback_build_robo(self) -> None:
        """Native python-sc2 placement failsafe for urgent RoboticsFacility
        when all precalculated ares 3x3 slots at prod_base are occupied."""
        if self.state.game_loop % 8 != 0:
            return
        gates_total = (
            self.structures(UnitID.GATEWAY).amount
            + self.structures(UnitID.WARPGATE).amount
            + self.already_pending(UnitID.GATEWAY)
        )
        urgent = self._need_detection or (
            self._emergency and self.time >= 210.0 and gates_total >= 4
        )
        if (
            not urgent
            or not self.structures(UnitID.CYBERNETICSCORE).ready
            or self.structure_present_or_pending(UnitID.ROBOTICSFACILITY)
            or self.not_started_but_in_building_tracker(UnitID.ROBOTICSFACILITY)
            or not self.can_afford(UnitID.ROBOTICSFACILITY)
        ):
            return
        pylons = self.structures(UnitID.PYLON).ready
        if not pylons:
            return
        prod_base = self._production_base()
        if (
            self.mediator.request_building_placement(
                base_location=prod_base,
                structure_type=UnitID.ROBOTICSFACILITY,
                within_psionic_matrix=True,
                reserve_placement=False,
                production=False,
            )
            is not None
        ):
            return
        anchor = pylons.closest_to(prod_base).position
        await self.build(UnitID.ROBOTICSFACILITY, near=anchor)

    def _research_warpgate(self) -> None:
        """Start Warp Gate research as soon as Cybernetics Core completes."""
        if (
            UpgradeId.WARPGATERESEARCH in self.state.upgrades
            or self.already_pending_upgrade(UpgradeId.WARPGATERESEARCH)
            or not self.can_afford(UpgradeId.WARPGATERESEARCH)
        ):
            return
        idle_cores = self.structures(UnitID.CYBERNETICSCORE).ready.idle
        if idle_cores:
            idle_cores.first.research(UpgradeId.WARPGATERESEARCH)

    def _research_thermal_lance(self) -> None:
        """Start Extended Thermal Lance as soon as Robotics Bay completes."""
        if (
            UpgradeId.EXTENDEDTHERMALLANCE in self.state.upgrades
            or self.already_pending_upgrade(UpgradeId.EXTENDEDTHERMALLANCE)
            or not self.can_afford(UpgradeId.EXTENDEDTHERMALLANCE)
        ):
            return
        if (
            UnitID.COLOSSUS not in self._choose_army_comp()
            and not self.units(UnitID.COLOSSUS)
            and not self.already_pending(UnitID.COLOSSUS)
        ):
            return
        idle_bays = self.structures(UnitID.ROBOTICSBAY).ready.idle
        if idle_bays:
            idle_bays.first.research(UpgradeId.EXTENDEDTHERMALLANCE)

    def _research_forge_and_twilight(self) -> None:
        """Keep already-constructed Twilight Council and Forges researching."""
        army_supply = self.supply_used - self.supply_workers
        if self._home_threat() and army_supply < 12.0:
            return
        if (
            self._need_detection
            and self.units(UnitID.OBSERVER).amount
            + self.already_pending(UnitID.OBSERVER)
            == 0
        ):
            return
        idle_twilights = self.structures(UnitID.TWILIGHTCOUNCIL).ready.idle
        if idle_twilights:
            enemy_army = self.mediator.get_enemy_army_dict
            heavy_anti_armored_ground = (
                len(self.townhalls) >= 2
                and self._enemy_air_supply() < 12.0
                and (
                    len(enemy_army[UnitID.MARAUDER]) >= 4
                    or (
                        len(enemy_army[UnitID.SIEGETANK])
                        + len(enemy_army[UnitID.SIEGETANKSIEGED])
                    )
                    >= 2
                )
            )
            need_blink = (
                UpgradeId.BLINKTECH not in self.state.upgrades
                and not self.already_pending_upgrade(UpgradeId.BLINKTECH)
            )
            need_charge = (
                UpgradeId.CHARGE not in self.state.upgrades
                and not self.already_pending_upgrade(UpgradeId.CHARGE)
                and len(self.townhalls) >= 2
                and (
                    self._enemy_air_supply() < 16.0
                    or self._enemy_armored_light_supply()[0] >= 12.0
                )
            )
            if heavy_anti_armored_ground and need_charge:
                if self.can_afford(UpgradeId.CHARGE):
                    idle_twilights.first.research(UpgradeId.CHARGE)
            elif need_blink:
                if self.can_afford(UpgradeId.BLINKTECH):
                    idle_twilights.first.research(UpgradeId.BLINKTECH)
            elif need_charge:
                if self.can_afford(UpgradeId.CHARGE):
                    idle_twilights.first.research(UpgradeId.CHARGE)
        idle_forges = self.structures(UnitID.FORGE).ready.idle
        if not idle_forges:
            return
        has_twilight = bool(self.structures(UnitID.TWILIGHTCOUNCIL).ready)
        forge_chain: list[tuple[UpgradeId, Optional[UpgradeId], bool]] = [
            (UpgradeId.PROTOSSGROUNDWEAPONSLEVEL1, None, False),
            (UpgradeId.PROTOSSGROUNDARMORSLEVEL1, None, False),
            (
                UpgradeId.PROTOSSGROUNDWEAPONSLEVEL2,
                UpgradeId.PROTOSSGROUNDWEAPONSLEVEL1,
                True,
            ),
            (
                UpgradeId.PROTOSSGROUNDARMORSLEVEL2,
                UpgradeId.PROTOSSGROUNDARMORSLEVEL1,
                True,
            ),
            (
                UpgradeId.PROTOSSGROUNDWEAPONSLEVEL3,
                UpgradeId.PROTOSSGROUNDWEAPONSLEVEL2,
                True,
            ),
            (
                UpgradeId.PROTOSSGROUNDARMORSLEVEL3,
                UpgradeId.PROTOSSGROUNDARMORSLEVEL2,
                True,
            ),
        ]
        for forge in idle_forges:
            for upg, prereq, need_twi in forge_chain:
                if upg in self.state.upgrades or self.already_pending_upgrade(
                    upg
                ):
                    continue
                if prereq is not None and prereq not in self.state.upgrades:
                    continue
                if need_twi and not has_twilight:
                    continue
                if self.can_afford(upg):
                    forge.research(upg)
                    break

    def _chrono_production(self) -> None:
        """Spend Nexus Chrono Boost energy across key bottlenecks."""
        structures_dict = self.mediator.get_own_structures_dict
        priority_types: list[UnitID] = [
            UnitID.CYBERNETICSCORE,
            UnitID.ROBOTICSFACILITY,
            UnitID.STARGATE,
            UnitID.ROBOTICSBAY,
            UnitID.TWILIGHTCOUNCIL,
            UnitID.FORGE,
            UnitID.GATEWAY,
        ]
        if (
            self.supply_workers < 66
            and not self._emergency
            and not self._defense_opening
        ):
            priority_types.append(UnitID.NEXUS)

        chronoed_tags: set[int] = set()
        for th in self.townhalls:
            if th.energy < 50:
                continue
            for type_id in priority_types:
                busy = [
                    s
                    for s in structures_dict[type_id]
                    if s.build_progress >= 1.0
                    and not s.is_idle
                    and not s.has_buff(BuffId.CHRONOBOOSTENERGYCOST)
                    and s.tag not in chronoed_tags
                ]
                if busy:
                    th(AbilityId.EFFECT_CHRONOBOOSTENERGYCOST, busy[0])
                    chronoed_tags.add(busy[0].tag)
                    break
