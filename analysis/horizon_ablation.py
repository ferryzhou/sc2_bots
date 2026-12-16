"""Multi-Horizon & Timing-Spike Ablation for SC2 Macro Q(s, a) and FoW Policy.

Empirically tests two core design questions across all clean online replays:
  1. **Outcome Horizon (`60s` vs `90s` vs `120s` vs `180s` vs `terminal`):**
     - Measures `Q OOF R^2`, binary DR ATEs (`did_expand`, `did_tech`, `did_attack`),
       and 5-fold DR-OPE lift (`q_gated`, `q_macro_only`) across all 5 horizons to
       verify whether `90s` is optimal or if `120s` better captures slow macro payoffs.
  2. **SC2 Power-Spike Timing Windows (`key_spike_imminent_30s`, `key_spike_just_finished_60s`):**
     - Compares `ATTACK` DR value lift during a key power-spike window (Stim, Blink,
       Charge, ExtendedThermalLance, +1/+2 Weapons, Ling/Bane/Roach/Hydra Speed,
       or fresh splash/Medivac unit) vs non-spike windows.

Usage:
    python analysis/horizon_ablation.py \\
        --pool aa:/tmp/bench_replays/aa --pool human:/tmp/bench_replays/human \\
        --workers 4 --out-json /tmp/horizon_ablation.json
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

import fow_macro_policy as fmp
import fow_win_prob as fow
import macro_decision_eval as mde
import replay_features as rf
import win_prob_model as wpm

HORIZONS: tuple[int | None, ...] = (60, 90, 120, 180, None)  # None = terminal (won - v_now)
HORIZON_LABELS: dict[int | None, str] = {
    60: "60s",
    90: "90s",
    120: "120s",
    180: "180s",
    None: "terminal",
}


def _extract_multi_horizon_rows(args: tuple[str, str, int | None]) -> list[dict[str, Any]]:
    """Worker-safe extractor collecting t+60, t+90, t+120, t+180 and timing-spike flags."""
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
    if dur < 360:
        return []
    r1 = (ev["players"][1]["race"] or "?")[0].upper()
    r2 = (ev["players"][2]["race"] or "?")[0].upper()
    if r1 not in ("P", "T", "Z") or r2 not in ("P", "T", "Z"):
        return []

    max_t = min(dur, 1080)
    cutoffs = list(range(180, max_t + 1, 30))
    pairs = {t: rf.extract_pair_at(ev, t) for t in cutoffs}

    rows: list[dict[str, Any]] = []
    for t in cutoffs:
        if t + 30 not in pairs or t + 180 not in pairs:
            continue
        p_now = pairs[t]
        p_30 = pairs[t + 30]
        for pid in (1, 2):
            opp_pid = 3 - pid
            our_r = r1 if pid == 1 else r2
            opp_r = r2 if pid == 1 else r1
            s_now = p_now[f"p{pid}"]
            s_30 = p_30[f"p{pid}"]
            bin_a = mde.classify_binary_actions(ev, pid, t, s_now, s_30, window=30)
            act = (
                "EXPAND"
                if bin_a["did_expand"]
                else ("ADD_TECH" if bin_a["did_tech"] else ("ATTACK" if bin_a["did_attack"] else "BUILD_ARMY"))
            )
            intel = fow._combat_intel_at(ev, opp_pid, t)
            spikes = fmp.extract_timing_spikes(ev, pid, t)
            rows.append(
                {
                    "replay_id": Path(rp_str).name,
                    "pool": pool_label,
                    "pid": pid,
                    "race": our_r,
                    "opp_race": opp_r,
                    "t": t,
                    "won": 1 if winner == pid else 0,
                    "action": act,
                    **bin_a,
                    "army_val": float(s_now.get("army_val", 0.0)),
                    "spikes": spikes,
                    "snap_now": {
                        k: float(s_now.get(k, 0.0))
                        for k in set(fmp.FOW_MACRO_STATE_KEYS) | {"delta_army_60s", "delta_workers_60s"}
                    },
                    "fow_vec": fow.build_fow_vector(
                        s_now, t, opp_r, fow.FOW_COMBAT_KEYS, include_derived=True, combat_intel=intel
                    ),
                    "diff_now": p_now["diff"],
                    "ctx_now": p_now["context"],
                    "diff_60": pairs[t + 60]["diff"],
                    "ctx_60": pairs[t + 60]["context"],
                    "diff_90": pairs[t + 90]["diff"],
                    "ctx_90": pairs[t + 90]["context"],
                    "diff_120": pairs[t + 120]["diff"],
                    "ctx_120": pairs[t + 120]["context"],
                    "diff_180": pairs[t + 180]["diff"],
                    "ctx_180": pairs[t + 180]["context"],
                }
            )
    return rows


def run_ablation(pools: list[tuple[str, Path]], workers: int = 4) -> dict[str, Any]:
    """Run multi-horizon and power-spike timing ablation on shared decision rows."""
    tasks: list[tuple[str, str, int | None]] = []
    for label, pdir in pools:
        meta_w = fow._resolve_meta_winners(pdir)
        for rp in sorted(pdir.glob("*.SC2Replay")):
            parts = rp.stem.split("_")
            mid = parts[1] if len(parts) > 1 and parts[0] == "aa" else rp.stem
            tasks.append((label, str(rp), meta_w.get(mid)))

    rows: list[dict[str, Any]] = []
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for chunk in ex.map(_extract_multi_horizon_rows, tasks, chunksize=8):
            rows.extend(chunk)
    if not rows:
        raise RuntimeError("No valid rows extracted for horizon ablation.")

    pids = [r["pid"] for r in rows]
    v_now = np.asarray(
        wpm.predict_win_prob_batch([r["diff_now"] for r in rows], pids, [r["ctx_now"] for r in rows]),
        dtype=np.float64,
    )
    y_by_h: dict[str, np.ndarray] = {}
    for h in (60, 90, 120, 180):
        vh = np.asarray(
            wpm.predict_win_prob_batch([r[f"diff_{h}"] for r in rows], pids, [r[f"ctx_{h}"] for r in rows]),
            dtype=np.float64,
        )
        y_by_h[f"{h}s"] = vh - v_now
    won_arr = np.asarray([r["won"] for r in rows], dtype=np.float64)
    y_by_h["terminal"] = won_arr - v_now

    # Compute live V_fow batch
    fow_b = fow.load_fow_bundle()
    X_fow_v = np.asarray([r["fow_vec"] for r in rows], dtype=np.float32)
    p_gb = fow_b["model"].predict_proba(X_fow_v)[:, 1]
    if "logreg" in fow_b:
        w_gb = float(fow_b.get("gbdt_weight", 0.80))
        v_fow = w_gb * p_gb + (1.0 - w_gb) * fow_b["logreg"].predict_proba(X_fow_v)[:, 1]
    else:
        v_fow = p_gb

    X_state = np.asarray(
        [
            fmp.build_fow_macro_state(
                r["snap_now"],
                r["t"],
                r["opp_race"],
                float(vf),
                recent_upgrades_60s=r["spikes"]["recent_upgrades_60s"],
                key_spike_just_finished_60s=r["spikes"]["key_spike_just_finished_60s"],
                key_spike_imminent_30s=r["spikes"]["key_spike_imminent_30s"],
                splash_unit_spike_60s=r["spikes"]["splash_unit_spike_60s"],
            )
            for r, vf in zip(rows, v_fow)
        ],
        dtype=np.float32,
    )
    act_idx = np.asarray([fmp.ACTION_TO_IDX[r["action"]] for r in rows], dtype=np.int32)
    groups = np.asarray([r["replay_id"] for r in rows])
    army_arr = np.asarray([r["army_val"] for r in rows], dtype=np.float64)
    X_sa = np.column_stack([X_state, act_idx.astype(np.float32)])

    # Fit shared propensity model once across 5 folds
    gkf = GroupKFold(n_splits=5)
    splits = list(gkf.split(X_sa, act_idx, groups))
    prop_oof = np.zeros((len(rows), len(fmp.ACTIONS)), dtype=np.float64)
    for tr_i, va_i in splits:
        em = HistGradientBoostingClassifier(
            max_iter=150,
            learning_rate=0.05,
            max_leaf_nodes=24,
            min_samples_leaf=45,
            l2_regularization=2.0,
            random_state=42,
        )
        em.fit(X_state[tr_i], act_idx[tr_i])
        probs = em.predict_proba(X_state[va_i])
        for col_j, cls_id in enumerate(em.classes_):
            prop_oof[va_i, int(cls_id)] = probs[:, col_j]

    horizon_results: dict[str, Any] = {}
    psi_90: np.ndarray | None = None

    for h_label, y_target in y_by_h.items():
        cf_q = np.zeros((len(rows), len(fmp.ACTIONS)), dtype=np.float64)
        oof_q = np.zeros(len(rows), dtype=np.float64)
        for tr_i, va_i in splits:
            qm = HistGradientBoostingRegressor(
                max_iter=170,
                learning_rate=0.05,
                max_leaf_nodes=24,
                min_samples_leaf=45,
                l2_regularization=2.5,
                categorical_features=[X_sa.shape[1] - 1],
                random_state=42,
            )
            qm.fit(X_sa[tr_i], y_target[tr_i])
            oof_q[va_i] = qm.predict(X_sa[va_i])
            for a_i in range(len(fmp.ACTIONS)):
                Xc = X_sa[va_i].copy()
                Xc[:, -1] = float(a_i)
                cf_q[va_i, a_i] = qm.predict(Xc)

        psi_dr = mde.doubly_robust_scores(y_target, act_idx, cf_q, prop_oof, clip=mde.PROPENSITY_CLIP)
        if h_label == "90s":
            psi_90 = psi_dr

        r2 = float(
            1.0 - np.sum((y_target - oof_q) ** 2) / max(np.sum((y_target - np.mean(y_target)) ** 2), 1e-9)
        )
        dr_means = psi_dr.mean(axis=0)
        dr_ses = psi_dr.std(axis=0, ddof=1) / np.sqrt(len(rows))

        pi_all4 = np.argmax(cf_q, axis=1)
        macro_sub = cf_q[:, list(fmp.MACRO_ONLY_IDXS)]
        pi_macro = np.asarray([fmp.MACRO_ONLY_IDXS[j] for j in np.argmax(macro_sub, axis=1)], dtype=np.int32)
        pi_gated = np.where((army_arr >= 1500.0) & (v_fow >= 0.45), pi_all4, pi_macro)

        horizon_results[h_label] = {
            "q_oof_r2": round(r2, 4),
            "dr_action_means": {fmp.ACTIONS[i]: round(float(dr_means[i]), 4) for i in range(len(fmp.ACTIONS))},
            "dr_action_ses": {fmp.ACTIONS[i]: round(float(dr_ses[i]), 4) for i in range(len(fmp.ACTIONS))},
            "ope_q_gated": fmp.evaluate_policy_dr_ope(psi_dr, y_target, pi_gated),
            "ope_q_macro_only": fmp.evaluate_policy_dr_ope(psi_dr, y_target, pi_macro),
        }

    # Timing-spike breakdown on 90s DR pseudo-outcomes
    assert psi_90 is not None
    imm_arr = np.asarray([r["spikes"]["key_spike_imminent_30s"] > 0 for r in rows])
    fin_arr = np.asarray([r["spikes"]["key_spike_just_finished_60s"] > 0 for r in rows])
    spl_arr = np.asarray([r["spikes"]["splash_unit_spike_60s"] > 0 for r in rows])
    any_spike = imm_arr | fin_arr | spl_arr

    def _spike_slice(mask: np.ndarray) -> dict[str, Any]:
        nm = int(np.sum(mask))
        if nm < 30:
            return {"n": nm}
        m = psi_90[mask].mean(axis=0)
        se = psi_90[mask].std(axis=0, ddof=1) / np.sqrt(nm)
        return {
            "n": nm,
            "best_action_dr": fmp.ACTIONS[int(np.argmax(m))],
            "dr_delta_v90": {fmp.ACTIONS[i]: round(float(m[i]), 4) for i in range(len(fmp.ACTIONS))},
            "dr_se": {fmp.ACTIONS[i]: round(float(se[i]), 4) for i in range(len(fmp.ACTIONS))},
        }

    return {
        "n_replays": int(len(set(groups))),
        "n_decisions": int(len(rows)),
        "by_horizon": horizon_results,
        "timing_spike_windows_90s": {
            "key_upgrade_imminent_30s": _spike_slice(imm_arr),
            "key_upgrade_just_finished_60s": _spike_slice(fin_arr),
            "splash_unit_spike_60s": _spike_slice(spl_arr),
            "any_power_spike": _spike_slice(any_spike),
            "no_power_spike": _spike_slice(~any_spike),
        },
    }


def _parse_pool(spec: str) -> tuple[str, Path]:
    if ":" in spec:
        label, path = spec.split(":", 1)
        return label, Path(path)
    p = Path(spec)
    return p.name, p


def main() -> None:
    ap = argparse.ArgumentParser(description="Multi-horizon & SC2 power-spike timing ablation")
    ap.add_argument("--pool", action="append", required=True)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--out-json", type=str, default="")
    args = ap.parse_args()

    pools = [_parse_pool(s) for s in args.pool]
    rep = run_ablation(pools, workers=args.workers)
    if args.out_json:
        Path(args.out_json).write_text(json.dumps(rep, indent=2))
    print(json.dumps(rep, indent=2))


if __name__ == "__main__":
    main()
