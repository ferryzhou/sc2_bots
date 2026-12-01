"""PhoenixBot - Protoss bot built on ares-sc2.

v0 architecture:
- Opening from protoss_builds.yml via the ares build runner.
- After the opening completes, ares macro controllers take over
  (supply, workers, production, expansions, gas, upgrades).
- Army control via ares CombatManeuver behaviors with cython micro helpers.

The strategy layer is intentionally data-driven (army comp dict + builds yml)
so that future tooling can tune or swap strategies without touching code.
"""

import json
import os
from itertools import cycle
from typing import Optional

import numpy as np
from loguru import logger

import bot.compat  # noqa: F401 - 4.10 linux client compatibility patches
from bot.tuning import Tuner
from ares import AresBot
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
from sc2.ids.ability_id import AbilityId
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
from ares.consts import (
    ALL_STRUCTURES,
    ID,
    LOSS_CLOSE_OR_WORSE,
    TARGET,
    TIE_OR_BETTER,
    TIME_ORDER_COMMENCED,
    WORKER_TYPES,
    UnitRole,
    UnitTreeQueryType,
)
from cython_extensions import cy_closest_to, cy_in_attack_range, cy_pick_enemy_target
from sc2.data import Race
from sc2.ids.buff_id import BuffId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.ids.upgrade_id import UpgradeId
from sc2.position import Point2
from sc2.unit import Unit
from sc2.units import Units

# Army composition consumed by SpawnController / ProductionController.
# NOTE: an immortal-heavy variant (35% immortal priority 0) was tried and
# REGRESSED vs CheatInsane (7-5 vs 11-1, PvP 0-4): robo investment diluted
# army supply at the timings the enemy attacks. Revisit composition changes
# only with replay-driven loss analysis. See phoenix/results/history.jsonl
# run 20260709_022501.
ARMY_COMP: dict[UnitID, dict] = {
    UnitID.STALKER: {"proportion": 1.0, "priority": 0},
}

# Gas-spending late composition. Diagnosed from the Hestia loss (27-min
# macro attrition): a pure-stalker army (125m/50g) is mineral-heavy, so
# with 2 assimilators/base we FLOODED gas (5176 unspent) while every
# mineral was spent and army production capped at 17 stalkers. Immortals
# (275m/100g, anti-armored - great vs Terran mech) and colossus
# (300m/200g, AoE) drain the excess gas AND give more army-value-per-
# mineral, easing the true constraint. Gated on time + gas bank (NOT
# supply, which floating prevents us from reaching) so it only kicks in
# once established and floating - never diluting early army like the
# always-on immortal experiment (cycle 8) that regressed.
LATE_COMP: dict[UnitID, dict] = {
    UnitID.IMMORTAL: {"proportion": 0.3, "priority": 0},
    UnitID.COLOSSUS: {"proportion": 0.2, "priority": 1},
    UnitID.STALKER: {"proportion": 0.5, "priority": 2},
}
# switch to the gas-spending comp once we're mid-game and floating gas
LATE_COMP_AFTER: float = 360.0  # 6:00
LATE_COMP_GAS_BANK: int = 300

# Reactive robo composition (Plan A). Pure stalkers have no answer to the
# ladder's most common counters - every recent macro loss traced to it:
# immortals (Chance), siege tanks (Stockfish), roaches (Persephone) all beat
# stalkers cost-for-cost, and zealot/ling floods (Klakinn, ZEALOCALYPSE)
# overrun them. The fix is composition (Principle 8) teched REACTIVELY to
# scouting (Principle 10), NOT always-on: an always-on 35% immortal comp
# REGRESSED (cycle 8, PvP 0-4) by diluting army at attack timings. So we only
# add robo units once we actually see the enemy army they counter.
#
# vs an armored enemy army (roach / immortal / stalker / marauder / tank /
# thor) -> immortals (bonus vs armored, and gas-heavy so they drain float).
IMMORTAL_COMP: dict[UnitID, dict] = {
    UnitID.STALKER: {"proportion": 0.65, "priority": 0},
    UnitID.IMMORTAL: {"proportion": 0.35, "priority": 1},
}
# vs a massed-light enemy army (zealot / zergling / marine / hydra flood)
# -> colossus (AoE splash shreds clumped light).
COLOSSUS_COMP: dict[UnitID, dict] = {
    UnitID.STALKER: {"proportion": 0.75, "priority": 0},
    UnitID.COLOSSUS: {"proportion": 0.25, "priority": 1},
}
# vs mixed armored+light armies (e.g. BioBot2.0 marine/marauder/tank or
# Lissy roach/ling/hydra): need BOTH immortals for armored AND colossus splash
# for clumped light instead of choosing only immortals (0 colossus vs 122
# marines in the 2026-08-22 BioBot2.0 loss).
MIXED_ROBO_COMP: dict[UnitID, dict] = {
    UnitID.STALKER: {"proportion": 0.55, "priority": 0},
    UnitID.IMMORTAL: {"proportion": 0.25, "priority": 1},
    UnitID.COLOSSUS: {"proportion": 0.20, "priority": 2},
}
# Charge-upgraded frontline variants (active ONLY after UpgradeId.CHARGE
# completes, and never overriding the anti-air guard). Light Zealots (100m/0g)
# soak Marauder (+10 vs Armored) and Siege Tank (+30 vs Armored) fire, force
# Tank friendly-fire splash onto Bio, and spend late-game mineral float while
# keeping 35-50% Stalkers for AA against Medivacs/Ravens/Vikings/Banshees.
CHARGELOT_IMMORTAL_COMP: dict[UnitID, dict] = {
    UnitID.STALKER: {"proportion": 0.45, "priority": 0},
    UnitID.ZEALOT: {"proportion": 0.25, "priority": 1},
    UnitID.IMMORTAL: {"proportion": 0.30, "priority": 2},
}
CHARGELOT_COLOSSUS_COMP: dict[UnitID, dict] = {
    UnitID.STALKER: {"proportion": 0.50, "priority": 0},
    UnitID.ZEALOT: {"proportion": 0.25, "priority": 1},
    UnitID.COLOSSUS: {"proportion": 0.25, "priority": 2},
}
CHARGELOT_MIXED_COMP: dict[UnitID, dict] = {
    UnitID.STALKER: {"proportion": 0.35, "priority": 0},
    UnitID.ZEALOT: {"proportion": 0.25, "priority": 1},
    UnitID.IMMORTAL: {"proportion": 0.20, "priority": 2},
    UnitID.COLOSSUS: {"proportion": 0.20, "priority": 3},
}
CHARGELOT_LATE_COMP: dict[UnitID, dict] = {
    UnitID.IMMORTAL: {"proportion": 0.25, "priority": 0},
    UnitID.COLOSSUS: {"proportion": 0.20, "priority": 1},
    UnitID.STALKER: {"proportion": 0.35, "priority": 2},
    UnitID.ZEALOT: {"proportion": 0.20, "priority": 3},
}
# Low-air ground-focused Chargelot-Immortal-Colossus variants (active ONLY
# after Charge completes AND enemy combat air < 6 supply). Against pure ground
# armies (Marauder/Marine, Roach/Hydra/Lurker, Tank/Bio), 0-gas Chargelots
# soak anti-armored damage and free all gas for 2-3 Robo Immortals + Colossi
# instead of pouring 50g/unit into Armored Stalkers (NegativeCreep 160
# Marauders, JimmyBotZ 110 Roaches, Snow Lurker/Hydra).
CHARGELOT_GROUND_IMMORTAL_COMP: dict[UnitID, dict] = {
    UnitID.ZEALOT: {"proportion": 0.45, "priority": 0},
    UnitID.IMMORTAL: {"proportion": 0.35, "priority": 1},
    UnitID.STALKER: {"proportion": 0.20, "priority": 2},
}
CHARGELOT_GROUND_COLOSSUS_COMP: dict[UnitID, dict] = {
    UnitID.ZEALOT: {"proportion": 0.45, "priority": 0},
    UnitID.COLOSSUS: {"proportion": 0.25, "priority": 1},
    UnitID.STALKER: {"proportion": 0.30, "priority": 2},
}
CHARGELOT_GROUND_MIXED_COMP: dict[UnitID, dict] = {
    UnitID.ZEALOT: {"proportion": 0.40, "priority": 0},
    UnitID.IMMORTAL: {"proportion": 0.22, "priority": 1},
    UnitID.COLOSSUS: {"proportion": 0.18, "priority": 2},
    UnitID.STALKER: {"proportion": 0.20, "priority": 3},
}
# vs Capital Air (Battlecruisers, Carriers, Tempests, Brood Lords) ->
# Stargate Void Rays (44.8 DPS with Prismatic Alignment vs Armored) + Stalkers.
CAPITAL_AIR_COMP: dict[UnitID, dict] = {
    UnitID.STALKER: {"proportion": 0.55, "priority": 0},
    UnitID.VOIDRAY: {"proportion": 0.45, "priority": 1},
}
CHARGELOT_CAPITAL_AIR_COMP: dict[UnitID, dict] = {
    UnitID.STALKER: {"proportion": 0.35, "priority": 0},
    UnitID.VOIDRAY: {"proportion": 0.35, "priority": 1},
    UnitID.ZEALOT: {"proportion": 0.30, "priority": 2},
}
CHARGELOT_AA_COMP: dict[UnitID, dict] = {
    UnitID.STALKER: {"proportion": 0.75, "priority": 0},
    UnitID.ZEALOT: {"proportion": 0.25, "priority": 1},
}
# supply of scouted enemy armored / light army value that triggers the switch
# (a real presence, not 2-3 Adepts or 5 Marines) - keeps mid-game gas on
# Immortals + Blink/Charge unless a real Light swarm (>=10 supply) is scouted.
ARMORED_TRIGGER: float = 8.0
LIGHT_TRIGGER: float = 10.0
# enemy FLYING combat army supply past this (and outweighing their ground)
# locks the comp to pure stalker - immortal/colossus can't shoot up (Arpy Void
# Rays, who Tempests, Mulebot BCs). Support flyers (Medivac/Raven/WarpPrism)
# are excluded so Terran Bio+Medivac or 2 harassing Banshees (6 supply) don't
# lock out Immortals/Colossi against Marines+Marauders+Tanks (MicroMachine).
AIR_TRIGGER: float = 8.0
SUPPORT_AIR_TYPES: set[UnitID] = {
    UnitID.MEDIVAC,
    UnitID.RAVEN,
    UnitID.WARPPRISM,
    UnitID.WARPPRISMPHASING,
    UnitID.OBSERVER,
    UnitID.OBSERVERSIEGEMODE,
    UnitID.OVERSEER,
    UnitID.OVERSEERSIEGEMODE,
    UnitID.OVERLORDTRANSPORT,
}
CAPITAL_AIR_TYPES: set[UnitID] = {
    UnitID.BATTLECRUISER,
    UnitID.CARRIER,
    UnitID.TEMPEST,
    UnitID.BROODLORD,
    UnitID.MOTHERSHIP,
}

# Cloak / burrow units and tech structures that require Observer detection
# (2026-08-22 Hestia loss to 4 cloaked Banshees, Lissy 3-28 loss to burrowed
# Lurkers -- Phoenix previously never trained an Observer).
CLOAK_BURROW_UNITS: set[UnitID] = {
    UnitID.BANSHEE,
    UnitID.DARKTEMPLAR,
    UnitID.LURKERMP,
    UnitID.LURKERMPBURROWED,
    UnitID.WIDOWMINE,
    UnitID.WIDOWMINEBURROWED,
    UnitID.GHOST,
    UnitID.ROACHBURROWED,
    UnitID.INFESTOR,
    UnitID.INFESTORBURROWED,
    UnitID.SWARMHOSTMP,
    UnitID.SWARMHOSTBURROWEDMP,
}
CLOAK_BURROW_STRUCTURES: set[UnitID] = {
    UnitID.DARKSHRINE,
    UnitID.LURKERDENMP,
    UnitID.GHOSTACADEMY,
    UnitID.STARPORTTECHLAB,
}

# used while defending early aggression - zealots are the only gateway unit
# available before cybercore tech and hold rushes far better than nothing
EMERGENCY_COMP: dict[UnitID, dict] = {
    UnitID.STALKER: {"proportion": 0.5, "priority": 0},
    UnitID.ZEALOT: {"proportion": 0.5, "priority": 1},
}

# build-order watchdog: the ares build runner can stall forever if an
# opening step is denied (early pressure blocking the expansion step is the
# usual cause). While stalled, build_completed stays False and the macro
# fallback runs almost nothing - two ladder losses (StarK234, Princess-Mika)
# froze at ~45 supply / 2 gateways and floated 9-12k minerals, never handing
# off to the macro controllers. Force the handoff once the opening has
# clearly overrun (past this time, or past this supply - both well beyond a
# healthy opening's ~27-supply endpoint) so full macro always resumes.
BUILD_ORDER_DEADLINE: float = 200.0
BUILD_ORDER_SUPPLY_CAP: float = 36.0

# early-rush window: aggression detected before this triggers emergency mode
EARLY_THREAT_UNTIL: float = 300.0

# scout-driven opening switch: if we scout a COMMITTED one-base all-in (no
# natural + >=2 production + >=2 gas) before we'd take our own natural, switch
# the opening to OneBaseDefense. ares' get_enemy_four_gate needs 3 gates by
# 3:20, but a one-base stalker all-in only lands its 3rd gate ~3:16 -- after
# our SafeExpand nexus (supply 27, ~3:29). The 2-gate + 2-gas + no-natural
# tell is visible ~2:15-2:30, early enough to preempt our expansion.
DEFENSE_SWITCH_UNTIL: float = 210.0
ONE_BASE_MIN_GATES: int = 2
ONE_BASE_MIN_GAS: int = 2
# don't spend on forge/twilight upgrades before this (a 2:32 forge+twilight
# was the direct cause of rush losses - see the Chance loss analysis)
UPGRADES_AFTER: float = 275.0

DESIRED_UPGRADES: list[UpgradeId] = [
    UpgradeId.WARPGATERESEARCH,
    UpgradeId.BLINKTECH,
    UpgradeId.PROTOSSGROUNDWEAPONSLEVEL1,
    UpgradeId.PROTOSSGROUNDARMORSLEVEL1,
    UpgradeId.PROTOSSGROUNDWEAPONSLEVEL2,
    UpgradeId.PROTOSSGROUNDARMORSLEVEL2,
    UpgradeId.PROTOSSGROUNDWEAPONSLEVEL3,
    UpgradeId.PROTOSSGROUNDARMORSLEVEL3,
]

COMMON_UNIT_IGNORE_TYPES: set[UnitID] = {
    UnitID.EGG,
    UnitID.LARVA,
    UnitID.CREEPTUMORBURROWED,
    UnitID.CREEPTUMORQUEEN,
    UnitID.CREEPTUMOR,
    UnitID.MULE,
}

SIEGE_BLINK_TARGETS: set[UnitID] = {
    UnitID.TEMPEST,
    UnitID.SIEGETANKSIEGED,
    UnitID.LIBERATORAG,
    UnitID.BROODLORD,
    UnitID.WARPPRISM,
}

ATTACK_AT_SUPPLY: float = 26.0
REGROUP_BELOW_SUPPLY: float = 10.0
DEFEND_RADIUS: float = 30.0


class PhoenixBot(AresBot):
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
        # per-stalker blink cooldown tracking (blink is ~11s; avoids an
        # async get_available_abilities call per unit each frame)
        self._blinked_at: dict[int, float] = {}
        self._aligned_at: dict[int, float] = {}
        self._robo_save_since: float = 0.0
        self._robo_save_cooldown_until: float = 0.0
        self._stargate_save_since: float = 0.0
        self._stargate_save_cooldown_until: float = 0.0

    async def on_start(self) -> None:
        await super(PhoenixBot, self).on_start()
        self.current_base_target = self.enemy_start_locations[0]
        # Sweep all expansions first, then a coarse pathable-map grid across
        # playable_area (corners & edges) so hidden proxy buildings (e.g.
        # who's corner ProxyDarkShrine) and floating Terran structures are
        # always found and finished off.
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

        # continuous parameter learning: draw this game's strategy knobs
        # from the persisted search distribution (data dir survives between
        # ladder games, so learning continues on the arena)
        from pathlib import Path

        self._tuner = Tuner(Path("data"))
        p = self._tuner.ask()
        # controlled-experiment hook: pin any subset of params to fixed
        # values (JSON) so an A/B can isolate one knob. Does not affect the
        # ladder (env var unset there); tell() still records the real result.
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
        logger.info(f"tuning sample: { {k: round(v, 2) for k, v in p.items()} }")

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

    def _enemy_committed_one_base(self) -> bool:
        """Scouted tell of a committed one-base all-in, EARLY enough to react
        (before our own natural). Enemy has no second base yet but is pouring
        into one-base production + double gas:
          - Protoss: >=2 gateways AND >=2 assimilators (OneBaseStalkerBot)
          - Terran:  >=2 barracks AND >=2 refineries (oberon 1-base marauder)
        Structures persist as snapshots once scouted, so a scout that dies
        after one look still counts."""
        if self.mediator.get_enemy_expanded:
            return False
        gates = self.enemy_structures.filter(
            lambda s: s.type_id in (UnitID.GATEWAY, UnitID.WARPGATE)
        ).amount
        p_gas = self.enemy_structures(UnitID.ASSIMILATOR).amount
        # Standard PvP macro opens 2-Gate + 2-Gas before taking a ~02:15-02:25
        # natural (Slenderina expanded at 02:19 and we trapped ourselves on 1
        # base until 05:10). Trigger immediately on >=3 Gates, or on 2-Gate +
        # 2-Gas only once >=02:30 with still no natural (before our 27-supply
        # SafeExpand Nexus).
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
            or (rax >= ONE_BASE_MIN_GATES and rax_techlabs >= 1 and self.time < 105.0)
            or (rax >= ONE_BASE_MIN_GATES and marauders >= 2)
        )

    def _enemy_proxy_aggression(self) -> bool:
        """Proxy all-in tell that _enemy_committed_one_base MISSES: proxy
        4-gate (ZEALOCALYPSE) or proxy barracks (oberon) builds production
        FORWARD near our base. Use ares' proxy read plus our own proximity
        check on any enemy proxy structure near OUR start location."""
        if self.mediator.get_is_proxy_zealot:
            return True
        return any(
            s.type_id
            in (
                UnitID.GATEWAY,
                UnitID.WARPGATE,
                UnitID.PYLON,
                UnitID.BARRACKS,
                UnitID.BUNKER,
                UnitID.FACTORY,
            )
            and s.distance_to(self.start_location) < 65.0
            for s in self.enemy_structures
        )

    def _maybe_switch_to_defense(self) -> None:
        """Before we commit to our economic expansion, if the scout reads a
        committed one-base all-in (home tech OR a forward proxy), switch the
        opening to OneBaseDefense (no expo, 4-gate + gas + cyber behind the
        wall). This closes the gap the GateExpand removal only narrowed:
        SafeExpand still expands at ~3:29 and loses the midgame production race.
        Fires once, only while the opening is still running and before ~3:30 so
        it preempts the natural."""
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
        """Latch detection need once any cloaked/burrowed unit or cloak/burrow
        tech building is scouted (Hestia Banshees, Lissy Lurkers, DTs, Widow
        Mines). Stays latched so Observers are replaced if sniped."""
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

    def _production_base(self) -> Point2:
        """Return a live, safe base location for macro building placement.

        Hardcoding self.start_location caused 4.5-5 minute production freezes
        in the Arpy and DemsTossV2 losses once the main base lost its pylons
        or Nexus: replacement CyberneticsCore / Pylons / Gateways couldn't
        place at the dead main. Prefer start_location while a ready Nexus
        stands there uncontested, else fall back to the safest ready Nexus.
        """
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
        # Fall back to the ready Nexus furthest from visible enemy combat units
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

    @property
    def _enemy_all_in(self) -> bool:
        """One-base all-in read: past the rush window but the enemy still
        hasn't expanded and shows a real army or proxy contain."""
        if not (210.0 < self.time < 660.0):
            return False
        if self._enemy_has_expanded or self.mediator.get_enemy_expanded:
            return False
        # Already established on 2+ bases in mid-game macro (34+ probes past
        # 06:30, or 3+ bases with 40+ probes), OR already won a 1-base hold and
        # expanded onto 2+ bases: dropping back into 1-base emergency lockdown
        # stops probes, upgrades, and robo tech (MicroMachine 08:01, who 10:02).
        if (
            (len(self.townhalls) >= 3 and self.supply_workers >= 40)
            or (self._established_macro and self.time >= 240.0)
            or (
                len(self.townhalls.ready) >= 2
                and self.supply_workers >= 30
                and self.time >= 240.0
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
        return (
            enemy_army_supply >= 10.0
            or proxy_contain
            or self.mediator.get_enemy_went_four_gate
            or self.mediator.get_enemy_went_marine_rush
        )

    def _enemy_armored_light_supply(self) -> tuple[float, float]:
        """Scouted enemy GROUND army supply split into armored vs light. Uses
        ares' cached enemy army dict (includes remembered units), so a unit
        seen once still counts even after it leaves vision. Flyers are excluded:
        this read drives the robo comp (immortal/colossus), and BOTH are
        ground-only - counting mutalisks as 'light' picked colossus (which can't
        even hit air) vs the kas muta/ultra army while the Ultralisks that
        actually needed immortals went unanswered. Stalkers cover air."""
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
                elif u.type_id in (
                    UnitID.RAVAGER,
                    UnitID.RAVAGERBURROWED,
                    UnitID.ARCHON,
                ):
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
        air-dominance (excludes overlords, non-combat support flyers like
        Medivacs/Ravens/Warp Prisms, and pure air-to-air VikingFighters /
        Corruptors which cannot shoot ground units)."""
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

    def _won_the_hold(self) -> bool:
        """The all-in is weathered and we're clearly ahead - convert the won
        defense into ECONOMY. Accounts for proxy static defenses (Cannons,
        Bunkers, Batteries) outside our main so we don't declare victory into
        a fortified contain."""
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

    def _choose_army_comp(self) -> dict[UnitID, dict]:
        """Reactive composition: answer the scouted enemy army. Robo units are
        added only once we actually see the army they counter, never during
        the opening/all-in window - that reactivity is what separates this
        from the always-on immortal comp that regressed."""
        armored, light = self._enemy_armored_light_supply()
        # anti-air guard: vs a real AIR army, robo splash is a dead spend --
        # immortals and colossus cannot shoot up. The 26-min Arpy loss massed
        # 42 Void Rays while our 32-zealot ground read teched colossus; every
        # robo mineral was wasted. Stalkers are our only scalable AA, so once
        # the enemy's air outweighs (or rivals at >=9 supply, e.g. 3+ Banshees)
        # their ground army, stay on pure stalkers.
        air = self._enemy_air_supply()
        capital_air = sum(
            self.calculate_supply_cost(u.type_id)
            for units in self.mediator.get_enemy_army_dict.values()
            for u in units
            if u.type_id in CAPITAL_AIR_TYPES and not u.is_hallucination
        )
        voidray_supply = sum(
            self.calculate_supply_cost(u.type_id)
            for units in self.mediator.get_enemy_army_dict.values()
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
        # Only switch to Stargate Void Rays / Tempests for actual capital air
        # or mass Void Rays (>=3 Void Rays, 12 supply). Counting Vikings or
        # Liberators here shut down Robo production and massed Void Rays into
        # Terran Marine/Thor/Viking/Tank armies (Huginn 34 VRs, ANI_dev 9 VRs).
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
        )
        if (
            (air >= AIR_TRIGGER and air > max(armored, light) and (ground < 8.0 or own_aa_supply < 2.2 * air))
            or (air >= 9.0 and air >= 0.75 * max(armored, light) and (ground < 8.0 or own_aa_supply < 2.2 * air))
            or (air >= 16.0 and air >= 0.5 * ground and (ground < 8.0 or own_aa_supply < 2.2 * air))
            or (air >= 6.0 and own_aa_supply < 1.5 * air)
        ):
            return (
                CHARGELOT_AA_COMP
                if (has_charge and ground >= 10.0)
                else ARMY_COMP
            )
        # mixed armored + light army (e.g. Terran bio/tank or Zerg roach/ling/
        # hydra): build BOTH immortals and colossus splash instead of 0 splash.
        # Never run 45%-Zealot ground comps into 2+ enemy Colossi (DemsToss).
        enemy_colossi = len(
            self.mediator.get_enemy_army_dict[UnitID.COLOSSUS]
        )
        low_air = air < 6.0 and enemy_colossi < 2
        if armored >= ARMORED_TRIGGER and light >= LIGHT_TRIGGER:
            if has_charge:
                return (
                    CHARGELOT_GROUND_MIXED_COMP
                    if low_air
                    else CHARGELOT_MIXED_COMP
                )
            return MIXED_ROBO_COMP
        # armored takes precedence (immortals also beat the light-vs-colossus
        # case acceptably, and armored is the deadlier miss for stalkers)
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
        # no clear read yet: drain floating gas into Immortals first once
        # established on 2+ bases (avoids blind 300m/300g RoboticsBay/Lance at
        # 06:00 before Blink/Charge/Immortals vs Slenderina/MicroMachine), only
        # adding blind Colossi on 3+ bases past 07:30 with 3+ Immortals.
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

    def _counter_proxy_structures(self) -> None:
        """Cannon-rush / proxy-bunker response: pull nearby probes onto
        UNFINISHED lethal proxy structures ONLY when not covered by a finished
        Photon Cannon / Bunker / Spine Crawler and no enemy combat squad is
        already fighting in our base (prevents 25-Probe conga lines into ready
        Cannons vs PerilousProtossBot and Probe starvation vs teancum)."""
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

    def _midgame_nat_rescout(self) -> None:
        """Send one quick probe to check the enemy natural around 3:10 if our
        1:45 probe missed a ~2:00 expansion (Rule 5: Scout constantly).
        Eliminates false EMERGENCY: one-base all-in alarms at 6:00-7:30 vs
        2-base macro opponents (seen in macroprotoss and macroterran)."""
        is_terran = self.enemy_race == Race.Terran
        start_t, end_t, abort_t = (
            (255.0, 310.0, 350.0) if is_terran else (190.0, 260.0, 300.0)
        )
        enemy_nat: Point2 = self.mediator.get_enemy_nat
        if self._nat_rescout_tag is not None:
            scout = self.workers.find_by_tag(self._nat_rescout_tag)
            if (
                scout is None
                or self.mediator.get_enemy_expanded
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
            or self.mediator.get_enemy_expanded
            or not (start_t <= self.time <= end_t)
            or self.workers.amount < 20
            or bool(self._home_threat())
        ):
            return
        if scout := self.mediator.select_worker(target_position=enemy_nat):
            self.mediator.assign_role(tag=scout.tag, role=UnitRole.SCOUTING)
            self._nat_rescout_tag = scout.tag
            scout.move(enemy_nat)

    def _evacuate_harassed_probes(self) -> None:
        """Pull gathering probes away from lethal air/cloaked/burrowed raiders
        in our mineral lines and return them to GATHERING as soon as safe
        (Rule 9b). Temporarily assigns evacuated probes to CONTROL_GROUP_NINE
        so ares's Mining behavior in _after_step doesn't immediately overwrite
        probe.move() and send them right back into Banshee/Oracle/Mine fire."""
        if not self.townhalls or not self.workers:
            return
        raiders = self.enemy_units.filter(
            lambda u: not u.is_memory
            and not u.is_hallucination
            and u.type_id not in WORKER_TYPES
            and u.type_id not in COMMON_UNIT_IGNORE_TYPES
            and (
                u.type_id not in SUPPORT_AIR_TYPES
                or (
                    u.type_id == UnitID.MEDIVAC
                    and any(u.distance_to(th) < 8.5 for th in self.townhalls)
                )
            )
            and (
                u.is_flying
                or u.is_cloaked
                or u.type_id
                in (
                    UnitID.DARKTEMPLAR,
                    UnitID.WIDOWMINE,
                    UnitID.WIDOWMINEBURROWED,
                    UnitID.LURKERMPBURROWED,
                    UnitID.BANELING,
                    UnitID.HELLION,
                    UnitID.HELLIONTANK,
                    UnitID.THOR,
                    UnitID.THORAP,
                )
            )
            and (
                u.can_attack_ground
                or u.type_id
                in (
                    UnitID.ORACLE,
                    UnitID.WIDOWMINE,
                    UnitID.WIDOWMINEBURROWED,
                    UnitID.BANSHEE,
                    UnitID.MEDIVAC,
                )
            )
            and any(u.distance_to(th) < 11.0 for th in self.townhalls)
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
                else (6.5 if raider.type_id == UnitID.MEDIVAC else (7.5 if high_burst else 6.0))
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

    async def on_step(self, iteration: int) -> None:
        await super(PhoenixBot, self).on_step(iteration)

        if self.mediator.get_enemy_expanded:
            self._enemy_has_expanded = True
        if len(self.townhalls.ready) >= 2 and self.supply_workers >= 26:
            self._established_macro = True
        self._maybe_switch_to_defense()
        self._update_detection()
        self._midgame_nat_rescout()
        self._all_in_read: bool = self._enemy_all_in
        # a chosen defensive opening commits us to the anti-all-in posture
        # while the opponent is actually on one base. Release immediately if
        # we scout an enemy expansion (Slenderina / Thssprtssbt took 2-4 bases
        # while Phoenix sat locked in OneBaseDefense until 7:30).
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
            # Split defense vs minor harass: never recall a 60-supply attacking
            # army from the enemy's doorstep because 1 Tempest, Warp Prism,
            # Banshee, or DT poked our outer base (who_protoss 07:48-10:54
            # pulled all 31 Stalkers back 6 times despite a 29.00 trade ratio).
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
                forces = attackers
                forces_supply = self.get_total_supply(forces)
            else:
                # Multi-base harass split: when enemy raiders simultaneously hit
                # 2+ distinct ready bases (e.g. 2-Port Cloaked Banshees hitting
                # Main & Natural in who/yenniku), split defenders across bases
                # instead of marching 100% of our army back and forth.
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
                                self.calculate_supply_cost(u.type_id)
                                for u in us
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
                                any(
                                    obs.distance_to(u) < 12.0
                                    for obs in observers
                                )
                                for u in unrev_th
                            )
                        ):
                            near_obs = (
                                observers.closest_to(primary)
                                if observers
                                else None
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
                    return

                # Single-front full defense: never stand underneath unrevealed
                # Cloaked Banshees / DTs / Lurkers while our Observer is still
                # flying in from the Robo. Pull back to merge with our Observer
                # first, then step in together with detection.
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
                    near_obs = (
                        observers.closest_to(threat) if observers else None
                    )
                    if (
                        near_obs is not None
                        and near_obs.distance_to(ref_th) <= 18.0
                    ):
                        merge_pt = (
                            self._ground_engage_pos(
                                near_obs.position, ref_th, 4.5
                            )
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
                        if u.has_buff(
                            BuffId.RAVENSHREDDERMISSILEARMORREDUCTION
                        )
                    )
                    >= max(4, int(0.35 * len(forces)))
                ):
                    target = self.main_base_ramp.top_center
                    hold_pos = self.main_base_ramp.top_center
                else:
                    # Defender's advantage (Rule 7 & 9a): when outnumbered or
                    # roughly even vs a GROUND push, hold at our ramp / Shield
                    # Battery anchor instead of sallying 25-30 tiles into open
                    # field. Never leash at hold_pos against pure flying raiders
                    # or flyers already inside our mineral lines (yenniku/who
                    # froze 18 Stalkers at anchor while Banshees killed Probes).
                    local_enemy = self.enemy_units.filter(
                        lambda u: u.type_id not in COMMON_UNIT_IGNORE_TYPES
                        and u.type_id not in WORKER_TYPES
                        and not u.is_memory
                        and not u.is_hallucination
                        and any(
                            u.distance_to(th) < 35.0 for th in self.townhalls
                        )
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
                return

        # engagement gating: simulate the fight against visible + remembered
        # enemy combat units (ares UnitMemoryManager 30s cache) so 2 Marines
        # poking in front of fogged Siege Tanks / Banshees don't bait a 20-
        # supply army into a 31-supply ambush (MicroMachine 11:00).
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
        fight = None
        if forces and sim_enemy_army:
            fight = self.mediator.can_win_fight(
                own_units=forces,
                enemy_units=sim_enemy_army,
                workers_do_no_damage=True,
            )

        # Anti-Armor Missile (-3 armor for 15s): never stand and trade into
        # Stimmed Bio / Auto-Turrets while orange-debuffed (VeTerran 09:00
        # lost 10 of 14 Stalkers). Pull back with fighting retreat until clear.
        shredded_cnt = sum(
            1
            for u in forces
            if u.has_buff(BuffId.RAVENSHREDDERMISSILEARMORREDUCTION)
        )
        army_shredded = bool(forces) and shredded_cnt >= max(
            4, int(0.35 * len(forces))
        )

        # Blind-push protection (MicroMachine 09:30-10:00 lost 3 Stalkers + 1
        # Immortal to 3 Cloaked Banshees for 0 damage while Observer lagged):
        # never push deeper while unrevealed cloaked/burrowed combat units are
        # actively hitting our spearhead with 0 Observers in detection range.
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

        # Siege-Tank engagement discipline: ares's 1D combat sim underestimates
        # Siege Tank splash & 13-tile siege range. Never launch an offensive
        # push into 2+ Siege Tanks with a small pure-Stalker army; stage until
        # we have Charge Zealots, 3+ Robo power units (Immortals/Colossi), or a
        # full mid-game deathball (>=44 supply). Home defense is unaffected.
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
            < 1.35 * (max(sim_enemy_supply, vis_enemy_supply) + target_static_sup)
        )
        fortified_abort = (
            target_static_sup >= 6.0
            and not bypass_static
            and forces_supply < 0.95 * (vis_enemy_supply + target_static_sup)
        )

        # Lanchester deathball scaling: attacking at 23 supply is right on 2
        # bases, but streaming 25-35 supply waves on 3-4 bases into entrenched
        # Siege Tanks / Thors / Ravens / Battlecruisers / Lurkers loses every
        # wave at 0.10-0.30 trade (VeTerran 15:00-17:30, MicroMachine 12:30).
        # Stage a full wave on 3+ bases against expanded opponents, and always
        # attack once near max supply (>=180).
        effective_attack_supply = self._attack_at_supply
        effective_regroup_supply = self._regroup_below_supply
        if self._enemy_has_expanded and self.supply_used < 180:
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
                or (blind_to_cloak and forces_supply < self._pressure_valve_supply)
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
                # pressure valve: near max supply nothing is gained by waiting -
                # attack even into a predicted loss rather than starve at home
                or forces_supply >= self._pressure_valve_supply
            )
        ):
            # vs a one-base all-in, hold home-field advantage (wall +
            # batteries) until we've actually won the hold, then punish
            if not self._all_in_read or self._won_the_hold():
                self._commenced_attack = True

        self._micro_observers(all_forces)
        if self._commenced_attack:
            self._micro(forces, target=atk_pos)
        else:
            # Stage the army at our front-most ready expansion (when on 2+
            # bases outside emergency) so we guard expansions and attack
            # sooner instead of retreating all the way to the main ramp.
            # On 1 base, rally INSIDE the high-ground plateau (towards
            # start_location, not down the ramp towards map_center!).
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
            robo_forces = forces.of_type({UnitID.IMMORTAL, UnitID.COLOSSUS})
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
                # Fighting retreat: shoot pursuing enemies (e.g. fast Cyclones
                # or Battlecruisers) whenever our weapon is off cooldown instead
                # of blind move-commanding 60 tiles home while dying for 0 dmg.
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

    async def on_unit_created(self, unit: Unit) -> None:
        await super(PhoenixBot, self).on_unit_created(unit)
        if unit.type_id == UnitID.OBSERVER:
            return
        if unit.type_id not in WORKER_TYPES:
            self.mediator.assign_role(tag=unit.tag, role=UnitRole.ATTACKING)

    @property
    def attack_target(self) -> Point2:
        if self.enemy_structures:
            # Prefer structures near our bases (active proxy threat) or enemy
            # townhalls (real economy) over orphaned corner proxy structures
            # (MicroMachine's (150,149) proxy Factory pulled half our army 70
            # tiles away from its 3 bases at (149,74)).
            near_home = self.enemy_structures.filter(
                lambda s: any(
                    s.distance_to(th) < 40.0 for th in self.townhalls
                )
            )
            if near_home:
                return cy_closest_to(self.start_location, near_home).position
            enemy_ths = self.enemy_structures.of_type(
                {
                    UnitID.COMMANDCENTER,
                    UnitID.ORBITALCOMMAND,
                    UnitID.PLANETARYFORTRESS,
                    UnitID.NEXUS,
                    UnitID.HATCHERY,
                    UnitID.LAIR,
                    UnitID.HIVE,
                }
            )
            if enemy_ths:
                return cy_closest_to(self.start_location, enemy_ths).position
            return cy_closest_to(
                self.enemy_start_locations[0], self.enemy_structures
            ).position
        elif self.time < 240.0:
            return self.enemy_start_locations[0]
        else:
            # nothing visible: sweep expansion locations
            if self.is_visible(self.current_base_target):
                self.current_base_target = next(self.expansions_generator)
            return self.current_base_target

    def _ground_engage_pos(
        self, flyer_pos: Point2, ref_pos: Point2, max_range: float = 6.8
    ) -> Optional[Point2]:
        """Return a pathable ground tile within `max_range` (center-to-center)
        of `flyer_pos` preferring the same terrain plateau as `ref_pos` so
        Stalkers shoot cliff/mineral-line Banshees/Oracles from inside our base
        instead of routing down the ramp or wedging on unpathable void tiles."""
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
        """Ignore enemy flyers parked out in unreachable void space (>6.8 tiles
        beyond our cliff edge and out of range of all friendly workers/structures),
        which otherwise bait all Stalkers & Observers to one corner (who 04:35)."""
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
        if self._ground_engage_pos(u.position, ref_pos, 6.8 + u.radius * 0.3) is not None:
            return True
        reach = max(u.ground_range, u.air_range, 6.0) + 2.5
        return any(u.distance_to(w) <= reach for w in self.workers) or any(
            u.distance_to(s) <= reach for s in self.structures
        )

    def _home_threat(self) -> Optional[Unit]:
        """Closest enemy combat unit near any of our townhalls or shelling
        our outer structures (range-14 Tempests / Siege Tanks)."""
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
        """True when a real attack (not a 1-Reaper / 1-Banshee harass poke)
        is threatening our bases: >= 6.0 combat supply near our townhalls or
        >= 35% of our own army supply."""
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
        """Enemy combat units or proxy structures near our main."""
        combat = [
            u
            for u in self.enemy_units
            if u.type_id not in WORKER_TYPES
            and u.type_id not in COMMON_UNIT_IGNORE_TYPES
            and not u.is_memory
            and u.distance_to(self.start_location) < 50.0
        ]
        proxy = [
            s
            for s in self.enemy_structures
            if s.distance_to(self.start_location) < 50.0
        ]
        return len(combat) >= 3 or len(proxy) >= 1

    def _intel_rush(self) -> bool:
        """Race-aware early rush detection without ares's permanently latched
        `time < 120 and barracks >= 2` clause, which false-triggered at 01:19
        against 2-Rax macro Terrans (VeTerran-revived) and locked PhoenixBot on
        1 base / 22 probes for 5+ minutes."""
        m = self.mediator
        if (
            m.get_enemy_ling_rushed
            or m.get_enemy_worker_rushed
            or m.get_is_proxy_zealot
            or m.get_enemy_ravager_rush
            or m.get_enemy_roach_rushed
            or m.get_enemy_four_gate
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
        if self._enemy_has_expanded or m.get_enemy_expanded:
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

    def _update_emergency(self) -> None:
        """Rush defense mode: abort the opening, stop spending on greed."""
        intel_rush: bool = self._intel_rush()
        # Two triggers: an EARLY rush (proximity / intel, <5min) OR a
        # mid-game ONE-BASE ALL-IN (_all_in_read, 3:30-11min). The latter
        # was the gap: one-base timings (ZEALOCALYPSE, OneBaseStalkerBot)
        # hit at 6-10min - past the early window - and out-produced us 2-4x
        # while we kept our economic opening. Both now abort the build and
        # drop into lockdown (pump army + batteries, no expand/greed).
        early_rush = (intel_rush or self._early_aggression_seen()) and (
            self.time < EARLY_THREAT_UNTIL
        )
        # a WON hold ends the lockdown - and blocks re-entry while we stay
        # clearly ahead. The all-in read alone kept emergency alive until
        # ~12:00 vs early-pressure opponents, and the lockdown's costs (28-
        # worker cap, zealot-heavy comp, no robo/upgrades) are what lost the
        # DemsTossV2-style grinds: we sat on 28 workers making zealots while
        # they macroed to 80 probes and teched immortals.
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
        if self._won_the_hold() or (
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
        ) or (
            self.time >= 240.0
            and len(self.townhalls.ready) >= 2
            and self._enemy_has_expanded
            and army_supply >= 8.0
            and not self._serious_home_threat()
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
                # abort an ECONOMIC opening to react - but NOT the OneBaseDefense
                # opening, which IS the response and must be allowed to run (its
                # wall + 4 gates + gas + cyber ARE our defense). Aborting it at
                # t=0 left us at 22 supply / 0 army - it completed instantly.
                if (not self.build_order_runner.build_completed
                        and not self._defense_opening):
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

    def _desired_bases(self, army_supply: float) -> int:
        """Healthy target Nexus count based on game clock, worker saturation,
        and army safety (Rule 4: Expand). Used to reserve 400 minerals ahead
        of SpawnController so WarpGates don't starve expansions forever."""
        target = 1
        if self.time >= 160.0 or self.supply_workers >= 18:
            target = 2
        gates_total = (
            self.structures(UnitID.GATEWAY).amount
            + self.structures(UnitID.WARPGATE).amount
            + self.already_pending(UnitID.GATEWAY)
        )
        if gates_total >= 3 and (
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
        # Replace mined-out bases (< 4 mineral patches left) once saturated so
        # 3-base games never stall at 44 active mining spots past 09:00.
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

    def _train_observers(self, urgent_only: bool = False) -> tuple[int, int]:
        """Train Observers from ready idle Robotics Facilities.

        Returns exact `(reserve_m, reserve_g)` needed for Observer #1 (`(25, 75)`)
        when urgent_only=True so unified macro budgeting protects its gas.
        """
        robos = self.structures(UnitID.ROBOTICSFACILITY).ready
        if not robos:
            return (0, 0)
        army_supply = self.supply_used - self.supply_workers
        if self._need_detection:
            want_obs = 3 if (len(robos) >= 2 and army_supply >= 28.0) else 2
        else:
            want_obs = 1 if (self.time >= 195.0 or self._emergency) else 0
        if urgent_only:
            imm_now = self.units(UnitID.IMMORTAL).amount + self.already_pending(
                UnitID.IMMORTAL
            )
            armored_now = self._enemy_armored_light_supply()[0]
            urgent_cap = (
                2
                if (
                    self._need_detection
                    and (imm_now >= 1 or armored_now < 8.0)
                )
                else 1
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
        if self.can_afford(UnitID.OBSERVER) and self.supply_left >= 1:
            idle_robos.first.train(UnitID.OBSERVER)
            return (0, 0)
        if (
            self.supply_left >= 1
            and obs_total == 0
            and (self._need_detection or self.vespene >= 35)
        ):
            return (25, 75)
        return (0, 0)

    def _train_robo_units(self, comp: dict[UnitID, dict]) -> tuple[int, int]:
        """Train Colossi / Immortals directly from idle Robotics Facilities
        ahead of SpawnController, returning exact `(reserve_m, reserve_g)`
        when briefly holding resources for the next Robo unit."""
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
        """Train Tempests (once Fleet Beacon is ready vs Capital Air) or Void
        Rays directly from idle Stargates when CAPITAL_AIR_COMP is active."""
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

    def _micro_observers(self, forces: Units) -> None:
        """Keep Observers covering cloaked/burrowed threats, periodically
        checking the enemy natural while still on a 1-base read, or escorting
        the main army just behind the front line so they aren't sniped."""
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

        # Anchor escort Observer to the supported attacking spearhead rather than
        # a single suicidal straggler or forces.center, and cover retreating
        # Immortals/Colossi when cloaked/burrowed units pursue (MicroMachine 08:35).
        if forces and self._commenced_attack:
            supported = [
                f
                for f in forces
                if sum(1 for a in forces if a.distance_to(f) < 9.0) >= 3
            ]
            pool = Units(supported, self) if supported else forces
            army_center: Point2 = cy_closest_to(self.attack_target, pool).position
        elif forces:
            robo_f = forces.of_type({UnitID.IMMORTAL, UnitID.COLOSSUS})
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

        # Assign distinct Observers to distinct home_hidden clusters (Main vs
        # Natural Banshees/DTs) BEFORE army_hidden so both Observers never stack
        # on one corner while a second Banshee wipes out our Natural (who).
        home_assign: dict[int, Unit] = {}
        if home_hidden:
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
            if uncovered and obs_pool and (
                not self._commenced_attack or len(observers) >= 3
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
        ready_ths_exposed = sorted(
            self.townhalls.ready,
            key=lambda th: th.distance_to(self.start_location),
            reverse=True,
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
            if obs.tag in home_assign:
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
                # Spread home Observers across exposed -> inner bases so Main &
                # Natural each have instant detection against 2-Port Banshees/DTs.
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
                dest = army_center.towards(
                    self.start_location, 7.5 if near_army_aa else 3.5
                )
            elif ready_ths_exposed:
                dest = ready_ths_exposed[0].position
            else:
                dest = army_center
            if obs.distance_to(dest) > 2.0:
                obs.move(dest)

    def _repair_unpowered_building_targets(self, prod_base: Point2) -> None:
        """Protect in-transit BuildingManager orders from two ares pitfalls:
        1. Unpowered fallback tiles (within_psionic_matrix=False on retry),
           which stranded Forge & Twilight builders for 120s in who_protoss.
        2. Shelled outer-expansion tiles: when a builder Probe dies en route to
           a natural/3rd site under Siege Tank / Banshee / army fire, ares
           re-selects the next closest Probe every 2s in a conga line of death
           (14 Probes lost 05:29-05:51 in MicroMachine). Relocate tech/prod
           orders to prod_base or cancel the unsafe outer dispatch."""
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
        # build-order watchdog: if the ares build runner has stalled (an
        # opening step denied, build_completed stuck False past a healthy
        # opening), force the handoff so the full macro stack - AutoSupply,
        # BuildWorkers, ProductionController, ExpansionController - resumes
        # instead of the near-empty fallback branch. Fires once; guards the
        # macro-freeze losses where we floated 9-12k minerals stuck at ~45
        # supply. Emergency already force-completes on rushes; this covers
        # the non-rush stalls (macro opponents that contest our expansion).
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

        # dynamic gas throttle: our army is mineral-heavy, so when gas is
        # flooding (the Hestia loss floated 5k+) ease workers off gas onto
        # minerals - cuts the waste AND speeds us toward max supply, which
        # mineral income (not gas) gates. Gentle (2, not 1) so it never
        # starves the gas-heavy immortal/colossus comp. Disable vespene_boost
        # (broken in ares for Assimilators when workers_per_gas == 2) and
        # tighten flee thresholds so Probes pull out before Banshee 2-shots.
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
                # rush defense: gateway units + batteries, plus Immortals once
                # an emergency Robo completes vs armored 1-base armies
                # (Stalkers, Marauders, Roaches, Tanks) or Cannon contains.
                # Never build Zealots vs flyers or Photon Cannons once CyberCore
                # is ready.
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
                # one-base all-in inbound: robo tech is too slow to matter,
                # pump gateway army now
                comp = ARMY_COMP
            else:
                # reactive robo composition vs the scouted enemy army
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

            # Check whether a critical 3x3 tech/detection building is needed so
            # we can use non-production 3x3 slots or build a power Pylon at
            # >=100m instead of deadlocking at <350m (diagnosed from who's
            # ProxyDarkShrine loss where 4 gates + CyberCore filled all 5 main
            # production slots and blocked RoboticsFacility for 3+ minutes).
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

            # Power-grid deadlock breaker (diagnosed from Thssprtssbt & who
            # losses): build a production Pylon whenever all powered 3x3 slots
            # are full and we either float >=350m or urgently need a 3x3 tech
            # structure (>=100m).
            if (
                not self.already_pending(UnitID.PYLON)
                and not self.not_started_but_in_building_tracker(UnitID.PYLON)
                and (
                    (self.minerals >= 350 and not has_prod_3x3)
                    or (need_urgent_3x3 and self.minerals >= 100 and not has_any_3x3)
                )
            ):
                macro_plan.add(
                    BuildStructure(
                        base_location=prod_base,
                        structure_id=UnitID.PYLON,
                        production=True,
                    )
                )

            # Unified priority budget allocator: compute exact (reserve_m, reserve_g)
            # across Detection -> Power Units -> Expansion -> Core Tech -> Gateways
            # instead of 9 overlapping saving_for_* flags stalling Probes/Nexuses/Robos.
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

            # Tier 1a: Rebuild CyberneticsCore immediately at a live base if lost
            # or if an early emergency aborted SafeExpand before CyberCore started.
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

            # Tier 1b: Build Robotics Facility immediately when cloak/burrow is
            # scouted (include walking builder margin since SC2 deducts on placement).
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
                            (home_threat_pos is None and static_contain_sup == 0.0)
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
                    (hold_cyber_m and self.minerals < 175 and self.workers.amount >= 14)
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
                    if gates + pending_gates < target_gates and pending_gates < 2:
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
                # Rule 1: Never stop producing workers during Robo/Stargate unit
                # saves; pre-build 6 transfer Probes on 3+ bases past 07:00 so
                # Base #4 saturates immediately on completion (fixes mini-puck 66-cap).
                if not (
                    self._serious_home_threat() and self.supply_workers >= 36
                ):
                    worker_target = min(
                        80,
                        22 * len(self.townhalls)
                        + (
                            6
                            if (len(self.townhalls) >= 3 and self.time >= 420.0)
                            else 0
                        ),
                    )
                    macro_plan.add(BuildWorkers(to_count=worker_target))

                # Tier 3: Scheduled expansion reservation ahead of Gateways.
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

                # Tier 4: Core tech structures & critical upgrades.
                if (
                    (not need_expand or urgent_tech)
                    and not self._all_in_read
                    and (not self._serious_home_threat() or army_supply >= 16.0)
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

                    # Decoupled TwilightCouncil (04:20+): never let RoboBay or
                    # Stargate elif branches delay Blink -> Charge to 09:25+.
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

                    # Gas-floating 2nd/3rd RoboticsFacility reservation: placing
                    # Robo #2 only after SpawnController starved minerals every
                    # warp-in cycle and stranded us on 1 Robo with 600-866 gas
                    # (DemsToss, Mr.Moustache, MicroMachine).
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

                # Tier 5: Saturation-driven Gateway floor (Rule 6).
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

                # Upgrades ahead of SpawnController once higher-priority
                # reservations are satisfied.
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

                # Gateway warp-ins: spend surplus minerals/gas above (reserve_m, reserve_g),
                # and allow mineral-only Chargelot warp-ins whenever free_m >= 100 even
                # while holding gas for Colossi/Immortals/Upgrades.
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
                    spawn_comp = comp

                if (reserve_m == 0 and reserve_g == 0) or (
                    free_m >= 125 and free_g >= 50
                ):
                    macro_plan.add(SpawnController(spawn_comp))
                elif (
                    free_m >= 275
                    and UnitID.ZEALOT in spawn_comp
                    and (
                        (
                            free_m >= 600
                            and len(
                                self.mediator.get_enemy_army_dict[
                                    UnitID.COLOSSUS
                                ]
                            )
                            < 2
                        )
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

                # Bank-driven Gateway / Robo / Stargate scaling on free resources.
                if free_m >= 350:
                    gates = (
                        self.structures(UnitID.GATEWAY).amount
                        + self.structures(UnitID.WARPGATE).amount
                    )
                    pending_gates = self.already_pending(UnitID.GATEWAY)
                    per_base = (
                        3 * len(self.townhalls)
                        if army_supply >= 36.0
                        else 2 * len(self.townhalls) + 1
                    )
                    target_gates = min(14, max(4, per_base))
                    if gates + pending_gates < target_gates and pending_gates < 2:
                        macro_plan.add(
                            BuildStructure(
                                base_location=prod_base,
                                structure_id=UnitID.GATEWAY,
                                production=has_prod_3x3,
                            )
                        )

                early_gate_priority = (
                    bool(self.structures(UnitID.GATEWAY).ready.idle)
                    and army_supply < 12.0
                    and self.minerals < 225
                )
                if (
                    not early_gate_priority
                    and free_m >= 100
                    and not self._home_threat()
                ):
                    enemy_dict = self.mediator.get_enemy_army_dict
                    want_base_cannon = bool(
                        self.structures(UnitID.FORGE).ready
                    ) and (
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
        (detection or 1-base standoff) when all precalculated ares 3x3 slots
        at prod_base are occupied (who ProxyDarkShrine 4-gate main fill)."""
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
        """Start Warp Gate research as soon as Cybernetics Core completes
        (~1:55 instead of waiting until 5:00 in UpgradeController, and even
        during OneBaseDefense/emergency where UpgradeController is off).
        50m/50g cuts Stalker cycle time from 30s to 23s (+30% throughput)."""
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
        """Start Extended Thermal Lance (+2 Colossus range, 7 -> 9) as soon as
        Robotics Bay completes instead of queuing it behind +3/+3 Forge
        upgrades in DESIRED_UPGRADES."""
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
        """Keep already-constructed Twilight Council and Forges researching
        continuously (Rule 10) even when UpgradeController is temporarily gated
        by expansion reservations or mid-fight supply dips (MicroMachine had
        Forge + Twilight ready at 07:46 with 800 gas but 0 Blink / 0 +1 at
        12:00)."""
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
        """Spend Nexus Chrono Boost energy across key bottlenecks instead of
        capping at 200 energy once Gateways become WarpGates."""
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
        robo_units: Units = forces.of_type({UnitID.COLOSSUS, UnitID.IMMORTAL})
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
            # Never pick an undetected cloaked/burrowed unit as enemy_target
            # (cy_attack_ready is always False, which previously caused
            # StutterUnitBack to retreat 24 Stalkers across the map from 1 DT).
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
                # Prismatic Alignment Void Ray peel-back (Arpy / sharpy losses):
                # kite out of the +6-vs-Armored beam in open field, EXCEPT when
                # defending inside our own base/structures, backed by a charged
                # Shield Battery, or outnumbering Void Rays >=3:1 with Stalkers
                # (running into base corners let 1 Void Ray kill CyberCore & 10
                # Stalkers for 0 shots in who).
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

                # shoot whatever is already in range (attackable units first);
                # focus-fire the single lowest-HP capital air ship in range so
                # Stalkers delete Battlecruisers/Carriers before they escape or
                # Tactical Jump to repair (MicroMachine 10:00: 18 Stalkers lost
                # for 0 BC kills while spreading damage).
                in_range_unit = False
                if in_attack_range := cy_in_attack_range(unit, attackable_units):
                    in_range_unit = True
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

                # Never pick an enemy unit our weapon cannot hit, and check
                # _ground_engage_pos for flyers so Stalkers walk up to mineral
                # lines / cliff edges to kill Banshees/Oracles while ignoring
                # unreachable flyers deep in void space.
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
                    if caps_reachable:
                        enemy_target: Unit = min(
                            caps_reachable, key=lambda u: u.health + u.shield
                        )
                    elif raiders_reachable:
                        enemy_target = min(
                            raiders_reachable, key=lambda u: u.health + u.shield
                        )
                    else:
                        enemy_target = cy_pick_enemy_target(reachable_units)
                elif structures_close:
                    enemy_target = cy_pick_enemy_target(structures_close)
                else:
                    # Only unattackable flyers, unrevealed cloaked threats, or
                    # out-of-range static-covered enemies remain: pull back out
                    # of outside Cannon/Bunker range or air harass.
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
                # Ramp-hold leash (Thssprtssbt loss): never march down our own
                # main ramp 1-by-1 into a larger GROUND army camping the low
                # ground. Flying enemies ignore terrain height.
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
                    # Zealots are melee: close in and fight, EXCEPT never charge
                    # into unrevealed burrowed Lurkers (10-tile spine range)
                    # while blind (Snow 81 Lurker kills).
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
                    # Blink-back damaged, Anti-Armor debuffed, or Cyclone
                    # Lock-On targeted Stalker to break the 15-tile tether.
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
                    # Offensive Blink-forward onto long-range siege units
                    # (Tempests / Sieged Tanks / Brood Lords / Warp Prisms)
                    # when unguarded or supported by a larger local force.
                    maneuver.add(
                        UseAbility(
                            AbilityId.EFFECT_BLINK_STALKER,
                            unit,
                            blink_pos,
                        )
                    )
                    self._blinked_at[unit.tag] = self.time
                elif is_locked_on:
                    # Cyclone Lock-On tether is 15 tiles; KeepUnitSafe stops
                    # at ~7.5 tiles (still inside tether!). Retreat directly
                    # away from the Cyclone / toward home to break Lock-On.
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
                    # Walk back when hull is taking damage or -3 armor debuffed.
                    maneuver.add(KeepUnitSafe(unit=unit, grid=grid))
                else:
                    # Ranged stutter: ONLY step back on cooldown when already in
                    # weapon range AND enemy doesn't outrange us. Previously
                    # calling StutterUnitBack when out of range ran Stalkers
                    # backwards from melee units, and kiting away from range-14
                    # Tempests let them kite out of range 6 forever.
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
                        # Enemy is across a cliff/ramp: path up the ramp on
                        # clean_grid instead of straight-line cliff wedging.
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
                # Deathball cohesion: keep fast Stalkers/Zealots screened in
                # front of our slower Colossi/Immortals (and escort Observer vs
                # confirmed cloak/burrow threats) while marching so the screen
                # doesn't arrive 10s early blind or piecemeal.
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
                    and unit.type_id in (UnitID.IMMORTAL, UnitID.COLOSSUS)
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
