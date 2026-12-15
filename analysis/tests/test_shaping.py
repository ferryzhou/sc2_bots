"""Unit tests for potential-based dense RL reward shaping (`analysis/shaping.py`)."""

from __future__ import annotations

import math
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from analysis.shaping import compute_replay_shaping, potential_value, shaping_reward


@pytest.mark.parametrize("mode", ["win_prob", "logit"])
def test_potential_antisymmetry_and_bounds(mode: str) -> None:
    for p in (0.01, 0.2, 0.5, 0.8, 0.99):
        phi_p = potential_value(p, mode=mode)
        phi_q = potential_value(1.0 - p, mode=mode)
        assert -1.0 <= phi_p <= 1.0
        assert math.isclose(phi_p, -phi_q, abs_tol=1e-9)
    assert math.isclose(potential_value(0.5, mode=mode), 0.0, abs_tol=1e-9)


def test_potential_invalid_mode_raises() -> None:
    with pytest.raises(ValueError):
        potential_value(0.5, mode="invalid")


@pytest.mark.parametrize("mode", ["win_prob", "logit"])
def test_undiscounted_telescoping_identity(mode: str) -> None:
    """With gamma=1.0, sum of shaping rewards telescopes to -Phi(s_0) on terminal trajectories."""
    probs = [0.50, 0.62, 0.78, 0.45, 0.15]
    total_f = 0.0
    for i in range(len(probs) - 1):
        is_term = i == len(probs) - 2
        res = shaping_reward(
            probs[i], probs[i + 1], gamma=1.0, mode=mode, terminal=is_term, won=False
        )
        total_f += res["shaping_reward"]
    expected = 0.0 - potential_value(probs[0], mode=mode)
    assert math.isclose(total_f, expected, abs_tol=1e-9)


@pytest.mark.parametrize("mode", ["win_prob", "logit"])
def test_transition_zero_sum_under_player_swap(mode: str) -> None:
    r1 = shaping_reward(0.42, 0.71, gamma=0.99, mode=mode, terminal=False)
    r2 = shaping_reward(1.0 - 0.42, 1.0 - 0.71, gamma=0.99, mode=mode, terminal=False)
    assert math.isclose(r1["shaping_reward"], -r2["shaping_reward"], abs_tol=1e-9)


def test_terminal_reward_sign() -> None:
    win = shaping_reward(0.8, 0.99, gamma=0.99, terminal=True, won=True, terminal_weight=2.0)
    loss = shaping_reward(0.2, 0.01, gamma=0.99, terminal=True, won=False, terminal_weight=2.0)
    assert win["phi_next"] == 0.0
    assert win["terminal_reward"] == 2.0
    assert loss["terminal_reward"] == -2.0


def test_replay_trajectory_zero_sum_if_cached_replay_available() -> None:
    sample_dir = Path("/tmp/bench_replays/aa")
    replays = sorted(sample_dir.glob("*.SC2Replay"))[:1] if sample_dir.exists() else []
    if not replays:
        pytest.skip("No cached sample replay available in /tmp/bench_replays/aa")
    t1 = compute_replay_shaping(replays[0], our_pid=1, step_sec=60, gamma=0.99)
    t2 = compute_replay_shaping(replays[0], our_pid=2, step_sec=60, gamma=0.99)
    assert t1["num_transitions"] == t2["num_transitions"] > 0
    for a, b in zip(t1["transitions"], t2["transitions"]):
        assert math.isclose(a["shaping_reward"], -b["shaping_reward"], abs_tol=1e-5)
