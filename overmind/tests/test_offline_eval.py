"""Unit tests for the Fast Offline Validation Gate (O1-O3) in overmind/harness/offline_eval.py."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from overmind.bot.rl_schema import MacroSnapshot, NUM_MACRO_ACTIONS, STATE_DIM
from overmind.harness.offline_eval import (
    DEFAULT_COMBAT,
    DEFAULT_MACRO,
    build_golden_probes,
    eval_o1_calibration,
    eval_o2_dr_ope,
    eval_o3_probes,
)
from overmind.train.dataset import OfflineMacroDataset


def _make_synthetic_val_ds(n_games: int = 4, steps_per_game: int = 12) -> OfflineMacroDataset:
    rng = np.random.default_rng(7)
    n = n_games * steps_per_game
    states = np.zeros((n, STATE_DIM), dtype=np.float32)
    for g in range(n_games):
        for t in range(steps_per_game):
            idx = g * steps_per_game + t
            snap = MacroSnapshot(
                game_time=float(t * 30),
                enemy_race="terran",
                workers=12 + t * 4,
                bases=min(4, 1 + t // 4),
                supply_used=12 + t * 8,
                supply_cap=14 + t * 10,
                has_pool=(t >= 2),
                has_lair=(t >= 6),
                has_roach_warren=(t >= 5),
            )
            states[idx] = snap.to_vector()
    dones = np.zeros(n, dtype=np.float32)
    rewards = rng.normal(0.01, 0.02, size=n).astype(np.float32)
    for g in range(n_games):
        end = (g + 1) * steps_per_game - 1
        dones[end] = 1.0
        rewards[end] = 1.0 if g % 2 == 0 else -1.0
    gids = np.repeat(np.arange(n_games, dtype=np.int64), steps_per_game)
    return OfflineMacroDataset(
        states=states,
        actions=np.full(n, 6, dtype=np.int64),
        rewards=rewards,
        next_states=states.copy(),
        dones=dones,
        valid_masks=np.ones((n, NUM_MACRO_ACTIONS), dtype=bool),
        game_ids=gids,
        drone_ratios=np.full(n, 0.65, dtype=np.float32),
        postures=np.ones(n, dtype=np.int64),
        techs=np.ones(n, dtype=np.int64),
        target_bases=np.full(n, 0.4, dtype=np.float32),
        target_gas=np.full(n, 0.4, dtype=np.float32),
        unit_mix=np.tile(np.array([0.3, 0.5, 0.15, 0.05], dtype=np.float32), (n, 1)),
        sample_weights=np.ones(n, dtype=np.float32),
        num_games=n_games,
    )


def test_golden_probes_count_and_coverage() -> None:
    probes = build_golden_probes()
    assert len(probes) == 16
    cats = {p[1] for p in probes}
    assert {"macro_eco", "macro_zvz", "macro_expand", "macro_antiair", "combat"}.issubset(cats)


def test_offline_eval_o1_o2_o3_run_on_saved_models(tmp_path: Path) -> None:
    val_ds = _make_synthetic_val_ds()
    o1 = eval_o1_calibration(DEFAULT_MACRO, DEFAULT_COMBAT, val_ds, tmp_path)
    assert o1.val_games == 4
    assert 0.0 <= o1.posture_acc <= 1.0
    assert 0.0 <= o1.dr_mae <= 1.0

    o2 = eval_o2_dr_ope(DEFAULT_MACRO, val_ds)
    assert o2.val_steps == len(val_ds.actions)
    assert 0.0 < o2.ess_frac <= 1.0
    assert np.isfinite(o2.dr_lift)

    o3 = eval_o3_probes(DEFAULT_MACRO, DEFAULT_COMBAT)
    assert o3.total == 16
    assert 0 <= o3.passed_count <= 16


def test_o5_shadow_diff_self_is_zero(tmp_path: Path) -> None:
    from overmind.harness.offline_eval import eval_o5_shadow_diff

    o5 = eval_o5_shadow_diff(DEFAULT_MACRO, DEFAULT_MACRO, tmp_path)
    assert o5.passed is True
    assert o5.early_dr_mad == 0.0
    assert o5.early_posture_flip == 0.0
    assert o5.early_tech_flip == 0.0


def test_tier2_4style_matrix_sla_checker() -> None:
    from overmind.harness.bench_macro import STYLE_SPECS, evaluate_style_slas

    assert set(STYLE_SPECS.keys()) == {"roach_hydra", "ling_bane", "roach_ravager", "ling_bane_spire"}
    good_m = {
        "t_2nd_hatch": 55.0,
        "t_3rd_hatch": 175.0,
        "workers_5m": 46,
        "t_spire_eligible": 310.0,
        "t_spire_init": 322.0,
        "army_8m": {"ling": 30, "bane": 8, "roach": 0, "hydra": 0, "air": 6, "queen": 4},
        "t_maxout": 520.0,
        "supply_block_sec": 6.0,
        "float_g_samples": [150.0, 220.0, 180.0],
    }
    ok, fails = evaluate_style_slas(STYLE_SPECS["ling_bane_spire"], good_m)
    assert ok is True and fails == []

    bad_m = dict(good_m, t_spire_init=None, float_g_samples=[600.0, 620.0])
    ok_bad, fails_bad = evaluate_style_slas(STYLE_SPECS["ling_bane_spire"], bad_m)
    assert ok_bad is False
    assert any("t_spire_init=NEVER" in f for f in fails_bad)
    assert any("avg_gas_float" in f for f in fails_bad)


def test_online_gate_promotion_verdict() -> None:
    from overmind.harness.online_gate import SUITES, OnlineGateSummary, decide_promotion

    assert len(SUITES["ladder10"]) == 10
    assert len(SUITES["ladder12"]) == 12
    assert "Chance" not in SUITES["ladder10"]

    base = {
        "win_rate": 0.50,
        "mle_elo": 1543.0,
        "mean_pre75_win_prob": 0.50,
        "per_slot": {
            "CompetitiveBotTest@PersephoneAIE_v4": "W",
            "Krillin@LeyLinesAIE_v3": "W",
            "Stockfish@PersephoneAIE_v4": "L",
        },
    }

    inc = OnlineGateSummary("2026-12-16", 3, 2, 1, 0, 1550.0, 0.55, 200.0, 0, {})
    assert decide_promotion(inc, base)[0] == "INCONCLUSIVE"

    # Incomplete slot coverage (e.g., Unknown dropped 1 slot) must block PROMOTE
    missing = OnlineGateSummary(
        "2026-12-16", 9, 6, 3, 1, 1600.0, 0.60, 150.0, 0, {},
        per_slot={"CompetitiveBotTest@PersephoneAIE_v4": "W", "Krillin@LeyLinesAIE_v3": "W"},
        expected_slots=10,
    )
    assert decide_promotion(missing, base)[0] == "INCONCLUSIVE"

    # Paired W->L regression must REJECT even when aggregate win_rate/Elo are higher
    paired_reg = OnlineGateSummary(
        "2026-12-16", 10, 6, 4, 0, 1580.0, 0.58, 150.0, 0, {},
        per_slot={
            "CompetitiveBotTest@PersephoneAIE_v4": "W",
            "Krillin@LeyLinesAIE_v3": "L",
            "Stockfish@PersephoneAIE_v4": "W",
        },
    )
    verdict, reasons = decide_promotion(paired_reg, base)
    assert verdict == "REJECT"
    assert any("paired W->L" in r for r in reasons)

    good = OnlineGateSummary(
        "2026-12-16", 10, 6, 4, 0, 1580.0, 0.58, 220.0, 0, {},
        per_slot={
            "CompetitiveBotTest@PersephoneAIE_v4": "W",
            "Krillin@LeyLinesAIE_v3": "W",
            "Stockfish@PersephoneAIE_v4": "W",
        },
    )
    assert decide_promotion(good, base)[0] == "PROMOTE"

    gas_bug = OnlineGateSummary("2026-12-16", 10, 6, 4, 0, 1580.0, 0.58, 520.0, 3, {})
    assert decide_promotion(gas_bug, base)[0] == "REJECT"

    elo_drop = OnlineGateSummary("2026-12-16", 10, 3, 7, 0, 1410.0, 0.35, 220.0, 0, {})
    assert decide_promotion(elo_drop, base)[0] == "REJECT"

