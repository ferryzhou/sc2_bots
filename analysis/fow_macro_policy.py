"""Live-Ready Fog-of-War Macro Policy (`fow_macro_q.joblib`) & DR Offline Policy Evaluation.

Trains a 100% live-observable macro action-value model Q_fow(s_fow, a) -> E[Delta_V90 | s_fow, a]
using ONLY Fog-of-War observable features (self state + combat kills/frontline + live V_fow;
zero omniscient opponent features at inference time), supervised offline by omniscient v5
90-second value shifts Delta_V90 = V_v5(s_{t+90}) - V_v5(s_t).

Evaluates candidate policies via 5-fold GroupKFold Doubly Robust Offline Policy Evaluation (DR-OPE):
    V_DR(pi) = mean_i [ psi_DR(i, pi(s_fow_i)) ]
    Lift_DR(pi vs behavior) = mean_i [ psi_DR(i, pi(s_fow_i)) - Y_i ] +/- SE

Candidate policies benchmarked:
  - `behavior`:        Actual ladder players' observed choices (baseline).
  - `q_all4`:          argmax over all 4 actions {BUILD_ARMY, EXPAND, ADD_TECH, ATTACK}.
  - `q_gated`:         Allows ATTACK only when army_val >= 1500 and v_fow >= 0.45;
                       otherwise picks best of {BUILD_ARMY, EXPAND, ADD_TECH}.
  - `q_macro_only`:    Conservative pure-macro director over {BUILD_ARMY, EXPAND, ADD_TECH}
                       (leaves ATTACK to tactical combat-sim).

Usage:
    python analysis/fow_macro_policy.py \\
        --pool aa:/tmp/bench_replays/aa --pool human:/tmp/bench_replays/human \\
        --workers 4 --save-model --out-json /tmp/fow_macro_ope.json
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
from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor
from sklearn.model_selection import GroupKFold

_ANALYSIS_DIR = str(Path(__file__).resolve().parent)
if _ANALYSIS_DIR not in sys.path:
    sys.path.insert(0, _ANALYSIS_DIR)

import fow_win_prob as fow
import macro_decision_eval as mde
import replay_features as rf
import win_prob_model as wpm

FOW_MACRO_Q_PATH = Path(__file__).resolve().parent / "fow_macro_q.joblib"
_CACHED_MACRO_BUNDLE: dict[str, Any] | None = None

ACTIONS = mde.ACTIONS
ACTION_TO_IDX = mde.ACTION_TO_IDX
MACRO_ONLY_IDXS: tuple[int, ...] = (
    ACTION_TO_IDX["BUILD_ARMY"],
    ACTION_TO_IDX["EXPAND"],
    ACTION_TO_IDX["ADD_TECH"],
)

FOW_MACRO_STATE_KEYS: tuple[str, ...] = (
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
    "frontline_pos_60s",
    "enemy_base_pressure_60s",
    "is_protoss",
    "is_terran",
    "is_zerg",
)


KEY_SPIKE_UPGRADES: frozenset[str] = frozenset(
    {
        # Protoss
        "BlinkTech",
        "Charge",
        "ExtendedThermalLance",
        "WarpGateResearch",
        "PsiStormTech",
        "ProtossGroundWeaponsLevel1",
        "ProtossGroundWeaponsLevel2",
        # Terran
        "Stimpack",
        "ShieldWall",
        "PunisherGrenades",
        "TerranInfantryWeaponsLevel1",
        "TerranInfantryWeaponsLevel2",
        "TerranVehicleWeaponsLevel1",
        "BansheeCloak",
        # Zerg
        "zerglingmovementspeed",
        "CentrificalHooks",
        "GlialReconstitution",
        "EvolveMuscularAugments",
        "EvolveGroovedSpines",
        "ZergMeleeWeaponsLevel1",
        "ZergMissileWeaponsLevel1",
    }
)

POWER_SPLASH_UNITS: frozenset[str] = frozenset(
    {
        "Colossus",
        "HighTemplar",
        "Archon",
        "SiegeTank",
        "Medivac",
        "Liberator",
        "LurkerMP",
        "Mutalisk",
        "BroodLord",
    }
)


def extract_timing_spikes(ev: dict[str, Any], pid: int, t: int) -> dict[str, float]:
    """Extract strictly live-observable power-spike timing signals for `pid` at time `t`.

    All three signals are known in real time by a live bot (it knows its own completed
    upgrades, its own upgrades within 30s of finishing, and its own newly completed units).
    """
    upgs = ev["upgrades"][pid]
    recent_any = sum(1 for sec, _ in upgs if t - 60 <= sec <= t)
    key_fin = sum(1 for sec, name in upgs if name in KEY_SPIKE_UPGRADES and t - 60 <= sec <= t)
    key_imm = sum(1 for sec, name in upgs if name in KEY_SPIKE_UPGRADES and t < sec <= t + 30)
    splash_new = sum(
        1
        for u in ev["units"].values()
        if u[0] == pid and u[1] in POWER_SPLASH_UNITS and u[2] is not None and t - 60 <= u[2] <= t
    )
    return {
        "recent_upgrades_60s": float(recent_any),
        "key_spike_just_finished_60s": float(key_fin),
        "key_spike_imminent_30s": float(key_imm),
        "splash_unit_spike_60s": float(min(splash_new, 5)),
    }


def build_fow_macro_state(
    snap: dict[str, Any],
    time_sec: float,
    opp_race: str,
    v_fow: float,
    recent_upgrades_60s: float = 0.0,
    key_spike_just_finished_60s: float = 0.0,
    key_spike_imminent_30s: float = 0.0,
    splash_unit_spike_60s: float = 0.0,
) -> list[float]:
    """Build strictly live-observable state vector for Q_fow(s_fow, a)."""
    army_v = float(snap.get("army_val", 0.0))
    tech_v = float(snap.get("tech_val", 0.0))
    bank = float(snap.get("bank", 0.0))
    inc = float(snap.get("income", 0.0))
    t_min = max(float(time_sec) / 60.0, 1.0)
    opp_p, opp_t, opp_z = fow._opp_race_flags(opp_race)
    return [float(snap.get(k, 0.0)) for k in FOW_MACRO_STATE_KEYS] + [
        float(time_sec),
        float(snap.get("workers", 0.0)) / t_min,
        army_v / t_min,
        min(tech_v / max(army_v, 200.0), 10.0),
        min(bank / max(inc, 100.0), 10.0),
        float(recent_upgrades_60s),
        float(key_spike_just_finished_60s),
        float(key_spike_imminent_30s),
        float(splash_unit_spike_60s),
        float(snap.get("delta_army_60s", 0.0)),
        float(snap.get("delta_workers_60s", 0.0)),
        opp_p,
        opp_t,
        opp_z,
        float(v_fow),
    ]


def evaluate_policy_dr_ope(
    psi_dr: np.ndarray,
    y_behavior: np.ndarray,
    chosen_actions: np.ndarray,
    mask: np.ndarray | None = None,
) -> dict[str, Any]:
    """Compute Doubly Robust Offline Policy Evaluation (DR-OPE) lift vs observed behavior."""
    idx = np.ones(len(y_behavior), dtype=bool) if mask is None else mask
    n = int(np.sum(idx))
    if n < 30:
        return {"n": n}
    row_ids = np.nonzero(idx)[0]
    chosen = chosen_actions[row_ids]
    pi_vals = psi_dr[row_ids, chosen]
    beh_vals = y_behavior[row_ids]
    diffs = pi_vals - beh_vals
    mean_lift = float(np.mean(diffs))
    se = float(np.std(diffs, ddof=1) / np.sqrt(n))
    z_score = mean_lift / se if se > 1e-12 else 0.0
    dist = {ACTIONS[a_i]: round(float(np.mean(chosen == a_i)), 4) for a_i in range(len(ACTIONS))}
    return {
        "n": n,
        "behavior_mean_dv90": round(float(np.mean(beh_vals)), 4),
        "policy_dr_mean_dv90": round(float(np.mean(pi_vals)), 4),
        "dr_lift_vs_behavior": round(mean_lift, 4),
        "se": round(se, 4),
        "z_score": round(z_score, 2),
        "action_dist": dist,
    }


def _extract_rows(args: tuple[str, str, int | None, int]) -> list[dict[str, Any]]:
    """Worker-safe extractor (NO joblib/GBDT calls inside forked workers)."""
    pool_label, rp_str, winner_override, horizon_sec = args
    ev = rf.load_replay_events(rp_str)
    if not ev:
        return []
    winner = ev.get("winner_pid")
    if winner not in (1, 2):
        winner = winner_override
    if winner not in (1, 2):
        return []
    dur = int(ev["length"])
    if dur < 180 + horizon_sec:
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
        t30 = t + 30
        th = t + horizon_sec
        if t30 not in pairs or th not in pairs:
            continue
        p_now = pairs[t]
        p_30 = pairs[t30]
        p_h = pairs[th]
        for pid in (1, 2):
            opp_pid = 3 - pid
            our_r = r1 if pid == 1 else r2
            opp_r = r2 if pid == 1 else r1
            s_now = p_now[f"p{pid}"]
            s_30 = p_30[f"p{pid}"]
            act = mde.classify_macro_action(ev, pid, t, s_now, s_30, window=30)
            intel = fow._combat_intel_at(ev, opp_pid, t)
            spikes = extract_timing_spikes(ev, pid, t)
            rows.append(
                {
                    "replay_id": Path(rp_str).name,
                    "pool": pool_label,
                    "pid": pid,
                    "race": our_r,
                    "opp_race": opp_r,
                    "t": t,
                    "action": act,
                    "army_val": float(s_now.get("army_val", 0.0)),
                    "spikes": spikes,
                    "snap_now": {k: float(s_now.get(k, 0.0)) for k in set(FOW_MACRO_STATE_KEYS) | {"delta_army_60s", "delta_workers_60s"}},
                    "fow_vec": fow.build_fow_vector(
                        s_now, t, opp_r, fow.FOW_COMBAT_KEYS, include_derived=True, combat_intel=intel
                    ),
                    "diff_now": p_now["diff"],
                    "ctx_now": p_now["context"],
                    "diff_h": p_h["diff"],
                    "ctx_h": p_h["context"],
                }
            )
    return rows


def run_fow_macro_ope(
    pools: list[tuple[str, Path]],
    workers: int = 4,
    save_model: bool = False,
    horizon_sec: int = 120,
) -> dict[str, Any]:
    """Train Fog-of-War Macro Q(s_fow, a) and evaluate policies via 5-fold DR-OPE."""
    tasks: list[tuple[str, str, int | None, int]] = []
    for label, pdir in pools:
        meta_w = fow._resolve_meta_winners(pdir)
        for rp in sorted(pdir.glob("*.SC2Replay")):
            parts = rp.stem.split("_")
            mid = parts[1] if len(parts) > 1 and parts[0] == "aa" else rp.stem
            tasks.append((label, str(rp), meta_w.get(mid), horizon_sec))

    rows: list[dict[str, Any]] = []
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for chunk in ex.map(_extract_rows, tasks, chunksize=8):
            rows.extend(chunk)
    if not rows:
        raise RuntimeError("No valid rows extracted for FoW macro OPE.")

    # Compute omniscient supervision targets Y = Delta_V_h in main process
    v_now_all = wpm.predict_win_prob_batch(
        [r["diff_now"] for r in rows],
        [r["pid"] for r in rows],
        [r["ctx_now"] for r in rows],
    )
    v_h_all = wpm.predict_win_prob_batch(
        [r["diff_h"] for r in rows],
        [r["pid"] for r in rows],
        [r["ctx_h"] for r in rows],
    )
    y_dv = np.asarray([float(vh) - float(vn) for vn, vh in zip(v_now_all, v_h_all)], dtype=np.float64)

    # Compute live V_fow predictions in batch using saved fow_v2 bundle
    fow_b = fow.load_fow_bundle()
    X_fow_v = np.asarray([r["fow_vec"] for r in rows], dtype=np.float32)
    p_gb = fow_b["model"].predict_proba(X_fow_v)[:, 1]
    if "logreg" in fow_b:
        w_gb = float(fow_b.get("gbdt_weight", 0.80))
        v_fow_all = w_gb * p_gb + (1.0 - w_gb) * fow_b["logreg"].predict_proba(X_fow_v)[:, 1]
    else:
        v_fow_all = p_gb

    X_state = np.asarray(
        [
            build_fow_macro_state(
                r["snap_now"],
                r["t"],
                r["opp_race"],
                float(vf),
                recent_upgrades_60s=r["spikes"]["recent_upgrades_60s"],
                key_spike_just_finished_60s=r["spikes"]["key_spike_just_finished_60s"],
                key_spike_imminent_30s=r["spikes"]["key_spike_imminent_30s"],
                splash_unit_spike_60s=r["spikes"]["splash_unit_spike_60s"],
            )
            for r, vf in zip(rows, v_fow_all)
        ],
        dtype=np.float32,
    )
    act_idx = np.asarray([ACTION_TO_IDX[r["action"]] for r in rows], dtype=np.int32)
    groups = np.asarray([r["replay_id"] for r in rows])
    army_arr = np.asarray([r["army_val"] for r in rows], dtype=np.float64)
    pool_arr = np.asarray([r["pool"] for r in rows])
    race_arr = np.asarray([r["race"] for r in rows])

    gkf = GroupKFold(n_splits=5)
    cf_q = np.zeros((len(rows), len(ACTIONS)), dtype=np.float64)
    prop_oof = np.zeros((len(rows), len(ACTIONS)), dtype=np.float64)

    def _make_action_q() -> HistGradientBoostingRegressor:
        return HistGradientBoostingRegressor(
            max_iter=150,
            learning_rate=0.04,
            max_leaf_nodes=16,
            min_samples_leaf=45,
            l2_regularization=4.0,
            random_state=42,
        )

    for tr_i, va_i in gkf.split(X_state, y_dv, groups):
        # T-learner: 4 dedicated per-action outcome models Q_a(s_fow)
        for a_i in range(len(ACTIONS)):
            tr_a = tr_i[act_idx[tr_i] == a_i]
            qm = _make_action_q()
            qm.fit(X_state[tr_a], y_dv[tr_a])
            cf_q[va_i, a_i] = qm.predict(X_state[va_i])

        em = HistGradientBoostingClassifier(
            max_iter=160,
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

    psi_dr = mde.doubly_robust_scores(y_dv, act_idx, cf_q, prop_oof, clip=mde.PROPENSITY_CLIP)

    # Construct out-of-fold policies with SC2 feasibility gates
    pi_all4 = np.argmax(cf_q, axis=1)

    bases_arr = np.asarray([r["snap_now"]["bases"] for r in rows], dtype=np.float64)
    workers_arr = np.asarray([r["snap_now"]["workers"] for r in rows], dtype=np.float64)
    wpb_arr = workers_arr / np.maximum(bases_arr, 1.0)
    expand_gate_cfg = {"min_v_fow": 0.35, "max_bases": 6.0, "min_wpb_at_5plus": 12.0}
    allow_exp = (
        (v_fow_all >= expand_gate_cfg["min_v_fow"])
        & (bases_arr < expand_gate_cfg["max_bases"])
        & ((bases_arr < 5.0) | (wpb_arr >= expand_gate_cfg["min_wpb_at_5plus"]))
    )
    allow_atk = (army_arr >= 1500.0) & (v_fow_all >= 0.45)

    q_macro_masked = cf_q.copy()
    q_macro_masked[:, ACTION_TO_IDX["ATTACK"]] = -1e9
    q_macro_masked[~allow_exp, ACTION_TO_IDX["EXPAND"]] = -1e9
    pi_macro_only = np.argmax(q_macro_masked, axis=1).astype(np.int32)

    q_gated_masked = cf_q.copy()
    q_gated_masked[~allow_atk, ACTION_TO_IDX["ATTACK"]] = -1e9
    q_gated_masked[~allow_exp, ACTION_TO_IDX["EXPAND"]] = -1e9
    pi_gated = np.argmax(q_gated_masked, axis=1).astype(np.int32)

    if save_model:
        final_models: dict[str, HistGradientBoostingRegressor] = {}
        for a_i, a_name in enumerate(ACTIONS):
            mask_a = act_idx == a_i
            qm = _make_action_q()
            qm.fit(X_state[mask_a], y_dv[mask_a])
            final_models[a_name] = qm
        bundle = {
            "version": "fow_macro_q_v3_tlearner",
            "learner": "t_learner",
            "horizon_sec": horizon_sec,
            "actions": list(ACTIONS),
            "state_keys": list(FOW_MACRO_STATE_KEYS),
            "models": final_models,
            "n_replays": int(len(set(groups))),
            "n_decisions": int(len(rows)),
            "attack_gate": {"min_army_val": 1500.0, "min_v_fow": 0.45},
            "expand_gate": expand_gate_cfg,
        }
        joblib.dump(bundle, FOW_MACRO_Q_PATH, compress=3)

    slices = {
        "overall": np.ones(len(rows), dtype=bool),
        "pool_aa": pool_arr == "aa",
        "pool_human": pool_arr == "human",
        "protoss": race_arr == "P",
        "terran": race_arr == "T",
        "zerg": race_arr == "Z",
    }
    report: dict[str, Any] = {
        "n_replays": int(len(set(groups))),
        "n_decisions": int(len(rows)),
        "learner": "t_learner",
        "horizon_sec": horizon_sec,
        "behavior_action_dist": {
            ACTIONS[a_i]: round(float(np.mean(act_idx == a_i)), 4) for a_i in range(len(ACTIONS))
        },
        "policies": {},
    }
    for pname, pi_arr in (
        ("q_all4", pi_all4),
        ("q_gated", pi_gated),
        ("q_macro_only", pi_macro_only),
    ):
        report["policies"][pname] = {
            sl: evaluate_policy_dr_ope(psi_dr, y_dv, pi_arr, mask) for sl, mask in slices.items()
        }
    return report


def load_fow_macro_bundle() -> dict[str, Any]:
    """Load saved Fog-of-War macro Q model from disk (cached)."""
    global _CACHED_MACRO_BUNDLE
    if _CACHED_MACRO_BUNDLE is None:
        if not FOW_MACRO_Q_PATH.exists():
            raise FileNotFoundError(
                f"FoW macro policy not found at {FOW_MACRO_Q_PATH}. Train with --save-model."
            )
        _CACHED_MACRO_BUNDLE = joblib.load(FOW_MACRO_Q_PATH)
    return _CACHED_MACRO_BUNDLE


def predict_q_values(
    state_matrix: np.ndarray,
    bundle: dict[str, Any] | None = None,
) -> np.ndarray:
    """Predict (N, 4) Q_fow(s, a) matrix for either T-learner (v3) or S-learner (v1/v2)."""
    b = bundle if bundle is not None else load_fow_macro_bundle()
    S = np.asarray(state_matrix, dtype=np.float32)
    if S.ndim == 1:
        S = S[None, :]
    n = S.shape[0]
    if "models" in b:
        out = np.zeros((n, len(ACTIONS)), dtype=np.float64)
        for a_i, a_name in enumerate(ACTIONS):
            out[:, a_i] = b["models"][a_name].predict(S)
        return out
    out = np.zeros((n, len(ACTIONS)), dtype=np.float64)
    for a_i in range(len(ACTIONS)):
        X = np.column_stack([S, np.full((n, 1), float(a_i), dtype=np.float32)])
        out[:, a_i] = b["model"].predict(X)
    return out


def recommend_macro_action(
    snap: dict[str, Any],
    time_sec: float,
    opp_race: str,
    *,
    recent_upgrades_60s: float = 0.0,
    key_spike_just_finished_60s: float = 0.0,
    key_spike_imminent_30s: float = 0.0,
    splash_unit_spike_60s: float = 0.0,
    combat_intel: dict[str, float] | None = None,
    scout_intel: dict[str, float] | None = None,
    allow_attack: bool = True,
    use_attack_gate: bool = True,
    use_expand_gate: bool = True,
    bundle: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Live Fog-of-War macro recommendation (<1ms, zero omniscient inputs)."""
    b = bundle if bundle is not None else load_fow_macro_bundle()
    v_fow = fow.predict_fow_win_prob(
        snap, time_sec, opp_race, combat_intel=combat_intel, scout_intel=scout_intel
    )
    s_vec = build_fow_macro_state(
        snap,
        time_sec,
        opp_race,
        v_fow,
        recent_upgrades_60s=recent_upgrades_60s,
        key_spike_just_finished_60s=key_spike_just_finished_60s,
        key_spike_imminent_30s=key_spike_imminent_30s,
        splash_unit_spike_60s=splash_unit_spike_60s,
    )
    q_preds = predict_q_values(np.asarray([s_vec], dtype=np.float32), bundle=b)[0]
    q_map = {ACTIONS[i]: round(float(q_preds[i]), 5) for i in range(len(ACTIONS))}

    exp_gate = b.get("expand_gate", {"min_v_fow": 0.35, "max_bases": 6.0, "min_wpb_at_5plus": 12.0})
    bases = float(snap.get("bases", 0.0))
    workers = float(snap.get("workers", 0.0))
    wpb = workers / max(bases, 1.0)
    exp_allowed = (
        not use_expand_gate
        or (
            v_fow >= exp_gate["min_v_fow"]
            and bases < exp_gate["max_bases"]
            and (bases < 5.0 or wpb >= exp_gate["min_wpb_at_5plus"])
        )
    )

    macro_candidates = [
        i for i in MACRO_ONLY_IDXS if exp_allowed or i != ACTION_TO_IDX["EXPAND"]
    ]
    macro_best_i = max(macro_candidates, key=lambda i: float(q_preds[i]))

    atk_gate = b.get("attack_gate", {"min_army_val": 1500.0, "min_v_fow": 0.45})
    atk_allowed = allow_attack and (
        not use_attack_gate
        or (float(snap.get("army_val", 0.0)) >= atk_gate["min_army_val"] and v_fow >= atk_gate["min_v_fow"])
    )
    if atk_allowed:
        all_candidates = [
            i for i in range(len(ACTIONS)) if exp_allowed or i != ACTION_TO_IDX["EXPAND"]
        ]
        best_i = max(all_candidates, key=lambda i: float(q_preds[i]))
    else:
        best_i = macro_best_i

    return {
        "action": ACTIONS[best_i],
        "macro_only_action": ACTIONS[macro_best_i],
        "v_fow": round(v_fow, 4),
        "attack_gate_open": bool(atk_allowed),
        "expand_gate_open": bool(exp_allowed),
        "q_delta_v90": q_map,
    }


def _parse_pool(spec: str) -> tuple[str, Path]:
    if ":" in spec:
        label, path = spec.split(":", 1)
        return label, Path(path)
    p = Path(spec)
    return p.name, p


def main() -> None:
    ap = argparse.ArgumentParser(description="Live Fog-of-War Macro Policy & DR-OPE evaluator")
    ap.add_argument("--pool", action="append", required=True, help="Replay dir or label:dir")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--save-model", action="store_true")
    ap.add_argument("--out-json", type=str, default="")
    args = ap.parse_args()

    pools = [_parse_pool(s) for s in args.pool]
    rep = run_fow_macro_ope(pools, workers=args.workers, save_model=args.save_model)
    if args.out_json:
        Path(args.out_json).write_text(json.dumps(rep, indent=2))
    print(json.dumps(rep, indent=2))


if __name__ == "__main__":
    main()
