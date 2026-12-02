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
    SUPPORT_AIR_TYPES,
    TOWNHALL_TYPES,
)


class IntelMixin:
    """Enemy intelligence, threat assessment, and emergency/hold posture."""

    def _update_enemy_expanded(self) -> None:
        """Latch `_enemy_has_expanded` only on genuine expansions, ignoring
        proxy cheese townhalls placed near our own base (e.g. RealAura's 01:13
        in-base proxy Nexus 12 tiles from our Main)."""
        if self._enemy_has_expanded or not self.mediator.get_enemy_expanded:
            return
        enemy_ths = self.enemy_structures.of_type(TOWNHALL_TYPES)
        proxy_ths = [
            th
            for th in enemy_ths
            if th.distance_to(self.start_location) < 45.0
        ]
        if proxy_ths:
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
        gates = self.enemy_structures.filter(
            lambda s: s.type_id in (UnitID.GATEWAY, UnitID.WARPGATE)
        ).amount
        p_gas = self.enemy_structures(UnitID.ASSIMILATOR).amount
        if gates >= 3 or (
            gates >= ONE_BASE_MIN_GATES
            and p_gas >= ONE_BASE_MIN_GAS
            and self.time >= 150.0
        ):
            return True
        rax = self.enemy_structures.filter(
            lambda s: s.type_id in (UnitID.BARRACKS, UnitID.BARRACKSFLYING)
        ).amount
        rax_techlabs = self.enemy_structures(UnitID.BARRACKSTECHLAB).amount
        marauders = self.enemy_units(UnitID.MARAUDER).amount
        return (
            rax >= 3
            or (rax >= ONE_BASE_MIN_GATES and rax_techlabs >= 2)
            or (
                rax >= ONE_BASE_MIN_GATES
                and rax_techlabs >= 1
                and self.time < 105.0
            )
            or (rax >= ONE_BASE_MIN_GATES and marauders >= 2)
        )

    def _enemy_proxy_aggression(self) -> bool:
        """Forward proxy structure tell near our start location."""
        if self.mediator.get_is_proxy_zealot:
            return True
        return any(
            s.type_id
            in (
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
            )
            and s.distance_to(self.start_location) < 65.0
            for s in self.enemy_structures
        )

    def _maybe_switch_to_defense(self) -> None:
        """Switch opening to OneBaseDefense if a committed 1-base all-in or
        forward proxy is scouted before our natural Nexus starts."""
        if (
            self._switched_to_defense
            or self.build_order_runner.build_completed
            or self.build_order_runner.chosen_opening == "OneBaseDefense"
            or self.time > DEFENSE_SWITCH_UNTIL
        ):
            return
        proxy = self._enemy_proxy_aggression()
        if self._enemy_committed_one_base() or proxy:
            self.build_order_runner.switch_opening("OneBaseDefense")
            self._switched_to_defense = True
            reason = "proxy all-in" if proxy else "committed one-base all-in"
            logger.warning(
                f"{self.time_formatted} SCOUT SWITCH -> OneBaseDefense ({reason})"
            )

    def _update_detection(self) -> None:
        """Latch detection need once any cloaked/burrowed unit or tech structure
        is scouted."""
        if self._need_detection:
            return
        found = any(
            u.is_cloaked or u.is_burrowed or u.type_id in CLOAK_BURROW_UNITS
            for u in self.enemy_units
        )
        if not found:
            found = any(
                u.type_id in CLOAK_BURROW_UNITS
                for units in self.mediator.get_enemy_army_dict.values()
                for u in units
            )
        if not found:
            found = any(
                s.type_id in CLOAK_BURROW_STRUCTURES
                for s in self.enemy_structures
            ) or (
                self.time < 270.0
                and self.enemy_structures.filter(
                    lambda s: s.type_id
                    in (UnitID.STARPORT, UnitID.STARPORTFLYING)
                ).amount
                >= 2
            )
        if found:
            self._need_detection = True
            if not self._detection_logged:
                self._detection_logged = True
                logger.warning(
                    f"{self.time_formatted} DETECTION NEEDED: cloak/burrow threat scouted"
                )

    def _midgame_nat_rescout(self) -> None:
        """Send one Probe to verify the enemy natural around 3:10-3:35 if our
        early scout missed a 2-base expansion (confirms 1-Rax FE vs 1-base
        5-Rax/6-Gate before our 04:45 3rd-Nexus decision)."""
        is_terran = self.enemy_race == Race.Terran
        start_t, end_t, abort_t = (
            (215.0, 275.0, 320.0) if is_terran else (190.0, 260.0, 300.0)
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
                return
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
        """Effective combat supply of ready enemy static defenses (Photon
        Cannons, Bunkers, Spine Crawlers, Planetary Fortresses) plus nearby
        supporting Shield Batteries within `radius` of `ref_pos`."""
        static_weights = {
            UnitID.PHOTONCANNON: 3.0,
            UnitID.BUNKER: 4.0,
            UnitID.SPINECRAWLER: 2.5,
            UnitID.PLANETARYFORTRESS: 10.0,
        }
        shooters = [
            s
            for s in self.enemy_structures
            if s.build_progress >= 0.85
            and s.type_id in static_weights
            and s.distance_to(ref_pos) <= radius
        ]
        sup = sum(static_weights[s.type_id] for s in shooters)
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
        Excludes flyers and Psionic Archons (Archons take 0 Immortal bonus
        damage and deal +10 biological splash to Zealots)."""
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
        if self.time >= 300.0 and queens > 4:
            light += 2.0 * (queens - 4)
        if self.time >= 300.0:
            ground_def_count = self.enemy_structures.of_type(
                {
                    UnitID.SPINECRAWLER,
                    UnitID.SPINECRAWLERUPROOTED,
                    UnitID.BUNKER,
                    UnitID.PLANETARYFORTRESS,
                    UnitID.PHOTONCANNON,
                }
            ).amount
            if ground_def_count >= 4:
                armored += 2.0 * ground_def_count
        return armored, light

    def _enemy_air_supply(self) -> float:
        """Scouted enemy FLYING combat army supply that threatens ground or
        air-dominance (excludes overlords, non-combat support flyers, and pure
        air-to-air VikingFighters / Corruptors)."""
        air = 0.0
        for units in self.mediator.get_enemy_army_dict.values():
            for u in units:
                if (
                    u.is_flying
                    and u.type_id not in WORKER_TYPES
                    and u.type_id not in SUPPORT_AIR_TYPES
                    and u.type_id
                    not in (UnitID.VIKINGFIGHTER, UnitID.CORRUPTOR)
                    and not u.is_hallucination
                ):
                    air += self.calculate_supply_cost(u.type_id)
        return air

    def _home_threat(self) -> Optional[Unit]:
        """Closest enemy combat unit near any of our townhalls or shelling
        our outer structures."""
        threats: list[Unit] = [
            u
            for u in self.enemy_units
            if u.type_id not in COMMON_UNIT_IGNORE_TYPES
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
        if not threats:
            return None
        return cy_closest_to(self.start_location, Units(threats, self))

    def _serious_home_threat(self) -> bool:
        """True when a real attack (>= 5.0 combat supply or >= 35% of our army)
        is threatening our bases."""
        threats = [
            u
            for u in self.enemy_units
            if u.type_id not in WORKER_TYPES
            and u.type_id not in COMMON_UNIT_IGNORE_TYPES
            and not u.is_memory
            and not u.is_hallucination
            and (
                any(u.distance_to(th) < DEFEND_RADIUS for th in self.townhalls)
                or any(
                    u.distance_to(s) < 14.0 for s in self.structures.ready
                )
            )
            and self._is_engageable_home_raider(u)
        ]
        if not threats:
            return False
        threat_supply = sum(
            self.calculate_supply_cost(u.type_id) for u in threats
        )
        own_army = max(self.supply_used - self.supply_workers, 1.0)
        return threat_supply >= 5.0 or threat_supply >= 0.35 * own_army

    def _early_aggression_seen(self) -> bool:
        """Enemy combat units, worker-pull squad, or proxy structures near our main."""
        combat = [
            u
            for u in self.enemy_units
            if u.type_id not in WORKER_TYPES
            and u.type_id not in COMMON_UNIT_IGNORE_TYPES
            and not u.is_memory
            and u.distance_to(self.start_location) < 50.0
        ]
        pulled_workers = [
            w
            for w in self.enemy_units
            if w.type_id in WORKER_TYPES
            and not w.is_memory
            and w.distance_to(self.start_location) < 32.0
        ]
        proxy = [
            s
            for s in self.enemy_structures
            if s.distance_to(self.start_location) < 50.0
        ]
        return (
            len(combat) >= 3
            or len(proxy) >= 1
            or len(pulled_workers) >= 5
            or (len(pulled_workers) >= 3 and len(combat) >= 1)
        )

    def _intel_rush(self) -> bool:
        """Race-aware early rush detection without false-triggering on 2-Rax FE."""
        m = self.mediator
        pulled_workers = sum(
            1
            for w in self.enemy_units
            if w.type_id in WORKER_TYPES
            and not w.is_memory
            and w.distance_to(self.start_location) < 32.0
        )
        close_combat = sum(
            1
            for u in self.enemy_units
            if u.type_id not in WORKER_TYPES
            and u.type_id not in COMMON_UNIT_IGNORE_TYPES
            and not u.is_memory
            and u.distance_to(self.start_location) < 32.0
        )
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
            or (
                self.time < 240.0
                and len(m.get_enemy_army_dict[UnitID.ROACH]) >= 3
            )
            or (
                self.time < 105.0
                and len(m.get_enemy_army_dict[UnitID.ZERGLING]) >= 1
            )
        ):
            return True
        if self._enemy_has_expanded:
            return False
        if m.get_enemy_marauder_rush:
            return True
        rax = self.enemy_structures.filter(
            lambda s: s.type_id in (UnitID.BARRACKS, UnitID.BARRACKSFLYING)
        ).amount
        rax_tl = self.enemy_structures(UnitID.BARRACKSTECHLAB).amount
        return (self.time < 120.0 and rax >= 3) or (
            self.time < 150.0 and rax >= 2 and rax_tl >= 2
        )

    @property
    def _unexpanded_two_base_hold(self) -> bool:
        """2-base anti-all-in posture (fixes Molly 1-base 5-Rax & saycheese
        1-base 6-Gate): when we already hold 2 ready Nexuses (`SafeExpand`) and
        the enemy still has not expanded between 03:15 and 06:30, keep Robo +
        Blink + 38 Probes running while pausing Base #3, scaling to 5-6
        Gateways + 2 Natural Shield Batteries, and holding defender's advantage."""
        return (
            len(self.townhalls.ready) >= 2
            and self.supply_workers >= 26
            and not self._enemy_has_expanded
            and 195.0 <= self.time < 390.0
            and not self._won_the_hold()
        )

    @property
    def _enemy_all_in(self) -> bool:
        """1-base emergency all-in read when we are still on 1 base or facing a
        close proxy contain. Once established on 2 ready bases (>=27 workers),
        `_unexpanded_two_base_hold` handles 1-base timings without capping
        workers at 28 or shutting off Robo/Blink tech."""
        if not (210.0 < self.time < 660.0):
            return False
        if self._enemy_has_expanded:
            return False
        proxy_contain = (
            self._fortified_static_supply(self.start_location, 45.0) >= 5.0
            or sum(
                1
                for s in self.enemy_structures
                if s.distance_to(self.start_location) < 48.0
                and s.type_id
                in (
                    UnitID.STARGATE,
                    UnitID.ROBOTICSFACILITY,
                    UnitID.GATEWAY,
                    UnitID.WARPGATE,
                    UnitID.BARRACKS,
                    UnitID.FACTORY,
                    UnitID.STARPORT,
                )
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
                and (
                    len(self.townhalls) >= 2
                    or (self.supply_used - self.supply_workers) >= 16.0
                )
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
        """True once an early/1-base all-in is weathered and our army clearly
        outweighs enemy units + proxy static defenses."""
        if self.time < 390.0:
            return False
        own = self.supply_used - self.supply_workers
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
                own >= 24.0
                and (
                    own >= 2.0 * max(enemy, 1.0)
                    or own_val >= 2.0 * max(enemy_val, 1.0)
                )
                and not self._home_threat()
            )
        ratio = 1.65 if static_home >= 6.0 else 1.5
        return own >= 18.0 and (
            own >= ratio * max(enemy, 1.0)
            or own_val >= ratio * max(enemy_val, 1.0)
        )

    def _update_emergency(self) -> None:
        """Rush defense mode: abort economic opening and lock into 1-base/early
        rush defense until stabilized."""
        intel_rush: bool = self._intel_rush()
        early_rush = (intel_rush or self._early_aggression_seen()) and (
            self.time < EARLY_THREAT_UNTIL
        )
        army_supply = self.supply_used - self.supply_workers
        scouted_enemy = (
            sum(
                self.calculate_supply_cost(u.type_id)
                for units in self.mediator.get_enemy_army_dict.values()
                for u in units
                if u.type_id not in WORKER_TYPES and not u.is_hallucination
            )
            + self._fortified_static_supply(self.start_location, 46.0)
        )
        if (
            self._won_the_hold()
            or (
                self.time >= 300.0
                and len(self.townhalls.ready) >= 2
                and army_supply >= 16.0
                and army_supply >= 1.8 * max(scouted_enemy, 1.0)
                and (
                    not self._home_threat()
                    or (
                        (self._enemy_has_expanded or self.time >= 360.0)
                        and not self._serious_home_threat()
                    )
                )
            )
            or (
                self.time >= 240.0
                and len(self.townhalls.ready) >= 2
                and self._enemy_has_expanded
                and army_supply >= 8.0
                and not self._serious_home_threat()
            )
        ):
            if self._emergency:
                self._emergency = False
                logger.warning(
                    f"{self.time_formatted} POST-HOLD: lockdown released "
                    f"(clearly ahead) - resuming full macro"
                )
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
