"""Direct Robo/Stargate/Archon training, building-target repair, upgrades, and Chrono."""

from typing import Optional

from ares.consts import ID, TARGET
from sc2.data import Race
from sc2.ids.ability_id import AbilityId
from sc2.ids.buff_id import BuffId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.ids.upgrade_id import UpgradeId
from sc2.position import Point2
from sc2.units import Units

from bot.consts import LIGHT_TRIGGER

RELOCATABLE_STRUCTURES: set[UnitID] = {
    UnitID.GATEWAY,
    UnitID.CYBERNETICSCORE,
    UnitID.ROBOTICSFACILITY,
    UnitID.ROBOTICSBAY,
    UnitID.FORGE,
    UnitID.TWILIGHTCOUNCIL,
    UnitID.TEMPLARARCHIVE,
}

CANCELLABLE_OUTER_STRUCTURES: set[UnitID] = {
    UnitID.SHIELDBATTERY,
    UnitID.PHOTONCANNON,
    UnitID.ASSIMILATOR,
}

SHELLER_EXTRA_TYPES: set[UnitID] = {
    UnitID.ORACLE,
    UnitID.BANSHEE,
    UnitID.SIEGETANKSIEGED,
    UnitID.WIDOWMINEBURROWED,
    UnitID.LURKERMPBURROWED,
}

FORGE_UPGRADE_CHAIN: tuple[tuple[UpgradeId, Optional[UpgradeId], bool], ...] = (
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
)


class ProductionMixin:
    """Priority Robo/Stargate/Observer/Archon training, research, and Chrono Boost."""

    def _morph_archons(self, safe_pos: Point2) -> None:
        """Merge spent/excess High Templar pairs into Archons while keeping Storm casters."""
        hts = [
            u
            for u in self.units(UnitID.HIGHTEMPLAR).ready
            if not u.is_using_ability(
                {AbilityId.MORPH_ARCHON, AbilityId.ARCHON_WARP_TARGET}
            )
        ]
        if not hts:
            return
        storm_ready = (
            UpgradeId.PSISTORMTECH in self.state.upgrades
            or self.already_pending_upgrade(UpgradeId.PSISTORMTECH) >= 0.5
        )
        if storm_ready:
            casters = sorted(
                [u for u in hts if u.energy >= 50],
                key=lambda u: u.energy,
                reverse=True,
            )[:4]
            caster_tags = {u.tag for u in casters}
            morph_pool = [u for u in hts if u.tag not in caster_tags]
        else:
            morph_pool = hts
        pair_count = (len(morph_pool) // 2) * 2
        for ht in morph_pool[:pair_count]:
            ht(AbilityId.MORPH_ARCHON)
        if (
            not storm_ready
            and len(morph_pool) > pair_count
            and morph_pool[-1].distance_to(safe_pos) > 12.0
        ):
            morph_pool[-1].move(safe_pos)

    def _train_observers(self, urgent_only: bool = False) -> tuple[int, int]:
        """Train Observers from idle Robos, capping non-detection Observers at 3."""
        robos = self.structures(UnitID.ROBOTICSFACILITY).ready
        if not robos:
            return (0, 0)
        robo_combat = self._unit_total(UnitID.IMMORTAL) + self._unit_total(
            UnitID.COLOSSUS
        )
        if self._need_detection:
            if robo_combat < 2:
                want_obs = 1
            elif len(robos) >= 2 and self._army_supply() >= 28.0 and robo_combat >= 4:
                want_obs = 3
            else:
                want_obs = 2
        elif self._non_det_observers_made >= 3:
            want_obs = 0
        else:
            want_obs = 1 if (self.time >= 195.0 or self._emergency) else 0

        imm_now = self._unit_total(UnitID.IMMORTAL)
        armored_now = self._enemy_armored_light_supply()[0]
        if urgent_only:
            if self._need_detection and (imm_now >= 2 or armored_now < 8.0):
                urgent_cap = 2
            elif self._need_detection or self._non_det_observers_made == 0:
                urgent_cap = 1
            else:
                urgent_cap = 0
            want_obs = min(want_obs, urgent_cap)

        obs_total = self._unit_total(UnitID.OBSERVER)
        idle_robos = robos.idle
        if want_obs == 0 or obs_total >= want_obs or not idle_robos:
            return (0, 0)
        if (
            not self._need_detection
            and imm_now == 0
            and (
                (self.enemy_race == Race.Terran and self.time < 270.0)
                or (
                    armored_now >= 4.0
                    and (
                        self._emergency
                        or self._all_in_read
                        or bool(self._home_threat())
                    )
                )
            )
        ):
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
            and (
                self._need_detection
                or (self._non_det_observers_made == 0 and self.vespene >= 35)
            )
        ):
            return (25, 75)
        return (0, 0)

    def _bay_wants_colossus(
        self,
        armored_sup: float,
        light_sup: float,
        colossi: int,
        col_cap: int = 3,
        heavy_armored: bool = False,
    ) -> bool:
        """True when a ready RoboticsBay should train Colossi vs ground Bio/Terran."""
        enemy_dict = self.mediator.get_enemy_army_dict
        if (
            not self.structures(UnitID.ROBOTICSBAY).ready
            or heavy_armored
            or self._enemy_air_supply() >= 24.0
            or (
                self.enemy_race == Race.Terran
                and (
                    len(enemy_dict[UnitID.VIKINGFIGHTER]) >= 3
                    or (self._seen_capital_air and colossi >= 2)
                )
            )
        ):
            return False
        if light_sup >= 8.0 and colossi < col_cap:
            return True
        has_swarmhost = (
            len(enemy_dict[UnitID.SWARMHOSTMP])
            + len(enemy_dict[UnitID.SWARMHOSTBURROWEDMP])
            >= 1
            or len(enemy_dict[UnitID.LOCUSTMP])
            + len(enemy_dict[UnitID.LOCUSTMPFLYING])
            >= 4
        )
        immortals = self._unit_total(UnitID.IMMORTAL)
        return colossi < min(2, col_cap) and (
            light_sup >= 8.0
            or (
                light_sup >= 4.0
                and (
                    immortals >= 2
                    or (
                        self.enemy_race == Race.Terran
                        and armored_sup < 2.0 * light_sup
                    )
                )
            )
            or has_swarmhost
        )

    def _want_anti_siege_tempests(self) -> bool:
        """True when mass Siege Tanks/Thors justify adding Tempests without VoidRays."""
        enemy_dict = self.mediator.get_enemy_army_dict
        tanks = len(enemy_dict[UnitID.SIEGETANK]) + len(
            enemy_dict[UnitID.SIEGETANKSIEGED]
        )
        thors = len(enemy_dict[UnitID.THOR]) + len(enemy_dict[UnitID.THORAP])
        if (
            tanks >= 2
            or thors >= 2
            or (tanks >= 1 and bool(self.structures(UnitID.STARGATE).ready))
        ):
            self._seen_mass_siege = True
        return (
            len(self.townhalls) >= 3
            and self.time >= 360.0
            and getattr(self, "_seen_mass_siege", False)
        )

    def _train_fallback_immortal(
        self,
        idle_robos: Units,
        comp: dict[UnitID, dict],
        stalkers: int,
        immortals: int,
    ) -> tuple[int, int]:
        """Opportunistically train Immortals when active comp has no Robo entry."""
        armored_ground, light_ground = self._enemy_armored_light_supply()
        air_sup = self._enemy_air_supply()
        colossi = self._unit_total(UnitID.COLOSSUS)
        if self._bay_wants_colossus(armored_ground, light_ground, colossi):
            if self.can_afford(UnitID.COLOSSUS) and self.supply_left >= 6:
                idle_robos.first.train(UnitID.COLOSSUS)
                self._robo_save_since = 0.0
                return (0, 0)
            col_supply_ok = self.supply_left >= 6 or (
                self.supply_cap < 200
                and (self.already_pending(UnitID.PYLON) > 0 or self.supply_left >= 2)
            )
            if (
                colossi < 2
                and self.vespene >= 50
                and col_supply_ok
                and self.time >= self._robo_save_cooldown_until
            ):
                if self._robo_save_since == 0.0:
                    self._robo_save_since = self.time
                elif self.time - self._robo_save_since > 10.0:
                    self._robo_save_since = 0.0
                    self._robo_save_cooldown_until = self.time + 8.0
                    return (0, 0)
                return (300, 200)
        emerg_stargate = (
            self._emergency
            and stalkers < 8
            and any(
                s.type_id in (UnitID.STARGATE, UnitID.FLEETBEACON)
                for s in self.enemy_structures
            )
        )
        if armored_ground >= 12.0:
            max_imm = 6
        elif armored_ground >= 6.0:
            max_imm = 4
        elif armored_ground >= 3.0 and air_sup < 16.0 and not emerg_stargate:
            max_imm = 3
        elif air_sup < 16.0 and not emerg_stargate:
            max_imm = 2
        else:
            max_imm = 0

        sg_count = self._unit_total(UnitID.VOIDRAY) + self._unit_total(
            UnitID.TEMPEST
        )
        sg_waiting = (
            UnitID.VOIDRAY in comp
            and bool(self.structures(UnitID.STARGATE).ready.idle)
            and not (sg_count >= 4 and (armored_ground + light_ground) >= 20.0)
        )
        if (
            stalkers >= 6
            and immortals < max_imm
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

    def _train_robo_units(self, comp: dict[UnitID, dict]) -> tuple[int, int]:
        """Train Colossi / Immortals directly from idle Robotics Facilities."""
        idle_robos = self.structures(UnitID.ROBOTICSFACILITY).ready.idle
        if not idle_robos:
            return (0, 0)
        stalkers = self._unit_total(UnitID.STALKER)
        immortals = self._unit_total(UnitID.IMMORTAL)
        want_col = UnitID.COLOSSUS in comp
        want_imm = UnitID.IMMORTAL in comp
        if not (want_col or want_imm):
            return self._train_fallback_immortal(
                idle_robos, comp, stalkers, immortals
            )

        zealots = self._unit_total(UnitID.ZEALOT)
        colossi = self._unit_total(UnitID.COLOSSUS)
        total = max(1, stalkers + zealots + immortals + colossi)
        armored_sup, light_sup = self._enemy_armored_light_supply()
        has_bay = bool(self.structures(UnitID.ROBOTICSBAY).ready)
        heavy_armored = (
            armored_sup >= 2.5 * max(light_sup, 1.0) and light_sup < 6.0
        )
        if heavy_armored:
            col_cap = 1
        else:
            col_cap = 4
        bay_wants_col = self._bay_wants_colossus(
            armored_sup, light_sup, colossi, col_cap, heavy_armored
        )
        need_col = (
            want_col
            and has_bay
            and colossi < col_cap
            and colossi / total < comp[UnitID.COLOSSUS]["proportion"]
        ) or bay_wants_col
        imm_prop = comp.get(UnitID.IMMORTAL, {}).get("proportion", 0.25)
        need_imm = (
            (
                want_imm
                or (want_col and not has_bay)
                or (armored_sup >= 12.0 and self._enemy_air_supply() < 24.0)
            )
            and immortals < (8 if (want_imm or heavy_armored) else 6)
            and (immortals < (6 if heavy_armored else 4) or immortals / total < imm_prop)
        )

        target_unit: Optional[UnitID] = None
        if need_col and need_imm:
            if (
                self.enemy_race == Race.Terran and has_bay and immortals >= 2
                and colossi < 2 and light_sup >= 2.0 and self._enemy_air_supply() < 20.0
            ):
                target_unit = UnitID.COLOSSUS
            elif heavy_armored and immortals < max(4, colossi + 4):
                target_unit = UnitID.IMMORTAL
            elif (light_sup >= LIGHT_TRIGGER or bay_wants_col) and colossi < 2:
                target_unit = UnitID.COLOSSUS
            elif armored_sup >= 1.5 * max(light_sup, 1.0) and immortals < colossi + 2:
                target_unit = UnitID.IMMORTAL
            else:
                col_def = comp.get(UnitID.COLOSSUS, {}).get("proportion", 0.16) - colossi / total
                imm_def = imm_prop - immortals / total
                target_unit = UnitID.IMMORTAL if (imm_def > col_def or (imm_def == col_def and armored_sup >= light_sup)) else UnitID.COLOSSUS
        elif need_col or (
            has_bay and colossi < col_cap and (immortals >= 3 or light_sup >= LIGHT_TRIGGER) and self._enemy_air_supply() < 24.0
        ) or (
            want_imm and has_bay and immortals >= 2 and colossi < min(2, col_cap) and light_sup >= LIGHT_TRIGGER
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

        is_col = target_unit == UnitID.COLOSSUS
        min_gas = 50 if (not is_col or colossi < 3) else 100
        # Reserve for 6-supply Colossi even while the next Pylon is warping so
        # SpawnController doesn't consume supply_left and deadlock Colossus production.
        supply_ok = self.supply_left >= supply_need or (
            is_col
            and self.supply_cap < 200
            and (self.already_pending(UnitID.PYLON) > 0 or self.supply_left >= 2)
        )
        gas_float_splash = (
            is_col
            and len(self.townhalls) >= 3
            and self.vespene >= 250
            and self._army_supply() >= 8.0
        )
        early_robo_save = (
            (immortals == 0 or (self._army_supply() >= 6.0 and (immortals + colossi) < 2))
            and self.vespene >= 100
        )
        if not (
            (gas_float_splash or early_robo_save or (self._army_supply() >= 12.0 and (stalkers + zealots) >= 5))
            and self.vespene >= min_gas
            and supply_ok
            and self.time >= self._robo_save_cooldown_until
        ):
            self._robo_save_since = 0.0
            return (0, 0)
        max_wait = 22.0 if is_col else 14.0
        cooldown = 3.0 if is_col else 4.0
        if self._robo_save_since == 0.0:
            self._robo_save_since = self.time
        elif self.time - self._robo_save_since > max_wait:
            self._robo_save_since = 0.0
            self._robo_save_cooldown_until = self.time + cooldown
            return (0, 0)
        return (300, 200) if is_col else (275, 100)

    def _want_opening_oracle(self) -> bool:
        """True when an early ready Stargate should produce an Oracle in PvT."""
        enemy_dict = self.mediator.get_enemy_army_dict
        marauder_pressure = (
            len(enemy_dict[UnitID.MARAUDER]) >= 2
            or getattr(self.mediator, "get_enemy_marauder_rush", False)
        )
        oracle_cap = 2 if marauder_pressure else 1
        return (
            self.enemy_race == Race.Terran
            and self.time < 360.0
            and not self._seen_capital_air
            and len(enemy_dict[UnitID.BANSHEE]) < 2
            and bool(self.structures(UnitID.STARGATE).ready.idle)
            and self._unit_total(UnitID.ORACLE) < oracle_cap
        )

    def _train_stargate_units(self, comp: dict[UnitID, dict]) -> tuple[int, int]:
        """Train Oracles, Tempests, Void Rays, or anti-Banshee Phoenixes from idle Stargates."""
        idle_sgs = self.structures(UnitID.STARGATE).ready.idle
        if not idle_sgs:
            self._stargate_save_since = 0.0
            return (0, 0)
        enemy_dict = self.mediator.get_enemy_army_dict
        enemy_banshees = len(enemy_dict[UnitID.BANSHEE])
        phx_now = self._unit_total(UnitID.PHOENIX)
        phx_target = min(6, enemy_banshees + 2) if enemy_banshees >= 2 else (2 if enemy_banshees >= 1 else 0)
        if (
            enemy_banshees >= 1
            and (
                not self._seen_capital_air
                or (enemy_banshees >= 2 and not self.structures(UnitID.FLEETBEACON).ready)
            )
            and phx_now < phx_target
        ):
            if self.can_afford(UnitID.PHOENIX) and self.supply_left >= 2:
                idle_sgs.first.train(UnitID.PHOENIX)
                return (0, 0)
            if phx_now < phx_target and self.vespene >= 50 and self.supply_left >= 2:
                return (150, 100)
        if self._want_opening_oracle():
            if self.can_afford(UnitID.ORACLE) and self.supply_left >= 3:
                idle_sgs.first.train(UnitID.ORACLE)
                return (0, 0)
            if self.vespene >= 50 and self.supply_left >= 3:
                return (150, 150)
        anti_siege_tp = (
            self._want_anti_siege_tempests()
            and bool(self.structures(UnitID.FLEETBEACON).ready)
            and self._unit_total(UnitID.TEMPEST) < 5
        )
        if UnitID.VOIDRAY not in comp and not anti_siege_tp:
            self._stargate_save_since = 0.0
            return (0, 0)
        if (
            self._seen_capital_air
            and len(self.townhalls) >= 3
            and not self.structure_present_or_pending(UnitID.FLEETBEACON)
            and (self.minerals < 550 or self.vespene < 350)
        ):
            self._stargate_save_since = 0.0
            return (0, 0)
        want_tempest = anti_siege_tp or (
            self._seen_capital_air
            and bool(self.structures(UnitID.FLEETBEACON).ready)
        )
        enemy_dict = self.mediator.get_enemy_army_dict
        skip_voidray_for_tempest = self._seen_capital_air and not want_tempest and (
            (
                self.enemy_race == Race.Terran
                and (
                    self._enemy_armored_light_supply()[1] >= 6.0
                    or len(enemy_dict[UnitID.VIKINGFIGHTER]) >= 2
                )
            )
            or (
                self.enemy_race == Race.Zerg
                and (
                    len(enemy_dict[UnitID.QUEEN]) >= 4
                    or len(enemy_dict[UnitID.HYDRALISK]) >= 3
                    or len(enemy_dict[UnitID.SWARMHOSTMP]) >= 1
                    or len(enemy_dict[UnitID.SWARMHOSTBURROWEDMP]) >= 1
                )
            )
        )
        if skip_voidray_for_tempest:
            self._stargate_save_since = 0.0
            return (0, 0)
        sg_unit = UnitID.TEMPEST if want_tempest else UnitID.VOIDRAY
        supply_need = 5 if want_tempest else 4
        if self.can_afford(sg_unit) and self.supply_left >= supply_need:
            idle_sgs.first.train(sg_unit)
            self._stargate_save_since = 0.0
            return (0, 0)

        sg_count = (
            self._unit_total(UnitID.VOIDRAY)
            + self._unit_total(UnitID.TEMPEST)
            + self._unit_total(UnitID.CARRIER)
        )
        supply_ok = self.supply_left >= supply_need or (
            self.supply_cap < 200
            and (self.already_pending(UnitID.PYLON) > 0 or self.supply_left >= 2)
        )
        sg_min_gas = 50 if (want_tempest or sg_count < 4) else 100
        if not (
            self._army_supply() >= 8.0
            and (
                self._unit_total(UnitID.STALKER)
                + self._unit_total(UnitID.ZEALOT)
            )
            >= 4
            and self.vespene >= sg_min_gas
            and supply_ok
            and self.time >= self._stargate_save_cooldown_until
        ):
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

    def _train_priority_units(
        self, comp: dict[UnitID, dict], saving_for_expand: bool = False
    ) -> tuple[int, int, int, int, int, int]:
        """Train urgent Observers, Stargate units, and Robo units in priority order."""
        obs_m, obs_g = self._train_observers(urgent_only=True)
        enemy_banshees = len(
            self.mediator.get_enemy_army_dict[UnitID.BANSHEE]
        )
        urgent_anti_banshee_phx = (
            enemy_banshees >= 2
            and self._unit_total(UnitID.PHOENIX) < min(6, enemy_banshees + 2)
            and bool(self.structures(UnitID.STARGATE).ready.idle)
        )
        urgent_pvt_imm = (
            self.enemy_race == Race.Terran
            and len(self.townhalls) <= 2
            and self._unit_total(UnitID.IMMORTAL) + self._unit_total(UnitID.COLOSSUS)
            < (1 if len(self.townhalls) == 1 else 3)
            and (len(self.townhalls) == 1 or self.vespene >= 350)
            and bool(self.structures(UnitID.ROBOTICSFACILITY).ready.idle)
        )
        if (
            saving_for_expand
            and not urgent_anti_banshee_phx
            and not urgent_pvt_imm
        ):
            return obs_m, obs_g, 0, 0, 0, 0
        if UnitID.VOIDRAY in comp:
            sg_count = self._unit_total(UnitID.VOIDRAY) + self._unit_total(
                UnitID.TEMPEST
            )
            armored_g, light_g = self._enemy_armored_light_supply()
            enemy_dict = self.mediator.get_enemy_army_dict
            swarmhost_colossus = (
                bool(self.structures(UnitID.ROBOTICSFACILITY).ready.idle)
                and bool(self.structures(UnitID.ROBOTICSBAY).ready)
                and self._unit_total(UnitID.COLOSSUS) < 2
                and (
                    len(enemy_dict[UnitID.SWARMHOSTMP])
                    + len(enemy_dict[UnitID.SWARMHOSTBURROWEDMP])
                    >= 1
                    or len(enemy_dict[UnitID.LOCUSTMP])
                    + len(enemy_dict[UnitID.LOCUSTMPFLYING])
                    >= 4
                )
            )
            need_ground_robo = swarmhost_colossus or (
                sg_count >= 4
                and (armored_g + light_g) >= 20.0
                and bool(self.structures(UnitID.ROBOTICSFACILITY).ready.idle)
                and (
                    (
                        bool(self.structures(UnitID.ROBOTICSBAY).ready)
                        and light_g >= 8.0
                        and self._unit_total(UnitID.COLOSSUS) < 2
                    )
                    or (
                        armored_g >= 10.0
                        and self._unit_total(UnitID.IMMORTAL) < 4
                    )
                )
            )
            if need_ground_robo:
                robo_u_m, robo_u_g = (
                    (0, 0) if obs_m else self._train_robo_units(comp)
                )
                sg_u_m, sg_u_g = (
                    (0, 0)
                    if (obs_m or robo_u_m)
                    else self._train_stargate_units(comp)
                )
            else:
                sg_u_m, sg_u_g = (
                    (0, 0) if obs_m else self._train_stargate_units(comp)
                )
                robo_u_m, robo_u_g = (
                    (0, 0) if (obs_m or sg_u_m) else self._train_robo_units(comp)
                )
        else:
            phx_now = self._unit_total(UnitID.PHOENIX)
            phx_cap = min(6, enemy_banshees + 2) if enemy_banshees >= 2 else (2 if enemy_banshees >= 1 else 0)
            want_phx = (
                enemy_banshees >= 1
                and phx_now < phx_cap
                and bool(self.structures(UnitID.STARGATE).ready.idle)
            )
            enemy_dict = self.mediator.get_enemy_army_dict
            enemy_tanks = len(enemy_dict[UnitID.SIEGETANK]) + len(
                enemy_dict[UnitID.SIEGETANKSIEGED]
            )
            want_siege_tp = (
                self._want_anti_siege_tempests()
                and bool(self.structures(UnitID.FLEETBEACON).ready)
                and bool(self.structures(UnitID.STARGATE).ready.idle)
                and self._unit_total(UnitID.TEMPEST) < (6 if enemy_tanks >= 4 else 4)
            )
            want_oracle = self._want_opening_oracle()
            if (want_phx and phx_now < min(4, max(2, enemy_banshees))) or want_siege_tp or want_oracle:
                sg_u_m, sg_u_g = (
                    (0, 0) if obs_m else self._train_stargate_units(comp)
                )
                robo_u_m, robo_u_g = (
                    (0, 0) if (obs_m or sg_u_m) else self._train_robo_units(comp)
                )
            else:
                robo_u_m, robo_u_g = (
                    (0, 0) if obs_m else self._train_robo_units(comp)
                )
                sg_u_m, sg_u_g = (
                    (0, 0)
                    if (obs_m or robo_u_m or not want_phx)
                    else self._train_stargate_units(comp)
                )
        if not (obs_m or robo_u_m or sg_u_m):
            self._train_warp_prism()
            self._train_observers(urgent_only=False)
        elif not obs_m and not self._emergency:
            self._train_warp_prism()
        return obs_m, obs_g, robo_u_m, robo_u_g, sg_u_m, sg_u_g

    def _train_warp_prism(self) -> None:
        """Train 1 zero-gas Warp Prism for PvT Immortal juggling and Lock-On cancel."""
        idle_robos = self.structures(UnitID.ROBOTICSFACILITY).ready.idle
        if not idle_robos or self.enemy_race != Race.Terran or self._seen_capital_air:
            return
        prisms = self._unit_total(UnitID.WARPPRISM) + self._unit_total(
            UnitID.WARPPRISMPHASING
        )
        if (
            prisms == 0
            and self._unit_total(UnitID.IMMORTAL) >= 2
            and len(self.townhalls) >= 2
            and self.can_afford(UnitID.WARPPRISM)
            and self.supply_left >= 2
        ):
            idle_robos.first.train(UnitID.WARPPRISM)

    def _request_powered_slot(
        self, prod_base: Point2, structure_type: UnitID
    ) -> Optional[Point2]:
        """Request a powered placement at `prod_base`, trying production then general."""
        return self.mediator.request_building_placement(
            base_location=prod_base,
            structure_type=structure_type,
            within_psionic_matrix=True,
            production=True,
        ) or self.mediator.request_building_placement(
            base_location=prod_base,
            structure_type=structure_type,
            within_psionic_matrix=True,
            production=False,
        )

    def _repair_unpowered_building_targets(self, prod_base: Point2) -> None:
        """Relocate/cancel shelled outer orders and repoint unpowered placements."""
        ready_pylons = self.structures(UnitID.PYLON).ready
        tracker = self.mediator.get_building_tracker_dict
        if not tracker:
            return
        enemy_shooters = self.enemy_units.filter(
            lambda u: self._is_real_enemy_combat(u)
            and (u.can_attack_ground or u.type_id in SHELLER_EXTRA_TYPES)
        )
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
                and (
                    sid in RELOCATABLE_STRUCTURES
                    or sid in CANCELLABLE_OUTER_STRUCTURES
                )
            ):
                sheller_sup = sum(
                    self.calculate_supply_cost(e.type_id)
                    for e in enemy_shooters
                    if e.distance_to(target) <= max(e.ground_range, 6.5) + 2.5
                )
                if sheller_sup >= 3.0:
                    if (
                        sid in RELOCATABLE_STRUCTURES
                        and ready_pylons
                        and prod_base.distance_to(target) > 16.0
                    ):
                        safe_slot = self._request_powered_slot(prod_base, sid)
                        if safe_slot is not None:
                            info[TARGET] = safe_slot
                            continue
                    elif sid in CANCELLABLE_OUTER_STRUCTURES:
                        self.manager_hub.building_manager.remove_unit(wtag)
                        continue
            if (
                not ready_pylons
                or sid in (UnitID.PYLON, UnitID.NEXUS, UnitID.ASSIMILATOR)
                or any(p.distance_to(target) <= 6.2 for p in ready_pylons)
            ):
                continue
            powered = self._request_powered_slot(prod_base, sid)
            if powered is not None:
                info[TARGET] = powered

    async def _fallback_build_robo(self) -> None:
        """Native python-sc2 placement failsafe for urgent RoboticsFacility."""
        if self.state.game_loop % 8 != 0:
            return
        urgent = self._need_detection or (
            self._emergency and self.time >= 210.0 and self._gate_total() >= 4
        )
        if (
            not urgent
            or not self.structures(UnitID.CYBERNETICSCORE).ready
            or not self._can_queue_unique(UnitID.ROBOTICSFACILITY)
            or not self.can_afford(UnitID.ROBOTICSFACILITY)
        ):
            return
        pylons = self.structures(UnitID.PYLON).ready
        if not pylons:
            return
        prod_base = self._production_base()
        if self._has_psionic_3x3_slot(prod_base, production=False):
            return
        await self.build(
            UnitID.ROBOTICSFACILITY, near=pylons.closest_to(prod_base).position
        )

    def _research_warpgate(self) -> None:
        """Start Warp Gate research as soon as Cybernetics Core completes."""
        if not self._upgrade_needed(
            UpgradeId.WARPGATERESEARCH
        ) or not self.can_afford(UpgradeId.WARPGATERESEARCH):
            return
        idle_cores = self.structures(UnitID.CYBERNETICSCORE).ready.idle
        if idle_cores:
            idle_cores.first.research(UpgradeId.WARPGATERESEARCH)

    def _research_thermal_lance(self) -> None:
        """Start Extended Thermal Lance as soon as Robotics Bay completes."""
        if not self._upgrade_needed(
            UpgradeId.EXTENDEDTHERMALLANCE
        ) or not self.can_afford(UpgradeId.EXTENDEDTHERMALLANCE):
            return
        if self._unit_total(UnitID.COLOSSUS) == 0:
            return
        idle_bays = self.structures(UnitID.ROBOTICSBAY).ready.idle
        if idle_bays:
            idle_bays.first.research(UpgradeId.EXTENDEDTHERMALLANCE)

    def _research_psistorm(self) -> None:
        """Research Psionic Storm as soon as Templar Archives completes."""
        if not self._upgrade_needed(
            UpgradeId.PSISTORMTECH
        ) or not self.can_afford(UpgradeId.PSISTORMTECH):
            return
        idle_archives = self.structures(UnitID.TEMPLARARCHIVE).ready.idle
        if idle_archives:
            idle_archives.first.research(UpgradeId.PSISTORMTECH)

    def _next_twilight_upgrade(self) -> Optional[UpgradeId]:
        """Choose next Twilight Council upgrade, prioritizing Charge vs Bio/Mech/PvP ground."""
        need_blink = self._upgrade_needed(UpgradeId.BLINKTECH)
        need_charge = (
            self._upgrade_needed(UpgradeId.CHARGE)
            and len(self.townhalls) >= 2
            and (
                self._enemy_air_supply() < 16.0
                or self._enemy_armored_light_supply()[0] >= 12.0
            )
        )
        if not (need_blink or need_charge):
            return None
        enemy_army = self.mediator.get_enemy_army_dict
        bio_cnt = len(enemy_army[UnitID.MARINE]) + len(
            enemy_army[UnitID.MARAUDER]
        )
        tank_cnt = len(enemy_army[UnitID.SIEGETANK]) + len(
            enemy_army[UnitID.SIEGETANKSIEGED]
        )
        pvp_ground = (
            len(enemy_army[UnitID.IMMORTAL])
            + len(enemy_army[UnitID.COLOSSUS])
            + len(enemy_army[UnitID.ARCHON])
            >= 1
            or len(enemy_army[UnitID.ZEALOT]) >= 4
        )
        air_sup = self._enemy_air_supply()
        enemy_banshees = len(enemy_army[UnitID.BANSHEE])
        enemy_cyclones = len(enemy_army[UnitID.CYCLONE])
        prefer_charge = (
            len(self.townhalls) >= 2
            and air_sup < 12.0
            and (
                (
                    self.enemy_race == Race.Terran
                    and air_sup < 10.0
                    and not (enemy_banshees >= 1 and enemy_cyclones >= 2)
                )
                or tank_cnt >= 1
                or len(enemy_army[UnitID.MARAUDER]) >= 2
                or (
                    enemy_banshees == 0
                    and enemy_cyclones == 0
                    and (bio_cnt >= 10 or pvp_ground)
                )
            )
        )
        if prefer_charge and need_charge:
            return UpgradeId.CHARGE
        if need_blink:
            return UpgradeId.BLINKTECH
        return UpgradeId.CHARGE if need_charge else None

    def _research_forge_and_twilight(self) -> None:
        """Keep already-constructed Twilight Council and Forges researching."""
        if self._home_threat() and self._army_supply() < 12.0:
            return
        if self._need_detection and self._unit_total(UnitID.OBSERVER) == 0:
            return
        idle_twilights = self.structures(UnitID.TWILIGHTCOUNCIL).ready.idle
        if idle_twilights:
            target_upg = self._next_twilight_upgrade()
            if target_upg is not None and self.can_afford(target_upg):
                idle_twilights.first.research(target_upg)

        # Don't let Forge / 2nd Twilight upgrades starve an idle Robo before 2 Immortals/Colossi
        robo_starved = (
            bool(self.structures(UnitID.ROBOTICSFACILITY).ready.idle)
            and (
                self._unit_total(UnitID.IMMORTAL)
                + self._unit_total(UnitID.COLOSSUS)
            )
            < 2
            and self.vespene < 250
        )
        if robo_starved:
            return
        idle_forges = self.structures(UnitID.FORGE).ready.idle
        if not idle_forges:
            return
        has_twilight = bool(self.structures(UnitID.TWILIGHTCOUNCIL).ready)
        for forge in idle_forges:
            for upg, prereq, need_twi in FORGE_UPGRADE_CHAIN:
                if not self._upgrade_needed(upg):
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
            UnitID.TWILIGHTCOUNCIL,
            UnitID.ROBOTICSBAY,
            UnitID.TEMPLARARCHIVE,
            UnitID.ROBOTICSFACILITY,
            UnitID.STARGATE,
            UnitID.FORGE,
            UnitID.GATEWAY,
        ]
        # Speed up early Immortals/Colossi vs Terran with top-priority Chrono Boost
        robo_chrono = (
            self.time < 360.0
            and self.enemy_race == Race.Terran
            and (
                self._unit_total(UnitID.IMMORTAL)
                + self._unit_total(UnitID.COLOSSUS)
                < 2
                or getattr(self.mediator, "get_enemy_marauder_rush", False)
            )
            and any(
                not r.is_idle
                for r in self.structures(UnitID.ROBOTICSFACILITY).ready
            )
        )
        if robo_chrono:
            priority_types.remove(UnitID.ROBOTICSFACILITY)
            priority_types.insert(0, UnitID.ROBOTICSFACILITY)
        elif (
            self.time < 300.0
            and self.enemy_race == Race.Terran
            and self._unit_total(UnitID.ORACLE) <= 1
            and any(
                not sg.is_idle for sg in self.structures(UnitID.STARGATE).ready
            )
        ):
            priority_types.remove(UnitID.STARGATE)
            priority_types.insert(0, UnitID.STARGATE)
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
