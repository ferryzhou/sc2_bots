"""Gate 1: Fast (<1s) pure-Python invariant tests for ArchonBot.

Every diagnosed macro/strategy ladder loss adds a permanent invariant here so
future edits cannot re-introduce the bug.
"""

import ast
import sys
import unittest
from pathlib import Path

ARCHON_DIR = Path(__file__).resolve().parent.parent
if str(ARCHON_DIR) not in sys.path:
    sys.path.insert(0, str(ARCHON_DIR))

from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.ids.upgrade_id import UpgradeId

from bot.skills.registry import build_skill_registry
from bot.strategy import compute_plan
from bot.types import EnemyRead, MacroSnapshot, Posture


def _snap(**overrides) -> MacroSnapshot:
    defaults = dict(
        time=300.0,
        minerals=300,
        vespene=150,
        supply_used=48,
        supply_cap=62,
        supply_left=14,
        workers=30,
        bases=2,
        pending_bases=0,
        gateways=4,
        robos=1,
        stargates=0,
        forges=0,
        has_cyber=True,
        has_twilight=False,
        has_robo_bay=False,
        has_templar=False,
        army_value=900.0,
        army_supply=18.0,
        opening_complete=True,
        unit_counts={},
    )
    defaults.update(overrides)
    return MacroSnapshot(**defaults)


class StrategyInvariantTests(unittest.TestCase):
    def test_never_trapped_on_one_base_without_lethal_threat(self):
        """Lesson L001/L002 (BioBotGod & Slenderina): never stall natural past 04:00."""
        snap = _snap(time=250.0, bases=1, pending_bases=0, workers=22, opening_complete=True)
        intel = EnemyRead(race="Protoss", seen_bases=2, lethal_home_threat=False)
        plan = compute_plan(snap, intel)
        self.assertTrue(plan.allow_expand)
        self.assertGreaterEqual(plan.target_bases, 2)

    def test_workers_scale_past_44_on_three_bases(self):
        """Lesson L001 (BioBotGod): never plateau at 43 probes in mid-game macro."""
        snap = _snap(time=600.0, bases=3, workers=44)
        intel = EnemyRead(race="Terran", seen_bases=3, seen_bio=True)
        plan = compute_plan(snap, intel)
        self.assertGreaterEqual(plan.target_workers, 64)

    def test_mass_air_skips_robo_bay_and_builds_stargates(self):
        """Lesson L003 (VoidrayBot): skip RoboticsBay vs mass air and build 2+ Stargates + anti-air."""
        snap = _snap(time=480.0, bases=2, robos=1, stargates=0, vespene=500, minerals=300)
        intel = EnemyRead(race="Protoss", seen_air_combat=True, seen_mass_air=True, enemy_air_value=1400.0)
        plan = compute_plan(snap, intel)
        self.assertFalse(plan.want_robo_bay)
        self.assertGreaterEqual(plan.target_stargates, 2)
        self.assertGreater(plan.composition.get(UnitID.VOIDRAY, 0.0), 0.30)
        self.assertGreater(plan.composition.get(UnitID.STALKER, 0.0), 0.35)
        self.assertNotIn(UnitID.COLOSSUS, plan.composition)

    def test_gas_float_shifts_away_from_zealots(self):
        """Principle 3: floating gas must reduce 0-gas Zealot weight and spend gas."""
        snap = _snap(time=540.0, bases=3, minerals=200, vespene=700, has_robo_bay=True)
        intel = EnemyRead(race="Terran", seen_bio=True)
        plan = compute_plan(snap, intel)
        self.assertLessEqual(plan.composition.get(UnitID.ZEALOT, 0.0), 0.10)

    def test_cloak_triggers_observers(self):
        """Rule 10: scouted cloak/burrow must demand at least 2 Observers + Robo."""
        snap = _snap(time=260.0, bases=2, robos=0)
        intel = EnemyRead(race="Terran", seen_cloak_or_burrow=True)
        plan = compute_plan(snap, intel)
        self.assertGreaterEqual(plan.target_robos, 1)
        self.assertGreaterEqual(plan.want_observers, 2)

    def test_lethal_home_threat_pauses_expansion_and_defends(self):
        snap = _snap(time=260.0, bases=1, pending_bases=0)
        intel = EnemyRead(race="Protoss", lethal_home_threat=True, home_threat_value=800.0)
        plan = compute_plan(snap, intel)
        self.assertEqual(plan.posture, Posture.DEFEND)
        self.assertFalse(plan.allow_expand)

    def test_terran_bio_unlocks_colossus_and_thermal_lance(self):
        snap = _snap(time=420.0, bases=2, robos=1, has_robo_bay=True)
        intel = EnemyRead(race="Terran", seen_bio=True, seen_mass_air=False)
        plan = compute_plan(snap, intel)
        self.assertTrue(plan.want_robo_bay)
        self.assertIn(UnitID.COLOSSUS, plan.composition)
        self.assertIn(UpgradeId.EXTENDEDTHERMALLANCE, plan.upgrades)

    def test_terran_bio_with_medivacs_vikings_does_not_build_voidrays(self):
        """Lesson L004 (Huginn & ANI_dev): never pivot to Stargate/VoidRays into Terran bio+Medivac+Viking."""
        snap = _snap(time=600.0, bases=4, robos=2, has_robo_bay=True, stargates=0, vespene=800, minerals=200)
        intel = EnemyRead(race="Terran", seen_bio=True, seen_air_combat=True, seen_mass_air=False)
        plan = compute_plan(snap, intel)
        self.assertTrue(plan.want_robo_bay)
        self.assertEqual(plan.target_stargates, 0)
        self.assertNotIn(UnitID.VOIDRAY, plan.composition)
        self.assertIn(UnitID.COLOSSUS, plan.composition)

    def test_composition_always_sums_to_one(self):
        """ares SpawnController asserts math.isclose(sum(proportions), 1.0)."""
        import math

        for race in ("Terran", "Protoss", "Zerg", "Random"):
            for mass_air in (False, True):
                for gas in (50, 700):
                    plan = compute_plan(
                        _snap(time=480.0, bases=3, vespene=gas, minerals=200, has_robo_bay=not mass_air, stargates=2 if mass_air else 0),
                        EnemyRead(race=race, seen_air_combat=True, seen_mass_air=mass_air),
                    )
                    self.assertTrue(math.isclose(sum(plan.composition.values()), 1.0))


class SkillIsolationTests(unittest.TestCase):
    def test_all_core_skills_registered_and_isolated(self):
        by_unit, by_name = build_skill_registry()
        for req in ("stalker", "zealot", "colossus", "immortal", "void_ray", "observer", "probe"):
            self.assertIn(req, by_name)
        self.assertIn(UnitID.STALKER, by_unit)
        self.assertIn(UnitID.OBSERVER, by_unit)

    def test_skills_do_not_import_macro_or_strategy_or_other_skills(self):
        """Architectural contract: each skill file can be optimized in parallel without cross-coupling."""
        skills_dir = ARCHON_DIR / "bot" / "skills"
        forbidden = {"bot.macro", "bot.strategy", "bot.intel", "bot.combat", "bot.main"}
        for py in sorted(skills_dir.glob("*.py")):
            if py.name in ("__init__.py", "base.py", "registry.py"):
                continue
            tree = ast.parse(py.read_text(), filename=str(py))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module:
                    self.assertNotIn(node.module, forbidden, f"{py.name} must not import {node.module}")
                    if node.module.startswith("bot.skills.") and node.module != "bot.skills.base":
                        self.fail(f"{py.name} must not import sibling skill {node.module}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
