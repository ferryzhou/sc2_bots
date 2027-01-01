"""Pure-Python unit tests for sparring.reproduce.metrics and CLI score command."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from sparring.reproduce.metrics import (
    FrameRecord,
    PILLAR_WEIGHTS,
    ReplayTrace,
    compute_trace_milestones,
    score_reproduction,
)


def _make_trace(
    *,
    name: str = "bot",
    race: str = "protoss",
    enemy_race: str = "zerg",
    duration_s: float = 240.0,
    dt: float = 5.0,
    gate_t: float = 60.0,
    zealot_t: float = 120.0,
    attack_t: float = 135.0,
    prod_progress: float = 0.67,
    unit_name: str = "ZEALOT",
    extra_struct: str | None = None,
    extra_struct_t: float = 90.0,
    worker_count: int = 18,
    bases_count: int = 1,
    gas_count: int = 0,
    never_attack: bool = False,
) -> ReplayTrace:
    frames: list[FrameRecord] = []
    t = 0.0
    while t <= duration_s + 1e-6:
        structs: dict[str, int] = {"NEXUS": bases_count}
        prod: dict[str, int] = {}
        if t >= 15.0:
            structs["PYLON"] = 1
        if t >= gate_t:
            structs["GATEWAY"] = 4
            prod["GATEWAY"] = 4
        if extra_struct and t >= extra_struct_t:
            structs[extra_struct] = 1

        born: dict[str, int] = {}
        units: dict[str, int] = {"PROBE": worker_count}
        army_sup = 0.0
        if t >= zealot_t:
            n = max(1, int((t - zealot_t) / 10.0) + 1)
            units[unit_name] = n
            born[unit_name] = n
            army_sup = float(n * 2)

        if not never_attack and t >= attack_t and army_sup > 0:
            centroid = 0.72
            frac = 0.85
        elif army_sup > 0:
            centroid = 0.12
            frac = 0.0
        else:
            centroid = None
            frac = 0.0

        frames.append(
            FrameRecord(
                step=int(round(t * 22.4)),
                time_s=round(t, 2),
                workers=min(worker_count, 12 + int(t / 10.0)),
                bases_total=bases_count,
                bases_ready=bases_count,
                gas_buildings=gas_count,
                supply_used=int(min(worker_count, 12 + int(t / 10.0)) + army_sup),
                supply_cap=30,
                army_supply=army_sup,
                minerals=150,
                vespene=0,
                structure_counts=structs,
                production_counts=prod,
                unit_counts=units,
                cumulative_units_born=born,
                upgrades_completed=[],
                prod_progress_to_enemy=(prod_progress if t >= gate_t else None),
                army_centroid_progress=centroid,
                army_frac_across_map=frac,
            )
        )
        t += dt

    trace = ReplayTrace(
        replay_path=f"/tmp/{name}.SC2Replay",
        player_id=1,
        bot_name=name,
        race=race,
        enemy_race=enemy_race,
        map_name="LeyLinesAIE_v3",
        duration_s=duration_s,
        frames=frames,
    )
    compute_trace_milestones(trace)
    return trace


class TestReproduceMetrics(unittest.TestCase):
    def test_pillar_weights_sum_to_one(self) -> None:
        self.assertAlmostEqual(sum(PILLAR_WEIGHTS.values()), 1.0, places=9)

    def test_self_match_is_exact_100(self) -> None:
        ref = _make_trace(name="zealocalypse_ref")
        report = score_reproduction(ref, ref, max_eval_s=480.0)
        self.assertEqual(report.rqs, 100.0)
        self.assertEqual(report.build_timing_score, 100.0)
        self.assertEqual(report.economy_score, 100.0)
        self.assertEqual(report.composition_score, 100.0)
        self.assertEqual(report.tactics_score, 100.0)
        self.assertEqual(report.infrastructure_score, 100.0)
        self.assertEqual(report.missing_milestones, [])
        self.assertEqual(report.extra_milestones, [])
        self.assertEqual(report.first_attack_delta_s, 0.0)
        self.assertEqual(report.duration_coverage, 1.0)
        self.assertTrue(all(v == 0.0 for v in report.milestone_time_deltas.values()))

    def test_timing_shift_monotonically_lowers_scores(self) -> None:
        ref = _make_trace(name="ref", gate_t=60.0, zealot_t=120.0, attack_t=135.0)
        slight = _make_trace(name="slight", gate_t=75.0, zealot_t=135.0, attack_t=150.0)
        large = _make_trace(name="large", gate_t=110.0, zealot_t=170.0, attack_t=195.0)

        r_slight = score_reproduction(ref, slight, max_eval_s=240.0)
        r_large = score_reproduction(ref, large, max_eval_s=240.0)

        self.assertGreater(r_slight.build_timing_score, r_large.build_timing_score)
        self.assertGreater(r_slight.tactics_score, r_large.tactics_score)
        self.assertGreater(r_slight.rqs, r_large.rqs)
        self.assertLess(r_slight.rqs, 100.0)

    def test_composition_mismatch_drops_composition_score(self) -> None:
        ref = _make_trace(name="ref", unit_name="ZEALOT")
        same = _make_trace(name="same", unit_name="ZEALOT")
        wrong = _make_trace(name="wrong", unit_name="STALKER")

        r_same = score_reproduction(ref, same, max_eval_s=240.0)
        r_wrong = score_reproduction(ref, wrong, max_eval_s=240.0)

        self.assertEqual(r_same.composition_score, 100.0)
        self.assertLess(r_wrong.composition_score, 35.0)
        self.assertEqual(r_wrong.sub_scores["comp_cosine"], 0.0)
        self.assertEqual(r_wrong.economy_score, 100.0)

    def test_placement_mismatch_drops_build_timing_score(self) -> None:
        ref = _make_trace(name="proxy", prod_progress=0.67)
        main = _make_trace(name="main", prod_progress=0.05)

        r_proxy = score_reproduction(ref, ref, max_eval_s=240.0)
        r_main = score_reproduction(ref, main, max_eval_s=240.0)

        self.assertEqual(r_proxy.sub_scores["placement_sim"], 1.0)
        self.assertEqual(r_main.sub_scores["placement_sim"], 0.0)
        self.assertLess(r_main.build_timing_score, r_proxy.build_timing_score)
        self.assertAlmostEqual(r_main.build_timing_score, 85.0, places=1)

    def test_never_attacking_penalizes_tactics_and_commitment(self) -> None:
        ref = _make_trace(name="rusher", attack_t=135.0, never_attack=False)
        passive = _make_trace(name="passive", attack_t=135.0, never_attack=True)

        rep = score_reproduction(ref, passive, max_eval_s=240.0)
        self.assertEqual(rep.sub_scores["atk_sim"], 0.0)
        self.assertLess(rep.sub_scores["commit_sim"], 0.70)
        self.assertLess(rep.tactics_score, 30.0)
        self.assertIsNone(rep.first_attack_delta_s)

    def test_missing_and_extra_milestones_reported(self) -> None:
        ref = _make_trace(name="ref", extra_struct="FORGE", extra_struct_t=80.0)
        cand = _make_trace(name="cand", extra_struct="STARGATE", extra_struct_t=90.0)
        rep = score_reproduction(ref, cand, max_eval_s=240.0)
        self.assertIn("S:FORGE", rep.missing_milestones)
        self.assertIn("S:STARGATE", rep.extra_milestones)
        self.assertLess(rep.sub_scores["milestone_f1"], 1.0)

    def test_empty_and_short_trace_edge_cases(self) -> None:
        ref = _make_trace(name="ref", duration_s=240.0)
        empty = ReplayTrace(
            replay_path="",
            player_id=1,
            bot_name="empty",
            race="protoss",
            enemy_race="zerg",
            map_name="LeyLinesAIE_v3",
            duration_s=0.0,
            frames=[],
        )
        r_empty = score_reproduction(ref, empty, max_eval_s=240.0)
        self.assertEqual(r_empty.rqs, 0.0)
        self.assertEqual(r_empty.duration_coverage, 0.0)

        short = _make_trace(name="short", duration_s=120.0)
        r_short = score_reproduction(ref, short, max_eval_s=240.0)
        self.assertAlmostEqual(r_short.duration_coverage, 0.5, places=2)
        self.assertAlmostEqual(r_short.eval_window_s, 120.0, places=1)

    def test_json_roundtrip_and_cli_score_smoke(self) -> None:
        ref = _make_trace(name="ref", gate_t=60.0)
        cand = _make_trace(name="cand", gate_t=70.0, unit_name="ZEALOT")
        expected = score_reproduction(ref, cand, max_eval_s=240.0)

        with tempfile.TemporaryDirectory() as tmp:
            ref_p = Path(tmp) / "ref.json"
            cand_p = Path(tmp) / "cand.json"
            out_p = Path(tmp) / "report.json"
            ref.save_json(ref_p)
            cand.save_json(cand_p)

            loaded_ref = ReplayTrace.load_json(ref_p)
            loaded_cand = ReplayTrace.load_json(cand_p)
            actual = score_reproduction(loaded_ref, loaded_cand, max_eval_s=240.0)
            self.assertEqual(actual.to_dict(), expected.to_dict())

            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "sparring.reproduce",
                    "score",
                    str(ref_p),
                    str(cand_p),
                    "--max-eval-s",
                    "240",
                    "--json-out",
                    str(out_p),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
            self.assertIn("Composite RQS:", proc.stdout)
            written = json.loads(out_p.read_text(encoding="utf-8"))
            self.assertEqual(written["rqs"], expected.rqs)


if __name__ == "__main__":
    unittest.main()
