"""Unit tests for Layer 1 (Army Style Director) and Layer 2 (Simultaneous Macro Levers)."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from analysis.army_style_eval import (
    ALL_STYLES,
    ARMY_STYLE_MODEL_PATH,
    RACE_STYLES,
    STYLE_STATE_KEYS,
    build_style_state,
    classify_army_style_at,
    recommend_army_style,
)
from analysis.multilabel_macro import (
    LEVERS,
    MULTILABEL_MODEL_PATH,
    classify_simultaneous_levers,
    lever_gate_mask,
    recommend_simultaneous_levers,
)


def test_army_style_classification_all_three_races() -> None:
    # Protoss ROBO_SPLASH vs SKYTOSS
    ev_p = {
        "units": {
            1: (1, "RoboticsBay", 300, None),
            2: (1, "Colossus", 360, None),
            3: (1, "Immortal", 340, None),
            4: (1, "Stalker", 200, None),
        }
    }
    st_p, shares_p = classify_army_style_at(ev_p, 1, "P", 400)
    assert st_p == "ROBO_SPLASH"
    assert sum(shares_p.values()) == pytest.approx(1.0, abs=0.01)

    # Terran BIO_TANK_LIB vs pure MECH
    ev_t = {
        "units": {
            1: (1, "Marine", 200, None),
            2: (1, "Marine", 210, None),
            3: (1, "Marine", 220, None),
            4: (1, "Marauder", 240, None),
            5: (1, "Medivac", 300, None),
            6: (1, "SiegeTank", 320, None),
            7: (1, "Liberator", 350, None),
        }
    }
    st_t, _ = classify_army_style_at(ev_t, 1, "T", 400)
    assert st_t == "BIO_TANK_LIB"

    # Zerg LURKER_SWARM
    ev_z = {
        "units": {
            1: (1, "LurkerDenMP", 420, None),
            2: (1, "LurkerMP", 480, None),
            3: (1, "LurkerMP", 490, None),
            4: (1, "Hydralisk", 400, None),
        }
    }
    st_z, _ = classify_army_style_at(ev_z, 1, "Z", 520)
    assert st_z == "LURKER_SWARM"


def test_style_state_vector_shape() -> None:
    snap = {"workers": 44, "bases": 2, "army_val": 1800}
    vec = build_style_state(snap, 420.0, "P", "T", 0.55, "ROBO_SPLASH", "BIO_MEDIVAC")
    expected_len = len(STYLE_STATE_KEYS) + 5 + len(RACE_STYLES["P"]) + len(ALL_STYLES)
    assert len(vec) == expected_len


def test_simultaneous_levers_allow_multiple_actions_at_once() -> None:
    ev = {
        "units": {
            1: (1, "Nexus", 305, None),        # EXPAND
            2: (1, "Forge", 310, None),        # UPGRADE
            3: (1, "Observer", 315, None),     # SCOUT
        },
        "upgrades": {1: []},
        "main_loc": {1: (20.0, 20.0), 2: (140.0, 140.0)},
        "death_events": [],
    }
    snap_t = {"res_killed": 100.0, "res_lost": 100.0, "killed_eco": 0.0}
    snap_next = {
        "res_killed": 300.0,  # +200 combat vol (<800 -> HARASS, not FULL_ATTACK)
        "res_lost": 150.0,
        "killed_eco": 150.0,
        "frontline_pos_60s": 0.70,
        "enemy_base_pressure_60s": 100.0,
    }
    lev = classify_simultaneous_levers(ev, 1, 300, snap_t, snap_next, window=30)
    assert lev["EXPAND"] == 1
    assert lev["UPGRADE"] == 1
    assert lev["SCOUT"] == 1
    assert lev["HARASS"] == 1
    assert lev["FULL_ATTACK"] == 0


def test_harass_vs_full_attack_separation() -> None:
    ev = {"units": {}, "upgrades": {1: []}, "main_loc": {}, "death_events": []}
    snap_t = {"res_killed": 0.0, "res_lost": 0.0, "killed_eco": 0.0}
    snap_big = {
        "res_killed": 600.0,
        "res_lost": 500.0,  # combat_vol = 1100 >= 800 -> FULL_ATTACK
        "killed_eco": 100.0,
        "frontline_pos_60s": 0.65,
        "enemy_base_pressure_60s": 0.0,
    }
    lev = classify_simultaneous_levers(ev, 1, 420, snap_t, snap_big, window=30)
    assert lev["FULL_ATTACK"] == 1
    assert lev["HARASS"] == 0


def test_lever_gates_block_unsafe_actions_under_home_attack() -> None:
    snap_arr = {
        "army_val": np.array([500.0, 2500.0]),
        "bases": np.array([2.0, 3.0]),
        "workers": np.array([30.0, 55.0]),
        "frontline_pos_60s": np.array([0.15, 0.60]),
    }
    vf = np.array([0.42, 0.62])
    # Row 0: under attack at home (front=0.15) with small army (500) -> EXPAND, UPGRADE, FULL_ATTACK blocked!
    assert lever_gate_mask("EXPAND", snap_arr, vf)[0] == False  # noqa: E712
    assert lever_gate_mask("UPGRADE", snap_arr, vf)[0] == False  # noqa: E712
    assert lever_gate_mask("FULL_ATTACK", snap_arr, vf)[0] == False  # noqa: E712
    assert lever_gate_mask("SCOUT", snap_arr, vf)[0] == True  # noqa: E712
    # Row 1: healthy midgame -> all 5 gates open
    for lv in LEVERS:
        assert lever_gate_mask(lv, snap_arr, vf)[1] == True  # noqa: E712


def test_saved_two_layer_models_live_apis() -> None:
    if not ARMY_STYLE_MODEL_PATH.exists() or not MULTILABEL_MODEL_PATH.exists():
        pytest.skip("Two-layer director models not trained yet")
    snap = {
        "workers": 48,
        "bases": 3,
        "income": 1850,
        "bank": 420,
        "sq": 110,
        "army_val": 2100,
        "army_supply": 36,
        "tech_val": 1100,
        "upgrades": 2,
        "prod_buildings": 6,
        "trade_eff": 0.10,
        "frontline_pos_60s": 0.52,
        "is_protoss": 1.0,
    }
    l1 = recommend_army_style(snap, 420.0, "P", "T", "GATEWAY_CORE", scout_opp_style="BIO_MEDIVAC")
    assert l1["target_style"] in RACE_STYLES["P"]
    assert len(l1["q_dv150"]) == 4

    l2 = recommend_simultaneous_levers(snap, 420.0, "T", scout_age_sec=90.0)
    assert set(l2["levers"].keys()) == set(LEVERS)
    assert isinstance(l2["active_levers"], list)
    assert l2["scout_age_sec"] == 90.0
    # FULL_ATTACK and HARASS must never both be active simultaneously
    assert not (l2["levers"]["FULL_ATTACK"]["do"] and l2["levers"]["HARASS"]["do"])

    # Fresh intel (<45s) must close the SCOUT gate
    l2_fresh = recommend_simultaneous_levers(snap, 420.0, "T", scout_age_sec=15.0)
    assert l2_fresh["levers"]["SCOUT"]["gate_open"] is False
    assert l2_fresh["levers"]["SCOUT"]["do"] is False


def test_compute_scout_age_sec_and_upgrade_horizon() -> None:
    from analysis.multilabel_macro import LEVER_HORIZONS, compute_scout_age_sec

    assert LEVER_HORIZONS["UPGRADE"] == 180
    ev = {
        "units": {1: (1, "Observer", 310, None)},
        "main_loc": {1: (20.0, 20.0), 2: (140.0, 140.0)},
        "death_events": [(340, 2, "Marine", 130.0, 130.0)],
    }
    # At t=360, last contact was enemy death at 340 -> 20s old
    assert compute_scout_age_sec(ev, 1, 360) == pytest.approx(20.0)
    # At t=600, capped at 180s
    assert compute_scout_age_sec(ev, 1, 600) == pytest.approx(180.0)


def test_layer1_eb_shrinkage_and_hysteresis() -> None:
    from analysis.army_style_eval import apply_eb_shrinkage, select_style_with_hysteresis

    # Style 3 is rare (n=100) with a noisy +0.18 (+18 pp) raw spike; Style 0 is common (n=4000)
    raw = np.array([0.01, 0.02, -0.01, 0.18], dtype=np.float64)
    counts = [4000, 1500, 800, 100]
    shrunk = apply_eb_shrinkage(raw, counts, shrinkage_k=600.0, q_clip=0.10)
    # Clipping + EB shrinkage must tame the rare +18 pp spike well below +6 pp
    assert shrunk[3] < 0.06
    assert shrunk[3] < raw[3]

    # Hysteresis: if margin < 0.015 (1.5 pp), keep current style (idx=0)
    q_close = np.array([0.020, 0.030, 0.010, 0.005], dtype=np.float64)
    assert select_style_with_hysteresis(q_close, cur_style_idx=0, switch_margin=0.015) == 0
    # If margin >= 0.015, allow transition to idx=1
    q_clear = np.array([0.020, 0.040, 0.010, 0.005], dtype=np.float64)
    assert select_style_with_hysteresis(q_clear, cur_style_idx=0, switch_margin=0.015) == 1


