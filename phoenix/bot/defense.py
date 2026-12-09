"""Probe defense, mineral-line evacuation, Observer positioning, and home-threat splitting."""

from typing import Optional

import numpy as np
from ares.consts import WORKER_TYPES, UnitRole
from cython_extensions import cy_closest_to
from sc2.ids.ability_id import AbilityId
from sc2.ids.buff_id import BuffId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.position import Point2
from sc2.unit import Unit
from sc2.units import Units

from bot.consts import (
    CLOAK_BURROW_UNITS,
    COMMON_UNIT_IGNORE_TYPES,
    DEFEND_RADIUS,
    STATIC_DEFENSE_WEIGHTS,
    WIDOW_MINE_TYPES,
)

LETHAL_PROXY_TYPES: set[UnitID] = {
    UnitID.PHOTONCANNON,
    UnitID.PYLON,
    UnitID.BUNKER,
    UnitID.SPINECRAWLER,
    UnitID.HATCHERY,
    UnitID.GATEWAY,
    UnitID.BARRACKS,
}

RAIDER_EXTRA_TYPES: set[UnitID] = WIDOW_MINE_TYPES | {
    UnitID.ORACLE,
    UnitID.BANSHEE,
    UnitID.LURKERMPBURROWED,
    UnitID.MEDIVAC,
}

HIGH_BURST_RAIDER_TYPES: set[UnitID] = WIDOW_MINE_TYPES | {
    UnitID.BANSHEE,
    UnitID.ORACLE,
    UnitID.DARKTEMPLAR,
    UnitID.LURKERMPBURROWED,
    UnitID.BANELING,
    UnitID.HELLION,
    UnitID.HELLIONTANK,
    UnitID.THOR,
    UnitID.THORAP,
    UnitID.MEDIVAC,
    UnitID.REAPER,
    UnitID.LOCUSTMP,
    UnitID.SPINECRAWLER,
    UnitID.PLANETARYFORTRESS,
}

MOBILE_DETECTOR_TYPES: set[UnitID] = {
    UnitID.RAVEN,
    UnitID.OBSERVER,
    UnitID.OBSERVERSIEGEMODE,
    UnitID.OVERSEER,
    UnitID.OVERSEERSIEGEMODE,
}


class DefenseMixin:
    """Worker safety, Observer control, and multi-front home-defense coordination."""

    def _counter_proxy_structures(self) -> None:
        """Pull nearby Probes onto unfinished lethal proxy structures when safe."""
        if (
            self.time > 300.0
            or self.workers.amount <= 14
            or self.units(UnitID.STALKER).amount >= 2
        ):
            return
        enemy_combat_home = sum(
            1
            for u in self.enemy_units
            if not u.is_memory
            and u.type_id not in WORKER_TYPES
            and u.type_id not in COMMON_UNIT_IGNORE_TYPES
            and u.distance_to(self.start_location) < 24.0
        )
        if enemy_combat_home >= 2:
            return
        ready_static = [
            s
            for s in self.enemy_structures
            if s.build_progress >= 1.0 and s.type_id in STATIC_DEFENSE_WEIGHTS
        ]
        proxies = [
            s
            for s in self.enemy_structures
            if s.type_id in LETHAL_PROXY_TYPES
            and any(s.distance_to(th) < 28.0 for th in self.townhalls)
            and (
                s.build_progress < 0.95
                or s.type_id
                not in (UnitID.PHOTONCANNON, UnitID.BUNKER, UnitID.SPINECRAWLER)
            )
            and all(s.distance_to(rs) > 8.2 for rs in ready_static)
        ]
        if not proxies:
            return
        proxies.sort(
            key=lambda s: (
                s.build_progress >= 1.0,
                s.type_id not in (UnitID.PHOTONCANNON, UnitID.BUNKER),
                s.build_progress,
            )
        )
        target = proxies[0]
        max_pull = (
            6
            if (
                target.type_id in (UnitID.PHOTONCANNON, UnitID.BUNKER)
                and target.build_progress < 0.95
            )
            else 4
        )
        for probe in self.workers.sorted_by_distance_to(target)[:max_pull]:
            if probe.shield_percentage < 0.25 and probe.health_percentage < 0.6:
                continue
            if not probe.orders or probe.orders[0].ability.id not in (
                AbilityId.ATTACK,
                AbilityId.ATTACK_ATTACK,
            ):
                probe.attack(target)

    @staticmethod
    def _probe_escape_dest(
        probe: Unit, raider: Unit, safe_ths: list[Unit]
    ) -> Point2:
        if safe_ths and raider.type_id not in WIDOW_MINE_TYPES:
            return min(safe_ths, key=lambda th: th.distance_to(probe)).position
        return probe.position.towards(raider.position, -9.0)

    def _defend_early_worker_rush(self) -> bool:
        """Pull healthy Probes to fight early worker rushes or low-army main breaches."""
        if self.time >= 300.0 or not self.workers or not self.townhalls.ready:
            return False
        inv_workers = [
            u
            for u in self.enemy_units
            if not u.is_memory
            and u.type_id in WORKER_TYPES
            and u.distance_to(self.start_location) < 18.0
        ]
        inv_melee = [
            u
            for u in self.enemy_units
            if not u.is_memory
            and u.type_id in (UnitID.ZEALOT, UnitID.ZERGLING)
            and u.distance_to(self.start_location) < 16.0
        ]
        defenders = self.mediator.get_units_from_role(
            role=UnitRole.CONTROL_GROUP_EIGHT, unit_type=self.worker_type
        )
        harassing_worker = len(inv_workers) >= 2 or (
            len(inv_workers) == 1
            and self._army_supply() < 2.0
            and any(
                inv_workers[0].distance_to(p) < 2.5
                for p in self.workers
            )
            and any(
                p.shield_percentage < 0.9 or p.health_percentage < 1.0
                for p in self.workers
            )
        )
        if not harassing_worker and not (
            len(inv_melee) >= 2
            and self._army_supply() < 6.0
            and len(self.townhalls.ready) <= 2
        ):
            for probe in defenders:
                self.mediator.assign_role(tag=probe.tag, role=UnitRole.GATHERING)
            return False
        targets = inv_melee + inv_workers
        anchor = targets[0].position
        reserve_wk = 1 if len(inv_workers) >= 4 else 3
        need = min(
            max(0, self.workers.amount - reserve_wk),
            len(inv_workers) + 4 * len(inv_melee) + 4,
        )
        far_min = (
            max(
                self.mineral_field.closer_than(12.0, self.start_location),
                key=lambda m: m.distance_to(anchor),
            )
            if self.mineral_field.closer_than(12.0, self.start_location)
            else None
        )
        pulled_tags: set[int] = set()
        for probe in sorted(self.workers, key=lambda p: p.distance_to(anchor)):
            if len(pulled_tags) >= need:
                break
            if probe.shield_percentage < 0.15 and probe.health_percentage < 0.75:
                self.mediator.assign_role(tag=probe.tag, role=UnitRole.GATHERING)
                if far_min is not None:
                    probe.gather(far_min)
                continue
            self.mediator.assign_role(
                tag=probe.tag, role=UnitRole.CONTROL_GROUP_EIGHT
            )
            in_reach = [e for e in targets if e.distance_to(probe) <= 2.5]
            pool = in_reach if in_reach else targets
            target = min(
                pool,
                key=lambda e: (
                    float(e.health_percentage) + float(e.shield_percentage),
                    e.distance_to(probe),
                ),
            )
            probe.attack(target)
            pulled_tags.add(probe.tag)
        for probe in defenders:
            if probe.tag not in pulled_tags:
                self.mediator.assign_role(tag=probe.tag, role=UnitRole.GATHERING)
        return bool(pulled_tags)

    def _evacuate_harassed_probes(self) -> None:
        """Evacuate mineral-line Probes from burst raiders and restore when clear."""
        if not self.townhalls.ready or not self.workers:
            return
        unit_raiders = self.enemy_units.filter(
            lambda u: self._is_real_enemy_combat(u)
            and (u.can_attack_ground or u.type_id in RAIDER_EXTRA_TYPES)
            and any(u.distance_to(th) < 16.0 for th in self.townhalls.ready)
        )
        static_raiders = self.enemy_structures.filter(
            lambda s: s.build_progress >= 0.9
            and s.type_id in (UnitID.SPINECRAWLER, UnitID.PLANETARYFORTRESS)
            and any(s.distance_to(th) < 16.0 for th in self.townhalls.ready)
        )
        raiders = unit_raiders + static_raiders
        safe_ths = [
            th
            for th in self.townhalls.ready
            if not raiders or raiders.closest_distance_to(th) > 16.0
        ]
        evacuated = self.mediator.get_units_from_role(
            role=UnitRole.CONTROL_GROUP_NINE, unit_type=self.worker_type
        )
        for probe in evacuated:
            if not raiders or raiders.closest_distance_to(probe) > 10.5:
                self.mediator.assign_role(tag=probe.tag, role=UnitRole.GATHERING)
            else:
                probe.move(
                    self._probe_escape_dest(
                        probe, raiders.closest_to(probe), safe_ths
                    )
                )

        if not raiders:
            return
        gathering = self.mediator.get_units_from_role(
            role=UnitRole.GATHERING, unit_type=self.worker_type
        )
        if not gathering:
            return
        evacuated_tags: set[int] = set()
        for raider in raiders:
            high_burst = (
                raider.is_cloaked or raider.type_id in HIGH_BURST_RAIDER_TYPES
            )
            if raider.type_id in WIDOW_MINE_TYPES:
                radius = 8.0
            elif raider.type_id == UnitID.MEDIVAC:
                radius = 6.5
            else:
                radius = 7.5 if high_burst else 6.0

            for probe in gathering.closer_than(radius, raider):
                if probe.tag in evacuated_tags or (
                    not high_burst and probe.shield_percentage >= 0.75
                ):
                    continue
                evacuated_tags.add(probe.tag)
                self.mediator.remove_worker_from_mineral(worker_tag=probe.tag)
                self.mediator.assign_role(
                    tag=probe.tag, role=UnitRole.CONTROL_GROUP_NINE
                )
                probe.move(self._probe_escape_dest(probe, raider, safe_ths))

    def _observer_army_center(self, forces: Units, hidden: Units) -> Point2:
        """Compute primary escort anchor for army Observers."""
        if forces and self._commenced_attack:
            supported = [
                f
                for f in forces
                if sum(1 for a in forces if a.distance_to(f) < 9.0) >= 3
            ]
            pool = Units(supported, self) if supported else forces
            return cy_closest_to(self.attack_target, pool).position
        if forces:
            robo_f = forces.of_type(
                {UnitID.IMMORTAL, UnitID.COLOSSUS, UnitID.ARCHON}
            )
            exposed = (
                max(robo_f, key=lambda r: r.distance_to(self.start_location))
                if robo_f
                else None
            )
            if (
                exposed is not None
                and exposed.distance_to(self.start_location) > 22.0
                and any(u.distance_to(exposed) < 18.0 for u in hidden)
            ):
                return exposed.position
            return forces.center
        return self.main_base_ramp.top_center

    def _assign_home_observers(
        self,
        observers: Units,
        hidden: Units,
        home_hidden: Units,
        ready_ths_exposed: list[Unit],
    ) -> tuple[dict[int, Point2], dict[int, Unit]]:
        """Assign mineral-line anchor positions or specific home hidden targets."""
        base_obs_dest: dict[int, Point2] = {}
        if (
            self._need_detection
            and not self._commenced_attack
            and len(ready_ths_exposed) >= 2
            and len(observers) >= 2
        ):
            rem_obs = list(observers)
            for th in ready_ths_exposed[: min(len(rem_obs), len(ready_ths_exposed))]:
                best_o = min(rem_obs, key=lambda o: o.distance_to(th))
                rem_obs = [o for o in rem_obs if o.tag != best_o.tag]
                th_hidden = [u for u in hidden if u.distance_to(th) < 22.0]
                if th_hidden:
                    near_h = min(th_hidden, key=lambda u: u.distance_to(th))
                    base_obs_dest[best_o.tag] = th.position.towards(
                        near_h.position, min(th.distance_to(near_h), 7.5)
                    )
                else:
                    base_obs_dest[best_o.tag] = th.position

        home_assign: dict[int, Unit] = {}
        if home_hidden and not base_obs_dest:
            obs_pool = list(observers)
            t1 = home_hidden.closest_to(self.start_location)
            obs1 = min(obs_pool, key=lambda o: o.distance_to(t1))
            home_assign[obs1.tag] = home_hidden.closest_to(obs1)
            obs_pool = [o for o in obs_pool if o.tag != obs1.tag]
            uncovered = [
                u
                for u in home_hidden
                if u.distance_to(home_assign[obs1.tag]) > 10.0
            ]
            if (
                uncovered
                and obs_pool
                and (not self._commenced_attack or len(observers) >= 3)
            ):
                t2 = max(
                    uncovered, key=lambda u: u.distance_to(home_assign[obs1.tag])
                )
                obs2 = min(obs_pool, key=lambda o: o.distance_to(t2))
                home_assign[obs2.tag] = t2
        return base_obs_dest, home_assign

    def _observer_hover_dest(
        self,
        obs: Unit,
        target_unit: Unit,
        home_mode: bool,
        aa_structures: Units,
        mobile_detectors: Units,
        aa_threats: Units,
    ) -> Point2:
        """Compute safe standoff detection hover point over `target_unit`."""
        near_det = (
            obs.is_revealed
            or any(target_unit.distance_to(s) < 11.0 for s in aa_structures)
            or any(target_unit.distance_to(d) < 13.0 for d in mobile_detectors)
        )
        hover = (
            9.0
            if near_det
            else (
                5.5
                if any(target_unit.distance_to(u) < 12.0 for u in aa_threats)
                else 2.5
            )
        )
        anchor = (
            self.townhalls.closest_to(target_unit).position
            if (home_mode and self.townhalls)
            else self.start_location
        )
        raw = target_unit.position.towards(anchor, hover)
        if home_mode and target_unit.is_flying and not self.in_pathing_grid(raw):
            return (
                self._ground_engage_pos(target_unit.position, anchor, 6.5)
                or target_unit.position.towards(anchor, 5.5)
            )
        return raw

    def _step_single_observer(
        self,
        idx: int,
        obs: Unit,
        observers: Units,
        forces: Units,
        army_center: Point2,
        enemy_nat: Point2,
        base_obs_dest: dict[int, Point2],
        home_assign: dict[int, Unit],
        army_hidden: Units,
        ready_ths_exposed: list[Unit],
        aa_threats: Units,
        mobile_detectors: Units,
        aa_structures: Units,
        widow_mines: Units,
        air_grid: np.ndarray,
    ) -> None:
        """Execute survival evade or role destination move for a single Observer."""
        if obs.has_buff(BuffId.LOCKON):
            cyclones = aa_threats.of_type(UnitID.CYCLONE)
            away = (
                obs.position.towards(cyclones.closest_to(obs).position, -10.0)
                if cyclones
                else self.start_location
            )
            obs.move(away)
            return

        revealed_aa = (
            obs.is_revealed
            or any(obs.distance_to(d) < 12.5 for d in mobile_detectors)
        ) and any(
            obs.distance_to(u)
            < max(u.air_range, 7.0 if u.type_id == UnitID.CYCLONE else 5.0) + 1.5
            for u in aa_threats
        )
        if (
            obs.shield_percentage < 0.35
            or any(obs.distance_to(m) < 6.2 for m in widow_mines)
            or any(
                obs.distance_to(s) < max(s.air_range, 7.0) + 1.5
                for s in aa_structures
            )
            or revealed_aa
        ):
            obs.move(
                self.mediator.find_closest_safe_spot(
                    from_pos=obs.position, grid=air_grid
                )
            )
            return

        if obs.tag in base_obs_dest:
            dest = base_obs_dest[obs.tag]
        elif obs.tag in home_assign:
            dest = self._observer_hover_dest(
                obs,
                home_assign[obs.tag],
                True,
                aa_structures,
                mobile_detectors,
                aa_threats,
            )
        elif army_hidden and (
            not home_assign or len(observers) == 1 or self._commenced_attack
        ):
            dest = self._observer_hover_dest(
                obs,
                army_hidden.closest_to(army_center),
                not self._commenced_attack,
                aa_structures,
                mobile_detectors,
                aa_threats,
            )
        elif (
            self._obs_nat_check_active
            and (not self._need_detection or len(observers) >= 3)
            and idx == len(observers) - 1
        ):
            dest = enemy_nat
            if obs.distance_to(enemy_nat) < 9.0:
                self._obs_nat_check_active = False
        elif (
            self._need_detection
            and not self._commenced_attack
            and ready_ths_exposed
            and (idx > 0 or not forces)
        ):
            dest = ready_ths_exposed[idx % len(ready_ths_exposed)].position
        elif (
            idx == 0 or (home_assign and obs.tag not in home_assign)
        ) and forces:
            near_aa = any(army_center.distance_to(u) < 14.0 for u in aa_threats)
            near_hidden = any(army_center.distance_to(u) < 16.0 for u in army_hidden)
            if near_hidden:
                trail = 3.0
            elif near_aa and not self._need_detection:
                trail = 9.5
            elif near_aa:
                trail = 6.5
            else:
                trail = 4.0
            dest = army_center.towards(self.start_location, trail)
        elif ready_ths_exposed:
            dest = ready_ths_exposed[0].position
        else:
            dest = army_center

        if obs.distance_to(dest) > 2.0:
            obs.move(dest)

    def _micro_observers(self, forces: Units) -> None:
        """Position Observers for base detection, enemy nat checks, and army escort."""
        observers = self.units(UnitID.OBSERVER)
        if not observers:
            return
        non_threat_cloak = COMMON_UNIT_IGNORE_TYPES | {
            UnitID.OBSERVER,
            UnitID.OBSERVERSIEGEMODE,
        }
        hidden = self.enemy_units.filter(
            lambda u: not u.is_memory
            and u.type_id not in non_threat_cloak
            and (u.is_cloaked or u.is_burrowed or u.type_id in CLOAK_BURROW_UNITS)
        )
        home_hidden = hidden.filter(
            lambda u: any(u.distance_to(th) < 30.0 for th in self.townhalls)
            and self._is_engageable_home_raider(u)
        )
        enemy_nat: Point2 = self.mediator.get_enemy_nat
        if (
            self._enemy_has_expanded
            or home_hidden
            or (self._need_detection and len(observers) < 3)
            or self._home_threat()
        ):
            self._obs_nat_check_active = False
        elif (
            not self._obs_nat_check_active
            and (not self._need_detection or len(observers) >= 3)
            and self.time >= 220.0
            and self.time - self._last_obs_nat_check >= 60.0
        ):
            self._obs_nat_check_active = True
            self._last_obs_nat_check = self.time

        army_center = self._observer_army_center(forces, hidden)
        aa_threats = self.enemy_units.filter(
            lambda u: not u.is_memory
            and not u.is_hallucination
            and (
                u.can_attack_air
                or u.type_id in (WIDOW_MINE_TYPES | {UnitID.AUTOTURRET})
            )
        )
        mobile_detectors = self.enemy_units.filter(
            lambda u: not u.is_memory and u.type_id in MOBILE_DETECTOR_TYPES
        )
        aa_structures = self.enemy_structures.filter(
            lambda s: s.can_attack_air and s.is_ready
        )
        widow_mines = self.enemy_units.filter(
            lambda u: not u.is_memory and u.type_id in WIDOW_MINE_TYPES
        )
        ready_ths_exposed = sorted(
            self.townhalls.ready,
            key=lambda th: th.distance_to(self.start_location),
            reverse=True,
        )
        base_obs_dest, home_assign = self._assign_home_observers(
            observers, hidden, home_hidden, ready_ths_exposed
        )
        army_hidden = hidden.filter(
            lambda u: u.distance_to(army_center) < 25.0
            and (not u.is_flying or self._is_engageable_home_raider(u))
        )
        air_grid: np.ndarray = self.mediator.get_air_grid

        for idx, obs in enumerate(observers):
            self._step_single_observer(
                idx,
                obs,
                observers,
                forces,
                army_center,
                enemy_nat,
                base_obs_dest,
                home_assign,
                army_hidden,
                ready_ths_exposed,
                aa_threats,
                mobile_detectors,
                aa_structures,
                widow_mines,
                air_grid,
            )

    def _try_split_minor_harass(
        self,
        threat: Unit,
        local_home: Units,
        local_home_supply: float,
        forces: Units,
        forces_supply: float,
    ) -> Optional[tuple[Units, float]]:
        """Peel a proportional defender squad vs minor harass while main push continues."""
        large_army_override = (
            forces_supply >= 50.0 or self.supply_used >= 160
        ) and local_home_supply <= max(10.0, 0.25 * forces_supply)
        if not (
            not self._emergency
            and (
                (
                    self._commenced_attack
                    and forces_supply >= 20.0
                    and local_home_supply <= max(8.0, 0.35 * forces_supply)
                )
                or large_army_override
            )
        ):
            return None
        need_aa = any(u.is_flying for u in local_home)
        all_flying = bool(local_home) and all(u.is_flying for u in local_home)
        candidates = sorted(
            [u for u in forces if not all_flying or u.can_attack_air],
            key=lambda u: (
                0 if (not need_aa or u.can_attack_air) else 1,
                u.distance_to(threat),
            ),
        )
        def_need = max(6.0, 2.0 * local_home_supply)
        def_tags: set[int] = set()
        def_supply = 0.0
        for u in candidates:
            u_sup = self.calculate_supply_cost(u.type_id)
            if def_supply < def_need and forces_supply - (def_supply + u_sup) >= 14.0:
                def_tags.add(u.tag)
                def_supply += u_sup
        defenders = forces.filter(lambda u: u.tag in def_tags)
        attackers = forces.filter(lambda u: u.tag not in def_tags)
        if defenders:
            def_target = (
                self._ground_engage_pos(threat.position, self.start_location, 6.8)
                or self.start_location
                if threat.is_flying
                else threat.position
            )
            self._micro(defenders, target=def_target)
        return attackers, self.get_total_supply(attackers)

    def _unrevealed_merge_point(
        self,
        primary: Unit,
        unrev_units: list[Unit],
        ref_pos: Point2,
        observers: Units,
        obs_max_dist: float,
        ready_ths: Optional[Units] = None,
    ) -> Point2:
        """Compute safe Observer rendezvous point while cloaked enemies lack detection."""
        near_obs = observers.closest_to(primary) if observers else None
        if near_obs is not None and near_obs.distance_to(ref_pos) <= obs_max_dist:
            return (
                self._ground_engage_pos(near_obs.position, ref_pos, 4.5) or ref_pos
            )
        fallback = primary.position.towards(self.main_base_ramp.top_center, 10.5)
        if self.in_pathing_grid(fallback):
            return fallback
        if ready_ths is None:
            return ref_pos
        safe_ths = [
            th
            for th in ready_ths
            if all(th.distance_to(u) > 14.0 for u in unrev_units)
        ]
        if safe_ths:
            return safe_ths[0].position
        return self.mediator.find_closest_safe_spot(
            from_pos=self.main_base_ramp.top_center,
            grid=self.mediator.get_ground_grid,
        )

    def _try_defend_multibase(
        self,
        local_home: Units,
        ready_ths: Units,
        observers: Units,
        obs_incoming: bool,
        all_forces: Units,
        forces: Units,
    ) -> bool:
        """Split defenders proportionally when >= 2 bases are attacked simultaneously."""
        threat_by_th: dict[int, list[Unit]] = {}
        if len(ready_ths) >= 2 and len(forces) >= 4:
            for u in local_home:
                near_th = ready_ths.closest_to(u)
                if u.distance_to(near_th) < 24.0:
                    threat_by_th.setdefault(near_th.tag, []).append(u)
        if len(threat_by_th) < 2:
            return False

        th_map = {th.tag: th for th in ready_ths}
        sup_by_th = {
            tag: max(1.0, self._effective_threat_supply(us))
            for tag, us in threat_by_th.items()
        }
        total_sup = sum(sup_by_th.values())
        remaining = list(forces)
        ordered_ths = sorted(threat_by_th.keys(), key=lambda t: sup_by_th[t])

        for idx_th, th_tag in enumerate(ordered_ths):
            if not remaining:
                break
            th_obj = th_map[th_tag]
            th_enemies = threat_by_th[th_tag]
            primary = min(th_enemies, key=lambda u: u.distance_to(th_obj))
            need_aa = any(u.is_flying for u in th_enemies)
            if idx_th == len(ordered_ths) - 1:
                assigned = remaining
            else:
                share = max(2, round(len(forces) * sup_by_th[th_tag] / total_sup))
                share = min(share, max(1, len(remaining) - 2))
                remaining.sort(
                    key=lambda u: (
                        0 if (not need_aa or u.can_attack_air) else 1,
                        u.distance_to(th_obj),
                    )
                )
                assigned, remaining = remaining[:share], remaining[share:]

            unrev_th = self._unrevealed_non_mine(th_enemies)
            if (
                unrev_th
                and obs_incoming
                and not any(
                    any(obs.distance_to(u) < 12.0 for obs in observers)
                    for u in unrev_th
                )
            ):
                grp_target = self._unrevealed_merge_point(
                    primary, unrev_th, th_obj.position, observers, 16.0
                )
                grp_hold: Optional[Point2] = grp_target
            else:
                grp_target = (
                    self._ground_engage_pos(primary.position, th_obj.position, 6.8)
                    or th_obj.position.towards(primary.position, 4.0)
                    if primary.is_flying
                    else primary.position
                )
                grp_hold = None
            self._micro(Units(assigned, self), target=grp_target, hold_pos=grp_hold)

        self._micro_observers(all_forces)
        return True

    def _split_aa_base_guards(
        self,
        threat: Unit,
        local_home: Units,
        ready_ths: Units,
        forces: Units,
        forces_supply: float,
    ) -> tuple[Units, float]:
        """Keep 2-3 AA Stalkers anchored at the secondary base vs >= 2 Banshees/Oracles."""
        enemy_dict = self.mediator.get_enemy_army_dict
        multi_air_raiders = (
            len(enemy_dict[UnitID.BANSHEE]) + len(enemy_dict[UnitID.ORACLE]) >= 2
        )
        if not (
            not self._commenced_attack
            and multi_air_raiders
            and len(ready_ths) >= 2
            and len(forces) >= 6
            and bool(local_home)
            and all(u.is_flying for u in local_home)
        ):
            return forces, forces_supply
        active_th = ready_ths.closest_to(threat)
        other_ths = [th for th in ready_ths if th.tag != active_th.tag]
        if not other_ths:
            return forces, forces_supply
        guard_th = min(other_ths, key=lambda th: th.distance_to(self.start_location))
        aa_pool = sorted(
            [u for u in forces if u.can_attack_air],
            key=lambda u: u.distance_to(guard_th),
        )
        guard_cnt = min(3, len(aa_pool) // 3)
        if guard_cnt < 2:
            return forces, forces_supply
        guard_tags = {u.tag for u in aa_pool[:guard_cnt]}
        guards = forces.filter(lambda u: u.tag in guard_tags)
        rem_forces = forces.filter(lambda u: u.tag not in guard_tags)
        self._micro(guards, target=guard_th.position)
        return rem_forces, self.get_total_supply(rem_forces)

    def _compute_single_front_leash(
        self,
        threat: Unit,
        ready_ths: Units,
        forces_supply: float,
    ) -> Optional[Point2]:
        """Return defensive ramp/townhall hold anchor when outnumbered locally."""
        local_enemy = self.enemy_units.filter(
            lambda u: self._is_real_enemy_combat(u)
            and any(u.distance_to(th) < 35.0 for th in self.townhalls)
        )
        local_enemy_supply = self._effective_threat_supply(local_enemy)
        shelling_nexus = any(
            any(u.distance_to(th) < 13.5 for th in self.townhalls)
            for u in local_enemy
        )
        shelling_outer = any(
            any(u.distance_to(s) < 14.5 for s in self.structures)
            for u in local_enemy
        )
        # Do not trickle 1-2 units into a heavy Tank/Lib contain just because an outer
        # Pylon/Battery is being shelled; wait until we have >= 75% of their local supply.
        severe_outnumber = (
            local_enemy_supply >= 10.0
            and forces_supply < 0.75 * local_enemy_supply
        )
        shelling = shelling_nexus or (shelling_outer and not severe_outnumber)
        air_harassing = any(
            u.is_flying
            and (
                any(u.distance_to(th) < 19.0 for th in self.townhalls)
                or any(u.distance_to(s) < 12.0 for s in self.structures.ready)
            )
            for u in local_enemy
        )
        static_near = (
            self._fortified_static_supply(threat.position, 12.0)
            if not shelling
            else 0.0
        )
        ratio_gate = 1.5 if self._emergency else 1.35
        # When severely outnumbered early at home, hold under a ready Shield Battery
        # (or ramp top) instead of feeding 1-2 Stalkers 1-by-1 before Immortal #1 pops.
        if (
            forces_supply < 10.0
            and local_enemy_supply >= 4.0
            and forces_supply < 0.85 * local_enemy_supply
            and not air_harassing
        ):
            near_bats = [
                b
                for b in self.structures(UnitID.SHIELDBATTERY).ready
                if b.energy >= 15
                and any(b.distance_to(th) < 16.0 for th in self.townhalls)
            ]
            if near_bats:
                return min(near_bats, key=lambda b: b.distance_to(threat)).position
        if (
            shelling
            or air_harassing
            or forces_supply >= ratio_gate * max(local_enemy_supply + static_near, 4.0)
        ):
            return None
        if (
            self._emergency
            and len(ready_ths) <= 1
            and threat.distance_to(self.start_location) > 18.0
        ):
            ramp_anchor = self.main_base_ramp.top_center.towards(
                self.start_location, 2.5
            )
            return (
                ramp_anchor
                if self.in_pathing_grid(ramp_anchor)
                else self.main_base_ramp.top_center
            )
        if ready_ths and ready_ths.closest_distance_to(threat) > 11.5:
            anchor = ready_ths.closest_to(threat).position.towards(
                threat.position, 5.0
            )
            if self.in_pathing_grid(anchor):
                return anchor
        return None

    def _defend_home_threat(
        self,
        threat: Unit,
        all_forces: Units,
        forces: Units,
        forces_supply: float,
    ) -> tuple[bool, Units, float]:
        """Coordinate minor-harass split, multi-base split, or single-front defense."""
        local_home = self.enemy_units.filter(
            lambda u: self._is_real_enemy_combat(u)
            and (
                any(u.distance_to(th) < DEFEND_RADIUS + 6.0 for th in self.townhalls)
                or any(u.distance_to(s) < 14.0 for s in self.structures.ready)
            )
            and self._is_engageable_home_raider(u)
        )
        split_res = self._try_split_minor_harass(
            threat,
            local_home,
            self._effective_threat_supply(local_home),
            forces,
            forces_supply,
        )
        if split_res is not None:
            return False, split_res[0], split_res[1]

        ready_ths = self.townhalls.ready
        observers = self.units(UnitID.OBSERVER)
        obs_incoming = (
            bool(observers)
            or bool(self.already_pending(UnitID.OBSERVER))
            or (
                self._need_detection
                and bool(self.structures(UnitID.ROBOTICSFACILITY))
            )
        )
        if self._try_defend_multibase(
            local_home, ready_ths, observers, obs_incoming, all_forces, forces
        ):
            return True, forces, forces_supply

        forces, forces_supply = self._split_aa_base_guards(
            threat, local_home, ready_ths, forces, forces_supply
        )
        ref_th = (
            ready_ths.closest_to(threat).position
            if ready_ths
            else self.start_location
        )
        target: Point2 = (
            self._ground_engage_pos(threat.position, ref_th, 6.8)
            or ref_th.towards(threat.position, 4.0)
            if threat.is_flying
            else threat.position
        )
        hold_pos: Optional[Point2] = None
        unrev_home = self._unrevealed_non_mine(local_home)
        if (
            unrev_home
            and obs_incoming
            and not any(
                any(obs.distance_to(u) < 12.0 for obs in observers)
                for u in unrev_home
            )
        ):
            target = hold_pos = self._unrevealed_merge_point(
                threat, unrev_home, ref_th, observers, 18.0, ready_ths
            )
        elif (
            bool(forces)
            and threat.distance_to(self.start_location) > 16.0
            and sum(
                1
                for u in forces
                if u.has_buff(BuffId.RAVENSHREDDERMISSILEARMORREDUCTION)
            )
            >= max(4, int(0.35 * len(forces)))
        ):
            target = hold_pos = self.main_base_ramp.top_center
        elif leash := self._compute_single_front_leash(
            threat, ready_ths, forces_supply
        ):
            target = hold_pos = leash

        self._micro(forces, target=target, hold_pos=hold_pos)
        self._micro_observers(all_forces)
        return True, forces, forces_supply
