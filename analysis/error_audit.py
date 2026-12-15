"""Per-Matchup Calibration & Confident-Error Audit for v5 and Fog-of-War (V_fow).

Evaluates both omniscient `v5` and live-observable `fow_v1` across online replays
(AI Arena + Human Pro) to:
  1. Audit per-matchup AUC, Brier score, and Expected Calibration Error (ECE)
     across PvP, PvT, PvZ, TvT, TvZ, ZvZ.
  2. Identify confident misses (`|y - p| > 0.70`) and classify each miss into
     actionable blind-spot categories:
       - `LATE_COLLAPSE_OR_THROW`: Win prob flipped >= 0.40 after t (real throw/comeback).
       - `FINAL_MINUTE_UPSET`:     Game ended within 90s of t despite confident wrong call.
       - `BASE_RACE_OR_SNIPE`:     >= 2 TownHalls died after t for the confident favorite.
       - `CLOAK_OR_HARASS_WIPE`:   Opponent cloak/burrow/raider units active or built after t.
       - `AIR_SWITCH_UNCONTESTED`: Opponent scaled >= 800 air army value after t.
       - `OTHER_UNCATEGORIZED`:    Residual model miss.

Usage:
    python analysis/error_audit.py \\
        --pool aa:/tmp/bench_replays/aa --pool human:/tmp/bench_replays/human \\
        --workers 4 --out-json /tmp/error_audit.json
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np
from sklearn.metrics import brier_score_loss, roc_auc_score

_ANALYSIS_DIR = str(Path(__file__).resolve().parent)
if _ANALYSIS_DIR not in sys.path:
    sys.path.insert(0, _ANALYSIS_DIR)

import fow_win_prob as fow
import replay_features as rf
import win_prob_model as wpm

CLOAK_HARASS_UNITS: frozenset[str] = frozenset(
    {
        "DarkTemplar",
        "Banshee",
        "Oracle",
        "WidowMine",
        "WidowMineBurrowed",
        "LurkerMP",
        "LurkerMPBurrowed",
        "Mutalisk",
    }
)
TOWNHALL_NAMES: frozenset[str] = frozenset(
    {"Nexus", "CommandCenter", "OrbitalCommand", "PlanetaryFortress", "Hatchery", "Lair", "Hive"}
)


def _sym_matchup(r1: str, r2: str) -> str:
    a, b = sorted([(r1 or "?")[0].upper(), (r2 or "?")[0].upper()])
    return f"{a}v{b}"


def _ece(y_true: np.ndarray, probs: np.ndarray, n_bins: int = 10) -> float:
    bins = np.linspace(0.0, 1.0, n_bins + 1)
    ece = 0.0
    n = len(y_true)
    for i in range(n_bins):
        mask = (probs >= bins[i]) & (probs < bins[i + 1] if i < n_bins - 1 else probs <= bins[i + 1])
        if np.any(mask):
            ece += (np.sum(mask) / n) * abs(float(np.mean(y_true[mask])) - float(np.mean(probs[mask])))
    return float(ece)


def _slice_metrics(y: np.ndarray, p: np.ndarray) -> dict[str, Any]:
    if len(y) < 10 or len(np.unique(y)) < 2:
        return {"n": int(len(y))}
    return {
        "n": int(len(y)),
        "auc": round(float(roc_auc_score(y, p)), 4),
        "brier": round(float(brier_score_loss(y, p)), 4),
        "ece": round(_ece(y, p), 4),
        "confident_miss_rate": round(float(np.mean(np.abs(y - p) > 0.70)), 4),
    }


def classify_confident_miss(
    *,
    t: int,
    dur: int,
    p_now: float,
    won: int,
    p_later_extreme: float,
    fav_bases_lost_after: int,
    underdog_cloak_after: int,
    underdog_air_val_end: float,
) -> str:
    """Categorize a confident miss (`|won - p_now| > 0.70`) into a concrete blind-spot bucket."""
    if dur - t <= 90:
        return "FINAL_MINUTE_UPSET"
    # Did the game genuinely swing across 50% later (throw / comeback)?
    if (p_now >= 0.70 and p_later_extreme <= 0.30) or (p_now <= 0.30 and p_later_extreme >= 0.70):
        if fav_bases_lost_after >= 2:
            return "BASE_RACE_OR_SNIPE"
        return "LATE_COLLAPSE_OR_THROW"
    if fav_bases_lost_after >= 2:
        return "BASE_RACE_OR_SNIPE"
    if underdog_cloak_after >= 2:
        return "CLOAK_OR_HARASS_WIPE"
    if underdog_air_val_end >= 800.0:
        return "AIR_SWITCH_UNCONTESTED"
    return "OTHER_UNCATEGORIZED"


def _extract_audit_rows(args: tuple[str, str, int | None]) -> list[dict[str, Any]]:
    """Worker-safe extractor for error audit (NO joblib/GBDT calls inside workers)."""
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

    r1 = (ev["players"][1]["race"] or "?")[0].upper()
    r2 = (ev["players"][2]["race"] or "?")[0].upper()
    if r1 not in ("P", "T", "Z") or r2 not in ("P", "T", "Z"):
        return []  # Skip custom-mod replays (e.g. SCBW)
    sym_mu = _sym_matchup(r1, r2)
    cutoffs = list(range(120, min(dur, 1080) + 1, 60))
    if not cutoffs:
        return []

    end_pair = rf.extract_pair_at(ev, dur)
    end_air = {1: float(end_pair["p1"].get("air_army_val", 0.0)), 2: float(end_pair["p2"].get("air_army_val", 0.0))}

    rows: list[dict[str, Any]] = []
    for t in cutoffs:
        pair = rf.extract_pair_at(ev, t)
        # Precompute post-t base deaths & cloak counts per pid
        bases_lost_after = {1: 0, 2: 0}
        cloak_after = {1: 0, 2: 0}
        for u in ev["units"].values():
            u_pid, u_name, born_s, died_s = u[0], u[1], u[2], u[3]
            if u_pid not in (1, 2):
                continue
            if u_name in TOWNHALL_NAMES and died_s is not None and died_s > t:
                bases_lost_after[u_pid] += 1
            if u_name in CLOAK_HARASS_UNITS and (died_s is None or died_s > t) and (born_s is None or born_s <= dur):
                cloak_after[u_pid] += 1

        # Score from P1 perspective (P2 is exact mirror for v5; include both for FoW)
        for pid in (1, 2):
            opp_pid = 3 - pid
            opp_race = r2 if pid == 1 else r1
            intel = fow._combat_intel_at(ev, opp_pid, t)
            rows.append(
                {
                    "replay_id": Path(rp_str).name,
                    "pool": pool_label,
                    "matchup": sym_mu,
                    "pid": pid,
                    "t": t,
                    "dur": dur,
                    "won": 1 if winner == pid else 0,
                    "bases_lost_after_self": bases_lost_after[pid],
                    "bases_lost_after_opp": bases_lost_after[opp_pid],
                    "cloak_after_self": cloak_after[pid],
                    "cloak_after_opp": cloak_after[opp_pid],
                    "end_air_self": end_air[pid],
                    "end_air_opp": end_air[opp_pid],
                    "diff": pair["diff"],
                    "context": pair["context"],
                    "fow_vec": fow.build_fow_vector(
                        pair[f"p{pid}"],
                        t,
                        opp_race,
                        fow.FOW_COMBAT_KEYS,
                        include_derived=True,
                        combat_intel=intel,
                    ),
                }
            )
    return rows


def run_error_audit(pools: list[tuple[str, Path]], workers: int = 4) -> dict[str, Any]:
    """Run per-matchup calibration & confident-error audit for v5 and V_fow."""
    tasks: list[tuple[str, str, int | None]] = []
    for label, pdir in pools:
        meta_w = fow._resolve_meta_winners(pdir)
        for rp in sorted(pdir.glob("*.SC2Replay")):
            parts = rp.stem.split("_")
            mid = parts[1] if len(parts) > 1 and parts[0] == "aa" else rp.stem
            tasks.append((label, str(rp), meta_w.get(mid)))

    rows: list[dict[str, Any]] = []
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for chunk in ex.map(_extract_audit_rows, tasks, chunksize=8):
            rows.extend(chunk)

    if not rows:
        raise RuntimeError("No valid replays parsed for error audit.")

    p_v5 = np.asarray(
        wpm.predict_win_prob_batch(
            [r["diff"] for r in rows],
            [r["pid"] for r in rows],
            [r["context"] for r in rows],
        ),
        dtype=np.float64,
    )
    fow_bundle = fow.load_fow_bundle()
    X_fow = np.asarray([r["fow_vec"] for r in rows], dtype=np.float32)
    p_fow = fow_bundle["model"].predict_proba(X_fow)[:, 1]

    y = np.asarray([r["won"] for r in rows], dtype=np.int32)
    mu_arr = np.asarray([r["matchup"] for r in rows])
    pool_arr = np.asarray([r["pool"] for r in rows])
    t_arr = np.asarray([r["t"] for r in rows])

    # Track later trajectory extremes per (replay_id, pid) to distinguish throws from static misses
    by_traj: dict[tuple[str, int], list[tuple[int, float]]] = {}
    for i, r in enumerate(rows):
        by_traj.setdefault((r["replay_id"], r["pid"]), []).append((r["t"], float(p_v5[i])))

    miss_cats: Counter[str] = Counter()
    miss_examples: list[dict[str, Any]] = []
    # Deduplicate to pid=1 for v5 confident-miss taxonomy (since P2 is exact mirror)
    for i, r in enumerate(rows):
        if r["pid"] != 1:
            continue
        err = abs(int(r["won"]) - float(p_v5[i]))
        if err <= 0.70:
            continue
        p_now = float(p_v5[i])
        later = [pv for tt, pv in by_traj[(r["replay_id"], 1)] if tt > r["t"]]
        if p_now >= 0.70:
            p_ext = min(later) if later else p_now
            fav_bases_lost = r["bases_lost_after_self"]
            underdog_cloak = r["cloak_after_opp"]
            underdog_air = r["end_air_opp"]
        else:
            p_ext = max(later) if later else p_now
            fav_bases_lost = r["bases_lost_after_opp"]
            underdog_cloak = r["cloak_after_self"]
            underdog_air = r["end_air_self"]

        cat = classify_confident_miss(
            t=r["t"],
            dur=r["dur"],
            p_now=p_now,
            won=r["won"],
            p_later_extreme=p_ext,
            fav_bases_lost_after=fav_bases_lost,
            underdog_cloak_after=underdog_cloak,
            underdog_air_val_end=underdog_air,
        )
        miss_cats[cat] += 1
        miss_examples.append(
            {
                "replay": r["replay_id"],
                "pool": r["pool"],
                "matchup": r["matchup"],
                "t_sec": r["t"],
                "dur_sec": r["dur"],
                "p_v5": round(p_now, 4),
                "p_fow": round(float(p_fow[i]), 4),
                "p1_won": int(r["won"]),
                "abs_err": round(err, 4),
                "category": cat,
            }
        )

    miss_examples.sort(key=lambda x: -x["abs_err"])
    # Keep top 12 distinct replays for clean reporting
    top_unique: list[dict[str, Any]] = []
    seen_rp: set[str] = set()
    for ex in miss_examples:
        if ex["replay"] not in seen_rp:
            seen_rp.add(ex["replay"])
            top_unique.append(ex)
        if len(top_unique) >= 12:
            break

    matchups = sorted(set(mu_arr))
    report: dict[str, Any] = {
        "n_replays": int(len(set(r["replay_id"] for r in rows))),
        "n_samples": int(len(rows)),
        "overall": {
            "v5": _slice_metrics(y, p_v5),
            "fow_v1": _slice_metrics(y, p_fow),
        },
        "by_matchup": {
            mu: {
                "v5": _slice_metrics(y[mu_arr == mu], p_v5[mu_arr == mu]),
                "fow_v1": _slice_metrics(y[mu_arr == mu], p_fow[mu_arr == mu]),
            }
            for mu in matchups
        },
        "by_phase": {
            "early_2_5m": {
                "v5": _slice_metrics(y[t_arr <= 300], p_v5[t_arr <= 300]),
                "fow_v1": _slice_metrics(y[t_arr <= 300], p_fow[t_arr <= 300]),
            },
            "mid_6_10m": {
                "v5": _slice_metrics(y[(t_arr >= 360) & (t_arr <= 600)], p_v5[(t_arr >= 360) & (t_arr <= 600)]),
                "fow_v1": _slice_metrics(y[(t_arr >= 360) & (t_arr <= 600)], p_fow[(t_arr >= 360) & (t_arr <= 600)]),
            },
            "late_11_18m": {
                "v5": _slice_metrics(y[t_arr >= 660], p_v5[t_arr >= 660]),
                "fow_v1": _slice_metrics(y[t_arr >= 660], p_fow[t_arr >= 660]),
            },
        },
        "by_pool": {
            pl: {
                "v5": _slice_metrics(y[pool_arr == pl], p_v5[pool_arr == pl]),
                "fow_v1": _slice_metrics(y[pool_arr == pl], p_fow[pool_arr == pl]),
            }
            for pl in sorted(set(pool_arr))
        },
        "v5_confident_miss_taxonomy": {
            "total_p1_misses_gt_0.70": int(sum(miss_cats.values())),
            "by_category": dict(miss_cats.most_common()),
        },
        "top_confident_misses": top_unique,
    }
    return report


def _parse_pool(spec: str) -> tuple[str, Path]:
    if ":" in spec:
        label, path = spec.split(":", 1)
        return label, Path(path)
    p = Path(spec)
    return p.name, p


def main() -> None:
    ap = argparse.ArgumentParser(description="Per-matchup calibration & confident-error audit")
    ap.add_argument("--pool", action="append", required=True, help="Replay dir or label:dir")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--out-json", type=str, default="")
    args = ap.parse_args()

    pools = [_parse_pool(s) for s in args.pool]
    rep = run_error_audit(pools, workers=args.workers)
    if args.out_json:
        Path(args.out_json).write_text(json.dumps(rep, indent=2))
    print(json.dumps(rep, indent=2))


if __name__ == "__main__":
    main()
