"""Combat micro, home-defense splitting, Observer positioning, and Probe safety."""

from typing import Optional

import numpy as np
from ares.behaviors.combat import CombatManeuver
from ares.behaviors.combat.individual import (
    AMove,
    KeepUnitSafe,
    PathUnitToTarget,
    ShootTargetInRange,
    StutterUnitBack,
    StutterUnitForward,
    UseAbility,
)
from ares.consts import ALL_STRUCTURES, WORKER_TYPES, UnitRole, UnitTreeQueryType
from cython_extensions import (
    cy_closest_to,
    cy_in_attack_range,
    cy_pick_enemy_target,
)
from sc2.ids.ability_id import AbilityId
from sc2.ids.buff_id import BuffId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.ids.upgrade_id import UpgradeId
from sc2.position import Point2
from sc2.unit import Unit
from sc2.units import Units

from bot.consts import (
    CAPITAL_AIR_TYPES,
    CLOAK_BURROW_UNITS,
    COMMON_UNIT_IGNORE_TYPES,
    DEFEND_RADIUS,
    SIEGE_BLINK_TARGETS,
)


class MicroMixin:
    """Worker safety, Observer control, defensive splitting, and unit micro."""

    def _counter_proxy_structures(self) -> None:
        """Pull nearby Probes onto unfinished lethal proxy structures ONLY when
        not covered by ready static defense and no enemy squad is in our main."""
        if (
            self.time > 300.0
            or self.workers.amount <= 14
            or self.units(UnitID.STALKER).amount >= 2
        ):
            return
        enemy_combat_home = [
            u
            for u in self.enemy_units
            if not u.is_memory
            and u.type_id not in WORKER_TYPES
            and u.type_id not in COMMON_UNIT_IGNORE_TYPES
            and u.distance_to(self.start_location) < 24.0
        ]
        if len(enemy_combat_home) >= 2:
            return
        ready_static = [
            s
            for s in self.enemy_structures
            if s.build_progress >= 1.0
            and s.type_id
            in (
                UnitID.PHOTONCANNON,
                UnitID.BUNKER,
                UnitID.SPINECRAWLER,
                UnitID.PLANETARYFORTRESS,
            )
        ]
        lethal_proxies = {
            UnitID.PHOTONCANNON,
            UnitID.PYLON,
            UnitID.BUNKER,
            UnitID.SPINECRAWLER,
            UnitID.HATCHERY,
            UnitID.GATEWAY,
            UnitID.BARRACKS,
        }
        proxies = [
            s
            for s in self.enemy_structures
            if s.type_id in lethal_proxies
            and any(s.distance_to(th) < 28.0 for th in self.townhalls)
            and (
                s.build_progress < 0.95
                or s.type_id
                not in (
                    UnitID.PHOTONCANNON,
                    UnitID.BUNKER,
                    UnitID.SPINECRAWLER,
                )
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
        pullers = self.workers.sorted_by_distance_to(target)[:max_pull]
        for probe in pullers:
            if probe.shield_percentage < 0.25 and probe.health_percentage < 0.6:
                continue
            if not probe.orders or probe.orders[0].ability.id not in (
                AbilityId.ATTACK,
                AbilityId.ATTACK_ATTACK,
            ):
                probe.attack(target)

    def _evacuate_harassed_probes(self) -> None:
        """Evacuate endangered mineral-line Probes away from burst raiders
        (Banshees, Oracles, DTs, Widow Mines, Hellions, Banelings) and return
        them to GATHERING once safe."""
        if not self.townhalls.ready or not self.workers:
            return
        raiders = self.enemy_units.filter(
            lambda u: not u.is_memory
            and not u.is_hallucination
            and u.type_id not in WORKER_TYPES
            and u.type_id not in COMMON_UNIT_IGNORE_TYPES
            and (
                u.can_attack_ground
                or u.type_id
                in (
                    UnitID.ORACLE,
                    UnitID.WIDOWMINE,
                    UnitID.WIDOWMINEBURROWED,
                    UnitID.BANSHEE,
                    UnitID.LURKERMPBURROWED,
                    UnitID.MEDIVAC,
                )
            )
            and any(u.distance_to(th) < 16.0 for th in self.townhalls.ready)
        )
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
                self.mediator.assign_role(
                    tag=probe.tag, role=UnitRole.GATHERING
                )
            else:
                nearest_r = raiders.closest_to(probe)
                is_mine = nearest_r.type_id in (
                    UnitID.WIDOWMINE,
                    UnitID.WIDOWMINEBURROWED,
                )
                if safe_ths and not is_mine:
                    dest = min(
                        safe_ths, key=lambda th: th.distance_to(probe)
                    ).position
                else:
                    dest = probe.position.towards(nearest_r.position, -9.0)
                probe.move(dest)

        if not raiders:
            return
        gathering = self.mediator.get_units_from_role(
            role=UnitRole.GATHERING, unit_type=self.worker_type
        )
        if not gathering:
            return
        evacuated_tags: set[int] = set()
        for raider in raiders:
            is_mine = raider.type_id in (
                UnitID.WIDOWMINE,
                UnitID.WIDOWMINEBURROWED,
            )
            high_burst = raider.is_cloaked or raider.type_id in (
                UnitID.BANSHEE,
                UnitID.ORACLE,
                UnitID.DARKTEMPLAR,
                UnitID.WIDOWMINE,
                UnitID.WIDOWMINEBURROWED,
                UnitID.LURKERMPBURROWED,
                UnitID.BANELING,
                UnitID.HELLION,
                UnitID.HELLIONTANK,
                UnitID.THOR,
                UnitID.THORAP,
                UnitID.MEDIVAC,
            )
            danger_radius = (
                8.0
                if is_mine
                else (
                    6.5
                    if raider.type_id == UnitID.MEDIVAC
                    else (7.5 if high_burst else 6.0)
                )
            )
            for probe in gathering.closer_than(danger_radius, raider):
                if probe.tag in evacuated_tags:
                    continue
                if not high_burst and probe.shield_percentage >= 0.75:
                    continue
                evacuated_tags.add(probe.tag)
                self.mediator.remove_worker_from_mineral(worker_tag=probe.tag)
                self.mediator.assign_role(
                    tag=probe.tag, role=UnitRole.CONTROL_GROUP_NINE
                )
                if safe_ths and not is_mine:
                    dest = min(
                        safe_ths, key=lambda th: th.distance_to(probe)
                    ).position
                else:
                    dest = probe.position.towards(raider.position, -9.0)
                probe.move(dest)

    def _micro_observers(self, forces: Units) -> None:
        """Keep Observers covering cloaked/burrowed threats, checking enemy
        natural while on a 1-base read, or safely escorting behind the army."""
        observers = self.units(UnitID.OBSERVER)
        if not observers:
            return
        hidden = self.enemy_units.filter(
            lambda u: not u.is_memory
            and (
                u.is_cloaked
                or u.is_burrowed
                or u.type_id in CLOAK_BURROW_UNITS
            )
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
            and self.time >= 270.0
            and self.time - self._last_obs_nat_check >= 75.0
        ):
            self._obs_nat_check_active = True
            self._last_obs_nat_check = self.time

        if forces and self._commenced_attack:
            supported = [
                f
                for f in forces
                if sum(1 for a in forces if a.distance_to(f) < 9.0) >= 3
            ]
            pool = Units(supported, self) if supported else forces
            army_center: Point2 = cy_closest_to(
                self.attack_target, pool
            ).position
        elif forces:
            robo_f = forces.of_type(
                {UnitID.IMMORTAL, UnitID.COLOSSUS, UnitID.ARCHON}
            )
            exposed_robo = (
                max(robo_f, key=lambda r: r.distance_to(self.start_location))
                if robo_f
                else None
            )
            if (
                exposed_robo is not None
                and exposed_robo.distance_to(self.start_location) > 22.0
                and any(u.distance_to(exposed_robo) < 18.0 for u in hidden)
            ):
                army_center = exposed_robo.position
            else:
                army_center = forces.center
        else:
            army_center = self.main_base_ramp.top_center

        aa_threats = self.enemy_units.filter(
            lambda u: not u.is_memory
            and not u.is_hallucination
            and (
                u.can_attack_air
                or u.type_id
                in (
                    UnitID.WIDOWMINE,
                    UnitID.WIDOWMINEBURROWED,
                    UnitID.AUTOTURRET,
                )
            )
        )
        mobile_detectors = self.enemy_units.filter(
            lambda u: not u.is_memory
            and u.type_id
            in (
                UnitID.RAVEN,
                UnitID.OBSERVER,
                UnitID.OBSERVERSIEGEMODE,
                UnitID.OVERSEER,
                UnitID.OVERSEERSIEGEMODE,
            )
        )
        aa_structures = self.enemy_structures.filter(
            lambda s: s.can_attack_air and s.is_ready
        )
        widow_mines = self.enemy_units.filter(
            lambda u: not u.is_memory
            and u.type_id in (UnitID.WIDOWMINE, UnitID.WIDOWMINEBURROWED)
        )

        ready_ths_exposed = sorted(
            self.townhalls.ready,
            key=lambda th: th.distance_to(self.start_location),
            reverse=True,
        )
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
                th_hidden = [
                    u for u in hidden if u.distance_to(th) < 22.0
                ]
                if th_hidden:
                    near_h = min(th_hidden, key=lambda u: u.distance_to(th))
                    base_obs_dest[best_o.tag] = th.position.towards(
                        near_h.position,
                        min(th.distance_to(near_h), 7.5),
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
                    uncovered,
                    key=lambda u: u.distance_to(home_assign[obs1.tag]),
                )
                obs2 = min(obs_pool, key=lambda o: o.distance_to(t2))
                home_assign[obs2.tag] = t2

        army_hidden = hidden.filter(
            lambda u: u.distance_to(army_center) < 25.0
            and (not u.is_flying or self._is_engageable_home_raider(u))
        )
        air_grid: np.ndarray = self.mediator.get_air_grid

        def _hover_dest(obs: Unit, t: Unit, home_mode: bool) -> Point2:
            near_turret = any(t.distance_to(s) < 11.0 for s in aa_structures)
            near_detector = any(
                t.distance_to(d) < 13.0 for d in mobile_detectors
            )
            near_aa = any(t.distance_to(u) < 12.0 for u in aa_threats)
            hover = (
                9.0
                if (obs.is_revealed or near_turret or near_detector)
                else (8.0 if near_aa else 2.5)
            )
            anchor = (
                self.townhalls.closest_to(t).position
                if (home_mode and self.townhalls)
                else self.start_location
            )
            raw = t.position.towards(anchor, hover)
            if home_mode and t.is_flying and not self.in_pathing_grid(raw):
                return (
                    self._ground_engage_pos(t.position, anchor, 6.5)
                    or t.position.towards(anchor, 5.5)
                )
            return raw

        for idx, obs in enumerate(observers):
            if obs.has_buff(BuffId.LOCKON):
                cyclones = aa_threats.of_type(UnitID.CYCLONE)
                away = (
                    obs.position.towards(
                        cyclones.closest_to(obs).position, -10.0
                    )
                    if cyclones
                    else self.start_location
                )
                obs.move(away)
                continue
            mine_danger = any(obs.distance_to(m) < 6.2 for m in widow_mines)
            turret_danger = any(
                obs.distance_to(s) < max(s.air_range, 7.0) + 1.5
                for s in aa_structures
            )
            near_mob_det = any(
                obs.distance_to(d) < 12.5 for d in mobile_detectors
            )
            revealed_aa_danger = (obs.is_revealed or near_mob_det) and any(
                obs.distance_to(u)
                < max(
                    u.air_range,
                    7.0 if u.type_id == UnitID.CYCLONE else 5.0,
                )
                + 1.5
                for u in aa_threats
            )
            if (
                mine_danger
                or turret_danger
                or revealed_aa_danger
                or obs.shield_percentage < 0.35
            ):
                safe = self.mediator.find_closest_safe_spot(
                    from_pos=obs.position, grid=air_grid
                )
                obs.move(safe)
                continue
            if obs.tag in base_obs_dest:
                dest = base_obs_dest[obs.tag]
            elif obs.tag in home_assign:
                dest = _hover_dest(obs, home_assign[obs.tag], home_mode=True)
            elif army_hidden and (
                not home_assign or len(observers) == 1 or self._commenced_attack
            ):
                t = army_hidden.closest_to(army_center)
                dest = _hover_dest(obs, t, home_mode=not self._commenced_attack)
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
            ):
                dest = ready_ths_exposed[
                    idx % len(ready_ths_exposed)
                ].position
            elif (
                (idx == 0 or (home_assign and obs.tag not in home_assign))
                and forces
            ):
                near_army_aa = any(
                    army_center.distance_to(u) < 14.0 for u in aa_threats
                )
                trail = (
                    9.5
                    if (near_army_aa and not self._need_detection)
                    else (7.5 if near_army_aa else 4.0)
                )
                dest = army_center.towards(self.start_location, trail)
            elif ready_ths_exposed:
                dest = ready_ths_exposed[0].position
            else:
                dest = army_center
            if obs.distance_to(dest) > 2.0:
                obs.move(dest)

    def _defend_home_threat(
        self,
        threat: Unit,
        all_forces: Units,
        forces: Units,
        forces_supply: float,
    ) -> tuple[bool, Units, float]:
        """Handle minor-harass split defense, multi-base harass defense, or
        full single-front home defense.

        Returns `(handled_completely, remaining_forces, remaining_supply)`.
        """
        local_home = self.enemy_units.filter(
            lambda u: u.type_id not in COMMON_UNIT_IGNORE_TYPES
            and u.type_id not in WORKER_TYPES
            and not u.is_memory
            and not u.is_hallucination
            and (
                any(
                    u.distance_to(th) < DEFEND_RADIUS + 6.0
                    for th in self.townhalls
                )
                or any(
                    u.distance_to(s) < 14.0 for s in self.structures.ready
                )
            )
            and self._is_engageable_home_raider(u)
        )
        local_home_supply = self.get_total_supply(local_home)
        if (
            self._commenced_attack
            and not self._emergency
            and forces_supply >= 36.0
            and local_home_supply <= max(8.0, 0.22 * forces_supply)
        ):
            need_aa = any(u.is_flying for u in local_home)
            all_flying_home = bool(local_home) and all(
                u.is_flying for u in local_home
            )
            candidates = sorted(
                [
                    u
                    for u in forces
                    if not all_flying_home or u.can_attack_air
                ],
                key=lambda u: (
                    0 if (not need_aa or u.can_attack_air) else 1,
                    u.distance_to(threat),
                ),
            )
            def_need = max(8.0, 2.0 * local_home_supply)
            def_tags: set[int] = set()
            def_supply = 0.0
            for u in candidates:
                u_sup = self.calculate_supply_cost(u.type_id)
                if (
                    def_supply < def_need
                    and forces_supply - (def_supply + u_sup) >= 22.0
                ):
                    def_tags.add(u.tag)
                    def_supply += u_sup
            defenders = forces.filter(lambda u: u.tag in def_tags)
            attackers = forces.filter(lambda u: u.tag not in def_tags)
            if defenders:
                def_target = (
                    self._ground_engage_pos(
                        threat.position, self.start_location, 6.8
                    )
                    or self.start_location
                    if threat.is_flying
                    else threat.position
                )
                self._micro(defenders, target=def_target)
            return False, attackers, self.get_total_supply(attackers)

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
        threat_by_th: dict[int, list[Unit]] = {}
        if len(ready_ths) >= 2 and len(forces) >= 4:
            for u in local_home:
                near_th = ready_ths.closest_to(u)
                if u.distance_to(near_th) < 24.0:
                    threat_by_th.setdefault(near_th.tag, []).append(u)
        if len(threat_by_th) >= 2:
            th_map = {th.tag: th for th in ready_ths}
            sup_by_th = {
                tag: max(
                    1.0,
                    sum(
                        self.calculate_supply_cost(u.type_id) for u in us
                    ),
                )
                for tag, us in threat_by_th.items()
            }
            total_th_sup = sum(sup_by_th.values())
            remaining = list(forces)
            ordered_ths = sorted(
                threat_by_th.keys(), key=lambda t: sup_by_th[t]
            )
            for idx_th, th_tag in enumerate(ordered_ths):
                if not remaining:
                    break
                th_obj = th_map[th_tag]
                th_enemies = threat_by_th[th_tag]
                primary = min(
                    th_enemies, key=lambda u: u.distance_to(th_obj)
                )
                need_aa_th = any(u.is_flying for u in th_enemies)
                if idx_th == len(ordered_ths) - 1:
                    assigned = remaining
                else:
                    share = max(
                        2,
                        round(
                            len(forces) * sup_by_th[th_tag] / total_th_sup
                        ),
                    )
                    share = min(share, max(1, len(remaining) - 2))
                    remaining.sort(
                        key=lambda u: (
                            0
                            if (not need_aa_th or u.can_attack_air)
                            else 1,
                            u.distance_to(th_obj),
                        )
                    )
                    assigned = remaining[:share]
                    remaining = remaining[share:]
                unrev_th = [
                    u
                    for u in th_enemies
                    if (u.is_cloaked or u.is_burrowed)
                    and not u.is_revealed
                    and u.type_id
                    not in (UnitID.WIDOWMINE, UnitID.WIDOWMINEBURROWED)
                ]
                if (
                    unrev_th
                    and obs_incoming
                    and not any(
                        any(obs.distance_to(u) < 12.0 for obs in observers)
                        for u in unrev_th
                    )
                ):
                    near_obs = (
                        observers.closest_to(primary) if observers else None
                    )
                    if (
                        near_obs is not None
                        and near_obs.distance_to(th_obj) <= 16.0
                    ):
                        grp_target = (
                            self._ground_engage_pos(
                                near_obs.position, th_obj.position, 4.5
                            )
                            or th_obj.position
                        )
                    else:
                        fallback = primary.position.towards(
                            self.main_base_ramp.top_center, 10.5
                        )
                        grp_target = (
                            fallback
                            if self.in_pathing_grid(fallback)
                            else th_obj.position
                        )
                    grp_hold: Optional[Point2] = grp_target
                else:
                    grp_target = (
                        self._ground_engage_pos(
                            primary.position, th_obj.position, 6.8
                        )
                        or th_obj.position.towards(primary.position, 4.0)
                        if primary.is_flying
                        else primary.position
                    )
                    grp_hold = None
                self._micro(
                    Units(assigned, self),
                    target=grp_target,
                    hold_pos=grp_hold,
                )
            self._micro_observers(all_forces)
            return True, forces, forces_supply

        enemy_dict = self.mediator.get_enemy_army_dict
        multi_air_raiders = (
            len(enemy_dict[UnitID.BANSHEE]) + len(enemy_dict[UnitID.ORACLE])
            >= 2
        )
        if (
            not self._commenced_attack
            and multi_air_raiders
            and len(ready_ths) >= 2
            and len(forces) >= 6
            and bool(local_home)
            and all(u.is_flying for u in local_home)
        ):
            active_th = ready_ths.closest_to(threat)
            other_ths = [th for th in ready_ths if th.tag != active_th.tag]
            if other_ths:
                guard_th = min(
                    other_ths, key=lambda th: th.distance_to(self.start_location)
                )
                aa_pool = sorted(
                    [u for u in forces if u.can_attack_air],
                    key=lambda u: u.distance_to(guard_th),
                )
                guard_cnt = min(3, len(aa_pool) // 3)
                if guard_cnt >= 2:
                    guard_tags = {u.tag for u in aa_pool[:guard_cnt]}
                    guards = forces.filter(lambda u: u.tag in guard_tags)
                    forces = forces.filter(lambda u: u.tag not in guard_tags)
                    forces_supply = self.get_total_supply(forces)
                    self._micro(guards, target=guard_th.position)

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
        unrev_home = [
            u
            for u in local_home
            if (u.is_cloaked or u.is_burrowed)
            and not u.is_revealed
            and u.type_id
            not in (UnitID.WIDOWMINE, UnitID.WIDOWMINEBURROWED)
        ]
        if (
            unrev_home
            and obs_incoming
            and not any(
                any(obs.distance_to(u) < 12.0 for obs in observers)
                for u in unrev_home
            )
        ):
            near_obs = observers.closest_to(threat) if observers else None
            if (
                near_obs is not None
                and near_obs.distance_to(ref_th) <= 18.0
            ):
                merge_pt = (
                    self._ground_engage_pos(near_obs.position, ref_th, 4.5)
                    or ref_th
                )
            else:
                safe_ths = [
                    th
                    for th in ready_ths
                    if all(th.distance_to(u) > 14.0 for u in unrev_home)
                ]
                fallback = threat.position.towards(
                    self.main_base_ramp.top_center, 10.5
                )
                if self.in_pathing_grid(fallback):
                    merge_pt = fallback
                elif safe_ths:
                    merge_pt = safe_ths[0].position
                else:
                    merge_pt = self.mediator.find_closest_safe_spot(
                        from_pos=self.main_base_ramp.top_center,
                        grid=self.mediator.get_ground_grid,
                    )
            target = merge_pt
            hold_pos = merge_pt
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
            target = self.main_base_ramp.top_center
            hold_pos = self.main_base_ramp.top_center
        else:
            local_enemy = self.enemy_units.filter(
                lambda u: u.type_id not in COMMON_UNIT_IGNORE_TYPES
                and u.type_id not in WORKER_TYPES
                and not u.is_memory
                and not u.is_hallucination
                and any(u.distance_to(th) < 35.0 for th in self.townhalls)
            )
            local_enemy_supply = self.get_total_supply(local_enemy)
            shelling_structures = any(
                any(u.distance_to(s) < 14.5 for s in self.structures)
                for u in local_enemy
            )
            air_harassing_base = any(
                u.is_flying
                and (
                    any(u.distance_to(th) < 19.0 for th in self.townhalls)
                    or any(
                        u.distance_to(s) < 12.0
                        for s in self.structures.ready
                    )
                )
                for u in local_enemy
            )
            static_near_threat = (
                self._fortified_static_supply(threat.position, 12.0)
                if not shelling_structures
                else 0.0
            )
            ratio_gate = 1.5 if self._emergency else 1.35
            if (
                not shelling_structures
                and not air_harassing_base
                and forces_supply
                < ratio_gate
                * max(local_enemy_supply + static_near_threat, 4.0)
            ):
                if (
                    self._emergency
                    and len(ready_ths) <= 1
                    and threat.distance_to(self.start_location) > 18.0
                ):
                    ramp_anchor = self.main_base_ramp.top_center.towards(
                        self.start_location, 2.5
                    )
                    if not self.in_pathing_grid(ramp_anchor):
                        ramp_anchor = self.main_base_ramp.top_center
                    target = ramp_anchor
                    hold_pos = ramp_anchor
                elif (
                    ready_ths
                    and ready_ths.closest_distance_to(threat) > 11.5
                ):
                    closest_th = ready_ths.closest_to(threat)
                    anchor = closest_th.position.towards(
                        threat.position, 5.0
                    )
                    if self.in_pathing_grid(anchor):
                        target = anchor
                        hold_pos = anchor
        self._micro(forces, target=target, hold_pos=hold_pos)
        self._micro_observers(all_forces)
        return True, forces, forces_supply

    def _stage_or_retreat_forces(
        self, forces: Units, enemy_army: Units
    ) -> None:
        """Stage army at front expansion (or inside high-ground Main on 1 base)
        while firing back at any pursuing enemy in weapon range."""
        ready_th = self.townhalls.ready
        if len(ready_th) >= 2 and not self._emergency:
            front_th = min(
                ready_th,
                key=lambda th: th.distance_to(self.game_info.map_center),
            )
            rally: Point2 = front_th.position.towards(
                self.game_info.map_center, 6.0
            )
        else:
            ramp_back = (
                4.5
                if self._fortified_static_supply(
                    self.main_base_ramp.bottom_center, 22.0
                )
                >= 3.0
                else 2.5
            )
            cand_rally = self.main_base_ramp.top_center.towards(
                self.start_location, ramp_back
            )
            rally = (
                cand_rally
                if self.in_pathing_grid(cand_rally)
                else self.start_location.towards(
                    self.main_base_ramp.top_center, 6.0
                )
            )
        grid: np.ndarray = self.mediator.get_ground_grid
        air_grid: np.ndarray = self.mediator.get_air_grid
        attackable_enemy: Units = enemy_army.filter(
            lambda u: not (u.is_cloaked or u.is_burrowed) or u.is_revealed
        )
        robo_forces = forces.of_type(
            {UnitID.IMMORTAL, UnitID.COLOSSUS, UnitID.ARCHON}
        )
        rear_robo: Optional[Unit] = (
            max(robo_forces, key=lambda r: r.distance_to(rally))
            if robo_forces
            else None
        )
        if rear_robo is not None and rear_robo.distance_to(rally) <= 14.0:
            rear_robo = None
        for unit in forces:
            maneuver: CombatManeuver = CombatManeuver()
            has_action = False
            if attackable_enemy and (
                in_range := cy_in_attack_range(unit, attackable_enemy)
            ):
                caps_r = [
                    u for u in in_range if u.type_id in CAPITAL_AIR_TYPES
                ]
                retreat_targets = (
                    [min(caps_r, key=lambda u: u.health + u.shield)]
                    if caps_r
                    else in_range
                )
                if (
                    unit.type_id == UnitID.VOIDRAY
                    and any(u.is_armored for u in retreat_targets)
                    and not unit.has_buff(BuffId.VOIDRAYSWARMDAMAGEBOOST)
                    and self.time - self._aligned_at.get(unit.tag, -100.0)
                    > 43.0
                ):
                    unit(AbilityId.EFFECT_VOIDRAYPRISMATICALIGNMENT)
                    self._aligned_at[unit.tag] = self.time
                maneuver.add(
                    ShootTargetInRange(unit=unit, targets=retreat_targets)
                )
                has_action = True
            dest_rally = rally
            if (
                rear_robo is not None
                and unit.type_id in (UnitID.STALKER, UnitID.ZEALOT)
                and unit.distance_to(rally) + 6.0
                < rear_robo.distance_to(rally)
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

    def _micro(
        self,
        forces: Units,
        target: Point2,
        hold_pos: Optional[Point2] = None,
    ) -> None:
        defending_home: bool = bool(self._home_threat()) and any(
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
        hold_height: float = (
            self.get_terrain_height(hold_pos) if hold_pos is not None else 0.0
        )
        robo_units: Units = forces.of_type(
            {UnitID.COLOSSUS, UnitID.IMMORTAL, UnitID.ARCHON}
        )
        front_robo: Optional[Unit] = (
            cy_closest_to(target, robo_units)
            if (hold_pos is None and robo_units)
            else None
        )
        observers: Units = self.units(UnitID.OBSERVER)
        escort_obs: Optional[Unit] = (
            cy_closest_to(target, observers)
            if (
                hold_pos is None
                and self._need_detection
                and self._commenced_attack
                and observers
            )
            else None
        )
        outside_ready_static: list[Unit] = (
            [
                s
                for s in self.enemy_structures
                if s.build_progress >= 0.9
                and s.type_id
                in (
                    UnitID.PHOTONCANNON,
                    UnitID.BUNKER,
                    UnitID.PLANETARYFORTRESS,
                    UnitID.SPINECRAWLER,
                )
                and all(s.distance_to(th) > 15.0 for th in self.townhalls)
                and all(
                    s.distance_to(own_s) > 8.2
                    for own_s in self.structures.ready
                )
            ]
            if not self._commenced_attack
            else []
        )

        for unit in forces:
            maneuver: CombatManeuver = CombatManeuver()

            all_close: Units = near_enemy[unit.tag].filter(
                lambda u: not u.is_memory
                and not u.is_hallucination
                and u.type_id not in COMMON_UNIT_IGNORE_TYPES
            )
            only_enemy_units: Units = all_close.filter(
                lambda u: u.type_id not in ALL_STRUCTURES
                or u.type_id == UnitID.AUTOTURRET
            )
            attackable_units: Units = only_enemy_units.filter(
                lambda u: not (u.is_cloaked or u.is_burrowed) or u.is_revealed
            )
            unrevealed_threats: Units = only_enemy_units.filter(
                lambda u: (u.is_cloaked or u.is_burrowed) and not u.is_revealed
            )
            threatening_static: list[Unit] = (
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

            if all_close:
                if unit.is_armored and attackable_units:
                    aligned_vrs = attackable_units.filter(
                        lambda u: u.type_id == UnitID.VOIDRAY
                        and u.has_buff(BuffId.VOIDRAYSWARMDAMAGEBOOST)
                        and u.distance_to(unit) < 8.5
                    )
                    if (
                        aligned_vrs
                        and forces(UnitID.STALKER).amount < 3 * len(aligned_vrs)
                        and not any(
                            any(v.distance_to(th) < 22.0 for th in self.townhalls)
                            or any(
                                v.distance_to(s) < 9.5
                                for s in self.structures.ready
                            )
                            for v in aligned_vrs
                        )
                        and not any(
                            unit.distance_to(b) < 7.0 and b.energy >= 20
                            for b in self.structures(UnitID.SHIELDBATTERY).ready
                        )
                    ):
                        safe: Point2 = self.mediator.find_closest_safe_spot(
                            from_pos=unit.position, grid=grid
                        )
                        if (
                            unit.type_id == UnitID.STALKER
                            and UpgradeId.BLINKTECH in self.state.upgrades
                            and self.time - self._blinked_at.get(unit.tag, -100.0)
                            > 11.0
                            and aligned_vrs.closest_distance_to(unit) < 6.5
                        ):
                            maneuver.add(
                                UseAbility(
                                    AbilityId.EFFECT_BLINK_STALKER,
                                    unit,
                                    unit.position.towards(safe, 8.0),
                                )
                            )
                            self._blinked_at[unit.tag] = self.time
                        else:
                            maneuver.add(KeepUnitSafe(unit=unit, grid=grid))
                        self.register_behavior(maneuver)
                        continue

                in_range_unit = False
                if in_attack_range := cy_in_attack_range(unit, attackable_units):
                    in_range_unit = True
                    combat_in_range = [
                        u
                        for u in in_attack_range
                        if u.type_id not in WORKER_TYPES
                    ]
                    if combat_in_range:
                        in_attack_range = combat_in_range
                    caps_in_range = [
                        u
                        for u in in_attack_range
                        if u.type_id in CAPITAL_AIR_TYPES
                    ]
                    siege_in_range = (
                        [
                            u
                            for u in in_attack_range
                            if u.type_id
                            in (
                                UnitID.COLOSSUS,
                                UnitID.LURKERMPBURROWED,
                                UnitID.SIEGETANKSIEGED,
                                UnitID.LIBERATORAG,
                                UnitID.WIDOWMINEBURROWED,
                            )
                        ]
                        if (
                            not caps_in_range
                            and unit.type_id
                            in (
                                UnitID.IMMORTAL,
                                UnitID.STALKER,
                                UnitID.VOIDRAY,
                                UnitID.TEMPEST,
                            )
                        )
                        else []
                    )
                    key_air_support = (
                        [
                            u
                            for u in in_attack_range
                            if u.type_id
                            in (
                                UnitID.VOIDRAY,
                                UnitID.RAVEN,
                                UnitID.VIPER,
                                UnitID.BANSHEE,
                                UnitID.ORACLE,
                                UnitID.WARPPRISM,
                                UnitID.WARPPRISMPHASING,
                                UnitID.MEDIVAC,
                            )
                        ]
                        if (
                            not caps_in_range
                            and not siege_in_range
                            and unit.type_id
                            in (UnitID.STALKER, UnitID.VOIDRAY, UnitID.TEMPEST)
                        )
                        else []
                    )
                    archon_bio = (
                        [u for u in in_attack_range if u.is_biological]
                        if (
                            not caps_in_range
                            and unit.type_id == UnitID.ARCHON
                        )
                        else []
                    )
                    imm_armored = (
                        [u for u in in_attack_range if u.is_armored]
                        if (
                            not caps_in_range
                            and not siege_in_range
                            and unit.type_id == UnitID.IMMORTAL
                        )
                        else []
                    )
                    if caps_in_range:
                        shoot_targets = [
                            min(caps_in_range, key=lambda u: u.health + u.shield)
                        ]
                    elif siege_in_range:
                        shoot_targets = [
                            min(
                                siege_in_range,
                                key=lambda u: u.health + u.shield,
                            )
                        ]
                    elif key_air_support:
                        shoot_targets = [
                            min(
                                key_air_support,
                                key=lambda u: (
                                    0
                                    if u.type_id
                                    in (
                                        UnitID.VOIDRAY,
                                        UnitID.RAVEN,
                                        UnitID.VIPER,
                                        UnitID.BANSHEE,
                                        UnitID.ORACLE,
                                    )
                                    else 1,
                                    u.health + u.shield,
                                ),
                            )
                        ]
                    elif archon_bio:
                        shoot_targets = archon_bio
                    elif imm_armored:
                        shoot_targets = imm_armored
                    else:
                        shoot_targets = in_attack_range
                    if (
                        unit.type_id == UnitID.VOIDRAY
                        and any(u.is_armored for u in shoot_targets)
                        and not unit.has_buff(BuffId.VOIDRAYSWARMDAMAGEBOOST)
                        and self.time - self._aligned_at.get(unit.tag, -100.0)
                        > 43.0
                    ):
                        unit(AbilityId.EFFECT_VOIDRAYPRISMATICALIGNMENT)
                        self._aligned_at[unit.tag] = self.time
                    maneuver.add(
                        ShootTargetInRange(unit=unit, targets=shoot_targets)
                    )
                elif in_attack_range := cy_in_attack_range(unit, all_close):
                    maneuver.add(
                        ShootTargetInRange(unit=unit, targets=in_attack_range)
                    )

                wep_range = max(unit.ground_range, unit.air_range)
                reachable_units: Units = attackable_units.filter(
                    lambda u: (
                        unit.can_attack_air
                        if u.is_flying
                        else unit.can_attack_ground
                    )
                    and (
                        u.distance_to(unit)
                        <= wep_range + unit.radius + u.radius + 0.5
                        or (
                            (
                                not defending_home
                                or u.distance_to(target) <= 16.0
                                or any(
                                    u.distance_to(th) <= 22.0
                                    for th in self.townhalls
                                )
                            )
                            and not (
                                u.type_id in (UnitID.HELLION, UnitID.REAPER)
                                and u.distance_to(target) > 24.0
                                and all(
                                    u.distance_to(th) > 24.0
                                    for th in self.townhalls
                                )
                            )
                            and (
                                not threatening_static
                                or all(
                                    u.position.towards(
                                        unit.position,
                                        min(
                                            u.distance_to(unit),
                                            wep_range
                                            + unit.radius
                                            + u.radius
                                            - 0.2,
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
                            max(
                                unit.air_range + unit.radius + u.radius - 0.35,
                                1.5,
                            ),
                        )
                        is not None
                    )
                )
                combat_reachable = reachable_units.filter(
                    lambda u: u.type_id not in WORKER_TYPES
                )
                if combat_reachable:
                    reachable_units = combat_reachable
                ready_enemy_cannons = (
                    [
                        s
                        for s in all_close
                        if s.build_progress >= 1.0
                        and s.type_id
                        in (
                            UnitID.PHOTONCANNON,
                            UnitID.BUNKER,
                            UnitID.PLANETARYFORTRESS,
                        )
                    ]
                    if (
                        unit.type_id == UnitID.ZEALOT
                        and UpgradeId.CHARGE not in self.state.upgrades
                        and len(forces) < 8
                    )
                    else []
                )
                structures_close: Units = all_close.filter(
                    lambda u: u.type_id in ALL_STRUCTURES
                    and u.type_id != UnitID.AUTOTURRET
                    and (
                        not defending_home
                        or u.distance_to(target) <= 18.0
                        or any(
                            u.distance_to(th) <= 24.0 for th in self.townhalls
                        )
                    )
                    and (
                        unit.can_attack_air
                        if u.is_flying
                        else unit.can_attack_ground
                    )
                    and all(
                        u.distance_to(rc) > 7.5 for rc in ready_enemy_cannons
                    )
                    and (
                        not threatening_static
                        or u.distance_to(unit)
                        <= wep_range + unit.radius + u.radius + 0.3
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
                if reachable_units:
                    caps_reachable = (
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
                                    in (
                                        UnitID.SIEGETANKSIEGED,
                                        UnitID.LURKERMPBURROWED,
                                    )
                                    and e.distance_to(u) < 12.5
                                )
                                < 2
                            )
                        ]
                        if unit.type_id
                        in (UnitID.STALKER, UnitID.VOIDRAY, UnitID.TEMPEST)
                        else []
                    )
                    raiders_reachable = (
                        [
                            u
                            for u in reachable_units
                            if u.type_id
                            in (UnitID.VOIDRAY, UnitID.BANSHEE, UnitID.ORACLE)
                            and any(
                                u.distance_to(th) < 24.0
                                for th in self.townhalls
                            )
                        ]
                        if (not caps_reachable and unit.type_id == UnitID.STALKER)
                        else []
                    )
                    archon_targets = (
                        [u for u in reachable_units if u.is_biological]
                        if unit.type_id == UnitID.ARCHON
                        else []
                    )
                    if caps_reachable:
                        enemy_target: Unit = min(
                            caps_reachable, key=lambda u: u.health + u.shield
                        )
                    elif raiders_reachable:
                        enemy_target = min(
                            raiders_reachable, key=lambda u: u.health + u.shield
                        )
                    elif archon_targets:
                        enemy_target = min(
                            archon_targets,
                            key=lambda u: u.distance_to(unit),
                        )
                    else:
                        enemy_target = cy_pick_enemy_target(reachable_units)
                elif structures_close:
                    enemy_target = cy_pick_enemy_target(structures_close)
                else:
                    exposed_to_air = (
                        not unit.can_attack_air
                        and any(
                            u.is_flying
                            and (
                                u.can_attack_ground
                                or u.type_id
                                in (UnitID.BANSHEE, UnitID.ORACLE)
                            )
                            and u.distance_to(unit) < 8.5
                            for u in only_enemy_units
                        )
                    )
                    if (
                        exposed_to_air
                        or (
                            unrevealed_threats
                            and unrevealed_threats.closest_distance_to(unit)
                            < 8.0
                        )
                        or (
                            unit.shield_percentage < 0.15
                            and unit.health_percentage < 0.75
                        )
                    ):
                        maneuver.add(KeepUnitSafe(unit=unit, grid=grid))
                    else:
                        safe_dest = target
                        if threatening_static and any(
                            target.distance_to(rs) < 9.0
                            for rs in threatening_static
                        ):
                            safe_dest = (
                                self.main_base_ramp.top_center.towards(
                                    self.start_location, 3.0
                                )
                                if len(self.townhalls.ready) <= 1
                                else self.start_location
                            )
                        maneuver.add(
                            PathUnitToTarget(
                                unit=unit, grid=clean_grid, target=safe_dest
                            )
                        )
                        if safe_dest == target:
                            maneuver.add(AMove(unit=unit, target=safe_dest))
                    self.register_behavior(maneuver)
                    continue

                if hold_pos is not None:
                    unit_height = self.get_terrain_height(unit.position)
                    enemy_height = self.get_terrain_height(enemy_target.position)
                    if (
                        unit.distance_to(hold_pos) > 5.5
                        or unit_height < hold_height - 4.0
                    ):
                        maneuver.add(
                            PathUnitToTarget(
                                unit=unit, grid=grid, target=hold_pos
                            )
                        )
                        self.register_behavior(maneuver)
                        continue
                    if (
                        (
                            not enemy_target.is_flying
                            and enemy_height < hold_height - 4.0
                        )
                        or enemy_target.distance_to(hold_pos) > 8.5
                    ):
                        if unit.shield_percentage < 0.2:
                            maneuver.add(KeepUnitSafe(unit=unit, grid=grid))
                        elif unit.distance_to(hold_pos) > 3.0:
                            maneuver.add(
                                PathUnitToTarget(
                                    unit=unit, grid=grid, target=hold_pos
                                )
                            )
                        elif in_range_unit:
                            maneuver.add(KeepUnitSafe(unit=unit, grid=grid))
                        self.register_behavior(maneuver)
                        continue

                is_shredded = unit.has_buff(
                    BuffId.RAVENSHREDDERMISSILEARMORREDUCTION
                )
                is_locked_on = unit.has_buff(BuffId.LOCKON)
                if unit.type_id == UnitID.ZEALOT:
                    if unrevealed_threats and any(
                        t.type_id == UnitID.LURKERMPBURROWED
                        and (
                            t.distance_to(unit) < 10.5
                            or t.distance_to(enemy_target) < 9.5
                        )
                        for t in unrevealed_threats
                    ):
                        maneuver.add(KeepUnitSafe(unit=unit, grid=grid))
                    else:
                        maneuver.add(
                            AMove(unit=unit, target=enemy_target.position)
                        )
                elif unit.type_id == UnitID.ARCHON:
                    if unit.shield_percentage < 0.08 and len(forces) >= 3:
                        maneuver.add(KeepUnitSafe(unit=unit, grid=grid))
                    else:
                        maneuver.add(
                            StutterUnitForward(unit=unit, target=enemy_target)
                        )
                elif unit.type_id == UnitID.VOIDRAY:
                    if (
                        unit.shield_percentage < 0.15
                        and unit.health_percentage < 0.65
                    ) or is_locked_on:
                        maneuver.add(KeepUnitSafe(unit=unit, grid=air_grid))
                    else:
                        maneuver.add(
                            AMove(unit=unit, target=enemy_target.position)
                        )
                elif (
                    unit.type_id == UnitID.STALKER
                    and (
                        is_locked_on
                        or unit.shield_percentage
                        < (0.55 if is_shredded else 0.3)
                    )
                    and UpgradeId.BLINKTECH in self.state.upgrades
                    and self.time - self._blinked_at.get(unit.tag, -100.0) > 11.0
                ):
                    safe = self.mediator.find_closest_safe_spot(
                        from_pos=unit.position, grid=grid
                    )
                    maneuver.add(
                        UseAbility(
                            AbilityId.EFFECT_BLINK_STALKER,
                            unit,
                            unit.position.towards(safe, 8.0),
                        )
                    )
                    self._blinked_at[unit.tag] = self.time
                elif (
                    unit.type_id == UnitID.STALKER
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
                    and UpgradeId.BLINKTECH in self.state.upgrades
                    and self.time - self._blinked_at.get(unit.tag, -100.0) > 11.0
                    and 6.5 <= unit.distance_to(enemy_target) <= 13.5
                    and self.in_pathing_grid(
                        blink_pos := unit.position.towards(
                            enemy_target.position,
                            min(8.0, unit.distance_to(enemy_target) - 2.5),
                        )
                    )
                    and (
                        not any(
                            (e.is_cloaked or e.is_burrowed)
                            and e.type_id
                            not in (UnitID.WIDOWMINE, UnitID.WIDOWMINEBURROWED)
                            and e.distance_to(blink_pos) < 10.5
                            for e in only_enemy_units
                        )
                        or any(
                            obs.distance_to(blink_pos) < 10.0
                            for obs in observers
                        )
                    )
                    and (
                        (
                            sieged_tanks_in_range := sum(
                                1
                                for e in only_enemy_units
                                if e.type_id == UnitID.SIEGETANKSIEGED
                                and e.distance_to(blink_pos) < 13.5
                            )
                        )
                        < 2
                        or sum(
                            1 for f in forces if f.distance_to(unit) < 9.0
                        )
                        >= 4 * sieged_tanks_in_range
                    )
                    and (
                        (
                            escort_cnt := sum(
                                1
                                for e in only_enemy_units
                                if e.tag != enemy_target.tag
                                and e.type_id not in WORKER_TYPES
                                and e.distance_to(blink_pos) < 6.5
                            )
                        )
                        < 4
                        or sum(
                            1 for f in forces if f.distance_to(unit) < 9.0
                        )
                        > escort_cnt + 2
                    )
                ):
                    maneuver.add(
                        UseAbility(
                            AbilityId.EFFECT_BLINK_STALKER,
                            unit,
                            blink_pos,
                        )
                    )
                    self._blinked_at[unit.tag] = self.time
                elif is_locked_on:
                    cyclones = only_enemy_units.of_type(UnitID.CYCLONE)
                    if cyclones:
                        c = cyclones.closest_to(unit)
                        away = unit.position.towards(c.position, -6.0)
                        if not self.in_pathing_grid(away):
                            away = self.start_location
                    else:
                        away = self.start_location
                    maneuver.add(
                        PathUnitToTarget(
                            unit=unit,
                            grid=air_grid if unit.is_flying else grid,
                            target=away,
                        )
                    )
                elif (
                    (
                        unit.shield_percentage < 0.1
                        and unit.health_percentage < 0.75
                    )
                    or (is_shredded and unit.shield_percentage < 0.7)
                ):
                    maneuver.add(KeepUnitSafe(unit=unit, grid=grid))
                else:
                    own_range = (
                        unit.air_range
                        if enemy_target.is_flying
                        else unit.ground_range
                    )
                    enemy_range = (
                        enemy_target.air_range
                        if unit.is_flying
                        else enemy_target.ground_range
                    )
                    if (
                        in_range_unit
                        and enemy_target.type_id not in ALL_STRUCTURES
                        and (
                            enemy_target.type_id != UnitID.BATTLECRUISER
                            or unit.type_id == UnitID.TEMPEST
                        )
                        and enemy_range <= own_range + 0.5
                    ):
                        maneuver.add(
                            StutterUnitBack(
                                unit=unit,
                                target=enemy_target,
                                grid=air_grid if unit.is_flying else grid,
                            )
                        )
                    elif (
                        not in_range_unit
                        and enemy_target.is_flying
                        and not unit.is_flying
                    ):
                        flyer_dest = self._ground_engage_pos(
                            enemy_target.position,
                            unit.position,
                            max(
                                unit.air_range
                                + unit.radius
                                + enemy_target.radius
                                - 0.35,
                                1.5,
                            ),
                        )
                        if flyer_dest is None:
                            maneuver.add(
                                PathUnitToTarget(
                                    unit=unit, grid=clean_grid, target=target
                                )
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
                                PathUnitToTarget(
                                    unit=unit,
                                    grid=clean_grid,
                                    target=flyer_dest,
                                )
                            )
                            maneuver.add(AMove(unit=unit, target=flyer_dest))
                        else:
                            maneuver.add(
                                StutterUnitForward(
                                    unit=unit, target=enemy_target
                                )
                            )
                    elif not in_range_unit and (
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
                            PathUnitToTarget(
                                unit=unit, grid=clean_grid, target=ramp_dest
                            )
                        )
                    else:
                        maneuver.add(
                            StutterUnitForward(unit=unit, target=enemy_target)
                        )
            else:
                move_target = target
                if (
                    unit.type_id in (UnitID.VOIDRAY, UnitID.TEMPEST)
                    and (
                        ground_forces := forces.filter(
                            lambda f: not f.is_flying
                        )
                    )
                ):
                    front_ground = cy_closest_to(target, ground_forces)
                    if (
                        unit.distance_to(target) + 4.0
                        < front_ground.distance_to(target)
                        and unit.distance_to(front_ground) > 7.0
                    ):
                        move_target = front_ground.position.towards(
                            target, 2.0
                        )
                elif (
                    hold_pos is None
                    and unit.type_id
                    in (UnitID.IMMORTAL, UnitID.COLOSSUS, UnitID.ARCHON)
                    and (
                        aa_forces := forces.of_type(
                            {UnitID.STALKER, UnitID.VOIDRAY, UnitID.TEMPEST}
                        )
                    )
                ):
                    front_aa = cy_closest_to(target, aa_forces)
                    nearest_aa = cy_closest_to(unit.position, aa_forces)
                    if (
                        unit.distance_to(target) + 6.0
                        < front_aa.distance_to(target)
                        and unit.distance_to(nearest_aa) > 10.0
                    ):
                        move_target = nearest_aa.position
                elif (
                    front_robo is not None
                    and unit.type_id in (UnitID.STALKER, UnitID.ZEALOT)
                    and unit.distance_to(target) + 8.0
                    < front_robo.distance_to(target)
                    and unit.distance_to(front_robo) > 10.0
                ):
                    move_target = front_robo.position.towards(target, 4.0)
                elif (
                    escort_obs is not None
                    and unit.type_id in (UnitID.STALKER, UnitID.ZEALOT)
                    and unit.distance_to(target) + 10.0
                    < escort_obs.distance_to(target)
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

            self.register_behavior(maneuver)
