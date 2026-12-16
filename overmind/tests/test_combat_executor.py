"""Pure-Python unit tests for ZergCombatExecutor target selection & splash-aware retreat."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from overmind.bot.combat import ZergCombatExecutor
from overmind.bot.rl_schema import CombatTactic


class _MockType(Enum):
    BANELING = "BANELING"
    RAVAGER = "RAVAGER"
    ZERGLING = "ZERGLING"
    MARINE = "MARINE"
    STALKER = "STALKER"
    SIEGETANKSIEGED = "SIEGETANKSIEGED"
    PLANETARYFORTRESS = "PLANETARYFORTRESS"


@dataclass
class _MockUnit:
    type_id: _MockType
    dist: float
    is_flying: bool = False
    can_attack_air: bool = False

    def distance_to(self, other: "_MockUnit") -> float:
        return abs(self.dist - other.dist)


class _MockUnits(list):
    @property
    def exists(self) -> bool:
        return len(self) > 0

    def filter(self, fn) -> "_MockUnits":
        return _MockUnits([u for u in self if fn(u)])

    def closer_than(self, radius: float, unit: _MockUnit) -> "_MockUnits":
        return _MockUnits([u for u in self if u.distance_to(unit) < radius])

    def closest_to(self, unit: _MockUnit) -> _MockUnit:
        return min(self, key=lambda u: u.distance_to(unit))


def test_baneling_prioritizes_light_bio_over_closer_tank() -> None:
    exec_ = ZergCombatExecutor()
    bane = _MockUnit(_MockType.BANELING, dist=0.0)
    tank = _MockUnit(_MockType.SIEGETANKSIEGED, dist=3.0)
    marine = _MockUnit(_MockType.MARINE, dist=6.0)
    enemies = _MockUnits([tank, marine])
    target = exec_._pick_target(bane, enemies, CombatTactic.FOCUS_HIGH_VALUE)
    assert target.type_id == _MockType.MARINE


def test_ravager_prioritizes_sieged_tank_over_closer_marine() -> None:
    exec_ = ZergCombatExecutor()
    ravager = _MockUnit(_MockType.RAVAGER, dist=0.0)
    marine = _MockUnit(_MockType.MARINE, dist=4.0)
    tank = _MockUnit(_MockType.SIEGETANKSIEGED, dist=8.5)
    enemies = _MockUnits([marine, tank])
    target = exec_._pick_target(ravager, enemies, CombatTactic.KITE_SKIRMISH)
    assert target.type_id == _MockType.SIEGETANKSIEGED


def test_ravager_prioritizes_planetary_fortress_for_bile() -> None:
    exec_ = ZergCombatExecutor()
    ravager = _MockUnit(_MockType.RAVAGER, dist=0.0)
    marine = _MockUnit(_MockType.MARINE, dist=5.0)
    pf = _MockUnit(_MockType.PLANETARYFORTRESS, dist=8.0)
    enemies = _MockUnits([marine, pf])
    target = exec_._pick_target(ravager, enemies, CombatTactic.KITE_SKIRMISH)
    assert target.type_id == _MockType.PLANETARYFORTRESS


def test_intel_detects_banshee_and_stargate_air_cloak() -> None:
    from types import SimpleNamespace
    from overmind.bot.intel import ZergIntel

    intel = ZergIntel()
    banshee = SimpleNamespace(
        tag=1,
        type_id=SimpleNamespace(name="BANSHEE"),
        position=(10.0, 10.0),
        is_structure=False,
        is_flying=True,
        is_light=True,
        is_armored=False,
        is_cloaked=True,
    )
    bot = SimpleNamespace(time=300.0, supply_left=10, supply_cap=100, enemy_units=[banshee], enemy_structures=[])
    assert intel.enemy_air_or_cloak_seen is False
    intel.update(bot)
    assert intel.enemy_air_or_cloak_seen is True

    intel2 = ZergIntel()
    sg = SimpleNamespace(type_id=SimpleNamespace(name="STARGATE"))
    bot2 = SimpleNamespace(time=240.0, supply_left=10, supply_cap=100, enemy_units=[], enemy_structures=[sg])
    intel2.update(bot2)
    assert intel2.enemy_air_or_cloak_seen is True
