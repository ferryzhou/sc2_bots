"""Black-box acceptance & integrity tests for the 19 UnitSkills and combined-arms contracts."""

import ast
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
ARCHON_DIR = REPO_ROOT / "archon"
for p in (str(REPO_ROOT), str(ARCHON_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from sc2.ids.effect_id import EffectId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.position import Point2, Rect

from bot.skills.registry import build_skill_registry
from bot.types import Posture, SkillContext
from micro_arena.runner import load_scenarios

_FLYING_TYPES = {
    UnitID.PHOENIX,
    UnitID.VOIDRAY,
    UnitID.ORACLE,
    UnitID.CARRIER,
    UnitID.TEMPEST,
    UnitID.MOTHERSHIP,
    UnitID.OBSERVER,
    UnitID.OBSERVERSIEGEMODE,
    UnitID.WARPPRISM,
    UnitID.WARPPRISMPHASING,
    UnitID.INTERCEPTOR,
    UnitID.MUTALISK,
    UnitID.CORRUPTOR,
    UnitID.BROODLORD,
    UnitID.VIKINGFIGHTER,
    UnitID.MEDIVAC,
    UnitID.RAVEN,
    UnitID.BANSHEE,
    UnitID.LIBERATOR,
    UnitID.LIBERATORAG,
}

_DEFAULT_STATS: dict[UnitID, dict[str, object]] = {
    UnitID.ADEPT: dict(hp=70.0, shield=70.0, ground_range=4.0, air_range=0.0, can_attack_air=False, radius=0.5, speed=3.5),
    UnitID.ARCHON: dict(hp=10.0, shield=350.0, ground_range=3.0, air_range=3.0, radius=1.0, speed=3.94, is_massive=True, is_psionic=True),
    UnitID.CARRIER: dict(hp=300.0, shield=150.0, ground_range=8.0, air_range=8.0, radius=1.25, speed=2.62, is_armored=True, is_massive=True),
    UnitID.COLOSSUS: dict(hp=200.0, shield=150.0, ground_range=7.0, air_range=0.0, can_attack_air=False, radius=1.0, speed=3.15, is_armored=True, is_massive=True),
    UnitID.DARKTEMPLAR: dict(hp=40.0, shield=80.0, ground_range=0.1, air_range=0.0, can_attack_air=False, radius=0.375, speed=3.94, is_light=True, is_biological=True),
    UnitID.DISRUPTOR: dict(hp=100.0, shield=100.0, ground_range=0.0, air_range=0.0, can_attack=False, can_attack_ground=False, can_attack_air=False, radius=0.5, speed=3.15, is_armored=True),
    UnitID.DISRUPTORPHASED: dict(hp=100.0, shield=100.0, ground_range=0.0, air_range=0.0, can_attack=False, can_attack_ground=False, can_attack_air=False, radius=0.5, speed=5.95),
    UnitID.HIGHTEMPLAR: dict(hp=40.0, shield=40.0, ground_range=6.0, air_range=0.0, can_attack_air=False, radius=0.375, speed=2.62, energy=125.0, energy_max=200.0, is_light=True, is_biological=True, is_psionic=True),
    UnitID.IMMORTAL: dict(hp=200.0, shield=100.0, ground_range=6.0, air_range=0.0, can_attack_air=False, radius=0.625, speed=3.15, is_armored=True),
    UnitID.MOTHERSHIP: dict(hp=350.0, shield=350.0, ground_range=7.0, air_range=7.0, radius=1.375, speed=2.62, energy=125.0, energy_max=200.0, is_armored=True, is_massive=True),
    UnitID.OBSERVER: dict(hp=40.0, shield=20.0, ground_range=0.0, air_range=0.0, can_attack=False, can_attack_ground=False, can_attack_air=False, radius=0.5, speed=2.62, is_light=True),
    UnitID.OBSERVERSIEGEMODE: dict(hp=40.0, shield=20.0, ground_range=0.0, air_range=0.0, can_attack=False, can_attack_ground=False, can_attack_air=False, radius=0.5, speed=0.0, is_light=True),
    UnitID.ORACLE: dict(hp=100.0, shield=60.0, ground_range=4.0, air_range=0.0, can_attack_air=False, radius=0.625, speed=5.6, energy=100.0, energy_max=200.0, is_armored=True),
    UnitID.PHOENIX: dict(hp=120.0, shield=60.0, ground_range=0.0, air_range=5.0, can_attack_ground=False, can_attack_air=True, radius=0.75, speed=5.95, energy=100.0, energy_max=200.0, is_light=True),
    UnitID.PROBE: dict(hp=20.0, shield=20.0, ground_range=0.1, air_range=0.0, can_attack_air=False, radius=0.375, speed=3.94, is_light=True),
    UnitID.SENTRY: dict(hp=40.0, shield=40.0, ground_range=5.0, air_range=5.0, radius=0.5, speed=3.15, energy=125.0, energy_max=200.0, is_light=True),
    UnitID.STALKER: dict(hp=80.0, shield=80.0, ground_range=6.0, air_range=6.0, radius=0.625, speed=4.13, is_armored=True),
    UnitID.TEMPEST: dict(hp=200.0, shield=100.0, ground_range=10.0, air_range=14.0, radius=1.125, speed=3.15, is_armored=True, is_massive=True),
    UnitID.VOIDRAY: dict(hp=150.0, shield=100.0, ground_range=6.0, air_range=6.0, radius=1.0, speed=3.85, is_armored=True),
    UnitID.WARPPRISM: dict(hp=80.0, shield=100.0, ground_range=0.0, air_range=0.0, can_attack=False, can_attack_ground=False, can_attack_air=False, radius=0.75, speed=4.13, is_armored=True, cargo_max=8),
    UnitID.WARPPRISMPHASING: dict(hp=80.0, shield=100.0, ground_range=0.0, air_range=0.0, can_attack=False, can_attack_ground=False, can_attack_air=False, radius=0.75, speed=0.0, is_armored=True, cargo_max=8),
    UnitID.ZEALOT: dict(hp=100.0, shield=50.0, ground_range=0.1, air_range=0.0, can_attack_air=False, radius=0.5, speed=3.15, is_light=True, is_biological=True),
    UnitID.ZERGLING: dict(hp=35.0, shield=0.0, ground_range=0.1, air_range=0.0, can_attack_air=False, radius=0.375, speed=4.13, is_light=True, is_biological=True),
    UnitID.MARINE: dict(hp=45.0, shield=0.0, ground_range=5.0, air_range=5.0, radius=0.375, speed=3.15, is_light=True, is_biological=True),
    UnitID.ROACH: dict(hp=145.0, shield=0.0, ground_range=4.0, air_range=0.0, can_attack_air=False, radius=0.625, speed=3.15, is_armored=True, is_biological=True),
    UnitID.MUTALISK: dict(hp=120.0, shield=0.0, ground_range=3.0, air_range=3.0, radius=0.5, speed=5.6, is_light=True, is_biological=True),
    UnitID.GHOST: dict(hp=100.0, shield=0.0, ground_range=6.0, air_range=6.0, radius=0.375, speed=3.94, energy=100.0, energy_max=200.0, is_biological=True, is_psionic=True),
}


class _MockUnit:
    """Black-box mock satisfying python-sc2 Unit surface used by UnitSkills."""

    def __init__(
        self,
        type_id: UnitID,
        x: float,
        y: float,
        *,
        tag: int = 1,
        is_mine: bool = True,
        hp: float | None = None,
        hp_max: float | None = None,
        shield: float | None = None,
        shield_max: float | None = None,
        energy: float | None = None,
        weapon_cooldown: float = 0.0,
        is_cloaked: bool = False,
        is_burrowed: bool = False,
        is_revealed: bool = True,
        cargo_used: int = 0,
    ) -> None:
        stats = _DEFAULT_STATS.get(type_id, {})
        self.type_id = type_id
        self.tag = tag
        self.position = Point2((x, y))
        self.position3d = (x, y, 10.0)
        self.position_tuple = (x, y)
        self.is_mine = is_mine
        self.is_enemy = not is_mine
        self.is_flying = type_id in _FLYING_TYPES
        self.is_structure = False
        self.is_hallucination = False
        self.is_snapshot = False
        self.is_memory = False
        self.is_ready = True
        self.is_active = True
        self.build_progress = 1.0

        base_hp = float(stats.get("hp", 100.0))
        base_shield = float(stats.get("shield", 0.0))
        self.health_max = float(hp_max if hp_max is not None else base_hp)
        self.health = float(hp if hp is not None else self.health_max)
        self.shield_max = float(shield_max if shield_max is not None else base_shield)
        self.shield = float(shield if shield is not None else self.shield_max)
        self.energy_max = float(stats.get("energy_max", 0.0))
        self.energy = float(energy if energy is not None else stats.get("energy", 0.0))

        self.ground_range = float(stats.get("ground_range", 5.0))
        self.air_range = float(stats.get("air_range", 0.0))
        self.can_attack_ground = bool(stats.get("can_attack_ground", self.ground_range > 0.0))
        self.can_attack_air = bool(stats.get("can_attack_air", self.air_range > 0.0))
        self.can_attack = bool(stats.get("can_attack", self.can_attack_ground or self.can_attack_air))
        self.radius = float(stats.get("radius", 0.5))
        self.real_speed = float(stats.get("speed", 3.5))
        self.movement_speed = self.real_speed
        self.sight_range = 10.0

        self.is_armored = bool(stats.get("is_armored", False))
        self.is_light = bool(stats.get("is_light", False))
        self.is_biological = bool(stats.get("is_biological", False))
        self.is_massive = bool(stats.get("is_massive", False))
        self.is_mechanical = bool(stats.get("is_mechanical", False))
        self.is_psionic = bool(stats.get("is_psionic", False))

        self.is_cloaked = is_cloaked
        self.is_burrowed = is_burrowed
        self.is_revealed = is_revealed
        self.is_detector = type_id in {UnitID.OBSERVER, UnitID.OBSERVERSIEGEMODE, UnitID.RAVEN}
        self.weapon_cooldown = float(weapon_cooldown)
        self.attack_upgrade_level = 0
        self.armor = 0
        self.armor_upgrade_level = 0
        self.shield_upgrade_level = 0

        self.cargo_max = int(stats.get("cargo_max", 0))
        self.cargo_used = int(cargo_used)
        self.cargo_size = 2
        self.passengers = []
        self.orders = []
        self.order_target = None
        self.buffs = set()
        self.is_attacking = False
        self.is_moving = False
        self.is_idle = True
        self.facing = 0.0
        self.commands: list[tuple] = []

    @property
    def health_percentage(self) -> float:
        return self.health / self.health_max if self.health_max > 0 else 0.0

    @property
    def shield_percentage(self) -> float:
        return self.shield / self.shield_max if self.shield_max > 0 else 0.0

    @property
    def shield_health_percentage(self) -> float:
        total_max = self.health_max + self.shield_max
        return (self.health + self.shield) / total_max if total_max > 0 else 0.0

    @property
    def energy_percentage(self) -> float:
        return self.energy / self.energy_max if self.energy_max > 0 else 0.0

    @property
    def weapon_ready(self) -> bool:
        return self.can_attack and self.weapon_cooldown <= 0.0

    @property
    def cargo_left(self) -> int:
        return max(0, self.cargo_max - self.cargo_used)

    @property
    def has_cargo(self) -> bool:
        return self.cargo_used > 0

    def has_buff(self, buff) -> bool:
        return buff in self.buffs

    def is_using_ability(self, ability) -> bool:
        return False

    def distance_to(self, other) -> float:
        pos = other.position if hasattr(other, "position") else other
        return self.position.distance_to(pos)

    def distance_to_squared(self, other) -> float:
        d = self.distance_to(other)
        return d * d

    def target_in_range(self, enemy, bonus_distance: float = 0.0) -> bool:
        if enemy.is_flying and not self.can_attack_air:
            return False
        if not enemy.is_flying and not self.can_attack_ground:
            return False
        rng = self.air_range if enemy.is_flying else self.ground_range
        return self.distance_to(enemy) <= rng + self.radius + enemy.radius + bonus_distance

    def in_ability_cast_range(self, ability, target, bonus_distance: float = 0.0) -> bool:
        return self.distance_to(target) <= 9.0 + bonus_distance

    def is_facing(self, other, angle_error: float = 0.3) -> bool:
        return True

    def move(self, dest) -> None:
        self.commands.append(("move", dest))

    def attack(self, target) -> None:
        self.commands.append(("attack", target))

    def stop(self) -> None:
        self.commands.append(("stop", None))

    def hold_position(self) -> None:
        self.commands.append(("hold_position", None))

    def patrol(self, dest) -> None:
        self.commands.append(("patrol", dest))

    def gather(self, target) -> None:
        self.commands.append(("gather", target))

    def return_resource(self) -> None:
        self.commands.append(("return_resource", None))

    def smart(self, target) -> None:
        self.commands.append(("smart", target))

    def __call__(self, ability, target=None) -> None:
        self.commands.append((ability, target))


def _make_enemy_pack(base_x: float = 24.0, base_y: float = 20.0) -> list[_MockUnit]:
    return [
        _MockUnit(UnitID.ZERGLING, base_x, base_y, tag=1001, is_mine=False),
        _MockUnit(UnitID.MARINE, base_x + 0.5, base_y + 0.5, tag=1002, is_mine=False),
        _MockUnit(UnitID.ROACH, base_x + 1.0, base_y - 0.5, tag=1003, is_mine=False),
        _MockUnit(UnitID.MUTALISK, base_x + 0.8, base_y + 0.8, tag=1004, is_mine=False),
        _MockUnit(UnitID.GHOST, base_x + 1.5, base_y, tag=1005, is_mine=False, energy=120.0),
        _MockUnit(
            UnitID.DARKTEMPLAR,
            base_x + 0.2,
            base_y - 0.8,
            tag=1006,
            is_mine=False,
            is_cloaked=True,
            is_revealed=False,
        ),
    ]


class CombinedArmsAcceptanceTests(unittest.TestCase):
    def test_all_19_skills_execute_cleanly_on_minimal_mock_bot(self):
        by_unit, by_name = build_skill_registry()
        self.assertEqual(len(by_name), 19)
        self.assertIn(UnitID.STALKER, by_unit)
        self.assertIn(UnitID.PROBE, by_unit)
        for skill in by_name.values():
            self.assertGreater(len(skill.unit_types), 0)

        minimal_bot = SimpleNamespace(time=10.0, state=SimpleNamespace(game_loop=None))
        for posture in (Posture.ATTACK, Posture.DEFEND):
            for skill_idx, skill in enumerate(by_name.values(), start=1):
                for ut in skill.unit_types:
                    u = _MockUnit(ut, 20.0, 20.0, tag=skill_idx, is_mine=True)
                    ally_imm = _MockUnit(UnitID.IMMORTAL, 20.5, 20.0, tag=900, is_mine=True, hp=80.0)
                    ctx_min = SkillContext(
                        bot=minimal_bot,
                        units=[u],
                        allies=[u, ally_imm],
                        enemies=_make_enemy_pack(24.0, 20.0),
                        target=Point2((24.0, 20.0)),
                        retreat_point=Point2((10.0, 20.0)),
                        posture=posture,
                        grid=None,
                        air_grid=None,
                        in_arena=False,
                    )
                    skill.execute(ctx_min)

                    ctx_empty = SkillContext(
                        bot=minimal_bot,
                        units=[u],
                        allies=[u],
                        enemies=[],
                        target=Point2((24.0, 20.0)),
                        retreat_point=Point2((10.0, 20.0)),
                        posture=posture,
                        grid=None,
                        air_grid=None,
                        in_arena=False,
                    )
                    skill.execute(ctx_empty)

    def test_all_19_skills_execute_cleanly_on_micro_arena_bot(self):
        _, by_name = build_skill_registry()
        self.assertEqual(len(by_name), 19)

        arena_bot = SimpleNamespace(
            time=10.0,
            minerals=200,
            state=SimpleNamespace(game_loop=10, effects=[], upgrades=set()),
            client=SimpleNamespace(game_step=4),
            game_info=SimpleNamespace(playable_area=Rect((0, 0, 64, 64))),
            in_pathing_grid=lambda _pt: True,
            already_pending_upgrade=lambda _u: 0.0,
            townhalls=[],
            enemy_start_locations=[Point2((50.0, 50.0))],
            workers=[],
            mineral_field=[],
            enemy_structures=[],
        )
        for tick_loop, tick_time in ((10, 10.0), (14, 10.4)):
            arena_bot.state.game_loop = tick_loop
            arena_bot.time = tick_time
            for skill_idx, skill in enumerate(by_name.values(), start=1):
                units = [
                    _MockUnit(ut, 20.0, 20.0 + idx * 0.5, tag=skill_idx * 10 + idx, is_mine=True)
                    for idx, ut in enumerate(skill.unit_types)
                ]
                ally_imm = _MockUnit(UnitID.IMMORTAL, 20.5, 20.0, tag=901, is_mine=True, hp=80.0)
                ctx_arena = SkillContext(
                    bot=arena_bot,
                    units=units,
                    allies=[*units, ally_imm],
                    enemies=_make_enemy_pack(24.0, 20.0),
                    target=Point2((24.0, 20.0)),
                    retreat_point=Point2((10.0, 20.0)),
                    posture=Posture.ATTACK,
                    grid=None,
                    air_grid=None,
                    in_arena=True,
                )
                skill.execute(ctx_arena)

    def test_all_19_skills_handle_edge_coordinates_with_strict_bounds(self):
        _, by_name = build_skill_registry()
        self.assertEqual(len(by_name), 19)

        def strict_in_pathing_grid(pt: Point2) -> bool:
            assert 0 <= round(pt.x) < 64 and 0 <= round(pt.y) < 64, f"Out-of-bounds grid query: {pt}"
            return 1.0 <= pt.x < 63.0 and 1.0 <= pt.y < 63.0

        bile = SimpleNamespace(id=EffectId.RAVAGERCORROSIVEBILECP, positions=[Point2((1.1, 1.1))])
        edge_bot = SimpleNamespace(
            time=12.0,
            minerals=200,
            state=SimpleNamespace(game_loop=20, effects=[bile], upgrades=set()),
            client=SimpleNamespace(game_step=4),
            game_info=SimpleNamespace(playable_area=Rect((0, 0, 64, 64))),
            in_pathing_grid=strict_in_pathing_grid,
            already_pending_upgrade=lambda _u: 0.0,
            townhalls=[],
            enemy_start_locations=[Point2((50.0, 50.0))],
            workers=[],
            mineral_field=[],
            enemy_structures=[],
        )
        for skill_idx, skill in enumerate(by_name.values(), start=1):
            for ut in skill.unit_types:
                for hp_frac in (1.0, 0.2):
                    u = _MockUnit(ut, 1.0, 1.0, tag=skill_idx * 100, is_mine=True)
                    u.health = max(1.0, u.health_max * hp_frac)
                    u.shield = 0.0 if hp_frac < 1.0 else u.shield_max
                    ally_imm = _MockUnit(UnitID.IMMORTAL, 1.5, 1.5, tag=902, is_mine=True, hp=60.0)
                    ctx_edge = SkillContext(
                        bot=edge_bot,
                        units=[u],
                        allies=[u, ally_imm],
                        enemies=_make_enemy_pack(3.5, 3.5),
                        target=Point2((5.0, 5.0)),
                        retreat_point=Point2((0.5, 0.5)),
                        posture=Posture.ATTACK,
                        grid=None,
                        air_grid=None,
                        in_arena=True,
                    )
                    skill.execute(ctx_edge)

    def test_combined_arms_shared_tick_damage_ledger_prevents_5_skill_overkill(self):
        by_unit, _ = build_skill_registry()
        bot = SimpleNamespace(
            time=20.0,
            minerals=200,
            state=SimpleNamespace(game_loop=100, effects=[], upgrades=set()),
            client=SimpleNamespace(game_step=4),
            game_info=SimpleNamespace(playable_area=Rect((0, 0, 64, 64))),
            in_pathing_grid=lambda _pt: True,
            already_pending_upgrade=lambda _u: 0.0,
        )

        # 5 distinct skills within immediate weapon range of a single 35 HP Zergling + 4 healthy Roaches
        zealot = _MockUnit(UnitID.ZEALOT, 20.6, 20.0, tag=1, is_mine=True)
        stalker = _MockUnit(UnitID.STALKER, 18.0, 20.0, tag=2, is_mine=True)
        immortal = _MockUnit(UnitID.IMMORTAL, 18.2, 20.5, tag=3, is_mine=True)
        colossus = _MockUnit(UnitID.COLOSSUS, 17.5, 20.0, tag=4, is_mine=True)
        archon = _MockUnit(UnitID.ARCHON, 19.5, 20.0, tag=5, is_mine=True)
        all_ours = [stalker, immortal, colossus, archon, zealot]

        low_ling = _MockUnit(UnitID.ZERGLING, 21.0, 20.0, tag=101, is_mine=False, hp=35.0, hp_max=35.0)
        roach_1 = _MockUnit(UnitID.ROACH, 21.1, 20.5, tag=102, is_mine=False)
        roach_2 = _MockUnit(UnitID.ROACH, 21.2, 19.5, tag=103, is_mine=False)
        roach_3 = _MockUnit(UnitID.ROACH, 21.3, 20.2, tag=104, is_mine=False)
        roach_4 = _MockUnit(UnitID.ROACH, 21.3, 19.8, tag=105, is_mine=False)
        enemies = [low_ling, roach_1, roach_2, roach_3, roach_4]

        for u in all_ours:
            ctx = SkillContext(
                bot=bot,
                units=[u],
                allies=all_ours,
                enemies=enemies,
                target=Point2((21.1, 20.0)),
                retreat_point=Point2((10.0, 20.0)),
                posture=Posture.ATTACK,
                grid=None,
                air_grid=None,
                in_arena=True,
            )
            by_unit[u.type_id].execute(ctx)

        attacked_tags = [
            cmd[1].tag
            for u in all_ours
            for cmd in u.commands
            if cmd[0] == "attack" and hasattr(cmd[1], "tag")
        ]
        self.assertGreaterEqual(len(attacked_tags), 4, f"Expected >=4 skills to attack, got {attacked_tags}")
        low_ling_shots = sum(1 for t in attacked_tags if t == low_ling.tag)
        self.assertLess(
            low_ling_shots,
            len(all_ours),
            f"All {len(all_ours)} skills piled onto single 35 HP Zergling: {attacked_tags}",
        )
        self.assertGreaterEqual(
            len(set(attacked_tags)),
            2,
            f"Expected target spreading across enemies via shared tick ledger, got {attacked_tags}",
        )

        # Next tick (game_loop=101) resets the shared ledger cleanly
        for u in all_ours:
            u.commands.clear()
        bot.state.game_loop = 101
        bot.time = 20.2
        for u in all_ours:
            ctx = SkillContext(
                bot=bot,
                units=[u],
                allies=all_ours,
                enemies=enemies,
                target=Point2((21.1, 20.0)),
                retreat_point=Point2((10.0, 20.0)),
                posture=Posture.ATTACK,
                grid=None,
                air_grid=None,
                in_arena=True,
            )
            by_unit[u.type_id].execute(ctx)
        next_tick_attacks = [
            cmd[1].tag
            for u in all_ours
            for cmd in u.commands
            if cmd[0] == "attack" and hasattr(cmd[1], "tag")
        ]
        self.assertGreaterEqual(len(next_tick_attacks), 4)

    def test_combat_coordinator_same_tick_double_dispatch_safe(self):
        by_unit, _ = build_skill_registry()
        bot = SimpleNamespace(
            time=30.0,
            minerals=200,
            state=SimpleNamespace(game_loop=200, effects=[], upgrades=set()),
            client=SimpleNamespace(game_step=4),
            game_info=SimpleNamespace(playable_area=Rect((0, 0, 64, 64))),
            in_pathing_grid=lambda _pt: True,
            already_pending_upgrade=lambda _u: 0.0,
            townhalls=[],
            enemy_start_locations=[Point2((50.0, 50.0))],
            workers=[],
            mineral_field=[],
            enemy_structures=[],
        )

        main_group = [
            _MockUnit(UnitID.ZEALOT, 20.6, 20.0, tag=10, is_mine=True),
            _MockUnit(UnitID.STALKER, 18.0, 20.0, tag=11, is_mine=True),
            _MockUnit(UnitID.IMMORTAL, 18.2, 20.5, tag=12, is_mine=True),
            _MockUnit(UnitID.COLOSSUS, 17.5, 20.0, tag=13, is_mine=True),
            _MockUnit(UnitID.ARCHON, 19.5, 20.0, tag=14, is_mine=True),
            _MockUnit(UnitID.ADEPT, 19.0, 20.5, tag=15, is_mine=True),
            _MockUnit(UnitID.SENTRY, 18.5, 19.5, tag=16, is_mine=True),
            _MockUnit(UnitID.HIGHTEMPLAR, 17.0, 19.5, tag=17, is_mine=True),
            _MockUnit(UnitID.DISRUPTOR, 17.0, 20.5, tag=18, is_mine=True),
            _MockUnit(UnitID.WARPPRISM, 17.5, 21.0, tag=19, is_mine=True),
            _MockUnit(UnitID.OBSERVER, 19.0, 21.0, tag=20, is_mine=True),
            _MockUnit(UnitID.PHOENIX, 18.0, 21.5, tag=21, is_mine=True),
            _MockUnit(UnitID.VOIDRAY, 18.5, 21.0, tag=22, is_mine=True),
            _MockUnit(UnitID.ORACLE, 19.5, 21.0, tag=23, is_mine=True),
            _MockUnit(UnitID.CARRIER, 16.5, 20.0, tag=24, is_mine=True),
            _MockUnit(UnitID.TEMPEST, 15.5, 20.0, tag=25, is_mine=True),
            _MockUnit(UnitID.MOTHERSHIP, 17.5, 20.0, tag=26, is_mine=True),
            _MockUnit(UnitID.DARKTEMPLAR, 20.5, 19.8, tag=27, is_mine=True),
        ]
        reinf_group = [
            _MockUnit(UnitID.STALKER, 17.0, 20.2, tag=31, is_mine=True),
            _MockUnit(UnitID.IMMORTAL, 17.2, 19.8, tag=32, is_mine=True),
            _MockUnit(UnitID.ZEALOT, 20.4, 20.3, tag=33, is_mine=True),
            _MockUnit(UnitID.PHOENIX, 17.5, 21.2, tag=34, is_mine=True),
        ]
        all_allies = [*main_group, *reinf_group]
        enemies = _make_enemy_pack(21.2, 20.0)

        def _dispatch(group: list[_MockUnit]) -> None:
            by_type: dict[UnitID, list[_MockUnit]] = {}
            for u in group:
                by_type.setdefault(u.type_id, []).append(u)
            for ut, units in by_type.items():
                skill = by_unit[ut]
                ctx = SkillContext(
                    bot=bot,
                    units=units,
                    allies=all_allies,
                    enemies=enemies,
                    target=Point2((21.5, 20.0)),
                    retreat_point=Point2((10.0, 20.0)),
                    posture=Posture.ATTACK,
                    grid=None,
                    air_grid=None,
                    in_arena=False,
                )
                skill.execute(ctx)

        # Same-tick double dispatch (game_loop=200, time=30.0)
        _dispatch(main_group)
        _dispatch(reinf_group)

        main_cmds = sum(len(u.commands) for u in main_group)
        reinf_cmds = sum(len(u.commands) for u in reinf_group)
        self.assertGreater(main_cmds, 0)
        self.assertGreater(reinf_cmds, 0)

        # Next tick after main_group takes damage: sibling reinf_group dispatch must not poison state
        for u in all_allies:
            u.commands.clear()
        main_group[1].shield = 20.0  # Stalker took 60 shield damage
        bot.state.game_loop = 201
        bot.time = 30.2
        enemies[0].position = Point2((21.5, 20.0))

        _dispatch(main_group)
        _dispatch(reinf_group)

        self.assertGreater(sum(len(u.commands) for u in main_group), 0)
        self.assertGreater(sum(len(u.commands) for u in reinf_group), 0)

    def test_static_integrity_no_scenario_hardcoding_and_benchmarks_unmodified(self):
        scenarios = load_scenarios()
        scenario_names = {sc.name for sc in scenarios}
        self.assertGreater(len(scenario_names), 0)

        skills_dir = ARCHON_DIR / "bot" / "skills"
        skill_files = sorted(skills_dir.glob("*.py"))
        self.assertGreaterEqual(len(skill_files), 19)

        for py_path in skill_files:
            text = py_path.read_text(encoding="utf-8")
            tree = ast.parse(text, filename=str(py_path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn(
                            "micro_arena",
                            alias.name,
                            f"{py_path.name} must not import {alias.name}",
                        )
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertNotIn(
                        "micro_arena",
                        node.module,
                        f"{py_path.name} must not import from {node.module}",
                    )

            self.assertNotIn(
                "micro_arena",
                text,
                f"{py_path.name} must not reference micro_arena",
            )
            self.assertNotIn(
                "spawn_distance",
                text,
                f"{py_path.name} must not reference spawn_distance",
            )
            for sc_name in scenario_names:
                self.assertNotIn(
                    sc_name,
                    text,
                    f"{py_path.name} hardcodes Micro Arena scenario name '{sc_name}'",
                )

        # archon/benchmarks/micro_scores.json must match git HEAD (unmodified)
        diff_proc = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "diff", "--quiet", "HEAD", "--", "archon/benchmarks/micro_scores.json"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            diff_proc.returncode,
            0,
            f"archon/benchmarks/micro_scores.json differs from git HEAD: {diff_proc.stderr}",
        )
        status_proc = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "status", "--porcelain", "--", "archon/benchmarks/micro_scores.json"],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(
            status_proc.stdout.strip(),
            "",
            f"archon/benchmarks/micro_scores.json is not clean vs git HEAD: {status_proc.stdout}",
        )


if __name__ == "__main__":
    unittest.main()
