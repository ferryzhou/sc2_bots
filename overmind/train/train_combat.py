"""Pure-NumPy offline trainer for OvermindBot's CombatEvaluator.

Trains a 2-layer MLP with binary cross-entropy loss on labeled skirmish
outcomes from `overmind/data/trajectories/*.jsonl` and exports compact
`.npz` weights for `< 0.2 ms` CPU inference.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from overmind.bot.rl_schema import COMBAT_DIM
from overmind.train.dataset import OfflineCombatDataset, load_combat_dataset
from overmind.train.train_iql import TrainableMLP


@dataclass
class CombatTrainMetrics:
    bce_loss: float
    accuracy: float
    num_samples: int


def _sigmoid_arr(x: np.ndarray) -> np.ndarray:
    x_clip = np.clip(x, -30.0, 30.0)
    return 1.0 / (1.0 + np.exp(-x_clip))


def train_combat_evaluator(
    dataset: OfflineCombatDataset,
    epochs: int = 50,
    batch_size: int = 64,
    hidden: int = 32,
    lr: float = 5e-3,
    seed: int = 42,
) -> tuple[TrainableMLP, CombatTrainMetrics]:
    n = len(dataset.labels)
    if n == 0:
        raise ValueError("Cannot train CombatEvaluator on an empty dataset.")

    rng = np.random.default_rng(seed)
    net = TrainableMLP(COMBAT_DIM, hidden, 1, rng, lr=lr, weight_decay=1e-3)

    for _ in range(epochs):
        perm = rng.permutation(n)
        for start in range(0, n, batch_size):
            idx = perm[start : start + batch_size]
            x = dataset.features[idx]
            y = dataset.labels[idx][:, None]
            logits, cache = net.forward(x)
            probs = _sigmoid_arr(logits)
            d_logits = (probs - y) / len(idx)
            net.backward_and_step(d_logits, cache)

    logits_all, _ = net.forward(dataset.features)
    probs_all = _sigmoid_arr(logits_all)[:, 0]
    eps = 1e-7
    bce = float(
        -np.mean(
            dataset.labels * np.log(np.clip(probs_all, eps, 1.0))
            + (1.0 - dataset.labels) * np.log(np.clip(1.0 - probs_all, eps, 1.0))
        )
    )
    acc = float(np.mean((probs_all >= 0.5) == (dataset.labels >= 0.5)))
    return net, CombatTrainMetrics(bce_loss=bce, accuracy=acc, num_samples=n)


def save_combat_evaluator(
    out_path: Path,
    net: TrainableMLP,
    version: str = "combat_v1",
) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {f"combat_{k}": v for k, v in net.params.items()}
    payload["version"] = np.array(version)
    np.savez(out_path, **payload)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, default=Path("overmind/data/trajectories"))
    parser.add_argument("--out", type=Path, default=Path("overmind/models/combat_eval.npz"))
    parser.add_argument("--epochs", type=int, default=50)
    parser.add_argument("--hidden", type=int, default=32)
    parser.add_argument("--version", type=str, default="combat_v1")
    args = parser.parse_args()

    ds = load_combat_dataset(args.data)
    if ds.num_games == 0:
        raise SystemExit(f"No skirmish data found in {args.data}")

    net, metrics = train_combat_evaluator(ds, epochs=args.epochs, hidden=args.hidden)
    save_combat_evaluator(args.out, net, version=args.version)
    print(
        f"Trained CombatEvaluator on {ds.num_games} games ({metrics.num_samples} skirmishes): "
        f"bce={metrics.bce_loss:.4f} acc={metrics.accuracy:.1%}"
    )
    print(f"Saved weights to {args.out}")


if __name__ == "__main__":
    main()
