"""Gate 1: Pure-Python unit tests for CombatCoordinator siege discipline & army grouping (L005).

Verifies Siege Tank / Liberator AG zone detection, safe staging outside siege range,
cohesive commitment, home defense priority, and anti-trickling reinforcement discipline
without requiring the SC2 runtime.
"""

import sys
import unittest
from dataclasses import dataclass, field
from pathlib import Path

ARCHON_DIR = Path(__file__).resolve().parent.parent
if str(ARCHON_DIR) not in sys.path:
    sys.path.insert(0, str(ARCHON_DIR))

from typing import ClassVar

from bot.combat import (
    SIEGE_SAFETY_BUFFER,
    SIEGE_THREAT_RADIUS,
    CombatCoordinator,
    SiegeZone,
    compute_army_cohesion,
    extract_siege_zones,
    find_siege_staging_point,
    is_straggling_reinforcement,
    should_stage_before_siege,
    siege_zones_blocking_approach,
)
from bot.types import EnemyRead, Plan, Posture, SkillContext
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.position import Point2


_NEXT_TAG = 1


def _next_tag() -> int:
    global _NEXT_TAG
    tag = _NEXT_TAG
    _NEXT_TAG += 1
    return tag


@dataclass
class _FakeUnit:
    type_id: UnitID
    position: Point2
    is_cloaked: bool = False
    is_revealed: bool = True
    tag: int = field(default_factory=_next_tag)
    health: float = 80.0
    health_max: float = 80.0
    shield: float = 80.0
    shield_max: float = 80.0
    weapon_cooldown: float = 0.0
    real_speed: float = 4.13
    ground_range: float = 6.0
    air_range: float = 6.0
    radius: float = 0.625
    is_flying: bool = False
    is_structure: bool = False
    is_armored: bool = False
    is_light: bool = False
    attack_upgrade_level: int = 0
    armor_upgrade_level: int = 0
    shield_upgrade_level: int = 0
    armor: float = 0.0
    can_attack: bool = True
    can_attack_ground: bool = True
    can_attack_air: bool = True
    moves: list[Point2] = field(default_factory=list)
    attacks: list[Point2] = field(default_factory=list)

    def distance_to(self, other) -> float:
        pos = other.position if hasattr(other, "position") else other
        return self.position.distance_to(pos)

    def move(self, target: Point2) -> None:
        self.moves.append(target)

    def attack(self, target: Point2) -> None:
        self.attacks.append(target)

    def has_buff(self, _buff) -> bool:
        return False

    def calculate_damage_vs_target(self, _target) -> tuple[float, float, float]:
        return (13.0, 1.34, 6.0)


class _FakeUnitsList(list):
    @property
    def amount(self) -> int:
        return len(self)

    def closest_to(self, pos: Point2) -> _FakeUnit:
        return min(self, key=lambda u: u.position.distance_to(pos))

    def closest_distance_to(self, other) -> float:
        pos = other.position if hasattr(other, "position") else other
        return min(u.position.distance_to(pos) for u in self)


class _RecordingSkill:
    def __init__(self) -> None:
        self.contexts: list[SkillContext] = []

    def execute(self, ctx: SkillContext) -> None:
        self.contexts.append(ctx)


class _FakeMediator:
    def __init__(self, nat: Point2) -> None:
        self.get_own_nat = nat
        self.get_ground_grid = None
        self.get_air_grid = None


class _FakeGameInfo:
    def __init__(self, map_center: Point2) -> None:
        self.map_center = map_center


class _FakeRamp:
    def __init__(self, top_center: Point2) -> None:
        self.top_center = top_center


class _FakeBot:
    SUPPLY_MAP: ClassVar[dict[UnitID, int]] = {
        UnitID.STALKER: 2,
        UnitID.ZEALOT: 2,
        UnitID.IMMORTAL: 4,
        UnitID.COLOSSUS: 6,
        UnitID.OBSERVER: 1,
        UnitID.PROBE: 1,
    }

    def __init__(
        self,
        units: list[_FakeUnit],
        enemy_units: list[_FakeUnit],
        enemy_structures: list[_FakeUnit] | None = None,
        start_location: Point2 | None = None,
        nat: Point2 | None = None,
        map_center: Point2 | None = None,
        time: float = 300.0,
    ) -> None:
        start_location = start_location or Point2((20.0, 20.0))
        nat = nat or Point2((32.0, 32.0))
        map_center = map_center or Point2((80.0, 80.0))
        self.time = time
        self.units = _FakeUnitsList(units)
        self.enemy_units = _FakeUnitsList(enemy_units)
        self.enemy_structures = _FakeUnitsList(enemy_structures or [])
        self.townhalls = _FakeUnitsList(
            [_FakeUnit(UnitID.NEXUS, start_location), _FakeUnit(UnitID.NEXUS, nat)]
        )
        self.workers = _FakeUnitsList([])
        self.start_location = start_location
        self.mediator = _FakeMediator(nat)
        self.game_info = _FakeGameInfo(map_center)
        self.main_base_ramp = _FakeRamp(Point2((26.0, 26.0)))
        self.expansion_locations_list = [Point2((120.0, 120.0))]
        self.enemy_start_locations = [Point2((140.0, 140.0))]

    def calculate_supply_cost(self, unit_type: UnitID) -> int:
        return self.SUPPLY_MAP.get(unit_type, 2)

    def in_pathing_grid(self, _pos: Point2) -> bool:
        return True

    def already_pending_upgrade(self, _upgrade) -> float:
        return 0.0


def _attack_plan(posture: Posture = Posture.ATTACK, attack_supply: int = 24) -> Plan:
    return Plan(
        posture=posture,
        target_workers=50,
        target_bases=3,
        allow_expand=True,
        composition={UnitID.STALKER: 1.0},
        target_gateways=6,
        target_robos=1,
        target_stargates=0,
        target_forges=1,
        want_twilight=True,
        want_robo_bay=False,
        want_observers=1,
        upgrades=(),
        attack_supply=attack_supply,
    )


class SiegeZoneHelperTests(unittest.TestCase):
    def test_extract_siege_zones_filters_only_active_siege_units(self):
        enemies = [
            _FakeUnit(UnitID.SIEGETANKSIEGED, Point2((90.0, 90.0))),
            _FakeUnit(UnitID.LIBERATORAG, Point2((95.0, 85.0))),
            _FakeUnit(UnitID.SIEGETANK, Point2((80.0, 80.0))),
            _FakeUnit(UnitID.LIBERATOR, Point2((85.0, 85.0))),
            _FakeUnit(UnitID.MARINE, Point2((88.0, 88.0))),
            _FakeUnit(UnitID.SIEGETANKSIEGED, Point2((100.0, 100.0)), is_cloaked=True, is_revealed=False),
        ]
        zones = extract_siege_zones(enemies)
        self.assertEqual(len(zones), 2)
        self.assertEqual(zones[0].unit_type, UnitID.SIEGETANKSIEGED)
        self.assertAlmostEqual(zones[0].radius, SIEGE_THREAT_RADIUS[UnitID.SIEGETANKSIEGED])
        self.assertEqual(zones[1].unit_type, UnitID.LIBERATORAG)
        self.assertAlmostEqual(zones[1].radius, SIEGE_THREAT_RADIUS[UnitID.LIBERATORAG])

    def test_siege_zones_blocking_approach_ignores_distant_unrelated_tanks(self):
        on_path = SiegeZone(Point2((80.0, 80.0)), 14.5, UnitID.SIEGETANKSIEGED)
        far_away = SiegeZone(Point2((150.0, 20.0)), 14.5, UnitID.SIEGETANKSIEGED)
        blocking = siege_zones_blocking_approach(
            [on_path, far_away],
            army_center=Point2((50.0, 50.0)),
            objective=Point2((100.0, 100.0)),
        )
        self.assertEqual(blocking, [on_path])

    def test_compute_army_cohesion_distinguishes_grouped_vs_spread(self):
        grouped = [(Point2((60.0 + i * 0.5, 60.0)), 2.0) for i in range(10)]
        centroid, cohesion, supply = compute_army_cohesion(grouped)
        self.assertAlmostEqual(supply, 20.0)
        self.assertAlmostEqual(cohesion, 1.0)
        self.assertLess(centroid.distance_to(Point2((62.25, 60.0))), 0.1)

        # Long conga line spread 15 tiles apart per unit
        spread = [(Point2((20.0 + i * 15.0, 20.0 + i * 15.0)), 2.0) for i in range(6)]
        _, spread_cohesion, spread_supply = compute_army_cohesion(spread)
        self.assertAlmostEqual(spread_supply, 12.0)
        self.assertLess(spread_cohesion, 0.35)

    def test_compute_army_cohesion_main_ball_plus_trailing_reinforcements(self):
        main_ball = [(Point2((80.0, 80.0)), 2.0) for _ in range(8)]
        trailing = [(Point2((30.0, 30.0)), 2.0) for _ in range(4)]
        centroid, cohesion, total_supply = compute_army_cohesion(main_ball + trailing)
        self.assertAlmostEqual(total_supply, 24.0)
        self.assertAlmostEqual(cohesion, 16.0 / 24.0, places=3)
        self.assertLess(centroid.distance_to(Point2((80.0, 80.0))), 0.1)

    def test_find_siege_staging_point_stays_outside_tank_and_liberator_zones(self):
        tank = SiegeZone(Point2((100.0, 100.0)), 14.5, UnitID.SIEGETANKSIEGED)
        lib = SiegeZone(Point2((92.0, 104.0)), 11.0, UnitID.LIBERATORAG)
        retreat = Point2((30.0, 30.0))
        objective = Point2((120.0, 120.0))

        staging = find_siege_staging_point([tank, lib], objective, retreat)
        self.assertGreater(staging.distance_to(tank.position), 14.0)
        self.assertGreaterEqual(staging.distance_to(tank.position), tank.radius + SIEGE_SAFETY_BUFFER - 0.1)
        self.assertGreaterEqual(staging.distance_to(lib.position), lib.radius + SIEGE_SAFETY_BUFFER - 0.1)
        # Staging point should be closer to our retreat side than the tank is
        self.assertLess(staging.distance_to(retreat), tank.position.distance_to(retreat))

    def test_find_siege_staging_point_respects_pathable_fn(self):
        tank = SiegeZone(Point2((100.0, 100.0)), 14.5, UnitID.SIEGETANKSIEGED)
        retreat = Point2((40.0, 100.0))
        objective = Point2((120.0, 100.0))

        # Block the straight-line corridor (y near 100) so it must pick an angled safe point
        def pathable(p: Point2) -> bool:
            return abs(p.y - 100.0) >= 4.0

        staging = find_siege_staging_point([tank], objective, retreat, pathable_fn=pathable)
        self.assertTrue(pathable(staging))
        self.assertGreater(staging.distance_to(tank.position), 14.0)

    def test_should_stage_before_siege_decisions(self):
        zones = [SiegeZone(Point2((95.0, 95.0)), 14.5, UnitID.SIEGETANKSIEGED)]

        # Spread-out army approaching siege -> stages
        self.assertTrue(
            should_stage_before_siege(
                is_attacking=True,
                home_threat_value=0.0,
                posture=Posture.ATTACK,
                siege_zones=zones,
                army_supply=30.0,
                attack_supply=24.0,
                cohesion=0.55,
            )
        )

        # Low-supply trickle approaching siege -> stages even if tightly grouped
        self.assertTrue(
            should_stage_before_siege(
                is_attacking=True,
                home_threat_value=0.0,
                posture=Posture.ATTACK,
                siege_zones=zones,
                army_supply=10.0,
                attack_supply=24.0,
                cohesion=1.0,
            )
        )

        # Cohesive army with sufficient supply -> commits
        self.assertFalse(
            should_stage_before_siege(
                is_attacking=True,
                home_threat_value=0.0,
                posture=Posture.ATTACK,
                siege_zones=zones,
                army_supply=28.0,
                attack_supply=24.0,
                cohesion=0.90,
            )
        )

        # Home defense NEVER stages
        self.assertFalse(
            should_stage_before_siege(
                is_attacking=True,
                home_threat_value=400.0,
                posture=Posture.ATTACK,
                siege_zones=zones,
                army_supply=10.0,
                attack_supply=24.0,
                cohesion=0.40,
            )
        )
        self.assertFalse(
            should_stage_before_siege(
                is_attacking=True,
                home_threat_value=0.0,
                posture=Posture.DEFEND,
                siege_zones=zones,
                army_supply=10.0,
                attack_supply=24.0,
                cohesion=0.40,
            )
        )

        # No-siege attack NEVER stalls
        self.assertFalse(
            should_stage_before_siege(
                is_attacking=True,
                home_threat_value=0.0,
                posture=Posture.ATTACK,
                siege_zones=[],
                army_supply=10.0,
                attack_supply=24.0,
                cohesion=0.35,
            )
        )

    def test_is_straggling_reinforcement(self):
        main_centroid = Point2((80.0, 80.0))
        objective = Point2((120.0, 120.0))

        self.assertTrue(is_straggling_reinforcement(Point2((30.0, 30.0)), main_centroid, objective))
        self.assertFalse(is_straggling_reinforcement(Point2((75.0, 75.0)), main_centroid, objective))
        # Ahead of the main ball (closer to objective) is not a trailing reinforcement
        self.assertFalse(is_straggling_reinforcement(Point2((100.0, 100.0)), main_centroid, objective))


class CombatCoordinatorSiegeIntegrationTests(unittest.TestCase):
    def _make_coord(self) -> tuple[CombatCoordinator, _RecordingSkill]:
        coord = CombatCoordinator()
        rec = _RecordingSkill()
        coord._by_unit = {UnitID.STALKER: rec, UnitID.ZEALOT: rec}
        return coord, rec

    def test_spread_out_army_stages_outside_siege_range_and_pulls_back_exposed_units(self):
        """L005 invariant: spread-out army approaching SIEGETANKSIEGED stages > 14.0 away."""
        tank_pos = Point2((100.0, 100.0))
        exposed_stalker = _FakeUnit(UnitID.STALKER, Point2((92.0, 92.0)))  # inside 14.5 tank radius
        mid_stalkers = [_FakeUnit(UnitID.STALKER, Point2((72.0, 72.0))) for _ in range(5)]
        trailing_stalkers = [_FakeUnit(UnitID.STALKER, Point2((35.0, 35.0))) for _ in range(6)]
        units = [exposed_stalker] + mid_stalkers + trailing_stalkers

        enemies = [_FakeUnit(UnitID.SIEGETANKSIEGED, tank_pos)]
        structures = [_FakeUnit(UnitID.COMMANDCENTER, Point2((115.0, 115.0)))]
        bot = _FakeBot(units=units, enemy_units=enemies, enemy_structures=structures)

        coord, rec = self._make_coord()
        coord.step(bot, _attack_plan(attack_supply=24), EnemyRead(race="Terran", seen_siege_tanks=True))

        self.assertTrue(coord._staging_for_siege)
        self.assertEqual(len(exposed_stalker.moves), 1)
        staging_pt = exposed_stalker.moves[0]
        self.assertGreater(staging_pt.distance_to(tank_pos), 14.0)

        self.assertTrue(rec.contexts)
        for ctx in rec.contexts:
            self.assertEqual(ctx.posture, Posture.HOLD)
            self.assertGreater(ctx.target.distance_to(tank_pos), 14.0)

    def test_cohesive_army_with_sufficient_supply_commits_into_siege_line(self):
        """L005 invariant: grouped army with critical mass commits directly to objective."""
        tank_pos = Point2((100.0, 100.0))
        obj_pos = Point2((115.0, 115.0))
        # 14 Stalkers (28 supply >= 24 * 0.85) tightly grouped at staging edge
        units = [_FakeUnit(UnitID.STALKER, Point2((80.0 + (i % 3), 80.0 + (i // 3)))) for i in range(14)]
        enemies = [_FakeUnit(UnitID.SIEGETANKSIEGED, tank_pos)]
        structures = [_FakeUnit(UnitID.COMMANDCENTER, obj_pos)]
        bot = _FakeBot(units=units, enemy_units=enemies, enemy_structures=structures)

        coord, rec = self._make_coord()
        coord.step(bot, _attack_plan(attack_supply=24), EnemyRead(race="Terran", seen_siege_tanks=True))

        self.assertFalse(coord._staging_for_siege)
        self.assertEqual(len(rec.contexts), 1)
        self.assertEqual(rec.contexts[0].posture, Posture.ATTACK)
        self.assertEqual(rec.contexts[0].target, obj_pos)

    def test_home_defense_never_delayed_by_siege_staging(self):
        """Home defense (home_threat_value > 0) must immediately engage home threat."""
        home_enemy_pos = Point2((36.0, 36.0))
        tank_pos = Point2((55.0, 55.0))
        units = [
            _FakeUnit(UnitID.STALKER, Point2((30.0, 30.0))),
            _FakeUnit(UnitID.STALKER, Point2((70.0, 70.0))),
            _FakeUnit(UnitID.STALKER, Point2((22.0, 22.0))),
        ]
        enemies = [
            _FakeUnit(UnitID.MARINE, home_enemy_pos),
            _FakeUnit(UnitID.SIEGETANKSIEGED, tank_pos),
        ]
        bot = _FakeBot(units=units, enemy_units=enemies)

        coord, rec = self._make_coord()
        coord.step(
            bot,
            _attack_plan(posture=Posture.ATTACK, attack_supply=24),
            EnemyRead(race="Terran", home_threat_value=500.0, seen_siege_tanks=True),
        )

        self.assertFalse(coord._staging_for_siege)
        self.assertEqual(len(rec.contexts), 1)
        self.assertEqual(rec.contexts[0].target, home_enemy_pos)

    def test_no_siege_attack_commits_cleanly_and_rallies_straggling_reinforcements(self):
        """No-siege attacks never stall; trailing reinforcements rally to main ball centroid."""
        obj_pos = Point2((120.0, 120.0))
        main_units = [_FakeUnit(UnitID.STALKER, Point2((85.0, 85.0))) for _ in range(8)]
        reinforcement = _FakeUnit(UnitID.STALKER, Point2((30.0, 30.0)))
        enemies = [_FakeUnit(UnitID.MARINE, Point2((110.0, 110.0)))]
        structures = [_FakeUnit(UnitID.COMMANDCENTER, obj_pos)]
        bot = _FakeBot(units=main_units + [reinforcement], enemy_units=enemies, enemy_structures=structures)

        coord, rec = self._make_coord()
        coord.step(bot, _attack_plan(attack_supply=24), EnemyRead(race="Terran", seen_bio=True))

        self.assertFalse(coord._staging_for_siege)
        self.assertEqual(len(rec.contexts), 2)
        targets_by_unit = {id(u): ctx.target for ctx in rec.contexts for u in ctx.units}
        for u in main_units:
            self.assertEqual(targets_by_unit[id(u)], obj_pos)
        self.assertLess(targets_by_unit[id(reinforcement)].distance_to(Point2((85.0, 85.0))), 0.1)

    def test_staging_hysteresis_and_liberator_ag_transition(self):
        """Spread army stages outside LIBERATORAG, holds through hysteresis, then commits once grouped."""
        lib_pos = Point2((100.0, 100.0))
        obj_pos = Point2((115.0, 115.0))
        enemies = [_FakeUnit(UnitID.LIBERATORAG, lib_pos)]
        structures = [_FakeUnit(UnitID.COMMANDCENTER, obj_pos)]
        plan = _attack_plan(attack_supply=24)
        intel = EnemyRead(race="Terran", seen_mech=True)
        coord, rec = self._make_coord()

        # Tick 1: 9 Stalkers at front, 5 far behind -> cohesion = 9/14 = 0.643 < 0.75 -> enters staging
        front = [_FakeUnit(UnitID.STALKER, Point2((84.0, 84.0))) for _ in range(9)]
        back = [_FakeUnit(UnitID.STALKER, Point2((40.0, 40.0))) for _ in range(5)]
        bot1 = _FakeBot(units=front + back, enemy_units=enemies, enemy_structures=structures)
        coord.step(bot1, plan, intel)
        self.assertTrue(coord._staging_for_siege)
        self.assertGreater(rec.contexts[-1].target.distance_to(lib_pos), 11.0)

        # Tick 2: 11 Stalkers grouped, 3 still behind -> cohesion = 11/14 = 0.786 (< 0.82 exit) -> stays staging
        rec.contexts.clear()
        front2 = [_FakeUnit(UnitID.STALKER, Point2((84.0, 84.0))) for _ in range(11)]
        back2 = [_FakeUnit(UnitID.STALKER, Point2((45.0, 45.0))) for _ in range(3)]
        bot2 = _FakeBot(units=front2 + back2, enemy_units=enemies, enemy_structures=structures)
        coord.step(bot2, plan, intel)
        self.assertTrue(coord._staging_for_siege)

        # Tick 3: 13 Stalkers grouped, 1 behind -> cohesion = 13/14 = 0.929 >= 0.82 -> commits together
        rec.contexts.clear()
        front3 = [_FakeUnit(UnitID.STALKER, Point2((84.0, 84.0))) for _ in range(13)]
        back3 = [_FakeUnit(UnitID.STALKER, Point2((45.0, 45.0))) for _ in range(1)]
        bot3 = _FakeBot(units=front3 + back3, enemy_units=enemies, enemy_structures=structures)
        coord.step(bot3, plan, intel)
        self.assertFalse(coord._staging_for_siege)
        main_targets = {ctx.target for ctx in rec.contexts if len(ctx.units) == 13}
        self.assertEqual(main_targets, {obj_pos})

    def test_find_siege_staging_point_handles_strict_map_bounds_near_edge(self):
        """Regression (Wave 1 Challenge 1): out-of-bounds PixelMap AssertionError near map edge must not crash."""
        tank = SiegeZone(Point2((15.0, 80.0)), 14.5, UnitID.SIEGETANKSIEGED)

        def strict_bounds_grid(p: Point2) -> bool:
            rx, ry = round(p.x), round(p.y)
            assert 0 <= rx < 160, f"x is {rx}, width is 160"
            assert 0 <= ry < 160, f"y is {ry}, height is 160"
            return True

        staging = find_siege_staging_point(
            [tank],
            objective=Point2((25.0, 80.0)),
            retreat_point=Point2((5.0, 80.0)),
            pathable_fn=strict_bounds_grid,
        )
        self.assertIsInstance(staging, Point2)
        self.assertTrue(strict_bounds_grid(staging))

    def test_real_stalker_skill_stages_outside_siege_line_instead_of_attacking_tank(self):
        """Regression (Wave 1 Finding 1): real StalkerSkill moves to staging_point (>14 from tank), not tank position."""
        tank_pos = Point2((100.0, 100.0))
        mid = [_FakeUnit(UnitID.STALKER, Point2((72.0, 72.0))) for _ in range(5)]
        back = [_FakeUnit(UnitID.STALKER, Point2((35.0, 35.0))) for _ in range(6)]
        enemies = [_FakeUnit(UnitID.SIEGETANKSIEGED, tank_pos)]
        structures = [_FakeUnit(UnitID.COMMANDCENTER, Point2((115.0, 115.0)), is_structure=True)]
        bot = _FakeBot(units=mid + back, enemy_units=enemies, enemy_structures=structures)

        # Use real CombatCoordinator with real StalkerSkill (do NOT replace _by_unit)
        coord = CombatCoordinator()
        coord.step(bot, _attack_plan(attack_supply=24), EnemyRead(race="Terran", seen_siege_tanks=True))

        self.assertTrue(coord._staging_for_siege)
        for u in mid + back:
            orders = u.moves + u.attacks
            self.assertTrue(orders, "Expected staging order from real StalkerSkill")
            self.assertGreater(orders[-1].distance_to(tank_pos), 14.0)

    def test_real_stalker_skill_anti_trickle_rallies_reinforcement_to_main_centroid(self):
        """Regression (Wave 1 Finding 1): real StalkerSkill rallies straggling reinforcement to main_centroid."""
        obj_pos = Point2((120.0, 120.0))
        main_pos = Point2((85.0, 85.0))
        main_units = [_FakeUnit(UnitID.STALKER, main_pos) for _ in range(8)]
        reinforcement = _FakeUnit(UnitID.STALKER, Point2((30.0, 30.0)))
        enemy_pos = Point2((110.0, 110.0))
        enemies = [_FakeUnit(UnitID.MARINE, enemy_pos)]
        structures = [_FakeUnit(UnitID.COMMANDCENTER, obj_pos, is_structure=True)]
        bot = _FakeBot(units=main_units + [reinforcement], enemy_units=enemies, enemy_structures=structures)

        coord = CombatCoordinator()
        coord.step(bot, _attack_plan(attack_supply=24), EnemyRead(race="Terran", seen_bio=True))

        self.assertFalse(coord._staging_for_siege)
        reinf_orders = reinforcement.moves + reinforcement.attacks
        self.assertTrue(reinf_orders, "Expected rally order for reinforcement")
        self.assertLess(reinf_orders[-1].distance_to(main_pos), 1.0)

    def test_mid_breach_warpin_at_home_does_not_abort_breach_into_staging(self):
        """Regression (Wave 1 Challenge 3): warping in reinforcements at home mid-breach must not flip _staging_for_siege."""
        tank_pos = Point2((100.0, 100.0))
        obj_pos = Point2((115.0, 115.0))
        enemies = [_FakeUnit(UnitID.SIEGETANKSIEGED, tank_pos)]
        structures = [_FakeUnit(UnitID.COMMANDCENTER, obj_pos, is_structure=True)]
        plan = _attack_plan(attack_supply=56)
        intel = EnemyRead(race="Terran", seen_siege_tanks=True)
        coord, _ = self._make_coord()

        # Tick 1: 21 front Stalkers (42 supply) inside tank range + 4 back (8 supply) -> commits
        front = [_FakeUnit(UnitID.STALKER, Point2((92.0, 92.0))) for _ in range(21)]
        back = [_FakeUnit(UnitID.STALKER, Point2((32.0, 32.0))) for _ in range(4)]
        bot1 = _FakeBot(units=front + back, enemy_units=enemies, enemy_structures=structures)
        coord.step(bot1, plan, intel)
        self.assertFalse(coord._staging_for_siege)

        # Tick 2: 4 fresh Stalkers warp in at natural -> cohesion drops below 0.75, but breach must NOT abort
        warp_ins = [_FakeUnit(UnitID.STALKER, Point2((32.0, 32.0))) for _ in range(4)]
        bot2 = _FakeBot(units=front + back + warp_ins, enemy_units=enemies, enemy_structures=structures)
        coord.step(bot2, plan, intel)
        self.assertFalse(coord._staging_for_siege)
        for u in front:
            self.assertEqual(u.moves, [], "Front breaching units must not be move-commanded away under tank fire")


if __name__ == "__main__":
    unittest.main(verbosity=2)
