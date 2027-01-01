"""Unit tests for ConditionSpec evaluation and PhaseConfig transitions."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from sparring.engine import (
    ConditionSpec,
    GameSnapshot,
    PhaseConfig,
    evaluate_condition,
    load_strategy,
    select_active_phase,
)


class TestConditionsAndPhases(unittest.TestCase):
    def test_empty_and_none_conditions(self) -> None:
        snap = GameSnapshot()
        self.assertTrue(evaluate_condition(None, snap))
        self.assertTrue(evaluate_condition(ConditionSpec(), snap))

    def test_scalar_threshold_fields(self) -> None:
        snap = GameSnapshot(
            time_s=180.0,
            supply_used=40,
            supply_cap=54,
            supply_left=14,
            workers=28,
            army_supply=12.0,
            minerals=350,
            vespene=150,
            bases_total=2,
            bases_ready=1,
            opening_complete=True,
        )
        cond = ConditionSpec(
            min_time_s="2:30",
            max_time_s="3:30",
            min_supply=30,
            max_supply=50,
            min_workers=25,
            max_workers=30,
            min_army_supply=10.0,
            max_army_supply=15.0,
            min_bases=2,
            max_bases=2,
            min_ready_bases=1,
            min_minerals=300,
            min_vespene=100,
            opening_complete=True,
        )
        self.assertTrue(evaluate_condition(cond, snap))
        self.assertFalse(evaluate_condition(ConditionSpec(min_time_s="3:01"), snap))
        self.assertFalse(evaluate_condition(ConditionSpec(max_time_s="2:59"), snap))
        self.assertFalse(evaluate_condition(ConditionSpec(min_ready_bases=2), snap))
        self.assertFalse(evaluate_condition(ConditionSpec(min_minerals=400), snap))
        self.assertFalse(evaluate_condition(ConditionSpec(min_vespene=200), snap))
        self.assertFalse(evaluate_condition(ConditionSpec(opening_complete=False), snap))

    def test_units_structures_and_upgrades(self) -> None:
        snap = GameSnapshot(
            unit_counts={"SIEGETANK": 2, "LIBERATOR": 1, "MARINE": 6},
            structure_counts_ready={"BARRACKS": 1, "FACTORY": 1},
            structure_counts_total={"BARRACKS": 2, "FACTORY": 1, "STARPORT": 1},
            completed_upgrades={"BANSHEECLOAK"},
            pending_upgrades={"STIMPACK"},
        )
        self.assertTrue(
            evaluate_condition(
                ConditionSpec(
                    min_units={"SIEGETANK": 2, "LIBERATOR": 1},
                    max_units={"MARINE": 6},
                    has_structures=["BARRACKS"],
                    has_structures_started=["STARPORT"],
                    min_structures={"BARRACKS": 2},
                    has_upgrades=["BANSHEECLOAK"],
                    has_upgrades_started=["STIMPACK", "BANSHEECLOAK"],
                ),
                snap,
            )
        )
        # STARPORT is started, not ready
        self.assertFalse(evaluate_condition(ConditionSpec(has_structures=["STARPORT"]), snap))
        # STIMPACK is pending, not completed
        self.assertFalse(evaluate_condition(ConditionSpec(has_upgrades=["STIMPACK"]), snap))

    def test_tank_lib_compound_trigger_and_zealot_poke(self) -> None:
        tank_cfg = load_strategy("terran_tank_lib_push")
        trig = tank_cfg.tactics.attack_trigger
        # Too early and insufficient units
        self.assertFalse(
            evaluate_condition(
                trig,
                GameSnapshot(time_s=200.0, unit_counts={"SIEGETANK": 1, "LIBERATOR": 1, "MARINE": 6}),
            )
        )
        # Unit threshold met before deadline
        self.assertTrue(
            evaluate_condition(
                trig,
                GameSnapshot(time_s=220.0, unit_counts={"SIEGETANK": 2, "LIBERATOR": 1, "MARINE": 6}),
            )
        )
        # Deadline fallback triggers even without full army
        self.assertTrue(
            evaluate_condition(
                trig,
                GameSnapshot(time_s=285.0, unit_counts={"MARINE": 2}),
            )
        )

        # Zealot poke condition from protoss_macro_immortal: >=2:30 AND <=5 stalkers
        macro_p = load_strategy("protoss_macro_immortal")
        poke_trig = macro_p.tactics.harass_squads[0].trigger
        self.assertFalse(evaluate_condition(poke_trig, GameSnapshot(time_s=140.0, unit_counts={"STALKER": 2})))
        self.assertTrue(evaluate_condition(poke_trig, GameSnapshot(time_s=155.0, unit_counts={"STALKER": 5})))
        self.assertFalse(evaluate_condition(poke_trig, GameSnapshot(time_s=160.0, unit_counts={"STALKER": 6})))

    def test_phase_transitions_monotonic_and_reversible(self) -> None:
        phases = [
            PhaseConfig(name="p0", enter_when=ConditionSpec(min_time_s="2:00")),
            PhaseConfig(name="p1", enter_when=ConditionSpec(min_army_supply=40.0), allow_backward=True),
        ]
        # Before p0
        self.assertIsNone(select_active_phase(phases, None, GameSnapshot(time_s=60.0)))
        # Enter p0 at 2:00
        idx = select_active_phase(phases, None, GameSnapshot(time_s=120.0))
        self.assertEqual(idx, 0)
        # Monotonic phase stays active even if enter_when were false
        phases_non_mono = [
            PhaseConfig(name="p0", enter_when=ConditionSpec(min_time_s="2:00", max_time_s="2:10")),
            PhaseConfig(name="p1", enter_when=ConditionSpec(min_army_supply=40.0), allow_backward=True),
        ]
        self.assertEqual(select_active_phase(phases_non_mono, 0, GameSnapshot(time_s=150.0)), 0)
        # Advance to p1 when army_supply >= 40
        idx = select_active_phase(phases, 0, GameSnapshot(time_s=200.0, army_supply=42.0))
        self.assertEqual(idx, 1)
        # Backward transition allowed on p1 when army_supply drops
        idx = select_active_phase(phases, 1, GameSnapshot(time_s=210.0, army_supply=20.0))
        self.assertEqual(idx, 0)


if __name__ == "__main__":
    unittest.main()
