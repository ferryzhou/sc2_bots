"""Scouting, enemy composition accounting, and rush/all-in/contain state reads."""

from typing import Optional

from ares.consts import WORKER_TYPES, UnitRole
from cython_extensions import cy_closest_to
from loguru import logger
from sc2.data import Race
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.position import Point2
from sc2.unit import Unit
from sc2.units import Units

from bot.consts import (
    CLOAK_BURROW_STRUCTURES,
    CLOAK_BURROW_UNITS,
    COMMON_UNIT_IGNORE_TYPES,
    DEFEND_RADIUS,
    DEFENSE_SWITCH_UNTIL,
    EARLY_THREAT_UNTIL,
    ONE_BASE_MIN_GAS,
    ONE_BASE_MIN_GATES,
    STATIC_DEFENSE_WEIGHTS,
    SUPPORT_AIR_TYPES,
    TOWNHALL_TYPES,
)

PROXY_AGGRESSION_STRUCTURES: set[UnitID] = {
    UnitID.GATEWAY,
    UnitID.WARPGATE,
    UnitID.PYLON,
    UnitID.PHOTONCANNON,
    UnitID.STARGATE,
    UnitID.BARRACKS,
    UnitID.BUNKER,
    UnitID.FACTORY,
    UnitID.NEXUS,
    UnitID.COMMANDCENTER,
}

PROXY_PRODUCTION_STRUCTURES: set[UnitID] = {
    UnitID.STARGATE,
    UnitID.ROBOTICSFACILITY,
    UnitID.GATEWAY,
    UnitID.WARPGATE,
    UnitID.BARRACKS,
    UnitID.FACTORY,
    UnitID.STARPORT,
}

GROUND_STATIC_STRUCTURES: set[UnitID] = {
    UnitID.SPINECRAWLER,
    UnitID.SPINECRAWLERUPROOTED,
    UnitID.BUNKER,
    UnitID.PLANETARYFORTRESS,
    UnitID.PHOTONCANNON,
}


class IntelMixin:
    """Enemy intelligence, threat assessment, and emergency/hold posture."""

    def _update_enemy_expanded(self) -> None:
        """Latch `_enemy_has_expanded` on natural or in-base 2nd townhall, ignoring proxies."""
        if self._enemy_has_expanded:
            return
        enemy_ths = self.enemy_structures.of_type(TOWNHALL_TYPES)
        if len(enemy_ths) >= 2 and not any(
            th.distance_to(self.start_location) < 45.0 for th in enemy_ths
        ):
            self._enemy_has_expanded = True
            return
        if not self.mediator.get_enemy_expanded:
            return
        if any(th.distance_to(self.start_location) < 45.0 for th in enemy_ths):
            enemy_main = self.enemy_start_locations[0]
            real_expansions = [
                th
                for th in enemy_ths
                if th.distance_to(self.start_location) >= 45.0
                and th.distance_to(enemy_main) > 12.0
            ]
            if not real_expansions:
                return
        self._enemy_has_expanded = True

    def _enemy_committed_one_base(self) -> bool:
        """Scouted tell of a committed one-base all-in before our own natural."""
        if self._enemy_has_expanded:
            return False
        gates = self.enemy_structures.of_type(
            {UnitID.GATEWAY, UnitID.WARPGATE}
        ).amount
        p_gas = self.enemy_structures(UnitID.ASSIMILATOR).amount
        enemy_rush_workers = sum(
            1
            for u in self.enemy_units
            if not u.is_memory
            and u.type_id in WORKER_TYPES
            and u.distance_to(self.start_location) < 35.0
        )
        rax = self.enemy_structures.of_type(
            {UnitID.BARRACKS, UnitID.BARRACKSFLYING}
        ).amount
        rax_techlabs = self.enemy_structures(UnitID.BARRACKSTECHLAB).amount
        if (
            gates >= 3
            or (gates >= ONE_BASE_MIN_GATES and p_gas == 0 and self.time < 150.0)
            or (
                gates >= ONE_BASE_MIN_GATES
                and p_gas >= ONE_BASE_MIN_GAS
                and self.time >= 150.0
            )
            or (rax >= 2 and rax_techlabs >= 1 and self.time < 165.0)
            or (self.time < 210.0 and enemy_rush_workers >= 4)
        ):
            return True
        return False

    def _enemy_proxy_aggression(self) -> bool:
        """Forward proxy structure tell near our start location (latched through fog)."""
        visible = self.mediator.get_is_proxy_zealot or any(
            s.type_id in PROXY_AGGRESSION_STRUCTURES
            and s.distance_to(self.start_location) < 65.0
            for s in self.enemy_structures
        )
        if visible:
            self._proxy_seen_until = max(
                getattr(self, "_proxy_seen_until", 0.0), self.time + 150.0
            )
            return True
        return (
            self.time < getattr(self, "_proxy_seen_until", 0.0)
            and self._army_supply() < 16.0
        )

    def _maybe_switch_to_defense(self) -> None:
        """Switch opening to OneBaseDefense if a committed 1-base all-in or
        forward proxy is scouted before our natural Nexus starts."""
        if (
            self._switched_to_defense
            or self.build_order_runner.build_completed
            or self.build_order_runner.chosen_opening
            in ("OneBaseDefense", "OneBaseOracleDefense")
            or self.time > DEFENSE_SWITCH_UNTIL
        ):
            return
        proxy = self._enemy_proxy_aggression()
        if self._enemy_committed_one_base() or proxy:
            target_opening = "OneBaseDefense"
            self.build_order_runner.switch_opening(target_opening)
            self._switched_to_defense = True
            reason = "proxy all-in" if proxy else "committed one-base all-in"
            logger.warning(
                f"{self.time_formatted} SCOUT SWITCH -> {target_opening} ({reason})"
            )

    def _update_detection(self) -> None:
        """Latch detection need once any cloaked/burrowed unit or tech structure is scouted."""
        if self._need_detection:
            return
        non_threat_cloak = COMMON_UNIT_IGNORE_TYPES | {
            UnitID.OBSERVER,
            UnitID.OBSERVERSIEGEMODE,
        }
        found = (
            any(
                u.type_id not in non_threat_cloak
                and (
                    u.is_cloaked
                    or u.is_burrowed
                    or u.type_id in CLOAK_BURROW_UNITS
                )
                for u in self.enemy_units
            )
            or any(
                u.type_id in CLOAK_BURROW_UNITS
                for units in self.mediator.get_enemy_army_dict.values()
                for u in units
            )
            or any(
                s.type_id in CLOAK_BURROW_STRUCTURES
                for s in self.enemy_structures
            )
            or (
                self.time < 270.0
                and self.enemy_structures.of_type(
                    {UnitID.STARPORT, UnitID.STARPORTFLYING}
                ).amount
                >= 2
            )
        )
        if found:
            self._need_detection = True
            if not self._detection_logged:
                self._detection_logged = True
                logger.warning(
                    f"{self.time_formatted} DETECTION NEEDED: cloak/burrow threat scouted"
                )

    def _midgame_nat_rescout(self) -> None:
        """Send one Probe around 3:10-3:35 to verify enemy natural expansion."""
        start_t, end_t, abort_t = (
            (195.0, 260.0, 310.0)
            if self.enemy_race == Race.Terran
            else (170.0, 240.0, 290.0)
        )
        enemy_nat: Point2 = self.mediator.get_enemy_nat
        if self._nat_rescout_tag is not None:
            scout = self.workers.find_by_tag(self._nat_rescout_tag)
            if (
                scout is None
                or self._enemy_has_expanded
                or scout.distance_to(enemy_nat) < 8.0
                or self.time > abort_t
            ):
                if scout is not None:
                    self.mediator.assign_role(
                        tag=scout.tag, role=UnitRole.GATHERING
                    )
                self._nat_rescout_tag = None
                self._nat_rescout_done = True
            else:
                scout.move(enemy_nat)
            return

        if (
            self._nat_rescout_done
            or self._enemy_has_expanded
            or not (start_t <= self.time <= end_t)
            or self.workers.amount < 20
            or self._home_threat()
        ):
            return
        gatherers = self.mediator.get_units_from_role(
            role=UnitRole.GATHERING, unit_type=self.worker_type
        )
        if not gatherers:
            return
        scout = gatherers.closest_to(enemy_nat)
        self._nat_rescout_tag = scout.tag
        self.mediator.remove_worker_from_mineral(worker_tag=scout.tag)
        self.mediator.assign_role(
            tag=scout.tag, role=UnitRole.CONTROL_GROUP_EIGHT
        )
        scout.move(enemy_nat)

    def _fortified_static_supply(
        self, ref_pos: Point2, radius: float
    ) -> float:
        """Effective combat supply of ready enemy static defenses and batteries."""
        shooters = [
            s
            for s in self.enemy_structures
            if s.build_progress >= 0.85
            and s.type_id in STATIC_DEFENSE_WEIGHTS
            and s.distance_to(ref_pos) <= radius
        ]
        sup = sum(STATIC_DEFENSE_WEIGHTS[s.type_id] for s in shooters)
        if shooters or self.enemy_units:
            batteries = [
                b
                for b in self.enemy_structures(UnitID.SHIELDBATTERY)
                if b.build_progress >= 0.85
                and b.distance_to(ref_pos) <= radius
                and (
                    any(b.distance_to(s) <= 8.5 for s in shooters)
                    or any(
                        not u.is_memory
                        and u.type_id not in WORKER_TYPES
                        and b.distance_to(u) <= 8.5
                        for u in self.enemy_units
                    )
                )
            ]
            sup += min(10.0, 2.0 * len(batteries))
        return sup

    def _enemy_armored_light_supply(self) -> tuple[float, float]:
        """Scouted enemy GROUND army supply split into armored vs light.
        Excludes flyers and Psionic Archons."""
        armored = light = 0.0
        queens = 0
        for units in self.mediator.get_enemy_army_dict.values():
            for u in units:
                if (
                    u.type_id in WORKER_TYPES
                    or u.is_flying
                    or u.is_hallucination
                ):
                    continue
                if u.type_id in (UnitID.LOCUSTMP, UnitID.LOCUSTMPFLYING):
                    light += 0.5
                    continue
                if u.type_id in (UnitID.QUEEN, UnitID.QUEENBURROWED):
                    queens += 1
                    continue
                sup = self.calculate_supply_cost(u.type_id)
                if u.type_id in (
                    UnitID.SWARMHOSTMP,
                    UnitID.SWARMHOSTBURROWEDMP,
                ):
                    light += sup
                if u.is_armored:
                    armored += sup
                elif u.is_light:
                    light += sup
                elif u.type_id in (UnitID.RAVAGER, UnitID.RAVAGERBURROWED):
                    armored += sup
                elif u.type_id in (
                    UnitID.BANELING,
                    UnitID.BANELINGBURROWED,
                    UnitID.GHOST,
                ):
                    light += sup
        if self.time >= 300.0:
            if queens > 4:
                light += 2.0 * (queens - 4)
            ground_def = self.enemy_structures.of_type(
                GROUND_STATIC_STRUCTURES
            ).amount
            if ground_def >= 4:
                armored += 2.0 * ground_def
        return armored, light

    def _enemy_air_supply(self) -> float:
        """Scouted enemy FLYING combat army supply threatening ground/air-dominance."""
        excluded = WORKER_TYPES | SUPPORT_AIR_TYPES | {
            UnitID.VIKINGFIGHTER,
            UnitID.CORRUPTOR,
        }
        return sum(
            self.calculate_supply_cost(u.type_id)
            for units in self.mediator.get_enemy_army_dict.values()
            for u in units
            if u.is_flying and u.type_id not in excluded and not u.is_hallucination
        )

    def _home_threat_units(self, include_workers: bool = False) -> list[Unit]:
        """Engageable enemy units threatening our townhalls or ready structures."""
        return [
            u
            for u in self.enemy_units
            if u.type_id not in COMMON_UNIT_IGNORE_TYPES
            and (include_workers or u.type_id not in WORKER_TYPES)
            and not u.is_memory
            and not u.is_hallucination
            and (
                any(u.distance_to(th) < DEFEND_RADIUS for th in self.townhalls)
                or (
                    u.type_id not in WORKER_TYPES
                    and any(
                        u.distance_to(s) < 14.0 for s in self.structures.ready
                    )
                )
            )
            and self._is_engageable_home_raider(u)
        ]

    def _home_threat(self) -> Optional[Unit]:
        """Closest enemy unit near any townhall or shelling outer structures."""
        threats = self._home_threat_units(include_workers=True)
        return (
            cy_closest_to(self.start_location, Units(threats, self))
            if threats
            else None
        )

    def _serious_home_threat(self) -> bool:
        """True when a major threat (>=30% of army, >=20 sup, or early >=5 sup) hits home."""
        threats = self._home_threat_units(include_workers=False)
        if not threats:
            return False
        threat_sup = self._effective_threat_supply(threats)
        army_sup = self._army_supply()
        if (
            army_sup >= 24.0
            and threat_sup <= 9.0
            and all(u.is_flying for u in threats)
        ):
            return False
        return (
            threat_sup >= 20.0
            or threat_sup >= 0.30 * max(army_sup, 1.0)
            or (threat_sup >= 5.0 and army_sup < 24.0)
        )

    def _early_aggression_seen(self) -> bool:
        """Enemy combat units, worker-pull squad, or proxy structures near main."""
        combat = sum(
            1
            for u in self.enemy_units
            if not u.is_memory
            and u.type_id not in WORKER_TYPES
            and u.type_id not in COMMON_UNIT_IGNORE_TYPES
            and u.distance_to(self.start_location) < 50.0
        )
        pulled_workers = sum(
            1
            for w in self.enemy_units
            if not w.is_memory
            and w.type_id in WORKER_TYPES
            and w.distance_to(self.start_location) < 32.0
        )
        proxy = any(
            s.distance_to(self.start_location) < 50.0
            for s in self.enemy_structures
        )
        reapers = sum(
            1
            for u in self.enemy_units
            if not u.is_memory
            and u.type_id == UnitID.REAPER
            and u.distance_to(self.start_location) < 50.0
        )
        return (
            combat >= 3
            or reapers >= 2
            or proxy
            or pulled_workers >= 5
            or (pulled_workers >= 3 and combat >= 1)
        )

    def _intel_rush(self) -> bool:
        """Race-aware early rush detection without false-triggering on 2-Rax FE."""
        m = self.mediator
        pulled_workers = sum(
            1
            for w in self.enemy_units
            if not w.is_memory
            and w.type_id in WORKER_TYPES
            and w.distance_to(self.start_location) < 32.0
        )
        close_combat = sum(
            1
            for u in self.enemy_units
            if not u.is_memory
            and u.type_id not in WORKER_TYPES
            and u.type_id not in COMMON_UNIT_IGNORE_TYPES
            and u.distance_to(self.start_location) < 32.0
        )
        enemy_dict = m.get_enemy_army_dict
        if (
            m.get_enemy_ling_rushed
            or m.get_enemy_worker_rushed
            or m.get_is_proxy_zealot
            or m.get_enemy_ravager_rush
            or m.get_enemy_roach_rushed
            or m.get_enemy_four_gate
            or (
                self.time < 210.0
                and (
                    pulled_workers >= 6
                    or (pulled_workers >= 4 and close_combat >= 1)
                )
            )
            or (
                m.get_enemy_went_marine_rush
                and not self.get_enemy_proxies(15.0, m.get_own_nat)
            )
            or (self.time < 240.0 and len(enemy_dict[UnitID.ROACH]) >= 3)
            or (self.time < 105.0 and len(enemy_dict[UnitID.ZERGLING]) >= 1)
        ):
            return True
        if self._enemy_has_expanded:
            return False
        if m.get_enemy_marauder_rush:
            return True
        rax = self.enemy_structures.of_type(
            {UnitID.BARRACKS, UnitID.BARRACKSFLYING}
        ).amount
        rax_tl = self.enemy_structures(UnitID.BARRACKSTECHLAB).amount
        return (self.time < 120.0 and rax >= 3) or (
            self.time < 150.0 and rax >= 2 and rax_tl >= 2
        )

    @property
    def _unexpanded_two_base_hold(self) -> bool:
        """2-base anti-all-in posture vs 1-base opponents between 03:15 and 06:30."""
        return (
            len(self.townhalls.ready) >= 2
            and self.supply_workers >= 26
            and not self._enemy_has_expanded
            and 195.0 <= self.time < 390.0
            and not self._won_the_hold()
        )

    @property
    def _enemy_all_in(self) -> bool:
        """1-base emergency all-in read when still on 1 base or proxy-contained."""
        if not (210.0 < self.time < 450.0) or self._enemy_has_expanded:
            return False
        proxy_contain = (
            self._fortified_static_supply(self.start_location, 45.0) >= 5.0
            or sum(
                1
                for s in self.enemy_structures
                if s.distance_to(self.start_location) < 48.0
                and s.type_id in PROXY_PRODUCTION_STRUCTURES
            )
            >= 2
        )
        if (
            (len(self.townhalls) >= 3 and self.supply_workers >= 42)
            or self._established_macro
            or (
                len(self.townhalls.ready) >= 2
                and self.supply_workers >= 27
                and not proxy_contain
            )
            or (
                self._posthold_logged
                and (len(self.townhalls) >= 2 or self._army_supply() >= 16.0)
            )
            or (self.time >= 360.0 and not proxy_contain)
            or (
                self.time >= 270.0
                and self._army_supply() >= 14.0
                and not self._home_threat()
                and not proxy_contain
            )
        ):
            return False
        enemy_army_supply = self.get_total_supply(
            self.enemy_units.filter(
                lambda u: u.type_id not in WORKER_TYPES
                and u.type_id not in COMMON_UNIT_IGNORE_TYPES
            )
        )
        return (
            enemy_army_supply >= 10.0
            or proxy_contain
            or self.mediator.get_enemy_went_four_gate
            or self.mediator.get_enemy_went_marine_rush
        )

    def _won_the_hold(self) -> bool:
        """True once an early/1-base all-in is weathered and our army dominates."""
        if self.time < 330.0:
            return False
        own = self._army_supply()
        own_val = sum(
            self.calculate_unit_value(u.type_id).minerals
            + self.calculate_unit_value(u.type_id).vespene
            for u in self.units
            if u.type_id not in WORKER_TYPES
            and u.type_id not in COMMON_UNIT_IGNORE_TYPES
        )
        static_home = self._fortified_static_supply(self.start_location, 46.0)
        enemy = static_home
        enemy_val = 110.0 * static_home
        for units in self.mediator.get_enemy_army_dict.values():
            for u in units:
                if u.type_id not in WORKER_TYPES and not u.is_hallucination:
                    enemy += self.calculate_supply_cost(u.type_id)
                    val = self.calculate_unit_value(u.type_id)
                    enemy_val += val.minerals + val.vespene
        if self.time < 420.0:
            return (
                own >= 20.0
                and (
                    own >= 1.5 * max(enemy, 1.0)
                    or own_val >= 1.5 * max(enemy_val, 1.0)
                )
                and not self._home_threat()
            )
        ratio = 1.65 if static_home >= 6.0 else 1.35
        return own >= 18.0 and (
            own >= ratio * max(enemy, 1.0)
            or own_val >= ratio * max(enemy_val, 1.0)
        )

    def _should_release_emergency(
        self, army_supply: float, scouted_enemy: float
    ) -> bool:
        """True when an emergency hold has clearly stabilized on 2+ ready bases."""
        if self._won_the_hold():
            return True
        if (
            self.time >= 210.0
            and len(self.townhalls) == 1
            and not self._serious_home_threat()
            and not self._enemy_proxy_aggression()
            and army_supply >= 4.0
            and scouted_enemy <= 8.0
        ):
            return True
        if (
            self.time >= 225.0
            and army_supply >= 10.0
            and army_supply >= 1.35 * max(scouted_enemy, 1.0)
            and not self._serious_home_threat()
        ):
            return True
        if (
            self.time >= 270.0
            and len(self.townhalls.ready) >= 2
            and army_supply >= 8.0
            and army_supply >= 1.35 * max(scouted_enemy, 1.0)
            and not self._serious_home_threat()
        ):
            return True
        if (
            self.time >= 300.0
            and len(self.townhalls.ready) >= 2
            and army_supply >= 16.0
            and army_supply
            >= (1.35 if self.time >= 330.0 else 1.6) * max(scouted_enemy, 1.0)
            and (
                not self._home_threat()
                or (
                    (self._enemy_has_expanded or self.time >= 360.0)
                    and not self._serious_home_threat()
                )
            )
        ):
            return True
        return (
            self.time >= 240.0
            and len(self.townhalls.ready) >= 2
            and self._enemy_has_expanded
            and army_supply >= 8.0
            and not self._serious_home_threat()
        )

    def _update_emergency(self) -> None:
        """Manage rush/all-in emergency lockdown and release."""
        if (
            self.enemy_race == Race.Terran
            and not self.build_order_runner.build_completed
            and self.time < 105.0
            and len(self.townhalls) == 1
            and self._enemy_has_expanded
            and bool(self.structures(UnitID.CYBERNETICSCORE))
        ):
            self.build_order_runner.set_build_completed()
        early_rush = (
            self._intel_rush() or self._early_aggression_seen()
        ) and self.time < EARLY_THREAT_UNTIL
        if (
            early_rush
            and self.enemy_race == Race.Terran
            and not self.build_order_runner.build_completed
            and self.time < 165.0
            and len(self.townhalls) == 1
            and not self._enemy_proxy_aggression()
            and not self._serious_home_threat()
        ):
            early_rush = False
        army_supply = self._army_supply()
        scouted_enemy = (
            sum(
                self.calculate_supply_cost(u.type_id)
                for units in self.mediator.get_enemy_army_dict.values()
                for u in units
                if u.type_id not in WORKER_TYPES and not u.is_hallucination
            )
            + self._fortified_static_supply(self.start_location, 46.0)
        )
        if self._should_release_emergency(army_supply, scouted_enemy):
            self._all_in_read = False
            self._emergency_released_until = max(
                getattr(self, "_emergency_released_until", 0.0),
                self.time + 45.0,
            )
            if self._emergency:
                self._emergency = False
                logger.warning(
                    f"{self.time_formatted} POST-HOLD: lockdown released "
                    f"(clearly ahead) - resuming full macro"
                )
            return
        in_release_grace = (
            self.time < getattr(self, "_emergency_released_until", 0.0)
            and (
                not self._serious_home_threat()
                or army_supply >= 1.2 * max(scouted_enemy, 1.0)
            )
        )
        if in_release_grace:
            self._all_in_read = False
            return
        if early_rush or self._all_in_read:
            self._last_threat_time = self.time
            if not self._emergency:
                self._emergency = True
                reason = "early rush" if early_rush else "one-base all-in"
                logger.warning(f"{self.time_formatted} EMERGENCY: {reason}")
                if (
                    not self.build_order_runner.build_completed
                    and not self._defense_opening
                ):
                    self.build_order_runner.set_build_completed()
        elif self._emergency:
            exit_cd = (
                min(self._emergency_exit_seconds, 15.0)
                if (
                    self.time >= EARLY_THREAT_UNTIL
                    and not self._all_in_read
                    and not self._home_threat()
                )
                else self._emergency_exit_seconds
            )
            if self.time - self._last_threat_time > exit_cd:
                self._emergency = False
