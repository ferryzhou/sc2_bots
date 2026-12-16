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
    assert len(probes) == 15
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
    assert o3.total == 15
    assert 0 <= o3.passed_count <= 15
