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
    # 19 base keys + 12 derived/context keys
    assert len(vec) == len(FOW_MACRO_STATE_KEYS) + 12
    assert vec[-1] == pytest.approx(0.58)
    for forbidden in ("v_now", "opp_workers", "opp_army", "opp_bases"):
        assert forbidden not in FOW_MACRO_STATE_KEYS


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
    assert rec["action"] != "ATTACK"
    assert 0.0 < rec["v_fow"] < 1.0
