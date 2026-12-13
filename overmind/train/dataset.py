"""Offline dataset loader for OvermindBot trajectory JSONL files."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from overmind.bot.rl_schema import COMBAT_DIM, STATE_DIM


@dataclass
class OfflineMacroDataset:
    states: np.ndarray       # (N, STATE_DIM) float32
    actions: np.ndarray      # (N,) int64
    rewards: np.ndarray      # (N,) float32
    next_states: np.ndarray  # (N, STATE_DIM) float32
    dones: np.ndarray        # (N,) float32
    num_games: int = 0


@dataclass
class OfflineCombatDataset:
    features: np.ndarray  # (M, COMBAT_DIM) float32
    labels: np.ndarray    # (M,) float32 in {0.0, 1.0}
    num_games: int = 0


def load_macro_dataset(trajectory_dir: Path) -> OfflineMacroDataset:
    """Load all macro transitions from `*.jsonl` files under `trajectory_dir`."""
    states, actions, rewards, next_states, dones = [], [], [], [], []
    num_games = 0
    for path in sorted(Path(trajectory_dir).glob("*.jsonl")):
        for line in path.read_text().splitlines():
            line = line.strip()
            if not line:
                continue
            game = json.loads(line)
            steps = game.get("steps", [])
            if not steps:
                continue
            num_games += 1
            for st in steps:
                states.append(st["s"])
                actions.append(int(st["a"]))
                rewards.append(float(st["r"]))
                next_states.append(st["s_next"])
                dones.append(1.0 if st["done"] else 0.0)

    if not states:
        return OfflineMacroDataset(
            states=np.zeros((0, STATE_DIM), dtype=np.float32),
            actions=np.zeros((0,), dtype=np.int64),
            rewards=np.zeros((0,), dtype=np.float32),
            next_states=np.zeros((0, STATE_DIM), dtype=np.float32),
            dones=np.zeros((0,), dtype=np.float32),
            num_games=0,
        )

    return OfflineMacroDataset(
        states=np.asarray(states, dtype=np.float32),
        actions=np.asarray(actions, dtype=np.int64),
        rewards=np.asarray(rewards, dtype=np.float32),
        next_states=np.asarray(next_states, dtype=np.float32),
        dones=np.asarray(dones, dtype=np.float32),
        num_games=num_games,
    )


def load_combat_dataset(trajectory_dir: Path) -> OfflineCombatDataset:
    """Load all labeled skirmishes from `*.jsonl` files under `trajectory_dir`."""
    xs, ys = [], []
    num_games = 0
    for path in sorted(Path(trajectory_dir).glob("*.jsonl")):
        for line in path.read_text().splitlines():
            line = line.strip()
            if not line:
                continue
            game = json.loads(line)
            skirmishes = game.get("skirmishes", [])
            if not skirmishes:
                continue
            num_games += 1
            for sk in skirmishes:
                xs.append(sk["x"])
                ys.append(float(sk["y"]))

    if not xs:
        return OfflineCombatDataset(
            features=np.zeros((0, COMBAT_DIM), dtype=np.float32),
            labels=np.zeros((0,), dtype=np.float32),
            num_games=0,
        )

    return OfflineCombatDataset(
        features=np.asarray(xs, dtype=np.float32),
        labels=np.asarray(ys, dtype=np.float32),
        num_games=num_games,
    )
