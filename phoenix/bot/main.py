"""PhoenixBot - modular Protoss bot built on ares-sc2.

Architecture:
- `bot.consts`: compositions, unit-type sets, and timing/supply constants.
- `bot.helpers`: shared unit/structure/upgrade/micro query helpers.
- `bot.intel`: enemy scouting, expansion verification, supply reads, and posture.
- `bot.strategy`: reactive composition, base pacing, engage geometry, and push gate.
- `bot.production`: Robo/Stargate/Observer/Archon training, research, and Chrono.
- `bot.macro`: decomposed priority budget allocator for supply, tech, and gateways.
- `bot.defense`: Probe safety, Observer control, and multi-front home defense.
- `bot.micro`: combat-units-first targeting, Blink/splash micro, and cohesion.
"""

import json
import os
from itertools import cycle
from pathlib import Path
from typing import Optional

import bot.compat  # noqa: F401 - 4.10 linux client compatibility patches
from ares import AresBot
from ares.consts import WORKER_TYPES, UnitRole
from loguru import logger
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.position import Point2
from sc2.unit import Unit
from sc2.units import Units

from bot.defense import DefenseMixin
from bot.helpers import BotHelpersMixin
from bot.intel import IntelMixin
from bot.macro import MacroMixin
from bot.micro import MicroMixin
from bot.prism import PrismMixin
from bot.production import ProductionMixin
from bot.strategy import StrategyMixin
from bot.tuning import Tuner


class PhoenixBot(
    BotHelpersMixin,
    IntelMixin,
    StrategyMixin,
    ProductionMixin,
    MacroMixin,
    DefenseMixin,
    PrismMixin,
    MicroMixin,
    AresBot,
):
    expansions_generator: cycle
    current_base_target: Point2

    def __init__(self, game_step_override: Optional[int] = None):
        super().__init__(game_step_override)
        self._commenced_attack: bool = False
        self._emergency: bool = False
        self._defense_opening: bool = False
        self._emergency_released_until: float = 0.0
        self._runby_tags: set[int] = set()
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
        self._proxy_seen_until: float = 0.0
        self._seen_mass_siege: bool = False

    async def on_start(self) -> None:
        await super(PhoenixBot, self).on_start()
        enemy_main = self.enemy_start_locations[0]
        self.current_base_target = enemy_main
        sweep_points: list[Point2] = sorted(
            self.expansion_locations_list,
            key=lambda p: p.distance_to(enemy_main),
        )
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
        if override := os.environ.get("PHOENIX_PARAM_OVERRIDE"):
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
        if unit.type_id in (UnitID.OBSERVER, UnitID.HIGHTEMPLAR, UnitID.SENTRY):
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
            self.build_order_runner.chosen_opening
            in ("OneBaseDefense", "OneBaseOracleDefense")
            and self.time < 450.0
            and not self._enemy_has_expanded
            and not (
                self.time >= 210.0
                and not self._serious_home_threat()
                and (
                    self._army_supply() >= 14.0
                    or (
                        self._army_supply() >= 4.0
                        and not self._enemy_proxy_aggression()
                    )
                )
            )
        )
        if self._defense_opening:
            self._all_in_read = True
        self._update_emergency()
        self._counter_proxy_structures()
        self._macro()
        if not self._defend_early_worker_rush():
            self._evacuate_harassed_probes()
        await self._fallback_build_robo()

        all_forces: Units = self.mediator.get_units_from_role(
            role=UnitRole.ATTACKING
        )
        forces: Units = all_forces
        forces_supply: float = self.get_total_supply(forces)

        self._micro_high_templars(all_forces)
        self._micro_sentries(all_forces)
        self._micro_oracles(all_forces)
        self._micro_warp_prisms(all_forces)
        forces = all_forces.filter(
            lambda u: u.type_id
            not in (UnitID.ORACLE, UnitID.WARPPRISM, UnitID.WARPPRISMPHASING)
        )
        forces = self._dispatch_home_phoenix_interceptors(forces)
        forces = self._dispatch_chargelot_runby(forces)
        forces_supply = self.get_total_supply(forces)
        if threat := self._home_threat():
            handled, forces, forces_supply = self._defend_home_threat(
                threat, all_forces, forces, forces_supply
            )
            if handled:
                return

        enemy_army = self.enemy_units.filter(self._is_real_enemy_combat)
        atk_pos = self.attack_target
        self._update_attack_decision(forces, forces_supply, enemy_army, atk_pos)

        self._micro_observers(all_forces)
        if self._commenced_attack:
            forces = self._dispatch_cleanup_scouts(forces, atk_pos)
            self._micro(forces, target=atk_pos)
        else:
            self._stage_or_retreat_forces(forces, enemy_army)
