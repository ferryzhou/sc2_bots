"""Warp Prism combat juggling, Lock-On cancel, and forward Phasing Mode warp-in micro."""

from typing import Optional

from ares.behaviors.combat import CombatManeuver
from ares.behaviors.combat.individual import KeepUnitSafe, PathUnitToTarget
from sc2.ids.ability_id import AbilityId
from sc2.ids.buff_id import BuffId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.ids.upgrade_id import UpgradeId
from sc2.position import Point2
from sc2.unit import Unit
from sc2.units import Units

from bot.consts import COMMON_UNIT_IGNORE_TYPES

PRISM_JUGGLE_PRIORITY: dict[UnitID, int] = {
    UnitID.IMMORTAL: 0,
    UnitID.HIGHTEMPLAR: 1,
    UnitID.ARCHON: 2,
    UnitID.STALKER: 3,
}


class PrismMixin:
    """Dedicated Warp Prism combat pickup/drop juggling and forward Phasing Mode."""

    def _prism_pickup_candidate(
        self, prism: Unit, ground_allies: list[Unit], enemy_combat: Units
    ) -> Optional[Unit]:
        """Pick the highest-value friendly ground unit to rescue or juggle."""
        cargo_left = getattr(prism, "cargo_left", 8 - getattr(prism, "cargo_used", 0))
        if cargo_left < 2 or not ground_allies:
            return None
        locked: list[Unit] = []
        urgent_save: list[Unit] = []
        juggle_cd: list[Unit] = []
        for u in ground_allies:
            if u.type_id not in PRISM_JUGGLE_PRIORITY:
                continue
            if getattr(u, "cargo_size", 2) > cargo_left:
                continue
            dist = prism.distance_to(u)
            if dist > 12.0:
                continue
            if u.has_buff(BuffId.LOCKON):
                locked.append(u)
            elif u.shield_percentage < 0.30 and (
                u.type_id in (UnitID.IMMORTAL, UnitID.HIGHTEMPLAR, UnitID.ARCHON)
                or u.health_percentage < 0.70
            ):
                urgent_save.append(u)
            elif (
                u.type_id == UnitID.IMMORTAL
                and dist <= 8.5
                and u.weapon_cooldown > 12
                and u.shield_percentage < 0.75
                and enemy_combat
                and enemy_combat.closest_distance_to(u) < 12.0
            ):
                juggle_cd.append(u)
        if locked:
            return min(
                locked,
                key=lambda u: (PRISM_JUGGLE_PRIORITY[u.type_id], prism.distance_to(u)),
            )
        if urgent_save:
            return min(
                urgent_save,
                key=lambda u: (
                    PRISM_JUGGLE_PRIORITY[u.type_id],
                    u.shield_percentage,
                    prism.distance_to(u),
                ),
            )
        if juggle_cd:
            return min(juggle_cd, key=lambda u: prism.distance_to(u))
        return None

    def _prism_drop_spot(
        self, prism: Unit, enemy_combat: Units, anchor: Point2
    ) -> Point2:
        """Choose a pathable ground drop spot slightly behind the front line."""
        if enemy_combat:
            closest_e = enemy_combat.closest_to(prism)
            cand = prism.position.towards(closest_e.position, -3.0)
            if self.in_pathing_grid(cand):
                return cand
        if self.in_pathing_grid(prism.position):
            return prism.position
        return anchor

    def _prism_harass_target(
        self, enemy_combat: Units, aa_threats: list[Unit], anchor: Point2
    ) -> Optional[Point2]:
        """Pick an undefended enemy expansion for backline Warp Prism Chargelot warp-ins."""
        if (
            UpgradeId.CHARGE not in self.state.upgrades
            or len(self.townhalls) < 3
            or self.structures(UnitID.WARPGATE).ready.amount < 4
            or self._serious_home_threat()
            or (enemy_combat and enemy_combat.closest_distance_to(anchor) < 16.0)
        ):
            return None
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
        if not enemy_ths:
            return None
        safe_ths = [
            th
            for th in enemy_ths
            if not any(e.distance_to(th) < 14.0 for e in aa_threats)
        ]
        if not safe_ths:
            return None
        best = min(
            safe_ths,
            key=lambda th: (
                sum(1 for e in enemy_combat if e.distance_to(th) < 14.0),
                0 if th.distance_to(self.enemy_start_locations[0]) > 10.0 else 1,
                -th.distance_to(anchor),
            ),
        )
        return self._clamp_to_map(best.position.towards(self.game_info.map_center, -4.5))

    def _step_single_prism(
        self,
        prism: Unit,
        ground_allies: list[Unit],
        enemy_combat: Units,
        aa_threats: list[Unit],
        anchor: Point2,
    ) -> None:
        """Execute pickup/drop juggle, AA safety, or forward/harass Phasing Mode."""
        air_grid = self.mediator.get_air_grid
        passengers = getattr(prism, "passengers", set())
        cargo_used = getattr(prism, "cargo_used", len(passengers))
        near_aa = [
            e
            for e in aa_threats
            if e.distance_to(prism) < max(e.air_range, 7.0) + 2.2
        ]
        harass_pos = self._prism_harass_target(enemy_combat, aa_threats, anchor)
        if prism.type_id == UnitID.WARPPRISMPHASING:
            in_harass_phase = (
                harass_pos is not None and prism.distance_to(harass_pos) < 8.0
            )
            need_unphase = (
                bool(near_aa)
                or prism.has_buff(BuffId.LOCKON)
                or prism.shield_percentage < 0.75
                or (
                    not in_harass_phase
                    and (not self._commenced_attack or prism.distance_to(anchor) > 16.0)
                )
                or self._prism_pickup_candidate(prism, ground_allies, enemy_combat)
                is not None
            )
            if need_unphase:
                prism(AbilityId.MORPH_WARPPRISMTRANSPORTMODE)
            return

        if cargo_used > 0:
            danger = (
                prism.has_buff(BuffId.LOCKON)
                or prism.health_percentage < 0.50
                or (bool(near_aa) and prism.shield_percentage < 0.45)
            )
            ready_to_fire = any(
                getattr(p, "weapon_cooldown", 0) <= 5 for p in passengers
            )
            safe_now = not near_aa or all(
                e.distance_to(prism) > max(e.air_range, 6.0) + 1.0 for e in near_aa
            )
            if danger or (ready_to_fire and safe_now) or not enemy_combat:
                drop_pos = self._prism_drop_spot(prism, enemy_combat, anchor)
                prism(AbilityId.UNLOADALLAT_WARPPRISM, drop_pos)
                return
            retreat_target = (
                self._clamp_to_map(prism.position.towards(near_aa[0].position, -4.5))
                if near_aa
                else anchor
            )
            maneuver = CombatManeuver()
            maneuver.add(
                PathUnitToTarget(unit=prism, grid=air_grid, target=retreat_target)
            )
            self.register_behavior(maneuver)
            return

        if prism.has_buff(BuffId.LOCKON):
            cyclones = [e for e in aa_threats if e.type_id == UnitID.CYCLONE]
            src = (
                min(cyclones, key=lambda c: prism.distance_to(c)).position
                if cyclones
                else (near_aa[0].position if near_aa else self.enemy_start_locations[0])
            )
            flee_pos = self._clamp_to_map(prism.position.towards(src, -10.0))
            maneuver = CombatManeuver()
            maneuver.add(PathUnitToTarget(unit=prism, grid=air_grid, target=flee_pos))
            self.register_behavior(maneuver)
            return

        if bool(near_aa) and prism.shield_percentage < 0.35:
            maneuver = CombatManeuver()
            maneuver.add(KeepUnitSafe(unit=prism, grid=air_grid))
            self.register_behavior(maneuver)
            return

        if target := self._prism_pickup_candidate(prism, ground_allies, enemy_combat):
            prism(AbilityId.LOAD_WARPPRISM, target)
            return

        if (
            harass_pos is not None
            and not near_aa
            and prism.shield_percentage >= 0.80
        ):
            if prism.distance_to(harass_pos) < 5.5 and self.in_pathing_grid(prism.position):
                prism(AbilityId.MORPH_WARPPRISMPHASINGMODE)
                return
            maneuver = CombatManeuver()
            maneuver.add(PathUnitToTarget(unit=prism, grid=air_grid, target=harass_pos))
            self.register_behavior(maneuver)
            return

        if (
            self._commenced_attack
            and not near_aa
            and prism.shield_percentage >= 0.80
            and bool(self.structures(UnitID.WARPGATE).ready)
            and prism.distance_to(self.attack_target) < 28.0
            and prism.distance_to(anchor) < 12.0
            and self.in_pathing_grid(prism.position)
        ):
            prism(AbilityId.MORPH_WARPPRISMPHASINGMODE)
            return

        escort_pos = anchor
        if enemy_combat:
            closest_e = enemy_combat.closest_to(anchor)
            escort_pos = self._clamp_to_map(anchor.towards(closest_e.position, -3.5))
        maneuver = CombatManeuver()
        maneuver.add(PathUnitToTarget(unit=prism, grid=air_grid, target=escort_pos))
        self.register_behavior(maneuver)

    def _micro_warp_prisms(self, all_forces: Units) -> None:
        """Control all Warp Prisms (transport and phasing) to juggle Immortals and cancel Lock-On."""
        prisms = self.units.of_type({UnitID.WARPPRISM, UnitID.WARPPRISMPHASING}).ready
        if not prisms:
            return
        ground_allies = [
            u
            for u in all_forces
            if not u.is_flying and u.type_id in PRISM_JUGGLE_PRIORITY
        ]
        enemy_combat = self.enemy_units.filter(
            lambda u: not u.is_memory
            and not u.is_hallucination
            and u.type_id not in COMMON_UNIT_IGNORE_TYPES
        )
        aa_threats = [e for e in enemy_combat if e.can_attack_air] + [
            s
            for s in self.enemy_structures
            if s.can_attack_air and s.build_progress >= 0.9
        ]
        immortals = [u for u in ground_allies if u.type_id == UnitID.IMMORTAL]
        if immortals:
            anchor = immortals[0].position
        elif ground_allies:
            anchor = ground_allies[0].position
        else:
            anchor = self.start_location
        for prism in prisms:
            self._step_single_prism(
                prism, ground_allies, enemy_combat, aa_threats, anchor
            )
