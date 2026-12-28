"""4-Pillar Benchmark Suite for the SC2 Replay Analyzer itself.

Evaluates `analysis/replay_features.py` (the result-blind, race-agnostic core of
`analysis/loss_analysis.py`) on arbitrary replay pools (local bots, AI Arena,
human pro replays) across both wins and losses:

  Pillar 1: Result-blind, time-truncated win prediction (AUC / Acc / Brier at
            4m, 6m, 8m, 10m, and pre-collapse 75% of game length; full features
            and flags-only; standardized weights showing signal vs noise).
  Pillar 2: Actionable Mistake Impact (Frequency x Win-Rate Cost in pp for each
            leak flag), Turning-Point Throw Coverage, and Sloppy-Win Detection
            (zero Elo dependency; works identically on bots and humans).
  Pillar 3: Flag calibration (false-positive rate on top-tier wins vs all wins
            vs all losses) + synthetic fault-injection recall + top throw games.
  Pillar 4: Exact player-swap antisymmetry + cross-domain & per-matchup AUC.

Usage:
    python analysis/benchmark_analyzer.py \\
        --pool local:phoenix/replays/versus \\
        --pool ladder:results/ladder_replays \\
        --pool aa:/tmp/bench_replays/aa \\
        --pool human:/tmp/bench_replays/human \\
        --plot /tmp/analyzer_benchmark.png
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
import warnings
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
from scipy.stats import spearmanr
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, roc_auc_score
from sklearn.model_selection import StratifiedKFold, cross_val_predict
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

_ANALYSIS_DIR = str(Path(__file__).resolve().parent)
if _ANALYSIS_DIR not in sys.path:
    sys.path.insert(0, _ANALYSIS_DIR)

from replay_features import (
    ACTION_FEATURE_KEYS,
    CONTEXT_KEYS,
    FEATURE_KEYS,
    FLAG_KEYS,
    compute_player_flags,
    extract_pair_at,
    extract_player_snapshot,
    load_replay_events,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
HORIZONS = [240, 360, 480, 600]


def _canonical_matchup(r1: str, r2: str) -> str:
    order = {"P": 0, "T": 1, "Z": 2, "R": 3}
    a, b = sorted([r1, r2], key=lambda x: order.get(x, 9))
    return f"{a}v{b}"


def _resolve_local_meta(filename: str, p1_name: str, p2_name: str) -> tuple[int | None, str, str]:
    """Parse `<Bot>_vs_<Opp>_<Map>_<Victory|Defeat>_...` filenames (pid 1 = Bot)."""
    winner_pid = None
    if "_Victory_" in filename:
        winner_pid = 1
    elif "_Defeat_" in filename:
        winner_pid = 2
    if "_vs_" in filename and (p1_name == "P1" or p2_name == "P2"):
        left, rest = filename.split("_vs_", 1)
        p1_name = left
        # Opponent name precedes `_<MapName>_Victory/Defeat`
        for marker in ("_Victory_", "_Defeat_", "_Tie_"):
            if marker in rest:
                before = rest.split(marker, 1)[0]
                # Strip trailing map token (e.g. _PersephoneAIE_v4 or _LeyLinesAIE_v3)
                parts = before.split("_")
                if len(parts) >= 3 and parts[-1].startswith("v") and parts[-2].endswith("AIE"):
                    p2_name = "_".join(parts[:-2])
                elif len(parts) >= 2:
                    p2_name = "_".join(parts[:-1])
                else:
                    p2_name = before
                break
    return winner_pid, p1_name, p2_name


def _process_one_replay(args: tuple[str, str, dict[str, dict], bool]) -> dict[str, Any] | None:
    pool_name, path_str, aa_meta, include_actions = args
    parsed = load_replay_events(path_str, include_actions=include_actions)
    if parsed is None:
        return None

    winner_pid = parsed["winner_pid"]
    fname = parsed["filename"]
    p1_name = parsed["players"][1]["name"]
    p2_name = parsed["players"][2]["name"]

    # Resolve winner & names from aa_meta if available (e.g. aa_<match_id>_...)
    if fname.startswith("aa_"):
        parts = Path(fname).stem.split("_")
        if len(parts) >= 2 and parts[1] in aa_meta:
            meta = aa_meta[parts[1]]
            if meta.get("b1"):
                p1_name = meta["b1"]
            if meta.get("b2"):
                p2_name = meta["b2"]
            if winner_pid is None:
                mtype = meta.get("type")
                if mtype == "Player1Win":
                    winner_pid = 1
                elif mtype == "Player2Win":
                    winner_pid = 2
    if winner_pid is None:
        winner_pid, p1_name, p2_name = _resolve_local_meta(fname, p1_name, p2_name)
    if winner_pid not in (1, 2):
        return None
    # Exclude built-in Blizzard computer A.I. practice games from human pools.
    if pool_name == "human" and (p1_name.startswith("A.I.") or p2_name.startswith("A.I.")):
        return None

    length = parsed["length"]
    pre75 = max(120, min(int(length * 0.75), length - 60))
    if pre75 >= length - 15:
        return None
    pre60s = max(120, length - 60)

    snaps: dict[str, dict[str, Any]] = {}
    for h in HORIZONS:
        if length >= h + 60:
            snaps[str(h)] = extract_pair_at(parsed, h)
    snaps["pre75"] = extract_pair_at(parsed, pre75)
    if length >= 180:
        snaps["pre60s"] = extract_pair_at(parsed, pre60s)

    r1 = parsed["players"][1]["race"]
    r2 = parsed["players"][2]["race"]
    return {
        "pool": pool_name,
        "path": path_str,
        "filename": fname,
        "length": length,
        "p1_name": p1_name,
        "p2_name": p2_name,
        "p1_race": r1,
        "p2_race": r2,
        "matchup": _canonical_matchup(r1, r2),
        "winner_pid": winner_pid,
        "snaps": snaps,
    }


def _load_elo_map(pool_dirs: list[tuple[str, Path]]) -> tuple[dict[str, float], dict[str, dict]]:
    elo_map: dict[str, float] = {}
    aa_meta: dict[str, dict] = {}

    opp_file = REPO_ROOT / "results" / "opponents.json"
    if opp_file.is_file():
        for o in json.loads(opp_file.read_text()):
            if o.get("elo"):
                elo_map[o["name"].lower()] = float(o["elo"])
    # Known repo bots
    elo_map.setdefault("phoenixbot", 1696.0)
    elo_map.setdefault("archonbot", 1550.0)

    for _, d in pool_dirs:
        mf = d / "aa_meta.json"
        if mf.is_file():
            meta = json.loads(mf.read_text())
            aa_meta.update(meta)
            for row in meta.values():
                if row.get("b1") and row.get("b1_elo"):
                    elo_map[row["b1"].lower()] = float(row["b1_elo"])
                if row.get("b2") and row.get("b2_elo"):
                    elo_map[row["b2"].lower()] = float(row["b2_elo"])
    return elo_map, aa_meta


def _eval_logistic(
    X: np.ndarray, y: np.ndarray, c: float = 0.02
) -> tuple[float, float, float, np.ndarray, np.ndarray]:
    """5-fold stratified CV with exact-antisymmetric StandardScaler + LogisticRegression."""
    n_pos = int(y.sum())
    n_neg = int(len(y) - n_pos)
    n_splits = min(5, n_pos, n_neg)
    if n_splits < 2:
        return float("nan"), float("nan"), float("nan"), np.zeros(len(y)), np.zeros(X.shape[1])

    cv = StratifiedKFold(n_splits=n_splits, shuffle=True, random_state=42)
    probs = np.zeros(len(y), dtype=float)
    for tr, va in cv.split(X, y):
        X_tr = np.vstack([X[tr], -X[tr]])
        y_tr = np.concatenate([y[tr], 1 - y[tr]])
        clf = make_pipeline(
            StandardScaler(with_mean=False),
            LogisticRegression(C=c, fit_intercept=False, max_iter=1000),
        )
        clf.fit(X_tr, y_tr)
        probs[va] = clf.predict_proba(X[va])[:, 1]
    auc = float(roc_auc_score(y, probs))
    acc = float(((probs >= 0.5).astype(int) == y).mean())
    brier = float(brier_score_loss(y, probs))

    clf_full = make_pipeline(
        StandardScaler(with_mean=False),
        LogisticRegression(C=c, fit_intercept=False, max_iter=1000),
    )
    clf_full.fit(np.vstack([X, -X]), np.concatenate([y, 1 - y]))
    coefs = clf_full.named_steps["logisticregression"].coef_[0]
    return auc, acc, brier, probs, coefs


def _eval_gbdt(
    X: np.ndarray, y: np.ndarray, X_ctx: np.ndarray | None = None
) -> tuple[float, float, float, np.ndarray]:
    """5-fold stratified CV with antisymmetry-augmented HistGradientBoostingClassifier.

    When `X_ctx` (symmetric context such as game time and matchup flags) is given,
    it is concatenated unchanged on both `(X, ctx)` and `(-X, ctx)` so GBDT learns
    time- and matchup-conditioned interactions while preserving exact antisymmetry.
    """
    n_pos = int(y.sum())
    n_neg = int(len(y) - n_pos)
    n_splits = min(5, n_pos, n_neg)
    if n_splits < 2:
        return float("nan"), float("nan"), float("nan"), np.zeros(len(y))

    cv = StratifiedKFold(n_splits=n_splits, shuffle=True, random_state=42)
    probs = np.zeros(len(y), dtype=float)
    for tr, va in cv.split(X, y):
        if X_ctx is not None:
            X_tr_pos = np.hstack([X[tr], X_ctx[tr]])
            X_tr_neg = np.hstack([-X[tr], X_ctx[tr]])
            X_va_pos = np.hstack([X[va], X_ctx[va]])
            X_va_neg = np.hstack([-X[va], X_ctx[va]])
        else:
            X_tr_pos, X_tr_neg = X[tr], -X[tr]
            X_va_pos, X_va_neg = X[va], -X[va]
        X_tr = np.vstack([X_tr_pos, X_tr_neg])
        y_tr = np.concatenate([y[tr], 1 - y[tr]])
        gb = HistGradientBoostingClassifier(
            max_depth=3,
            learning_rate=0.03,
            max_iter=220,
            min_samples_leaf=20,
            l2_regularization=4.0,
            random_state=42,
        )
        gb.fit(X_tr, y_tr)
        p_pos = gb.predict_proba(X_va_pos)[:, 1]
        p_neg = gb.predict_proba(X_va_neg)[:, 1]
        probs[va] = 0.5 * (p_pos + (1.0 - p_neg))

    auc = float(roc_auc_score(y, probs))
    acc = float(((probs >= 0.5).astype(int) == y).mean())
    brier = float(brier_score_loss(y, probs))
    return auc, acc, brier, probs


def _check_symmetry(sample_paths: list[str]) -> tuple[int, float]:
    """Verify exact antisymmetry when swapping player 1 and player 2."""
    max_err = 0.0
    checked = 0
    for p in sample_paths[:15]:
        parsed = load_replay_events(p)
        if not parsed:
            continue
        cutoff = max(120, min(int(parsed["length"] * 0.75), parsed["length"] - 60))
        orig = extract_pair_at(parsed, cutoff)

        # Build swapped parsed dict (pid 1 <-> pid 2)
        swapped = dict(parsed)
        swapped["units"] = {
            uid: [2 if o == 1 else (1 if o == 2 else o), n, b, d]
            for uid, (o, n, b, d) in parsed["units"].items()
        }
        swapped["players"] = {1: parsed["players"][2], 2: parsed["players"][1]}
        swapped["init_by_pid"] = {1: parsed["init_by_pid"][2], 2: parsed["init_by_pid"][1]}
        swapped["born_by_pid"] = {1: parsed["born_by_pid"][2], 2: parsed["born_by_pid"][1]}
        swapped["init_locs"] = {1: parsed["init_locs"][2], 2: parsed["init_locs"][1]}
        ml = parsed.get("main_loc") or {}
        swapped["main_loc"] = {k: ml[2 if k == 1 else 1] for k in ml if (2 if k == 1 else 1) in ml}
        swapped["death_events"] = [
            (s, 2 if o == 1 else (1 if o == 2 else o), n, x, y)
            for s, o, n, x, y in (parsed.get("death_events") or ())
        ]
        swapped["stats"] = {1: parsed["stats"][2], 2: parsed["stats"][1]}
        swapped["upgrades"] = {1: parsed["upgrades"][2], 2: parsed["upgrades"][1]}
        rev = extract_pair_at(swapped, cutoff)

        for k in FEATURE_KEYS:
            max_err = max(max_err, abs(orig["diff"][k] + rev["diff"][k]))
        for k in FLAG_KEYS:
            max_err = max(max_err, abs(orig["flag_diff"][k] + rev["flag_diff"][k]))
        checked += 1
    return checked, max_err


def _run_fault_injection(sample_paths: list[str]) -> dict[str, tuple[int, int]]:
    """Inject 5 synthetic faults into real replays and measure detector recall."""
    faults = ["SUPPLY_BLOCK", "HIGH_BANK", "PROD_IDLE", "LATE_THIRD_BASE", "EARLY_WORKER_LOSS"]
    hits = {f: 0 for f in faults}
    trials = {f: 0 for f in faults}

    tested = 0
    for p in sample_paths:
        if tested >= 20:
            break
        parsed = load_replay_events(p)
        if not parsed or parsed["length"] < 540:
            continue
        tested += 1
        cutoff = 480

        # 1) Inject SUPPLY_BLOCK (force food_used == food_made on 30% of pre-max samples)
        p_sb = copy.deepcopy(parsed)
        new_stats = []
        for idx, e in enumerate(p_sb["stats"][1]):
            ns = SimpleNamespace(
                second=e.second,
                workers_active_count=getattr(e, "workers_active_count", 0),
                minerals_collection_rate=getattr(e, "minerals_collection_rate", 0),
                vespene_collection_rate=getattr(e, "vespene_collection_rate", 0),
                minerals_current=getattr(e, "minerals_current", 0),
                vespene_current=getattr(e, "vespene_current", 0),
                minerals_used_current_technology=getattr(e, "minerals_used_current_technology", 0),
                vespene_used_current_technology=getattr(e, "vespene_used_current_technology", 0),
                food_made=min(150, getattr(e, "food_made", 50)),
                food_used=min(150, getattr(e, "food_made", 50)) if idx % 2 == 0 else getattr(e, "food_used", 0),
            )
            new_stats.append(ns)
        p_sb["stats"][1] = new_stats
        f = compute_player_flags(
            extract_player_snapshot(p_sb, 1, cutoff),
            extract_player_snapshot(p_sb, 2, cutoff),
            cutoff,
        )
        trials["SUPPLY_BLOCK"] += 1
        hits["SUPPLY_BLOCK"] += f["SUPPLY_BLOCK"]

        # 2) Inject HIGH_BANK (+2000 unspent minerals on all samples)
        p_hb = copy.deepcopy(parsed)
        p_hb["stats"][1] = [
            SimpleNamespace(
                second=e.second,
                workers_active_count=getattr(e, "workers_active_count", 0),
                minerals_collection_rate=getattr(e, "minerals_collection_rate", 0),
                vespene_collection_rate=getattr(e, "vespene_collection_rate", 0),
                minerals_current=getattr(e, "minerals_current", 0) + 2000,
                vespene_current=getattr(e, "vespene_current", 0),
                minerals_used_current_technology=getattr(e, "minerals_used_current_technology", 0),
                vespene_used_current_technology=getattr(e, "vespene_used_current_technology", 0),
                food_made=min(150, getattr(e, "food_made", 50)),
                food_used=getattr(e, "food_used", 0),
            )
            for e in p_hb["stats"][1]
        ]
        f = compute_player_flags(
            extract_player_snapshot(p_hb, 1, cutoff),
            extract_player_snapshot(p_hb, 2, cutoff),
            cutoff,
        )
        trials["HIGH_BANK"] += 1
        hits["HIGH_BANK"] += f["HIGH_BANK"]

        # 3) Inject PROD_IDLE (add a RoboticsFacility at 180s with zero Robo units born + 600 bank + behind on army)
        p_pi = copy.deepcopy(parsed)
        p_pi["init_by_pid"][1] = [(180, "RoboticsFacility")] + [
            (t, u) for t, u in p_pi["init_by_pid"][1] if u != "RoboticsFacility"
        ]
        p_pi["born_by_pid"][1] = [
            (t, u) for t, u in p_pi["born_by_pid"][1]
            if u not in {"Immortal", "Colossus", "Observer", "WarpPrism", "Disruptor"}
        ]
        p_pi["stats"][1] = [
            SimpleNamespace(
                second=e.second,
                workers_active_count=getattr(e, "workers_active_count", 0),
                minerals_collection_rate=getattr(e, "minerals_collection_rate", 0),
                vespene_collection_rate=getattr(e, "vespene_collection_rate", 0),
                minerals_current=max(600, getattr(e, "minerals_current", 0)),
                vespene_current=getattr(e, "vespene_current", 0),
                minerals_used_current_technology=getattr(e, "minerals_used_current_technology", 0),
                vespene_used_current_technology=getattr(e, "vespene_used_current_technology", 0),
                minerals_used_active_forces=0,
                vespene_used_active_forces=0,
                food_made=min(150, getattr(e, "food_made", 50)),
                food_used=min(140, getattr(e, "food_used", 0)),
            )
            for e in p_pi["stats"][1]
        ]
        p_pi["stats"][2] = [
            SimpleNamespace(
                second=e.second,
                workers_active_count=getattr(e, "workers_active_count", 0),
                minerals_collection_rate=getattr(e, "minerals_collection_rate", 0),
                vespene_collection_rate=getattr(e, "vespene_collection_rate", 0),
                minerals_current=getattr(e, "minerals_current", 0),
                vespene_current=getattr(e, "vespene_current", 0),
                minerals_used_current_technology=getattr(e, "minerals_used_current_technology", 0),
                vespene_used_current_technology=getattr(e, "vespene_used_current_technology", 0),
                minerals_used_active_forces=max(1000, getattr(e, "minerals_used_active_forces", 0)),
                vespene_used_active_forces=getattr(e, "vespene_used_active_forces", 0),
                food_made=getattr(e, "food_made", 50),
                food_used=getattr(e, "food_used", 0),
            )
            for e in p_pi["stats"][2]
        ]
        f = compute_player_flags(
            extract_player_snapshot(p_pi, 1, cutoff),
            extract_player_snapshot(p_pi, 2, cutoff),
            cutoff,
        )
        trials["PROD_IDLE"] += 1
        hits["PROD_IDLE"] += f["PROD_IDLE"]

        # 4) Inject LATE_THIRD_BASE (keep only 1 base for P1 and >=3 bases for P2 at 480s)
        p_lt = copy.deepcopy(parsed)
        p_lt["units"] = {
            uid: row for uid, row in p_lt["units"].items()
            if not (row[0] == 1 and row[1] in {"Nexus", "CommandCenter", "OrbitalCommand", "PlanetaryFortress", "Hatchery", "Lair", "Hive"})
        }
        p_lt["units"][890001] = [1, "Nexus", 0, None]
        p_lt["units"][890002] = [2, "Nexus", 0, None]
        p_lt["units"][890003] = [2, "Nexus", 120, None]
        p_lt["units"][890004] = [2, "Nexus", 300, None]
        f = compute_player_flags(
            extract_player_snapshot(p_lt, 1, cutoff),
            extract_player_snapshot(p_lt, 2, cutoff),
            cutoff,
        )
        trials["LATE_THIRD_BASE"] += 1
        hits["LATE_THIRD_BASE"] += f["LATE_THIRD_BASE"]

        # 5) Inject EARLY_WORKER_LOSS (kill 8 workers at 240s, check at 360s)
        p_wl = copy.deepcopy(parsed)
        for i in range(8):
            p_wl["units"][900000 + i] = [1, "Probe", 60, 240]
        f = compute_player_flags(
            extract_player_snapshot(p_wl, 1, 360),
            extract_player_snapshot(p_wl, 2, 360),
            360,
        )
        trials["EARLY_WORKER_LOSS"] += 1
        hits["EARLY_WORKER_LOSS"] += f["EARLY_WORKER_LOSS"]

    return {k: (hits[k], trials[k]) for k in faults}


def _save_plot(
    out_png: Path,
    horizon_stats: list[tuple[str, float, float]],
    coef_pairs: list[tuple[str, float]],
    flag_rates: dict[str, tuple[float, float, float]],
    impact_rows: list[tuple[str, float, float, float]],
) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, axes = plt.subplots(2, 2, figsize=(13, 9))
    fig.suptitle("SC2 Replay Analyzer Benchmark Scorecard", fontsize=14, fontweight="bold")

    # Panel 1: AUC by horizon (Full Features vs Flags-Only)
    ax = axes[0, 0]
    labels = [h[0] for h in horizon_stats]
    full_aucs = [h[1] for h in horizon_stats]
    flag_aucs = [h[2] for h in horizon_stats]
    x = np.arange(len(labels))
    ax.plot(x, full_aucs, "o-", linewidth=2, label="All features")
    ax.plot(x, flag_aucs, "s--", linewidth=2, label="Flags only")
    ax.axhline(0.5, color="gray", linestyle=":", linewidth=1)
    ax.set_xticks(x)
    ax.set_xticklabels(labels)
    ax.set_ylim(0.45, 1.0)
    ax.set_ylabel("5-Fold CV ROC-AUC")
    ax.set_title("Pillar 1: Result-Blind Win Prediction")
    ax.legend()
    ax.grid(alpha=0.3)

    # Panel 2: Top standardized logistic weights (pre75)
    ax = axes[0, 1]
    top = sorted(coef_pairs, key=lambda kv: abs(kv[1]), reverse=True)[:10][::-1]
    names = [k for k, _ in top]
    vals = [v for _, v in top]
    colors = ["#2b8a3e" if v > 0 else "#c92a2a" for v in vals]
    ax.barh(names, vals, color=colors)
    ax.axvline(0, color="black", linewidth=0.8)
    ax.set_title("Top Predictive Features @ pre75 (Std Coef)")
    ax.grid(axis="x", alpha=0.3)

    # Panel 3: Flag firing rates (Top-tier Wins vs All Wins vs All Losses)
    ax = axes[1, 0]
    fkeys = list(flag_rates.keys())
    y_pos = np.arange(len(fkeys))
    h = 0.26
    ax.barh(y_pos + h, [flag_rates[k][0] * 100 for k in fkeys], h, label="Top-tier wins", color="#2b8a3e")
    ax.barh(y_pos, [flag_rates[k][1] * 100 for k in fkeys], h, label="All wins", color="#1c7ed6")
    ax.barh(y_pos - h, [flag_rates[k][2] * 100 for k in fkeys], h, label="All losses", color="#c92a2a")
    ax.set_yticks(y_pos)
    ax.set_yticklabels(fkeys, fontsize=8)
    ax.set_xlabel("Flag firing rate (%)")
    ax.set_title("Pillar 3: Flag Calibration (Wins vs Losses)")
    ax.legend(fontsize=8)
    ax.grid(axis="x", alpha=0.3)

    # Panel 4: Pillar 2 — Actionable Mistake Impact (Freq x |dWR| in percentage points)
    ax = axes[1, 1]
    if impact_rows:
        ordered = sorted(impact_rows, key=lambda x: x[3])  # ascending for horizontal bar
        names = [x[0] for x in ordered]
        impacts = [x[3] * 100.0 for x in ordered]
        colors = ["#c92a2a" if x[2] < 0 else "#2b8a3e" for x in ordered]
        ax.barh(names, impacts, color=colors)
        for i, (_, freq, dwr, imp) in enumerate(ordered):
            ax.text(imp * 100.0 + 0.15, i, f"{freq:.0%} x {dwr:+.0%}", va="center", fontsize=7.5)
        ax.set_xlabel("Expected Win-Rate Impact (percentage points)")
        ax.set_title("Pillar 2: Actionable Mistake Impact (Freq x dWR)")
        ax.grid(axis="x", alpha=0.3)
    else:
        ax.text(0.5, 0.5, "No impact data", ha="center", va="center")
        ax.set_title("Pillar 2: Actionable Mistake Impact")

    plt.tight_layout()
    out_png.parent.mkdir(parents=True, exist_ok=True)
    plt.savefig(out_png, dpi=140)
    plt.close(fig)


def main() -> None:
    warnings.filterwarnings("ignore")
    parser = argparse.ArgumentParser(description="4-Pillar Benchmark for SC2 Replay Analyzer")
    parser.add_argument(
        "--pool",
        action="append",
        required=True,
        help="Replay pool as <label>:<directory> (repeatable)",
    )
    parser.add_argument("--workers", type=int, default=4, help="Parallel replay parsing workers")
    parser.add_argument("--max-per-pool", type=int, default=600, help="Max replays to load per pool")
    parser.add_argument("--with-actions", action="store_true", help="Enable load_level=4 APM/EPM/macro-ability features")
    parser.add_argument("--plot", type=str, default=None, help="Save 4-panel benchmark chart PNG")
    parser.add_argument("--json-out", type=str, default=None, help="Optional JSON summary output")
    args = parser.parse_args()

    pool_dirs: list[tuple[str, Path]] = []
    for spec in args.pool:
        if ":" not in spec:
            sys.exit(f"Invalid --pool {spec!r}; expected <label>:<dir>")
        label, raw_dir = spec.split(":", 1)
        d = Path(raw_dir).expanduser()
        if not d.is_dir():
            print(f"[warn] skipping missing pool dir: {d}")
            continue
        pool_dirs.append((label, d))

    elo_map, aa_meta = _load_elo_map(pool_dirs)

    tasks: list[tuple[str, str, dict[str, dict], bool]] = []
    for label, d in pool_dirs:
        replays = sorted(d.glob("*.SC2Replay"))[: args.max_per_pool]
        print(f"Pool {label:10s}: {len(replays):3d} replays in {d}")
        for rp in replays:
            tasks.append((label, str(rp), aa_meta, args.with_actions))

    if not tasks:
        sys.exit("No replays found.")

    print(f"\nParsing {len(tasks)} replays across {args.workers} workers...")
    records: list[dict[str, Any]] = []
    with ProcessPoolExecutor(max_workers=args.workers) as ex:
        for rec in ex.map(_process_one_replay, tasks):
            if rec is not None:
                records.append(rec)

    print(f"Parsed {len(records)}/{len(tasks)} valid 1v1 replays with known outcomes.")
    pool_counts = Counter(r["pool"] for r in records)
    mu_counts = Counter(r["matchup"] for r in records)
    print("  By pool:   ", dict(pool_counts))
    print("  By matchup:", dict(sorted(mu_counts.items())))

    # =========================================================================
    # PILLAR 1: Result-Blind, Time-Truncated Win Prediction
    # =========================================================================
    print("\n=== PILLAR 1: Result-Blind Win Prediction (5-Fold Stratified CV) ===")
    print(f"{'Horizon':>9s} | {'N':>4s} | {'Log AUC':>7s} | {'GBDT AUC':>8s} | {'Ens AUC':>7s} | {'Ens Acc':>7s} | {'Brier':>6s} | {'Flags AUC':>9s}")
    print("-" * 82)

    horizon_stats: list[tuple[str, float, float]] = []
    pre75_probs = np.zeros(len(records))
    pre75_coefs = np.zeros(len(FEATURE_KEYS))
    pre75_recs: list[dict[str, Any]] = []

    active_feat_keys = FEATURE_KEYS + (ACTION_FEATURE_KEYS if args.with_actions else [])

    for h_key, h_label in [("240", "04:00"), ("360", "06:00"), ("480", "08:00"), ("600", "10:00"), ("pre75", "pre-75%"), ("pre60s", "T_end-60s")]:
        sub = [r for r in records if h_key in r["snaps"]]
        if len(sub) < 20:
            continue
        # Balance P1/P2 orientation deterministically (50/50 sign flip) so imbalanced
        # local pools where pid=1 loses 90% cannot bias StandardScaler means.
        signs = np.array([1.0 if i % 2 == 0 else -1.0 for i in range(len(sub))], dtype=float)
        if args.with_actions:
            X_full = np.array(
                [
                    [r["snaps"][h_key]["diff"][k] for k in FEATURE_KEYS]
                    + [r["snaps"][h_key]["action_diff"][k] for k in ACTION_FEATURE_KEYS]
                    for r in sub
                ],
                dtype=float,
            ) * signs[:, None]
        else:
            X_full = np.array([[r["snaps"][h_key]["diff"][k] for k in FEATURE_KEYS] for r in sub], dtype=float) * signs[:, None]
        X_ctx = np.array([[r["snaps"][h_key]["context"][k] for k in CONTEXT_KEYS] for r in sub], dtype=float)
        X_flag = np.array([[r["snaps"][h_key]["flag_diff"][k] for k in FLAG_KEYS] for r in sub], dtype=float) * signs[:, None]
        y_raw = np.array([1 if r["winner_pid"] == 1 else 0 for r in sub], dtype=int)
        y = np.where(signs > 0, y_raw, 1 - y_raw)

        auc, acc, brier, probs_signed, coefs = _eval_logistic(X_full, y)
        g_auc, g_acc, g_brier, g_probs_signed = _eval_gbdt(X_full, y, X_ctx=X_ctx)
        ens_signed = 0.30 * probs_signed + 0.70 * g_probs_signed
        e_auc = float(roc_auc_score(y, ens_signed))
        e_acc = float(((ens_signed >= 0.5).astype(int) == y).mean())
        e_brier = float(brier_score_loss(y, ens_signed))
        probs = np.where(signs > 0, ens_signed, 1.0 - ens_signed)
        f_auc, _, _, _, _ = _eval_logistic(X_flag, y)
        horizon_stats.append((h_label, e_auc, f_auc))
        print(
            f"{h_label:>9s} | {len(sub):>4d} | {auc:>7.3f} | {g_auc:>8.3f} | {e_auc:>7.3f} | {e_acc:>6.1%} | {e_brier:>6.3f} | {f_auc:>9.3f}"
        )

        if h_key == "pre75":
            pre75_probs = probs
            pre75_coefs = coefs
            pre75_recs = sub

    coef_pairs = list(zip(active_feat_keys, pre75_coefs.tolist()))
    print("\n  Top standardized logistic weights @ pre-75% (positive => favors P1 win):")
    for k, w in sorted(coef_pairs, key=lambda kv: abs(kv[1]), reverse=True)[:10]:
        print(f"    {k:24s}: {w:+.3f}")

    # =========================================================================
    # PILLAR 2: Actionable Mistake Impact, Throw Coverage & Sloppy-Win Audit
    # =========================================================================
    print("\n=== PILLAR 2: Actionable Mistake Impact & Turning-Point Coverage ===")
    n_pg = 2 * len(records)
    flag_wins: Counter[str] = Counter()
    flag_tot: Counter[str] = Counter()
    for r in records:
        snap = r["snaps"]["pre75"]
        for pid, flags in [(1, snap["f1"]), (2, snap["f2"])]:
            won = r["winner_pid"] == pid
            for k, v in flags.items():
                if v:
                    flag_tot[k] += 1
                    if won:
                        flag_wins[k] += 1

    impact_rows: list[tuple[str, float, float, float]] = []
    print(f"{'Flag':20s} | {'Freq':>6s} | {'WR w/Flag':>9s} | {'dWR vs 50%':>10s} | {'Exp Impact':>10s}")
    print("-" * 68)
    for k in FLAG_KEYS:
        tot = flag_tot[k]
        freq = tot / max(1, n_pg)
        wr = flag_wins[k] / tot if tot else 0.5
        dwr = wr - 0.5
        impact = freq * max(0.0, -dwr)
        impact_rows.append((k, freq, dwr, impact))
    for k, freq, dwr, impact in sorted(impact_rows, key=lambda x: -x[3]):
        wr = 0.5 + dwr
        print(f"{k:20s} | {freq:>5.1%} | {wr:>8.1%} | {dwr:>+9.1%} | {impact * 100:>8.2f} pp")

    # Turning-point throw coverage & sloppy-win detection using live win_prob_model
    try:
        from win_prob_model import predict_win_prob

        throws_total = throws_explained = 0
        wins_total = sloppy_wins_drop = sloppy_wins_flag = clean_wins = 0
        h_order = ["240", "360", "480", "600", "pre75", "pre60s"]
        for r in records:
            w_pid = r["winner_pid"]
            l_pid = 2 if w_pid == 1 else 1
            pts_w, pts_l = [], []
            for hk in h_order:
                if hk in r["snaps"]:
                    sn = r["snaps"][hk]
                    pw = predict_win_prob(sn["diff"], our_pid=w_pid, context=sn["context"])
                    pts_w.append((sn["cutoff"], pw))
                    pts_l.append((sn["cutoff"], 1.0 - pw))
            if len(pts_l) < 2:
                continue
            pts_l.sort(key=lambda x: x[0])
            pts_w.sort(key=lambda x: x[0])

            # Throw = loser held >=60% win prob at an earlier checkpoint
            peak_l = max(p for _, p in pts_l[:-1])
            max_drop_l = min(pts_l[i][1] - pts_l[i - 1][1] for i in range(1, len(pts_l)))
            l_flags = [k for k, v in (r["snaps"]["pre75"]["f1"] if l_pid == 1 else r["snaps"]["pre75"]["f2"]).items() if v]
            if peak_l >= 0.60:
                throws_total += 1
                if max_drop_l <= -0.15 or l_flags:
                    throws_explained += 1

            # Sloppy win = winner still suffered a >=15% drop OR triggered a calibrated leak flag
            wins_total += 1
            max_drop_w = min(pts_w[i][1] - pts_w[i - 1][1] for i in range(1, len(pts_w)))
            w_flags = [k for k, v in (r["snaps"]["pre75"]["f1"] if w_pid == 1 else r["snaps"]["pre75"]["f2"]).items() if v]
            has_drop = max_drop_w <= -0.15
            has_flag = bool(w_flags)
            if has_drop:
                sloppy_wins_drop += 1
            if has_flag:
                sloppy_wins_flag += 1
            if not has_drop and not has_flag:
                clean_wins += 1

        if throws_total:
            print(
                f"\n  Throw explanation coverage (loser peaked >=60%): "
                f"{throws_explained}/{throws_total} ({throws_explained/throws_total:.1%}) "
                f"had a >=15% turning-point drop or leak flag"
            )
        if wins_total:
            print(
                f"  Win audit (n={wins_total}): "
                f"clean wins={clean_wins} ({clean_wins/wins_total:.1%}) | "
                f"wins w/ >=15% blunder={sloppy_wins_drop} ({sloppy_wins_drop/wins_total:.1%}) | "
                f"wins w/ leak flag={sloppy_wins_flag} ({sloppy_wins_flag/wins_total:.1%})"
            )
    except Exception:
        pass

    # =========================================================================
    # PILLAR 3: Flag Calibration, Fault Injection & Surprise Throws
    # =========================================================================
    print("\n=== PILLAR 3: Flag Calibration (Top-Tier Wins vs All Wins vs Losses) ===")
    top_win_flags: Counter[str] = Counter()
    all_win_flags: Counter[str] = Counter()
    all_loss_flags: Counter[str] = Counter()
    n_top_w = n_all_w = n_all_l = 0

    for r in records:
        snap = r["snaps"]["pre75"]
        for pid, pname, flags in [(1, r["p1_name"], snap["f1"]), (2, r["p2_name"], snap["f2"])]:
            won = r["winner_pid"] == pid
            is_top = (r["pool"] == "human") or ((elo_map.get(pname.lower()) or 0) >= 1850)
            if won:
                n_all_w += 1
                for k, v in flags.items():
                    all_win_flags[k] += v
                if is_top:
                    n_top_w += 1
                    for k, v in flags.items():
                        top_win_flags[k] += v
            else:
                n_all_l += 1
                for k, v in flags.items():
                    all_loss_flags[k] += v

    flag_rates: dict[str, tuple[float, float, float]] = {}
    print(f"{'Flag':20s} | {'TopWins':>8s} | {'AllWins':>8s} | {'Losses':>8s} | {'Loss/Win':>8s} | Status")
    print("-" * 74)
    for k in FLAG_KEYS:
        tw = top_win_flags[k] / max(1, n_top_w)
        aw = all_win_flags[k] / max(1, n_all_w)
        al = all_loss_flags[k] / max(1, n_all_l)
        flag_rates[k] = (tw, aw, al)
        ratio = al / max(0.01, aw)
        status = "NOISY" if (n_top_w >= 10 and tw >= 0.35) else ("SIGNAL" if ratio >= 1.4 else "NEUTRAL")
        print(f"{k:20s} | {tw:>7.1%} | {aw:>7.1%} | {al:>7.1%} | {ratio:>7.2f}x | {status}")
    print(f"  (counts: top_tier_wins={n_top_w}, all_wins={n_all_w}, all_losses={n_all_l})")

    # Synthetic Fault Injection
    sample_paths = [r["path"] for r in records]
    fi = _run_fault_injection(sample_paths)
    print("\n  Synthetic Fault-Injection Recall (20 real replays perturbed in-memory):")
    for k, (h, t) in fi.items():
        pct = (h / t * 100.0) if t else 0.0
        print(f"    {k:20s}: {h:>2d}/{t:<2d} ({pct:5.1f}%)")

    # Top Surprise Throws (high pre-75% win prob -> still lost)
    throws = []
    for r, prob in zip(pre75_recs, pre75_probs):
        # Probability of eventual LOSER winning at pre75
        loser_pid = 2 if r["winner_pid"] == 1 else 1
        loser_prob = prob if loser_pid == 1 else (1.0 - prob)
        if loser_prob >= 0.70:
            snap = r["snaps"]["pre75"]
            lflags = [k for k, v in (snap["f1"] if loser_pid == 1 else snap["f2"]).items() if v]
            lname = r["p1_name"] if loser_pid == 1 else r["p2_name"]
            throws.append((loser_prob, r["filename"], lname, r["matchup"], lflags))
    throws.sort(reverse=True)
    print(f"\n  Top Surprise Throws (loser had >=70% win prob at pre-75%; total={len(throws)}):")
    for lp, fn, ln, mu, lf in throws[:6]:
        print(f"    {lp:5.1%} | {mu} | {ln:18s} | flags={lf} | {fn}")

    # =========================================================================
    # PILLAR 4: Symmetry & Cross-Domain Generalization
    # =========================================================================
    print("\n=== PILLAR 4: Symmetry & Cross-Domain Generalization ===")
    n_sym, max_sym_err = _check_symmetry(sample_paths)
    print(f"  Player-swap antisymmetry ({n_sym} replays): max_err = {max_sym_err:.2e} "
          f"({'PASS' if max_sym_err < 1e-9 else 'FAIL'})")

    by_pool: dict[str, list[tuple[float, int]]] = defaultdict(list)
    by_mu: dict[str, list[tuple[float, int]]] = defaultdict(list)
    for r, prob in zip(pre75_recs, pre75_probs):
        y_i = 1 if r["winner_pid"] == 1 else 0
        by_pool[r["pool"]].append((float(prob), y_i))
        by_mu[r["matchup"]].append((float(prob), y_i))

    print("  Pre-75% OOF AUC by pool (pooled model vs pool-specific CV):")
    for pool_k, pairs in sorted(by_pool.items()):
        ys = [p[1] for p in pairs]
        if len(set(ys)) == 2 and len(pairs) >= 6:
            pooled_auc = roc_auc_score(ys, [p[0] for p in pairs])
            psub = [r for r in pre75_recs if r["pool"] == pool_k]
            psigns = np.array([1.0 if i % 2 == 0 else -1.0 for i in range(len(psub))], dtype=float)
            pX = np.array([[r["snaps"]["pre75"]["diff"][k] for k in FEATURE_KEYS] for r in psub], dtype=float) * psigns[:, None]
            py_raw = np.array([1 if r["winner_pid"] == 1 else 0 for r in psub], dtype=int)
            py = np.where(psigns > 0, py_raw, 1 - py_raw)
            own_auc, _, _, _, _ = _eval_logistic(pX, py)
            print(f"    {pool_k:12s} (n={len(pairs):3d}): pooled AUC = {pooled_auc:.3f} | own-pool CV AUC = {own_auc:.3f}")
    print("  Pre-75% OOF AUC by matchup:")
    for mu_k, pairs in sorted(by_mu.items()):
        ys = [p[1] for p in pairs]
        if len(set(ys)) == 2 and len(pairs) >= 6:
            print(f"    {mu_k:12s} (n={len(pairs):3d}): AUC = {roc_auc_score(ys, [p[0] for p in pairs]):.3f}")

    if args.plot:
        _save_plot(Path(args.plot), horizon_stats, coef_pairs, flag_rates, impact_rows)
        print(f"\nSaved benchmark scorecard chart to {args.plot}")

    if args.json_out:
        summary = {
            "n_replays": len(records),
            "pools": dict(pool_counts),
            "matchups": dict(mu_counts),
            "horizons": [{"label": h, "full_auc": a, "flags_auc": fa} for h, a, fa in horizon_stats],
            "symmetry_max_err": max_sym_err,
            "fault_injection": {k: {"hits": h, "trials": t} for k, (h, t) in fi.items()},
        }
        Path(args.json_out).write_text(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
