"""Pure-Python unit tests for standalone ``micro/`` library (zero SC2 dependency)."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from micro.base import (
    DamageTracker,
    VelocityTracker,
    collect_danger_effects,
    dodge_effect_point,
    estimate_unit_damage,
    get_tick_damage_ledger,
    pick_best_target,
    record_assigned_damage,
    safe_retreat_point,
)
from micro.benchmark import format_comparison, list_scenario_specs, main as bench_main
from micro.controller import MicroController
from micro.registry import ALL_SKILL_CLASSES, build_skill_registry
from micro.skills.marine import MarineSkill
from micro.skills.stalker import StalkerSkill
from micro.skills.zealot import ZealotSkill
from micro.skills.zergling import ZerglingSkill
from micro.types import MicroConfig, Posture, SkillContext, Vec2


class _FakeUnit:
    def __init__(
        self,
        tag: int,
        type_name: str,
        x: float,
        y: float,
        *,
        hp: float = 45.0,
        hp_max: float = 45.0,
        shield: float = 0.0,
        shield_max: float = 0.0,
        weapon_cooldown: float = 0.0,
        ground_range: float = 5.0,
        air_range: float = 5.0,
        can_attack: bool = True,
        can_attack_ground: bool = True,
        can_attack_air: bool = True,
        is_flying: bool = False,
        is_structure: bool = False,
        is_armored: bool = False,
        is_light: bool = True,
        is_biological: bool = True,
        is_massive: bool = False,
        radius: float = 0.375,
        armor: float = 0.0,
        real_speed: float = 3.15,
        buffs: tuple[str, ...] = (),
    ) -> None:
        self.tag = tag
        self.type_id = SimpleNamespace(name=type_name)
        self.position = Vec2((x, y))
        self.health = hp
        self.health_max = hp_max
        self.shield = shield
        self.shield_max = shield_max
        self.weapon_cooldown = weapon_cooldown
        self.ground_range = ground_range
        self.air_range = air_range
        self.can_attack = can_attack
        self.can_attack_ground = can_attack_ground
        self.can_attack_air = can_attack_air
        self.is_flying = is_flying
        self.is_cloaked = False
        self.is_revealed = True
        self.is_structure = is_structure
        self.is_armored = is_armored
        self.is_light = is_light
        self.is_biological = is_biological
        self.is_massive = is_massive
        self.radius = radius
        self.armor = armor
        self.armor_upgrade_level = 0
        self.shield_upgrade_level = 0
        self.attack_upgrade_level = 0
        self.real_speed = real_speed
        self.buffs = set(buffs)
        self.orders: list[tuple] = []

    def distance_to(self, other) -> float:
        return self.position.distance_to(other)

    def has_buff(self, buff) -> bool:
        nm = getattr(buff, "name", str(buff)).upper()
        return any(str(b).upper() == nm for b in self.buffs)

    def attack(self, target) -> None:
        self.orders.append(("attack", target))

    def move(self, target) -> None:
        self.orders.append(("move", target))

    def __call__(self, ability, target=None) -> None:
        nm = getattr(ability, "name", str(ability)).upper()
        self.orders.append(("ability", nm, target))


def _fake_bot(
    *,
    time_s: float = 10.0,
    game_loop: int = 100,
    game_step: int = 4,
    upgrades: tuple[str, ...] = (),
    effects: tuple = (),
    pathable_fn=None,
):
    upg_set = set(upgrades)
    return SimpleNamespace(
        time=time_s,
        state=SimpleNamespace(game_loop=game_loop, upgrades=upg_set, effects=effects),
        client=SimpleNamespace(game_step=game_step),
        game_info=SimpleNamespace(playable_area=None),
        in_pathing_grid=pathable_fn if pathable_fn is not None else (lambda _p: True),
        already_pending_upgrade=lambda u: 1.0 if getattr(u, "name", str(u)).upper() in upg_set else 0.0,
    )


class TestMicroBase(unittest.TestCase):
    def test_ptz_damage_table(self) -> None:
        marine = _FakeUnit(1, "MARINE", 0, 0)
        ling = _FakeUnit(2, "ZERGLING", 1, 0, armor=0.0)
        marauder = _FakeUnit(3, "MARAUDER", 0, 0)
        stalker = _FakeUnit(4, "STALKER", 1, 0, is_armored=True, shield=0.0, armor=1.0)
        tank_s = _FakeUnit(5, "SIEGETANKSIEGED", 0, 0)
        self.assertEqual(estimate_unit_damage(marine, ling), 6.0)
        self.assertEqual(estimate_unit_damage(ling, marine), 5.0)
        self.assertEqual(estimate_unit_damage(marauder, stalker), 19.0)  # 20 vs armored - 1 armor
        self.assertEqual(estimate_unit_damage(tank_s, stalker), 69.0)  # 70 vs armored - 1 armor

    def test_tick_ledger_and_anti_overkill_focus_fire(self) -> None:
        bot = _fake_bot(game_loop=42)
        ledger = get_tick_damage_ledger(bot)
        self.assertIs(ledger, get_tick_damage_ledger(bot))
        shooter = _FakeUnit(1, "MARINE", 0, 0, ground_range=5.0)
        e1 = _FakeUnit(10, "ZERGLING", 3, 0, hp=10.0, hp_max=35.0)
        e2 = _FakeUnit(11, "ZERGLING", 3.2, 0.2, hp=35.0, hp_max=35.0)
        self.assertIs(pick_best_target(shooter, [e1, e2], assigned_damage=ledger), e1)
        record_assigned_damage(ledger, e1.tag, 12.0)
        self.assertIs(pick_best_target(shooter, [e1, e2], assigned_damage=ledger), e2)

    def test_deprioritize_structures_when_combat_present(self) -> None:
        shooter = _FakeUnit(1, "MARINE", 0, 0, ground_range=5.0)
        depot = _FakeUnit(10, "SUPPLYDEPOT", 2.0, 0.0, hp=400.0, hp_max=400.0, is_structure=True, can_attack=False)
        enemy = _FakeUnit(11, "MARINE", 4.0, 0.0, hp=45.0, hp_max=45.0)
        self.assertIs(pick_best_target(shooter, [depot, enemy], deprioritize_structures=True), enemy)

    def test_safe_retreat_and_aoe_dodge(self) -> None:
        bot = _fake_bot(
            effects=(SimpleNamespace(id=SimpleNamespace(name="RAVAGERCORROSIVEBILECP"), positions=[Vec2((5.0, 5.0))]),)
        )
        u = _FakeUnit(1, "MARINE", 5.0, 5.0)
        zones = collect_danger_effects(bot)
        dodge = dodge_effect_point(bot, u, zones, Vec2((0.0, 0.0)))
        self.assertIsNotNone(dodge)
        self.assertGreater(dodge.distance_to(Vec2((5.0, 5.0))), 1.25)

        threat = _FakeUnit(2, "ZERGLING", 6.0, 5.0, ground_range=0.1)
        pt = safe_retreat_point(bot, u, [threat], distance=2.5, fallback=Vec2((0.0, 0.0)))
        self.assertLess(pt.x, u.position.x)

    def test_trackers_dt_guard_and_ttl(self) -> None:
        vt = VelocityTracker()
        e = _FakeUnit(20, "STALKER", 10.0, 0.0)
        vt.update([e], now=1.0)
        e.position = Vec2((12.0, 0.0))
        v = vt.update([e], now=1.5)
        self.assertAlmostEqual(v[20][0], 4.0, places=2)
        # Same-tick double dispatch preserves cached velocity
        v_same = vt.update([e], now=1.51)
        self.assertAlmostEqual(v_same[20][0], 4.0, places=2)

        dt = DamageTracker()
        u = _FakeUnit(1, "STALKER", 0.0, 0.0, hp=80.0, shield=80.0)
        dt.update([u], now=1.0)
        u.shield = 60.0
        lost = dt.update([u], now=1.2)
        self.assertEqual(lost[1], 20.0)
        self.assertTrue(dt.recently_hit(1, now=1.4))


class TestSkills(unittest.TestCase):
    def test_marine_stim_focus_fire_and_windup_safe_kite(self) -> None:
        skill = MarineSkill()
        bot = _fake_bot(time_s=10.0, game_loop=50, upgrades=("STIMPACK",))
        m_ready = _FakeUnit(1, "MARINE", 0.0, 0.0, hp=45.0, weapon_cooldown=0.0, ground_range=5.0)
        m_cd = _FakeUnit(2, "MARINE", 0.0, 0.5, hp=45.0, weapon_cooldown=12.0, ground_range=5.0)
        zealot = _FakeUnit(10, "ZEALOT", 2.0, 0.0, hp=100.0, hp_max=100.0, shield=50.0, shield_max=50.0, ground_range=0.1, radius=0.5)
        bane = _FakeUnit(11, "BANELING", 4.0, 0.0, hp=30.0, hp_max=30.0, ground_range=0.1, radius=0.375)
        ctx = SkillContext(
            bot=bot,
            units=[m_ready, m_cd],
            allies=[m_ready, m_cd],
            enemies=[zealot, bane],
            target=Vec2((10.0, 0.0)),
            retreat_point=Vec2((-8.0, 0.0)),
            posture=Posture.ATTACK,
        )
        skill.execute(ctx)
        # Both should stim, ready marine must attack (prioritizing Baneling), cooldown marine must kite back.
        self.assertEqual(m_ready.orders[0][0:2], ("ability", "EFFECT_STIM_MARINE"))
        self.assertEqual(m_ready.orders[1][0], "attack")
        self.assertIs(m_ready.orders[1][1], bane)
        self.assertEqual(m_cd.orders[0][0:2], ("ability", "EFFECT_STIM_MARINE"))
        self.assertEqual(m_cd.orders[1][0], "move")
        self.assertLess(m_cd.orders[1][1].x, m_cd.position.x)

        # Low HP marine must NOT stim.
        m_low = _FakeUnit(3, "MARINE", 0.0, 1.0, hp=18.0, hp_max=45.0, weapon_cooldown=0.0, ground_range=5.0)
        bot2 = _fake_bot(time_s=10.5, game_loop=52, upgrades=("STIMPACK",))
        skill.execute(
            SkillContext(bot=bot2, units=[m_low], allies=[m_low], enemies=[zealot], target=Vec2((10, 0)), retreat_point=Vec2((-8, 0)), posture=Posture.ATTACK)
        )
        self.assertFalse(any(o[0] == "ability" for o in m_low.orders))

    def test_zergling_surround_slots_and_flank_move_past(self) -> None:
        skill = ZerglingSkill()
        bot = _fake_bot(time_s=10.0, game_loop=70)
        front = [
            _FakeUnit(i, "ZERGLING", 5.0 - 0.5, (i - 2) * 0.4, hp=35.0, hp_max=35.0, ground_range=0.1, radius=0.375)
            for i in range(1, 4)
        ]
        trailer = _FakeUnit(4, "ZERGLING", 2.8, 0.0, hp=35.0, hp_max=35.0, ground_range=0.1, radius=0.375)
        marine = _FakeUnit(10, "MARINE", 5.0, 0.0, hp=45.0, hp_max=45.0, ground_range=5.0, radius=0.375)
        ctx = SkillContext(
            bot=bot,
            units=front + [trailer],
            allies=front + [trailer],
            enemies=[marine],
            target=marine.position,
            retreat_point=Vec2((-5.0, 0.0)),
            posture=Posture.ATTACK,
        )
        # Tick 1 (stationary Marine): front AND trailing Lings must attack directly (no DPS-wasting flank).
        skill.execute(ctx)
        for u in front + [trailer]:
            self.assertEqual(u.orders[0][0], "attack")
            u.orders.clear()

        # Tick 2 (Marine kiting away at 3.0 tiles/s > 1.35 radial_speed): trailing Ling should flank past it.
        marine.position = Vec2((5.9, 0.0))
        bot.time = 10.3
        bot.state.game_loop = 76
        skill.execute(ctx)
        self.assertEqual(trailer.orders[0][0], "move")
        self.assertGreater(trailer.orders[0][1].x, marine.position.x)
        self.assertGreater(abs(trailer.orders[0][1].y), 0.3)

    def test_stalker_defensive_blink_and_zealot_non_cancel(self) -> None:
        bot = _fake_bot(time_s=10.0, game_loop=80, upgrades=("BLINKTECH",))
        st_skill = StalkerSkill()
        s = _FakeUnit(
            1,
            "STALKER",
            0.0,
            0.0,
            hp=80.0,
            hp_max=80.0,
            shield=80.0,
            shield_max=80.0,
            ground_range=6.0,
            radius=0.625,
            is_armored=True,
        )
        enemy = _FakeUnit(10, "MARAUDER", 5.0, 0.0, hp=125.0, hp_max=125.0, ground_range=6.0, radius=0.5625)
        # First tick establishes baseline EHP; second tick deals 30 shield damage -> defensive Blink!
        ctx = SkillContext(bot=bot, units=[s], allies=[s], enemies=[enemy], target=enemy.position, retreat_point=Vec2((-8, 0)), posture=Posture.ATTACK)
        st_skill.execute(ctx)
        s.orders.clear()
        s.shield = 25.0
        bot.time = 10.2
        bot.state.game_loop = 84
        st_skill.execute(ctx)
        self.assertEqual(s.orders[0][0:2], ("ability", "EFFECT_BLINK_STALKER"))

        # Zealot in melee range must issue attack (never cancel swing) even on cooldown.
        z_skill = ZealotSkill()
        z = _FakeUnit(2, "ZEALOT", 4.2, 0.0, hp=30.0, hp_max=100.0, shield=0.0, shield_max=50.0, ground_range=0.1, weapon_cooldown=10.0, radius=0.5)
        z_ally = _FakeUnit(3, "ZEALOT", 4.2, 0.8, hp=100.0, hp_max=100.0, shield=50.0, shield_max=50.0, ground_range=0.1, radius=0.5)
        z_ally2 = _FakeUnit(4, "ZEALOT", 4.2, -0.8, hp=100.0, hp_max=100.0, shield=50.0, shield_max=50.0, ground_range=0.1, radius=0.5)
        z_skill.execute(
            SkillContext(bot=bot, units=[z, z_ally, z_ally2], allies=[z, z_ally, z_ally2], enemies=[enemy], target=enemy.position, retreat_point=Vec2((-8, 0)), posture=Posture.ATTACK)
        )
        self.assertEqual(z.orders[0][0], "attack")

    def test_controller_handles_registered_and_returns_unhandled_and_excluded(self) -> None:
        ctrl = MicroController(MicroConfig())
        bot = _fake_bot(time_s=10.0, game_loop=90)
        marine = _FakeUnit(1, "MARINE", 0, 0)
        excluded_marine = _FakeUnit(2, "MARINE", 0, 1)
        roach = _FakeUnit(3, "ROACH", 0, 2)
        enemy = _FakeUnit(10, "ZEALOT", 4, 0, ground_range=0.1)
        unhandled = ctrl.step(
            bot,
            [marine, excluded_marine, roach],
            [enemy],
            enemy.position,
            Vec2((-5, 0)),
            excluded_tags={2},
        )
        self.assertEqual(len(marine.orders), 1)
        self.assertEqual(len(excluded_marine.orders), 0)
        self.assertEqual([u.tag for u in unhandled], [3])

    def test_registry_and_benchmark_cli(self) -> None:
        by_unit, by_name = build_skill_registry()
        self.assertEqual(len(ALL_SKILL_CLASSES), 4)
        self.assertEqual(set(by_name), {"stalker", "zealot", "marine", "zergling"})
        self.assertEqual(set(by_unit), {"STALKER", "ZEALOT", "MARINE", "ZERGLING"})

        specs = list_scenario_specs()
        self.assertGreaterEqual(len(specs), 14)
        self.assertEqual({s["skill"] for s in specs}, {"stalker", "zealot", "marine", "zergling"})

        sample_b = {"skills": {"marine": {"composite_score": 50.0, "scenarios": {"s1": {"score": 50.0, "win_pct": 0.0, "trade_ratio": 0.8, "dps_uptime_pct": 70.0}}}}}
        sample_a = {"skills": {"marine": {"composite_score": 80.0, "scenarios": {"s1": {"score": 80.0, "win_pct": 100.0, "trade_ratio": 2.0, "dps_uptime_pct": 85.0}}}}}
        txt = format_comparison(sample_b, sample_a)
        self.assertIn("+30.00", txt)
        with tempfile.TemporaryDirectory() as td:
            pb, pa = Path(td) / "b.json", Path(td) / "a.json"
            pb.write_text(json.dumps(sample_b), encoding="utf-8")
            pa.write_text(json.dumps(sample_a), encoding="utf-8")
            bench_main(["--list"])
            bench_main(["--compare", str(pb), str(pa)])


if __name__ == "__main__":
    unittest.main()
