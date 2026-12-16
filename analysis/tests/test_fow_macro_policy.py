"""Unit tests for Live Fog-of-War Macro Policy & DR-OPE (`analysis/fow_macro_policy.py`)."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from analysis.fow_macro_policy import (
    ACTIONS,
    FOW_MACRO_Q_PATH,
    FOW_MACRO_STATE_KEYS,
    build_fow_macro_state,
    evaluate_policy_dr_ope,
    recommend_macro_action,
)


def test_fow_macro_state_length_and_no_omniscient_keys() -> None:
    snap = {"workers": 50, "bases": 3, "army_val": 2200, "tech_val": 1200}
    vec = build_fow_macro_state(snap, 420.0, "Z", v_fow=0.58, recent_upgrades_60s=1.0)
    # 19 base keys + 15 derived/timing/context keys
    assert len(vec) == len(FOW_MACRO_STATE_KEYS) + 15
    assert vec[-1] == pytest.approx(0.58)
    for forbidden in ("v_now", "opp_workers", "opp_army", "opp_bases"):
        assert forbidden not in FOW_MACRO_STATE_KEYS


def test_extract_timing_spikes() -> None:
    from analysis.fow_macro_policy import extract_timing_spikes

    ev = {
        "upgrades": {
            1: [(380, "BlinkTech"), (440, "Charge"), (400, "ProtossShieldsLevel1")],
            2: [],
        },
        "units": {
            1: [1, "Colossus", 410, None],
            2: [1, "Stalker", 415, None],
        },
    }
    sp = extract_timing_spikes(ev, 1, 420)
    assert sp["recent_upgrades_60s"] == 2.0
    assert sp["key_spike_just_finished_60s"] == 1.0  # BlinkTech @ 380
    assert sp["key_spike_imminent_30s"] == 1.0  # Charge @ 440 (20s away)
    assert sp["splash_unit_spike_60s"] == 1.0  # Colossus @ 410


def test_dr_ope_recovers_positive_policy_lift() -> None:
    rng = np.random.default_rng(123)
    n = 1000
    # Synthetic DR pseudo-outcomes where action 1 is +0.05 better than behavior (mean 0)
    psi_dr = np.zeros((n, len(ACTIONS)), dtype=np.float64)
    psi_dr[:, 1] = 0.05 + rng.normal(0.0, 0.01, size=n)
    y_beh = rng.normal(0.0, 0.01, size=n)
    chosen = np.ones(n, dtype=np.int32)

    res = evaluate_policy_dr_ope(psi_dr, y_beh, chosen)
    assert res["n"] == n
    assert res["dr_lift_vs_behavior"] == pytest.approx(0.05, abs=0.005)
    assert res["z_score"] > 50.0
    assert res["action_dist"]["EXPAND"] == 1.0


def test_saved_fow_macro_policy_live_recommendation() -> None:
    if not FOW_MACRO_Q_PATH.exists():
        pytest.skip("fow_macro_q.joblib not trained yet")
    low_army_snap = {
        "workers": 44,
        "bases": 2,
        "income": 1600,
        "bank": 450,
        "sq": 85,
        "army_val": 900,
        "army_supply": 16,
        "tech_val": 800,
        "is_protoss": 1.0,
    }
    rec = recommend_macro_action(low_army_snap, 420.0, "Z", use_attack_gate=True)
    assert rec["action"] in ACTIONS
    assert rec["macro_only_action"] in {"BUILD_ARMY", "EXPAND", "ADD_TECH"}
    assert rec["attack_gate_open"] is False
    assert "expand_gate_open" in rec
    assert rec["action"] != "ATTACK"
    assert 0.0 < rec["v_fow"] < 1.0


def test_tlearner_no_slearner_action_collapse() -> None:
    if not FOW_MACRO_Q_PATH.exists():
        pytest.skip("fow_macro_q.joblib not trained yet")
    from analysis.fow_macro_policy import load_fow_macro_bundle

    bundle = load_fow_macro_bundle()
    assert bundle.get("learner") == "t_learner"
    assert set(bundle.get("models", {}).keys()) == set(ACTIONS)

    snap = {
        "workers": 44,
        "bases": 2,
        "income": 1600,
        "bank": 400,
        "sq": 105,
        "army_val": 1800,
        "army_supply": 30,
        "tech_val": 1000,
        "trade_eff": 0.0,
        "is_protoss": 1.0,
    }
    rec = recommend_macro_action(snap, 420.0, "T")
    q_vals = list(rec["q_delta_v90"].values())
    # All 4 actions must have distinct Q predictions (regression guard against S-learner collapse)
    assert len({round(v, 5) for v in q_vals}) == len(ACTIONS)


def test_expand_gate_blocks_overexpansion_and_losing_greed() -> None:
    if not FOW_MACRO_Q_PATH.exists():
        pytest.skip("fow_macro_q.joblib not trained yet")

    # 6+ bases should never trigger EXPAND
    six_base_snap = {
        "workers": 75,
        "bases": 6,
        "income": 2800,
        "bank": 800,
        "sq": 105,
        "army_val": 3500,
        "army_supply": 60,
        "tech_val": 2000,
        "is_zerg": 1.0,
    }
    rec6 = recommend_macro_action(six_base_snap, 660.0, "P", use_expand_gate=True)
    assert rec6["expand_gate_open"] is False
    assert rec6["action"] != "EXPAND"
    assert rec6["macro_only_action"] != "EXPAND"

    # 5 bases with under-saturated workers (<12/base) should block EXPAND
    undersat_5base = dict(six_base_snap, bases=5, workers=40)
    rec5 = recommend_macro_action(undersat_5base, 660.0, "P", use_expand_gate=True)
    assert rec5["expand_gate_open"] is False
    assert rec5["action"] != "EXPAND"

    # Heavily losing state (low workers/army/income -> V_fow < 0.35) should block EXPAND
    losing_snap = {
        "workers": 12,
        "bases": 1,
        "income": 400,
        "bank": 200,
        "sq": 70,
        "army_val": 200,
        "army_supply": 4,
        "tech_val": 200,
        "res_lost": 3500,
        "res_killed": 200,
        "trade_eff": -0.89,
        "frontline_pos_60s": 0.10,
        "is_protoss": 1.0,
    }
    rec_loss = recommend_macro_action(losing_snap, 480.0, "T", use_expand_gate=True)
    assert rec_loss["v_fow"] < 0.35
    assert rec_loss["expand_gate_open"] is False
    assert rec_loss["action"] != "EXPAND"

