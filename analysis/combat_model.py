"""Replay Combat Win Predictor (`analysis/combat_model.py`).

Predicts pre-fight combat outcome (`p_win_fight` and `expected_log_trade`) from
strictly pre-fight (`t_start - 5s`) state, army composition, upgrades, static
defense, and fight zone (`HOME` / `MID` / `ENEMY`).

Used by `analysis/game_coach.py` and `analysis/coach_viewer.py` to separate:
  - **Bad Fight Selection / Comp** (`p_win_fight <= 0.35` and lost fight)
  - **Micro / Positioning Throw** (`p_win_fight >= 0.65` and lost fight)
  - **Micro Outplay** (`p_win_fight <= 0.40` and won fight)

Invariants:
  - Online-only training pool (AI Arena + Human Pro; zero Blizzard A.I. / local).
  - Exact player-swap antisymmetry (`p(P1) + p(P2) == 1.0`, `exp_log_trade(P1) + exp_log_trade(P2) == 0.0`).
  - Strict 5-fold `GroupKFold` by replay ID (zero same-replay leakage).
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import math
import os
import sys
from pathlib import Path
from typing import Any

import joblib
import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor
from sklearn.metrics import brier_score_loss, mean_absolute_error, r2_score, roc_auc_score
from sklearn.model_selection import GroupKFold

_ANALYSIS_DIR = Path(__file__).resolve().parent
if str(_ANALYSIS_DIR) not in sys.path:
    sys.path.insert(0, str(_ANALYSIS_DIR))

import replay_features as rf

MODEL_PATH = _ANALYSIS_DIR / "combat_win_model.joblib"

COMBAT_FEATURE_KEYS: tuple[str, ...] = (
    # Fight location & defender's advantage (antisymmetric)
    "rel_pos_centered",
    "zone_sign",
    "local_static_def_edge",
    # Pre-fight army power (antisymmetric)
    "log_army_val_ratio",
    "log_active_army_ratio",
    "log_army_supply_ratio",
    "army_val_diff",
    "army_share_diff",
    "in_prog_army_diff",
    # Upgrades & tech (antisymmetric)
    "combat_upgrades_diff",
    "upgrades_diff",
    "log_tech_val_ratio",
    # Composition counters (antisymmetric)
    "log_splash_ratio",
    "siege_zone_diff",
    "log_air_ratio",
    "air_uncontested_diff",
    "log_anti_air_ratio",
    "cloak_uncontested_diff",
    "anti_armored_edge_diff",
    "anti_light_edge_diff",
    # Static def & macro readiness (antisymmetric)
    "log_static_def_ratio",
    "bank_diff",
    "supply_block_diff",
    "recent_trade_60s_diff",
    "bases_diff",
    "workers_diff",
    # Race matchup (antisymmetric)
    "is_p_diff",
    "is_t_diff",
    "is_z_diff",
    # Symmetric fight context
    "fight_time_min",
    "log_total_army",
)

_MODEL_CACHE: dict[str, Any] | None = None


def _log_ratio(a: float, b: float, pad: float) -> float:
    return math.log(max(0.0, float(a)) + pad) - math.log(max(0.0, float(b)) + pad)


def extract_combat_feature_pair(
    s_own: dict[str, Any],
    s_opp: dict[str, Any],
    *,
    t_start: int,
    avg_pos: float,
    zone: str,
) -> tuple[np.ndarray, np.ndarray]:
    """Build exact-antisymmetric `(x_own, x_opp)` pre-fight feature vectors."""

    def _vec(a: dict[str, Any], b: dict[str, Any], pos: float, z: str) -> np.ndarray:
        z_sign = 1.0 if z == "ENEMY" else (-1.0 if z == "HOME" else 0.0)
        a_sd = float(a.get("static_def_val", 0.0))
        b_sd = float(b.get("static_def_val", 0.0))
        if z == "HOME":
            local_sd = a_sd / 500.0
        elif z == "ENEMY":
            local_sd = -b_sd / 500.0
        else:
            local_sd = 0.0

        a_army = float(a.get("army_val", 0.0))
        b_army = float(b.get("army_val", 0.0))
        vals = [
            float(pos) - 0.5,
            z_sign,
            local_sd,
            _log_ratio(a_army, b_army, 200.0),
            _log_ratio(float(a.get("active_army", a_army)), float(b.get("active_army", b_army)), 200.0),
            _log_ratio(float(a.get("army_supply", 0.0)), float(b.get("army_supply", 0.0)), 5.0),
            (a_army - b_army) / 1000.0,
            float(a.get("army_share", 0.0)) - float(b.get("army_share", 0.0)),
            (float(a.get("in_prog_army", 0.0)) - float(b.get("in_prog_army", 0.0))) / 1000.0,
            float(a.get("combat_upgrades", 0.0)) - float(b.get("combat_upgrades", 0.0)),
            float(a.get("upgrades", 0.0)) - float(b.get("upgrades", 0.0)),
            _log_ratio(float(a.get("tech_val", 0.0)), float(b.get("tech_val", 0.0)), 200.0),
            _log_ratio(float(a.get("splash_val", 0.0)), float(b.get("splash_val", 0.0)), 150.0),
            (float(a.get("siege_zone_val", 0.0)) - float(b.get("siege_zone_val", 0.0))) / 500.0,
            _log_ratio(float(a.get("air_army_val", 0.0)), float(b.get("air_army_val", 0.0)), 150.0),
            (float(a.get("air_uncontested", 0.0)) - float(b.get("air_uncontested", 0.0))) / 500.0,
            _log_ratio(float(a.get("anti_air_val", 0.0)), float(b.get("anti_air_val", 0.0)), 150.0),
            (float(a.get("cloak_uncontested", 0.0)) - float(b.get("cloak_uncontested", 0.0))) / 200.0,
            float(a.get("anti_armored_edge", 0.0)) - float(b.get("anti_armored_edge", 0.0)),
            float(a.get("anti_light_edge", 0.0)) - float(b.get("anti_light_edge", 0.0)),
            _log_ratio(a_sd, b_sd, 150.0),
            (float(a.get("bank", 0.0)) - float(b.get("bank", 0.0))) / 1000.0,
            float(a.get("supply_block_frac", 0.0)) - float(b.get("supply_block_frac", 0.0)),
            (float(a.get("recent_trade_60s", 0.0)) - float(b.get("recent_trade_60s", 0.0))) / 1000.0,
            float(a.get("bases", 0.0)) - float(b.get("bases", 0.0)),
            (float(a.get("workers", 0.0)) - float(b.get("workers", 0.0))) / 20.0,
            float(a.get("is_protoss", 0.0)) - float(b.get("is_protoss", 0.0)),
            float(a.get("is_terran", 0.0)) - float(b.get("is_terran", 0.0)),
            float(a.get("is_zerg", 0.0)) - float(b.get("is_zerg", 0.0)),
            float(t_start) / 60.0,
            math.log(max(0.0, a_army) + max(0.0, b_army) + 200.0),
        ]
        return np.asarray(vals, dtype=np.float64)

    opp_zone = "HOME" if zone == "ENEMY" else ("ENEMY" if zone == "HOME" else "MID")
    return _vec(s_own, s_opp, avg_pos, zone), _vec(s_opp, s_own, 1.0 - float(avg_pos), opp_zone)


def load_combat_model(path: Path = MODEL_PATH) -> dict[str, Any] | None:
    """Load the cached combat win predictor joblib bundle (or None if missing)."""
    global _MODEL_CACHE
    if _MODEL_CACHE is not None and path == MODEL_PATH:
        return _MODEL_CACHE
    if not path.exists():
        return None
    bundle = joblib.load(path)
    if path == MODEL_PATH:
        _MODEL_CACHE = bundle
    return bundle


def predict_combat_outcome(
    s_own: dict[str, Any],
    s_opp: dict[str, Any],
    *,
    t_start: int,
    avg_pos: float,
    zone: str,
    bundle: dict[str, Any] | None = None,
) -> dict[str, float] | None:
    """Predict exact-antisymmetric pre-fight `p_win_fight` and `expected_log_trade`."""
    mdl = bundle if bundle is not None else load_combat_model()
    if mdl is None:
        return None
    x_own, x_opp = extract_combat_feature_pair(s_own, s_opp, t_start=t_start, avg_pos=avg_pos, zone=zone)
    X = np.vstack([x_own, x_opp])
    probs = mdl["clf"].predict_proba(X)[:, 1]
    p_win = float(0.5 * (probs[0] + (1.0 - probs[1])))
    preds = mdl["reg"].predict(X)
    exp_lt = float(0.5 * (preds[0] - preds[1]))
    return {
        "p_win_fight": round(p_win, 4),
        "expected_log_trade": round(exp_lt, 4),
        "expected_trade_ratio": round(float(math.exp(exp_lt)), 2),
    }


def _extract_fights_from_replay(args: tuple[str, str]) -> list[dict[str, Any]]:
    """Worker function: extract pre-fight feature pairs & outcomes from one online replay."""
    rp_str, source = args
    try:
        ev = rf.load_replay_events(rp_str)
    except Exception:
        return []
    if not ev or int(ev.get("length", 0)) < 180:
        return []

    deaths = sorted(ev.get("death_events", []), key=lambda x: x[0])
    if not deaths:
        return []

    m1 = ev.get("main_loc", {}).get(1)
    m2 = ev.get("main_loc", {}).get(2)
    clusters: list[list[tuple[Any, ...]]] = []
    cur: list[tuple[Any, ...]] = []
    for d in deaths:
        sec, d_pid = d[0], d[1]
        if d_pid not in (1, 2):
            continue
        if not cur or (sec - cur[-1][0]) <= 12:
            cur.append(d)
        else:
            clusters.append(cur)
            cur = [d]
    if cur:
        clusters.append(cur)

    rows: list[dict[str, Any]] = []
    rid = Path(rp_str).name
    for cl in clusters:
        p1_lost = 0.0
        p2_lost = 0.0
        rel_positions: list[float] = []
        for sec, d_pid, uname, dx, dy in cl:
            cost = float(rf.val(uname))
            if cost <= 0.0:
                cost = 50.0 if uname in rf.WORKERS else 0.0
            if d_pid == 1:
                p1_lost += cost
            elif d_pid == 2:
                p2_lost += cost
            if m1 and m2 and dx is not None and dy is not None:
                d1 = math.hypot(dx - m1[0], dy - m1[1])
                d2 = math.hypot(dx - m2[0], dy - m2[1])
                rel_positions.append(d1 / max(d1 + d2, 1.0))

        if (p1_lost + p2_lost) < 350.0:
            continue

        t_s = int(cl[0][0])
        if t_s < 90:
            continue
        avg_pos = float(np.mean(rel_positions)) if rel_positions else 0.5
        zone = "HOME" if avg_pos < 0.36 else ("ENEMY" if avg_pos > 0.64 else "MID")
        pre_t = max(30, t_s - 5)
        try:
            pair = rf.extract_pair_at(ev, pre_t)
        except Exception:
            continue

        x1, x2 = extract_combat_feature_pair(pair["p1"], pair["p2"], t_start=t_s, avg_pos=avg_pos, zone=zone)
        log_trade = max(-2.5, min(2.5, math.log((p2_lost + 200.0) / (p1_lost + 200.0))))
        net_p1 = p2_lost - p1_lost
        ratio_p1 = (p2_lost + 100.0) / (p1_lost + 100.0)
        is_decisive = abs(net_p1) >= 150.0 and (ratio_p1 >= 1.20 or ratio_p1 <= 1.0 / 1.20)
        y_p1 = 1 if net_p1 > 0 else 0

        rows.append(
            {
                "replay": rid,
                "source": source,
                "x1": x1,
                "x2": x2,
                "log_trade": log_trade,
                "is_decisive": is_decisive,
                "y_p1": y_p1,
            }
        )
    return rows


def _ece(y_true: np.ndarray, y_prob: np.ndarray, n_bins: int = 10) -> float:
    bins = np.linspace(0.0, 1.0, n_bins + 1)
    ece = 0.0
    n = len(y_true)
    for i in range(n_bins):
        mask = (y_prob >= bins[i]) & (y_prob < bins[i + 1] if i < n_bins - 1 else y_prob <= bins[i + 1])
        if np.any(mask):
            ece += (np.sum(mask) / n) * abs(float(np.mean(y_prob[mask])) - float(np.mean(y_true[mask])))
    return float(ece)


def train_combat_model(
    aa_dir: Path,
    human_dir: Path,
    *,
    out_path: Path = MODEL_PATH,
    workers: int | None = None,
) -> dict[str, Any]:
    """Train and 5-fold GroupKFold-validate the Replay Combat Win Predictor on online-only replays."""
    tasks: list[tuple[str, str]] = []
    if aa_dir.exists():
        tasks.extend((str(p), "aa") for p in sorted(aa_dir.glob("*.SC2Replay")))
    if human_dir.exists():
        tasks.extend((str(p), "human") for p in sorted(human_dir.glob("*.SC2Replay")))
    if not tasks:
        raise RuntimeError(f"No online replays found in {aa_dir} or {human_dir}")

    n_workers = workers or max(1, min(8, (os.cpu_count() or 2)))
    fights: list[dict[str, Any]] = []
    with concurrent.futures.ProcessPoolExecutor(max_workers=n_workers) as ex:
        for batch in ex.map(_extract_fights_from_replay, tasks, chunksize=8):
            fights.extend(batch)

    if len(fights) < 200:
        raise RuntimeError(f"Too few engagements extracted ({len(fights)})")

    # Build paired (P1 + P2) arrays grouped by replay
    n_f = len(fights)
    X1 = np.vstack([f["x1"] for f in fights])
    X2 = np.vstack([f["x2"] for f in fights])
    lt = np.asarray([f["log_trade"] for f in fights], dtype=np.float64)
    y_dec_mask = np.asarray([f["is_decisive"] for f in fights], dtype=bool)
    y1 = np.asarray([f["y_p1"] for f in fights], dtype=np.int32)
    groups = np.asarray([f["replay"] for f in fights])
    sources = np.asarray([f["source"] for f in fights])

    # 5-fold GroupKFold CV (evaluating antisymmetric predictions on P1 view to avoid double-counting)
    gkf = GroupKFold(n_splits=5)
    oof_p = np.zeros(n_f, dtype=np.float64)
    oof_lt = np.zeros(n_f, dtype=np.float64)

    clf_params = dict(
        max_iter=260,
        learning_rate=0.045,
        max_leaf_nodes=24,
        min_samples_leaf=80,
        l2_regularization=8.0,
        random_state=42,
    )
    reg_params = dict(
        max_iter=260,
        learning_rate=0.045,
        max_leaf_nodes=24,
        min_samples_leaf=80,
        l2_regularization=8.0,
        random_state=42,
    )

    for tr_idx, va_idx in gkf.split(X1, y1, groups):
        # Train classifier on decisive fights (both P1 & P2 views)
        tr_dec = tr_idx[y_dec_mask[tr_idx]]
        X_tr_c = np.vstack([X1[tr_dec], X2[tr_dec]])
        y_tr_c = np.concatenate([y1[tr_dec], 1 - y1[tr_dec]])
        clf = HistGradientBoostingClassifier(**clf_params)
        clf.fit(X_tr_c, y_tr_c)

        p_va_1 = clf.predict_proba(X1[va_idx])[:, 1]
        p_va_2 = clf.predict_proba(X2[va_idx])[:, 1]
        oof_p[va_idx] = 0.5 * (p_va_1 + (1.0 - p_va_2))

        # Train regressor on all fights (both P1 & P2 views)
        X_tr_r = np.vstack([X1[tr_idx], X2[tr_idx]])
        y_tr_r = np.concatenate([lt[tr_idx], -lt[tr_idx]])
        reg = HistGradientBoostingRegressor(**reg_params)
        reg.fit(X_tr_r, y_tr_r)

        lt_va_1 = reg.predict(X1[va_idx])
        lt_va_2 = reg.predict(X2[va_idx])
        oof_lt[va_idx] = 0.5 * (lt_va_1 - lt_va_2)

    # Compute CV metrics
    dec_y = y1[y_dec_mask]
    dec_p = oof_p[y_dec_mask]
    dec_src = sources[y_dec_mask]
    aa_mask = dec_src == "aa"
    hu_mask = dec_src == "human"

    metrics = {
        "n_replays": int(len(set(groups))),
        "n_fights_total": int(n_f),
        "n_fights_decisive": int(np.sum(y_dec_mask)),
        "overall_auc": round(float(roc_auc_score(dec_y, dec_p)), 4),
        "aa_auc": round(float(roc_auc_score(dec_y[aa_mask], dec_p[aa_mask])), 4) if np.any(aa_mask) else None,
        "human_auc": round(float(roc_auc_score(dec_y[hu_mask], dec_p[hu_mask])), 4) if np.any(hu_mask) else None,
        "overall_ece": round(_ece(dec_y, dec_p), 4),
        "overall_brier": round(float(brier_score_loss(dec_y, dec_p)), 4),
        "log_trade_r2": round(float(r2_score(lt, oof_lt)), 4),
        "log_trade_mae": round(float(mean_absolute_error(lt, oof_lt)), 4),
    }

    # Fit final models on 100% of online fights (both P1 & P2 views)
    X_all_c = np.vstack([X1[y_dec_mask], X2[y_dec_mask]])
    y_all_c = np.concatenate([y1[y_dec_mask], 1 - y1[y_dec_mask]])
    final_clf = HistGradientBoostingClassifier(**clf_params)
    final_clf.fit(X_all_c, y_all_c)

    X_all_r = np.vstack([X1, X2])
    y_all_r = np.concatenate([lt, -lt])
    final_reg = HistGradientBoostingRegressor(**reg_params)
    final_reg.fit(X_all_r, y_all_r)

    bundle = {
        "version": "combat_win_v1",
        "feature_keys": COMBAT_FEATURE_KEYS,
        "clf": final_clf,
        "reg": final_reg,
        "metrics": metrics,
    }
    joblib.dump(bundle, out_path, compress=3)
    global _MODEL_CACHE
    if out_path == MODEL_PATH:
        _MODEL_CACHE = bundle
    return metrics


def main() -> None:
    ap = argparse.ArgumentParser(description="Train & validate the Replay Combat Win Predictor")
    ap.add_argument("--aa-dir", type=str, default="/tmp/bench_replays/aa")
    ap.add_argument("--human-dir", type=str, default="/tmp/bench_replays/human")
    ap.add_argument("--out", type=str, default=str(MODEL_PATH))
    ap.add_argument("--workers", type=int, default=None)
    args = ap.parse_args()

    metrics = train_combat_model(
        Path(args.aa_dir),
        Path(args.human_dir),
        out_path=Path(args.out),
        workers=args.workers,
    )
    print(json.dumps(metrics, indent=2))


if __name__ == "__main__":
    main()
