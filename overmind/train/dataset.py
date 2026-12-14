"""Offline dataset loader with game-level train/val splitting for OvermindBot."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np

from overmind.bot.policy import ACTION_DEFAULT_DRONE_RATIO
from overmind.bot.rl_schema import COMBAT_DIM, NUM_MACRO_ACTIONS, STATE_DIM, MacroAction


@dataclass
class OfflineMacroDataset:
    states: np.ndarray       # (N, STATE_DIM) float32
    actions: np.ndarray      # (N,) int64
    rewards: np.ndarray      # (N,) float32
    next_states: np.ndarray  # (N, STATE_DIM) float32
    dones: np.ndarray        # (N,) float32
    valid_masks: Optional[np.ndarray] = None  # (N, NUM_MACRO_ACTIONS) bool
    game_ids: Optional[np.ndarray] = None     # (N,) int64
    drone_ratios: Optional[np.ndarray] = None  # (N,) float32 in [0, 1]
    num_games: int = 0

    def __post_init__(self) -> None:
        n = len(self.actions)
        if self.valid_masks is None:
            self.valid_masks = np.ones((n, NUM_MACRO_ACTIONS), dtype=bool)
        if self.game_ids is None:
            self.game_ids = np.arange(n, dtype=np.int64)
        if self.drone_ratios is None:
            self.drone_ratios = np.array(
                [ACTION_DEFAULT_DRONE_RATIO[MacroAction(int(a))] for a in self.actions],
                dtype=np.float32,
            )


@dataclass
class OfflineCombatDataset:
    features: np.ndarray  # (M, COMBAT_DIM) float32
    labels: np.ndarray    # (M,) float32 in [0.0, 1.0]
    game_ids: Optional[np.ndarray] = None  # (M,) int64
    num_games: int = 0

    def __post_init__(self) -> None:
        if self.game_ids is None:
            self.game_ids = np.arange(len(self.labels), dtype=np.int64)


def split_macro_by_game(
    ds: OfflineMacroDataset,
    val_frac: float = 0.2,
    seed: int = 42,
) -> tuple[OfflineMacroDataset, OfflineMacroDataset]:
    """Split macro transitions strictly by game_id (zero temporal leakage)."""
    unique_games = np.unique(ds.game_ids)
    if len(unique_games) < 2 or val_frac <= 0.0:
        return ds, ds

    rng = np.random.default_rng(seed)
    perm = rng.permutation(unique_games)
    n_val = max(1, int(round(len(unique_games) * val_frac)))
    n_val = min(n_val, len(unique_games) - 1)
    val_set = set(perm[:n_val].tolist())
    is_val = np.array([gid in val_set for gid in ds.game_ids], dtype=bool)
    is_tr = ~is_val

    def _slice(mask: np.ndarray) -> OfflineMacroDataset:
        gids = ds.game_ids[mask]
        return OfflineMacroDataset(
            states=ds.states[mask],
            actions=ds.actions[mask],
            rewards=ds.rewards[mask],
            next_states=ds.next_states[mask],
            dones=ds.dones[mask],
            valid_masks=ds.valid_masks[mask],
            game_ids=gids,
            drone_ratios=ds.drone_ratios[mask],
            num_games=len(np.unique(gids)),
        )

    return _slice(is_tr), _slice(is_val)


def split_combat_by_game(
    ds: OfflineCombatDataset,
    val_frac: float = 0.2,
    seed: int = 42,
) -> tuple[OfflineCombatDataset, OfflineCombatDataset]:
    """Split combat skirmishes strictly by game_id (zero same-game leakage)."""
    unique_games = np.unique(ds.game_ids)
    if len(unique_games) < 2 or val_frac <= 0.0:
        return ds, ds

    rng = np.random.default_rng(seed)
    perm = rng.permutation(unique_games)
    n_val = max(1, int(round(len(unique_games) * val_frac)))
    n_val = min(n_val, len(unique_games) - 1)
    val_set = set(perm[:n_val].tolist())
    is_val = np.array([gid in val_set for gid in ds.game_ids], dtype=bool)
    is_tr = ~is_val

    def _slice(mask: np.ndarray) -> OfflineCombatDataset:
        gids = ds.game_ids[mask]
        return OfflineCombatDataset(
            features=ds.features[mask],
            labels=ds.labels[mask],
            game_ids=gids,
            num_games=len(np.unique(gids)),
        )

    return _slice(is_tr), _slice(is_val)


def load_macro_dataset(trajectory_dir: Path) -> OfflineMacroDataset:
    """Load all macro transitions from `*.jsonl` files under `trajectory_dir`."""
    states, actions, rewards, next_states, dones, masks, gids, drs = [], [], [], [], [], [], [], []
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
            gid = num_games
            num_games += 1
            for st in steps:
                act_int = int(st["a"])
                states.append(st["s"])
                actions.append(act_int)
                rewards.append(float(st["r"]))
                next_states.append(st["s_next"])
                dones.append(1.0 if st["done"] else 0.0)
                raw_mask = st.get("mask")
                if raw_mask is not None and len(raw_mask) == NUM_MACRO_ACTIONS:
                    masks.append([bool(m) for m in raw_mask])
                else:
                    masks.append([True] * NUM_MACRO_ACTIONS)
                raw_dr = st.get("dr")
                if raw_dr is not None:
                    drs.append(float(raw_dr))
                else:
                    drs.append(ACTION_DEFAULT_DRONE_RATIO[MacroAction(act_int)])
                gids.append(gid)

    if not states:
        return OfflineMacroDataset(
            states=np.zeros((0, STATE_DIM), dtype=np.float32),
            actions=np.zeros((0,), dtype=np.int64),
            rewards=np.zeros((0,), dtype=np.float32),
            next_states=np.zeros((0, STATE_DIM), dtype=np.float32),
            dones=np.zeros((0,), dtype=np.float32),
            valid_masks=np.zeros((0, NUM_MACRO_ACTIONS), dtype=bool),
            game_ids=np.zeros((0,), dtype=np.int64),
            drone_ratios=np.zeros((0,), dtype=np.float32),
            num_games=0,
        )

    return OfflineMacroDataset(
        states=np.asarray(states, dtype=np.float32),
        actions=np.asarray(actions, dtype=np.int64),
        rewards=np.asarray(rewards, dtype=np.float32),
        next_states=np.asarray(next_states, dtype=np.float32),
        dones=np.asarray(dones, dtype=np.float32),
        valid_masks=np.asarray(masks, dtype=bool),
        game_ids=np.asarray(gids, dtype=np.int64),
        drone_ratios=np.asarray(drs, dtype=np.float32),
        num_games=num_games,
    )


def load_combat_dataset(trajectory_dir: Path) -> OfflineCombatDataset:
    """Load all labeled skirmishes from `*.jsonl` files under `trajectory_dir`."""
    xs, ys, gids = [], [], []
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
            gid = num_games
            num_games += 1
            for sk in skirmishes:
                xs.append(sk["x"])
                ys.append(float(sk["y"]))
                gids.append(gid)

    if not xs:
        return OfflineCombatDataset(
            features=np.zeros((0, COMBAT_DIM), dtype=np.float32),
            labels=np.zeros((0,), dtype=np.float32),
            game_ids=np.zeros((0,), dtype=np.int64),
            num_games=0,
        )

    return OfflineCombatDataset(
        features=np.asarray(xs, dtype=np.float32),
        labels=np.asarray(ys, dtype=np.float32),
        game_ids=np.asarray(gids, dtype=np.int64),
        num_games=num_games,
    )
