"""Pure-Python unit tests for OvermindBot Track A (Scouting & Intel)."""

from __future__ import annotations

import math
import sys
import types
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable
from unittest.mock import patch

import numpy as np
import pytest

from overmind.bot.intel import ZergIntel
from overmind.bot.rl_schema import STATE_DIM


class _MockUnitTypeId(Enum):
    DRONE = "DRONE"
    OVERLORD = "OVERLORD"
    OVERSEER = "OVERSEER"
    LARVA = "LARVA"
    EGG = "EGG"
    QUEEN = "QUEEN"
    ZERGLING = "ZERGLING"
    BANELING = "BANELING"
    ROACH = "ROACH"
    RAVAGER = "RAVAGER"
    HYDRALISK = "HYDRALISK"
    LURKERMP = "LURKERMP"
    LURKERMPBURROWED = "LURKERMPBURROWED"
    MUTALISK = "MUTALISK"
    HATCHERY = "HATCHERY"
    LAIR = "LAIR"
    HIVE = "HIVE"
    SPAWNINGPOOL = "SPAWNINGPOOL"
    ROACHWARREN = "ROACHWARREN"
    BANELINGNEST = "BANELINGNEST"
    HYDRALISKDEN = "HYDRALISKDEN"
    SPIRE = "SPIRE"
    GREATERSPIRE = "GREATERSPIRE"
    LURKERDENMP = "LURKERDENMP"
    SPINECRAWLER = "SPINECRAWLER"
    SPORECRAWLER = "SPORECRAWLER"
    COMMANDCENTER = "COMMANDCENTER"
    ORBITALCOMMAND = "ORBITALCOMMAND"
    PLANETARYFORTRESS = "PLANETARYFORTRESS"
    NEXUS = "NEXUS"
    STARGATE = "STARGATE"
    STARPORT = "STARPORT"
    MARINE = "MARINE"
    STALKER = "STALKER"


class _MockRace(Enum):
    Terran = "Terran"
    Protoss = "Protoss"
    Zerg = "Zerg"
    Random = "Random"


class _Pos:
    def __init__(self, x: float = 0.0, y: float = 0.0) -> None:
        self.x = float(x)
        self.y = float(y)

    def distance_to(self, other: _Pos) -> float:
        return math.hypot(self.x - other.x, self.y - other.y)

    def towards(self, other: _Pos, dist: float = 0.0) -> _Pos:
        d = self.distance_to(other)
        if d <= 1e-6:
            return _Pos(self.x, self.y)
        ratio = dist / d
        return _Pos(self.x + (other.x - self.x) * ratio, self.y + (other.y - self.y) * ratio)


@dataclass
class _MockUnit:
    tag: int
    type_id: _MockUnitTypeId
    position: _Pos
    is_structure: bool = False
    is_flying: bool = False
    is_light: bool = False
    is_armored: bool = False
    is_ready: bool = True
    is_idle: bool = True
    moved_to: list[_Pos] = field(default_factory=list)

    def move(self, target: _Pos) -> None:
        self.moved_to.append(target)
        self.is_idle = False


class _MockUnits(list):
    @property
    def amount(self) -> int:
        return len(self)

    @property
    def exists(self) -> bool:
        return len(self) > 0

    @property
    def first(self) -> _MockUnit:
        return self[0]

    @property
    def ready(self) -> _MockUnits:
        return _MockUnits([u for u in self if u.is_ready])

    @property
    def idle(self) -> _MockUnits:
        return _MockUnits([u for u in self if u.is_idle])

    def filter(self, fn: Callable[[_MockUnit], bool]) -> _MockUnits:
        return _MockUnits([u for u in self if fn(u)])

    def closest_to(self, pos: _Pos) -> _MockUnit:
        return min(self, key=lambda u: u.position.distance_to(pos))

    def __call__(self, type_or_set: Any) -> _MockUnits:
        if isinstance(type_or_set, (set, frozenset, tuple, list)):
            allowed = set(type_or_set)
            return _MockUnits([u for u in self if u.type_id in allowed])
        return _MockUnits([u for u in self if u.type_id == type_or_set])


class _MockState:
    def __init__(self, upgrades: set[str] | None = None) -> None:
        self.upgrades = upgrades or set()


class _MockGameInfo:
    def __init__(self, map_center: _Pos | None = None) -> None:
        self.map_center = map_center or _Pos(100.0, 100.0)


class _MockMediator:
    def __init__(self, own_nat: _Pos, enemy_nat: _Pos) -> None:
        self.get_own_nat = own_nat
        self.get_enemy_nat = enemy_nat


class _MockBot:
    def __init__(
        self,
        time: float = 0.0,
        enemy_race: _MockRace = _MockRace.Protoss,
        visible_fn: Callable[[_Pos], bool] | None = None,
    ) -> None:
        self.time = time
        self.enemy_race = enemy_race
        self.start_location = _Pos(20.0, 20.0)
        self.enemy_start_locations = [_Pos(180.0, 180.0)]
        self.game_info = _MockGameInfo(_Pos(100.0, 100.0))
        self.mediator = _MockMediator(own_nat=_Pos(40.0, 40.0), enemy_nat=_Pos(160.0, 160.0))
        self.expansion_locations_list = [
            _Pos(20.0, 20.0),
            _Pos(40.0, 40.0),
            _Pos(180.0, 180.0),
            _Pos(160.0, 160.0),
            _Pos(140.0, 175.0),
        ]
        self.minerals = 350
        self.vespene = 120
        self.supply_used = 36
        self.supply_cap = 44
        self.supply_left = 8
        self.townhalls = _MockUnits([
            _MockUnit(1, _MockUnitTypeId.HATCHERY, _Pos(20.0, 20.0), is_structure=True),
            _MockUnit(2, _MockUnitTypeId.HATCHERY, _Pos(40.0, 40.0), is_structure=True),
        ])
        self.workers = _MockUnits([
            _MockUnit(10 + i, _MockUnitTypeId.DRONE, _Pos(22.0, 22.0)) for i in range(24)
        ])
        self.gas_buildings = _MockUnits([])
        self.larva = _MockUnits([_MockUnit(50, _MockUnitTypeId.LARVA, _Pos(21.0, 21.0))])
        self.units = _MockUnits([
            _MockUnit(100, _MockUnitTypeId.OVERLORD, _Pos(60.0, 60.0), is_flying=True),
            _MockUnit(101, _MockUnitTypeId.QUEEN, _Pos(25.0, 25.0)),
            _MockUnit(102, _MockUnitTypeId.ZERGLING, _Pos(35.0, 35.0)),
            _MockUnit(103, _MockUnitTypeId.ROACH, _Pos(36.0, 36.0)),
        ])
        self.structures = _MockUnits([
            _MockUnit(200, _MockUnitTypeId.SPAWNINGPOOL, _Pos(24.0, 20.0), is_structure=True),
            _MockUnit(201, _MockUnitTypeId.ROACHWARREN, _Pos(25.0, 20.0), is_structure=True),
        ])
        self.enemy_units = _MockUnits([])
        self.enemy_structures = _MockUnits([])
        self.state = _MockState({"ZERGLINGMOVEMENTSPEED"})
        self._visible_fn = visible_fn or (lambda _pos: False)

    def is_visible(self, pos: _Pos) -> bool:
        return bool(self._visible_fn(pos))


@pytest.fixture
def mock_sc2_modules():
    sc2_mod = types.ModuleType("sc2")
    ids_mod = types.ModuleType("sc2.ids")
    ut_mod = types.ModuleType("sc2.ids.unit_typeid")
    ut_mod.UnitTypeId = _MockUnitTypeId  # type: ignore[attr-defined]
    sc2_mod.ids = ids_mod  # type: ignore[attr-defined]
    ids_mod.unit_typeid = ut_mod  # type: ignore[attr-defined]
    with patch.dict(
        sys.modules,
        {
            "sc2": sc2_mod,
            "sc2.ids": ids_mod,
            "sc2.ids.unit_typeid": ut_mod,
        },
    ):
        yield


def test_persistent_enemy_base_memory_survives_fog_of_war(mock_sc2_modules) -> None:
    """Remembered enemy bases must persist in enemy_base_memory & enemy_bases_est in fog of war."""
    intel = ZergIntel()
    bot = _MockBot(time=150.0, visible_fn=lambda _p: False)
    bot.enemy_structures = _MockUnits([
        _MockUnit(9001, _MockUnitTypeId.NEXUS, _Pos(180.0, 180.0), is_structure=True),
        _MockUnit(9002, _MockUnitTypeId.NEXUS, _Pos(160.0, 160.0), is_structure=True),
    ])

    intel.update(bot)
    assert len(intel.enemy_base_memory) == 2
    snap1 = intel.build_macro_snapshot(bot)
    assert snap1.enemy_bases_est == 2

    # Lose vision of all enemy structures (fog of war)
    bot.time = 210.0
    bot.enemy_structures = _MockUnits([])
    intel.update(bot)

    assert len(intel.enemy_base_memory) == 2
    snap2 = intel.build_macro_snapshot(bot)
    assert snap2.enemy_bases_est == 2


def test_enemy_base_memory_prunes_on_vision_or_ttl(mock_sc2_modules) -> None:
    """Prune remembered bases only when vision confirms destruction or after 300s TTL."""
    intel = ZergIntel()
    main_pos = _Pos(180.0, 180.0)
    nat_pos = _Pos(160.0, 160.0)
    bot = _MockBot(time=100.0, visible_fn=lambda _p: False)
    bot.enemy_structures = _MockUnits([
        _MockUnit(9001, _MockUnitTypeId.COMMANDCENTER, main_pos, is_structure=True),
        _MockUnit(9002, _MockUnitTypeId.ORBITALCOMMAND, nat_pos, is_structure=True),
    ])
    intel.update(bot)
    assert len(intel.enemy_base_memory) == 2

    # Gain vision of natural only -> natural is gone so prune 9002, keep 9001
    bot.time = 180.0
    bot.enemy_structures = _MockUnits([])
    bot._visible_fn = lambda p: p.distance_to(nat_pos) < 5.0
    intel.update(bot)
    assert set(intel.enemy_base_memory.keys()) == {9001}
    assert intel.build_macro_snapshot(bot).enemy_bases_est == 1

    # Advance past 300s TTL without vision -> remaining base pruned, estimate floor stays 1
    bot.time = 405.0
    bot._visible_fn = lambda _p: False
    intel.update(bot)
    assert len(intel.enemy_base_memory) == 0
    assert intel.build_macro_snapshot(bot).enemy_bases_est == 1


def test_enemy_tech_memory_persists_and_prunes(mock_sc2_modules) -> None:
    """Enemy tech structures persist across fog of war and prune when vision confirms removal."""
    intel = ZergIntel()
    sg_pos = _Pos(178.0, 182.0)
    rw_pos = _Pos(182.0, 176.0)
    bot = _MockBot(time=220.0, visible_fn=lambda _p: False)
    bot.enemy_structures = _MockUnits([
        _MockUnit(9101, _MockUnitTypeId.STARGATE, sg_pos, is_structure=True),
        _MockUnit(9102, _MockUnitTypeId.ROACHWARREN, rw_pos, is_structure=True),
    ])
    intel.update(bot)
    assert intel.enemy_tech_memory == {9101: "STARGATE", 9102: "ROACHWARREN"}

    # Fog of war: both persist
    bot.time = 260.0
    bot.enemy_structures = _MockUnits([])
    intel.update(bot)
    assert intel.enemy_tech_memory == {9101: "STARGATE", 9102: "ROACHWARREN"}

    # Vision at STARGATE spot with it gone -> pruned, ROACHWARREN persists
    bot.time = 280.0
    bot._visible_fn = lambda p: p.distance_to(sg_pos) < 3.0
    intel.update(bot)
    assert intel.enemy_tech_memory == {9102: "ROACHWARREN"}


def test_early_one_base_rush_signal_triggers_when_natural_scouted_empty(mock_sc2_modules) -> None:
    """Scouting enemy natural empty at t=135s must boost enemy_rush_signal >= 0.55."""
    intel = ZergIntel()
    bot = _MockBot(time=135.0, visible_fn=lambda _p: False)
    # Place our Overlord within 14 range of enemy natural (160, 160)
    bot.units = _MockUnits([
        _MockUnit(100, _MockUnitTypeId.OVERLORD, _Pos(152.0, 155.0), is_flying=True),
    ])
    # Enemy has only 1 base (main) and NO natural
    bot.enemy_structures = _MockUnits([
        _MockUnit(9001, _MockUnitTypeId.NEXUS, _Pos(180.0, 180.0), is_structure=True),
    ])

    intel.update(bot)
    snap = intel.build_macro_snapshot(bot)
    assert snap.enemy_rush_signal >= 0.55

    # Even after Overlord leaves / fog of war returns at t=160s, 1-base rush signal holds
    bot.time = 160.0
    bot.units = _MockUnits([
        _MockUnit(100, _MockUnitTypeId.OVERLORD, _Pos(120.0, 120.0), is_flying=True),
    ])
    bot.enemy_structures = _MockUnits([])
    intel.update(bot)
    assert intel.build_macro_snapshot(bot).enemy_rush_signal >= 0.55

    # Once enemy expands to natural (seen at t=190s), 1-base rush signal clears
    bot.time = 190.0
    bot.enemy_structures = _MockUnits([
        _MockUnit(9002, _MockUnitTypeId.NEXUS, _Pos(160.0, 160.0), is_structure=True),
    ])
    intel.update(bot)
    assert intel.build_macro_snapshot(bot).enemy_rush_signal == 0.0


def test_early_rush_signal_does_not_trigger_before_120s_or_after_300s(mock_sc2_modules) -> None:
    """1-base natural-empty rush signal only fires for 120s <= t < 300s."""
    intel = ZergIntel()
    bot = _MockBot(time=95.0, visible_fn=lambda _p: False)
    bot.units = _MockUnits([
        _MockUnit(100, _MockUnitTypeId.OVERLORD, _Pos(155.0, 155.0), is_flying=True),
    ])
    intel.update(bot)
    assert intel.build_macro_snapshot(bot).enemy_rush_signal == 0.0

    bot.time = 135.0
    intel.update(bot)
    assert intel.build_macro_snapshot(bot).enemy_rush_signal >= 0.55

    bot.time = 305.0
    intel.update(bot)
    assert intel.build_macro_snapshot(bot).enemy_rush_signal == 0.0


def test_build_macro_snapshot_returns_exact_36_dim_vector(mock_sc2_modules) -> None:
    """build_macro_snapshot must produce a valid MacroSnapshot with an exact 36-dim float32 vector."""
    intel = ZergIntel()
    bot = _MockBot(time=215.0)
    bot.enemy_units = _MockUnits([
        _MockUnit(8001, _MockUnitTypeId.STALKER, _Pos(90.0, 90.0), is_armored=True),
        _MockUnit(8002, _MockUnitTypeId.MARINE, _Pos(30.0, 30.0), is_light=True),
    ])
    bot.enemy_structures = _MockUnits([
        _MockUnit(9001, _MockUnitTypeId.NEXUS, _Pos(180.0, 180.0), is_structure=True),
        _MockUnit(9002, _MockUnitTypeId.NEXUS, _Pos(160.0, 160.0), is_structure=True),
        _MockUnit(9101, _MockUnitTypeId.STARGATE, _Pos(178.0, 182.0), is_structure=True),
    ])

    intel.update(bot)
    snap = intel.build_macro_snapshot(bot)
    vec = snap.to_vector()

    assert STATE_DIM == 36
    assert vec.shape == (36,)
    assert vec.dtype == np.float32
    assert np.all(np.isfinite(vec))
    assert np.all(vec >= -1.0) and np.all(vec <= 1.0)
    assert snap.enemy_bases_est == 2
    assert snap.has_pool is True
    assert snap.has_roach_warren is True
    assert snap.own_upgrade_count == 1


def test_update_scouting_choreography(mock_sc2_modules) -> None:
    """Verify 2nd Overlord natural watch, 3:30-4:00 main scout once, and periodic Zergling scout."""
    ares_mod = types.ModuleType("ares")

    class _DummyAresBot:
        pass

    ares_mod.AresBot = _DummyAresBot  # type: ignore[attr-defined]
    with patch.dict(sys.modules, {"ares": ares_mod}):
        # Import OvermindBot with mocked ares
        sys.modules.pop("overmind.bot.main", None)
        from overmind.bot.main import OvermindBot

        bot = _MockBot(time=60.0)
        bot._first_ov_tag = 100
        bot._second_ov_sent = False
        bot._main_scout_ov_sent = False
        bot._ling_scout_tag = None
        bot._last_ling_scout_time = -999.0
        bot._ling_scout_idx = 0
        bot._get_own_natural = lambda: OvermindBot._get_own_natural(bot)
        bot._get_enemy_natural = lambda: OvermindBot._get_enemy_natural(bot)
        bot._get_enemy_scout_targets = lambda e: OvermindBot._get_enemy_scout_targets(bot, e)

        ov1 = _MockUnit(100, _MockUnitTypeId.OVERLORD, _Pos(155.0, 155.0), is_flying=True)
        ov2 = _MockUnit(105, _MockUnitTypeId.OVERLORD, _Pos(25.0, 25.0), is_flying=True)
        bot.units = _MockUnits([ov1, ov2])

        # (a) 2nd Overlord sent to watch own natural front
        OvermindBot._update_scouting(bot)
        assert bot._second_ov_sent is True
        assert len(ov2.moved_to) == 1
        assert ov2.moved_to[0].distance_to(bot.mediator.get_own_nat) == pytest.approx(12.0, abs=0.5)
        assert len(ov1.moved_to) == 0

        # (b) At 220s (3:40), closest Overlord sent once to enemy main
        bot.time = 220.0
        OvermindBot._update_scouting(bot)
        assert bot._main_scout_ov_sent is True
        assert len(ov1.moved_to) == 1
        assert ov1.moved_to[0].distance_to(bot.enemy_start_locations[0]) < 1e-6

        # Calling again at 225s does NOT re-send main scout
        bot.time = 225.0
        OvermindBot._update_scouting(bot)
        assert len(ov1.moved_to) == 1

        # (c) With >= 4 Zerglings at t >= 160s, send 1 idle Zergling to enemy natural/3rd without spamming
        lings = [
            _MockUnit(300 + i, _MockUnitTypeId.ZERGLING, _Pos(40.0, 40.0), is_idle=True)
            for i in range(4)
        ]
        bot.units = _MockUnits([ov1, ov2, *lings])
        bot.time = 170.0
        OvermindBot._update_scouting(bot)
        assert bot._ling_scout_tag == 300
        assert len(lings[0].moved_to) == 1
        assert all(len(l.moved_to) == 0 for l in lings[1:])

        # Calling again shortly after does NOT spam another Zergling
        bot.time = 180.0
        OvermindBot._update_scouting(bot)
        assert bot._ling_scout_tag == 300
        assert len(lings[0].moved_to) == 1
        assert all(len(l.moved_to) == 0 for l in lings[1:])

