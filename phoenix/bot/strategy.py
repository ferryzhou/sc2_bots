"""Macro-strategy decisions: composition selection, base pacing, and engage geometry."""

from typing import Optional

from ares.consts import WORKER_TYPES
from cython_extensions import cy_closest_to
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.ids.upgrade_id import UpgradeId
from sc2.position import Point2
from sc2.unit import Unit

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
    IMMORTAL_COMP,
    LATE_COMP,
    LIGHT_TRIGGER,
    MIXED_ROBO_COMP,
    TOWNHALL_TYPES,
)


class StrategyMixin:
    """Army composition, expansion pacing, base selection, and engage geometry."""

    def _production_base(self) -> Point2:
        """Return a live, safe base location for macro building placement."""
        ready_th = self.townhalls.ready
        if not ready_th:
            return self.start_location
        main_th = ready_th.closer_than(10.0, self.start_location)
        if main_th:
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
                self.structures.closer_than(22.0, self.start_location).amount
                < 14
                or self.mediator.request_building_placement(
                    base_location=self.start_location,
                    structure_type=UnitID.GATEWAY,
                    within_psionic_matrix=True,
                    reserve_placement=False,
                    production=True,
                )
                is not None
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
            ready_th,
            key=lambda th: enemy_combat.closest_distance_to(th.position),
        ).position

    @property
    def attack_target(self) -> Point2:
        if self.enemy_structures:
            near_home = self.enemy_structures.filter(
                lambda s: any(
                    s.distance_to(th) < 40.0 for th in self.townhalls
                )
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
        """Healthy target Nexus count based on game clock, worker saturation,
        enemy expansion read, and army safety."""
        target = 1
        if self.time >= 160.0 or self.supply_workers >= 18:
            target = 2
        gates_total = (
            self.structures(UnitID.GATEWAY).amount
            + self.structures(UnitID.WARPGATE).amount
            + self.already_pending(UnitID.GATEWAY)
        )
        safe_for_third = (
            self._enemy_has_expanded
            or self.time >= 390.0
            or army_supply >= 36.0
        )
        if (
            safe_for_third
            and gates_total >= 3
            and (
                (
                    self.time >= 285.0
                    and self.supply_workers >= 34
                    and army_supply >= 14.0
                )
                or (
                    self.time >= 330.0
                    and self.supply_workers >= 38
                    and army_supply >= 10.0
                )
            )
        ):
            target = 3
        if (
            self.time >= 450.0
            and self.supply_workers >= 52
            and army_supply >= 22.0
        ) or (
            self.time >= 510.0
            and self.supply_workers >= 58
            and army_supply >= 16.0
        ):
            target = 4
        if (
            self.time >= 600.0
            and self.supply_workers >= 66
            and army_supply >= 28.0
        ):
            target = 5
        if (
            self.time >= 480.0
            and self.supply_workers >= 54
            and army_supply >= 20.0
        ):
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
        if capital_air >= 6.0 or any(
            s.type_id in (UnitID.FUSIONCORE, UnitID.FLEETBEACON)
            for s in self.enemy_structures
        ):
            self._seen_capital_air = True
        capital_air_tech = self._seen_capital_air or voidray_supply >= 12.0
        if capital_air_tech:
            return (
                CHARGELOT_CAPITAL_AIR_COMP
                if (has_charge and ground >= 8.0)
                else CAPITAL_AIR_COMP
            )
        own_aa_supply = (
            2.0
            * (
                self.units(UnitID.STALKER).amount
                + self.already_pending(UnitID.STALKER)
            )
            + 4.0
            * (
                self.units(UnitID.VOIDRAY).amount
                + self.already_pending(UnitID.VOIDRAY)
            )
            + 5.0
            * (
                self.units(UnitID.TEMPEST).amount
                + self.already_pending(UnitID.TEMPEST)
            )
            + 4.0 * self.units(UnitID.ARCHON).amount
        )
        if (
            (
                air >= AIR_TRIGGER
                and air > max(armored, light)
                and (ground < 8.0 or own_aa_supply < 2.2 * air)
            )
            or (
                air >= 9.0
                and air >= 0.75 * max(armored, light)
                and (ground < 8.0 or own_aa_supply < 2.2 * air)
            )
            or (
                air >= 16.0
                and air >= 0.5 * ground
                and (ground < 8.0 or own_aa_supply < 2.2 * air)
            )
            or (air >= 6.0 and own_aa_supply < 1.5 * air)
        ):
            return (
                CHARGELOT_AA_COMP
                if (has_charge and ground >= 10.0)
                else ARMY_COMP
            )

        # Never run 45%-Zealot ground comps into 2+ enemy Colossi (DemsToss) or
        # 2+ enemy Archons (ArchonBot: +10 bio splash vaporizes clumped Zealots).
        enemy_colossi = len(enemy_dict[UnitID.COLOSSUS])
        enemy_archons = len(enemy_dict[UnitID.ARCHON])
        low_air = air < 6.0 and enemy_colossi < 2 and enemy_archons < 2

        if armored >= ARMORED_TRIGGER and light >= LIGHT_TRIGGER:
            if has_charge:
                return (
                    CHARGELOT_GROUND_MIXED_COMP
                    if low_air
                    else CHARGELOT_MIXED_COMP
                )
            return MIXED_ROBO_COMP
        if armored >= ARMORED_TRIGGER and armored >= light:
            if has_charge:
                return (
                    CHARGELOT_GROUND_IMMORTAL_COMP
                    if low_air
                    else CHARGELOT_IMMORTAL_COMP
                )
            return IMMORTAL_COMP
        if light >= LIGHT_TRIGGER and light > armored:
            if has_charge:
                return (
                    CHARGELOT_GROUND_COLOSSUS_COMP
                    if low_air
                    else CHARGELOT_COLOSSUS_COMP
                )
            return COLOSSUS_COMP
        if enemy_archons >= 2:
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

    def _ground_engage_pos(
        self, flyer_pos: Point2, ref_pos: Point2, max_range: float = 6.8
    ) -> Optional[Point2]:
        """Return a pathable ground tile within `max_range` of `flyer_pos`
        preferring the same terrain plateau as `ref_pos`."""
        ref_h = self.get_terrain_height(ref_pos)
        flyer_pathable = self.in_pathing_grid(flyer_pos)
        if (
            flyer_pathable
            and abs(self.get_terrain_height(flyer_pos) - ref_h) <= 4.0
        ):
            return flyer_pos

        anchors: list[Point2] = [ref_pos]
        for th in self.townhalls:
            if th.distance_to(flyer_pos) < 26.0:
                anchors.append(th.position)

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
                if d > dist_anc + 2.0:
                    continue
                cand = flyer_pos.towards(anc, d)
                if self.in_pathing_grid(cand):
                    if abs(self.get_terrain_height(cand) - ref_h) <= 4.0:
                        same_level.append(cand)
                    else:
                        any_level.append(cand)

        if not same_level:
            radii = (
                (min(max_range, 5.2), max_range)
                if max_range > 5.3
                else (max_range,)
            )
            for r in radii:
                for dx, dy in (
                    (r, 0.0),
                    (-r, 0.0),
                    (0.0, r),
                    (0.0, -r),
                    (0.707 * r, 0.707 * r),
                    (0.707 * r, -0.707 * r),
                    (-0.707 * r, 0.707 * r),
                    (-0.707 * r, -0.707 * r),
                ):
                    cand = Point2((flyer_pos.x + dx, flyer_pos.y + dy))
                    if (
                        0 <= cand.x < self.game_info.map_size.width
                        and 0 <= cand.y < self.game_info.map_size.height
                        and self.in_pathing_grid(cand)
                    ):
                        if abs(self.get_terrain_height(cand) - ref_h) <= 4.0:
                            same_level.append(cand)
                        else:
                            any_level.append(cand)

        if same_level:
            return min(same_level, key=lambda p: p.distance_to(ref_pos))
        if flyer_pathable:
            return flyer_pos
        if any_level:
            return min(any_level, key=lambda p: p.distance_to(ref_pos))
        return None

    def _is_engageable_home_raider(self, u: Unit) -> bool:
        """Ignore enemy flyers parked out in unreachable void space (>6.5 tiles
        beyond our cliff edge and not actively in weapon range of our workers
        or structures)."""
        if not u.is_flying:
            return True
        if self.units.of_type(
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
