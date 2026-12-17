"""Layer 1: Strategic Army Style Director (`analysis/army_style_eval.py`).

Replaces vague `ADD_TECH` with 4 concrete, race-specific Army Composition Styles per race:
  - Protoss (P): GATEWAY_CORE, ROBO_SPLASH, TEMPLAR_STORM, SKYTOSS
  - Terran  (T): BIO_MEDIVAC, BIO_TANK_LIB, MECH, AIR_HARASS_BC
  - Zerg    (Z): LING_BANE, ROACH_RAVAGER_HYDRA, LURKER_SWARM, AIR_MUTA_BL

Evaluates:
  1. Matchup style performance (win rate & 150s value shift Delta_V150) across all 9 matchups.
  2. Counter-transition matrix: given scouted opponent style, which of our 4 styles wins most.
  3. Live-ready Fog-of-War Layer 1 Director (`army_style_director.joblib`) trained via
     5-fold GroupKFold T-learner with Doubly Robust OPE.

Usage:
    python analysis/army_style_eval.py \
        --pool aa:/tmp/bench_replays/aa --pool human:/tmp/bench_replays/human \
        --workers 4 --save-model --out-json /tmp/army_style_report.json
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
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

ARMY_STYLE_MODEL_PATH = Path(__file__).resolve().parent / "army_style_director.joblib"
_CACHED_STYLE_BUNDLE: dict[str, Any] | None = None

RACE_STYLES: dict[str, tuple[str, ...]] = {
    "P": ("GATEWAY_CORE", "ROBO_SPLASH", "TEMPLAR_STORM", "SKYTOSS"),
    "T": ("BIO_MEDIVAC", "BIO_TANK_LIB", "MECH", "AIR_HARASS_BC"),
    "Z": ("LING_BANE", "ROACH_RAVAGER_HYDRA", "LURKER_SWARM", "AIR_MUTA_BL"),
}

ALL_STYLES: tuple[str, ...] = tuple(s for r in ("P", "T", "Z") for s in RACE_STYLES[r])
STYLE_TO_GLOBAL_IDX: dict[str, int] = {s: i for i, s in enumerate(ALL_STYLES)}

# Unit & tech-structure signatures mapping each race's units/buildings to a style bucket.
# Weights are approximate resource values (tech structures get a modest anchor weight so
# starting a tech transition registers immediately before the first unit pops).
_STYLE_SIGNATURES: dict[str, dict[str, dict[str, float]]] = {
    "P": {
        "GATEWAY_CORE": {
            "Zealot": 100, "Stalker": 175, "Adept": 125, "Sentry": 150,
            "TwilightCouncil": 200,
        },
        "ROBO_SPLASH": {
            "Immortal": 375, "Colossus": 500, "Disruptor": 300, "WarpPrism": 200,
            "RoboticsFacility": 225, "RoboticsBay": 350,
        },
        "TEMPLAR_STORM": {
            "HighTemplar": 200, "Archon": 350, "DarkTemplar": 250,
            "TemplarArchive": 350, "DarkShrine": 350,
        },
        "SKYTOSS": {
            "Oracle": 300, "Phoenix": 250, "VoidRay": 400, "Carrier": 600,
            "Tempest": 425, "Mothership": 800,
            "Stargate": 300, "FleetBeacon": 450,
        },
    },
    "T": {
        "BIO_MEDIVAC": {
            "Marine": 50, "Marauder": 125, "Medivac": 200, "Ghost": 275, "Reaper": 100,
            "GhostAcademy": 250,
        },
        "BIO_TANK_LIB": {
            "SiegeTank": 275, "SiegeTankSieged": 275, "WidowMine": 100,
            "WidowMineBurrowed": 100, "Liberator": 300, "LiberatorAG": 300,
        },
        "MECH": {
            "Hellion": 100, "HellionTank": 100, "Cyclone": 250, "Thor": 500,
            "ThorAP": 500, "SiegeTank": 275, "SiegeTankSieged": 275,
            "WidowMine": 100, "Factory": 200, "Armory": 250,
        },
        "AIR_HARASS_BC": {
            "Banshee": 250, "VikingFighter": 225, "VikingAssault": 225,
            "Raven": 300, "Battlecruiser": 700, "Liberator": 300,
            "Starport": 200, "FusionCore": 350,
        },
    },
    "Z": {
        "LING_BANE": {
            "Zergling": 25, "Baneling": 75, "Ultralisk": 500,
            "BanelingNest": 200, "UltraliskCavern": 350,
        },
        "ROACH_RAVAGER_HYDRA": {
            "Roach": 100, "Ravager": 200, "Hydralisk": 150,
            "RoachWarren": 200, "HydraliskDen": 250,
        },
        "LURKER_SWARM": {
            "LurkerMP": 300, "LurkerMPBurrowed": 300, "Infestor": 250,
            "Viper": 300, "SwarmHostMP": 175,
            "LurkerDenMP": 350, "InfestationPit": 250,
        },
        "AIR_MUTA_BL": {
            "Mutalisk": 200, "Corruptor": 250, "BroodLord": 450,
            "Spire": 400, "GreaterSpire": 450,
        },
    },
}

_TERRAN_BIO_UNITS = frozenset({"Marine", "Marauder", "Medivac", "Ghost"})
_TERRAN_MECH_UNITS = frozenset({"Hellion", "HellionTank", "Cyclone", "Thor", "ThorAP", "SiegeTank", "SiegeTankSieged", "WidowMine", "WidowMineBurrowed"})
_TERRAN_SUPPORT_UNITS = frozenset({"SiegeTank", "SiegeTankSieged", "WidowMine", "WidowMineBurrowed", "Liberator", "LiberatorAG"})
_TERRAN_AIR_UNITS = frozenset({"Banshee", "Battlecruiser", "Raven", "VikingFighter", "VikingAssault", "FusionCore"})


def _score_style_weights(race: str, unit_counts: dict[str, int]) -> dict[str, float]:
    """Compute non-negative resource weights for each of the 4 styles of `race`."""
    styles = RACE_STYLES[race]
    sigs = _STYLE_SIGNATURES[race]

    if race == "T":
        bio_v = sum(unit_counts.get(u, 0) * sigs["BIO_MEDIVAC"].get(u, 0.0) for u in _TERRAN_BIO_UNITS)
        mech_v = sum(unit_counts.get(u, 0) * sigs["MECH"].get(u, 0.0) for u in _TERRAN_MECH_UNITS)
        supp_v = sum(unit_counts.get(u, 0) * sigs["BIO_TANK_LIB"].get(u, 0.0) for u in _TERRAN_SUPPORT_UNITS)
        air_v = sum(unit_counts.get(u, 0) * sigs["AIR_HARASS_BC"].get(u, 0.0) for u in _TERRAN_AIR_UNITS)
        # Disambiguate Bio+Tank/Lib vs pure Bio vs pure Mech
        if bio_v >= 250.0 and supp_v >= 250.0:
            return {
                "BIO_MEDIVAC": bio_v * 0.55,
                "BIO_TANK_LIB": bio_v * 0.45 + supp_v * 1.15,
                "MECH": max(0.0, mech_v - supp_v) * 0.8,
                "AIR_HARASS_BC": air_v,
            }
        return {
            "BIO_MEDIVAC": bio_v,
            "BIO_TANK_LIB": supp_v * 0.4 if bio_v >= 150.0 else 0.0,
            "MECH": mech_v,
            "AIR_HARASS_BC": air_v,
        }

    weights: dict[str, float] = {}
    for st in styles:
        w = sum(unit_counts.get(u, 0) * val for u, val in sigs[st].items())
        # Slightly boost specialized tech styles over basic Tier-1 core once committed
        if st != styles[0] and w >= 250.0:
            w *= 1.35
        weights[st] = float(w)
    return weights


def classify_army_style_at(
    ev: dict[str, Any],
    pid: int,
    race: str,
    t: int,
) -> tuple[str, dict[str, float]]:
    """Classify `pid`'s active army composition style at time `t` (strictly result-blind)."""
    counts: dict[str, int] = defaultdict(int)
    for u in ev["units"].values():
        u_pid, u_name, born_sec, died_sec = u[0], u[1], u[2], u[3]
        if u_pid != pid or born_sec is None or born_sec > t:
            continue
        if died_sec is not None and died_sec <= t:
            continue
        counts[u_name] += 1
    weights = _score_style_weights(race, counts)
    total = sum(weights.values())
    if total <= 0.0:
        default = RACE_STYLES[race][0]
        return default, {st: (1.0 if st == default else 0.0) for st in RACE_STYLES[race]}
    best = max(RACE_STYLES[race], key=lambda st: weights[st])
    shares = {st: round(weights[st] / total, 4) for st in RACE_STYLES[race]}
    return best, shares


def classify_target_style_window(
    ev: dict[str, Any],
    pid: int,
    race: str,
    t: int,
    window: int = 90,
) -> str:
    """Classify which army style `pid` invested in during `(t, t + window]`."""
    t_end = t + window
    counts: dict[str, int] = defaultdict(int)
    for u in ev["units"].values():
        u_pid, u_name, born_sec = u[0], u[1], u[2]
        if u_pid != pid or born_sec is None:
            continue
        if t < born_sec <= t_end:
            counts[u_name] += 1
    weights = _score_style_weights(race, counts)
    if sum(weights.values()) <= 0.0:
        # Fallback to current active style if no army/tech units finished in window
        cur, _ = classify_army_style_at(ev, pid, race, t)
        return cur
    return max(RACE_STYLES[race], key=lambda st: weights[st])


STYLE_STATE_KEYS: tuple[str, ...] = (
    "workers",
    "bases",
    "income",
    "bank",
    "army_val",
    "tech_val",
    "upgrades",
    "prod_buildings",
    "trade_eff",
    "frontline_pos_60s",
)


def build_style_state(
    snap: dict[str, Any],
    time_sec: float,
    our_race: str,
    opp_race: str,
    v_fow: float,
    cur_style: str,
    opp_scout_style: str | None = None,
) -> list[float]:
    """Build live-observable state vector for Layer 1 Army Style Director."""
    opp_p, opp_t, opp_z = fow._opp_race_flags(opp_race)
    our_styles = RACE_STYLES[our_race]
    cur_oh = [1.0 if cur_style == st else 0.0 for st in our_styles]
    opp_oh = [1.0 if opp_scout_style == st else 0.0 for st in ALL_STYLES]
    return (
        [float(snap.get(k, 0.0)) for k in STYLE_STATE_KEYS]
        + [float(time_sec), float(v_fow), opp_p, opp_t, opp_z]
        + cur_oh
        + opp_oh
    )


def _extract_style_rows(args: tuple[str, str, int | None, int, int]) -> list[dict[str, Any]]:
    """Worker-safe extractor for Layer 1 Army Style rows (no joblib calls inside worker)."""
    pool_label, rp_str, winner_override, target_window, horizon_sec = args
    ev = rf.load_replay_events(rp_str)
    if not ev:
        return []
    winner = ev.get("winner_pid")
    if winner not in (1, 2):
        winner = winner_override
    if winner not in (1, 2):
        return []
    dur = int(ev["length"])
    if dur < 240 + horizon_sec:
        return []
    r1 = (ev["players"][1]["race"] or "?")[0].upper()
    r2 = (ev["players"][2]["race"] or "?")[0].upper()
    if r1 not in ("P", "T", "Z") or r2 not in ("P", "T", "Z"):
        return []

    max_t = min(dur, 1080)
    cutoffs = list(range(240, max_t + 1, 60))
    # Ensure t + horizon_sec cutoffs exist too
    needed_t = sorted({t for t in cutoffs} | {t + horizon_sec for t in cutoffs if t + horizon_sec <= dur})
    pairs = {t: rf.extract_pair_at(ev, t) for t in needed_t}

    rows: list[dict[str, Any]] = []
    for t in cutoffs:
        th = t + horizon_sec
        if th not in pairs:
            continue
        p_now = pairs[t]
        p_h = pairs[th]
        # 60s-lagged scouted opponent style (realistic FoW scout memory)
        t_scout = max(180, t - 60)
        style_p1_now, _ = classify_army_style_at(ev, 1, r1, t)
        style_p2_now, _ = classify_army_style_at(ev, 2, r2, t)
        style_p1_lag, _ = classify_army_style_at(ev, 1, r1, t_scout)
        style_p2_lag, _ = classify_army_style_at(ev, 2, r2, t_scout)

        for pid in (1, 2):
            opp_pid = 3 - pid
            our_r = r1 if pid == 1 else r2
            opp_r = r2 if pid == 1 else r1
            cur_st = style_p1_now if pid == 1 else style_p2_now
            opp_st = style_p2_lag if pid == 1 else style_p1_lag
            tgt_st = classify_target_style_window(ev, pid, our_r, t, window=target_window)
            s_now = p_now[f"p{pid}"]
            intel = fow._combat_intel_at(ev, opp_pid, t)
            rows.append(
                {
                    "replay_id": Path(rp_str).name,
                    "pool": pool_label,
                    "pid": pid,
                    "won": 1.0 if winner == pid else 0.0,
                    "race": our_r,
                    "opp_race": opp_r,
                    "matchup": f"{our_r}v{opp_r}",
                    "t": t,
                    "cur_style": cur_st,
                    "opp_scout_style": opp_st,
                    "target_style": tgt_st,
                    "snap_now": {k: float(s_now.get(k, 0.0)) for k in STYLE_STATE_KEYS},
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


def run_army_style_eval(
    pools: list[tuple[str, Path]],
    workers: int = 4,
    save_model: bool = False,
    target_window: int = 90,
    horizon_sec: int = 150,
) -> dict[str, Any]:
    """Run Layer 1 Army Style matchup analysis, counter-matrix, and 5-fold DR-OPE."""
    tasks: list[tuple[str, str, int | None, int, int]] = []
    for label, pdir in pools:
        meta_w = fow._resolve_meta_winners(pdir)
        for rp in sorted(pdir.glob("*.SC2Replay")):
            parts = rp.stem.split("_")
            mid = parts[1] if len(parts) > 1 and parts[0] == "aa" else rp.stem
            tasks.append((label, str(rp), meta_w.get(mid), target_window, horizon_sec))

    rows: list[dict[str, Any]] = []
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for chunk in ex.map(_extract_style_rows, tasks, chunksize=8):
            rows.extend(chunk)
    if not rows:
        raise RuntimeError("No valid rows extracted for Layer 1 Army Style eval.")

    v_now = wpm.predict_win_prob_batch(
        [r["diff_now"] for r in rows], [r["pid"] for r in rows], [r["ctx_now"] for r in rows]
    )
    v_h = wpm.predict_win_prob_batch(
        [r["diff_h"] for r in rows], [r["pid"] for r in rows], [r["ctx_h"] for r in rows]
    )
    y_dv = np.asarray([float(vh) - float(vn) for vn, vh in zip(v_now, v_h)], dtype=np.float64)
    y_win = np.asarray([r["won"] for r in rows], dtype=np.float64)

    fow_b = fow.load_fow_bundle()
    X_fow = np.asarray([r["fow_vec"] for r in rows], dtype=np.float32)
    p_gb = fow_b["model"].predict_proba(X_fow)[:, 1]
    w_gb = float(fow_b.get("gbdt_weight", 0.80))
    v_fow = w_gb * p_gb + (1.0 - w_gb) * fow_b["logreg"].predict_proba(X_fow)[:, 1]

    # 1. Per-race 5-fold GroupKFold T-learner + DR-OPE
    race_ope: dict[str, Any] = {}
    saved_race_models: dict[str, dict[str, Any]] = {}
    matchup_table: dict[str, dict[str, Any]] = {}
    counter_matrix: dict[str, dict[str, Any]] = {}

    for race in ("P", "T", "Z"):
        r_idxs = [i for i, r in enumerate(rows) if r["race"] == race]
        if len(r_idxs) < 200:
            continue
        styles = RACE_STYLES[race]
        st_to_i = {s: i for i, s in enumerate(styles)}
        X_r = np.asarray(
            [
                build_style_state(
                    rows[i]["snap_now"],
                    rows[i]["t"],
                    race,
                    rows[i]["opp_race"],
                    float(v_fow[i]),
                    rows[i]["cur_style"],
                    rows[i]["opp_scout_style"],
                )
                for i in r_idxs
            ],
            dtype=np.float32,
        )
        a_r = np.asarray([st_to_i[rows[i]["target_style"]] for i in r_idxs], dtype=np.int32)
        y_r = y_dv[r_idxs]
        w_r = y_win[r_idxs]
        g_r = np.asarray([rows[i]["replay_id"] for i in r_idxs])
        mu_r = np.asarray([rows[i]["matchup"] for i in r_idxs])
        opp_st_r = np.asarray([rows[i]["opp_scout_style"] for i in r_idxs])

        cur_idx_r = np.asarray([st_to_i[rows[i]["cur_style"]] for i in r_idxs], dtype=np.int32)
        gkf = GroupKFold(n_splits=5)
        cf_q = np.zeros((len(r_idxs), len(styles)), dtype=np.float64)
        prop = np.zeros((len(r_idxs), len(styles)), dtype=np.float64)

        def _make_style_q() -> HistGradientBoostingRegressor:
            return HistGradientBoostingRegressor(
                max_iter=120,
                learning_rate=0.04,
                max_leaf_nodes=12,
                min_samples_leaf=65,
                l2_regularization=10.0,
                random_state=42,
            )

        for tr_i, va_i in gkf.split(X_r, y_r, g_r):
            for s_i in range(len(styles)):
                tr_s = tr_i[a_r[tr_i] == s_i]
                if len(tr_s) < 25:
                    cf_q[va_i, s_i] = float(np.mean(y_r[tr_i]))
                else:
                    qm = _make_style_q().fit(X_r[tr_s], y_r[tr_s])
                    cf_q[va_i, s_i] = qm.predict(X_r[va_i])
            em = HistGradientBoostingClassifier(
                max_iter=120,
                learning_rate=0.05,
                max_leaf_nodes=16,
                min_samples_leaf=45,
                l2_regularization=3.0,
                random_state=42,
            ).fit(X_r[tr_i], a_r[tr_i])
            probs = em.predict_proba(X_r[va_i])
            for col_j, cls_id in enumerate(em.classes_):
                prop[va_i, int(cls_id)] = probs[:, col_j]

        style_counts = [int(np.sum(a_r == s_i)) for s_i in range(len(styles))]
        shrinkage_k = 600.0
        q_clip = 0.10
        switch_margin = 0.015

        cf_q_shrunk = apply_eb_shrinkage(cf_q, style_counts, shrinkage_k=shrinkage_k, q_clip=q_clip)
        psi_dr = mde.doubly_robust_scores(y_r, a_r, cf_q, prop, clip=0.08)

        pi_raw = np.argmax(cf_q, axis=1)
        pi_stab = np.asarray(
            [
                select_style_with_hysteresis(cf_q_shrunk[i], int(cur_idx_r[i]), switch_margin=switch_margin)
                for i in range(len(r_idxs))
            ],
            dtype=np.int32,
        )

        diffs_raw = psi_dr[np.arange(len(r_idxs)), pi_raw] - y_r
        diffs_stab = psi_dr[np.arange(len(r_idxs)), pi_stab] - y_r
        lift_raw = float(np.mean(diffs_raw))
        se_raw = float(np.std(diffs_raw, ddof=1) / np.sqrt(len(r_idxs)))
        lift_stab = float(np.mean(diffs_stab))
        se_stab = float(np.std(diffs_stab, ddof=1) / np.sqrt(len(r_idxs)))

        race_ope[race] = {
            "n": len(r_idxs),
            "style_counts": {styles[i]: style_counts[i] for i in range(len(styles))},
            "shrinkage_weights": {
                styles[i]: round(style_counts[i] / (style_counts[i] + shrinkage_k), 3)
                for i in range(len(styles))
            },
            "raw_dr_lift_dv150_pp": round(lift_raw * 100.0, 2),
            "raw_se_pp": round(se_raw * 100.0, 2),
            "raw_z_score": round(lift_raw / se_raw if se_raw > 1e-12 else 0.0, 2),
            "raw_switch_rate": round(float(np.mean(pi_raw != cur_idx_r)), 3),
            "dr_lift_dv150_pp": round(lift_stab * 100.0, 2),
            "se_pp": round(se_stab * 100.0, 2),
            "z_score": round(lift_stab / se_stab if se_stab > 1e-12 else 0.0, 2),
            "stabilized_switch_rate": round(float(np.mean(pi_stab != cur_idx_r)), 3),
            "behavior_dist": {styles[i]: round(float(np.mean(a_r == i)), 3) for i in range(len(styles))},
            "policy_dist": {styles[i]: round(float(np.mean(pi_stab == i)), 3) for i in range(len(styles))},
        }

        # Matchup table: win rate & DR mean Delta_V150 per style
        for mu in sorted(set(mu_r)):
            m_mu = mu_r == mu
            matchup_table[mu] = {}
            for s_i, st in enumerate(styles):
                m_st = m_mu & (a_r == s_i)
                n_st = int(np.sum(m_st))
                matchup_table[mu][st] = {
                    "n": n_st,
                    "share": round(n_st / max(int(np.sum(m_mu)), 1), 3),
                    "win_rate": round(float(np.mean(w_r[m_st])), 3) if n_st >= 10 else None,
                    "dr_dv150_pp": round(float(np.mean(psi_dr[m_mu, s_i])) * 100.0, 2),
                }

        # Counter-matrix: given matchup + scouted opponent style -> DR mean Delta_V150 for each of our styles
        for mu in sorted(set(mu_r)):
            opp_r = mu.split("v")[1]
            counter_matrix[mu] = {}
            for opp_st in RACE_STYLES[opp_r]:
                m_c = (mu_r == mu) & (opp_st_r == opp_st)
                n_c = int(np.sum(m_c))
                if n_c < 40:
                    continue
                dr_means = {styles[s_i]: round(float(np.mean(psi_dr[m_c, s_i])) * 100.0, 2) for s_i in range(len(styles))}
                best_counter = max(dr_means, key=lambda k: dr_means[k])
                counter_matrix[mu][opp_st] = {
                    "n": n_c,
                    "best_counter": best_counter,
                    "dr_dv150_pp": dr_means,
                }

        if save_model:
            models_r: dict[str, HistGradientBoostingRegressor] = {}
            for s_i, st in enumerate(styles):
                m_s = a_r == s_i
                qm = _make_style_q()
                if int(np.sum(m_s)) >= 25:
                    qm.fit(X_r[m_s], y_r[m_s])
                else:
                    qm.fit(X_r, y_r)
                models_r[st] = qm
            saved_race_models[race] = models_r

    if save_model:
        bundle = {
            "version": "army_style_director_v2_shrunk",
            "horizon_sec": horizon_sec,
            "target_window": target_window,
            "race_styles": {r: list(v) for r, v in RACE_STYLES.items()},
            "style_counts_by_race": {
                r: [race_ope[r]["style_counts"][st] for st in RACE_STYLES[r]]
                for r in race_ope
            },
            "shrinkage_k": 600.0,
            "q_clip": 0.10,
            "switch_margin_pp": 1.5,
            "models_by_race": saved_race_models,
            "n_replays": int(len({r["replay_id"] for r in rows})),
            "n_states": int(len(rows)),
        }
        joblib.dump(bundle, ARMY_STYLE_MODEL_PATH, compress=3)

    return {
        "n_replays": int(len({r["replay_id"] for r in rows})),
        "n_states": int(len(rows)),
        "horizon_sec": horizon_sec,
        "target_window": target_window,
        "race_ope": race_ope,
        "matchup_table": matchup_table,
        "counter_matrix": counter_matrix,
    }


def apply_eb_shrinkage(
    q_mat: np.ndarray,
    style_counts: list[int],
    *,
    shrinkage_k: float = 600.0,
    q_clip: float = 0.10,
) -> np.ndarray:
    """Apply Empirical-Bayes shrinkage & outlier clipping to per-style Q predictions.

    Shrinks each style's advantage over the state mean toward 0 by `n_s / (n_s + k)`,
    preventing sparse-style variance spikes (e.g. +15 pp on rare styles).
    """
    arr = np.asarray(q_mat, dtype=np.float64)
    squeeze = arr.ndim == 1
    if squeeze:
        arr = arr[None, :]
    clipped = np.clip(arr, -q_clip, q_clip)
    weights = np.asarray([n / (n + shrinkage_k) for n in style_counts], dtype=np.float64)[None, :]
    row_mean = np.mean(clipped, axis=1, keepdims=True)
    shrunk = row_mean + weights * (clipped - row_mean)
    return shrunk[0] if squeeze else shrunk


def select_style_with_hysteresis(
    q_row: np.ndarray,
    cur_style_idx: int,
    *,
    switch_margin: float = 0.015,
) -> int:
    """Keep `cur_style_idx` unless another style beats it by at least `switch_margin`."""
    best_i = int(np.argmax(q_row))
    if best_i != cur_style_idx and (float(q_row[best_i]) - float(q_row[cur_style_idx])) < switch_margin:
        return cur_style_idx
    return best_i


def load_army_style_bundle() -> dict[str, Any]:
    """Load saved Layer 1 Army Style Director bundle (cached)."""
    global _CACHED_STYLE_BUNDLE
    if _CACHED_STYLE_BUNDLE is None:
        if not ARMY_STYLE_MODEL_PATH.exists():
            raise FileNotFoundError(
                f"Army style director not found at {ARMY_STYLE_MODEL_PATH}. Train with --save-model."
            )
        _CACHED_STYLE_BUNDLE = joblib.load(ARMY_STYLE_MODEL_PATH)
    return _CACHED_STYLE_BUNDLE


def recommend_army_style(
    snap: dict[str, Any],
    time_sec: float,
    our_race: str,
    opp_race: str,
    current_style: str | None = None,
    *,
    scout_opp_style: str | None = None,
    combat_intel: dict[str, float] | None = None,
    scout_intel: dict[str, float] | None = None,
    switch_margin_pp: float | None = None,
    bundle: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Live Fog-of-War Layer 1 recommendation with EB shrinkage & transition hysteresis."""
    b = bundle if bundle is not None else load_army_style_bundle()
    r = our_race[0].upper()
    styles = RACE_STYLES[r]
    cur = current_style if current_style in styles else styles[0]
    cur_idx = styles.index(cur)
    v_fow = fow.predict_fow_win_prob(
        snap, time_sec, opp_race, combat_intel=combat_intel, scout_intel=scout_intel
    )
    x_vec = np.asarray(
        [build_style_state(snap, time_sec, r, opp_race, v_fow, cur, scout_opp_style)],
        dtype=np.float32,
    )
    models = b["models_by_race"][r]
    q_raw = np.asarray([float(models[st].predict(x_vec)[0]) for st in styles], dtype=np.float64)

    counts = b.get("style_counts_by_race", {}).get(r)
    if counts is not None:
        q_eff = apply_eb_shrinkage(
            q_raw,
            counts,
            shrinkage_k=float(b.get("shrinkage_k", 600.0)),
            q_clip=float(b.get("q_clip", 0.10)),
        )
    else:
        q_eff = q_raw

    margin = (
        float(switch_margin_pp) / 100.0
        if switch_margin_pp is not None
        else float(b.get("switch_margin_pp", 1.5)) / 100.0
    )
    chosen_idx = select_style_with_hysteresis(q_eff, cur_idx, switch_margin=margin)
    raw_best_idx = int(np.argmax(q_eff))
    q_map = {st: round(float(q_eff[i]), 5) for i, st in enumerate(styles)}
    return {
        "target_style": styles[chosen_idx],
        "raw_best_style": styles[raw_best_idx],
        "current_style": cur,
        "switched": bool(chosen_idx != cur_idx),
        "switch_gain_pp": round((float(q_eff[chosen_idx]) - float(q_eff[cur_idx])) * 100.0, 2),
        "scout_opp_style": scout_opp_style,
        "v_fow": round(v_fow, 4),
        "q_dv150": q_map,
    }


def _parse_pool(spec: str) -> tuple[str, Path]:
    if ":" in spec:
        label, path = spec.split(":", 1)
        return label, Path(path)
    p = Path(spec)
    return p.name, p


def main() -> None:
    ap = argparse.ArgumentParser(description="Layer 1: Strategic Army Style Director & Counter-Matrix")
    ap.add_argument("--pool", action="append", required=True)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--save-model", action="store_true")
    ap.add_argument("--out-json", type=str, default="")
    args = ap.parse_args()

    pools = [_parse_pool(s) for s in args.pool]
    rep = run_army_style_eval(pools, workers=args.workers, save_model=args.save_model)
    if args.out_json:
        Path(args.out_json).write_text(json.dumps(rep, indent=2))
    print(json.dumps(rep, indent=2))


if __name__ == "__main__":
    main()
