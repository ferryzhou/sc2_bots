"""Layer 2: Simultaneous Multi-Label Macro & Tempo Director (`analysis/multilabel_macro.py`).

Replaces mutually-exclusive 1-of-4 macro buckets with 5 independent, simultaneous
binary levers evaluated over `[t, t + 30)`:
  1. EXPAND       — Start a new town hall (Nexus / CC / Hatchery)
  2. UPGRADE      — Start an upgrade structure or combat/weapons/armor upgrade
  3. SCOUT        — Produce an explicit scout unit (Observer/Overseer/Reaper/Changeling/Raven/early Oracle-Phoenix)
                    or send a lone low-cost scout onto the opponent's half
  4. HARASS       — Low-commitment enemy-side pressure / worker damage without committing main army
  5. FULL_ATTACK  — High-commitment main-army engagement on enemy half

Multiple levers can fire simultaneously (e.g. EXPAND + SCOUT + UPGRADE, or HARASS + EXPAND),
with producing the Layer-1 target army composition as the always-on baseline.

Trains 5 independent Fog-of-War binary T-learners (`Q_k(s, 1) - Q_k(s, 0)`) via 5-fold
GroupKFold, evaluates per-lever DR-ATE & DR-OPE, and saves `multilabel_macro_director.joblib`.

Usage:
    python analysis/multilabel_macro.py \
        --pool aa:/tmp/bench_replays/aa --pool human:/tmp/bench_replays/human \
        --workers 4 --save-model --out-json /tmp/multilabel_macro_report.json
"""

from __future__ import annotations

import argparse
import json
import math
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

import fow_macro_policy as fmp
import fow_win_prob as fow
import macro_decision_eval as mde
import replay_features as rf
import win_prob_model as wpm

MULTILABEL_MODEL_PATH = Path(__file__).resolve().parent / "multilabel_macro_director.joblib"
_CACHED_ML_BUNDLE: dict[str, Any] | None = None

LEVERS: tuple[str, ...] = ("EXPAND", "UPGRADE", "SCOUT", "HARASS", "FULL_ATTACK")

UPGRADE_BUILDINGS: frozenset[str] = frozenset(
    {
        "Forge",
        "EngineeringBay",
        "EvolutionChamber",
        "Armory",
        "TwilightCouncil",
        "GhostAcademy",
        "CyberneticsCore",
    }
)

EXPLICIT_SCOUT_UNITS: frozenset[str] = frozenset(
    {
        "Observer",
        "Overseer",
        "Reaper",
        "Changeling",
        "ChangelingZealot",
        "ChangelingMarine",
        "ChangelingZergling",
        "Raven",
    }
)
EARLY_SCOUT_AIR: frozenset[str] = frozenset({"Oracle", "Phoenix"})


def classify_simultaneous_levers(
    ev: dict[str, Any],
    pid: int,
    t: int,
    snap_t: dict[str, Any],
    snap_next: dict[str, Any],
    window: int = 30,
) -> dict[str, int]:
    """Extract 5 independent, result-blind binary macro/tempo levers in `[t, t + window)`."""
    t_end = t + window
    did_expand = 0
    did_upgrade = 0
    did_scout = 0

    for u in ev["units"].values():
        u_pid, u_name, born_sec = u[0], u[1], u[2]
        if u_pid != pid or born_sec is None:
            continue
        if t <= born_sec < t_end:
            if u_name in mde.TOWNHALL_NAMES:
                did_expand = 1
            if u_name in UPGRADE_BUILDINGS:
                did_upgrade = 1
            if u_name in EXPLICIT_SCOUT_UNITS or (t < 360 and u_name in EARLY_SCOUT_AIR):
                did_scout = 1

    # Upgrade start proxy: upgrades completing in [t + 75, t + 115] started around [t - 15, t + 30].
    # Safe from differential survival bias because all evaluated rows survive to t + 120.
    if not did_upgrade:
        for sec, _name in ev["upgrades"].get(pid, []):
            if t + 75 <= sec <= t + 115:
                did_upgrade = 1
                break

    # Lone low-cost scout unit entering opponent's half (death event on enemy side with cost <= 150)
    if not did_scout:
        opp_pid = 3 - pid
        m_own = ev["main_loc"].get(pid)
        m_opp = ev["main_loc"].get(opp_pid)
        if m_own and m_opp:
            low_cost_scouts = {
                "Probe", "SCV", "Drone", "Zergling", "Overlord", "Adept",
                "Reaper", "Observer", "Overseer", "Changeling", "Phoenix",
                "Hellion", "Marine", "Zealot",
            }
            enemy_side_scouts = 0
            enemy_side_total = 0
            for d_sec, d_pid, d_name, dx, dy in ev.get("death_events", []):
                if d_pid == pid and t <= d_sec < t_end and dx is not None and dy is not None:
                    d_own = math.hypot(dx - m_own[0], dy - m_own[1])
                    d_opp = math.hypot(dx - m_opp[0], dy - m_opp[1])
                    if d_opp < d_own:
                        enemy_side_total += 1
                        if d_name in low_cost_scouts:
                            enemy_side_scouts += 1
            if 1 <= enemy_side_total <= 2 and enemy_side_scouts == enemy_side_total:
                did_scout = 1

    killed_delta = float(snap_next.get("res_killed", 0.0)) - float(snap_t.get("res_killed", 0.0))
    lost_delta = float(snap_next.get("res_lost", 0.0)) - float(snap_t.get("res_lost", 0.0))
    killed_eco_delta = float(snap_next.get("killed_eco", 0.0)) - float(snap_t.get("killed_eco", 0.0))
    combat_vol = killed_delta + lost_delta
    frontline = float(snap_next.get("frontline_pos_60s", 0.0))
    pressure = float(snap_next.get("enemy_base_pressure_60s", 0.0))
    on_enemy_side = frontline >= 0.52 or pressure > 0.0

    # Separate low-commitment HARASS vs high-commitment FULL_ATTACK
    did_full_attack = 1 if (on_enemy_side and combat_vol >= 800.0) else 0
    did_harass = (
        1
        if (
            not did_full_attack
            and (
                (on_enemy_side and 100.0 <= combat_vol < 800.0)
                or (killed_eco_delta >= 50.0 and lost_delta < 450.0)
            )
        )
        else 0
    )

    return {
        "EXPAND": did_expand,
        "UPGRADE": did_upgrade,
        "SCOUT": did_scout,
        "HARASS": did_harass,
        "FULL_ATTACK": did_full_attack,
    }


LOW_COST_SCOUT_UNITS: frozenset[str] = frozenset(
    {
        "Probe",
        "SCV",
        "Drone",
        "Zergling",
        "Overlord",
        "Adept",
        "Reaper",
        "Observer",
        "Overseer",
        "Changeling",
        "Phoenix",
        "Hellion",
        "Marine",
        "Zealot",
    }
)

LEVER_HORIZONS: dict[str, int] = {
    "EXPAND": 120,
    "UPGRADE": 180,
    "SCOUT": 120,
    "HARASS": 120,
    "FULL_ATTACK": 120,
}


def compute_scout_age_sec(ev: dict[str, Any], pid: int, t: int, cap_sec: float = 180.0) -> float:
    """Seconds since `pid`'s last intel/scouting contact <= t (strictly result-blind)."""
    last_sec = 0.0
    for u in ev["units"].values():
        u_pid, u_name, born_sec = u[0], u[1], u[2]
        if u_pid != pid or born_sec is None or born_sec > t:
            continue
        if u_name in EXPLICIT_SCOUT_UNITS or (born_sec < 360 and u_name in EARLY_SCOUT_AIR):
            if born_sec > last_sec:
                last_sec = float(born_sec)

    opp_pid = 3 - pid
    m_own = ev.get("main_loc", {}).get(pid)
    m_opp = ev.get("main_loc", {}).get(opp_pid)
    for d_sec, d_pid, d_name, dx, dy in ev.get("death_events", []):
        if d_sec > t:
            continue
        # Killing an enemy unit or losing a scout on the enemy half refreshes intel
        if d_pid == opp_pid:
            if d_sec > last_sec:
                last_sec = float(d_sec)
        elif d_pid == pid and m_own and m_opp and dx is not None and dy is not None:
            if math.hypot(dx - m_opp[0], dy - m_opp[1]) < math.hypot(dx - m_own[0], dy - m_own[1]):
                if d_sec > last_sec:
                    last_sec = float(d_sec)

    return float(min(max(float(t) - last_sec, 0.0), cap_sec))


def build_multilabel_state(
    snap: dict[str, Any],
    time_sec: float,
    opp_race: str,
    v_fow: float,
    *,
    scout_age_sec: float = 60.0,
    recent_upgrades_60s: float = 0.0,
    key_spike_just_finished_60s: float = 0.0,
    key_spike_imminent_30s: float = 0.0,
    splash_unit_spike_60s: float = 0.0,
) -> list[float]:
    """Build strictly live-observable state vector for Layer 2 simultaneous levers."""
    base = fmp.build_fow_macro_state(
        snap,
        time_sec,
        opp_race,
        v_fow,
        recent_upgrades_60s=recent_upgrades_60s,
        key_spike_just_finished_60s=key_spike_just_finished_60s,
        key_spike_imminent_30s=key_spike_imminent_30s,
        splash_unit_spike_60s=splash_unit_spike_60s,
    )
    return base + [float(min(max(scout_age_sec, 0.0), 180.0))]


def _extract_ml_rows(args: tuple[str, str, int | None, int]) -> list[dict[str, Any]]:
    """Worker-safe extractor for Layer 2 simultaneous binary levers."""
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
    # Include 180s lookahead cutoffs for UPGRADE horizon when within replay length
    all_t = sorted({t for t in cutoffs} | {t + 180 for t in cutoffs if t + 180 <= dur})
    pairs = {t: rf.extract_pair_at(ev, t) for t in all_t}

    rows: list[dict[str, Any]] = []
    for t in cutoffs:
        t30 = t + 30
        th = t + horizon_sec
        th180 = t + 180
        if t30 not in pairs or th not in pairs:
            continue
        p_now = pairs[t]
        p_30 = pairs[t30]
        p_h = pairs[th]
        p_h180 = pairs.get(th180)
        for pid in (1, 2):
            opp_pid = 3 - pid
            our_r = r1 if pid == 1 else r2
            opp_r = r2 if pid == 1 else r1
            s_now = p_now[f"p{pid}"]
            s_30 = p_30[f"p{pid}"]
            levers = classify_simultaneous_levers(ev, pid, t, s_now, s_30, window=30)
            intel = fow._combat_intel_at(ev, opp_pid, t)
            spikes = fmp.extract_timing_spikes(ev, pid, t)
            scout_age = compute_scout_age_sec(ev, pid, t)
            rows.append(
                {
                    "replay_id": Path(rp_str).name,
                    "pool": pool_label,
                    "pid": pid,
                    "race": our_r,
                    "opp_race": opp_r,
                    "t": t,
                    "levers": levers,
                    "spikes": spikes,
                    "scout_age_sec": scout_age,
                    "snap_now": {
                        k: float(s_now.get(k, 0.0))
                        for k in set(fmp.FOW_MACRO_STATE_KEYS) | {"delta_army_60s", "delta_workers_60s"}
                    },
                    "fow_vec": fow.build_fow_vector(
                        s_now, t, opp_r, fow.FOW_COMBAT_KEYS, include_derived=True, combat_intel=intel
                    ),
                    "diff_now": p_now["diff"],
                    "ctx_now": p_now["context"],
                    "diff_h": p_h["diff"],
                    "ctx_h": p_h["context"],
                    "diff_h180": p_h180["diff"] if p_h180 is not None else None,
                    "ctx_h180": p_h180["context"] if p_h180 is not None else None,
                }
            )
    return rows


def lever_gate_mask(
    lever: str,
    snap_arrays: dict[str, np.ndarray],
    v_fow: np.ndarray,
) -> np.ndarray:
    """Physical SC2 feasibility gate for each independent binary lever."""
    n = len(v_fow)
    army = snap_arrays["army_val"]
    bases = snap_arrays["bases"]
    workers = snap_arrays["workers"]
    front = snap_arrays["frontline_pos_60s"]
    wpb = workers / np.maximum(bases, 1.0)

    if lever == "EXPAND":
        # Don't expand while losing, on 6+ bases, under-saturated on 5 bases, or actively attacked at home
        return (
            (v_fow >= 0.35)
            & (bases < 6.0)
            & ((bases < 5.0) | (wpb >= 12.0))
            & ((front >= 0.25) | (army >= 1200.0))
        )
    if lever == "FULL_ATTACK":
        return (army >= 1500.0) & (v_fow >= 0.45)
    if lever == "HARASS":
        return (army >= 400.0) & (v_fow >= 0.35)
    if lever == "UPGRADE":
        # Don't sink money into upgrades while actively being overrun at home with tiny army
        return ~((front < 0.25) & (army < 800.0))
    if lever == "SCOUT":
        # Only prompt active scouting when intel is stale (>= 45s since last contact/scout)
        if "scout_age_sec" in snap_arrays:
            return snap_arrays["scout_age_sec"] >= 45.0
        return np.ones(n, dtype=bool)
    return np.ones(n, dtype=bool)


def run_multilabel_macro_eval(
    pools: list[tuple[str, Path]],
    workers: int = 4,
    save_model: bool = False,
    horizon_sec: int = 120,
    min_lift_pp: float = 0.5,
) -> dict[str, Any]:
    """Train & benchmark 5 simultaneous binary DR causal lift models via 5-fold GroupKFold."""
    tasks: list[tuple[str, str, int | None, int]] = []
    for label, pdir in pools:
        meta_w = fow._resolve_meta_winners(pdir)
        for rp in sorted(pdir.glob("*.SC2Replay")):
            parts = rp.stem.split("_")
            mid = parts[1] if len(parts) > 1 and parts[0] == "aa" else rp.stem
            tasks.append((label, str(rp), meta_w.get(mid), horizon_sec))

    rows: list[dict[str, Any]] = []
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for chunk in ex.map(_extract_ml_rows, tasks, chunksize=8):
            rows.extend(chunk)
    if not rows:
        raise RuntimeError("No valid rows extracted for Layer 2 multi-label macro eval.")

    v_now = wpm.predict_win_prob_batch(
        [r["diff_now"] for r in rows], [r["pid"] for r in rows], [r["ctx_now"] for r in rows]
    )
    v_h = wpm.predict_win_prob_batch(
        [r["diff_h"] for r in rows], [r["pid"] for r in rows], [r["ctx_h"] for r in rows]
    )
    y_dv120 = np.asarray([float(vh) - float(vn) for vn, vh in zip(v_now, v_h)], dtype=np.float64)

    # 180s horizon target for UPGRADE (only on rows where t + 180 <= replay length)
    has_h180 = np.asarray([r["diff_h180"] is not None for r in rows], dtype=bool)
    h180_idx = np.nonzero(has_h180)[0]
    y_dv180 = y_dv120.copy()
    if len(h180_idx) > 0:
        v_h180 = wpm.predict_win_prob_batch(
            [rows[i]["diff_h180"] for i in h180_idx],
            [rows[i]["pid"] for i in h180_idx],
            [rows[i]["ctx_h180"] for i in h180_idx],
        )
        for pos, row_i in enumerate(h180_idx):
            y_dv180[row_i] = float(v_h180[pos]) - float(v_now[row_i])

    fow_b = fow.load_fow_bundle()
    X_fow = np.asarray([r["fow_vec"] for r in rows], dtype=np.float32)
    p_gb = fow_b["model"].predict_proba(X_fow)[:, 1]
    w_gb = float(fow_b.get("gbdt_weight", 0.80))
    v_fow = w_gb * p_gb + (1.0 - w_gb) * fow_b["logreg"].predict_proba(X_fow)[:, 1]

    X_state = np.asarray(
        [
            build_multilabel_state(
                r["snap_now"],
                r["t"],
                r["opp_race"],
                float(vf),
                scout_age_sec=float(r["scout_age_sec"]),
                **r["spikes"],
            )
            for r, vf in zip(rows, v_fow)
        ],
        dtype=np.float32,
    )
    groups = np.asarray([r["replay_id"] for r in rows])
    race_arr = np.asarray([r["race"] for r in rows])
    pool_arr = np.asarray([r["pool"] for r in rows])
    snap_arrays = {
        k: np.asarray([r["snap_now"][k] for r in rows], dtype=np.float64)
        for k in ("army_val", "bases", "workers", "frontline_pos_60s")
    }
    snap_arrays["scout_age_sec"] = np.asarray([r["scout_age_sec"] for r in rows], dtype=np.float64)

    gkf = GroupKFold(n_splits=5)
    lever_reports: dict[str, Any] = {}
    rec_matrix = np.zeros((len(rows), len(LEVERS)), dtype=np.int32)
    obs_matrix = np.zeros((len(rows), len(LEVERS)), dtype=np.int32)
    saved_models: dict[str, dict[str, Any]] = {}

    def _make_reg() -> HistGradientBoostingRegressor:
        return HistGradientBoostingRegressor(
            max_iter=130,
            learning_rate=0.04,
            max_leaf_nodes=16,
            min_samples_leaf=45,
            l2_regularization=4.0,
            random_state=42,
        )

    for li, lever in enumerate(LEVERS):
        lv_horizon = LEVER_HORIZONS.get(lever, horizon_sec)
        valid_mask = has_h180 if lv_horizon == 180 else np.ones(len(rows), dtype=bool)
        v_idx = np.nonzero(valid_mask)[0]
        X_sub = X_state[v_idx]
        y_sub = y_dv180[v_idx] if lv_horizon == 180 else y_dv120[v_idx]
        g_sub = groups[v_idx]

        a_all = np.asarray([r["levers"][lever] for r in rows], dtype=np.int32)
        obs_matrix[:, li] = a_all
        a_bin = a_all[v_idx]

        q0 = np.zeros(len(v_idx), dtype=np.float64)
        q1 = np.zeros(len(v_idx), dtype=np.float64)
        e1 = np.zeros(len(v_idx), dtype=np.float64)

        for tr_i, va_i in gkf.split(X_sub, y_sub, g_sub):
            tr0 = tr_i[a_bin[tr_i] == 0]
            tr1 = tr_i[a_bin[tr_i] == 1]
            q0[va_i] = _make_reg().fit(X_sub[tr0], y_sub[tr0]).predict(X_sub[va_i])
            q1[va_i] = _make_reg().fit(X_sub[tr1], y_sub[tr1]).predict(X_sub[va_i])
            em = HistGradientBoostingClassifier(
                max_iter=120,
                learning_rate=0.05,
                max_leaf_nodes=16,
                min_samples_leaf=45,
                l2_regularization=3.0,
                random_state=42,
            ).fit(X_sub[tr_i], a_bin[tr_i])
            e1[va_i] = em.predict_proba(X_sub[va_i])[:, 1]

        e_clip = np.clip(e1, 0.05, 0.95)
        psi1 = q1 + (a_bin == 1) * (y_sub - q1) / e_clip
        psi0 = q0 + (a_bin == 0) * (y_sub - q0) / (1.0 - e_clip)
        dr_ate_vec = psi1 - psi0

        ate = float(np.mean(dr_ate_vec))
        ate_se = float(np.std(dr_ate_vec, ddof=1) / np.sqrt(len(v_idx)))

        # Simultaneous gated policy for this lever: fire if CATE > min_lift_pp and gate open
        tau_hat = q1 - q0
        sub_snaps = {k: arr[v_idx] for k, arr in snap_arrays.items()}
        gate_ok = lever_gate_mask(lever, sub_snaps, v_fow[v_idx])
        pi_bin = ((tau_hat > (min_lift_pp / 100.0)) & gate_ok).astype(np.int32)
        rec_matrix[v_idx, li] = pi_bin

        psi_pi = np.where(pi_bin == 1, psi1, psi0)
        ope_diff = psi_pi - y_sub
        ope_lift = float(np.mean(ope_diff))
        ope_se = float(np.std(ope_diff, ddof=1) / np.sqrt(len(v_idx)))

        race_sub = race_arr[v_idx]
        pool_sub = pool_arr[v_idx]
        by_race = {}
        for rc in ("P", "T", "Z"):
            mr = race_sub == rc
            by_race[rc] = {
                "obs_rate": round(float(np.mean(a_bin[mr])), 3),
                "rec_rate": round(float(np.mean(pi_bin[mr])), 3),
                "dr_ate_pp": round(float(np.mean(dr_ate_vec[mr])) * 100.0, 2),
            }

        lever_reports[lever] = {
            "n": int(len(v_idx)),
            "horizon_sec": lv_horizon,
            "obs_rate": round(float(np.mean(a_bin)), 4),
            "rec_rate": round(float(np.mean(pi_bin)), 4),
            "dr_ate_pp": round(ate * 100.0, 2),
            "dr_ate_se_pp": round(ate_se * 100.0, 2),
            "dr_ate_z": round(ate / ate_se if ate_se > 1e-12 else 0.0, 2),
            "policy_dr_ope_lift_pp": round(ope_lift * 100.0, 2),
            "policy_dr_ope_se_pp": round(ope_se * 100.0, 2),
            "policy_dr_ope_z": round(ope_lift / ope_se if ope_se > 1e-12 else 0.0, 2),
            "aa_dr_ate_pp": round(float(np.mean(dr_ate_vec[pool_sub == "aa"])) * 100.0, 2),
            "human_dr_ate_pp": round(float(np.mean(dr_ate_vec[pool_sub == "human"])) * 100.0, 2),
            "by_race": by_race,
        }

        if save_model:
            m0 = _make_reg().fit(X_sub[a_bin == 0], y_sub[a_bin == 0])
            m1 = _make_reg().fit(X_sub[a_bin == 1], y_sub[a_bin == 1])
            saved_models[lever] = {"q0": m0, "q1": m1}

    # FULL_ATTACK supersedes HARASS when both trigger simultaneously
    atk_col = LEVERS.index("FULL_ATTACK")
    har_col = LEVERS.index("HARASS")
    rec_matrix[rec_matrix[:, atk_col] == 1, har_col] = 0

    # Simultaneous co-occurrence statistics (how often multiple levers fire together)
    n_active_obs = obs_matrix.sum(axis=1)
    n_active_rec = rec_matrix.sum(axis=1)
    pair_co = {}
    for i in range(len(LEVERS)):
        for j in range(i + 1, len(LEVERS)):
            key = f"{LEVERS[i]}+{LEVERS[j]}"
            pair_co[key] = {
                "obs_rate": round(float(np.mean((obs_matrix[:, i] == 1) & (obs_matrix[:, j] == 1))), 4),
                "rec_rate": round(float(np.mean((rec_matrix[:, i] == 1) & (rec_matrix[:, j] == 1))), 4),
            }

    if save_model:
        bundle = {
            "version": "multilabel_macro_v2",
            "horizon_sec": horizon_sec,
            "lever_horizons": dict(LEVER_HORIZONS),
            "uses_scout_age": True,
            "levers": list(LEVERS),
            "min_lift_pp": min_lift_pp,
            "models": saved_models,
            "n_replays": int(len(set(groups))),
            "n_decisions": int(len(rows)),
        }
        joblib.dump(bundle, MULTILABEL_MODEL_PATH, compress=3)

    return {
        "n_replays": int(len(set(groups))),
        "n_decisions": int(len(rows)),
        "horizon_sec": horizon_sec,
        "lever_horizons": dict(LEVER_HORIZONS),
        "min_lift_pp": min_lift_pp,
        "levers": lever_reports,
        "simultaneous_stats": {
            "obs_mean_active_levers": round(float(np.mean(n_active_obs)), 3),
            "rec_mean_active_levers": round(float(np.mean(n_active_rec)), 3),
            "rec_frac_2plus_simultaneous": round(float(np.mean(n_active_rec >= 2)), 3),
            "pair_cooccurrence": pair_co,
        },
    }


def load_multilabel_bundle() -> dict[str, Any]:
    """Load saved Layer 2 Multi-Label Macro Director (cached)."""
    global _CACHED_ML_BUNDLE
    if _CACHED_ML_BUNDLE is None:
        if not MULTILABEL_MODEL_PATH.exists():
            raise FileNotFoundError(
                f"Multi-label macro director not found at {MULTILABEL_MODEL_PATH}. Train with --save-model."
            )
        _CACHED_ML_BUNDLE = joblib.load(MULTILABEL_MODEL_PATH)
    return _CACHED_ML_BUNDLE


def recommend_simultaneous_levers(
    snap: dict[str, Any],
    time_sec: float,
    opp_race: str,
    *,
    scout_age_sec: float | None = None,
    recent_upgrades_60s: float = 0.0,
    key_spike_just_finished_60s: float = 0.0,
    key_spike_imminent_30s: float = 0.0,
    splash_unit_spike_60s: float = 0.0,
    combat_intel: dict[str, float] | None = None,
    scout_intel: dict[str, float] | None = None,
    min_lift_pp: float | None = None,
    bundle: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Live Fog-of-War Layer 2 recommendation: simultaneous checklist of 5 binary levers."""
    b = bundle if bundle is not None else load_multilabel_bundle()
    thresh = float(min_lift_pp if min_lift_pp is not None else b.get("min_lift_pp", 0.5))
    v_fow = fow.predict_fow_win_prob(
        snap, time_sec, opp_race, combat_intel=combat_intel, scout_intel=scout_intel
    )
    eff_scout_age = (
        float(scout_age_sec)
        if scout_age_sec is not None
        else float(scout_intel.get("scout_age_sec", 60.0)) if scout_intel is not None else 60.0
    )
    if b.get("uses_scout_age", False):
        x_vec = np.asarray(
            [
                build_multilabel_state(
                    snap,
                    time_sec,
                    opp_race,
                    v_fow,
                    scout_age_sec=eff_scout_age,
                    recent_upgrades_60s=recent_upgrades_60s,
                    key_spike_just_finished_60s=key_spike_just_finished_60s,
                    key_spike_imminent_30s=key_spike_imminent_30s,
                    splash_unit_spike_60s=splash_unit_spike_60s,
                )
            ],
            dtype=np.float32,
        )
    else:
        x_vec = np.asarray(
            [
                fmp.build_fow_macro_state(
                    snap,
                    time_sec,
                    opp_race,
                    v_fow,
                    recent_upgrades_60s=recent_upgrades_60s,
                    key_spike_just_finished_60s=key_spike_just_finished_60s,
                    key_spike_imminent_30s=key_spike_imminent_30s,
                    splash_unit_spike_60s=splash_unit_spike_60s,
                )
            ],
            dtype=np.float32,
        )
    snap_arr = {
        k: np.asarray([float(snap.get(k, 0.0))], dtype=np.float64)
        for k in ("army_val", "bases", "workers", "frontline_pos_60s")
    }
    snap_arr["scout_age_sec"] = np.asarray([eff_scout_age], dtype=np.float64)
    vf_arr = np.asarray([v_fow], dtype=np.float64)

    out_levers: dict[str, dict[str, Any]] = {}
    for lever in LEVERS:
        m = b["models"][lever]
        tau_pp = float(m["q1"].predict(x_vec)[0] - m["q0"].predict(x_vec)[0]) * 100.0
        gate_open = bool(lever_gate_mask(lever, snap_arr, vf_arr)[0])
        do_it = gate_open and (tau_pp > thresh)
        out_levers[lever] = {
            "do": do_it,
            "lift_pp": round(tau_pp, 2),
            "gate_open": gate_open,
        }

    # FULL_ATTACK supersedes HARASS when main army is committing
    if out_levers["FULL_ATTACK"]["do"]:
        out_levers["HARASS"]["do"] = False

    active_list = [lv for lv in LEVERS if out_levers[lv]["do"]]
    return {
        "v_fow": round(v_fow, 4),
        "scout_age_sec": round(eff_scout_age, 1),
        "active_levers": active_list,
        "levers": out_levers,
    }


def _parse_pool(spec: str) -> tuple[str, Path]:
    if ":" in spec:
        label, path = spec.split(":", 1)
        return label, Path(path)
    p = Path(spec)
    return p.name, p


def main() -> None:
    ap = argparse.ArgumentParser(description="Layer 2: Simultaneous Multi-Label Macro & Tempo Director")
    ap.add_argument("--pool", action="append", required=True)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--save-model", action="store_true")
    ap.add_argument("--out-json", type=str, default="")
    args = ap.parse_args()

    pools = [_parse_pool(s) for s in args.pool]
    rep = run_multilabel_macro_eval(pools, workers=args.workers, save_model=args.save_model)
    if args.out_json:
        Path(args.out_json).write_text(json.dumps(rep, indent=2))
    print(json.dumps(rep, indent=2))


if __name__ == "__main__":
    main()
