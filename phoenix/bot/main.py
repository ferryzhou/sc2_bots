"""PhoenixBot - modular Protoss bot built on ares-sc2.

Architecture:
- `bot.consts`: shared compositions, unit-type sets, and timing/supply constants.
- `bot.intel`: enemy scouting, expansion verification, composition supply reads,
  and rush / 2-base anti-all-in / emergency posture.
- `bot.strategy`: reactive army composition, base pacing, and engage geometry.
- `bot.macro`: unified priority budget allocator, Robo/Stargate/Archon training,
  tech progression, upgrades, and Chrono Boost.
- `bot.micro`: combat-units-first micro, Observer positioning, Probe safety,
  and home-defense splitting.
"""

import json
import os
from itertools import cycle
from pathlib import Path
from typing import Optional

import bot.compat  # noqa: F401 - 4.10 linux client compatibility patches
from ares import AresBot
from ares.consts import (
    ALL_STRUCTURES,
    LOSS_CLOSE_OR_WORSE,
    TIE_OR_BETTER,
    WORKER_TYPES,
    UnitRole,
)
from loguru import logger
from sc2.ids.buff_id import BuffId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.ids.upgrade_id import UpgradeId
from sc2.position import Point2
from sc2.unit import Unit
from sc2.units import Units

from bot.consts import COMMON_UNIT_IGNORE_TYPES
from bot.intel import IntelMixin
from bot.macro import MacroMixin
from bot.micro import MicroMixin
from bot.strategy import StrategyMixin
from bot.tuning import Tuner


class PhoenixBot(IntelMixin, StrategyMixin, MacroMixin, MicroMixin, AresBot):
    expansions_generator: cycle
    current_base_target: Point2

    def __init__(self, game_step_override: Optional[int] = None):
        super().__init__(game_step_override)
        self._commenced_attack: bool = False
        self._emergency: bool = False
        self._defense_opening: bool = False
        self._switched_to_defense: bool = False
        self._posthold_logged: bool = False
        self._need_detection: bool = False
        self._detection_logged: bool = False
        self._seen_capital_air: bool = False
        self._nat_rescout_tag: Optional[int] = None
        self._nat_rescout_done: bool = False
        self._enemy_has_expanded: bool = False
        self._established_macro: bool = False
        self._obs_nat_check_active: bool = False
        self._last_obs_nat_check: float = -100.0
        self._last_threat_time: float = 0.0
        self._non_det_observers_made: int = 0
        self._blinked_at: dict[int, float] = {}
        self._aligned_at: dict[int, float] = {}
        self._robo_save_since: float = 0.0
        self._robo_save_cooldown_until: float = 0.0
        self._stargate_save_since: float = 0.0
        self._stargate_save_cooldown_until: float = 0.0

    async def on_start(self) -> None:
        await super(PhoenixBot, self).on_start()
        self.current_base_target = self.enemy_start_locations[0]
        sweep_points: list[Point2] = list(self.expansion_locations_list)
        area = self.game_info.playable_area
        for x in range(int(area.x) + 8, int(area.x + area.width) - 4, 24):
            for y in range(int(area.y) + 8, int(area.y + area.height) - 4, 24):
                pt = Point2((float(x), float(y)))
                if self.in_pathing_grid(pt) and all(
                    pt.distance_to(p) > 14.0 for p in sweep_points
                ):
                    sweep_points.append(pt)
        self.expansions_generator = cycle(sweep_points)

        self._tuner = Tuner(Path("data"))
        p = self._tuner.ask()
        override = os.environ.get("PHOENIX_PARAM_OVERRIDE")
        if override:
            p.update(json.loads(override))
        self._attack_at_supply: float = p["attack_at_supply"]
        self._pressure_valve_supply: float = p["pressure_valve_supply"]
        self._regroup_below_supply: float = p["regroup_below_supply"]
        self._emergency_exit_seconds: float = p["emergency_exit_seconds"]
        z = p["emergency_zealot_proportion"]
        self._emergency_comp: dict[UnitID, dict] = {
            UnitID.STALKER: {"proportion": round(1.0 - z, 3), "priority": 0},
            UnitID.ZEALOT: {"proportion": round(z, 3), "priority": 1},
        }
        logger.info(
            f"tuning sample: { {k: round(v, 2) for k, v in p.items()} }"
        )

    async def on_end(self, game_result) -> None:
        score = self.state.score
        killed = float(
            (score.killed_value_units or 0)
            + (score.killed_value_structures or 0)
        )
        proto = score._proto
        lost = float(
            getattr(proto, "lost_minerals_army", 0)
            + getattr(proto, "lost_vespene_army", 0)
        )
        self._tuner.tell(
            won=str(game_result) == "Result.Victory",
            tied=str(game_result) == "Result.Tie",
            killed_value=killed,
            lost_value=lost,
        )
        await super(PhoenixBot, self).on_end(game_result)

    async def on_unit_created(self, unit: Unit) -> None:
        await super(PhoenixBot, self).on_unit_created(unit)
        if unit.type_id in (UnitID.OBSERVER, UnitID.HIGHTEMPLAR):
            return
        if unit.type_id not in WORKER_TYPES:
            self.mediator.assign_role(tag=unit.tag, role=UnitRole.ATTACKING)

    async def on_step(self, iteration: int) -> None:
        await super(PhoenixBot, self).on_step(iteration)

        self._update_enemy_expanded()
        if (len(self.townhalls) >= 3 and self.supply_workers >= 42) or (
            len(self.townhalls.ready) >= 2
            and self.supply_workers >= 38
            and self.time >= 420.0
        ):
            self._established_macro = True
        self._maybe_switch_to_defense()
        self._update_detection()
        self._midgame_nat_rescout()
        self._all_in_read: bool = self._enemy_all_in
        self._defense_opening = (
            self.build_order_runner.chosen_opening == "OneBaseDefense"
            and self.time < 450.0
            and not self._enemy_has_expanded
        )
        if self._defense_opening:
            self._all_in_read = True
        self._update_emergency()
        self._counter_proxy_structures()
        self._evacuate_harassed_probes()
        self._macro()
        await self._fallback_build_robo()

        all_forces: Units = self.mediator.get_units_from_role(
            role=UnitRole.ATTACKING
        )
        forces: Units = all_forces
        forces_supply: float = self.get_total_supply(forces)

        if threat := self._home_threat():
            handled, forces, forces_supply = self._defend_home_threat(
                threat, all_forces, forces, forces_supply
            )
            if handled:
                return

        enemy_army: Units = self.enemy_units.filter(
            lambda u: u.type_id not in COMMON_UNIT_IGNORE_TYPES
            and u.type_id not in WORKER_TYPES
            and not u.is_memory
            and not u.is_hallucination
        )
        sim_enemy_army: Units = self.mediator.get_all_enemy.filter(
            lambda u: u.type_id not in ALL_STRUCTURES
            and u.type_id not in COMMON_UNIT_IGNORE_TYPES
            and u.type_id not in WORKER_TYPES
            and not u.is_hallucination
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
                for u in enemy_army
                if (u.is_cloaked or u.is_burrowed)
                and not u.is_revealed
                and u.type_id
                not in (UnitID.WIDOWMINE, UnitID.WIDOWMINEBURROWED)
                and forces.closest_distance_to(u) < 10.0
            ]
            if unrevealed_dps:
                observers = self.units(UnitID.OBSERVER)
                blind_to_cloak = not any(
                    any(obs.distance_to(u) < 14.0 for obs in observers)
                    for u in unrevealed_dps
                )

        sim_enemy_supply = sum(
            self.calculate_supply_cost(u.type_id) for u in sim_enemy_army
        )
        vis_enemy_supply = sum(
            self.calculate_supply_cost(u.type_id) for u in enemy_army
        )
        shredded_retreat = (
            army_shredded
            and bool(enemy_army)
            and forces_supply < 1.8 * max(vis_enemy_supply, 1.0)
        )
        heavy_siege = sum(
            1
            for u in sim_enemy_army
            if u.type_id
            in (
                UnitID.SIEGETANK,
                UnitID.SIEGETANKSIEGED,
                UnitID.LIBERATORAG,
                UnitID.THOR,
                UnitID.THORAP,
            )
        )
        has_tank_breakers = (
            forces_supply >= 44.0
            or (
                UpgradeId.CHARGE in self.state.upgrades
                and forces(UnitID.ZEALOT).amount >= 4
            )
            or (
                forces(UnitID.IMMORTAL).amount
                + forces(UnitID.COLOSSUS).amount
                + forces(UnitID.ARCHON).amount
                >= 3
            )
            or (
                forces(UnitID.VOIDRAY).amount + forces(UnitID.TEMPEST).amount
                >= 2
            )
        )
        siege_tank_hold = (
            heavy_siege >= 2
            and not has_tank_breakers
            and forces_supply < self._pressure_valve_supply
        )
        atk_pos = self.attack_target
        target_static_sup = self._fortified_static_supply(atk_pos, 18.0)
        bypass_static = (
            forces_supply >= self._pressure_valve_supply
            or self.supply_used >= 180
            or forces(UnitID.TEMPEST).amount >= 2
        )
        fortified_hold = (
            target_static_sup >= 5.0
            and not bypass_static
            and forces_supply
            < 1.35
            * (max(sim_enemy_supply, vis_enemy_supply) + target_static_sup)
        )
        fortified_abort = (
            target_static_sup >= 6.0
            and not bypass_static
            and forces_supply < 0.95 * (vis_enemy_supply + target_static_sup)
        )

        effective_attack_supply = self._attack_at_supply
        effective_regroup_supply = self._regroup_below_supply
        if self._unexpanded_two_base_hold and self.supply_used < 180:
            effective_attack_supply = max(effective_attack_supply, 38.0)
        elif self._enemy_has_expanded and self.supply_used < 180:
            if self.time >= 660.0 and len(self.townhalls) >= 4:
                effective_attack_supply = max(effective_attack_supply, 68.0)
                effective_regroup_supply = max(effective_regroup_supply, 34.0)
            elif self.time >= 480.0 and len(self.townhalls) >= 3:
                effective_attack_supply = max(effective_attack_supply, 46.0)
                effective_regroup_supply = max(effective_regroup_supply, 22.0)
            elif self.time >= 390.0 and len(self.townhalls) >= 3:
                effective_attack_supply = max(effective_attack_supply, 38.0)
                effective_regroup_supply = max(effective_regroup_supply, 18.0)

        if self._commenced_attack:
            if (
                forces_supply < effective_regroup_supply
                or (fight is not None and fight in LOSS_CLOSE_OR_WORSE)
                or shredded_retreat
                or (
                    blind_to_cloak
                    and forces_supply < self._pressure_valve_supply
                )
                or (siege_tank_hold and bool(enemy_army))
                or fortified_abort
            ):
                self._commenced_attack = False
        elif (
            not shredded_retreat
            and not blind_to_cloak
            and not siege_tank_hold
            and not fortified_hold
            and (
                forces_supply >= effective_attack_supply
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
        ):
            if not self._all_in_read or self._won_the_hold():
                self._commenced_attack = True

        self._micro_observers(all_forces)
        if self._commenced_attack:
            self._micro(forces, target=atk_pos)
        else:
            self._stage_or_retreat_forces(forces, enemy_army)
