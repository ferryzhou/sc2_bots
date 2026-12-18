"""Pure-Python unit tests for ZergCombatExecutor target selection & splash-aware retreat."""

from __future__ import annotations

import math
import sys
import types
from dataclasses import dataclass, field
from enum import Enum

from overmind.bot.combat import ZergCombatExecutor, _main_army_center
from overmind.bot.rl_schema import CombatSnapshot, CombatTactic, Posture


class _MockType(Enum):
    BANELING = "BANELING"
    RAVAGER = "RAVAGER"
    ZERGLING = "ZERGLING"
    ROACH = "ROACH"
    HYDRALISK = "HYDRALISK"
    MARINE = "MARINE"
    STALKER = "STALKER"
    OVERLORD = "OVERLORD"
    OVERSEER = "OVERSEER"
    DRONE = "DRONE"
    LARVA = "LARVA"
    EGG = "EGG"
    QUEEN = "QUEEN"
    SPORECRAWLER = "SPORECRAWLER"
    LURKERMP = "LURKERMP"
    LURKERMPBURROWED = "LURKERMPBURROWED"
    BANSHEE = "BANSHEE"
    VOIDRAY = "VOIDRAY"
    COLOSSUS = "COLOSSUS"
    SIEGETANKSIEGED = "SIEGETANKSIEGED"
    PLANETARYFORTRESS = "PLANETARYFORTRESS"


class _MockAbility(Enum):
    BURROWUP_LURKER = "BURROWUP_LURKER"
    BURROWDOWN_LURKER = "BURROWDOWN_LURKER"
    EFFECT_CORROSIVEBILE = "EFFECT_CORROSIVEBILE"
    TRANSFUSION_TRANSFUSION = "TRANSFUSION_TRANSFUSION"


@dataclass(frozen=True)
class _MockPoint:
    x: float
    y: float

    def distance_to(self, other: object) -> float:
        pos = getattr(other, "position", other)
        return math.hypot(self.x - pos.x, self.y - pos.y)

    def towards(self, other: object, distance: float) -> "_MockPoint":
        pos = getattr(other, "position", other)
        dx = pos.x - self.x
        dy = pos.y - self.y
        d = math.hypot(dx, dy)
        if d == 0:
            return self
        return _MockPoint(self.x + dx / d * distance, self.y + dy / d * distance)


class _TuplePoint(tuple):
    """Mimics python-sc2 Point2 (tuple subclass with .x/.y)."""

    def __new__(cls, xy: tuple[float, float]):
        return super().__new__(cls, (float(xy[0]), float(xy[1])))

    @property
    def x(self) -> float:
        return self[0]

    @property
    def y(self) -> float:
        return self[1]

    def distance_to(self, other: object) -> float:
        pos = getattr(other, "position", other)
        return math.hypot(self.x - pos.x, self.y - pos.y)


@dataclass
class _MockUnit:
    type_id: _MockType
    dist: float = 0.0
    is_flying: bool = False
    can_attack_air: bool = False
    position: object = None
    health_percentage: float = 1.0
    weapon_cooldown: float = 0.0
    ground_range: float = 4.0
    energy: float = 0.0
    is_structure: bool = False
    is_burrowed: bool = False
    movement_speed: float | None = None
    actions: list[tuple] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.position is None:
            self.position = _MockPoint(self.dist, 0.0)

    def distance_to(self, other: object) -> float:
        if isinstance(other, _MockUnit) and self.position.y == 0.0 and other.position.y == 0.0:
            return abs(self.position.x - other.position.x)
        pos = getattr(other, "position", other)
        return math.hypot(self.position.x - pos.x, self.position.y - pos.y)

    def move(self, target: object) -> None:
        self.actions.append(("move", target))

    def attack(self, target: object) -> None:
        self.actions.append(("attack", target))

    def __call__(self, ability: object, target: object = None) -> None:
        self.actions.append(("ability", ability, target))


class _MockUnits(list):
    @property
    def exists(self) -> bool:
        return len(self) > 0

    @property
    def amount(self) -> int:
        return len(self)

    @property
    def first(self) -> _MockUnit:
        return self[0]

    @property
    def ready(self) -> "_MockUnits":
        return self

    @property
    def center(self) -> _MockPoint:
        if not self:
            return _MockPoint(0.0, 0.0)
        return _MockPoint(
            sum(u.position.x for u in self) / len(self),
            sum(u.position.y for u in self) / len(self),
        )

    def __call__(self, type_id: _MockType) -> "_MockUnits":
        return _MockUnits([u for u in self if u.type_id == type_id])

    def filter(self, fn) -> "_MockUnits":
        return _MockUnits([u for u in self if fn(u)])

    def closer_than(self, radius: float, unit: object) -> "_MockUnits":
        return _MockUnits([u for u in self if u.distance_to(unit) < radius])

    def closest_to(self, unit: object) -> _MockUnit:
        return min(self, key=lambda u: u.distance_to(unit))


def _install_sc2_stubs(monkeypatch) -> None:
    sc2_mod = types.ModuleType("sc2")
    ids_mod = types.ModuleType("sc2.ids")
    ab_mod = types.ModuleType("sc2.ids.ability_id")
    ut_mod = types.ModuleType("sc2.ids.unit_typeid")
    ab_mod.AbilityId = _MockAbility
    ut_mod.UnitTypeId = _MockType
    monkeypatch.setitem(sys.modules, "sc2", sc2_mod)
    monkeypatch.setitem(sys.modules, "sc2.ids", ids_mod)
    monkeypatch.setitem(sys.modules, "sc2.ids.ability_id", ab_mod)
    monkeypatch.setitem(sys.modules, "sc2.ids.unit_typeid", ut_mod)


class _StubIntel:
    enemy_memory: dict = {}

    def build_combat_snapshot(self, bot, army, enemies) -> CombatSnapshot:
        return CombatSnapshot(own_value=1500.0, enemy_value=400.0)


class _StubEvaluator:
    def __init__(self, win_prob: float = 0.75, tactic: CombatTactic = CombatTactic.KITE_SKIRMISH) -> None:
        self._win_prob = win_prob
        self._tactic = tactic

    def evaluate(self, snap: CombatSnapshot) -> tuple[float, CombatTactic]:
        return self._win_prob, self._tactic


def _make_mock_bot(
    units: list[_MockUnit],
    enemy_units: list[_MockUnit],
    structures: list[_MockUnit] | None = None,
    townhall_pos: _MockPoint = _MockPoint(10.0, 10.0),
) -> types.SimpleNamespace:
    th = _MockUnit(_MockType.PLANETARYFORTRESS, position=townhall_pos, is_structure=True)
    return types.SimpleNamespace(
        units=_MockUnits(units),
        enemy_units=_MockUnits(enemy_units),
        structures=_MockUnits(structures or []),
        enemy_structures=_MockUnits([]),
        townhalls=_MockUnits([th]),
        workers=_MockUnits([]),
        start_location=townhall_pos,
        enemy_start_locations=[_MockPoint(140.0, 140.0)],
        game_info=types.SimpleNamespace(map_center=_MockPoint(75.0, 75.0)),
        supply_used=80,
        time=200.0,
    )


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


def test_ground_only_unit_returns_none_against_pure_air() -> None:
    exec_ = ZergCombatExecutor()
    roach = _MockUnit(_MockType.ROACH, dist=0.0, can_attack_air=False)
    ling = _MockUnit(_MockType.ZERGLING, dist=0.0, can_attack_air=False)
    voidray = _MockUnit(_MockType.VOIDRAY, dist=4.0, is_flying=True)
    banshee = _MockUnit(_MockType.BANSHEE, dist=6.0, is_flying=True)
    enemies = _MockUnits([voidray, banshee])
    assert exec_._pick_target(roach, enemies, CombatTactic.KITE_SKIRMISH) is None
    assert exec_._pick_target(ling, enemies, CombatTactic.FOCUS_HIGH_VALUE) is None


def test_execute_retreats_ground_only_units_from_pure_air_to_rally(monkeypatch) -> None:
    _install_sc2_stubs(monkeypatch)
    exec_ = ZergCombatExecutor()
    roach = _MockUnit(_MockType.ROACH, position=_MockPoint(60.0, 60.0), can_attack_air=False)
    hydra = _MockUnit(_MockType.HYDRALISK, position=_MockPoint(61.0, 60.0), can_attack_air=True)
    voidray = _MockUnit(_MockType.VOIDRAY, position=_MockPoint(65.0, 60.0), is_flying=True)
    bot = _make_mock_bot(units=[roach, hydra], enemy_units=[voidray])
    expected_rally = bot.townhalls.first.position.towards(bot.game_info.map_center, 6.0)

    exec_.execute(bot, Posture.ATTACK, _StubIntel(), _StubEvaluator(win_prob=0.80))

    assert roach.actions == [("move", expected_rally)]
    assert hydra.actions == [("attack", voidray)]


def test_execute_retreats_ground_only_units_to_nearest_queen_or_spore(monkeypatch) -> None:
    _install_sc2_stubs(monkeypatch)
    exec_ = ZergCombatExecutor()
    roach = _MockUnit(_MockType.ROACH, position=_MockPoint(60.0, 60.0), can_attack_air=False)
    queen = _MockUnit(_MockType.QUEEN, position=_MockPoint(40.0, 40.0), can_attack_air=True)
    spore = _MockUnit(_MockType.SPORECRAWLER, position=_MockPoint(50.0, 55.0), is_structure=True)
    voidray = _MockUnit(_MockType.VOIDRAY, position=_MockPoint(65.0, 60.0), is_flying=True)
    bot = _make_mock_bot(units=[roach, queen], enemy_units=[voidray], structures=[spore])

    exec_.execute(bot, Posture.ATTACK, _StubIntel(), _StubEvaluator(win_prob=0.80))

    assert roach.actions == [("move", spore.position)]


def test_main_army_center_ignores_stray_distant_unit() -> None:
    clump = [
        _MockUnit(_MockType.ROACH, position=_MockPoint(50.0 + i, 50.0))
        for i in range(6)
    ]
    stray = _MockUnit(_MockType.ZERGLING, position=_MockPoint(180.0, 180.0))
    center = _main_army_center(clump + [stray])
    assert isinstance(center, _MockPoint)
    assert abs(center.x - 52.5) < 1e-6
    assert abs(center.y - 50.0) < 1e-6

    # Also verify Point2-like tuple subclasses preserve their type
    tuple_clump = [
        _MockUnit(_MockType.ROACH, position=_TuplePoint((40.0 + i, 30.0)))
        for i in range(5)
    ]
    tuple_stray = _MockUnit(_MockType.ZERGLING, position=_TuplePoint((190.0, 190.0)))
    tcenter = ZergCombatExecutor._main_army_center(tuple_clump + [tuple_stray])
    assert isinstance(tcenter, _TuplePoint)
    assert abs(tcenter.x - 42.0) < 1e-6
    assert abs(tcenter.y - 30.0) < 1e-6


def test_ravager_bile_smart_targeting() -> None:
    ravager = _MockUnit(_MockType.RAVAGER, position=_MockPoint(0.0, 0.0))

    # Sieged / high-value in range -> cast
    tank = _MockUnit(_MockType.SIEGETANKSIEGED, position=_MockPoint(8.0, 0.0))
    colossus = _MockUnit(_MockType.COLOSSUS, position=_MockPoint(7.5, 0.0))
    assert ZergCombatExecutor._should_cast_bile(ravager, tank) is True
    assert ZergCombatExecutor._should_cast_bile(ravager, colossus) is True

    # Out of range (> 9.0) -> skip
    far_tank = _MockUnit(_MockType.SIEGETANKSIEGED, position=_MockPoint(10.5, 0.0))
    assert ZergCombatExecutor._should_cast_bile(ravager, far_tank) is False

    # Lone fast unit -> skip
    lone_ling = _MockUnit(_MockType.ZERGLING, position=_MockPoint(5.0, 0.0))
    lone_stalker = _MockUnit(_MockType.STALKER, position=_MockPoint(6.0, 0.0))
    assert ZergCombatExecutor._should_cast_bile(ravager, lone_ling, _MockUnits([lone_ling])) is False
    assert ZergCombatExecutor._should_cast_bile(ravager, lone_stalker, _MockUnits([lone_stalker])) is False

    # Clumped fast units (>= 3 within 2.5) -> cast
    clump = _MockUnits([
        _MockUnit(_MockType.ZERGLING, position=_MockPoint(5.0, 0.0)),
        _MockUnit(_MockType.ZERGLING, position=_MockPoint(5.5, 0.5)),
        _MockUnit(_MockType.ZERGLING, position=_MockPoint(4.8, -0.5)),
    ])
    assert ZergCombatExecutor._should_cast_bile(ravager, clump[0], clump) is True

    # Non-fast ground unit in range -> cast
    marine = _MockUnit(_MockType.MARINE, position=_MockPoint(6.0, 0.0))
    assert ZergCombatExecutor._should_cast_bile(ravager, marine, _MockUnits([marine])) is True

