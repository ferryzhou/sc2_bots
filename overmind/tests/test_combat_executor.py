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
    ROACH = "ROACH"
    HYDRALISK = "HYDRALISK"
    MARINE = "MARINE"
    STALKER = "STALKER"
    OVERLORD = "OVERLORD"
    BANSHEE = "BANSHEE"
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


def test_ground_only_unit_ignores_closer_flying_enemy() -> None:
    exec_ = ZergCombatExecutor()
    roach = _MockUnit(_MockType.ROACH, dist=0.0, can_attack_air=False)
    overlord = _MockUnit(_MockType.OVERLORD, dist=2.0, is_flying=True)
    marine = _MockUnit(_MockType.MARINE, dist=7.0, is_flying=False)
    enemies = _MockUnits([overlord, marine])
    target = exec_._pick_target(roach, enemies, CombatTactic.KITE_SKIRMISH)
    assert target.type_id == _MockType.MARINE


def test_anti_air_unit_targets_closer_flying_hv_enemy() -> None:
    exec_ = ZergCombatExecutor()
    hydra = _MockUnit(_MockType.HYDRALISK, dist=0.0, can_attack_air=True)
    banshee = _MockUnit(_MockType.BANSHEE, dist=5.0, is_flying=True)
    marine = _MockUnit(_MockType.MARINE, dist=3.0, is_flying=False)
    enemies = _MockUnits([banshee, marine])
    target = exec_._pick_target(hydra, enemies, CombatTactic.FOCUS_HIGH_VALUE)
    assert target.type_id == _MockType.BANSHEE
