"""Gate 1 unit tests for Pillar 2 (OpponentAssessment) and Pillar 5 (BattleOutcomeEstimator)."""

import sys
import unittest
from pathlib import Path

ARCHON_DIR = Path(__file__).resolve().parents[1]
if str(ARCHON_DIR) not in sys.path:
    sys.path.insert(0, str(ARCHON_DIR))

from bot.assessment import assess_opponent  # noqa: E402
from bot.battle_eval import estimate_battle  # noqa: E402
from bot.types import BattleAction, EnemyRead, ThreatProfile  # noqa: E402


class FivePillarTests(unittest.TestCase):
    def test_pillar2_ling_flood_assessment(self) -> None:
        intel = EnemyRead(
            race="Zerg",
            seen_bases=2,
            seen_ling_flood=True,
            threat=ThreatProfile(light_ground=0.90),
        )
        a = assess_opponent(intel, 160.0)
        self.assertEqual(a.archetype, "ling_flood")
        self.assertGreaterEqual(a.cheese_prob, 0.85)
        self.assertIn("vulnerable_to_splash", a.weaknesses)

    def test_pillar2_air_commit_assessment(self) -> None:
        intel = EnemyRead(
            race="Terran",
            seen_bases=2,
            seen_mass_air=True,
            seen_cloak_or_burrow=True,
            threat=ThreatProfile(light_ground=0.35, light_air=0.45, armored_ground=0.20),
        )
        a = assess_opponent(intel, 380.0)
        self.assertEqual(a.archetype, "air_commit")
        self.assertIn("vulnerable_to_phoenix", a.weaknesses)
        self.assertIn("cloaked_or_burrowed_harass", a.predicted_next_actions)

    def test_pillar5_battle_eval_favorable_vs_unfavorable(self) -> None:
        # 2 Colossi + 10 Stalkers vs 25 Marines -> decisive favorable ENGAGE
        win = estimate_battle({"Colossus": 2, "Stalker": 10}, {"Marine": 25})
        self.assertGreaterEqual(win.win_prob, 0.65)
        self.assertEqual(win.action, BattleAction.ENGAGE)

        # 6 Zealots vs 8 Banshees (0 anti-air!) -> severe RETREAT
        loss = estimate_battle({"Zealot": 6}, {"Banshee": 8})
        self.assertLessEqual(loss.win_prob, 0.30)
        self.assertEqual(loss.action, BattleAction.RETREAT)

    def test_pillar5_battle_eval_siege_and_battery_modifiers(self) -> None:
        open_fight = estimate_battle({"Stalker": 8, "Zealot": 6}, {"Marine": 14, "SiegeTankSieged": 2})
        siege_fight = estimate_battle(
            {"Stalker": 8, "Zealot": 6},
            {"Marine": 14, "SiegeTankSieged": 2},
            in_siege_zone=True,
        )
        battery_fight = estimate_battle(
            {"Stalker": 8, "Zealot": 6},
            {"Marine": 14, "SiegeTankSieged": 2},
            near_shield_batteries=2,
        )
        self.assertLess(siege_fight.win_prob, open_fight.win_prob)
        self.assertGreater(battery_fight.win_prob, open_fight.win_prob)


if __name__ == "__main__":
    unittest.main(verbosity=2)
