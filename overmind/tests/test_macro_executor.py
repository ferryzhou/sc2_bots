"""Tier 1 pure-Python unit tests for ZergMacroExecutor & Execution Auditor.

Runs in < 1s without launching StarCraft II or requiring python-sc2 installed.
Tests resource priority, non-crash invariants, unit_mix deficit matching,
tech-starvation detection, and the offline feasibility/lag auditor.
"""

from __future__ import annotations

import asyncio
import json
import sys
import types
from enum import Enum
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from overmind.bot.macro import ZergMacroExecutor
from overmind.bot.policy import MacroDecision
from overmind.bot.rl_schema import MacroSnapshot, Posture, TechTarget
from overmind.harness.audit_execution import audit_trajectory


class _MockUnitTypeId(Enum):
    DRONE = "DRONE"
    OVERLORD = "OVERLORD"
    OVERSEER = "OVERSEER"
    OVERLORDCOCOON = "OVERLORDCOCOON"
    LARVA = "LARVA"
    QUEEN = "QUEEN"
    ZERGLING = "ZERGLING"
    BANELING = "BANELING"
    BANELINGCOCOON = "BANELINGCOCOON"
    ROACH = "ROACH"
    RAVAGER = "RAVAGER"
    RAVAGERCOCOON = "RAVAGERCOCOON"
    HYDRALISK = "HYDRALISK"
    LURKERMP = "LURKERMP"
    LURKERMPBURROWED = "LURKERMPBURROWED"
    LURKERMPEGG = "LURKERMPEGG"
    CORRUPTOR = "CORRUPTOR"
    MUTALISK = "MUTALISK"
    HATCHERY = "HATCHERY"
    LAIR = "LAIR"
    HIVE = "HIVE"
    EXTRACTOR = "EXTRACTOR"
    SPAWNINGPOOL = "SPAWNINGPOOL"
    ROACHWARREN = "ROACHWARREN"
    BANELINGNEST = "BANELINGNEST"
    HYDRALISKDEN = "HYDRALISKDEN"
    LURKERDENMP = "LURKERDENMP"
    SPIRE = "SPIRE"
    GREATERSPIRE = "GREATERSPIRE"
    EVOLUTIONCHAMBER = "EVOLUTIONCHAMBER"
    SPINECRAWLER = "SPINECRAWLER"


class _MockAbilityId(Enum):
    EFFECT_INJECTLARVA = "EFFECT_INJECTLARVA"
    BUILD_CREEPTUMOR_QUEEN = "BUILD_CREEPTUMOR_QUEEN"
    MORPH_OVERSEER = "MORPH_OVERSEER"
    MORPHTORAVAGER_RAVAGER = "MORPHTORAVAGER_RAVAGER"
    MORPH_LURKER = "MORPH_LURKER"
    MORPHTOBANELING_BANELING = "MORPHTOBANELING_BANELING"


class _MockBuffId(Enum):
    QUEENSPAWNLARVATIMER = "QUEENSPAWNLARVATIMER"


class _MockUpgradeId(Enum):
    ZERGLINGMOVEMENTSPEED = "ZERGLINGMOVEMENTSPEED"
    GLIALRECONSTITUTION = "GLIALRECONSTITUTION"
    EVOLVEGROOVEDSPINES = "EVOLVEGROOVEDSPINES"
    EVOLVEMUSCULARAUGMENTS = "EVOLVEMUSCULARAUGMENTS"
    ZERGMELEEWEAPONSLEVEL1 = "ZERGMELEEWEAPONSLEVEL1"
    ZERGMELEEWEAPONSLEVEL2 = "ZERGMELEEWEAPONSLEVEL2"
    ZERGMISSILEWEAPONSLEVEL1 = "ZERGMISSILEWEAPONSLEVEL1"
    ZERGMISSILEWEAPONSLEVEL2 = "ZERGMISSILEWEAPONSLEVEL2"
    ZERGGROUNDARMORSLEVEL1 = "ZERGGROUNDARMORSLEVEL1"
    ZERGGROUNDARMORSLEVEL2 = "ZERGGROUNDARMORSLEVEL2"


UNIT_COSTS: dict[_MockUnitTypeId, tuple[int, int]] = {
    _MockUnitTypeId.DRONE: (50, 0),
    _MockUnitTypeId.OVERLORD: (100, 0),
    _MockUnitTypeId.QUEEN: (150, 0),
    _MockUnitTypeId.ZERGLING: (50, 0),
    _MockUnitTypeId.ROACH: (75, 25),
    _MockUnitTypeId.HYDRALISK: (100, 50),
    _MockUnitTypeId.CORRUPTOR: (150, 100),
    _MockUnitTypeId.MUTALISK: (100, 100),
    _MockUnitTypeId.HATCHERY: (300, 0),
    _MockUnitTypeId.EXTRACTOR: (25, 0),
    _MockUnitTypeId.SPAWNINGPOOL: (200, 0),
    _MockUnitTypeId.ROACHWARREN: (150, 0),
    _MockUnitTypeId.BANELINGNEST: (100, 50),
    _MockUnitTypeId.LAIR: (150, 100),
    _MockUnitTypeId.HYDRALISKDEN: (100, 100),
    _MockUnitTypeId.LURKERDENMP: (100, 150),
    _MockUnitTypeId.SPIRE: (200, 200),
    _MockUnitTypeId.EVOLUTIONCHAMBER: (75, 0),
    _MockUnitTypeId.SPINECRAWLER: (100, 0),
}


class _Pos:
    def __init__(self, x: float = 0.0, y: float = 0.0) -> None:
        self.x, self.y = x, y

    def towards(self, other: _Pos, dist: float = 0.0) -> _Pos:
        return _Pos(self.x + dist, self.y)

    def distance_to(self, other: _Pos) -> float:
        return ((self.x - other.x) ** 2 + (self.y - other.y) ** 2) ** 0.5


class _FakeUnit:
    def __init__(self, type_id: _MockUnitTypeId, bot: _FakeBot, is_ready: bool = True, is_idle: bool = True) -> None:
        self.type_id = type_id
        self._bot = bot
        self.is_ready = is_ready
        self.is_idle = is_idle
        self.energy = 0.0
        self.tag = id(self)
        self.position = _Pos(10.0, 10.0)

    def train(self, utype: _MockUnitTypeId) -> None:
        self._bot._spend(utype)
        self._bot.actions.append(("train", utype))

    def build(self, utype: _MockUnitTypeId) -> None:
        self._bot._spend(utype)
        self._bot.actions.append(("build_morph", utype))

    def build_gas(self, geyser: Any) -> None:
        self._bot._spend(_MockUnitTypeId.EXTRACTOR)
        self._bot.actions.append(("build_gas", _MockUnitTypeId.EXTRACTOR))

    def research(self, upg: Any) -> None:
        self._bot.actions.append(("research", upg))

    def gather(self, target: Any) -> None:
        pass

    def has_buff(self, buff: Any) -> bool:
        return True

    def __call__(self, ability: Any, target: Any = None) -> None:
        self._bot.actions.append(("ability", ability))


class _FakeUnits(list):
    @property
    def exists(self) -> bool:
        return len(self) > 0

    @property
    def amount(self) -> int:
        return len(self)

    @property
    def first(self) -> _FakeUnit:
        return self[0]

    @property
    def ready(self) -> _FakeUnits:
        return _FakeUnits([u for u in self if u.is_ready])

    @property
    def idle(self) -> _FakeUnits:
        return _FakeUnits([u for u in self if u.is_idle])

    def closer_than(self, dist: float, target: Any) -> _FakeUnits:
        return _FakeUnits(self)

    def closest_to(self, target: Any) -> _FakeUnit:
        if not self:
            raise AssertionError("Units object is empty")
        return self[0]

    def __call__(self, utypes: Any) -> _FakeUnits:
        if isinstance(utypes, set):
            return _FakeUnits([u for u in self if u.type_id in utypes])
        return _FakeUnits([u for u in self if u.type_id == utypes])


class _FakeBot:
    def __init__(
        self,
        *,
        time: float = 360.0,
        minerals: int = 300,
        vespene: int = 150,
        supply_used: int = 50,
        supply_cap: int = 66,
        larva_count: int = 3,
        worker_count: int = 40,
        structure_types: list[_MockUnitTypeId] | None = None,
        army_types: list[_MockUnitTypeId] | None = None,
    ) -> None:
        self.time = time
        self.minerals = minerals
        self.vespene = vespene
        self.supply_used = supply_used
        self.supply_cap = supply_cap
        self.start_location = _Pos(10.0, 10.0)
        self.game_info = types.SimpleNamespace(map_center=_Pos(50.0, 50.0))
        self.actions: list[tuple[str, Any]] = []

        self.larva = _FakeUnits([_FakeUnit(_MockUnitTypeId.LARVA, self) for _ in range(larva_count)])
        self.workers = _FakeUnits([_FakeUnit(_MockUnitTypeId.DRONE, self, is_idle=False) for _ in range(worker_count)])
        self.mineral_field = _FakeUnits([_FakeUnit(_MockUnitTypeId.DRONE, self)])
        self.vespene_geyser = _FakeUnits([_FakeUnit(_MockUnitTypeId.EXTRACTOR, self)])

        st_list = structure_types or [_MockUnitTypeId.HATCHERY, _MockUnitTypeId.HATCHERY, _MockUnitTypeId.SPAWNINGPOOL]
        self.structures = _FakeUnits([_FakeUnit(t, self) for t in st_list])
        self.townhalls = self.structures({_MockUnitTypeId.HATCHERY, _MockUnitTypeId.LAIR, _MockUnitTypeId.HIVE})
        self.gas_buildings = self.structures(_MockUnitTypeId.EXTRACTOR)

        u_list = list(self.workers) + [_FakeUnit(t, self) for t in (army_types or [])]
        self.units = _FakeUnits(u_list)

    @property
    def supply_left(self) -> int:
        return self.supply_cap - self.supply_used

    def _spend(self, utype: _MockUnitTypeId) -> None:
        m, g = UNIT_COSTS.get(utype, (100, 0))
        self.minerals = max(0, self.minerals - m)
        self.vespene = max(0, self.vespene - g)

    def can_afford(self, item: Any) -> bool:
        m, g = UNIT_COSTS.get(item, (100, 100))
        return self.minerals >= m and self.vespene >= g

    def already_pending(self, utype: Any) -> int:
        return 0

    def already_pending_upgrade(self, upg: Any) -> int:
        return 0

    async def distribute_workers(self) -> None:
        pass

    async def expand_now(self) -> None:
        self._spend(_MockUnitTypeId.HATCHERY)
        self.actions.append(("expand", _MockUnitTypeId.HATCHERY))

    async def build(self, utype: _MockUnitTypeId, near: Any = None) -> None:
        self._spend(utype)
        self.actions.append(("build", utype))


def _patch_sc2_ids():
    sc2_mod = types.ModuleType("sc2")
    ids_mod = types.ModuleType("sc2.ids")
    ab_mod = types.ModuleType("sc2.ids.ability_id")
    bf_mod = types.ModuleType("sc2.ids.buff_id")
    ut_mod = types.ModuleType("sc2.ids.unit_typeid")
    up_mod = types.ModuleType("sc2.ids.upgrade_id")
    ab_mod.AbilityId = _MockAbilityId
    bf_mod.BuffId = _MockBuffId
    ut_mod.UnitTypeId = _MockUnitTypeId
    up_mod.UpgradeId = _MockUpgradeId
    return patch.dict(
        sys.modules,
        {
            "sc2": sc2_mod,
            "sc2.ids": ids_mod,
            "sc2.ids.ability_id": ab_mod,
            "sc2.ids.buff_id": bf_mod,
            "sc2.ids.unit_typeid": ut_mod,
            "sc2.ids.upgrade_id": up_mod,
        },
    )


def test_overlord_priority_when_supply_low() -> None:
    bot = _FakeBot(minerals=125, vespene=0, supply_used=32, supply_cap=34, larva_count=2)
    dec = MacroDecision(Posture.MACRO_EXPAND, TechTarget.ROACH_RAVAGER, drone_ratio=0.8, target_bases=2, target_gas=0)
    with _patch_sc2_ids():
        asyncio.run(ZergMacroExecutor().execute(bot, dec))
    assert ("train", _MockUnitTypeId.OVERLORD) in bot.actions


def test_zero_workers_does_not_crash_on_extractor() -> None:
    bot = _FakeBot(minerals=200, vespene=0, worker_count=0, larva_count=0)
    dec = MacroDecision(Posture.MACRO_EXPAND, TechTarget.ROACH_RAVAGER, drone_ratio=0.5, target_bases=2, target_gas=2)
    with _patch_sc2_ids():
        asyncio.run(ZergMacroExecutor().execute(bot, dec))
    assert not any(a[0] == "build_gas" for a in bot.actions)


def test_target_bases_obeyed_and_blocked_in_defend() -> None:
    bot_exp = _FakeBot(minerals=350, vespene=0, larva_count=0)
    dec_exp = MacroDecision(Posture.MACRO_EXPAND, TechTarget.ROACH_RAVAGER, drone_ratio=0.5, target_bases=3, target_gas=0)
    with _patch_sc2_ids():
        asyncio.run(ZergMacroExecutor().execute(bot_exp, dec_exp))
    assert ("expand", _MockUnitTypeId.HATCHERY) in bot_exp.actions

    bot_def = _FakeBot(minerals=350, vespene=0, larva_count=0)
    dec_def = MacroDecision(Posture.DEFEND, TechTarget.ROACH_RAVAGER, drone_ratio=0.0, target_bases=3, target_gas=0)
    with _patch_sc2_ids():
        asyncio.run(ZergMacroExecutor().execute(bot_def, dec_def))
    assert ("expand", _MockUnitTypeId.HATCHERY) not in bot_def.actions


def test_unit_mix_deficit_trains_highest_deficit_unit() -> None:
    bot = _FakeBot(
        minerals=300,
        vespene=200,
        larva_count=2,
        structure_types=[
            _MockUnitTypeId.HATCHERY,
            _MockUnitTypeId.LAIR,
            _MockUnitTypeId.SPAWNINGPOOL,
            _MockUnitTypeId.ROACHWARREN,
            _MockUnitTypeId.HYDRALISKDEN,
        ],
        army_types=[_MockUnitTypeId.QUEEN] * 3 + [_MockUnitTypeId.ROACH] * 6,
    )
    dec = MacroDecision(
        posture=Posture.MACRO_EXPAND,
        tech_target=TechTarget.ROACH_HYDRA,
        drone_ratio=0.0,
        target_bases=2,
        target_gas=2,
        unit_mix=(0.05, 0.25, 0.70, 0.0),
    )
    with _patch_sc2_ids():
        asyncio.run(ZergMacroExecutor().execute(bot, dec))
    trained = [u for kind, u in bot.actions if kind == "train"]
    assert trained and trained[0] == _MockUnitTypeId.HYDRALISK


def test_hydra_den_not_starved_by_larva_gas_spend() -> None:
    """When policy requests Hydra (hydra_f=0.40) and Lair is ready with 150m/100g,
    HydraliskDen MUST be built instead of spending gas on Roaches."""
    bot = _FakeBot(
        minerals=175,
        vespene=100,
        larva_count=3,
        structure_types=[
            _MockUnitTypeId.HATCHERY,
            _MockUnitTypeId.LAIR,
            _MockUnitTypeId.SPAWNINGPOOL,
            _MockUnitTypeId.ROACHWARREN,
        ],
        army_types=[_MockUnitTypeId.QUEEN] * 3,
    )
    dec = MacroDecision(
        posture=Posture.MACRO_EXPAND,
        tech_target=TechTarget.ROACH_HYDRA,
        drone_ratio=0.0,
        target_bases=2,
        target_gas=2,
        unit_mix=(0.15, 0.45, 0.40, 0.0),
    )
    with _patch_sc2_ids():
        asyncio.run(ZergMacroExecutor().execute(bot, dec))
    assert ("build", _MockUnitTypeId.HYDRALISKDEN) in bot.actions


def test_overlord_reservation_blocks_50m_drone_drain() -> None:
    """When supply is low and minerals=75 (<100), executor must save for Overlord instead of training a 50m Drone."""
    bot = _FakeBot(minerals=75, vespene=0, supply_used=32, supply_cap=34, larva_count=3)
    dec = MacroDecision(Posture.MACRO_EXPAND, TechTarget.ECONOMY_QUEEN, drone_ratio=1.0, target_bases=2, target_gas=0)
    with _patch_sc2_ids():
        asyncio.run(ZergMacroExecutor().execute(bot, dec))
    assert ("train", _MockUnitTypeId.DRONE) not in bot.actions


def test_hydra_not_starved_by_50m_ling_when_floating_gas() -> None:
    """With 75m/400g and 8 larva, executor must save 25m for a 100m/50g Hydra rather than draining 50m on a Zergling."""
    bot = _FakeBot(
        minerals=75,
        vespene=400,
        larva_count=8,
        structure_types=[
            _MockUnitTypeId.HATCHERY,
            _MockUnitTypeId.LAIR,
            _MockUnitTypeId.SPAWNINGPOOL,
            _MockUnitTypeId.ROACHWARREN,
            _MockUnitTypeId.HYDRALISKDEN,
        ],
        army_types=[_MockUnitTypeId.QUEEN] * 3 + [_MockUnitTypeId.ROACH] * 4,
    )
    dec = MacroDecision(
        posture=Posture.MACRO_EXPAND,
        tech_target=TechTarget.ROACH_HYDRA,
        drone_ratio=0.0,
        target_bases=2,
        target_gas=4,
        unit_mix=(0.05, 0.45, 0.50, 0.0),
    )
    with _patch_sc2_ids():
        asyncio.run(ZergMacroExecutor().execute(bot, dec))
    assert ("train", _MockUnitTypeId.ZERGLING) not in bot.actions


def test_audit_execution_detects_starvation_and_policy_infeasibility(tmp_path: Path) -> None:
    steps = []
    for t in range(300, 600, 10):
        snap = MacroSnapshot(
            game_time=float(t),
            enemy_race="terran",
            workers=50,
            bases=3,
            minerals=200,
            vespene=120,
            supply_used=90,
            supply_cap=110,
            has_pool=True,
            has_lair=True,
            has_roach_warren=True,
            has_hydra_den=(t >= 540),  # est INIT = 511s -> 161s lag from 350s req!
            own_army_value=1500.0,
            own_roach_ravager_ratio=1.0,
            enemy_air_ratio=0.30,
        )
        # At t=300..340: missing anti-air order + gas_starved; at t>=350: requests Hydra
        if t < 350:
            umix = [0.2, 0.8, 0.0, 0.0]
            tg = 0.0
        else:
            umix = [0.1, 0.4, 0.5, 0.0]
            tg = 0.5
        steps.append(
            {
                "t": float(t),
                "s": snap.to_vector().tolist(),
                "posture": int(Posture.MACRO_EXPAND),
                "tech": int(TechTarget.ROACH_HYDRA),
                "dr": 0.3,
                "tb": 0.4,
                "tg": tg,
                "umix": umix,
            }
        )
    traj_file = tmp_path / "synthetic.jsonl"
    traj_file.write_text(
        json.dumps({"enemy_race": "terran", "result": "Defeat", "policy_version": "test", "steps": steps}),
        encoding="utf-8",
    )
    audit = audit_trajectory(traj_file)
    assert audit.infeasible_steps.get("NO_ANTI_AIR_ORDER", 0) == 5
    assert audit.infeasible_steps.get("GAS_STARVED_TECH", 0) == 5
    hd_rep = audit.tech_lags["HydraliskDen"]
    assert hd_rep.t_first_req == 350.0
    assert hd_rep.starved is True
    assert hd_rep.lag_sec is not None and hd_rep.lag_sec > 100.0


def test_baneling_morph_uses_valid_ability_and_batches() -> None:
    """With BanelingNest ready, >=6 Lings, and >=200 gas, executor must batch-morph via MORPHTOBANELING_BANELING."""
    bot = _FakeBot(
        minerals=200,
        vespene=300,
        larva_count=0,
        structure_types=[
            _MockUnitTypeId.HATCHERY,
            _MockUnitTypeId.LAIR,
            _MockUnitTypeId.SPAWNINGPOOL,
            _MockUnitTypeId.BANELINGNEST,
            _MockUnitTypeId.EVOLUTIONCHAMBER,
        ],
        army_types=[_MockUnitTypeId.QUEEN] * 3 + [_MockUnitTypeId.ZERGLING] * 12,
    )
    dec = MacroDecision(Posture.MACRO_EXPAND, TechTarget.LING_BANE, drone_ratio=0.0, target_bases=2, target_gas=0)
    with _patch_sc2_ids():
        asyncio.run(ZergMacroExecutor().execute(bot, dec))
    morphs = [a for a in bot.actions if a[0] == "ability" and a[1] == _MockAbilityId.MORPHTOBANELING_BANELING]
    assert len(morphs) == 4


def test_spire_honors_tech_target_even_with_low_air_f() -> None:
    """TechTarget.SPIRE with air_f=0.10 (<0.15) must still reserve (200, 200) and build Spire once Lair is ready."""
    bot = _FakeBot(
        minerals=200,
        vespene=200,
        larva_count=6,
        structure_types=[
            _MockUnitTypeId.HATCHERY,
            _MockUnitTypeId.LAIR,
            _MockUnitTypeId.SPAWNINGPOOL,
        ],
    )
    dec = MacroDecision(
        posture=Posture.MACRO_EXPAND,
        tech_target=TechTarget.SPIRE,
        drone_ratio=0.5,
        target_bases=2,
        target_gas=0,
        unit_mix=(0.72, 0.10, 0.08, 0.10),
    )
    with _patch_sc2_ids():
        asyncio.run(ZergMacroExecutor().execute(bot, dec))
    assert ("build", _MockUnitTypeId.SPIRE) in bot.actions


def test_roach_warren_reserved_on_two_ready_bases() -> None:
    """RoachWarren must be reserved (150m) on 2 ready bases so 50m Drones/Lings cannot starve it for 145s."""
    bot = _FakeBot(
        minerals=150,
        vespene=50,
        larva_count=6,
        structure_types=[
            _MockUnitTypeId.HATCHERY,
            _MockUnitTypeId.HATCHERY,
            _MockUnitTypeId.SPAWNINGPOOL,
        ],
    )
    dec = MacroDecision(
        posture=Posture.MACRO_EXPAND,
        tech_target=TechTarget.ROACH_RAVAGER,
        drone_ratio=0.85,
        target_bases=2,
        target_gas=0,
        unit_mix=(0.15, 0.85, 0.0, 0.0),
    )
    with _patch_sc2_ids():
        asyncio.run(ZergMacroExecutor().execute(bot, dec))
    assert ("build", _MockUnitTypeId.ROACHWARREN) in bot.actions


def test_hatchery_reservation_2nd_and_3rd_hatch_guards() -> None:
    """_compute_reservation must reserve 300m for 2nd Hatch at 16+ supply and for 3rd+ Hatch
    ONLY when 2 bases are ready, workers >= 24, target_bases >= 3, and posture != DEFEND."""
    ex = ZergMacroExecutor()
    umix = (0.8, 0.2, 0.0, 0.0)

    # 2nd Hatch reserved at 16+ supply on 1 base
    bot_1b = _FakeBot(
        time=60.0,
        minerals=200,
        vespene=0,
        supply_used=16,
        supply_cap=22,
        worker_count=16,
        structure_types=[_MockUnitTypeId.HATCHERY, _MockUnitTypeId.SPAWNINGPOOL],
    )
    assert ex._compute_reservation(
        bot_1b, Posture.MACRO_EXPAND, TechTarget.ECONOMY_QUEEN, umix, _MockUnitTypeId, target_bases=2
    ) == (300, 0)

    # 3rd Hatch reserved when 2 bases ready, workers >= 24, target_bases >= 3, posture != DEFEND
    bot_3rd_ok = _FakeBot(
        time=160.0,
        minerals=200,
        vespene=0,
        supply_used=30,
        supply_cap=44,
        worker_count=24,
        structure_types=[_MockUnitTypeId.HATCHERY, _MockUnitTypeId.HATCHERY, _MockUnitTypeId.SPAWNINGPOOL],
    )
    assert ex._compute_reservation(
        bot_3rd_ok, Posture.MACRO_EXPAND, TechTarget.ECONOMY_QUEEN, umix, _MockUnitTypeId, target_bases=3
    ) == (300, 0)

    # Guard 1: workers < 24 -> must NOT reserve 300m (avoids freezing early 2-base Drones)
    bot_low_workers = _FakeBot(
        time=160.0,
        minerals=200,
        vespene=0,
        supply_used=28,
        supply_cap=44,
        worker_count=23,
        structure_types=[_MockUnitTypeId.HATCHERY, _MockUnitTypeId.HATCHERY, _MockUnitTypeId.SPAWNINGPOOL],
    )
    assert ex._compute_reservation(
        bot_low_workers, Posture.MACRO_EXPAND, TechTarget.ECONOMY_QUEEN, umix, _MockUnitTypeId, target_bases=3
    ) == (0, 0)

    # Guard 2: posture == DEFEND -> must NOT reserve 300m
    assert ex._compute_reservation(
        bot_3rd_ok, Posture.DEFEND, TechTarget.ECONOMY_QUEEN, umix, _MockUnitTypeId, target_bases=3
    ) == (0, 0)


def test_train_queens_runs_before_spend_larva_and_not_starved() -> None:
    """With 150m, 0 Queens, Pool ready, and 4 larva, _train_queens must run before _spend_larva
    and must not be blocked by Hatchery reserved_minerals when total_queens < townhalls."""
    bot = _FakeBot(
        time=160.0,
        minerals=150,
        vespene=0,
        supply_used=30,
        supply_cap=44,
        larva_count=4,
        worker_count=26,
        structure_types=[_MockUnitTypeId.HATCHERY, _MockUnitTypeId.HATCHERY, _MockUnitTypeId.SPAWNINGPOOL],
        army_types=[],
    )
    dec = MacroDecision(
        posture=Posture.MACRO_EXPAND,
        tech_target=TechTarget.ECONOMY_QUEEN,
        drone_ratio=0.95,
        target_bases=3,
        target_gas=0,
        unit_mix=(0.90, 0.10, 0.0, 0.0),
    )
    with _patch_sc2_ids():
        asyncio.run(ZergMacroExecutor().execute(bot, dec))
    trained = [u for kind, u in bot.actions if kind == "train"]
    assert trained and trained[0] == _MockUnitTypeId.QUEEN
    assert _MockUnitTypeId.DRONE not in trained

