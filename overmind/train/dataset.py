"""Offline dataset loader with game-level train/val splitting for OvermindBot."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np

from overmind.bot.policy import ACTION_DEFAULT_DRONE_RATIO
from overmind.bot.rl_schema import (
    COMBAT_DIM,
    NUM_MACRO_ACTIONS,
    STATE_DIM,
    MacroAction,
    Posture,
    TechTarget,
    factorized_to_joint,
    joint_to_factorized,
    legacy_action_to_factorized,
)


@dataclass
class OfflineMacroDataset:
    states: np.ndarray       # (N, STATE_DIM) float32
    actions: np.ndarray      # (N,) int64 — joint index posture*5 + tech in [0, 14]
    rewards: np.ndarray      # (N,) float32
    next_states: np.ndarray  # (N, STATE_DIM) float32
    dones: np.ndarray        # (N,) float32
    valid_masks: Optional[np.ndarray] = None  # (N, NUM_MACRO_ACTIONS) bool
    game_ids: Optional[np.ndarray] = None     # (N,) int64
    drone_ratios: Optional[np.ndarray] = None  # (N,) float32 in [0, 1]
    postures: Optional[np.ndarray] = None     # (N,) int64 in [0, 2]
    techs: Optional[np.ndarray] = None        # (N,) int64 in [0, 4]
    target_bases: Optional[np.ndarray] = None  # (N,) float32 in [0, 1]
    target_gas: Optional[np.ndarray] = None    # (N,) float32 in [0, 1]
    unit_mix: Optional[np.ndarray] = None      # (N, 4) float32 [ling, roach, hydra, air]
    sample_weights: Optional[np.ndarray] = None  # (N,) float32 trajectory EQ/macro weights
    num_games: int = 0

    def __post_init__(self) -> None:
        from overmind.bot.rl_schema import TechTarget, tech_target_to_unit_mix

        n = len(self.actions)
        if self.valid_masks is None:
            self.valid_masks = np.ones((n, NUM_MACRO_ACTIONS), dtype=bool)
        if self.game_ids is None:
            self.game_ids = np.arange(n, dtype=np.int64)
        if self.postures is None or self.techs is None:
            ps, ts = [], []
            for a in self.actions:
                p, t = joint_to_factorized(int(a))
                ps.append(int(p))
                ts.append(int(t))
            self.postures = np.asarray(ps, dtype=np.int64)
            self.techs = np.asarray(ts, dtype=np.int64)
        if self.drone_ratios is None:
            self.drone_ratios = np.where(self.postures == int(Posture.DEFEND), 0.0, 0.35).astype(np.float32)
        if self.target_bases is None:
            self.target_bases = np.full(n, 0.25, dtype=np.float32)
        if self.target_gas is None:
            self.target_gas = np.full(n, 0.25, dtype=np.float32)
        if self.unit_mix is None:
            self.unit_mix = np.asarray(
                [tech_target_to_unit_mix(TechTarget(int(t))) for t in self.techs],
                dtype=np.float32,
            )
        if self.sample_weights is None:
            self.sample_weights = np.ones(n, dtype=np.float32)


@dataclass
class OfflineCombatDataset:
    features: np.ndarray  # (M, COMBAT_DIM) float32
    labels: np.ndarray    # (M,) float32 in [0.0, 1.0]
    game_ids: Optional[np.ndarray] = None  # (M,) int64
    tactics: Optional[np.ndarray] = None   # (M,) int64 in [0, 2]
    num_games: int = 0

    def __post_init__(self) -> None:
        from overmind.bot.rl_schema import heuristic_combat_tactic

        if self.game_ids is None:
            self.game_ids = np.arange(len(self.labels), dtype=np.int64)
        if self.tactics is None:
            self.tactics = np.array(
                [
                    int(heuristic_combat_tactic(float(f[2]), float(f[10]), float(f[12]), float(f[0]), float(f[1])))
                    for f in self.features
                ],
                dtype=np.int64,
            )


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
            postures=ds.postures[mask],
            techs=ds.techs[mask],
            target_bases=ds.target_bases[mask],
            target_gas=ds.target_gas[mask],
            unit_mix=ds.unit_mix[mask],
            sample_weights=ds.sample_weights[mask],
            num_games=len(np.unique(gids)),
        )

    return _slice(is_tr), _slice(is_val)


def mix_rehearsal(
    live_ds: OfflineMacroDataset,
    boot_ds: OfflineMacroDataset,
    rehearsal_frac: float = 0.35,
    seed: int = 42,
) -> OfflineMacroDataset:
    """Mix a game-level stratified subset of bootstrap GM games into live_ds to prevent forgetting.

    Prioritizes GM games that contain rarer air/tech transitions (SPIRE, ROACH_HYDRA, DEFEND)
    while keeping all game_ids strictly disjoint.
    """
    if rehearsal_frac <= 0.0 or boot_ds.num_games == 0 or len(live_ds.actions) == 0:
        return live_ds

    target_steps = max(1, int(round(len(live_ds.actions) * rehearsal_frac)))
    rng = np.random.default_rng(seed)
    boot_gids = np.unique(boot_ds.game_ids)

    # Score each GM game by presence of rarer TechTargets (SPIRE/ROACH_HYDRA) & DEFEND posture
    priority_gids: list[int] = []
    other_gids: list[int] = []
    for gid in boot_gids:
        m = boot_ds.game_ids == gid
        has_rare = (
            np.any(boot_ds.techs[m] == int(TechTarget.SPIRE))
            or np.any(boot_ds.techs[m] == int(TechTarget.ROACH_HYDRA))
            or np.any(boot_ds.postures[m] == int(Posture.DEFEND))
        )
        (priority_gids if has_rare else other_gids).append(int(gid))

    rng.shuffle(priority_gids)
    rng.shuffle(other_gids)
    ordered = priority_gids + other_gids

    chosen_gids: list[int] = []
    acc_steps = 0
    for gid in ordered:
        if acc_steps >= target_steps and chosen_gids:
            break
        chosen_gids.append(gid)
        acc_steps += int(np.sum(boot_ds.game_ids == gid))

    chosen_set = set(chosen_gids)
    b_mask = np.array([int(g) in chosen_set for g in boot_ds.game_ids], dtype=bool)
    gid_offset = int(np.max(live_ds.game_ids)) + 1 if len(live_ds.game_ids) > 0 else 0
    # Remap selected bootstrap game_ids to contiguous disjoint IDs
    remap = {g: gid_offset + i for i, g in enumerate(sorted(chosen_set))}
    b_gids = np.array([remap[int(g)] for g in boot_ds.game_ids[b_mask]], dtype=np.int64)

    all_gids = np.concatenate([live_ds.game_ids, b_gids])
    return OfflineMacroDataset(
        states=np.concatenate([live_ds.states, boot_ds.states[b_mask]], axis=0),
        actions=np.concatenate([live_ds.actions, boot_ds.actions[b_mask]], axis=0),
        rewards=np.concatenate([live_ds.rewards, boot_ds.rewards[b_mask]], axis=0),
        next_states=np.concatenate([live_ds.next_states, boot_ds.next_states[b_mask]], axis=0),
        dones=np.concatenate([live_ds.dones, boot_ds.dones[b_mask]], axis=0),
        valid_masks=np.concatenate([live_ds.valid_masks, boot_ds.valid_masks[b_mask]], axis=0),
        game_ids=all_gids,
        drone_ratios=np.concatenate([live_ds.drone_ratios, boot_ds.drone_ratios[b_mask]], axis=0),
        postures=np.concatenate([live_ds.postures, boot_ds.postures[b_mask]], axis=0),
        techs=np.concatenate([live_ds.techs, boot_ds.techs[b_mask]], axis=0),
        target_bases=np.concatenate([live_ds.target_bases, boot_ds.target_bases[b_mask]], axis=0),
        target_gas=np.concatenate([live_ds.target_gas, boot_ds.target_gas[b_mask]], axis=0),
        unit_mix=np.concatenate([live_ds.unit_mix, boot_ds.unit_mix[b_mask]], axis=0),
        sample_weights=np.concatenate([live_ds.sample_weights, boot_ds.sample_weights[b_mask]], axis=0),
        num_games=len(np.unique(all_gids)),
    )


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
            tactics=ds.tactics[mask],
            num_games=len(np.unique(gids)),
        )

    return _slice(is_tr), _slice(is_val)


def _trajectory_quality_weight(game: dict, steps: list[dict]) -> float:
    """Compute trajectory weight favoring high-EQ 3-base macro ZvT/ZvP without downweighting ZvZ."""
    # vs_zerg is feature index 3; ZvZ naturally stays 2-base early so keep uniform weight
    if steps and float(steps[0]["s"][3]) > 0.5:
        return 1.0
    w5 = 0.0
    b5 = 1.0
    for st in steps:
        t = float(st.get("t", st["s"][0] * 1200.0))
        if t >= 290.0:
            w5 = float(st["s"][4]) * 80.0
            b5 = float(st["s"][5]) * 6.0
            break
    if w5 >= 35.0 and b5 >= 2.8:
        w = 2.4
    elif w5 >= 30.0:
        w = 1.7
    elif w5 > 0.0 and w5 < 28.0:
        # Downweight non-ZvZ low-drone cheese/all-in games (even wins) to protect 2:30 macro openings
        w = 0.25
    else:
        w = 0.7
    eq = game.get("eq_score")
    if eq is not None:
        w *= float(max(0.35, min(1.3, (float(eq) - 60.0) / 30.0)))
    return float(w)


def load_macro_dataset(trajectory_dir: Path, horizon_steps: int = 1, gamma: float = 0.97) -> OfflineMacroDataset:
    """Load all macro transitions from `*.jsonl` files under `trajectory_dir`.

    When `horizon_steps > 1` (e.g. `9` for 90s `Delta_V90` on 10s steps) and the game has
    v5 `v_est` values, constructs exact telescoping n-step potential-based shaped returns:
        r_n = 0.5 * (gamma^k * v_est[i+k] - v_est[i]) [+ gamma^k * term_r if terminal]
    with `s_next = steps[i+k]["s"]` and `done = (i+k == T-1)`.
    """
    from overmind.bot.rl_schema import TechTarget, tech_target_to_unit_mix

    states, actions, rewards, next_states, dones, masks, gids, drs, postures, techs, tbs, tgs, umixes, sws = (
        [], [], [], [], [], [], [], [], [], [], [], [], [], []
    )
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
            traj_w = _trajectory_quality_weight(game, steps)
            n_st = len(steps)
            has_v_est = horizon_steps > 1 and any(abs(float(st.get("v_est", 0.0))) > 1e-6 for st in steps)
            term_r = float(steps[-1].get("r", 0.0))
            for i, st in enumerate(steps):
                raw_a = int(st["a"])
                if "posture" in st and "tech" in st:
                    p_int = int(st["posture"])
                    t_int = int(st["tech"])
                    joint_a = factorized_to_joint(p_int, t_int)
                else:
                    p_enum, t_enum = legacy_action_to_factorized(raw_a)
                    p_int, t_int = int(p_enum), int(t_enum)
                    joint_a = factorized_to_joint(p_int, t_int)

                states.append(st["s"])
                actions.append(joint_a)
                postures.append(p_int)
                techs.append(t_int)
                if has_v_est and not st["done"]:
                    j = min(i + horizon_steps, n_st - 1)
                    k = j - i
                    v_i = float(st.get("v_est", 0.5))
                    v_j = float(steps[j].get("v_est", v_i))
                    r_n = 0.5 * ((gamma ** k) * v_j - v_i)
                    if j == n_st - 1:
                        r_n += (gamma ** k) * term_r
                        done_n = 1.0
                    else:
                        done_n = 0.0
                    rewards.append(float(r_n))
                    next_states.append(steps[j]["s"])
                    dones.append(done_n)
                else:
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
                    drs.append(ACTION_DEFAULT_DRONE_RATIO[MacroAction(raw_a)])
                tbs.append(float(st.get("tb", 0.25)))
                tgs.append(float(st.get("tg", 0.25)))
                raw_umix = st.get("umix")
                if raw_umix is not None and len(raw_umix) == 4:
                    umix_vec = [float(v) for v in raw_umix]
                else:
                    umix_vec = list(tech_target_to_unit_mix(TechTarget(t_int)))
                umixes.append(umix_vec)
                if "step_w" in st:
                    w_step = float(st["step_w"])
                else:
                    w_step = traj_w
                    # Non-ZvZ anti-air importance balancing (smoothed enemy_air_ratio >= 0.06, ZvZ untouched)
                    s_vec = st["s"]
                    if (
                        float(s_vec[3]) < 0.5
                        and len(s_vec) > 30
                        and float(s_vec[30]) >= 0.06
                        and (umix_vec[2] + umix_vec[3]) >= 0.15
                    ):
                        w_step *= 1.8
                sws.append(w_step)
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
            postures=np.zeros((0,), dtype=np.int64),
            techs=np.zeros((0,), dtype=np.int64),
            target_bases=np.zeros((0,), dtype=np.float32),
            target_gas=np.zeros((0,), dtype=np.float32),
            unit_mix=np.zeros((0, 4), dtype=np.float32),
            sample_weights=np.zeros((0,), dtype=np.float32),
            num_games=0,
        )

    sw_arr = np.asarray(sws, dtype=np.float32)
    sw_arr = sw_arr / max(1e-6, float(np.mean(sw_arr)))

    return OfflineMacroDataset(
        states=np.asarray(states, dtype=np.float32),
        actions=np.asarray(actions, dtype=np.int64),
        rewards=np.asarray(rewards, dtype=np.float32),
        next_states=np.asarray(next_states, dtype=np.float32),
        dones=np.asarray(dones, dtype=np.float32),
        valid_masks=np.asarray(masks, dtype=bool),
        game_ids=np.asarray(gids, dtype=np.int64),
        drone_ratios=np.asarray(drs, dtype=np.float32),
        postures=np.asarray(postures, dtype=np.int64),
        techs=np.asarray(techs, dtype=np.int64),
        target_bases=np.asarray(tbs, dtype=np.float32),
        target_gas=np.asarray(tgs, dtype=np.float32),
        unit_mix=np.asarray(umixes, dtype=np.float32),
        sample_weights=sw_arr,
        num_games=num_games,
    )


def load_combat_dataset(trajectory_dir: Path) -> OfflineCombatDataset:
    """Load all labeled skirmishes from `*.jsonl` files under `trajectory_dir`."""
    from overmind.bot.rl_schema import heuristic_combat_tactic

    xs, ys, gids, tactics = [], [], [], []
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
                x = sk["x"]
                xs.append(x)
                ys.append(float(sk["y"]))
                gids.append(gid)
                if "tactic" in sk:
                    tactics.append(int(sk["tactic"]))
                else:
                    tactics.append(
                        int(heuristic_combat_tactic(float(x[2]), float(x[10]), float(x[12]), float(x[0]), float(x[1])))
                    )

    if not xs:
        return OfflineCombatDataset(
            features=np.zeros((0, COMBAT_DIM), dtype=np.float32),
            labels=np.zeros((0,), dtype=np.float32),
            game_ids=np.zeros((0,), dtype=np.int64),
            tactics=np.zeros((0,), dtype=np.int64),
            num_games=0,
        )

    return OfflineCombatDataset(
        features=np.asarray(xs, dtype=np.float32),
        labels=np.asarray(ys, dtype=np.float32),
        game_ids=np.asarray(gids, dtype=np.int64),
        tactics=np.asarray(tactics, dtype=np.int64),
        num_games=num_games,
    )
