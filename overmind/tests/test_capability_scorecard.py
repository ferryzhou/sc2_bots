"""Unit tests for OvermindBot Phase 0 Harness: 7-Capability Scorecard & Combat Benchmark."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from overmind.harness.bench_combat_model import compute_ece
from overmind.harness.capability_scorecard import (
    build_capability_scorecard,
    format_scorecard_table,
    parse_non_rush_never_built,
)


def test_parse_non_rush_never_built_ignores_early_rush_deaths() -> None:
    sample = """
=== 1001_a.jsonl | vs zerg | Defeat | 280s (29 steps) | v23 ===
  [TechLag]  RoachWarren: req@140s (4 steps) -> never ready [NEVER_BUILT!]
=== 1002_b.jsonl | vs protoss | Defeat | 260s (27 steps) | v23 ===
  [TechLag]  BanelingNest: req@140s (5 steps) -> never ready [NEVER_BUILT!]
=== 1003_c.jsonl | vs terran | Defeat | 620s (63 steps) | v23 ===
  [TechLag]  Spire: req@380s (9 steps) -> never ready [NEVER_BUILT!]
"""
    assert parse_non_rush_never_built(sample, min_game_sec=300) == 1
    assert parse_non_rush_never_built(sample, min_game_sec=200) == 3


def test_compute_ece_perfect_and_miscalibrated() -> None:
    probs = np.array([0.2, 0.2, 0.8, 0.8], dtype=np.float32)
    labels = np.array([0.2, 0.2, 0.8, 0.8], dtype=np.float32)
    assert compute_ece(probs, labels, n_bins=10) < 1e-6

    overconf = np.array([0.9, 0.9, 0.9, 0.9], dtype=np.float32)
    truth = np.array([0.4, 0.4, 0.4, 0.4], dtype=np.float32)
    assert abs(compute_ece(overconf, truth, n_bins=10) - 0.5) < 1e-5


def test_build_capability_scorecard_and_format(tmp_path: Path) -> None:
    # Create a synthetic trajectory with 36-dim state vector
    s5 = [0.0] * 36
    s5[4] = 45.0 / 85.0   # 45 workers
    s5[5] = 3.0 / 6.0     # 3 bases
    s5[28] = 2.0 / 6.0    # 2 enemy bases
    s5[29] = 800.0 / 8000.0  # enemy seen
    s5[34] = 0.5          # rush signal

    s7 = list(s5)
    s7[4] = 60.0 / 85.0   # 60 workers

    traj = {
        "result": "Result.Victory",
        "steps": [
            {"t": 90.0, "s": s5, "posture": 0},   # DEFEND
            {"t": 300.0, "s": s5, "posture": 1},  # MACRO_EXPAND
            {"t": 420.0, "s": s7, "posture": 2},  # ATTACK
        ],
        "skirmishes": [
            {"t": 350.0, "x": [0.5, 0.3], "y": 0.72, "tactic": 1},
            {"t": 410.0, "x": [0.6, 0.4], "y": 0.65, "tactic": 2},
        ],
    }
    (tmp_path / "100_test.jsonl").write_text(json.dumps(traj) + "\n", encoding="utf-8")

    sc = build_capability_scorecard(
        since_iso="2020-01-01T00:00:00",
        traj_dir=tmp_path,
        avg_gas_float=110.0,
        never_built_non_rush=0,
        coach_notes=[],
        wins=10,
        losses=6,
        mle_elo=1600.0,
        pre75_v5=0.45,
        eval_combat_offline=False,
    )
    assert sc.games_audited == 1
    assert sc.first_enemy_seen_s == 90.0
    assert sc.max_enemy_bases_seen == 2.0
    assert sc.rush_detected_early_count == 1
    assert sc.workers_5m == 45.0
    assert sc.workers_7m == 60.0
    assert sc.grade_scouting >= 80
    assert sc.grade_macro_ops >= 95
    assert sc.grade_combat_micro >= 90

    table = format_scorecard_table(sc)
    assert "7-CAPABILITY SCORECARD" in table
    assert "Scouting & Intel" in table
    assert "Overall Ladder" in table
