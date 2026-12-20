"""Replay Combat Win Predictor v2 — Omniscient + Fog-of-War (`analysis/combat_model.py`).

Predicts pre-fight combat outcome (`p_win_fight` and `expected_log_trade`) from
strictly pre-fight (`t_start - 5s`) state, fine-grained unit-role composition,
upgrades, momentum/reinforcements, static defense, and spatial fight zone.

Includes TWO calibrated models in one bundle (`analysis/combat_win_model.joblib`):
  1. **Omniscient (`clf`, `reg`)**: Ground-truth pre-fight evaluation with exact
     player-swap antisymmetry (`p(P1) + p(P2) == 1.0`, `exp_lt(P1) + exp_lt(P2) == 0.0`).
     Separates `BAD_FIGHT_SELECTION` vs `MICRO_THROW` vs `MICRO_OUTPLAY`.
  2. **Fog-of-War (`fow_clf`, `fow_reg`)**: Strictly FoW-legal pre-fight predictor
     using only our own state + 60s-lagged scout memory (`fow._scout_memory_at`) +
     `scout_age_sec`. Usable live in bots (`< 1 ms`) and in post-game coaching to
     detect `BLINDSIDED_UNSCOUTED` traps (`p_win_fight_fow - p_win_fight >= 0.22`).

Invariants:
  - Online-only training pool (AI Arena + Human Pro; zero Blizzard A.I. / local).
  - Spatial + temporal engagement clustering (`gap_sec <= 12`, `max_dist <= 28` tiles).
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
from sklearn.metrics import accuracy_score, brier_score_loss, mean_absolute_error, r2_score, roc_auc_score
from sklearn.model_selection import GroupKFold

_ANALYSIS_DIR = Path(__file__).resolve().parent
if str(_ANALYSIS_DIR) not in sys.path:
    sys.path.insert(0, str(_ANALYSIS_DIR))

import fow_win_prob as fow
import multilabel_macro as mlm
import replay_features as rf

MODEL_PATH = _ANALYSIS_DIR / "combat_win_model.joblib"

_CASTER_UNITS = frozenset({
    "HighTemplar", "Disruptor", "Sentry", "Oracle", "Ghost", "Raven", "Viper", "Infestor",
})
_TIER3_CAPITAL_UNITS = frozenset({
    "Carrier", "Tempest", "Mothership", "Colossus", "Battlecruiser", "Thor", "ThorAP", "BroodLord", "Ultralisk",
})
_HEAVY_GROUND_UNITS = frozenset({
    "Immortal", "Archon", "Stalker", "SiegeTank", "SiegeTankSieged", "Marauder", "Cyclone", "Hellbat",
    "Roach", "Ravager", "Lurker", "LurkerMP", "LurkerMPBurrowed",
})
_LIGHT_SWARM_UNITS = frozenset({
    "Zealot", "Adept", "Marine", "Reaper", "Hellion", "Zergling", "Baneling", "Hydralisk",
})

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
    # Coarse composition counters (antisymmetric)
    "log_splash_ratio",
    "siege_zone_diff",
    "log_air_ratio",
    "air_uncontested_diff",
    "log_anti_air_ratio",
    "cloak_uncontested_diff",
    "anti_armored_edge_diff",
    "anti_light_edge_diff",
    # Fine-grained unit-role composition & casters (antisymmetric)
    "log_caster_ratio",
    "log_tier3_capital_ratio",
    "log_heavy_ground_ratio",
    "log_light_swarm_ratio",
    "spell_ab_rate_diff",
    # Static def, momentum & reinforcements (antisymmetric)
    "log_static_def_ratio",
    "bank_diff",
    "supply_block_diff",
    "recent_trade_60s_diff",
    "delta_army_60s_diff",
    "army_drawdown_diff",
    "home_deaths_60s_diff",
    "log_prod_buildings_ratio",
    "apm_recent_60s_diff",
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

FOW_COMBAT_FEATURE_KEYS: tuple[str, ...] = (
    "rel_pos_centered",
    "zone_sign",
    "local_own_static_def",
    "fight_time_min",
    "our_army_log",
    "our_active_army_log",
    "our_army_supply",
    "our_army_share",
    "our_in_prog_army_k",
    "our_combat_upgrades",
    "our_upgrades",
    "our_tech_log",
    "our_splash_log",
    "our_siege_zone_k",
    "our_air_log",
    "our_anti_air_log",
    "our_detector_log",
    "our_caster_log",
    "our_tier3_log",
    "our_heavy_ground_log",
    "our_light_swarm_log",
    "our_bank_k",
    "our_supply_block",
    "our_recent_trade_k",
    "our_delta_army_60s_k",
    "our_army_drawdown",
    "our_home_deaths_60s_k",
    "our_prod_buildings",
    "our_bases",
    "our_workers",
    "our_is_p",
    "our_is_t",
    "our_is_z",
    "opp_is_p",
    "opp_is_t",
    "opp_is_z",
    # 60s-lagged scout memory (strictly FoW-legal)
    "scouted_enemy_bases",
    "scouted_base_diff",
    "scouted_enemy_tech_tier",
    "scouted_enemy_air",
    "scouted_enemy_cloak",
    "scouted_army_log",
    "log_our_vs_scouted_army",
    "scout_age_sec",
)

_MODEL_CACHE: dict[str, Any] | None = None


def _log_ratio(a: float, b: float, pad: float) -> float:
    return math.log(max(0.0, float(a)) + pad) - math.log(max(0.0, float(b)) + pad)


def cluster_engagements(
    deaths: list[tuple[Any, ...]],
    *,
    gap_sec: int = 12,
    max_dist: float | None = None,
) -> list[list[tuple[Any, ...]]]:
    """Cluster death_events by time (<= gap_sec) and optional spatial proximity (<= max_dist tiles)."""
    ordered = sorted((d for d in deaths if d[1] in (1, 2)), key=lambda x: x[0])
    if not ordered:
        return []

    if max_dist is None:
        clusters: list[list[tuple[Any, ...]]] = []
        cur: list[tuple[Any, ...]] = []
        for d in ordered:
            if not cur or (d[0] - cur[-1][0]) <= gap_sec:
                cur.append(d)
            else:
                clusters.append(cur)
                cur = [d]
        if cur:
            clusters.append(cur)
        return clusters

    # Active clusters: each stores [events, last_sec, sum_x, sum_y, n_xy]
    active: list[list[Any]] = []
    finished: list[list[tuple[Any, ...]]] = []

    for d in ordered:
        sec, _, _, dx, dy = d[0], d[1], d[2], d[3], d[4]
        has_xy = dx is not None and dy is not None

        # Flush expired clusters
        still_active: list[list[Any]] = []
        for ac in active:
            if (sec - ac[1]) > gap_sec:
                finished.append(ac[0])
            else:
                still_active.append(ac)
        active = still_active

        # Find closest active cluster within max_dist
        best_ac = None
        best_dist = float("inf")
        for ac in active:
            if has_xy and ac[4] > 0:
                cx, cy = ac[2] / ac[4], ac[3] / ac[4]
                dist = math.hypot(dx - cx, dy - cy)
                if dist <= max_dist and dist < best_dist:
                    best_dist = dist
                    best_ac = ac
            elif not has_xy or ac[4] == 0:
                # Fallback to temporal match when coordinates are absent
                if best_ac is None:
                    best_ac = ac
                    best_dist = 0.0

        if best_ac is not None:
            best_ac[0].append(d)
            best_ac[1] = sec
            if has_xy:
                best_ac[2] += float(dx)
                best_ac[3] += float(dy)
                best_ac[4] += 1
        else:
            active.append([[d], sec, float(dx) if has_xy else 0.0, float(dy) if has_xy else 0.0, 1 if has_xy else 0])

    for ac in active:
        finished.append(ac[0])
    finished.sort(key=lambda cl: cl[0][0])
    return finished


def extract_role_buckets(ev: dict[str, Any], pid: int, cutoff: int) -> dict[str, float]:
    """Compute alive unit-role resource values at `cutoff` for `pid` from `ev['units']`."""
    caster = tier3 = heavy = light = 0.0
    for u in ev.get("units", {}).values():
        u_pid, uname, born_s, died_s = u[0], u[1], u[2], u[3]
        if u_pid != pid or born_s is None or born_s > cutoff:
            continue
        if died_s is not None and died_s <= cutoff:
            continue
        v = float(rf.val(uname))
        if v <= 0.0:
            continue
        if uname in _CASTER_UNITS:
            caster += v
        if uname in _TIER3_CAPITAL_UNITS:
            tier3 += v
        if uname in _HEAVY_GROUND_UNITS:
            heavy += v
        if uname in _LIGHT_SWARM_UNITS:
            light += v
    return {
        "caster_val": caster,
        "tier3_capital_val": tier3,
        "heavy_ground_val": heavy,
        "light_swarm_val": light,
    }


def extract_combat_feature_pair(
    s_own: dict[str, Any],
    s_opp: dict[str, Any],
    *,
    t_start: int,
    avg_pos: float,
    zone: str,
    b_own: dict[str, float] | None = None,
    b_opp: dict[str, float] | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Build exact-antisymmetric `(x_own, x_opp)` pre-fight feature vectors (41 features)."""
    bo = b_own or {}
    bp = b_opp or {}

    def _vec(a: dict[str, Any], b: dict[str, Any], ba: dict[str, float], bb: dict[str, float], pos: float, z: str) -> np.ndarray:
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
            _log_ratio(float(ba.get("caster_val", 0.0)), float(bb.get("caster_val", 0.0)), 150.0),
            _log_ratio(float(ba.get("tier3_capital_val", 0.0)), float(bb.get("tier3_capital_val", 0.0)), 200.0),
            _log_ratio(float(ba.get("heavy_ground_val", 0.0)), float(bb.get("heavy_ground_val", 0.0)), 200.0),
            _log_ratio(float(ba.get("light_swarm_val", 0.0)), float(bb.get("light_swarm_val", 0.0)), 200.0),
            float(a.get("spell_ab_rate", 0.0)) - float(b.get("spell_ab_rate", 0.0)),
            _log_ratio(a_sd, b_sd, 150.0),
            (float(a.get("bank", 0.0)) - float(b.get("bank", 0.0))) / 1000.0,
            float(a.get("supply_block_frac", 0.0)) - float(b.get("supply_block_frac", 0.0)),
            (float(a.get("recent_trade_60s", 0.0)) - float(b.get("recent_trade_60s", 0.0))) / 1000.0,
            (float(a.get("delta_army_60s", 0.0)) - float(b.get("delta_army_60s", 0.0))) / 1000.0,
            float(a.get("army_drawdown", 0.0)) - float(b.get("army_drawdown", 0.0)),
            (float(a.get("home_deaths_60s", 0.0)) - float(b.get("home_deaths_60s", 0.0))) / 1000.0,
            _log_ratio(float(a.get("prod_buildings", 0.0)), float(b.get("prod_buildings", 0.0)), 2.0),
            (float(a.get("apm_recent_60s", 0.0)) - float(b.get("apm_recent_60s", 0.0))) / 100.0,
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
    return _vec(s_own, s_opp, bo, bp, avg_pos, zone), _vec(s_opp, s_own, bp, bo, 1.0 - float(avg_pos), opp_zone)


def extract_fow_combat_features(
    s_own: dict[str, Any],
    *,
    t_start: int,
    avg_pos: float,
    zone: str,
    opp_race: str,
    b_own: dict[str, float] | None = None,
    scout_mem: dict[str, float] | None = None,
    scout_age_sec: float = 60.0,
) -> np.ndarray:
    """Build strictly FoW-legal pre-fight feature vector (own state + 60s-lagged scout memory)."""
    bo = b_own or {}
    sm = scout_mem or {}
    z_sign = 1.0 if zone == "ENEMY" else (-1.0 if zone == "HOME" else 0.0)
    local_own_sd = (float(s_own.get("static_def_val", 0.0)) / 500.0) if zone == "HOME" else 0.0
    our_army = max(0.0, float(s_own.get("army_val", 0.0)))
    sc_army = max(0.0, float(sm.get("scouted_army_val_lag60", 0.0)))
    sc_bases = float(sm.get("scouted_enemy_bases", 1.0))
    our_bases = float(s_own.get("bases", 1.0))
    or_u = (opp_race or "?")[0].upper()

    vals = [
        float(avg_pos) - 0.5,
        z_sign,
        local_own_sd,
        float(t_start) / 60.0,
        math.log(our_army + 200.0),
        math.log(max(0.0, float(s_own.get("active_army", our_army))) + 200.0),
        float(s_own.get("army_supply", 0.0)),
        float(s_own.get("army_share", 0.0)),
        float(s_own.get("in_prog_army", 0.0)) / 1000.0,
        float(s_own.get("combat_upgrades", 0.0)),
        float(s_own.get("upgrades", 0.0)),
        math.log(max(0.0, float(s_own.get("tech_val", 0.0))) + 200.0),
        math.log(max(0.0, float(s_own.get("splash_val", 0.0))) + 150.0),
        float(s_own.get("siege_zone_val", 0.0)) / 500.0,
        math.log(max(0.0, float(s_own.get("air_army_val", 0.0))) + 150.0),
        math.log(max(0.0, float(s_own.get("anti_air_val", 0.0))) + 150.0),
        math.log(max(0.0, float(s_own.get("detector_val", 0.0))) + 50.0),
        math.log(max(0.0, float(bo.get("caster_val", 0.0))) + 150.0),
        math.log(max(0.0, float(bo.get("tier3_capital_val", 0.0))) + 200.0),
        math.log(max(0.0, float(bo.get("heavy_ground_val", 0.0))) + 200.0),
        math.log(max(0.0, float(bo.get("light_swarm_val", 0.0))) + 200.0),
        float(s_own.get("bank", 0.0)) / 1000.0,
        float(s_own.get("supply_block_frac", 0.0)),
        float(s_own.get("recent_trade_60s", 0.0)) / 1000.0,
        float(s_own.get("delta_army_60s", 0.0)) / 1000.0,
        float(s_own.get("army_drawdown", 0.0)),
        float(s_own.get("home_deaths_60s", 0.0)) / 1000.0,
        float(s_own.get("prod_buildings", 0.0)),
        our_bases,
        float(s_own.get("workers", 0.0)),
        float(s_own.get("is_protoss", 0.0)),
        float(s_own.get("is_terran", 0.0)),
        float(s_own.get("is_zerg", 0.0)),
        1.0 if or_u == "P" else 0.0,
        1.0 if or_u == "T" else 0.0,
        1.0 if or_u == "Z" else 0.0,
        sc_bases,
        our_bases - sc_bases,
        float(sm.get("scouted_enemy_tech_tier", 1.0)),
        float(sm.get("scouted_enemy_air", 0.0)),
        float(sm.get("scouted_enemy_cloak", 0.0)),
        math.log(sc_army + 200.0),
        math.log(our_army + 200.0) - math.log(sc_army + 200.0),
        float(min(scout_age_sec, 300.0)),
    ]
    return np.asarray(vals, dtype=np.float64)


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
    b_own: dict[str, float] | None = None,
    b_opp: dict[str, float] | None = None,
    bundle: dict[str, Any] | None = None,
) -> dict[str, float] | None:
    """Predict exact-antisymmetric omniscient pre-fight `p_win_fight` and `expected_log_trade`."""
    mdl = bundle if bundle is not None else load_combat_model()
    if mdl is None:
        return None
    x_own, x_opp = extract_combat_feature_pair(
        s_own, s_opp, t_start=t_start, avg_pos=avg_pos, zone=zone, b_own=b_own, b_opp=b_opp
    )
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


def predict_combat_fow(
    s_own: dict[str, Any],
    *,
    t_start: int,
    avg_pos: float,
    zone: str,
    opp_race: str,
    b_own: dict[str, float] | None = None,
    scout_mem: dict[str, float] | None = None,
    scout_age_sec: float = 60.0,
    bundle: dict[str, Any] | None = None,
) -> dict[str, float] | None:
    """Predict strictly FoW-legal pre-fight `p_win_fight_fow` and `expected_log_trade_fow` (<1 ms)."""
    mdl = bundle if bundle is not None else load_combat_model()
    if mdl is None or "fow_clf" not in mdl:
        return None
    x = extract_fow_combat_features(
        s_own,
        t_start=t_start,
        avg_pos=avg_pos,
        zone=zone,
        opp_race=opp_race,
        b_own=b_own,
        scout_mem=scout_mem,
        scout_age_sec=scout_age_sec,
    ).reshape(1, -1)
    p_win = float(mdl["fow_clf"].predict_proba(x)[0, 1])
    exp_lt = float(mdl["fow_reg"].predict(x)[0])
    return {
        "p_win_fight_fow": round(p_win, 4),
        "expected_log_trade_fow": round(exp_lt, 4),
        "expected_trade_ratio_fow": round(float(math.exp(exp_lt)), 2),
    }


def _extract_fights_from_replay(args: tuple[str, str]) -> list[dict[str, Any]]:
    """Worker function: extract spatial+temporal fights & Omniscient + FoW features from one online replay."""
    rp_str, source = args
    try:
        ev = rf.load_replay_events(rp_str)
    except Exception:
        return []
    if not ev or int(ev.get("length", 0)) < 180:
        return []

    clusters = cluster_engagements(ev.get("death_events", []), gap_sec=12)
    if not clusters:
        return []

    m1 = ev.get("main_loc", {}).get(1)
    m2 = ev.get("main_loc", {}).get(2)
    r1 = (ev["players"][1].get("race") or "?")[0].upper()
    r2 = (ev["players"][2].get("race") or "?")[0].upper()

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
        zone1 = "HOME" if avg_pos < 0.36 else ("ENEMY" if avg_pos > 0.64 else "MID")
        zone2 = "HOME" if zone1 == "ENEMY" else ("ENEMY" if zone1 == "HOME" else "MID")
        pre_t = max(30, t_s - 5)
        try:
            pair = rf.extract_pair_at(ev, pre_t)
        except Exception:
            continue

        b1 = extract_role_buckets(ev, 1, pre_t)
        b2 = extract_role_buckets(ev, 2, pre_t)
        x1, x2 = extract_combat_feature_pair(
            pair["p1"], pair["p2"], t_start=t_s, avg_pos=avg_pos, zone=zone1, b_own=b1, b_opp=b2
        )

        sm1 = fow._scout_memory_at(ev, 2, pre_t)
        sm2 = fow._scout_memory_at(ev, 1, pre_t)
        sa1 = mlm.compute_scout_age_sec(ev, 1, pre_t)
        sa2 = mlm.compute_scout_age_sec(ev, 2, pre_t)
        xf1 = extract_fow_combat_features(
            pair["p1"], t_start=t_s, avg_pos=avg_pos, zone=zone1, opp_race=r2, b_own=b1, scout_mem=sm1, scout_age_sec=sa1
        )
        xf2 = extract_fow_combat_features(
            pair["p2"], t_start=t_s, avg_pos=1.0 - avg_pos, zone=zone2, opp_race=r1, b_own=b2, scout_mem=sm2, scout_age_sec=sa2
        )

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
                "xf1": xf1,
                "xf2": xf2,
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
    """Train & 5-fold GroupKFold-validate both Omniscient v2 and FoW Combat Win Predictors."""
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

    n_f = len(fights)
    X1 = np.vstack([f["x1"] for f in fights])
    X2 = np.vstack([f["x2"] for f in fights])
    XF1 = np.vstack([f["xf1"] for f in fights])
    XF2 = np.vstack([f["xf2"] for f in fights])
    lt = np.asarray([f["log_trade"] for f in fights], dtype=np.float64)
    y_dec_mask = np.asarray([f["is_decisive"] for f in fights], dtype=bool)
    y1 = np.asarray([f["y_p1"] for f in fights], dtype=np.int32)
    groups = np.asarray([f["replay"] for f in fights])
    sources = np.asarray([f["source"] for f in fights])

    gkf = GroupKFold(n_splits=5)
    oof_p = np.zeros(n_f, dtype=np.float64)
    oof_lt = np.zeros(n_f, dtype=np.float64)
    oof_fow_p = np.zeros(n_f, dtype=np.float64)
    oof_fow_lt = np.zeros(n_f, dtype=np.float64)

    clf_params = dict(
        max_iter=300,
        learning_rate=0.04,
        max_leaf_nodes=24,
        min_samples_leaf=75,
        l2_regularization=8.0,
        random_state=42,
    )
    reg_params = dict(
        max_iter=300,
        learning_rate=0.04,
        max_leaf_nodes=24,
        min_samples_leaf=75,
        l2_regularization=8.0,
        random_state=42,
    )

    for tr_idx, va_idx in gkf.split(X1, y1, groups):
        tr_dec = tr_idx[y_dec_mask[tr_idx]]

        # 1. Omniscient classifier & regressor
        clf = HistGradientBoostingClassifier(**clf_params)
        clf.fit(np.vstack([X1[tr_dec], X2[tr_dec]]), np.concatenate([y1[tr_dec], 1 - y1[tr_dec]]))
        oof_p[va_idx] = 0.5 * (clf.predict_proba(X1[va_idx])[:, 1] + (1.0 - clf.predict_proba(X2[va_idx])[:, 1]))

        reg = HistGradientBoostingRegressor(**reg_params)
        reg.fit(np.vstack([X1[tr_idx], X2[tr_idx]]), np.concatenate([lt[tr_idx], -lt[tr_idx]]))
        oof_lt[va_idx] = 0.5 * (reg.predict(X1[va_idx]) - reg.predict(X2[va_idx]))

        # 2. Fog-of-War classifier & regressor (evaluated strictly from P1's FoW view)
        fclf = HistGradientBoostingClassifier(**clf_params)
        fclf.fit(np.vstack([XF1[tr_dec], XF2[tr_dec]]), np.concatenate([y1[tr_dec], 1 - y1[tr_dec]]))
        oof_fow_p[va_idx] = fclf.predict_proba(XF1[va_idx])[:, 1]

        freg = HistGradientBoostingRegressor(**reg_params)
        freg.fit(np.vstack([XF1[tr_idx], XF2[tr_idx]]), np.concatenate([lt[tr_idx], -lt[tr_idx]]))
        oof_fow_lt[va_idx] = freg.predict(XF1[va_idx])

    dec_y = y1[y_dec_mask]
    dec_p = oof_p[y_dec_mask]
    dec_fp = oof_fow_p[y_dec_mask]
    dec_src = sources[y_dec_mask]
    aa_mask = dec_src == "aa"
    hu_mask = dec_src == "human"

    metrics = {
        "n_replays": int(len(set(groups))),
        "n_fights_total": int(n_f),
        "n_fights_decisive": int(np.sum(y_dec_mask)),
        "overall_auc": round(float(roc_auc_score(dec_y, dec_p)), 4),
        "overall_acc": round(float(accuracy_score(dec_y, dec_p >= 0.5)), 4),
        "aa_auc": round(float(roc_auc_score(dec_y[aa_mask], dec_p[aa_mask])), 4) if np.any(aa_mask) else None,
        "aa_acc": round(float(accuracy_score(dec_y[aa_mask], dec_p[aa_mask] >= 0.5)), 4) if np.any(aa_mask) else None,
        "human_auc": round(float(roc_auc_score(dec_y[hu_mask], dec_p[hu_mask])), 4) if np.any(hu_mask) else None,
        "human_acc": round(float(accuracy_score(dec_y[hu_mask], dec_p[hu_mask] >= 0.5)), 4) if np.any(hu_mask) else None,
        "overall_ece": round(_ece(dec_y, dec_p), 4),
        "overall_brier": round(float(brier_score_loss(dec_y, dec_p)), 4),
        "log_trade_r2": round(float(r2_score(lt, oof_lt)), 4),
        "log_trade_mae": round(float(mean_absolute_error(lt, oof_lt)), 4),
        # Fog-of-War model metrics
        "fow_overall_auc": round(float(roc_auc_score(dec_y, dec_fp)), 4),
        "fow_overall_acc": round(float(accuracy_score(dec_y, dec_fp >= 0.5)), 4),
        "fow_aa_auc": round(float(roc_auc_score(dec_y[aa_mask], dec_fp[aa_mask])), 4) if np.any(aa_mask) else None,
        "fow_aa_acc": round(float(accuracy_score(dec_y[aa_mask], dec_fp[aa_mask] >= 0.5)), 4) if np.any(aa_mask) else None,
        "fow_human_auc": round(float(roc_auc_score(dec_y[hu_mask], dec_fp[hu_mask])), 4) if np.any(hu_mask) else None,
        "fow_overall_ece": round(_ece(dec_y, dec_fp), 4),
        "fow_log_trade_r2": round(float(r2_score(lt, oof_fow_lt)), 4),
    }

    # Final models on 100% of online fights
    final_clf = HistGradientBoostingClassifier(**clf_params)
    final_clf.fit(np.vstack([X1[y_dec_mask], X2[y_dec_mask]]), np.concatenate([y1[y_dec_mask], 1 - y1[y_dec_mask]]))

    final_reg = HistGradientBoostingRegressor(**reg_params)
    final_reg.fit(np.vstack([X1, X2]), np.concatenate([lt, -lt]))

    final_fclf = HistGradientBoostingClassifier(**clf_params)
    final_fclf.fit(np.vstack([XF1[y_dec_mask], XF2[y_dec_mask]]), np.concatenate([y1[y_dec_mask], 1 - y1[y_dec_mask]]))

    final_freg = HistGradientBoostingRegressor(**reg_params)
    final_freg.fit(np.vstack([XF1, XF2]), np.concatenate([lt, -lt]))

    bundle = {
        "version": "combat_win_v2_fow",
        "feature_keys": COMBAT_FEATURE_KEYS,
        "fow_feature_keys": FOW_COMBAT_FEATURE_KEYS,
        "clf": final_clf,
        "reg": final_reg,
        "fow_clf": final_fclf,
        "fow_reg": final_freg,
        "metrics": metrics,
    }
    joblib.dump(bundle, out_path, compress=3)
    global _MODEL_CACHE
    if out_path == MODEL_PATH:
        _MODEL_CACHE = bundle
    return metrics


def main() -> None:
    ap = argparse.ArgumentParser(description="Train & validate Replay Combat Win Predictor v2 (Omniscient + FoW)")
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
