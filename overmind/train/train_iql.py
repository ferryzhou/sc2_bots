"""Pure-NumPy Twin-Q Implicit Q-Learning (IQL) offline trainer for OvermindBot.

Implements Kostrikov et al. (2022) IQL without requiring PyTorch or GPU:
  1. Twin-Q targets:         Q_min(s,a) = min(Q1_target(s,a), Q2_target(s,a))
  2. Expectile Value loss:   L_V = E[ |tau - 1(u < 0)| * u^2 ],  u = Q_min(s,a) - V(s)
  3. Bellman Twin-Q loss:    L_Qi = E[ (r + gamma*(1-d)*V(s') - Qi(s,a))^2 ]
  4. Masked AWR Actor loss:  L_pi = -E[ clip(exp(beta * (Q_min(s,a) - V(s))), max_w) * log pi_masked(a|s) ]
  5. Game-level holdout val: tracks val_v_loss & val_actor_loss and restores best val weights.

Exports compact pure-NumPy `.npz` weights directly loadable by `MacroPolicy`.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from overmind.bot.rl_schema import (
    FACTORIZED_ACTOR_DIM,
    NUM_JOINT_ACTIONS,
    NUM_POSTURES,
    NUM_TECH_TARGETS,
    STATE_DIM,
)
from overmind.train.dataset import (
    OfflineMacroDataset,
    load_macro_dataset,
    split_macro_by_game,
)


class TrainableMLP:
    """2-hidden-layer ReLU MLP with Adam optimizer in pure NumPy."""

    def __init__(
        self,
        in_dim: int,
        hidden: int,
        out_dim: int,
        rng: np.random.Generator,
        lr: float = 3e-3,
        weight_decay: float = 1e-4,
    ) -> None:
        self.lr = lr
        self.weight_decay = weight_decay
        self.params: dict[str, np.ndarray] = {
            "w1": (rng.standard_normal((in_dim, hidden)) * np.sqrt(2.0 / in_dim)).astype(np.float32),
            "b1": np.zeros((hidden,), dtype=np.float32),
            "w2": (rng.standard_normal((hidden, hidden)) * np.sqrt(2.0 / hidden)).astype(np.float32),
            "b2": np.zeros((hidden,), dtype=np.float32),
            "w3": (rng.standard_normal((hidden, out_dim)) * np.sqrt(1.0 / hidden)).astype(np.float32),
            "b3": np.zeros((out_dim,), dtype=np.float32),
        }
        self._m = {k: np.zeros_like(v) for k, v in self.params.items()}
        self._v = {k: np.zeros_like(v) for k, v in self.params.items()}
        self._t = 0
        self._anchor: dict[str, np.ndarray] | None = None
        self._anchor_lambda: float = 0.0

    def set_anchor(self, anchor_params: dict[str, np.ndarray], anchor_lambda: float) -> None:
        """Enable L2-SP regularization toward pretrained starting weights."""
        self._anchor = {k: v.copy() for k, v in anchor_params.items()}
        self._anchor_lambda = float(anchor_lambda)

    def forward(self, x: np.ndarray) -> tuple[np.ndarray, tuple[np.ndarray, ...]]:
        z1 = x @ self.params["w1"] + self.params["b1"]
        h1 = np.maximum(0.0, z1)
        z2 = h1 @ self.params["w2"] + self.params["b2"]
        h2 = np.maximum(0.0, z2)
        out = h2 @ self.params["w3"] + self.params["b3"]
        return out, (x, z1, h1, z2, h2)

    def backward_and_step(self, d_out: np.ndarray, cache: tuple[np.ndarray, ...]) -> None:
        x, z1, h1, z2, h2 = cache
        grads: dict[str, np.ndarray] = {}
        grads["w3"] = h2.T @ d_out + self.weight_decay * self.params["w3"]
        grads["b3"] = np.sum(d_out, axis=0)

        dh2 = d_out @ self.params["w3"].T
        dz2 = dh2 * (z2 > 0.0)
        grads["w2"] = h1.T @ dz2 + self.weight_decay * self.params["w2"]
        grads["b2"] = np.sum(dz2, axis=0)

        dh1 = dz2 @ self.params["w2"].T
        dz1 = dh1 * (z1 > 0.0)
        grads["w1"] = x.T @ dz1 + self.weight_decay * self.params["w1"]
        grads["b1"] = np.sum(dz1, axis=0)

        if self._anchor is not None and self._anchor_lambda > 0.0:
            for k in grads:
                grads[k] = grads[k] + self._anchor_lambda * (self.params[k] - self._anchor[k])

        self._t += 1
        b1, b2, eps = 0.9, 0.999, 1e-8
        for k, g in grads.items():
            g = np.clip(g, -5.0, 5.0)
            self._m[k] = b1 * self._m[k] + (1.0 - b1) * g
            self._v[k] = b2 * self._v[k] + (1.0 - b2) * (g * g)
            m_hat = self._m[k] / (1.0 - b1**self._t)
            v_hat = self._v[k] / (1.0 - b2**self._t)
            self.params[k] -= self.lr * m_hat / (np.sqrt(v_hat) + eps)

    def copy_from(self, other: "TrainableMLP", polyak: float = 1.0) -> None:
        for k in self.params:
            self.params[k] = (1.0 - polyak) * self.params[k] + polyak * other.params[k]

    def clone_params(self) -> dict[str, np.ndarray]:
        return {k: v.copy() for k, v in self.params.items()}

    def load_params(self, snap: dict[str, np.ndarray]) -> None:
        for k in self.params:
            self.params[k] = snap[k].copy()


@dataclass
class IQLMetrics:
    v_loss: float
    q_loss: float
    actor_loss: float
    val_v_loss: float
    val_actor_loss: float
    best_epoch: int
    num_samples: int
    val_samples: int


def _softmax_rows(logits: np.ndarray) -> np.ndarray:
    shifted = logits - np.max(logits, axis=1, keepdims=True)
    exps = np.exp(np.clip(shifted, -50.0, 0.0))
    return exps / np.maximum(1e-12, np.sum(exps, axis=1, keepdims=True))


def _masked_softmax(logits: np.ndarray, masks: np.ndarray) -> np.ndarray:
    """Compute row-wise softmax strictly over legal actions."""
    safe_masks = masks.copy()
    empty_rows = ~np.any(safe_masks, axis=1)
    if np.any(empty_rows):
        safe_masks[empty_rows] = True

    masked = np.where(safe_masks, logits, -1e9)
    shifted = masked - np.max(masked, axis=1, keepdims=True)
    exps = np.where(safe_masks, np.exp(np.clip(shifted, -50.0, 0.0)), 0.0)
    denom = np.maximum(1e-12, np.sum(exps, axis=1, keepdims=True))
    return exps / denom


def _eval_split(
    ds: OfflineMacroDataset,
    v_net: TrainableMLP,
    q1_target: TrainableMLP,
    q2_target: TrainableMLP,
    actor: TrainableMLP,
    expectile: float,
    beta: float,
    max_weight: float,
) -> tuple[float, float]:
    n = len(ds.actions)
    rows = np.arange(n)
    q1_all, _ = q1_target.forward(ds.states)
    q2_all, _ = q2_target.forward(ds.states)
    qt_sa = np.minimum(q1_all[rows, ds.actions], q2_all[rows, ds.actions])
    v_pred, _ = v_net.forward(ds.states)
    v_1d = v_pred[:, 0]
    diff = qt_sa - v_1d
    w_v = np.where(diff > 0.0, expectile, 1.0 - expectile)
    val_v_loss = float(np.mean(w_v * (diff**2)))

    exp_w = np.minimum(np.exp(np.clip(beta * diff, -10.0, 10.0)), max_weight)
    norm_w = exp_w / max(1e-6, float(np.mean(exp_w)))
    raw_out, _ = actor.forward(ds.states)

    p_probs = _softmax_rows(raw_out[:, :NUM_POSTURES])
    t_probs = _softmax_rows(raw_out[:, NUM_POSTURES : NUM_POSTURES + NUM_TECH_TARGETS])
    log_p = np.log(np.clip(p_probs[rows, ds.postures], 1e-8, 1.0))
    log_t = np.log(np.clip(t_probs[rows, ds.techs], 1e-8, 1.0))

    c_idx = NUM_POSTURES + NUM_TECH_TARGETS
    dr_pred = 1.0 / (1.0 + np.exp(-np.clip(raw_out[:, c_idx], -30.0, 30.0)))
    tb_pred = 1.0 / (1.0 + np.exp(-np.clip(raw_out[:, c_idx + 1], -30.0, 30.0)))
    tg_pred = 1.0 / (1.0 + np.exp(-np.clip(raw_out[:, c_idx + 2], -30.0, 30.0)))
    mix_probs = _softmax_rows(raw_out[:, c_idx + 3 : c_idx + 7])

    def _sbce(pred: np.ndarray, tgt: np.ndarray) -> np.ndarray:
        return -(tgt * np.log(np.clip(pred, 1e-7, 1.0)) + (1.0 - tgt) * np.log(np.clip(1.0 - pred, 1e-7, 1.0)))

    mix_ce = -np.sum(ds.unit_mix * np.log(np.clip(mix_probs, 1e-7, 1.0)), axis=1)
    cont_loss = 0.25 * (
        np.mean(norm_w * _sbce(dr_pred, ds.drone_ratios))
        + np.mean(norm_w * _sbce(tb_pred, ds.target_bases))
        + np.mean(norm_w * _sbce(tg_pred, ds.target_gas))
    ) + 0.40 * np.mean(norm_w * mix_ce)
    val_actor_loss = float(-np.mean(norm_w * (log_p + log_t)) + cont_loss)
    return val_v_loss, val_actor_loss


def train_iql(
    dataset: OfflineMacroDataset,
    epochs: int = 60,
    batch_size: int = 64,
    hidden: int = 64,
    gamma: float = 0.97,
    expectile: float = 0.7,
    beta: float = 3.0,
    max_weight: float = 20.0,
    lr: float = 3e-3,
    val_frac: float = 0.2,
    patience: int = 15,
    seed: int = 42,
    init_weights: Path | None = None,
    anchor_lambda: float = 0.0,
    time_jitter_std: float = 0.0,
    tech_flag_dropout: float = 0.0,
) -> tuple[TrainableMLP, TrainableMLP, IQLMetrics]:
    """Train Twin-Q IQL with 3-head factorized actor (Posture + TechTarget + drone_ratio)."""
    if len(dataset.actions) == 0:
        raise ValueError("Cannot train IQL on an empty dataset.")

    train_ds, val_ds = split_macro_by_game(dataset, val_frac=val_frac, seed=seed)
    n = len(train_ds.actions)

    rng = np.random.default_rng(seed)
    v_net = TrainableMLP(STATE_DIM, hidden, 1, rng, lr=lr)
    q1 = TrainableMLP(STATE_DIM, hidden, NUM_JOINT_ACTIONS, rng, lr=lr)
    q2 = TrainableMLP(STATE_DIM, hidden, NUM_JOINT_ACTIONS, rng, lr=lr)
    q1_target = TrainableMLP(STATE_DIM, hidden, NUM_JOINT_ACTIONS, rng, lr=lr)
    q2_target = TrainableMLP(STATE_DIM, hidden, NUM_JOINT_ACTIONS, rng, lr=lr)
    q1_target.copy_from(q1, polyak=1.0)
    q2_target.copy_from(q2, polyak=1.0)
    # Factorized 9-output actor: Posture[3] + TechTarget[5] + drone_ratio[1]
    actor = TrainableMLP(STATE_DIM, hidden, FACTORIZED_ACTOR_DIM, rng, lr=lr)

    if init_weights is not None and Path(init_weights).is_file():
        data = np.load(init_weights, allow_pickle=False)
        for k in actor.params:
            if f"actor_{k}" in data.files and data[f"actor_{k}"].shape == actor.params[k].shape:
                actor.params[k] = data[f"actor_{k}"].astype(np.float32).copy()
        for k in v_net.params:
            if f"value_{k}" in data.files and data[f"value_{k}"].shape == v_net.params[k].shape:
                v_net.params[k] = data[f"value_{k}"].astype(np.float32).copy()
        if anchor_lambda > 0.0:
            actor.set_anchor(actor.clone_params(), anchor_lambda)
            v_net.set_anchor(v_net.clone_params(), anchor_lambda)

    warmup_epochs = min(15, max(1, epochs // 3))
    best_score = float("inf")
    best_actor = actor.clone_params()
    best_v = v_net.clone_params()
    best_val_v = best_val_pi = 0.0
    best_epoch = 0
    stale_epochs = 0

    last_v = last_q = last_pi = 0.0
    for ep in range(1, epochs + 1):
        perm = rng.permutation(n)
        for start in range(0, n, batch_size):
            idx = perm[start : start + batch_size]
            bs = len(idx)
            s = train_ds.states[idx]
            a = train_ds.actions[idx]
            p_target = train_ds.postures[idx]
            t_target = train_ds.techs[idx]
            dr_target = train_ds.drone_ratios[idx]
            tb_target = train_ds.target_bases[idx]
            tg_target = train_ds.target_gas[idx]
            mix_target = train_ds.unit_mix[idx]
            r = train_ds.rewards[idx]
            s_next = train_ds.next_states[idx]
            d = train_ds.dones[idx]
            rows = np.arange(bs)

            # 1. Twin-Q target minimum & Expectile Value update
            q1t_all, _ = q1_target.forward(s)
            q2t_all, _ = q2_target.forward(s)
            qt_sa = np.minimum(q1t_all[rows, a], q2t_all[rows, a])
            v_pred, v_cache = v_net.forward(s)
            v_pred_1d = v_pred[:, 0]
            diff = qt_sa - v_pred_1d
            weight = np.where(diff > 0.0, expectile, 1.0 - expectile)
            last_v = float(np.mean(weight * (diff**2)))
            d_v = (-2.0 * weight * diff / bs)[:, None]
            v_net.backward_and_step(d_v, v_cache)

            # 2. Bellman Twin-Q updates over joint (posture, tech) index
            v_next, _ = v_net.forward(s_next)
            target_q = r + gamma * (1.0 - d) * v_next[:, 0]

            q1_pred, q1_cache = q1.forward(s)
            q1_err = q1_pred[rows, a] - target_q
            d_q1 = np.zeros_like(q1_pred)
            d_q1[rows, a] = 2.0 * q1_err / bs
            q1.backward_and_step(d_q1, q1_cache)
            q1_target.copy_from(q1, polyak=0.05)

            q2_pred, q2_cache = q2.forward(s)
            q2_err = q2_pred[rows, a] - target_q
            d_q2 = np.zeros_like(q2_pred)
            d_q2[rows, a] = 2.0 * q2_err / bs
            q2.backward_and_step(d_q2, q2_cache)
            q2_target.copy_from(q2, polyak=0.05)
            last_q = float(0.5 * (np.mean(q1_err**2) + np.mean(q2_err**2)))

            # 3. Advantage-Weighted Factorized Actor update (Posture + TechTarget + dr + tb + tg + unit_mix)
            adv = qt_sa - v_pred_1d
            sw = train_ds.sample_weights[idx]
            exp_w = np.minimum(np.exp(np.clip(beta * adv, -10.0, 10.0)), max_weight) * sw
            if time_jitter_std > 0.0 or tech_flag_dropout > 0.0:
                s_actor = s.copy()
                if time_jitter_std > 0.0:
                    s_actor[:, 0] = np.clip(
                        s_actor[:, 0] + rng.normal(0.0, time_jitter_std, size=bs).astype(np.float32),
                        0.0,
                        1.0,
                    )
                if tech_flag_dropout > 0.0:
                    # Drop own unit-tech flags [has_roach_warren..has_lurker_den] (16..20)
                    # while keeping has_pool/has_lair/has_hive & enemy_air_ratio visible.
                    drop_rows = rng.random(bs) < tech_flag_dropout
                    s_actor[drop_rows, 16:21] = 0.0
            else:
                s_actor = s
            raw_out, pi_cache = actor.forward(s_actor)

            c_idx = NUM_POSTURES + NUM_TECH_TARGETS
            p_probs = _softmax_rows(raw_out[:, :NUM_POSTURES])
            t_probs = _softmax_rows(raw_out[:, NUM_POSTURES:c_idx])
            log_p = np.log(np.clip(p_probs[rows, p_target], 1e-8, 1.0))
            log_t = np.log(np.clip(t_probs[rows, t_target], 1e-8, 1.0))

            dr_pred = 1.0 / (1.0 + np.exp(-np.clip(raw_out[:, c_idx], -30.0, 30.0)))
            tb_pred = 1.0 / (1.0 + np.exp(-np.clip(raw_out[:, c_idx + 1], -30.0, 30.0)))
            tg_pred = 1.0 / (1.0 + np.exp(-np.clip(raw_out[:, c_idx + 2], -30.0, 30.0)))
            mix_probs = _softmax_rows(raw_out[:, c_idx + 3 : c_idx + 7])

            def _sbce_b(pred: np.ndarray, tgt: np.ndarray) -> np.ndarray:
                return -(tgt * np.log(np.clip(pred, 1e-7, 1.0)) + (1.0 - tgt) * np.log(np.clip(1.0 - pred, 1e-7, 1.0)))

            mix_ce = -np.sum(mix_target * np.log(np.clip(mix_probs, 1e-7, 1.0)), axis=1)
            last_pi = float(
                -np.mean(exp_w * (log_p + log_t))
                + 0.25 * np.mean(exp_w * (_sbce_b(dr_pred, dr_target) + _sbce_b(tb_pred, tb_target) + _sbce_b(tg_pred, tg_target)))
                + 0.40 * np.mean(exp_w * mix_ce)
            )

            d_out = np.zeros_like(raw_out)
            d_p = p_probs.copy()
            d_p[rows, p_target] -= 1.0
            d_t = t_probs.copy()
            d_t[rows, t_target] -= 1.0
            scale = (exp_w / bs)[:, None]
            d_out[:, :NUM_POSTURES] = d_p * scale
            d_out[:, NUM_POSTURES:c_idx] = d_t * scale
            d_out[:, c_idx] = 0.25 * (dr_pred - dr_target) * (exp_w / bs)
            d_out[:, c_idx + 1] = 0.25 * (tb_pred - tb_target) * (exp_w / bs)
            d_out[:, c_idx + 2] = 0.25 * (tg_pred - tg_target) * (exp_w / bs)
            d_out[:, c_idx + 3 : c_idx + 7] = 0.40 * (mix_probs - mix_target) * scale
            actor.backward_and_step(d_out, pi_cache)

        val_v, val_pi = _eval_split(val_ds, v_net, q1_target, q2_target, actor, expectile, beta, max_weight)
        score = val_pi + val_v
        if ep < warmup_epochs:
            best_score = score
            best_actor = actor.clone_params()
            best_v = v_net.clone_params()
            best_val_v, best_val_pi = val_v, val_pi
            best_epoch = ep
        elif score < best_score - 1e-4:
            best_score = score
            best_actor = actor.clone_params()
            best_v = v_net.clone_params()
            best_val_v, best_val_pi = val_v, val_pi
            best_epoch = ep
            stale_epochs = 0
        else:
            stale_epochs += 1
            if stale_epochs >= patience:
                break

    actor.load_params(best_actor)
    v_net.load_params(best_v)
    return actor, v_net, IQLMetrics(
        v_loss=last_v,
        q_loss=last_q,
        actor_loss=last_pi,
        val_v_loss=best_val_v,
        val_actor_loss=best_val_pi,
        best_epoch=best_epoch,
        num_samples=n,
        val_samples=len(val_ds.actions),
    )


def save_macro_policy(
    out_path: Path,
    actor: TrainableMLP,
    v_net: TrainableMLP,
    version: str = "iql_v1",
) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {f"actor_{k}": v for k, v in actor.params.items()}
    payload.update({f"value_{k}": v for k, v in v_net.params.items()})
    payload["version"] = np.array(version)
    np.savez(out_path, **payload)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, default=Path("overmind/data/trajectories"))
    parser.add_argument("--out", type=Path, default=Path("overmind/models/macro_policy.npz"))
    parser.add_argument("--epochs", type=int, default=60)
    parser.add_argument("--batch-size", type=int, default=256)
    parser.add_argument("--hidden", type=int, default=64)
    parser.add_argument("--lr", type=float, default=3e-3)
    parser.add_argument("--beta", type=float, default=1.5)
    parser.add_argument("--horizon-steps", type=int, default=9, help="N-step v5 reward horizon (9 = 90s Delta_V90)")
    parser.add_argument("--init-weights", type=Path, default=None)
    parser.add_argument("--anchor-lambda", type=float, default=0.0)
    parser.add_argument("--version", type=str, default="iql_v4")
    args = parser.parse_args()

    ds = load_macro_dataset(args.data, horizon_steps=args.horizon_steps)
    if ds.num_games == 0:
        raise SystemExit(f"No trajectory games found in {args.data}")

    gamma_eff = 0.97 ** max(1, args.horizon_steps)
    actor, v_net, m = train_iql(
        ds,
        epochs=args.epochs,
        batch_size=args.batch_size,
        hidden=args.hidden,
        gamma=gamma_eff,
        beta=args.beta,
        lr=args.lr,
        init_weights=args.init_weights,
        anchor_lambda=args.anchor_lambda,
    )
    save_macro_policy(args.out, actor, v_net, version=args.version)
    print(
        f"Trained Twin-Q IQL (horizon={args.horizon_steps}x10s, gamma={gamma_eff:.3f}) on {ds.num_games} games "
        f"(train={m.num_samples}, val={m.val_samples}, best_ep={m.best_epoch}): "
        f"train_v={m.v_loss:.4f} train_q={m.q_loss:.4f} val_v={m.val_v_loss:.4f} val_actor={m.val_actor_loss:.4f}"
    )
    print(f"Saved weights to {args.out}")


if __name__ == "__main__":
    main()
