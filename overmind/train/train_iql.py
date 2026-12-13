"""Pure-NumPy Implicit Q-Learning (IQL) offline trainer for OvermindBot.

Implements Kostrikov et al. (2022) IQL without requiring PyTorch or GPU:
  1. Expectile Value loss:   L_V = E[ |tau - 1(u < 0)| * u^2 ],  u = Q_target(s,a) - V(s)
  2. Bellman Q loss:         L_Q = E[ (r + gamma*(1-d)*V(s') - Q(s,a))^2 ]
  3. Advantage-Weighted BC:  L_pi = -E[ clip(exp(beta * (Q_target(s,a) - V(s))), max_w) * log pi(a|s) ]

Exports compact pure-NumPy `.npz` weights directly loadable by `MacroPolicy`.

Usage:
    python -m overmind.train.train_iql --data overmind/data/trajectories --out overmind/models/macro_policy.npz
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from overmind.bot.rl_schema import NUM_MACRO_ACTIONS, STATE_DIM
from overmind.train.dataset import OfflineMacroDataset, load_macro_dataset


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


@dataclass
class IQLMetrics:
    v_loss: float
    q_loss: float
    actor_loss: float
    num_samples: int


def train_iql(
    dataset: OfflineMacroDataset,
    epochs: int = 40,
    batch_size: int = 128,
    hidden: int = 64,
    gamma: float = 0.97,
    expectile: float = 0.7,
    beta: float = 3.0,
    max_weight: float = 20.0,
    lr: float = 3e-3,
    seed: int = 42,
) -> tuple[TrainableMLP, TrainableMLP, IQLMetrics]:
    """Train IQL Value, Q, and Actor MLPs on an OfflineMacroDataset."""
    n = len(dataset.actions)
    if n == 0:
        raise ValueError("Cannot train IQL on an empty dataset.")

    rng = np.random.default_rng(seed)
    v_net = TrainableMLP(STATE_DIM, hidden, 1, rng, lr=lr)
    q_net = TrainableMLP(STATE_DIM, hidden, NUM_MACRO_ACTIONS, rng, lr=lr)
    q_target = TrainableMLP(STATE_DIM, hidden, NUM_MACRO_ACTIONS, rng, lr=lr)
    q_target.copy_from(q_net, polyak=1.0)
    actor = TrainableMLP(STATE_DIM, hidden, NUM_MACRO_ACTIONS, rng, lr=lr)

    last_v = last_q = last_pi = 0.0
    for _ in range(epochs):
        perm = rng.permutation(n)
        for start in range(0, n, batch_size):
            idx = perm[start : start + batch_size]
            bs = len(idx)
            s = dataset.states[idx]
            a = dataset.actions[idx]
            r = dataset.rewards[idx]
            s_next = dataset.next_states[idx]
            d = dataset.dones[idx]
            rows = np.arange(bs)

            # 1. Expectile Value update
            qt_all, _ = q_target.forward(s)
            qt_sa = qt_all[rows, a]
            v_pred, v_cache = v_net.forward(s)
            v_pred_1d = v_pred[:, 0]
            diff = qt_sa - v_pred_1d
            weight = np.where(diff > 0.0, expectile, 1.0 - expectile)
            last_v = float(np.mean(weight * (diff**2)))
            d_v = (-2.0 * weight * diff / bs)[:, None]
            v_net.backward_and_step(d_v, v_cache)

            # 2. Bellman Q update
            v_next, _ = v_net.forward(s_next)
            target_q = r + gamma * (1.0 - d) * v_next[:, 0]
            q_pred, q_cache = q_net.forward(s)
            q_sa = q_pred[rows, a]
            q_err = q_sa - target_q
            last_q = float(np.mean(q_err**2))
            d_q = np.zeros_like(q_pred)
            d_q[rows, a] = 2.0 * q_err / bs
            q_net.backward_and_step(d_q, q_cache)
            q_target.copy_from(q_net, polyak=0.05)

            # 3. Advantage-Weighted Actor update
            adv = qt_sa - v_pred_1d
            exp_w = np.minimum(np.exp(np.clip(beta * adv, -10.0, 10.0)), max_weight)
            logits, pi_cache = actor.forward(s)
            shifted = logits - np.max(logits, axis=1, keepdims=True)
            exps = np.exp(np.clip(shifted, -50.0, 0.0))
            probs = exps / np.sum(exps, axis=1, keepdims=True)
            log_p_a = np.log(np.clip(probs[rows, a], 1e-8, 1.0))
            last_pi = float(-np.mean(exp_w * log_p_a))

            d_logits = probs.copy()
            d_logits[rows, a] -= 1.0
            d_logits *= (exp_w / bs)[:, None]
            actor.backward_and_step(d_logits, pi_cache)

    return actor, v_net, IQLMetrics(last_v, last_q, last_pi, n)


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
    parser.add_argument("--epochs", type=int, default=40)
    parser.add_argument("--hidden", type=int, default=64)
    parser.add_argument("--version", type=str, default="iql_v1")
    args = parser.parse_args()

    ds = load_macro_dataset(args.data)
    if ds.num_games == 0:
        raise SystemExit(f"No trajectory games found in {args.data}")

    actor, v_net, metrics = train_iql(ds, epochs=args.epochs, hidden=args.hidden)
    save_macro_policy(args.out, actor, v_net, version=args.version)
    print(
        f"Trained IQL on {ds.num_games} games ({metrics.num_samples} steps): "
        f"v_loss={metrics.v_loss:.4f} q_loss={metrics.q_loss:.4f} actor_loss={metrics.actor_loss:.4f}"
    )
    print(f"Saved weights to {args.out}")


if __name__ == "__main__":
    main()
