"""Pure-Python multi-step simulation tests for SparringController & CLI integration."""

from __future__ import annotations

import asyncio
import json
import math
import subprocess
import sys
import unittest
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from types import SimpleNamespace
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from sparring.engine import SC2Ids, SparringController, load_strategy


# ---------------------------------------------------------------------------
# Lightweight python-sc2 mocks
# ---------------------------------------------------------------------------


class _UnitTypeId(Enum):
    # Protoss
    NEXUS = "NEXUS"
    PYLON = "PYLON"
    ASSIMILATOR = "ASSIMILATOR"
    GATEWAY = "GATEWAY"
    WARPGATE = "WARPGATE"
    CYBERNETICSCORE = "CYBERNETICSCORE"
    TWILIGHTCOUNCIL = "TWILIGHTCOUNCIL"
    ROBOTICSFACILITY = "ROBOTICSFACILITY"
    ROBOTICSBAY = "ROBOTICSBAY"
    STARGATE = "STARGATE"
    FORGE = "FORGE"
    PROBE = "PROBE"
    ZEALOT = "ZEALOT"
    STALKER = "STALKER"
    IMMORTAL = "IMMORTAL"
    COLOSSUS = "COLOSSUS"
    VOIDRAY = "VOIDRAY"
    # Terran
    COMMANDCENTER = "COMMANDCENTER"
    ORBITALCOMMAND = "ORBITALCOMMAND"
    SUPPLYDEPOT = "SUPPLYDEPOT"
    SUPPLYDEPOTLOWERED = "SUPPLYDEPOTLOWERED"
    REFINERY = "REFINERY"
    BARRACKS = "BARRACKS"
    BARRACKSTECHLAB = "BARRACKSTECHLAB"
    BARRACKSREACTOR = "BARRACKSREACTOR"
    BUNKER = "BUNKER"
    FACTORY = "FACTORY"
    FACTORYTECHLAB = "FACTORYTECHLAB"
    FACTORYREACTOR = "FACTORYREACTOR"
    STARPORT = "STARPORT"
    STARPORTTECHLAB = "STARPORTTECHLAB"
    STARPORTREACTOR = "STARPORTREACTOR"
    ENGINEERINGBAY = "ENGINEERINGBAY"
    ARMORY = "ARMORY"
    SCV = "SCV"
    MARINE = "MARINE"
    MARAUDER = "MARAUDER"
    MEDIVAC = "MEDIVAC"
    SIEGETANK = "SIEGETANK"
    SIEGETANKSIEGED = "SIEGETANKSIEGED"
    LIBERATOR = "LIBERATOR"
    LIBERATORAG = "LIBERATORAG"
    BANSHEE = "BANSHEE"
    HELLION = "HELLION"
    THOR = "THOR"
    # Zerg
    HATCHERY = "HATCHERY"
    LAIR = "LAIR"
    HIVE = "HIVE"
    EXTRACTOR = "EXTRACTOR"
    SPAWNINGPOOL = "SPAWNINGPOOL"
    ROACHWARREN = "ROACHWARREN"
    BANELINGNEST = "BANELINGNEST"
    HYDRALISKDEN = "HYDRALISKDEN"
    EVOLUTIONCHAMBER = "EVOLUTIONCHAMBER"
    LARVA = "LARVA"
    DRONE = "DRONE"
    OVERLORD = "OVERLORD"
    OVERSEER = "OVERSEER"
    QUEEN = "QUEEN"
    ZERGLING = "ZERGLING"
    BANELING = "BANELING"
    ROACH = "ROACH"
    RAVAGER = "RAVAGER"
    HYDRALISK = "HYDRALISK"


class _AbilityId(Enum):
    EFFECT_CHRONOBOOSTENERGYCOST = "EFFECT_CHRONOBOOSTENERGYCOST"
    MORPH_WARPGATE = "MORPH_WARPGATE"
    WARPGATETRAIN_ZEALOT = "WARPGATETRAIN_ZEALOT"
    WARPGATETRAIN_STALKER = "WARPGATETRAIN_STALKER"
    EFFECT_BLINK_STALKER = "EFFECT_BLINK_STALKER"
    EFFECT_VOIDRAYPRISMATICALIGNMENT = "EFFECT_VOIDRAYPRISMATICALIGNMENT"
    UPGRADETOORBITAL_ORBITALCOMMAND = "UPGRADETOORBITAL_ORBITALCOMMAND"
    CALLDOWNMULE_CALLDOWNMULE = "CALLDOWNMULE_CALLDOWNMULE"
    MORPH_SUPPLYDEPOT_LOWER = "MORPH_SUPPLYDEPOT_LOWER"
    BEHAVIOR_CLOAKON_BANSHEE = "BEHAVIOR_CLOAKON_BANSHEE"
    EFFECT_STIM = "EFFECT_STIM"
    SIEGEMODE_SIEGEMODE = "SIEGEMODE_SIEGEMODE"
    UNSIEGE_UNSIEGE = "UNSIEGE_UNSIEGE"
    MORPH_LIBERATORAGMODE = "MORPH_LIBERATORAGMODE"
    MORPH_LIBERATORAAMODE = "MORPH_LIBERATORAAMODE"
    EFFECT_INJECTLARVA = "EFFECT_INJECTLARVA"
    BUILD_CREEPTUMOR_QUEEN = "BUILD_CREEPTUMOR_QUEEN"
    MORPH_OVERSEER = "MORPH_OVERSEER"
    MORPHTOBANELING_BANELING = "MORPHTOBANELING_BANELING"
    MORPHTORAVAGER_RAVAGER = "MORPHTORAVAGER_RAVAGER"
    EFFECT_CORROSIVEBILE = "EFFECT_CORROSIVEBILE"


class _BuffId(Enum):
    CHRONOBOOSTENERGYCOST = "CHRONOBOOSTENERGYCOST"
    BANSHEECLOAK = "BANSHEECLOAK"
    STIMPACK = "STIMPACK"
    QUEENSPAWNLARVATIMER = "QUEENSPAWNLARVATIMER"
    VOIDRAYSWARMDAMAGEBOOST = "VOIDRAYSWARMDAMAGEBOOST"


class _UpgradeId(Enum):
    WARPGATERESEARCH = "WARPGATERESEARCH"
    BLINKTECH = "BLINKTECH"
    BANSHEECLOAK = "BANSHEECLOAK"
    STIMPACK = "STIMPACK"
    SHIELDWALL = "SHIELDWALL"
    PUNISHERGRENADES = "PUNISHERGRENADES"
    ZERGLINGMOVEMENTSPEED = "ZERGLINGMOVEMENTSPEED"
    GLIALRECONSTITUTION = "GLIALRECONSTITUTION"
    CENTRIFICALHOOKS = "CENTRIFICALHOOKS"


IDS = SC2Ids(
    UnitTypeId=_UnitTypeId,
    AbilityId=_AbilityId,
    BuffId=_BuffId,
    UpgradeId=_UpgradeId,
)


class _Point2:
    def __init__(self, coords: tuple[float, float]) -> None:
        self.x = float(coords[0])
        self.y = float(coords[1])

    def distance_to(self, other: Any) -> float:
        p = other.position if hasattr(other, "position") else other
        return math.hypot(self.x - p.x, self.y - p.y)

    def towards(self, other: Any, distance: float) -> "_Point2":
        p = other.position if hasattr(other, "position") else other
        d = self.distance_to(p)
        if d == 0:
            return _Point2((self.x, self.y))
        ratio = distance / d
        return _Point2((self.x + (p.x - self.x) * ratio, self.y + (p.y - self.y) * ratio))


@dataclass
class _MockUnit:
    tag: int
    type_id: _UnitTypeId
    position: _Point2
    is_ready: bool = True
    build_progress: float = 1.0
    is_idle: bool = True
    is_gathering: bool = True
    is_flying: bool = False
    is_cloaked: bool = False
    is_revealed: bool = True
    is_armored: bool = False
    is_powered: bool = True
    energy: float = 0.0
    health: float = 100.0
    health_percentage: float = 1.0
    shield: float = 50.0
    shield_percentage: float = 1.0
    ground_range: float = 5.0
    air_range: float = 5.0
    weapon_cooldown: float = 0.0
    add_on_tag: int = 0
    has_techlab: bool = False
    has_reactor: bool = False
    cargo_left: int = 0
    buffs: set[_BuffId] = field(default_factory=set)
    abilities: set[_AbilityId] = field(default_factory=set)
    orders: list[Any] = field(default_factory=list)
    actions: list[tuple[Any, ...]] = field(default_factory=list)

    def distance_to(self, other: Any) -> float:
        return self.position.distance_to(other)

    def has_buff(self, buff: _BuffId) -> bool:
        return buff in self.buffs

    def train(self, unit_id: _UnitTypeId) -> None:
        self.orders.append(("train", unit_id))
        self.is_idle = False
        self.actions.append(("train", unit_id))

    def build(self, struct_id: _UnitTypeId, pos: _Point2 | None = None) -> None:
        self.actions.append(("build", struct_id, pos))

    def build_gas(self, geyser: Any) -> None:
        self.actions.append(("build_gas", geyser))

    def warp_in(self, unit_id: _UnitTypeId, pos: _Point2) -> None:
        self.actions.append(("warp_in", unit_id, pos))

    def research(self, upg_id: _UpgradeId) -> None:
        self.is_idle = False
        self.actions.append(("research", upg_id))

    def move(self, target: Any) -> None:
        self.actions.append(("move", target))

    def attack(self, target: Any) -> None:
        self.actions.append(("attack", target))

    def smart(self, target: Any, queue: bool = False) -> None:
        self.actions.append(("smart", target, queue) if queue else ("smart", target))

    def gather(self, target: Any) -> None:
        self.actions.append(("gather", target))

    def return_resource(self, target: Any = None) -> None:
        self.actions.append(("return_resource", target))

    def __call__(self, ability: _AbilityId, target: Any = None) -> None:
        self.actions.append(("ability", ability, target))


class _UnitsList(list):
    @property
    def ready(self) -> "_UnitsList":
        return _UnitsList([u for u in self if u.is_ready])

    @property
    def idle(self) -> "_UnitsList":
        return _UnitsList([u for u in self if u.is_idle])


class _MockBot:
    def __init__(self, race_worker: _UnitTypeId, townhall_type: _UnitTypeId) -> None:
        self.start_location = _Point2((20.0, 20.0))
        self.enemy_start_locations = [_Point2((120.0, 120.0))]
        self.game_info = SimpleNamespace(map_center=_Point2((70.0, 70.0)))
        self.main_base_ramp = SimpleNamespace(top_center=_Point2((28.0, 28.0)))
        self.time = 0.0
        self.minerals = 500
        self.vespene = 200
        self.supply_used = 12
        self.supply_cap = 15
        self.supply_left = 3
        self.supply_workers = 12
        self.supply_army = 0
        self.state = SimpleNamespace(upgrades=set())
        self.pending_counts: dict[_UnitTypeId, int] = {}
        self.pending_upgrades: dict[_UpgradeId, float] = {}
        self.built_calls: list[tuple[_UnitTypeId, _Point2]] = []
        self.expands = 0
        self.distributed = 0

        self._next_tag = 100
        self.all_units: list[_MockUnit] = []
        self.all_structures: list[_MockUnit] = [
            _MockUnit(tag=1, type_id=townhall_type, position=self.start_location, energy=50.0)
        ]
        for i in range(12):
            self.all_units.append(
                _MockUnit(tag=10 + i, type_id=race_worker, position=_Point2((21.0 + i * 0.2, 20.0)))
            )
        self.larva_list: list[_MockUnit] = []
        self.enemy_units: list[_MockUnit] = []
        self.enemy_structures: list[_MockUnit] = []
        self.vespene_geyser: list[_MockUnit] = [
            _MockUnit(tag=901, type_id=_UnitTypeId.ASSIMILATOR, position=_Point2((16.0, 24.0))),
            _MockUnit(tag=902, type_id=_UnitTypeId.ASSIMILATOR, position=_Point2((24.0, 16.0))),
        ]
        self.mineral_field: list[_MockUnit] = [
            _MockUnit(tag=950, type_id=_UnitTypeId.PYLON, position=_Point2((15.0, 20.0))),
        ]
        self._worker_type = race_worker
        self._th_family = {
            _UnitTypeId.NEXUS,
            _UnitTypeId.COMMANDCENTER,
            _UnitTypeId.ORBITALCOMMAND,
            _UnitTypeId.HATCHERY,
            _UnitTypeId.LAIR,
            _UnitTypeId.HIVE,
        }
        self._gas_family = {_UnitTypeId.ASSIMILATOR, _UnitTypeId.REFINERY, _UnitTypeId.EXTRACTOR}

    def add_unit(self, tid: _UnitTypeId, pos: _Point2 | None = None, **kwargs: Any) -> _MockUnit:
        self._next_tag += 1
        u = _MockUnit(tag=self._next_tag, type_id=tid, position=pos or _Point2((25.0, 25.0)), **kwargs)
        self.all_units.append(u)
        return u

    def add_structure(self, tid: _UnitTypeId, pos: _Point2 | None = None, **kwargs: Any) -> _MockUnit:
        self._next_tag += 1
        s = _MockUnit(tag=self._next_tag, type_id=tid, position=pos or _Point2((24.0, 24.0)), **kwargs)
        self.all_structures.append(s)
        return s

    @property
    def units(self) -> _UnitsList:
        return _UnitsList(self.all_units)

    @property
    def workers(self) -> _UnitsList:
        return _UnitsList([u for u in self.all_units if u.type_id == self._worker_type])

    @property
    def larva(self) -> _UnitsList:
        return _UnitsList(self.larva_list)

    @property
    def townhalls(self) -> _UnitsList:
        return _UnitsList([s for s in self.all_structures if s.type_id in self._th_family])

    @property
    def gas_buildings(self) -> _UnitsList:
        return _UnitsList([s for s in self.all_structures if s.type_id in self._gas_family])

    def structures(self, tid: _UnitTypeId | None = None) -> _UnitsList:
        if tid is None:
            return _UnitsList(self.all_structures)
        return _UnitsList([s for s in self.all_structures if s.type_id == tid])

    @property
    def structures_prop(self) -> _UnitsList:
        return _UnitsList(self.all_structures)

    def can_afford(self, item: Any) -> bool:
        return self.minerals >= 50 and (
            self.vespene >= 0
        )

    def already_pending(self, item: _UnitTypeId) -> int:
        return self.pending_counts.get(item, 0)

    def already_pending_upgrade(self, upg: _UpgradeId) -> float:
        if upg in self.state.upgrades:
            return 1.0
        return self.pending_upgrades.get(upg, 0.0)

    async def distribute_workers(self) -> None:
        self.distributed += 1

    async def expand_now(self) -> None:
        self.expands += 1
        self.add_structure(self.townhalls[0].type_id, pos=_Point2((36.0, 36.0)))

    async def find_placement(self, tid: _UnitTypeId, near: _Point2, max_distance: int = 10) -> _Point2:
        return _Point2((near.x + 1.0, near.y))

    async def build(self, tid: _UnitTypeId, near: _Point2) -> None:
        self.built_calls.append((tid, near))
        self.add_structure(tid, pos=near, is_ready=True, build_progress=1.0)

    def select_build_worker(self, pos: _Point2) -> _MockUnit | None:
        return self.workers[0] if self.workers else None


class _MockBotAttrStructures(_MockBot):
    """Variant matching python-sc2 where bot.structures is both iterable AND callable."""

    class _CallableStructures(_UnitsList):
        def __call__(self, tid: _UnitTypeId) -> _UnitsList:
            return _UnitsList([s for s in self if s.type_id == tid])

    @property
    def structures(self) -> "_MockBotAttrStructures._CallableStructures":  # type: ignore[override]
        return self._CallableStructures(self.all_structures)


class TestExecutorSimulations(unittest.TestCase):
    def test_protoss_proxy_4gate_blocks_workers_and_floods(self) -> None:
        cfg = load_strategy("protoss_proxy_4gate")
        ctrl = SparringController(cfg, ids=IDS)
        bot = _MockBotAttrStructures(_UnitTypeId.PROBE, _UnitTypeId.NEXUS)
        bot.minerals = 1000
        ctrl.on_start(bot)

        # First step: proxy builder walks toward proxy location (no probes trained yet!)
        asyncio.run(ctrl.on_step(bot, 0))
        nexus = bot.townhalls[0]
        self.assertFalse(any(a[0] == "train" for a in nexus.actions))
        self.assertTrue(any(a[0] == "move" for w in bot.workers for a in w.actions))

        # Place proxy pylon and 4 proxy gateways -> opening completes -> probes & zealots start
        ctrl.completed_steps.clear()
        proxy = ctrl.proxy_pos
        bot.add_structure(_UnitTypeId.PYLON, pos=proxy)
        for i in range(4):
            bot.add_structure(_UnitTypeId.GATEWAY, pos=_Point2((proxy.x + i * 0.5, proxy.y)))
        for _ in range(4):
            bot.add_unit(_UnitTypeId.ZEALOT, pos=proxy)
        bot.supply_left = 10
        asyncio.run(ctrl.on_step(bot, 10))
        self.assertTrue(ctrl.opening_done)
        self.assertTrue(any(a[0] == "train" and a[1] == _UnitTypeId.PROBE for a in nexus.actions))
        self.assertTrue(any(a[0] == "attack" for u in bot.units if u.type_id == _UnitTypeId.ZEALOT for a in u.actions))
        # On the next step, the now-busy gateway/nexus receives Chrono Boost
        asyncio.run(ctrl.on_step(bot, 11))
        self.assertTrue(any(a[0] == "ability" and a[1] == _AbilityId.EFFECT_CHRONOBOOSTENERGYCOST for a in nexus.actions))

    def test_protoss_blink_timing_warpgate_and_blink_back(self) -> None:
        cfg = load_strategy("protoss_blink_timing")
        ctrl = SparringController(cfg, ids=IDS)
        bot = _MockBotAttrStructures(_UnitTypeId.PROBE, _UnitTypeId.NEXUS)
        ctrl.on_start(bot)

        bot.add_structure(_UnitTypeId.PYLON, pos=_Point2((24.0, 24.0)))
        bot.add_structure(_UnitTypeId.CYBERNETICSCORE)
        bot.add_structure(_UnitTypeId.TWILIGHTCOUNCIL)
        wg = bot.add_structure(
            _UnitTypeId.WARPGATE,
            abilities={_AbilityId.WARPGATETRAIN_STALKER},
        )
        bot.state.upgrades.add(_UpgradeId.WARPGATERESEARCH)
        bot.state.upgrades.add(_UpgradeId.BLINKTECH)
        bot.time = 300.0
        bot.supply_left = 10
        # 8 Stalkers -> Blink phase + attack trigger active; low-shield stalker blinks back
        stalkers = [
            bot.add_unit(_UnitTypeId.STALKER, pos=_Point2((60.0, 60.0)), shield_percentage=0.9)
            for _ in range(7)
        ]
        low_stalker = bot.add_unit(_UnitTypeId.STALKER, pos=_Point2((60.0, 60.0)), shield_percentage=0.1)
        bot.enemy_units.append(_MockUnit(tag=500, type_id=_UnitTypeId.MARINE, position=_Point2((64.0, 60.0))))

        asyncio.run(ctrl.on_step(bot, 1))
        self.assertEqual(ctrl.current_phase_idx, 0)
        self.assertTrue(any(a[0] == "warp_in" and a[1] == _UnitTypeId.STALKER for a in wg.actions))
        self.assertTrue(
            any(a[0] == "ability" and a[1] == _AbilityId.EFFECT_BLINK_STALKER for a in low_stalker.actions)
        )
        self.assertTrue(any(a[0] == "attack" for a in stalkers[0].actions))

    def test_terran_cloaked_banshee_wait_then_cloak_workers(self) -> None:
        cfg = load_strategy("terran_cloaked_banshee")
        ctrl = SparringController(cfg, ids=IDS)
        bot = _MockBotAttrStructures(_UnitTypeId.SCV, _UnitTypeId.COMMANDCENTER)
        ctrl.on_start(bot)

        bot.add_structure(_UnitTypeId.SUPPLYDEPOT)
        bot.add_structure(_UnitTypeId.BARRACKS)
        bunker = bot.add_structure(_UnitTypeId.BUNKER, pos=_Point2((28.0, 28.0)), cargo_left=4)
        marine = bot.add_unit(_UnitTypeId.MARINE, pos=_Point2((27.0, 28.0)))
        banshee = bot.add_unit(
            _UnitTypeId.BANSHEE, pos=_Point2((112.0, 112.0)), energy=50.0, is_flying=True
        )
        enemy_probe = _MockUnit(tag=700, type_id=_UnitTypeId.PROBE, position=_Point2((118.0, 118.0)))
        bot.enemy_units.append(enemy_probe)

        # Before BANSHEECLOAK completes -> banshee pulls back toward wait_rally; marine loads bunker
        asyncio.run(ctrl.on_step(bot, 1))
        self.assertTrue(any(a[0] == "smart" and a[1] == bunker for a in marine.actions))
        self.assertTrue(any(a[0] == "move" for a in banshee.actions))
        self.assertFalse(ctrl.tactical.harass_active["cloaked_banshee_wing"])

        # After BANSHEECLOAK completes -> banshee cloaks and targets enemy worker
        banshee.actions.clear()
        bot.state.upgrades.add(_UpgradeId.BANSHEECLOAK)
        asyncio.run(ctrl.on_step(bot, 2))
        self.assertTrue(ctrl.tactical.harass_active["cloaked_banshee_wing"])
        self.assertTrue(
            any(a[0] == "ability" and a[1] == _AbilityId.BEHAVIOR_CLOAKON_BANSHEE for a in banshee.actions)
        )
        self.assertTrue(any(a[0] == "attack" and a[1] == enemy_probe for a in banshee.actions))

    def test_terran_tank_lib_reactor_and_siege_micro(self) -> None:
        cfg = load_strategy("terran_tank_lib_push")
        ctrl = SparringController(cfg, ids=IDS)
        bot = _MockBotAttrStructures(_UnitTypeId.SCV, _UnitTypeId.COMMANDCENTER)
        ctrl.on_start(bot)

        bot.add_structure(_UnitTypeId.SUPPLYDEPOT)
        rax = bot.add_structure(_UnitTypeId.BARRACKS, has_reactor=True, add_on_tag=99)
        bot.add_structure(_UnitTypeId.FACTORY, has_techlab=True, add_on_tag=98)
        bot.add_structure(_UnitTypeId.STARPORT)
        bot.supply_left = 20
        bot.time = 290.0  # past 4:45 deadline

        tank = bot.add_unit(_UnitTypeId.SIEGETANK, pos=_Point2((60.0, 60.0)))
        lib = bot.add_unit(_UnitTypeId.LIBERATOR, pos=_Point2((60.0, 60.0)), is_flying=True)
        bot.enemy_units.append(_MockUnit(tag=800, type_id=_UnitTypeId.STALKER, position=_Point2((66.0, 60.0))))

        asyncio.run(ctrl.on_step(bot, 1))
        # Orbital upgrade requested on CommandCenter
        self.assertTrue(
            any(a[0] == "ability" and a[1] == _AbilityId.UPGRADETOORBITAL_ORBITALCOMMAND for a in bot.townhalls[0].actions)
        )
        # Reactor Barracks queues 2 Marines
        marine_trains = [a for a in rax.actions if a[0] == "train" and a[1] == _UnitTypeId.MARINE]
        self.assertEqual(len(marine_trains), 2)
        # Siege tank sieges and liberator zones ground enemy
        self.assertTrue(any(a[0] == "ability" and a[1] == _AbilityId.SIEGEMODE_SIEGEMODE for a in tank.actions))
        self.assertTrue(any(a[0] == "ability" and a[1] == _AbilityId.MORPH_LIBERATORAGMODE for a in lib.actions))

    def test_zerg_12pool_strict_sequence(self) -> None:
        cfg = load_strategy("zerg_12pool_rush")
        ctrl = SparringController(cfg, ids=IDS)
        bot = _MockBotAttrStructures(_UnitTypeId.DRONE, _UnitTypeId.HATCHERY)
        ctrl.on_start(bot)

        bot.larva_list = [_MockUnit(tag=200, type_id=_UnitTypeId.LARVA, position=bot.start_location)]
        # Step 1: 12 drones -> must train 13th drone first (strict sequential)
        asyncio.run(ctrl.on_step(bot, 1))
        self.assertTrue(any(a[0] == "train" and a[1] == _UnitTypeId.DRONE for a in bot.larva_list[0].actions))
        self.assertFalse(ctrl.opening_done)

        # Now 13 drones + spawning pool ready -> opening done, flood lings and attack at 6
        bot.add_unit(_UnitTypeId.DRONE)
        bot.supply_workers = 13
        bot.add_structure(_UnitTypeId.SPAWNINGPOOL)
        bot.larva_list = [
            _MockUnit(tag=201, type_id=_UnitTypeId.LARVA, position=bot.start_location),
            _MockUnit(tag=202, type_id=_UnitTypeId.LARVA, position=bot.start_location),
        ]
        lings = [bot.add_unit(_UnitTypeId.ZERGLING, pos=bot.start_location) for _ in range(6)]
        asyncio.run(ctrl.on_step(bot, 2))
        self.assertTrue(ctrl.opening_done)
        self.assertTrue(
            any(a[0] == "train" and a[1] == _UnitTypeId.ZERGLING for lv in bot.larva_list for a in lv.actions)
        )
        self.assertTrue(all(any(a[0] == "attack" for a in lg.actions) for lg in lings))

    def test_zerg_macro_inject_hysteresis_and_bane_morph(self) -> None:
        cfg = load_strategy("zerg_macro_roach_hydra")
        ctrl = SparringController(cfg, ids=IDS)
        bot = _MockBotAttrStructures(_UnitTypeId.DRONE, _UnitTypeId.HATCHERY)
        ctrl.on_start(bot)

        bot.add_structure(_UnitTypeId.SPAWNINGPOOL)
        bot.add_structure(_UnitTypeId.LAIR)
        bot.add_structure(_UnitTypeId.ROACHWARREN)
        queen = bot.add_unit(_UnitTypeId.QUEEN, pos=_Point2((21.0, 21.0)), energy=50.0)
        bot.supply_army = 68  # >= 64 triggers lair_roach_hydra_remax attack
        roaches = [bot.add_unit(_UnitTypeId.ROACH, pos=_Point2((65.0, 65.0))) for _ in range(4)]

        asyncio.run(ctrl.on_step(bot, 1))
        self.assertEqual(ctrl.current_phase_idx, 0)
        self.assertTrue(any(a[0] == "ability" and a[1] == _AbilityId.EFFECT_INJECTLARVA for a in queen.actions))
        self.assertTrue(ctrl.tactical.attacking)
        self.assertTrue(any(a[0] == "attack" for a in roaches[0].actions))

        # Army drops below retreat_trigger (max_army_supply: 22) -> retreat & re-mass
        roaches[0].actions.clear()
        bot.supply_army = 18
        asyncio.run(ctrl.on_step(bot, 2))
        self.assertFalse(ctrl.tactical.attacking)
        self.assertTrue(any(a[0] == "move" for a in roaches[0].actions))

        # Re-mass back above 64 -> attacks again
        bot.supply_army = 66
        asyncio.run(ctrl.on_step(bot, 3))
        self.assertTrue(ctrl.tactical.attacking)
        self.assertEqual(ctrl.tactical.attack_count, 2)

        # Baneling morphing in zerg_mass_ling_bane
        bane_cfg = load_strategy("zerg_mass_ling_bane")
        bane_ctrl = SparringController(bane_cfg, ids=IDS)
        bbot = _MockBotAttrStructures(_UnitTypeId.DRONE, _UnitTypeId.HATCHERY)
        bane_ctrl.on_start(bbot)
        bbot.add_structure(_UnitTypeId.SPAWNINGPOOL)
        bbot.add_structure(_UnitTypeId.BANELINGNEST)
        bbot.supply_left = 20
        lings = [bbot.add_unit(_UnitTypeId.ZERGLING) for _ in range(14)]
        asyncio.run(bane_ctrl.on_step(bbot, 1))
        self.assertTrue(
            any(
                a[0] == "ability" and a[1] == _AbilityId.MORPHTOBANELING_BANELING
                for lg in lings
                for a in lg.actions
            )
        )

    def test_cli_entrypoints_without_sc2(self) -> None:
        cmds = [
            [sys.executable, "-m", "sparring.engine", "list"],
            [
                sys.executable,
                "-m",
                "sparring.engine",
                "validate",
                "terran_tank_lib_push",
                "--set",
                "economy.target_workers=24",
                "--set",
                "tactics.siege_engage_radius=11.5",
            ],
            [sys.executable, "-m", "sparring.engine", "schema"],
            [sys.executable, "sparring/run.py", "--list-presets"],
            [sys.executable, "sparring/vs_archon.py", "--list-presets"],
            [sys.executable, "sparring/vs_phoenix.py", "--list-presets"],
        ]
        for cmd in cmds:
            proc = subprocess.run(cmd, cwd=str(REPO_ROOT), capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, msg=f"Failed: {cmd}\nstderr={proc.stderr}")

        dump = subprocess.run(
            [
                sys.executable,
                "sparring/run.py",
                "--preset",
                "protoss_proxy_4gate",
                "--set",
                "economy.target_workers=16",
                "--dump-config",
            ],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        self.assertEqual(dump.returncode, 0, msg=dump.stderr)
        data = json.loads(dump.stdout)
        self.assertEqual(data["economy"]["target_workers"], 16)

        legacy_dump = subprocess.run(
            [sys.executable, "sparring/run.py", "--bot", "fourgate", "--dump-config"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
        )
        self.assertEqual(legacy_dump.returncode, 0, msg=legacy_dump.stderr)
        legacy_data = json.loads(legacy_dump.stdout)
        self.assertEqual(legacy_data["name"], "protoss_proxy_4gate")

    def test_regression_train_workers_respects_pending(self) -> None:
        cfg = load_strategy("zerg_12pool_rush")  # target_workers = 14
        ctrl = SparringController(cfg, ids=IDS)
        bot = _MockBotAttrStructures(_UnitTypeId.DRONE, _UnitTypeId.HATCHERY)
        ctrl.on_start(bot)
        ctrl.opening_done = True
        ctrl.completed_steps = {0, 1}
        bot.add_structure(_UnitTypeId.SPAWNINGPOOL)
        bot.supply_workers = 12
        bot.pending_counts[_UnitTypeId.DRONE] = 2  # 12 live + 2 pending == 14 target
        bot.supply_left = 10
        bot.larva_list = [_MockUnit(tag=301, type_id=_UnitTypeId.LARVA, position=bot.start_location)]
        snap = ctrl.build_snapshot(bot)
        ctrl._train_workers(bot, cfg.economy, snap, blocked=False)
        self.assertFalse(any(a[0] == "train" and a[1] == _UnitTypeId.DRONE for a in bot.larva_list[0].actions))

        # With only 1 pending (13 total), train exactly 1 Drone across 3 available larva
        bot.pending_counts[_UnitTypeId.DRONE] = 1
        bot.larva_list = [
            _MockUnit(tag=301 + i, type_id=_UnitTypeId.LARVA, position=bot.start_location)
            for i in range(3)
        ]
        ctrl._train_workers(bot, cfg.economy, snap, blocked=False)
        drone_trains = [
            a for lv in bot.larva_list for a in lv.actions if a[0] == "train" and a[1] == _UnitTypeId.DRONE
        ]
        self.assertEqual(len(drone_trains), 1)

    def test_regression_produce_army_budget_and_batch_size(self) -> None:
        # Zergling batch_size=2 with max_count=8 and 6 alive -> train at most 1 batch (not 2+)
        z_cfg = load_strategy("zerg_roach_ravager_timing")
        z_ctrl = SparringController(z_cfg, ids=IDS)
        zbot = _MockBotAttrStructures(_UnitTypeId.DRONE, _UnitTypeId.HATCHERY)
        z_ctrl.on_start(zbot)
        zbot.add_structure(_UnitTypeId.SPAWNINGPOOL)
        zbot.minerals = 1000
        zbot.vespene = 0
        zbot.supply_left = 20
        for _ in range(6):
            zbot.add_unit(_UnitTypeId.ZERGLING)
        zbot.larva_list = [
            _MockUnit(tag=400 + i, type_id=_UnitTypeId.LARVA, position=zbot.start_location)
            for i in range(5)
        ]
        snap = z_ctrl.build_snapshot(zbot)
        asyncio.run(z_ctrl._produce_army(zbot, z_cfg.production, snap, blocked=False))
        ling_trains = [
            a for lv in zbot.larva_list for a in lv.actions if a[0] == "train" and a[1] == _UnitTypeId.ZERGLING
        ]
        self.assertEqual(len(ling_trains), 1)

        # Terran Marine max_count=8 with 7 alive and a stale Barracks .orders cache -> train at most 1
        t_cfg = load_strategy("terran_cloaked_banshee")
        t_ctrl = SparringController(t_cfg, ids=IDS)
        tbot = _MockBotAttrStructures(_UnitTypeId.SCV, _UnitTypeId.COMMANDCENTER)
        t_ctrl.on_start(tbot)
        rax = tbot.add_structure(_UnitTypeId.BARRACKS)
        # Keep rax.orders unchanged even after train() to emulate cached burnysc2 frame state
        original_train = rax.train

        def stale_train(unit_id: _UnitTypeId) -> None:
            rax.actions.append(("train", unit_id))

        rax.train = stale_train  # type: ignore[method-assign]
        tbot.minerals = 1000
        tbot.supply_left = 20
        for _ in range(7):
            tbot.add_unit(_UnitTypeId.MARINE)
        tsnap = t_ctrl.build_snapshot(tbot)
        asyncio.run(t_ctrl._produce_army(tbot, t_cfg.production, tsnap, blocked=False))
        marine_trains = [a for a in rax.actions if a[0] == "train" and a[1] == _UnitTypeId.MARINE]
        self.assertEqual(len(marine_trains), 1)
        rax.train = original_train  # type: ignore[method-assign]

    def test_regression_supply_headroom_and_no_proxy_subtraction(self) -> None:
        cfg = load_strategy("protoss_blink_timing")
        ctrl = SparringController(cfg, ids=IDS)
        bot = _MockBotAttrStructures(_UnitTypeId.PROBE, _UnitTypeId.NEXUS)
        ctrl.on_start(bot)
        ctrl.opening_done = True
        ctrl.completed_steps = set(range(len(cfg.opening_build)))
        bot.minerals = 500
        bot.supply_used = 54
        bot.supply_cap = 62
        bot.supply_left = 8
        # Place a pending forward pylon near forward_pos (which is within 20 units of proxy_pos)
        bot.add_structure(
            _UnitTypeId.PYLON,
            pos=ctrl.forward_pos,
            is_ready=False,
            build_progress=0.3,
        )
        bot.pending_counts[_UnitTypeId.PYLON] = 1
        snap = ctrl.build_snapshot(bot)
        asyncio.run(ctrl._manage_supply(bot, cfg.economy, snap))
        # With pending*8 headroom (8 + 8 = 16 > 10) and no proxy subtraction, no extra Pylon is built
        self.assertEqual(len(bot.built_calls), 0)

    def test_regression_warpgate_get_available_abilities_fallback(self) -> None:
        cfg = load_strategy("protoss_blink_timing")
        ctrl = SparringController(cfg, ids=IDS)
        bot = _MockBotAttrStructures(_UnitTypeId.PROBE, _UnitTypeId.NEXUS)
        ctrl.on_start(bot)
        bot.add_structure(_UnitTypeId.PYLON, pos=ctrl.forward_pos)
        bot.add_structure(_UnitTypeId.CYBERNETICSCORE)
        # WarpGate with EMPTY .abilities (plain burnysc2 BotAI)
        wg = bot.add_structure(_UnitTypeId.WARPGATE, abilities=set())
        bot.state.upgrades.add(_UpgradeId.WARPGATERESEARCH)
        bot.minerals = 500
        bot.vespene = 500
        bot.supply_left = 10

        ab_queries: list[list[Any]] = []
        find_calls: list[Any] = []

        async def get_available_abilities(units: list[Any]) -> list[list[Any]]:
            ab_queries.append(units)
            return [[_AbilityId.WARPGATETRAIN_STALKER] for _ in units]

        async def find_placement(ab: Any, near: Any, max_distance: int = 10, placement_step: int = 1) -> Any:
            find_calls.append((ab, placement_step))
            return _Point2((near.x + 2.0, near.y))

        bot.get_available_abilities = get_available_abilities  # type: ignore[attr-defined]
        bot.find_placement = find_placement  # type: ignore[method-assign]

        snap = ctrl.build_snapshot(bot)
        ok = asyncio.run(ctrl._try_train_unit(bot, "STALKER"))
        self.assertTrue(ok)
        self.assertEqual(len(ab_queries), 1)
        self.assertEqual(find_calls[0][0], _AbilityId.WARPGATETRAIN_STALKER)
        self.assertTrue(any(a[0] == "warp_in" and a[1] == _UnitTypeId.STALKER for a in wg.actions))
        self.assertFalse(snap.opening_complete)

    def test_regression_proxy_step_ignores_home_pylon_and_strict_supply_buffer(self) -> None:
        cfg = load_strategy("protoss_proxy_4gate")
        ctrl = SparringController(cfg, ids=IDS)
        bot = _MockBotAttrStructures(_UnitTypeId.PROBE, _UnitTypeId.NEXUS)
        ctrl.on_start(bot)

        # At 12/15 (supply_left == 3 == supply_buffer), _manage_supply must NOT build a home Pylon
        bot.minerals = 100
        bot.supply_used = 12
        bot.supply_cap = 15
        bot.supply_left = 3
        snap = ctrl.build_snapshot(bot)
        asyncio.run(ctrl._manage_supply(bot, cfg.economy, snap))
        self.assertEqual(len(bot.built_calls), 0)

        # A home Pylon at start_location must NOT mark opening_build[0] (placement: proxy) complete
        bot.add_structure(_UnitTypeId.PYLON, pos=bot.start_location)
        snap = ctrl.build_snapshot(bot)
        self.assertFalse(ctrl._is_step_complete(bot, cfg.opening_build[0], snap))

        # A Pylon placed at proxy_pos DOES complete opening_build[0]
        bot.add_structure(_UnitTypeId.PYLON, pos=ctrl.proxy_pos)
        snap = ctrl.build_snapshot(bot)
        self.assertTrue(ctrl._is_step_complete(bot, cfg.opening_build[0], snap))

    def test_regression_saturate_gas_below_mineral_saturation(self) -> None:
        cfg = load_strategy("mimic_12poolbot")
        ctrl = SparringController(cfg, ids=IDS)
        bot = _MockBotAttrStructures(_UnitTypeId.DRONE, _UnitTypeId.HATCHERY)
        ctrl.on_start(bot)

        m_patch = _MockUnit(tag=501, type_id=_UnitTypeId.HATCHERY, position=_Point2((22.0, 20.0)))
        ext = bot.add_structure(_UnitTypeId.EXTRACTOR, pos=_Point2((24.0, 20.0)))
        ext.assigned_harvesters = 0  # type: ignore[attr-defined]
        ext.ideal_harvesters = 3  # type: ignore[attr-defined]
        bot.mineral_field = [m_patch]

        workers = []
        for i in range(10):
            w = _MockUnit(tag=700 + i, type_id=_UnitTypeId.DRONE, position=_Point2((23.0 + i * 0.1, 20.0)))
            w.is_gathering = True
            w.is_carrying_minerals = False  # type: ignore[attr-defined]
            w.is_carrying_vespene = False  # type: ignore[attr-defined]
            w.order_target = m_patch.tag  # type: ignore[attr-defined]

            def _gather(tgt: Any, _w: Any = w) -> None:
                _w.actions.append(("gather", tgt))

            w.gather = _gather  # type: ignore[attr-defined]
            workers.append(w)
        bot.all_units = workers

        ctrl._saturate_gas(bot)
        gathers = [(w.tag, a) for w in workers for a in w.actions if a[0] == "gather"]
        self.assertEqual(len(gathers), 1)
        self.assertEqual(gathers[0][1][1], ext)

    def test_regression_proxy_build_guards(self) -> None:
        cfg = load_strategy("protoss_proxy_4gate")
        ctrl = SparringController(cfg, ids=IDS)
        bot = _MockBotAttrStructures(_UnitTypeId.PROBE, _UnitTypeId.NEXUS)
        ctrl.on_start(bot)
        bot.add_structure(_UnitTypeId.PYLON, pos=ctrl.proxy_pos)
        bot.minerals = 500
        bot.time = 60.0
        ctrl._current_iteration = 10

        proxy_probe = _MockUnit(tag=801, type_id=_UnitTypeId.PROBE, position=ctrl.proxy_pos)
        bot.all_units = [proxy_probe]
        ctrl.proxy_builder_tag = proxy_probe.tag

        async def _find_placement(ab: Any, near: Any, max_distance: int = 10, **_kw: Any) -> Any:
            return _Point2((near.x + 3.0, near.y))

        bot.find_placement = _find_placement  # type: ignore[method-assign]

        # First call issues build order on iteration 10
        ok1 = asyncio.run(ctrl._place_structure(bot, "GATEWAY", cfg.opening_build[1].placement))
        self.assertTrue(ok1)
        self.assertEqual(len([a for a in proxy_probe.actions if a[0] == "build"]), 1)

        # Second call on the SAME iteration (e.g., _manage_structure_targets) must be skipped
        ok2 = asyncio.run(ctrl._place_structure(bot, "GATEWAY", cfg.opening_build[1].placement))
        self.assertFalse(ok2)
        self.assertEqual(len([a for a in proxy_probe.actions if a[0] == "build"]), 1)

        # Next iteration with an active PROTOSSBUILD_GATEWAY order must NOT stomp the probe
        ctrl._current_iteration = 11
        proxy_probe.orders = [SimpleNamespace(ability=SimpleNamespace(name="PROTOSSBUILD_GATEWAY"))]
        ok3 = asyncio.run(ctrl._place_structure(bot, "GATEWAY", cfg.opening_build[1].placement))
        self.assertFalse(ok3)
        self.assertEqual(len([a for a in proxy_probe.actions if a[0] == "build"]), 1)

    def test_regression_mining_controller_integration(self) -> None:
        # 1. Proxy strategy with distribute_workers=False still runs MiningController
        #    while excluding proxy_builder_tag from assignments.
        proxy_cfg = load_strategy("protoss_proxy_4gate")
        self.assertFalse(proxy_cfg.economy.distribute_workers)
        self.assertTrue(proxy_cfg.economy.speed_mining)
        proxy_ctrl = SparringController(proxy_cfg, ids=IDS)
        pbot = _MockBotAttrStructures(_UnitTypeId.PROBE, _UnitTypeId.NEXUS)
        proxy_ctrl.on_start(pbot)
        self.assertTrue(proxy_ctrl.miner.metrics.initial_split_done)
        proxy_probe = pbot.workers[0]
        proxy_ctrl.proxy_builder_tag = proxy_probe.tag
        asyncio.run(proxy_ctrl.on_step(pbot, 1))
        self.assertNotIn(proxy_probe.tag, proxy_ctrl.miner.assigner.worker_to_mineral)
        self.assertNotIn(proxy_probe.tag, proxy_ctrl.miner.assigner.worker_to_gas)
        self.assertGreaterEqual(proxy_ctrl.miner.metrics.steps, 1)
        self.assertEqual(pbot.distributed, 0)

        # 2. mimic_12poolbot caps vespene at 100 in base/expand_low_drone and uncaps at 4:00.
        pool_cfg = load_strategy("mimic_12poolbot")
        self.assertEqual(pool_cfg.economy.vespene_cap, 100)
        self.assertEqual(pool_cfg.resolve_phase(0).economy.vespene_cap, 100)
        self.assertIsNone(pool_cfg.resolve_phase(1).economy.vespene_cap)
        pool_ctrl = SparringController(pool_cfg, ids=IDS)
        zbot = _MockBotAttrStructures(_UnitTypeId.DRONE, _UnitTypeId.HATCHERY)
        pool_ctrl.on_start(zbot)
        ext = zbot.add_structure(_UnitTypeId.EXTRACTOR, pos=_Point2((24.0, 20.0)))
        ext.assigned_harvesters = 0  # type: ignore[attr-defined]
        ext.ideal_harvesters = 3  # type: ignore[attr-defined]
        zbot.vespene = 0
        asyncio.run(pool_ctrl.on_step(zbot, 1))
        self.assertGreater(len(pool_ctrl.miner.assigner.worker_to_gas), 0)
        zbot.vespene = 100
        asyncio.run(pool_ctrl.on_step(zbot, 2))
        self.assertEqual(len(pool_ctrl.miner.assigner.worker_to_gas), 0)

        # 3. speed_mining=False falls back cleanly to distribute_workers() + _saturate_gas().
        fb_cfg = load_strategy("mimic_12poolbot", overrides=["economy.speed_mining=false", "economy.initial_worker_split=false"])
        fb_ctrl = SparringController(fb_cfg, ids=IDS)
        fbot = _MockBotAttrStructures(_UnitTypeId.DRONE, _UnitTypeId.HATCHERY)
        fb_ctrl.on_start(fbot)
        self.assertFalse(fb_ctrl.miner.metrics.initial_split_done)
        asyncio.run(fb_ctrl.on_step(fbot, 0))
        self.assertEqual(fbot.distributed, 1)
        self.assertEqual(fb_ctrl.miner.metrics.steps, 0)


if __name__ == "__main__":
    unittest.main()
