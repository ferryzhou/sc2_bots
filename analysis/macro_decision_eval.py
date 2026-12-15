"""Propensity-Adjusted (Doubly Robust) Macro Decision Q(s, a) Study on online SC2 replays.

Extracts discrete macro decisions taken by players in 30-second windows
`[t, t + 30s)` across online replays (AI Arena + Human Pro) and estimates:
  1. Direct outcome model:  Q_hat(s, a) = E[Delta_V90 | s, a]
  2. Propensity model:      e_hat(a | s) = P(A = a | s)
  3. Doubly Robust (DR) estimator (Robins, Rotnitzky & Zhao 1994):
       psi_DR(i, a) = Q_hat(s_i, a) + 1[A_i == a] / clip(e_hat(a | s_i), 0.05)
                      * (Y_i - Q_hat(s_i, a))
     which de-biases observational selection effects (e.g., players choosing
     ATTACK more often when already ahead) and provides standard errors across
     game phases, state regimes, and directional matchups (PvT, PvP, PvZ, ...).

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
from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor
from sklearn.model_selection import GroupKFold

_ANALYSIS_DIR = str(Path(__file__).resolve().parent)
if _ANALYSIS_DIR not in sys.path:
    sys.path.insert(0, _ANALYSIS_DIR)

import replay_features as rf
import win_prob_model as wpm

ACTIONS: tuple[str, ...] = ("BUILD_ARMY", "EXPAND", "ADD_TECH", "ATTACK")
ACTION_TO_IDX: dict[str, int] = {a: i for i, a in enumerate(ACTIONS)}
PROPENSITY_CLIP: float = 0.05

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


def doubly_robust_scores(
    y: np.ndarray,
    act_idx: np.ndarray,
    q_cf: np.ndarray,
    propensities: np.ndarray,
    clip: float = PROPENSITY_CLIP,
) -> np.ndarray:
    """Compute per-sample Doubly Robust pseudo-outcomes psi_DR(i, a) of shape (N, K)."""
    n, k = q_cf.shape
    psi = q_cf.astype(np.float64).copy()
    e_clipped = np.clip(propensities.astype(np.float64), clip, 1.0)
    for a_i in range(k):
        mask = act_idx == a_i
        if np.any(mask):
            psi[mask, a_i] += (y[mask] - q_cf[mask, a_i]) / e_clipped[mask, a_i]
    return psi


def classify_binary_actions(
    ev: dict[str, Any],
    pid: int,
    t: int,
    snap_t: dict[str, Any],
    snap_next: dict[str, Any],
    window: int = 30,
) -> dict[str, int]:
    """Return independent binary macro action indicators in `[t, t + window)` (result-blind)."""
    t_end = t + window
    did_expand = 0
    did_tech = 0
    for u in ev["units"].values():
        u_pid, u_name, born_sec = u[0], u[1], u[2]
        if u_pid != pid or born_sec is None:
            continue
        if t <= born_sec < t_end:
            if u_name in TOWNHALL_NAMES:
                did_expand = 1
            elif u_name in TECH_STRUCTURE_NAMES:
                did_tech = 1

    killed_delta = float(snap_next.get("res_killed", 0.0)) - float(snap_t.get("res_killed", 0.0))
    lost_delta = float(snap_next.get("res_lost", 0.0)) - float(snap_t.get("res_lost", 0.0))
    combat_vol = killed_delta + lost_delta
    frontline = float(snap_next.get("frontline_pos_60s", 0.0))
    pressure = float(snap_next.get("enemy_base_pressure_60s", 0.0))
    did_attack = 1 if (combat_vol >= 400.0 and (frontline >= 0.52 or pressure > 0.0)) else 0
    return {"did_expand": did_expand, "did_tech": did_tech, "did_attack": did_attack}


def classify_macro_action(
    ev: dict[str, Any],
    pid: int,
    t: int,
    snap_t: dict[str, Any],
    snap_next: dict[str, Any],
    window: int = 30,
) -> str:
    """Classify dominant macro decision for `pid` in `[t, t + window)` (result-blind)."""
    b = classify_binary_actions(ev, pid, t, snap_t, snap_next, window=window)
    if b["did_expand"]:
        return "EXPAND"
    if b["did_tech"]:
        return "ADD_TECH"
    if b["did_attack"]:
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


def _race_code(race: str) -> str:
    r = (race or "?").upper()
    return r[0] if r else "?"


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
    r1 = _race_code(ev["players"][1]["race"])
    r2 = _race_code(ev["players"][2]["race"])
    if r1 not in ("P", "T", "Z") or r2 not in ("P", "T", "Z"):
        return []  # Skip custom-mod replays (e.g. SCBW)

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
            opp_pid = 3 - pid
            s_now = p_now[f"p{pid}"]
            s_30 = p_30[f"p{pid}"]
            bin_a = classify_binary_actions(ev, pid, t, s_now, s_30, window=30)
            act = (
                "EXPAND"
                if bin_a["did_expand"]
                else ("ADD_TECH" if bin_a["did_tech"] else ("ATTACK" if bin_a["did_attack"] else "BUILD_ARMY"))
            )
            army_v = float(s_now.get("army_val", 0.0))
            tech_v = float(s_now.get("tech_val", 0.0))
            tech_to_army = min(tech_v / max(army_v, 200.0), 10.0)
            bank_to_inc = min(float(s_now.get("bank", 0.0)) / max(float(s_now.get("income", 0.0)), 100.0), 10.0)
            recent_upg = float(
                sum(1 for sec, _ in ev["upgrades"][pid] if t - 60 <= sec <= t)
            )
            our_r = r1 if pid == 1 else r2
            opp_r = r2 if pid == 1 else r1
            state_vec = [float(s_now.get(k, 0.0)) for k in STATE_KEYS] + [
                float(t),
                tech_to_army,
                bank_to_inc,
                recent_upg,
                float(s_now.get("delta_army_60s", 0.0)),
                float(s_now.get("delta_workers_60s", 0.0)),
                1.0 if opp_r == "P" else 0.0,
                1.0 if opp_r == "T" else 0.0,
                1.0 if opp_r == "Z" else 0.0,
            ]
            rows.append(
                {
                    "replay_id": Path(rp_str).name,
                    "pool": pool_label,
                    "pid": pid,
                    "race": our_r,
                    "opp_race": opp_r,
                    "matchup": f"{our_r}v{opp_r}",
                    "t": t,
                    "won": 1 if winner == pid else 0,
                    "action": act,
                    **bin_a,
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
    """Run the Doubly Robust Macro Decision Q(s, a) study across online replay pools."""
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

    X_state = np.asarray([r["state_vec"] + [r["v_now"]] for r in rows], dtype=np.float32)
    act_idx = np.asarray([ACTION_TO_IDX[r["action"]] for r in rows], dtype=np.int32)
    y_dv = np.asarray([r["delta_v90"] for r in rows], dtype=np.float64)
    groups = np.asarray([r["replay_id"] for r in rows])

    X_sa = np.column_stack([X_state, act_idx.astype(np.float32)])
    gkf = GroupKFold(n_splits=5)
    oof_q = np.zeros(len(rows), dtype=np.float64)
    cf_q = np.zeros((len(rows), len(ACTIONS)), dtype=np.float64)
    prop_oof = np.zeros((len(rows), len(ACTIONS)), dtype=np.float64)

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

        e_model = HistGradientBoostingClassifier(
            max_iter=160,
            learning_rate=0.05,
            max_leaf_nodes=24,
            min_samples_leaf=40,
            l2_regularization=2.0,
            random_state=42,
        )
        e_model.fit(X_state[tr_idx], act_idx[tr_idx])
        probs = e_model.predict_proba(X_state[va_idx])
        # Align columns in case a fold misses a rare class
        for col_j, cls_id in enumerate(e_model.classes_):
            prop_oof[va_idx, int(cls_id)] = probs[:, col_j]

    psi_dr = doubly_robust_scores(y_dv, act_idx, cf_q, prop_oof, clip=PROPENSITY_CLIP)

    def _dr_summary(mask: np.ndarray) -> dict[str, Any]:
        n_m = int(np.sum(mask))
        if n_m < 40:
            return {"n": n_m}
        dr_means = psi_dr[mask].mean(axis=0)
        dr_ses = psi_dr[mask].std(axis=0, ddof=1) / np.sqrt(n_m)
        q_means = cf_q[mask].mean(axis=0)
        best_i = int(np.argmax(dr_means))
        return {
            "n": n_m,
            "best_action_dr": ACTIONS[best_i],
            "dr_delta_v90": {ACTIONS[i]: round(float(dr_means[i]), 4) for i in range(len(ACTIONS))},
            "dr_se": {ACTIONS[i]: round(float(dr_ses[i]), 4) for i in range(len(ACTIONS))},
            "direct_q_delta_v90": {ACTIONS[i]: round(float(q_means[i]), 4) for i in range(len(ACTIONS))},
        }

    t_arr = np.asarray([r["t"] for r in rows])
    ratio_arr = np.asarray([r["tech_to_army"] for r in rows])
    army_arr = np.asarray([r["army_val"] for r in rows])
    v_arr = np.asarray([r["v_now"] for r in rows])
    mu_arr = np.asarray([r["matchup"] for r in rows])
    pool_arr = np.asarray([r["pool"] for r in rows])

    matchup_keys = sorted(set(mu_arr))
    per_matchup = {mu: _dr_summary(mu_arr == mu) for mu in matchup_keys}
    per_matchup_mid_late = {
        mu: _dr_summary((mu_arr == mu) & (t_arr >= 330)) for mu in matchup_keys
    }

    # Independent binary DR treatments (eliminates priority-overlap distortion):
    # Each treatment T_k in {0, 1} controls for state X_state + the other two binary actions.
    bin_names = ("did_expand", "did_tech", "did_attack")
    bin_mat = np.column_stack([np.asarray([r[k] for r in rows], dtype=np.int32) for k in bin_names])
    binary_dr: dict[str, Any] = {}
    for k_idx, bname in enumerate(bin_names):
        treat = bin_mat[:, k_idx]
        other_cols = [j for j in range(len(bin_names)) if j != k_idx]
        X_ctrl = np.column_stack([X_state, bin_mat[:, other_cols].astype(np.float32)])
        X_tr_feat = np.column_stack([X_ctrl, treat.astype(np.float32)])
        q_bin = np.zeros((len(rows), 2), dtype=np.float64)
        e_bin = np.zeros((len(rows), 2), dtype=np.float64)
        for tr_i, va_i in gkf.split(X_tr_feat, y_dv, groups):
            qm = HistGradientBoostingRegressor(
                max_iter=160,
                learning_rate=0.05,
                max_leaf_nodes=24,
                min_samples_leaf=40,
                l2_regularization=2.0,
                categorical_features=[X_tr_feat.shape[1] - 1],
                random_state=42,
            )
            qm.fit(X_tr_feat[tr_i], y_dv[tr_i])
            for tv in (0, 1):
                Xc = X_tr_feat[va_i].copy()
                Xc[:, -1] = float(tv)
                q_bin[va_i, tv] = qm.predict(Xc)
            em = HistGradientBoostingClassifier(
                max_iter=140,
                learning_rate=0.05,
                max_leaf_nodes=24,
                min_samples_leaf=40,
                l2_regularization=2.0,
                random_state=42,
            )
            em.fit(X_ctrl[tr_i], treat[tr_i])
            e_bin[va_i] = em.predict_proba(X_ctrl[va_i])
        psi_b = doubly_robust_scores(y_dv, treat, q_bin, e_bin, clip=PROPENSITY_CLIP)
        tau = psi_b[:, 1] - psi_b[:, 0]

        def _ate_slice(m: np.ndarray) -> dict[str, Any]:
            nm = int(np.sum(m))
            if nm < 40:
                return {"n": nm}
            return {
                "n": nm,
                "treat_rate": round(float(np.mean(treat[m])), 4),
                "ate_delta_v90": round(float(np.mean(tau[m])), 4),
                "se": round(float(np.std(tau[m], ddof=1) / np.sqrt(nm)), 4),
            }

        binary_dr[bname] = {
            "all_states": _ate_slice(np.ones(len(rows), dtype=bool)),
            "ahead_v_ge_60": _ate_slice(v_arr >= 0.60),
            "even_40_60": _ate_slice((v_arr >= 0.40) & (v_arr < 0.60)),
            "behind_v_lt_40": _ate_slice(v_arr < 0.40),
            "low_army_lt_1500": _ate_slice((t_arr >= 360) & (army_arr < 1500.0)),
            "mid_army_1500_3500": _ate_slice(
                (t_arr >= 360) & (army_arr >= 1500.0) & (army_arr < 3500.0)
            ),
            "by_matchup_mid_late": {
                mu: _ate_slice((mu_arr == mu) & (t_arr >= 330)) for mu in matchup_keys
            },
        }

    report: dict[str, Any] = {
        "n_replays": int(len(set(groups))),
        "n_decisions": int(len(rows)),
        "propensity_clip": PROPENSITY_CLIP,
        "q_oof_r2": round(
            float(1.0 - np.sum((y_dv - oof_q) ** 2) / max(np.sum((y_dv - np.mean(y_dv)) ** 2), 1e-9)),
            4,
        ),
        "overall_empirical": _summarize_bucket(rows),
        "binary_dr_ate": binary_dr,
        "dr_regimes": {
            "all_states": _dr_summary(np.ones(len(rows), dtype=bool)),
            "early_3_5m": _dr_summary((t_arr >= 180) & (t_arr <= 300)),
            "mid_5_9m": _dr_summary((t_arr >= 330) & (t_arr <= 540)),
            "late_9_15m": _dr_summary(t_arr >= 570),
            "ahead_v_ge_60": _dr_summary(v_arr >= 0.60),
            "even_40_60": _dr_summary((v_arr >= 0.40) & (v_arr < 0.60)),
            "behind_v_lt_40": _dr_summary(v_arr < 0.40),
            "lean_tech_lt_0.6": _dr_summary(ratio_arr < 0.6),
            "balanced_0.6_1.1": _dr_summary((ratio_arr >= 0.6) & (ratio_arr < 1.1)),
            "tech_sprawl_ge_1.1": _dr_summary(ratio_arr >= 1.1),
            "low_army_lt_1500": _dr_summary((t_arr >= 360) & (army_arr < 1500.0)),
            "mid_army_1500_3500": _dr_summary(
                (t_arr >= 360) & (army_arr >= 1500.0) & (army_arr < 3500.0)
            ),
            "high_army_ge_3500": _dr_summary((t_arr >= 360) & (army_arr >= 3500.0)),
            "pool_aa": _dr_summary(pool_arr == "aa"),
            "pool_human": _dr_summary(pool_arr == "human"),
        },
        "per_matchup_dr": per_matchup,
        "per_matchup_mid_late_dr": per_matchup_mid_late,
    }
    return report


def _parse_pool(spec: str) -> tuple[str, Path]:
    if ":" in spec:
        label, path = spec.split(":", 1)
        return label, Path(path)
    p = Path(spec)
    return p.name, p


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Propensity-adjusted (Doubly Robust) Macro Decision Q(s, a) study"
    )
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
