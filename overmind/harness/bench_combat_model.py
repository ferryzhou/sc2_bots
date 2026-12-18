"""Independent fast (<5s) offline benchmark for OvermindBot's CombatEvaluator.

Evaluates a candidate `combat_eval.npz` against the champion model on:
  - Held-out game-level Brier score, soft-BCE, and accuracy
  - 10-bin Expected Calibration Error (ECE) and mean prediction bias (pred - true)
  - Combat O3 behavioral probes (Tank dive, winning surround, worker pull, no bad pull)

Usage:
    python3 -m overmind.harness.bench_combat_model --candidate overmind/models/combat_eval.npz
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import numpy as np

from overmind.bot.policy import NumpyMLP
from overmind.harness.offline_eval import eval_o3_probes
from overmind.train.dataset import load_combat_dataset, split_combat_by_game

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
LIVE_TRAJ_DIR = REPO_ROOT / "overmind" / "data" / "trajectories"
DEFAULT_COMBAT_MODEL = REPO_ROOT / "overmind" / "models" / "combat_eval.npz"
DEFAULT_MACRO_MODEL = REPO_ROOT / "overmind" / "models" / "macro_policy.npz"


@dataclass
class CombatBenchResult:
    model_path: str
    val_samples: int
    brier: float
    bce: float
    accuracy: float
    ece: float
    bias: float
    o3_combat_passed: int
    o3_combat_total: int


def compute_ece(probs: np.ndarray, labels: np.ndarray, n_bins: int = 10) -> float:
    """Compute 10-bin Expected Calibration Error (ECE) on continuous/binary labels."""
    if len(probs) == 0:
        return 0.0
    bins = np.linspace(0.0, 1.0, n_bins + 1)
    ece = 0.0
    n = float(len(probs))
    for i in range(n_bins):
        lo, hi = bins[i], bins[i + 1]
        if i == n_bins - 1:
            mask = (probs >= lo) & (probs <= hi)
        else:
            mask = (probs >= lo) & (probs < hi)
        cnt = int(np.sum(mask))
        if cnt == 0:
            continue
        ece += (cnt / n) * abs(float(np.mean(probs[mask])) - float(np.mean(labels[mask])))
    return float(ece)


def evaluate_combat_model(
    model_path: Path = DEFAULT_COMBAT_MODEL,
    traj_dir: Path = LIVE_TRAJ_DIR,
    val_frac: float = 0.2,
    seed: int = 42,
) -> CombatBenchResult:
    ds = load_combat_dataset(traj_dir)
    _, val_ds = split_combat_by_game(ds, val_frac=val_frac, seed=seed)

    if len(val_ds.labels) > 0 and model_path.is_file():
        data = np.load(model_path, allow_pickle=False)
        net = NumpyMLP.from_npz(data, prefix="combat_")
        logits = net.forward(val_ds.features)
        x_clip = np.clip(logits[:, 0], -30.0, 30.0)
        probs = 1.0 / (1.0 + np.exp(-x_clip))
        labels = val_ds.labels
        eps = 1e-7
        brier = float(np.mean((probs - labels) ** 2))
        bce = float(
            -np.mean(
                labels * np.log(np.clip(probs, eps, 1.0))
                + (1.0 - labels) * np.log(np.clip(1.0 - probs, eps, 1.0))
            )
        )
        acc = float(np.mean((probs >= 0.5) == (labels >= 0.5)))
        ece = compute_ece(probs, labels, n_bins=10)
        bias = float(np.mean(probs - labels))
    else:
        brier = bce = ece = 1.0
        acc = bias = 0.0

    # Combat O3 probes
    o3 = eval_o3_probes(
        macro_path=DEFAULT_MACRO_MODEL if DEFAULT_MACRO_MODEL.is_file() else Path(""),
        combat_path=model_path,
        require_all_macro=False,
    )
    combat_probes = [p for p in o3.probes if p.category == "combat"]
    passed = sum(1 for p in combat_probes if p.passed)

    return CombatBenchResult(
        model_path=str(model_path),
        val_samples=int(len(val_ds.labels)),
        brier=round(brier, 4),
        bce=round(bce, 4),
        accuracy=round(acc, 4),
        ece=round(ece, 4),
        bias=round(bias, 4),
        o3_combat_passed=passed,
        o3_combat_total=len(combat_probes),
    )


def main() -> int:
    ap = argparse.ArgumentParser(description="Fast offline benchmark for OvermindBot CombatEvaluator.")
    ap.add_argument("--candidate", type=Path, default=DEFAULT_COMBAT_MODEL)
    ap.add_argument("--baseline", type=Path, default=None)
    ap.add_argument("--traj-dir", type=Path, default=LIVE_TRAJ_DIR)
    ap.add_argument("--json", type=Path, default=None)
    args = ap.parse_args()

    cand = evaluate_combat_model(args.candidate, traj_dir=args.traj_dir)
    print(f"\n=== OVERMIND COMBAT WIN-PREDICTION BENCHMARK ({args.candidate.name}) ===")
    print(
        f"  val_n={cand.val_samples} | Brier={cand.brier:.4f} | BCE={cand.bce:.4f} | "
        f"Acc={cand.accuracy:.1%} | ECE={cand.ece:.4f} | Bias={cand.bias:+.4f} | "
        f"Combat O3={cand.o3_combat_passed}/{cand.o3_combat_total}"
    )

    if args.baseline and args.baseline.is_file():
        base = evaluate_combat_model(args.baseline, traj_dir=args.traj_dir)
        print(
            f"  vs baseline ({args.baseline.name}): "
            f"dBrier={cand.brier - base.brier:+.4f} | dECE={cand.ece - base.ece:+.4f} | "
            f"dAcc={cand.accuracy - base.accuracy:+.1%}"
        )

    if args.json:
        args.json.write_text(json.dumps(asdict(cand), indent=2), encoding="utf-8")

    ok = cand.brier <= 0.12 and cand.o3_combat_passed == cand.o3_combat_total
    print(f"  GATE: {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
