"""Unit tests for ArchonBot Tier-0 offline shadow diff gate and upgraded gauntlet harness."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
ARCHON_DIR = REPO_ROOT / "archon"
for p in (str(REPO_ROOT), str(ARCHON_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from archon.eval import gauntlet_5p, shadow_diff  # noqa: E402


class TestHarnessShadowDiff(unittest.TestCase):
    def test_reconstruct_legacy_and_enriched_telemetry(self) -> None:
        legacy_rec = {
            "t": 320.0,
            "snap": {
                "m": 250,
                "g": 180,
                "w": 42,
                "bases": 2,
                "pending_bases": 0,
                "gates": 4,
                "robos": 1,
                "sgs": 0,
                "supply": "78/94",
                "army_val": 1800.0,
                "army_sup": 36.0,
            },
            "intel": {
                "seen_bases": 2,
                "enemy_army_val": 1400.0,
                "remembered_army_val": 1600.0,
                "home_threat": 0.0,
                "lethal": False,
                "threat": {"lg": 0.6, "ag": 0.2, "la": 0.0, "aa": 0.0, "siege": 0.2},
            },
        }
        snap, intel = shadow_diff.reconstruct_state(legacy_rec, meta_race="T")
        self.assertEqual(snap.time, 320.0)
        self.assertEqual(snap.supply_used, 78)
        self.assertEqual(snap.supply_cap, 94)
        self.assertEqual(snap.supply_left, 16)
        self.assertTrue(snap.has_cyber)
        self.assertEqual(intel.race, "Terran")
        self.assertTrue(intel.seen_bio)
        self.assertTrue(intel.seen_siege_tanks)

        enriched_rec = dict(legacy_rec)
        enriched_rec["snap"] = dict(legacy_rec["snap"], has_templar=True, forges=2, fleet_beacons=1)
        enriched_rec["intel"] = dict(
            legacy_rec["intel"],
            race="Protoss",
            flags={"tempest": True, "ling_flood": False},
        )
        snap2, intel2 = shadow_diff.reconstruct_state(enriched_rec, meta_race="T")
        self.assertTrue(snap2.has_templar)
        self.assertEqual(snap2.forges, 2)
        self.assertEqual(snap2.fleet_beacons, 1)
        self.assertEqual(intel2.race, "Protoss")
        self.assertTrue(intel2.seen_tempest)

    def test_evaluate_game_and_compare_traces(self) -> None:
        records = [
            {
                "t": 120.0,
                "snap": {"m": 150, "g": 80, "w": 24, "bases": 2, "pending_bases": 0, "gates": 1, "robos": 0, "sgs": 0, "supply": "26/31", "army_val": 175, "army_sup": 2},
                "intel": {"race": "Terran", "seen_bases": 2, "enemy_army_val": 150, "remembered_army_val": 150, "home_threat": 0, "lethal": False, "threat": {"lg": 1.0, "ag": 0.0, "la": 0.0, "aa": 0.0, "siege": 0.0}},
            },
            {
                "t": 540.0,
                "snap": {"m": 600, "g": 300, "w": 62, "bases": 3, "pending_bases": 0, "gates": 8, "robos": 2, "sgs": 0, "forges": 1, "has_cyber": True, "has_twilight": True, "has_robo_bay": True, "has_templar": False, "opening_complete": True, "supply": "130/150", "army_val": 4800, "army_sup": 68},
                "intel": {"race": "Terran", "seen_bases": 3, "enemy_army_val": 4200, "remembered_army_val": 4200, "home_threat": 0, "lethal": False, "threat": {"lg": 0.65, "ag": 0.15, "la": 0.0, "aa": 0.0, "siege": 0.2}},
            },
        ]
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "archon_telemetry_Terran_test.jsonl"
            p.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
            base = shadow_diff.evaluate_telemetry_game(p, game_id="01_test", race="T")

        self.assertEqual(len(base), 2)
        same = shadow_diff.compare_traces(base, base, early_cutoff_s=480.0)
        self.assertEqual(same["changed_snapshots"], 0)
        self.assertEqual(same["early_diffs"], 0)

        # Inject one late-game diff (t=540s) and verify early_diffs stays 0
        cand = [dict(r) for r in base]
        cand[1]["target_bases"] = base[1]["target_bases"] + 1
        diff_late = shadow_diff.compare_traces(base, cand, early_cutoff_s=480.0)
        self.assertEqual(diff_late["changed_snapshots"], 1)
        self.assertEqual(diff_late["early_diffs"], 0)
        self.assertEqual(diff_late["late_diffs"], 1)
        self.assertEqual(diff_late["by_field"]["target_bases"], 1)

        # Inject one early-game diff (t=120s) and verify early_diffs == 1
        cand[0]["posture"] = "attack"
        diff_early = shadow_diff.compare_traces(base, cand, early_cutoff_s=480.0)
        self.assertEqual(diff_early["early_diffs"], 1)

    def test_swing12_suite_balance_and_coach_aggregate(self) -> None:
        swing12 = gauntlet_5p.SUITES["swing12"]
        self.assertEqual(len(swing12), 12)
        races = [r for _, _, r in swing12]
        self.assertEqual(races.count("T"), 4)
        self.assertEqual(races.count("P"), 4)
        self.assertEqual(races.count("Z"), 4)

        mock_results = [
            {
                "opponent": "mini-puck",
                "race": "P",
                "result": "Victory",
                "metrics": {"base_mae": 0.20, "sq": 150.0, "comp_l1": 0.55, "bad_engage": 0.10},
                "coach": {
                    "v5_mean": 0.62,
                    "v5_peak": 0.88,
                    "was_throw": 0.0,
                    "comp_mismatches": 1.0,
                    "stale_intel": 2.0,
                    "missed_expand_pp": 4.0,
                    "missed_upgrade_pp": 2.0,
                    "missed_harass_pp": 6.0,
                    "missed_scout_pp": 1.0,
                    "missed_full_attack_pp": 0.0,
                },
            }
        ]
        txt = gauntlet_5p.format_aggregate(mock_results)
        self.assertIn("Aggregate Game Coach Means", txt)
        self.assertIn("EXPAND=+4.0pp", txt)
        self.assertIn("UPGRADE=+2.0pp", txt)


if __name__ == "__main__":
    unittest.main()
