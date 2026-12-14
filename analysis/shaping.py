"""Potential-based dense RL reward shaping powered by the frozen v5 win-prob model.

Implements Ng, Harada & Russell (1999) potential-based shaping:
    F(s_t, s_{t+1}) = gamma * Phi(s_{t+1}) - Phi(s_t)

Because F is a difference of state potentials Phi(s), adding F to the sparse
terminal win/loss reward (+1 / -1) preserves the optimal policy while giving
offline or online RL pipelines (e.g. `overmind/`) dense step-by-step feedback
on whether each macro/tactical transition improved the game state.

Usage:
    from analysis.shaping import compute_replay_shaping, shaping_reward

    traj = compute_replay_shaping("game.SC2Replay", our_pid=1, step_sec=15)
    for step in traj["transitions"]:
        print(step["t_sec"], step["v_curr"], step["shaping_reward"], step["total_reward"])
"""

from __future__ import annotations

import math
import sys
from pathlib import Path
from typing import Any

_ANALYSIS_DIR = str(Path(__file__).resolve().parent)
if _ANALYSIS_DIR not in sys.path:
    sys.path.insert(0, _ANALYSIS_DIR)

import replay_features as rf
import win_prob_model as wpm

_EPS = 1e-4


def potential_value(win_prob: float, mode: str = "win_prob", logit_clip: float = 4.0) -> float:
    """Map a win probability in [0, 1] to a bounded state potential Phi(s).

    Modes:
        - "win_prob": Phi(s) = 2 * p - 1 in [-1, 1] (centered, zero-sum: Phi(p) == -Phi(1-p)).
        - "logit":    Phi(s) = clip(log(p / (1 - p)), -logit_clip, logit_clip) / logit_clip in [-1, 1].
    """
    p = min(max(float(win_prob), _EPS), 1.0 - _EPS)
    if mode == "win_prob":
        return 2.0 * p - 1.0
    if mode == "logit":
        raw = math.log(p / (1.0 - p))
        clipped = min(max(raw, -logit_clip), logit_clip)
        return clipped / logit_clip
    raise ValueError(f"Unsupported potential mode: {mode!r} (expected 'win_prob' or 'logit')")


def shaping_reward(
    v_curr: float,
    v_next: float,
    *,
    gamma: float = 0.99,
    scale: float = 1.0,
    mode: str = "win_prob",
    terminal: bool = False,
    won: bool | None = None,
    terminal_weight: float = 1.0,
) -> dict[str, float]:
    """Compute potential-based shaping reward and combined total reward for one transition.

    When `terminal=True`, the next state potential Phi(s_T) is defined as 0.0 per
    Ng et al. (1999) so terminal states do not bias policy invariance, and the
    sparse terminal reward (+1.0 for win, -1.0 for loss) is added if `won` is set.
    """
    phi_curr = potential_value(v_curr, mode=mode)
    phi_next = 0.0 if terminal else potential_value(v_next, mode=mode)
    f_shaping = scale * (gamma * phi_next - phi_curr)
    r_term = 0.0
    if terminal and won is not None:
        r_term = terminal_weight * (1.0 if won else -1.0)
    return {
        "phi_curr": phi_curr,
        "phi_next": phi_next,
        "shaping_reward": f_shaping,
        "terminal_reward": r_term,
        "total_reward": f_shaping + r_term,
    }


def compute_replay_shaping(
    replay_path: str | Path,
    our_pid: int = 1,
    *,
    step_sec: int = 15,
    start_sec: int = 60,
    gamma: float = 0.99,
    scale: float = 1.0,
    mode: str = "win_prob",
    terminal_weight: float = 1.0,
    use_actions: bool = False,
) -> dict[str, Any]:
    """Extract a dense reward-shaped trajectory from a single SC2 replay.

    Args:
        replay_path: Path to `.SC2Replay` file.
        our_pid: Player ID (1 or 2) to score from.
        step_sec: Transition step size in game seconds.
        start_sec: First timestamp to evaluate (default 60s).
        gamma: Discount factor for potential-based shaping.
        scale: Multiplier on the shaping reward term.
        mode: Potential transform ("win_prob" or "logit").
        terminal_weight: Weight on sparse terminal (+1/-1) outcome reward.
        use_actions: Whether to load level-4 APM/EPM/camera action features.

    Returns:
        Dict with metadata (`replay`, `our_pid`, `won`, `duration_sec`, `gamma`,
        `mode`, `total_shaping_return`, `total_return`) and `transitions` list.
    """
    ev = rf.load_replay_events(Path(replay_path), include_actions=use_actions)
    dur = int(ev["length"])
    winner_pid = ev.get("winner_pid")
    won = (winner_pid == our_pid) if winner_pid in (1, 2) else None

    times = list(range(start_sec, max(start_sec, dur) + 1, step_sec))
    if not times or times[-1] < dur:
        times.append(dur)

    values: list[float] = []
    for t in times:
        pair = rf.extract_pair_at(ev, t)
        v = float(
            wpm.predict_win_prob(
                pair["diff"],
                our_pid=our_pid,
                context=pair.get("context"),
                action_diff=pair.get("action_diff") if use_actions else None,
                use_actions=use_actions,
            )
        )
        values.append(v)

    transitions: list[dict[str, Any]] = []
    for idx in range(len(times) - 1):
        is_term = idx == len(times) - 2
        res = shaping_reward(
            values[idx],
            values[idx + 1],
            gamma=gamma,
            scale=scale,
            mode=mode,
            terminal=is_term,
            won=won if is_term else None,
            terminal_weight=terminal_weight,
        )
        transitions.append(
            {
                "t_sec": times[idx],
                "t_next_sec": times[idx + 1],
                "v_curr": round(values[idx], 6),
                "v_next": round(values[idx + 1], 6),
                "terminal": is_term,
                **{k: round(val, 6) for k, val in res.items()},
            }
        )

    return {
        "replay": str(replay_path),
        "our_pid": our_pid,
        "won": won,
        "duration_sec": dur,
        "step_sec": step_sec,
        "gamma": gamma,
        "scale": scale,
        "mode": mode,
        "num_transitions": len(transitions),
        "total_shaping_return": round(sum(tr["shaping_reward"] for tr in transitions), 6),
        "total_return": round(sum(tr["total_reward"] for tr in transitions), 6),
        "transitions": transitions,
    }
