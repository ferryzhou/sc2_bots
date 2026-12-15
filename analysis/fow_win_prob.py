"""Fog-of-War (partial-observability) SC2 win-probability model and benchmark.

Evaluates how much predictive accuracy (AUC, Brier, ECE) survives when removing
omniscient opponent economy/tech/army diffs and keeping ONLY features a live bot
can observe under fog of war:
  1. `self_only`:        Our own economy, army, tech, losses, drawdowns, clock, matchup.
  2. `self_plus_combat`: `self_only` + combat-visible kill/trade & frontline geometry
                         (units your bot kills or fights are observed in real time).
  3. `omniscient_v5`:    Full P1-P2 diff v5 model (upper-bound oracle).

Usage:
    python analysis/fow_win_prob.py --benchmark \\
        --pool aa:/tmp/bench_replays/aa --pool human:/tmp/bench_replays/human \\
        --save-model --out-json /tmp/fow_benchmark.json
"""

from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

import joblib
import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import brier_score_loss, roc_auc_score
from sklearn.model_selection import GroupKFold

_ANALYSIS_DIR = str(Path(__file__).resolve().parent)
if _ANALYSIS_DIR not in sys.path:
    sys.path.insert(0, _ANALYSIS_DIR)

import replay_features as rf
import win_prob_model as wpm

FOW_GBDT_PATH = Path(__file__).resolve().parent / "fow_win_prob_gbdt.joblib"
_CACHED_FOW_BUNDLE: dict[str, Any] | None = None

FOW_SELF_KEYS: tuple[str, ...] = (
    "workers",
    "bases",
    "income",
    "mined",
    "eco_val",
    "in_prog_eco",
    "bank",
    "avg_bank",
    "sq",
    "prod_buildings",
    "in_prog_army",
    "supply_block_frac",
    "supply_overbuild_frac",
    "prod_idle_sec",
    "food_used",
    "food_made",
    "active_army",
    "army_val",
    "army_made",
    "army_share",
    "army_supply",
    "army_supply_frac",
    "net_worth",
    "total_wealth",
    "tech_val",
    "upgrades",
    "combat_upgrades",
    "splash_val",
    "air_army_val",
    "anti_air_val",
    "army_lost",
    "res_lost",
    "workers_lost",
    "bases_lost",
    "lost_eco",
    "lost_tech",
    "recent_lost_60s",
    "delta_workers_60s",
    "delta_income_60s",
    "delta_army_60s",
    "delta_army_120s",
    "delta_net_worth_60s",
    "delta_supply_60s",
    "worker_drawdown",
    "army_drawdown",
    "supply_drawdown",
    "home_deaths_60s",
    "is_protoss",
    "is_terran",
    "is_zerg",
)

FOW_COMBAT_EXTRA_KEYS: tuple[str, ...] = (
    "res_killed",
    "killed_eco",
    "trade_eff",
    "army_trade_eng",
    "total_trade_eff",
    "eco_trade_eff",
    "recent_trade_60s",
    "recent_army_trade_60s",
    "recent_eco_trade_60s",
    "frontline_pos_60s",
    "frontline_pos_all",
    "enemy_base_pressure_60s",
    "retention_ratio",
)

FOW_COMBAT_KEYS: tuple[str, ...] = FOW_SELF_KEYS + FOW_COMBAT_EXTRA_KEYS
META_KEYS: tuple[str, ...] = (
    "game_time_sec",
    "opp_is_protoss",
    "opp_is_terran",
    "opp_is_zerg",
)


def _opp_race_flags(opp_race: str) -> tuple[float, float, float]:
    r = (opp_race or "").upper()
    return (
        1.0 if r.startswith("P") else 0.0,
        1.0 if r.startswith("T") else 0.0,
        1.0 if r.startswith("Z") else 0.0,
    )


def build_fow_vector(
    snap: dict[str, Any],
    time_sec: float,
    opp_race: str,
    keys: tuple[str, ...] = FOW_COMBAT_KEYS,
) -> list[float]:
    """Convert a single-player snapshot + clock + opponent race into a flat feature vector."""
    opp_p, opp_t, opp_z = _opp_race_flags(opp_race)
    vec = [float(snap.get(k, 0.0)) for k in keys]
    vec.extend([float(time_sec), opp_p, opp_t, opp_z])
    return vec


def _resolve_meta_winners(pdir: Path) -> dict[str, int]:
    """Load winner_pid overrides from aa_meta.json if present (AI Arena replays strip winners)."""
    meta_path = pdir / "aa_meta.json"
    if not meta_path.exists():
        return {}
    raw = json.loads(meta_path.read_text())
    out: dict[str, int] = {}
    for mid, info in raw.items():
        t = info.get("type", "")
        if t == "Player1Win":
            out[str(mid)] = 1
        elif t == "Player2Win":
            out[str(mid)] = 2
    return out


def _extract_replay_rows(args: tuple[str, str, int | None]) -> list[dict[str, Any]]:
    """Worker-safe replay parser (NO joblib/GBDT calls inside forked workers)."""
    pool_label, rp_str, winner_override = args
    ev = rf.load_replay_events(rp_str)
    if not ev:
        return []
    winner = ev.get("winner_pid")
    if winner not in (1, 2):
        winner = winner_override
    if winner not in (1, 2):
        return []
    dur = int(ev["length"])
    if dur < 180:
        return []

    rows: list[dict[str, Any]] = []
    cutoffs = list(range(120, min(dur, 1080) + 1, 60))
    for t in cutoffs:
        pair = rf.extract_pair_at(ev, t)
        ctx = pair["context"]
        diff = pair["diff"]
        for pid in (1, 2):
            opp_pid = 3 - pid
            snap = pair[f"p{pid}"]
            opp_race = ev["players"][opp_pid]["race"]
            rows.append(
                {
                    "replay_id": Path(rp_str).name,
                    "pool": pool_label,
                    "t": t,
                    "pid": pid,
                    "won": 1 if winner == pid else 0,
                    "self_vec": build_fow_vector(snap, t, opp_race, FOW_SELF_KEYS),
                    "combat_vec": build_fow_vector(snap, t, opp_race, FOW_COMBAT_KEYS),
                    "diff": diff,
                    "context": ctx,
                }
            )
    return rows


def _ece(y_true: np.ndarray, probs: np.ndarray, n_bins: int = 10) -> float:
    bins = np.linspace(0.0, 1.0, n_bins + 1)
    ece = 0.0
    n = len(y_true)
    for i in range(n_bins):
        mask = (probs >= bins[i]) & (probs < bins[i + 1] if i < n_bins - 1 else probs <= bins[i + 1])
        if np.any(mask):
            ece += (np.sum(mask) / n) * abs(float(np.mean(y_true[mask])) - float(np.mean(probs[mask])))
    return float(ece)


def _metrics_slice(y: np.ndarray, p: np.ndarray) -> dict[str, float]:
    if len(y) < 10 or len(np.unique(y)) < 2:
        return {"n": int(len(y)), "auc": float("nan"), "brier": float("nan"), "ece": float("nan")}
    return {
        "n": int(len(y)),
        "auc": round(float(roc_auc_score(y, p)), 4),
        "brier": round(float(brier_score_loss(y, p)), 4),
        "ece": round(_ece(y, p), 4),
    }


def _make_gbdt() -> HistGradientBoostingClassifier:
    return HistGradientBoostingClassifier(
        max_iter=220,
        learning_rate=0.05,
        max_leaf_nodes=24,
        min_samples_leaf=40,
        l2_regularization=1.5,
        random_state=42,
    )


def run_benchmark(
    pools: list[tuple[str, Path]],
    workers: int = 4,
    save_model: bool = False,
) -> dict[str, Any]:
    """Run 5-fold GroupKFold Fog-of-War benchmark vs omniscient v5."""
    tasks: list[tuple[str, str, int | None]] = []
    for label, pdir in pools:
        meta_w = _resolve_meta_winners(pdir)
        for rp in sorted(pdir.glob("*.SC2Replay")):
            parts = rp.stem.split("_")
            mid = parts[1] if len(parts) > 1 and parts[0] == "aa" else rp.stem
            tasks.append((label, str(rp), meta_w.get(mid)))

    all_rows: list[dict[str, Any]] = []
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for chunk in ex.map(_extract_replay_rows, tasks, chunksize=8):
            all_rows.extend(chunk)

    if not all_rows:
        raise RuntimeError("No valid replays parsed for FoW benchmark.")

    X_self = np.asarray([r["self_vec"] for r in all_rows], dtype=np.float32)
    X_combat = np.asarray([r["combat_vec"] for r in all_rows], dtype=np.float32)
    y = np.asarray([r["won"] for r in all_rows], dtype=np.int32)
    groups = np.asarray([r["replay_id"] for r in all_rows])
    times = np.asarray([r["t"] for r in all_rows], dtype=np.int32)
    pool_arr = np.asarray([r["pool"] for r in all_rows])

    # Score omniscient v5 in main process via vectorized batch scorer
    p_omni = np.asarray(
        wpm.predict_win_prob_batch(
            [r["diff"] for r in all_rows],
            [r["pid"] for r in all_rows],
            [r["context"] for r in all_rows],
        ),
        dtype=np.float64,
    )

    gkf = GroupKFold(n_splits=5)
    oof_self = np.zeros(len(y), dtype=np.float64)
    oof_combat = np.zeros(len(y), dtype=np.float64)
    for tr_idx, va_idx in gkf.split(X_self, y, groups):
        m_s = _make_gbdt()
        m_s.fit(X_self[tr_idx], y[tr_idx])
        oof_self[va_idx] = m_s.predict_proba(X_self[va_idx])[:, 1]

        m_c = _make_gbdt()
        m_c.fit(X_combat[tr_idx], y[tr_idx])
        oof_combat[va_idx] = m_c.predict_proba(X_combat[va_idx])[:, 1]

    if save_model:
        final_model = _make_gbdt()
        final_model.fit(X_combat, y)
        bundle = {
            "version": "fow_v1",
            "feature_keys": list(FOW_COMBAT_KEYS) + list(META_KEYS),
            "model": final_model,
            "n_replays": int(len(set(groups))),
            "n_rows": int(len(y)),
            "oof_auc": round(float(roc_auc_score(y, oof_combat)), 4),
        }
        joblib.dump(bundle, FOW_GBDT_PATH, compress=3)

    phases = {
        "overall": np.ones(len(y), dtype=bool),
        "early_2_5m": (times >= 120) & (times <= 300),
        "mid_6_10m": (times >= 360) & (times <= 600),
        "late_11_18m": times >= 660,
    }
    for pname in sorted(set(pool_arr)):
        phases[f"pool_{pname}"] = pool_arr == pname

    report: dict[str, Any] = {
        "n_replays": int(len(set(groups))),
        "n_samples": int(len(y)),
        "models": {},
    }
    for name, preds in (
        ("self_only", oof_self),
        ("self_plus_combat", oof_combat),
        ("omniscient_v5", p_omni),
    ):
        report["models"][name] = {
            sl: _metrics_slice(y[mask], preds[mask]) for sl, mask in phases.items()
        }
    return report


def load_fow_bundle() -> dict[str, Any]:
    """Load the saved Fog-of-War GBDT bundle from disk (cached)."""
    global _CACHED_FOW_BUNDLE
    if _CACHED_FOW_BUNDLE is None:
        if not FOW_GBDT_PATH.exists():
            raise FileNotFoundError(
                f"Fog-of-War model not found at {FOW_GBDT_PATH}. Train with --save-model."
            )
        _CACHED_FOW_BUNDLE = joblib.load(FOW_GBDT_PATH)
    return _CACHED_FOW_BUNDLE


def predict_fow_win_prob(
    snap: dict[str, Any],
    time_sec: float,
    opp_race: str,
    bundle: dict[str, Any] | None = None,
) -> float:
    """Predict live win probability from strictly fog-of-war observable features."""
    b = bundle if bundle is not None else load_fow_bundle()
    vec = np.asarray([build_fow_vector(snap, time_sec, opp_race, FOW_COMBAT_KEYS)], dtype=np.float32)
    return float(b["model"].predict_proba(vec)[0, 1])


def _parse_pool(spec: str) -> tuple[str, Path]:
    if ":" in spec:
        label, path = spec.split(":", 1)
        return label, Path(path)
    p = Path(spec)
    return p.name, p


def main() -> None:
    ap = argparse.ArgumentParser(description="Fog-of-War SC2 win-probability benchmark & trainer")
    ap.add_argument("--pool", action="append", required=True, help="Replay dir or label:dir")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--save-model", action="store_true", help="Save trained FoW model to joblib")
    ap.add_argument("--out-json", type=str, default="")
    args = ap.parse_args()

    pools = [_parse_pool(s) for s in args.pool]
    rep = run_benchmark(pools, workers=args.workers, save_model=args.save_model)
    if args.out_json:
        Path(args.out_json).write_text(json.dumps(rep, indent=2))
    print(json.dumps(rep, indent=2))


if __name__ == "__main__":
    main()
