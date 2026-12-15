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
    snap = {"workers": 45, "bases": 3, "army_val": 2400, "res_killed": 900}
    v_self = build_fow_vector(snap, 420.0, "Terran", FOW_SELF_KEYS)
    v_combat = build_fow_vector(snap, 420.0, "Terran", FOW_COMBAT_KEYS)
    assert len(v_self) == len(FOW_SELF_KEYS) + len(META_KEYS)
    assert len(v_combat) == len(FOW_COMBAT_KEYS) + len(META_KEYS)
    # Opp race encoding: Terran -> (0, 1, 0)
    assert v_self[-3:] == [0.0, 1.0, 0.0]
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
