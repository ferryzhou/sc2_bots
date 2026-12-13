"""Lightweight, exact-antisymmetric SC2 win-probability scorer (JSON weights).

Trained on online-only replays (AI Arena + Spawning Tool Pro) using
`analysis/replay_features.py` v3 features. Uses pure-math logistic scoring from
`analysis/win_prob_weights.json` (no pickle files, instant inference) and
computes minute-by-minute win-probability curves + turning-point detection for
both wins and losses.

Train / refresh weights:
    python analysis/win_prob_model.py --train \\
        --pool aa:/path/to/aa --pool human:/path/to/human
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

_ANALYSIS_DIR = str(Path(__file__).resolve().parent)
if _ANALYSIS_DIR not in sys.path:
    sys.path.insert(0, _ANALYSIS_DIR)

from replay_features import FEATURE_KEYS, FLAG_KEYS, extract_pair_at, load_replay_events

WEIGHTS_PATH = Path(__file__).resolve().parent / "win_prob_weights.json"
_CACHED_WEIGHTS: dict[str, Any] | None = None


def load_weights(path: Path = WEIGHTS_PATH) -> dict[str, Any] | None:
    global _CACHED_WEIGHTS
    if _CACHED_WEIGHTS is not None and path == WEIGHTS_PATH:
        return _CACHED_WEIGHTS
    if not path.is_file():
        return None
    data = json.loads(path.read_text())
    if path == WEIGHTS_PATH:
        _CACHED_WEIGHTS = data
    return data


def predict_win_prob(pair_diff: dict[str, float], our_pid: int = 1, weights: dict[str, Any] | None = None) -> float:
    """Return P(our_pid wins) in [0, 1] from an antisymmetric P1-P2 diff dict."""
    w = weights or load_weights()
    if w is None:
        return 0.5
    sign = 1.0 if our_pid == 1 else -1.0
    z = 0.0
    for key, scale, coef in zip(w["features"], w["scales"], w["coefs"]):
        val = float(pair_diff.get(key, 0.0)) * sign
        if scale > 1e-12:
            z += (val / scale) * coef
    z = max(-20.0, min(20.0, z))
    return 1.0 / (1.0 + math.exp(-z))


def analyze_replay_trajectory(
    path: str | Path, our_pid: int = 1, step: int = 60
) -> dict[str, Any] | None:
    """Compute minute-by-minute win probability, turning points, and v3 flags (works on wins & losses)."""
    parsed = load_replay_events(path)
    if parsed is None:
        return None
    length = parsed["length"]
    w = load_weights()

    timeline: list[dict[str, Any]] = []
    prev_p = 0.5
    worst_drop = (0.0, 0, 0.5, 0.5)  # (delta, t, p_before, p_after)
    best_gain = (0.0, 0, 0.5, 0.5)

    for t in range(120, length + 1, step):
        pair = extract_pair_at(parsed, t)
        p = predict_win_prob(pair["diff"], our_pid=our_pid, weights=w)
        flags = pair["f1"] if our_pid == 1 else pair["f2"]
        active_flags = [k for k in FLAG_KEYS if flags.get(k)]
        dp = p - prev_p
        if dp < worst_drop[0]:
            worst_drop = (dp, t, prev_p, p)
        if dp > best_gain[0]:
            best_gain = (dp, t, prev_p, p)
        timeline.append({
            "t": t,
            "win_prob": p,
            "delta_p": dp,
            "flags": active_flags,
        })
        prev_p = p

    pre75 = max(120, min(int(length * 0.75), length - 60))
    p75_pair = extract_pair_at(parsed, pre75)
    p75_prob = predict_win_prob(p75_pair["diff"], our_pid=our_pid, weights=w)
    p75_flags = [k for k in FLAG_KEYS if (p75_pair["f1"] if our_pid == 1 else p75_pair["f2"]).get(k)]
    own_snap = p75_pair["p1"] if our_pid == 1 else p75_pair["p2"]

    return {
        "filename": parsed["filename"],
        "length": length,
        "our_pid": our_pid,
        "pre75_t": pre75,
        "pre75_win_prob": p75_prob,
        "pre75_flags": p75_flags,
        "pre75_snap": own_snap,
        "timeline": timeline,
        "worst_drop": {
            "t": worst_drop[1],
            "delta": worst_drop[0],
            "from_p": worst_drop[2],
            "to_p": worst_drop[3],
        },
        "best_gain": {
            "t": best_gain[1],
            "delta": best_gain[0],
            "from_p": best_gain[2],
            "to_p": best_gain[3],
        },
    }


def _train_worker(args: tuple[str, dict[str, dict]]) -> list[tuple[list[float], int]] | None:
    path_str, aa_meta = args
    parsed = load_replay_events(path_str)
    if parsed is None:
        return None
    winner_pid = parsed["winner_pid"]
    fname = parsed["filename"]
    if winner_pid is None and fname.startswith("aa_"):
        parts = fname.split("_")
        if len(parts) >= 2 and parts[1] in aa_meta:
            mt = aa_meta[parts[1]].get("type")
            winner_pid = 1 if mt == "Player1Win" else (2 if mt == "Player2Win" else None)
    if winner_pid not in (1, 2):
        return None

    length = parsed["length"]
    y = 1 if winner_pid == 1 else 0
    # Sample multiple pre-collapse horizons so one model calibrates across game phases
    cutoffs = sorted({
        t for t in [240, 360, 480, 600, max(120, min(int(length * 0.75), length - 60)), max(120, length - 60)]
        if 120 <= t <= length - 45
    })
    rows = []
    for c in cutoffs:
        pair = extract_pair_at(parsed, c)
        x = [float(pair["diff"][k]) for k in FEATURE_KEYS]
        rows.append((x, y))
    return rows


def train_and_save(pool_dirs: list[Path], out_path: Path = WEIGHTS_PATH, workers: int = 6) -> None:
    import numpy as np
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import roc_auc_score

    aa_meta: dict[str, dict] = {}
    tasks: list[tuple[str, dict[str, dict]]] = []
    for d in pool_dirs:
        mf = d / "aa_meta.json"
        if mf.is_file():
            aa_meta.update(json.loads(mf.read_text()))
    for d in pool_dirs:
        for rp in sorted(d.glob("*.SC2Replay")):
            tasks.append((str(rp), aa_meta))

    X_list: list[list[float]] = []
    y_list: list[int] = []
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for res in ex.map(_train_worker, tasks):
            if res:
                for x, y in res:
                    # Exact antisymmetric augmentation: (x, y) and (-x, 1-y)
                    X_list.append(x)
                    y_list.append(y)
                    X_list.append([-v for v in x])
                    y_list.append(1 - y)

    X = np.array(X_list, dtype=float)
    y = np.array(y_list, dtype=int)
    # Zero-mean by antisymmetry; scale by std only so sign flips remain exact
    scales = np.std(X, axis=0)
    scales = np.where(scales < 1e-9, 1.0, scales)
    X_scaled = X / scales

    clf = LogisticRegression(C=0.15, fit_intercept=False, max_iter=1000)
    clf.fit(X_scaled, y)
    probs = clf.predict_proba(X_scaled)[:, 1]
    auc = float(roc_auc_score(y, probs))

    payload = {
        "version": "v3",
        "n_replays": len(tasks),
        "n_snapshots": len(X_list) // 2,
        "train_auc": round(auc, 4),
        "features": FEATURE_KEYS,
        "scales": [round(float(s), 6) for s in scales],
        "coefs": [round(float(c), 6) for c in clf.coef_[0]],
    }
    out_path.write_text(json.dumps(payload, indent=2) + "\n")
    print(f"Trained win_prob_model on {len(tasks)} replays ({len(X_list)//2} snapshots), train AUC={auc:.3f} -> {out_path}")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--train", action="store_true", help="Train and save win_prob_weights.json")
    p.add_argument("--pool", action="append", default=[], help="Replay dir (or label:dir)")
    p.add_argument("--workers", type=int, default=6)
    p.add_argument("--replay", type=str, default=None, help="Score a single replay")
    p.add_argument("--pid", type=int, default=1)
    args = p.parse_args()

    if args.train:
        dirs = [Path(s.split(":", 1)[1] if ":" in s else s).expanduser() for s in args.pool]
        train_and_save(dirs, workers=args.workers)
    elif args.replay:
        res = analyze_replay_trajectory(args.replay, our_pid=args.pid)
        if not res:
            sys.exit("Could not parse replay.")
        print(f"Replay: {res['filename']} (pid={res['our_pid']}, len={res['length']}s)")
        print(f"  pre-75% ({res['pre75_t']}s): win_prob={res['pre75_win_prob']:.1%} | flags={res['pre75_flags']}")
        wd = res["worst_drop"]
        print(f"  biggest drop: {wd['from_p']:.1%} -> {wd['to_p']:.1%} ({wd['delta']:+.1%}) at {wd['t']}s")
        for pt in res["timeline"]:
            print(f"    {pt['t']//60:02d}:{pt['t']%60:02d}  win%={pt['win_prob']:5.1%} ({pt['delta_p']:+5.1%})  flags={pt['flags']}")


if __name__ == "__main__":
    main()
