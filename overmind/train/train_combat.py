"""Pure-NumPy offline trainer for OvermindBot's CombatEvaluator.

Trains a 2-layer MLP with soft binary cross-entropy loss on continuous
trade-efficiency skirmish labels `y in [0, 1]`, using game-level validation
early stopping and Brier calibration scoring.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from overmind.bot.rl_schema import COMBAT_DIM, COMBAT_OUT_DIM
from overmind.train.dataset import (
    OfflineCombatDataset,
    load_combat_dataset,
    split_combat_by_game,
)
from overmind.train.train_iql import TrainableMLP, _softmax_rows


@dataclass
class CombatTrainMetrics:
    bce_loss: float
    accuracy: float
    val_bce: float
    val_brier: float
    val_accuracy: float
    best_epoch: int
    num_samples: int
    val_samples: int


def _sigmoid_arr(x: np.ndarray) -> np.ndarray:
    x_clip = np.clip(x, -30.0, 30.0)
    return 1.0 / (1.0 + np.exp(-x_clip))


def _eval_combat(net: TrainableMLP, ds: OfflineCombatDataset) -> tuple[float, float, float]:
    logits, _ = net.forward(ds.features)
    probs = _sigmoid_arr(logits[:, 0])
    eps = 1e-7
    bce = float(
        -np.mean(
            ds.labels * np.log(np.clip(probs, eps, 1.0))
            + (1.0 - ds.labels) * np.log(np.clip(1.0 - probs, eps, 1.0))
        )
    )
    brier = float(np.mean((probs - ds.labels) ** 2))
    acc = float(np.mean((probs >= 0.5) == (ds.labels >= 0.5)))
    return bce, brier, acc


def train_combat_evaluator(
    dataset: OfflineCombatDataset,
    epochs: int = 60,
    batch_size: int = 64,
    hidden: int = 32,
    lr: float = 5e-3,
    val_frac: float = 0.2,
    patience: int = 12,
    seed: int = 42,
) -> tuple[TrainableMLP, CombatTrainMetrics]:
    if len(dataset.labels) == 0:
        raise ValueError("Cannot train CombatEvaluator on an empty dataset.")

    train_ds, val_ds = split_combat_by_game(dataset, val_frac=val_frac, seed=seed)
    n = len(train_ds.labels)

    rng = np.random.default_rng(seed)
    # 5 outputs: [0] win_prob logit + [1:5] CombatTactic logits
    net = TrainableMLP(COMBAT_DIM, hidden, COMBAT_OUT_DIM, rng, lr=lr, weight_decay=1e-3)

    # Inverse-sqrt class balancing so rare tactics (e.g., PULL_WORKERS) are learned cleanly
    num_tactics = COMBAT_OUT_DIM - 1
    t_counts = np.bincount(train_ds.tactics, minlength=num_tactics).astype(np.float32)
    class_w = np.clip(np.sqrt(t_counts.mean() / np.maximum(t_counts, 1.0)), 0.5, 2.5)

    warmup_epochs = min(40, max(1, epochs // 2))
    best_val_bce = float("inf")
    best_params = net.clone_params()
    best_epoch = 0
    stale = 0

    for ep in range(1, epochs + 1):
        perm = rng.permutation(n)
        for start in range(0, n, batch_size):
            idx = perm[start : start + batch_size]
            bs = len(idx)
            rows = np.arange(bs)
            x = train_ds.features[idx]
            y = train_ds.labels[idx]
            t_target = train_ds.tactics[idx]
            raw, cache = net.forward(x)

            # Head 1: calibrated P(win_fight) soft-BCE
            probs = _sigmoid_arr(raw[:, 0])
            d_out = np.zeros_like(raw)
            d_out[:, 0] = (probs - y) / bs

            # Head 2: class-balanced, trade-efficiency-weighted CombatTactic cross-entropy
            t_probs = _softmax_rows(raw[:, 1:COMBAT_OUT_DIM])
            d_t = t_probs.copy()
            d_t[rows, t_target] -= 1.0
            t_weight = class_w[t_target] * (0.5 + 0.5 * y) / bs
            d_out[:, 1:COMBAT_OUT_DIM] = 0.5 * d_t * t_weight[:, None]

            net.backward_and_step(d_out, cache)

        val_bce, _, _ = _eval_combat(net, val_ds)
        if ep <= warmup_epochs:
            best_val_bce = val_bce
            best_params = net.clone_params()
            best_epoch = ep
            stale = 0
        elif val_bce < best_val_bce - 1e-4:
            best_val_bce = val_bce
            best_params = net.clone_params()
            best_epoch = ep
            stale = 0
        else:
            stale += 1
            if stale >= patience:
                break

    net.load_params(best_params)
    tr_bce, _, tr_acc = _eval_combat(net, train_ds)
    val_bce, val_brier, val_acc = _eval_combat(net, val_ds)
    return net, CombatTrainMetrics(
        bce_loss=tr_bce,
        accuracy=tr_acc,
        val_bce=val_bce,
        val_brier=val_brier,
        val_accuracy=val_acc,
        best_epoch=best_epoch,
        num_samples=n,
        val_samples=len(val_ds.labels),
    )


def eval_saved_combat_brier(model_path: Path, dataset: OfflineCombatDataset, val_frac: float = 0.2, seed: int = 42) -> float:
    """Evaluate a saved combat_eval.npz model's Brier score on the same game-level val split."""
    from overmind.bot.policy import NumpyMLP

    _, val_ds = split_combat_by_game(dataset, val_frac=val_frac, seed=seed)
    if len(val_ds.labels) == 0:
        return float("inf")
    data = np.load(model_path, allow_pickle=False)
    net = NumpyMLP.from_npz(data, prefix="combat_")
    logits = net.forward(val_ds.features)
    probs = _sigmoid_arr(logits)[:, 0]
    return float(np.mean((probs - val_ds.labels) ** 2))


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
    parser.add_argument("--epochs", type=int, default=60)
    parser.add_argument("--hidden", type=int, default=32)
    parser.add_argument("--version", type=str, default="combat_v4")
    args = parser.parse_args()

    ds = load_combat_dataset(args.data)
    if ds.num_games == 0:
        raise SystemExit(f"No skirmish data found in {args.data}")

    net, m = train_combat_evaluator(ds, epochs=args.epochs, hidden=args.hidden)
    save_combat_evaluator(args.out, net, version=args.version)
    print(
        f"Trained CombatEvaluator on {ds.num_games} games (train={m.num_samples}, val={m.val_samples}, "
        f"best_ep={m.best_epoch}): train_bce={m.bce_loss:.4f} val_bce={m.val_bce:.4f} "
        f"val_brier={m.val_brier:.4f} val_acc={m.val_accuracy:.1%}"
    )
    print(f"Saved weights to {args.out}")


if __name__ == "__main__":
    main()
