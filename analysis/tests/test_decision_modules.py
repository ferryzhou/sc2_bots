"""Unit tests for Fog-of-War win-prob (`analysis/fow_win_prob.py`) and Macro Q(s, a) (`analysis/macro_decision_eval.py`)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from analysis.fow_win_prob import (
    FOW_COMBAT_KEYS,
    FOW_GBDT_PATH,
    FOW_SELF_KEYS,
    META_KEYS,
    build_fow_vector,
    predict_fow_win_prob,
)
from analysis.macro_decision_eval import ACTIONS, classify_macro_action


def test_fow_feature_vector_shapes_and_no_leakage_keys() -> None:
    from analysis.fow_win_prob import DERIVED_RATIO_KEYS

    snap = {"workers": 45, "bases": 3, "army_val": 2400, "res_killed": 900}
    v_self = build_fow_vector(snap, 420.0, "Terran", FOW_SELF_KEYS)
    v_combat = build_fow_vector(snap, 420.0, "Terran", FOW_COMBAT_KEYS)
    v_derived = build_fow_vector(snap, 420.0, "Terran", FOW_COMBAT_KEYS, include_derived=True)
    assert len(v_self) == len(FOW_SELF_KEYS) + len(META_KEYS)
    assert len(v_combat) == len(FOW_COMBAT_KEYS) + len(META_KEYS)
    assert len(v_derived) == len(FOW_COMBAT_KEYS) + len(DERIVED_RATIO_KEYS) + len(META_KEYS)
    # Opp race encoding: Terran -> (0, 1, 0)
    assert v_self[-3:] == [0.0, 1.0, 0.0]
    assert v_derived[-3:] == [0.0, 1.0, 0.0]
    # Strictly no opponent economy/tech keys in FOW_SELF_KEYS
    for forbidden in ("res_killed", "killed_eco", "trade_eff", "frontline_pos_60s"):
        assert forbidden not in FOW_SELF_KEYS


def test_fow_saved_model_predicts_valid_probability() -> None:
    if not FOW_GBDT_PATH.exists():
        pytest.skip("Fog-of-War model joblib not present yet")
    strong = {
        "workers": 70,
        "bases": 4,
        "income": 2800,
        "army_val": 5500,
        "army_supply": 95,
        "res_killed": 4200,
        "res_lost": 1200,
        "trade_eff": 0.78,
        "frontline_pos_60s": 0.72,
        "is_protoss": 1.0,
    }
    weak = {
        "workers": 22,
        "bases": 1,
        "income": 800,
        "army_val": 400,
        "army_supply": 8,
        "res_killed": 300,
        "res_lost": 3500,
        "trade_eff": 0.08,
        "frontline_pos_60s": 0.12,
        "is_protoss": 1.0,
    }
    p_strong = predict_fow_win_prob(strong, 600.0, "Z")
    p_weak = predict_fow_win_prob(weak, 600.0, "Z")
    assert 0.0 < p_weak < p_strong < 1.0

    # Verify scout-memory vector length & optional scout_intel inference
    from analysis.fow_win_prob import DERIVED_RATIO_KEYS, FOW_SCOUT_GBDT_PATH, SCOUT_MEMORY_KEYS

    v_scout = build_fow_vector(
        strong, 600.0, "Z", FOW_COMBAT_KEYS, include_derived=True, scout_intel={"scouted_enemy_bases": 2.0}
    )
    assert len(v_scout) == len(FOW_COMBAT_KEYS) + len(DERIVED_RATIO_KEYS) + len(SCOUT_MEMORY_KEYS) + len(META_KEYS)
    if FOW_SCOUT_GBDT_PATH.exists():
        p_ahead_scout = predict_fow_win_prob(
            strong, 600.0, "Z", scout_intel={"scouted_enemy_bases": 2.0, "scouted_army_val_lag60": 1000.0}
        )
        p_behind_scout = predict_fow_win_prob(
            weak, 600.0, "Z", scout_intel={"scouted_enemy_bases": 4.0, "scouted_army_val_lag60": 5000.0}
        )
        assert 0.0 < p_behind_scout < p_ahead_scout < 1.0


def test_classify_macro_action_priority() -> None:
    base_snap = {"res_killed": 500.0, "frontline_pos_60s": 0.30, "enemy_base_pressure_60s": 0.0}
    # 1. EXPAND takes top priority
    ev_exp = {"units": {1: [1, "Nexus", 305, None], 2: [1, "RoboticsBay", 310, None]}}
    assert classify_macro_action(ev_exp, 1, 300, base_snap, base_snap) == "EXPAND"

    # 2. ADD_TECH when tech building started without expansion
    ev_tech = {"units": {1: [1, "TemplarArchive", 312, None]}}
    assert classify_macro_action(ev_tech, 1, 300, base_snap, base_snap) == "ADD_TECH"

    # 3. ATTACK when offensive kills >= 400 across midfield
    ev_empty = {"units": {}}
    next_atk = {"res_killed": 1100.0, "frontline_pos_60s": 0.62, "enemy_base_pressure_60s": 0.0}
    assert classify_macro_action(ev_empty, 1, 300, base_snap, next_atk) == "ATTACK"

    # 4. BUILD_ARMY default
    assert classify_macro_action(ev_empty, 1, 300, base_snap, base_snap) == "BUILD_ARMY"
    assert set(ACTIONS) == {"BUILD_ARMY", "EXPAND", "ADD_TECH", "ATTACK"}


def test_doubly_robust_unbiasedness_when_q_or_propensity_exact() -> None:
    import numpy as np
    from analysis.macro_decision_eval import doubly_robust_scores

    rng = np.random.default_rng(7)
    n = 4000
    # True treatment effects: action 0 -> 0.0, action 1 -> +0.25
    p_treat = np.full((n, 2), 0.5)
    act = rng.choice(2, size=n)
    y = np.where(act == 1, 0.25, 0.0) + rng.normal(0.0, 0.05, size=n)

    # Case 1: Biased Q_hat, exact propensities -> DR recovers true mean (~0.0 and ~0.25)
    q_wrong = np.full((n, 2), -0.5)
    psi1 = doubly_robust_scores(y, act, q_wrong, p_treat, clip=0.05)
    assert abs(psi1[:, 0].mean() - 0.0) < 0.02
    assert abs(psi1[:, 1].mean() - 0.25) < 0.02

    # Case 2: Exact Q_hat, wrong propensities -> DR recovers exact mean
    q_exact = np.column_stack([np.zeros(n), np.full(n, 0.25)])
    p_wrong = np.column_stack([np.full(n, 0.8), np.full(n, 0.2)])
    psi2 = doubly_robust_scores(y, act, q_exact, p_wrong, clip=0.05)
    assert abs(psi2[:, 0].mean() - 0.0) < 0.01
    assert abs(psi2[:, 1].mean() - 0.25) < 0.01


def test_classify_confident_miss_categories() -> None:
    from analysis.error_audit import classify_confident_miss

    assert (
        classify_confident_miss(
            t=700, dur=750, p_now=0.85, won=0, p_later_extreme=0.80,
            fav_bases_lost_after=0, underdog_cloak_after=0, underdog_air_val_end=0.0
        )
        == "FINAL_MINUTE_UPSET"
    )
    assert (
        classify_confident_miss(
            t=420, dur=900, p_now=0.82, won=0, p_later_extreme=0.15,
            fav_bases_lost_after=1, underdog_cloak_after=0, underdog_air_val_end=0.0
        )
        == "LATE_COLLAPSE_OR_THROW"
    )
    assert (
        classify_confident_miss(
            t=420, dur=900, p_now=0.82, won=0, p_later_extreme=0.55,
            fav_bases_lost_after=0, underdog_cloak_after=3, underdog_air_val_end=0.0
        )
        == "CLOAK_OR_HARASS_WIPE"
    )
