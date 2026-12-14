"""Macro Decision Q(s, a) Study on online SC2 replays.

Extracts discrete macro decisions taken by players in 30-second windows
`[t, t + 30s)` across online replays (AI Arena + Human Pro) and measures:
  - 90-second value lift:  Delta_V = V(s_{t+90}) - V(s_t)  (using frozen v5)
  - Excess win-rate lift:  P(win | s_t, a) - V(s_t)
  - State-conditioned Q(s, a) via HistGradientBoostingRegressor predicting
    V(s_{t+90}) from `(state, action)`, yielding counterfactual action
    comparisons across army size, tech-to-army ratio, base count, and phase.

Discrete Macro Actions (mutually exclusive priority):
  1. `EXPAND`:     Started a new TownHall (Nexus / CommandCenter / Hatchery)
                   in `[t, t + 30s)`.
  2. `ADD_TECH`:   Started a tech structure (RoboticsBay, TemplarArchive,
                   TwilightCouncil, DarkShrine, FleetBeacon, Stargate, Factory,
                   Starport, Armory, FusionCore, Spire, HydraliskDen,
                   InfestationPit, LurkerDenMP, UltraliskCavern, GreaterSpire,
                   Forge, EngineeringBay, EvolutionChamber, RoboticsFacility)
                   in `[t, t + 30s)` without expanding.
  3. `ATTACK`:     Engaged in offensive combat (`res_killed` increased by >= 400
                   resources in `[t, t + 30s)` with `frontline_pos_60s >= 0.50`
                   or `enemy_base_pressure_60s > 0`).
  4. `BUILD_ARMY`: Pure macro/army scaling (default when none of the above).

Usage:
    python analysis/macro_decision_eval.py \\
        --pool aa:/tmp/bench_replays/aa --pool human:/tmp/bench_replays/human \\
        --workers 4 --out-json /tmp/macro_q_study.json
"""

from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.model_selection import GroupKFold

_ANALYSIS_DIR = str(Path(__file__).resolve().parent)
if _ANALYSIS_DIR not in sys.path:
    sys.path.insert(0, _ANALYSIS_DIR)

import replay_features as rf
import win_prob_model as wpm

ACTIONS: tuple[str, ...] = ("BUILD_ARMY", "EXPAND", "ADD_TECH", "ATTACK")
ACTION_TO_IDX: dict[str, int] = {a: i for i, a in enumerate(ACTIONS)}

TOWNHALL_NAMES: frozenset[str] = frozenset(
    {"Nexus", "CommandCenter", "OrbitalCommand", "PlanetaryFortress", "Hatchery", "Lair", "Hive"}
)

TECH_STRUCTURE_NAMES: frozenset[str] = frozenset(
    {
        "RoboticsFacility",
        "RoboticsBay",
        "TwilightCouncil",
        "TemplarArchive",
        "DarkShrine",
        "Stargate",
        "FleetBeacon",
        "Forge",
        "Factory",
        "Starport",
        "Armory",
        "FusionCore",
        "GhostAcademy",
        "EngineeringBay",
        "Spire",
        "GreaterSpire",
        "HydraliskDen",
        "LurkerDenMP",
        "InfestationPit",
        "UltraliskCavern",
        "BanelingNest",
        "RoachWarren",
        "EvolutionChamber",
    }
)

STATE_KEYS: tuple[str, ...] = (
    "workers",
    "bases",
    "income",
    "bank",
    "sq",
    "army_val",
    "army_supply",
    "tech_val",
    "upgrades",
    "supply_block_frac",
    "prod_buildings",
    "res_killed",
    "res_lost",
    "trade_eff",
    "is_protoss",
    "is_terran",
    "is_zerg",
)


def classify_macro_action(
    ev: dict[str, Any],
    pid: int,
    t: int,
    snap_t: dict[str, Any],
    snap_next: dict[str, Any],
    window: int = 30,
) -> str:
    """Classify dominant macro decision for `pid` in `[t, t + window)`."""
    t_end = t + window
    started_expand = False
    started_tech = False
    for u in ev["units"].values():
        u_pid, u_name, born_sec = u[0], u[1], u[2]
        if u_pid != pid or born_sec is None:
            continue
        if t <= born_sec < t_end:
            if u_name in TOWNHALL_NAMES:
                started_expand = True
            elif u_name in TECH_STRUCTURE_NAMES:
                started_tech = True

    if started_expand:
        return "EXPAND"
    if started_tech:
        return "ADD_TECH"

    killed_delta = float(snap_next.get("res_killed", 0.0)) - float(snap_t.get("res_killed", 0.0))
    lost_delta = float(snap_next.get("res_lost", 0.0)) - float(snap_t.get("res_lost", 0.0))
    combat_vol = killed_delta + lost_delta
    frontline = float(snap_next.get("frontline_pos_60s", 0.0))
    pressure = float(snap_next.get("enemy_base_pressure_60s", 0.0))
    # Strictly result-blind offensive engagement: total combat volume >= 400 on enemy half of map
    if combat_vol >= 400.0 and (frontline >= 0.52 or pressure > 0.0):
        return "ATTACK"
    return "BUILD_ARMY"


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


def _extract_decision_rows(args: tuple[str, str, int | None]) -> list[dict[str, Any]]:
    """Worker-safe extractor (NO joblib/GBDT calls inside forked workers)."""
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
    if dur < 300:
        return []

    # Precompute snapshots at every 30s up to min(dur, 1020)
    max_t = min(dur, 1020)
    cutoffs = list(range(180, max_t + 1, 30))
    pairs = {t: rf.extract_pair_at(ev, t) for t in cutoffs}

    rows: list[dict[str, Any]] = []
    for t in cutoffs:
        t30 = t + 30
        t90 = t + 90
        if t30 not in pairs or t90 not in pairs:
            continue
        p_now = pairs[t]
        p_30 = pairs[t30]
        p_90 = pairs[t90]
        for pid in (1, 2):
            s_now = p_now[f"p{pid}"]
            s_30 = p_30[f"p{pid}"]
            act = classify_macro_action(ev, pid, t, s_now, s_30, window=30)
            army_v = float(s_now.get("army_val", 0.0))
            tech_v = float(s_now.get("tech_val", 0.0))
            tech_to_army = tech_v / max(army_v, 200.0)
            state_vec = [float(s_now.get(k, 0.0)) for k in STATE_KEYS] + [
                float(t),
                tech_to_army,
            ]
            rows.append(
                {
                    "replay_id": Path(rp_str).name,
                    "pool": pool_label,
                    "pid": pid,
                    "race": ev["players"][pid]["race"],
                    "t": t,
                    "won": 1 if winner == pid else 0,
                    "action": act,
                    "army_val": army_v,
                    "tech_val": tech_v,
                    "tech_to_army": tech_to_army,
                    "bases": float(s_now.get("bases", 1.0)),
                    "workers": float(s_now.get("workers", 0.0)),
                    "state_vec": state_vec,
                    "diff_now": p_now["diff"],
                    "ctx_now": p_now["context"],
                    "diff_90": p_90["diff"],
                    "ctx_90": p_90["context"],
                }
            )
    return rows


def _summarize_bucket(rows: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for act in ACTIONS:
        sub = [r for r in rows if r["action"] == act]
        if len(sub) < 15:
            continue
        dv = [r["delta_v90"] for r in sub]
        wlift = [r["won"] - r["v_now"] for r in sub]
        out[act] = {
            "n": len(sub),
            "mean_v_now": round(float(np.mean([r["v_now"] for r in sub])), 4),
            "mean_delta_v90": round(float(np.mean(dv)), 4),
            "mean_wr_lift": round(float(np.mean(wlift)), 4),
            "win_rate": round(float(np.mean([r["won"] for r in sub])), 4),
        }
    return out


def run_study(pools: list[tuple[str, Path]], workers: int = 4) -> dict[str, Any]:
    """Run the full Macro Decision Q(s, a) study across online replay pools."""
    tasks: list[tuple[str, str, int | None]] = []
    for label, pdir in pools:
        meta_w = _resolve_meta_winners(pdir)
        for rp in sorted(pdir.glob("*.SC2Replay")):
            parts = rp.stem.split("_")
            mid = parts[1] if len(parts) > 1 and parts[0] == "aa" else rp.stem
            tasks.append((label, str(rp), meta_w.get(mid)))

    rows: list[dict[str, Any]] = []
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for chunk in ex.map(_extract_decision_rows, tasks, chunksize=8):
            rows.extend(chunk)

    if not rows:
        raise RuntimeError("No decision rows extracted.")

    # Score V(s_t) and V(s_{t+90}) in main process via vectorized batch scorer
    v_now_all = wpm.predict_win_prob_batch(
        [r["diff_now"] for r in rows],
        [r["pid"] for r in rows],
        [r["ctx_now"] for r in rows],
    )
    v_90_all = wpm.predict_win_prob_batch(
        [r["diff_90"] for r in rows],
        [r["pid"] for r in rows],
        [r["ctx_90"] for r in rows],
    )
    for r, v_now, v_90 in zip(rows, v_now_all, v_90_all):
        r["v_now"] = float(v_now)
        r["v_90"] = float(v_90)
        r["delta_v90"] = float(v_90) - float(v_now)
        del r["diff_now"], r["ctx_now"], r["diff_90"], r["ctx_90"]

    # Fit state-conditioned Q(s, a) -> E[Delta_V90 | s, a] via 5-fold GroupKFold
    X_state = np.asarray([r["state_vec"] + [r["v_now"]] for r in rows], dtype=np.float32)
    act_idx = np.asarray([ACTION_TO_IDX[r["action"]] for r in rows], dtype=np.int32)
    y_dv = np.asarray([r["delta_v90"] for r in rows], dtype=np.float32)
    groups = np.asarray([r["replay_id"] for r in rows])

    X_sa = np.column_stack([X_state, act_idx.astype(np.float32)])
    gkf = GroupKFold(n_splits=5)
    oof_q = np.zeros(len(rows), dtype=np.float64)
    # Counterfactual Q(s, a') matrix for all 4 actions on held-out folds
    cf_q = np.zeros((len(rows), len(ACTIONS)), dtype=np.float64)

    for tr_idx, va_idx in gkf.split(X_sa, y_dv, groups):
        q_model = HistGradientBoostingRegressor(
            max_iter=180,
            learning_rate=0.05,
            max_leaf_nodes=24,
            min_samples_leaf=40,
            l2_regularization=2.0,
            categorical_features=[X_sa.shape[1] - 1],
            random_state=42,
        )
        q_model.fit(X_sa[tr_idx], y_dv[tr_idx])
        oof_q[va_idx] = q_model.predict(X_sa[va_idx])
        for a_i in range(len(ACTIONS)):
            X_cf = X_sa[va_idx].copy()
            X_cf[:, -1] = float(a_i)
            cf_q[va_idx, a_i] = q_model.predict(X_cf)

    # Counterfactual action advantage by state regimes
    def _cf_summary(mask: np.ndarray) -> dict[str, Any]:
        if int(np.sum(mask)) < 30:
            return {"n": int(np.sum(mask))}
        means = cf_q[mask].mean(axis=0)
        best_i = int(np.argmax(means))
        return {
            "n": int(np.sum(mask)),
            "best_action": ACTIONS[best_i],
            "q_delta_v90": {ACTIONS[i]: round(float(means[i]), 4) for i in range(len(ACTIONS))},
        }

    t_arr = np.asarray([r["t"] for r in rows])
    ratio_arr = np.asarray([r["tech_to_army"] for r in rows])
    army_arr = np.asarray([r["army_val"] for r in rows])
    v_arr = np.asarray([r["v_now"] for r in rows])
    race_arr = np.asarray([r["race"] for r in rows])
    pool_arr = np.asarray([r["pool"] for r in rows])

    report: dict[str, Any] = {
        "n_replays": int(len(set(groups))),
        "n_decisions": int(len(rows)),
        "q_oof_r2": round(
            float(1.0 - np.sum((y_dv - oof_q) ** 2) / max(np.sum((y_dv - np.mean(y_dv)) ** 2), 1e-9)),
            4,
        ),
        "overall_empirical": _summarize_bucket(rows),
        "by_phase_empirical": {
            "early_3_5m": _summarize_bucket([r for r in rows if 180 <= r["t"] <= 300]),
            "mid_5_9m": _summarize_bucket([r for r in rows if 330 <= r["t"] <= 540]),
            "late_9_15m": _summarize_bucket([r for r in rows if r["t"] >= 570]),
        },
        "by_tech_to_army_empirical": {
            "lean_tech_lt_0.6": _summarize_bucket([r for r in rows if r["tech_to_army"] < 0.6]),
            "balanced_0.6_1.1": _summarize_bucket(
                [r for r in rows if 0.6 <= r["tech_to_army"] < 1.1]
            ),
            "tech_sprawl_ge_1.1": _summarize_bucket([r for r in rows if r["tech_to_army"] >= 1.1]),
        },
        "counterfactual_q_regimes": {
            "all_states": _cf_summary(np.ones(len(rows), dtype=bool)),
            "early_3_5m": _cf_summary((t_arr >= 180) & (t_arr <= 300)),
            "mid_5_9m": _cf_summary((t_arr >= 330) & (t_arr <= 540)),
            "late_9_15m": _cf_summary(t_arr >= 570),
            "ahead_v_ge_60": _cf_summary(v_arr >= 0.60),
            "even_40_60": _cf_summary((v_arr >= 0.40) & (v_arr < 0.60)),
            "behind_v_lt_40": _cf_summary(v_arr < 0.40),
            "lean_tech_lt_0.6": _cf_summary(ratio_arr < 0.6),
            "balanced_0.6_1.1": _cf_summary((ratio_arr >= 0.6) & (ratio_arr < 1.1)),
            "tech_sprawl_ge_1.1": _cf_summary(ratio_arr >= 1.1),
            "low_army_lt_1500": _cf_summary((t_arr >= 360) & (army_arr < 1500.0)),
            "mid_army_1500_3500": _cf_summary(
                (t_arr >= 360) & (army_arr >= 1500.0) & (army_arr < 3500.0)
            ),
            "high_army_ge_3500": _cf_summary((t_arr >= 360) & (army_arr >= 3500.0)),
            "protoss_mid_late": _cf_summary((race_arr == "P") & (t_arr >= 330)),
            "pool_aa": _cf_summary(pool_arr == "aa"),
            "pool_human": _cf_summary(pool_arr == "human"),
        },
    }
    return report


def _parse_pool(spec: str) -> tuple[str, Path]:
    if ":" in spec:
        label, path = spec.split(":", 1)
        return label, Path(path)
    p = Path(spec)
    return p.name, p


def main() -> None:
    ap = argparse.ArgumentParser(description="Macro Decision Q(s, a) study on online SC2 replays")
    ap.add_argument("--pool", action="append", required=True, help="Replay dir or label:dir")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--out-json", type=str, default="")
    args = ap.parse_args()

    pools = [_parse_pool(s) for s in args.pool]
    rep = run_study(pools, workers=args.workers)
    if args.out_json:
        Path(args.out_json).write_text(json.dumps(rep, indent=2))
    print(json.dumps(rep, indent=2))


if __name__ == "__main__":
    main()
