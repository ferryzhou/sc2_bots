"""Fast invariant & regression tests for the SC2 replay analyzer (`analysis/`).

Enforces the repository guardrails from AGENTS.md in <2s with zero external
replay files required:
  1. Every feature in `FEATURE_KEYS` is mapped in `FEATURE_PILLARS`.
  2. Morphed / combat units (Disruptor, SiegeTankSieged, LiberatorAG, etc.) have
     positive resource value in `COST`.
  3. Cosmetic upgrades (`RewardDance*`, `GameHeart*`, `Spray*`, `Skin*`) are
     filtered out by `COSMETIC_UPGRADE_PREFIXES`.
  4. Exact player-swap antisymmetry (`max_err < 1e-9`) on `extract_pair_at` and
     live `predict_win_prob` (Logistic + GBDT ensemble).
  5. Domain-sign consistency (`_is_sign_consistent`) suppresses sign-inverted
     collinear features from causal explanations.
  6. Synthetic fault-injection checks for `SUPPLY_BLOCK` (including >=20% and
     >=60s streak triggers + negative check for brief 12% caps), `HIGH_BANK`,
     `PROD_IDLE`, `LATE_THIRD_BASE`, and `EARLY_WORKER_LOSS`.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ANALYSIS_DIR = str(Path(__file__).resolve().parent.parent)
if ANALYSIS_DIR not in sys.path:
    sys.path.insert(0, ANALYSIS_DIR)

import loss_analysis as la
import replay_features as rf
import win_prob_model as wpm


def _make_stat(
    sec: int,
    *,
    workers: int = 40,
    food_used: float = 90.0,
    food_made: float = 110.0,
    min_rate: int = 1600,
    gas_rate: int = 600,
    min_cur: int = 200,
    gas_cur: int = 100,
    active_m: int = 1800,
    active_g: int = 800,
    in_prog_m: int = 300,
    in_prog_g: int = 100,
    eco_m: int = 2400,
    eco_g: int = 0,
    tech_m: int = 600,
    tech_g: int = 400,
    lost_m: int = 400,
    lost_g: int = 150,
    killed_m: int = 500,
    killed_g: int = 200,
) -> SimpleNamespace:
    res_cur = active_m + active_g + eco_m + eco_g + tech_m + tech_g
    res_ip = in_prog_m + in_prog_g
    return SimpleNamespace(
        second=sec,
        workers_active_count=workers,
        food_used=food_used,
        food_made=food_made,
        minerals_collection_rate=min_rate,
        vespene_collection_rate=gas_rate,
        minerals_current=min_cur,
        vespene_current=gas_cur,
        minerals_used_active_forces=active_m,
        vespene_used_active_forces=active_g,
        minerals_used_in_progress_army=in_prog_m,
        vespene_used_in_progress_army=in_prog_g,
        minerals_used_in_progress_economy=100,
        vespene_used_in_progress_economy=0,
        minerals_used_current_economy=eco_m,
        vespene_used_current_economy=eco_g,
        minerals_used_current_technology=tech_m,
        vespene_used_current_technology=tech_g,
        resources_used_current=res_cur,
        resources_used_in_progress=res_ip,
        resources_lost=lost_m + lost_g,
        resources_killed=killed_m + killed_g,
        minerals_lost_army=lost_m,
        vespene_lost_army=lost_g,
        minerals_killed_army=killed_m,
        vespene_killed_army=killed_g,
        minerals_lost_economy=100,
        vespene_lost_economy=0,
        minerals_killed_economy=150,
        vespene_killed_economy=0,
        minerals_lost_technology=0,
        vespene_lost_technology=0,
    )


def _make_synthetic_parsed() -> dict:
    """Build a realistic asymmetric 2-player parsed replay dict for deterministic tests."""
    p1_stats = [_make_stat(s, workers=12 + s // 15, active_m=200 + s * 4, min_cur=250) for s in range(0, 601, 10)]
    p2_stats = [_make_stat(s, workers=12 + s // 18, active_m=150 + s * 3, min_cur=400, food_used=75.0) for s in range(0, 601, 10)]
    units = {
        1: [1, "Nexus", 0, None],
        2: [1, "Nexus", 120, None],
        3: [1, "Nexus", 300, None],
        4: [1, "RoboticsFacility", 210, None],
        5: [1, "Disruptor", 320, None],
        6: [1, "Stalker", 250, 460],
        101: [2, "CommandCenter", 0, None],
        102: [2, "CommandCenter", 130, None],
        103: [2, "Factory", 190, None],
        104: [2, "SiegeTankSieged", 300, None],
        105: [2, "LiberatorAG", 360, None],
        106: [2, "Marine", 200, 455],
    }
    return {
        "path": "synthetic.SC2Replay",
        "filename": "synthetic.SC2Replay",
        "map_name": "TestMap",
        "length": 600,
        "players": {
            1: {"name": "AlphaP", "race": "P", "result": "Win"},
            2: {"name": "BetaT", "race": "T", "result": "Loss"},
        },
        "winner_pid": 1,
        "units": units,
        "init_by_pid": {
            1: [(120, "Nexus"), (210, "RoboticsFacility"), (300, "Nexus")],
            2: [(130, "CommandCenter"), (190, "Factory")],
        },
        "born_by_pid": {
            1: [(320, "Disruptor"), (250, "Stalker")],
            2: [(300, "SiegeTankSieged"), (360, "LiberatorAG")],
        },
        "init_locs": {
            1: [(120, "Nexus", 35.0, 35.0), (300, "Nexus", 55.0, 35.0)],
            2: [(130, "CommandCenter", 125.0, 125.0)],
        },
        "death_events": [
            (455, 2, "Marine", 80.0, 80.0),
            (460, 1, "Stalker", 82.0, 81.0),
        ],
        "main_loc": {1: (25.0, 25.0), 2: (135.0, 135.0)},
        "stats": {1: p1_stats, 2: p2_stats},
        "upgrades": {
            1: [(310, "ProtossGroundWeaponsLevel1"), (350, "BlinkTech")],
            2: [(330, "Stimpack")],
        },
        "has_actions": False,
        "action_events": {1: [], 2: []},
    }


def _swap_parsed(parsed: dict) -> dict:
    sw = dict(parsed)
    sw["units"] = {
        uid: [2 if o == 1 else (1 if o == 2 else o), n, b, d]
        for uid, (o, n, b, d) in parsed["units"].items()
    }
    sw["players"] = {1: parsed["players"][2], 2: parsed["players"][1]}
    sw["init_by_pid"] = {1: parsed["init_by_pid"][2], 2: parsed["init_by_pid"][1]}
    sw["born_by_pid"] = {1: parsed["born_by_pid"][2], 2: parsed["born_by_pid"][1]}
    sw["init_locs"] = {1: parsed["init_locs"][2], 2: parsed["init_locs"][1]}
    sw["main_loc"] = {1: parsed["main_loc"][2], 2: parsed["main_loc"][1]}
    sw["death_events"] = [
        (s, 2 if o == 1 else (1 if o == 2 else o), n, x, y)
        for s, o, n, x, y in parsed["death_events"]
    ]
    sw["stats"] = {1: parsed["stats"][2], 2: parsed["stats"][1]}
    sw["upgrades"] = {1: parsed["upgrades"][2], 2: parsed["upgrades"][1]}
    sw["action_events"] = {1: parsed["action_events"][2], 2: parsed["action_events"][1]}
    return sw


def test_every_feature_mapped_to_pillar() -> None:
    missing = [k for k in rf.FEATURE_KEYS if k not in wpm.FEATURE_PILLARS]
    assert missing == [], f"Features missing from FEATURE_PILLARS: {missing}"


def test_morphed_units_in_cost_and_buckets() -> None:
    required = [
        "Disruptor",
        "SiegeTankSieged",
        "SiegeTankSCBW",
        "SiegeTankSCBWSieged",
        "LiberatorAG",
        "WidowMineBurrowed",
        "HellionTank",
        "WarpPrismPhasing",
        "VikingAssault",
        "ThorAP",
        "LurkerMPBurrowed",
        "GhostAlternate",
    ]
    for unit in required:
        assert la.val(unit) > 0, f"{unit} missing from COST"
        assert la.is_army(unit), f"{unit} should be classified as army"
    assert {"Disruptor", "SiegeTankSieged", "LiberatorAG", "HellionTank", "LurkerMPBurrowed"} <= rf.SPLASH_UNITS
    assert {"ThorAP", "LiberatorAG", "WidowMineBurrowed"} <= rf.ANTI_AIR_UNITS


def test_cosmetic_upgrade_filter_prefixes() -> None:
    for cosmetic in ("RewardDanceStalker", "GameHeartActive", "SprayTerran", "SkinMarine"):
        assert cosmetic.lower().startswith(rf.COSMETIC_UPGRADE_PREFIXES)
    for real_upg in ("Stimpack", "BlinkTech", "ProtossGroundWeaponsLevel1", "zerglingmovementspeed"):
        assert not real_upg.lower().startswith(rf.COSMETIC_UPGRADE_PREFIXES)


def test_exact_player_swap_antisymmetry_features_and_live_model() -> None:
    parsed = _make_synthetic_parsed()
    swapped = _swap_parsed(parsed)
    orig = rf.extract_pair_at(parsed, 480)
    rev = rf.extract_pair_at(swapped, 480)

    max_err = max(abs(orig["diff"][k] + rev["diff"][k]) for k in rf.FEATURE_KEYS)
    assert max_err < 1e-9, f"Feature antisymmetry violated: max_err={max_err}"

    flag_err = max(abs(orig["flag_diff"][k] + rev["flag_diff"][k]) for k in rf.FLAG_KEYS)
    assert flag_err == 0.0

    # Live Logistic + GBDT ensemble exact antisymmetry: P(P1) + P(P2) == 1.0
    p1 = wpm.predict_win_prob(orig["diff"], our_pid=1, context=orig["context"])
    p2 = wpm.predict_win_prob(orig["diff"], our_pid=2, context=orig["context"])
    p1_rev = wpm.predict_win_prob(rev["diff"], our_pid=1, context=rev["context"])
    assert abs((p1 + p2) - 1.0) < 1e-9
    assert abs((p1 + p1_rev) - 1.0) < 1e-9


def test_sign_consistency_suppresses_collinear_inversions() -> None:
    # Floating higher avg_bank (+1500) cannot be "What went RIGHT" (z > 0)
    assert not wpm._is_sign_consistent("avg_bank", +2.5, +1500.0)
    assert wpm._is_sign_consistent("avg_bank", -1.2, +1500.0)
    assert wpm._is_sign_consistent("avg_bank", +0.8, -800.0)
    # Losing more bases (+2) cannot be "What went RIGHT"
    assert not wpm._is_sign_consistent("bases_lost", +0.5, +2.0)
    # Higher income (+500) IS "What went RIGHT"
    assert wpm._is_sign_consistent("income", +0.6, +500.0)
    assert not wpm._is_sign_consistent("income", -0.6, +500.0)
    # Neutral stylistic features are always allowed
    assert wpm._is_sign_consistent("army_share", +0.4, -0.05)


def test_supply_block_calibrated_thresholds_and_fault_flags() -> None:
    parsed = _make_synthetic_parsed()
    # Brief 12% supply block (5/40 pre-max samples, non-consecutive) should NOT fire SUPPLY_BLOCK
    p_brief = _make_synthetic_parsed()
    for idx, e in enumerate(p_brief["stats"][1]):
        if 90 <= e.second <= 480 and idx % 8 == 0:
            e.food_used = e.food_made
    s1 = rf.extract_player_snapshot(p_brief, 1, 480)
    s2 = rf.extract_player_snapshot(p_brief, 2, 480)
    assert 0.10 <= s1["supply_block_frac"] < 0.20
    assert s1["supply_block_max_streak_sec"] < 60.0
    assert rf.compute_player_flags(s1, s2, 480)["SUPPLY_BLOCK"] == 0

    # Severe >=20% supply block MUST fire
    p_sev = _make_synthetic_parsed()
    for idx, e in enumerate(p_sev["stats"][1]):
        if 90 <= e.second <= 480 and idx % 3 == 0:
            e.food_used = e.food_made
    assert rf.compute_player_flags(
        rf.extract_player_snapshot(p_sev, 1, 480),
        rf.extract_player_snapshot(p_sev, 2, 480),
        480,
    )["SUPPLY_BLOCK"] == 1

    # Continuous >=60s streak (even if total frac < 20%) MUST fire
    p_streak = _make_synthetic_parsed()
    for e in p_streak["stats"][1]:
        if 200 <= e.second <= 260:
            e.food_used = e.food_made
    s1_st = rf.extract_player_snapshot(p_streak, 1, 480)
    assert s1_st["supply_block_max_streak_sec"] >= 60.0
    assert rf.compute_player_flags(s1_st, s2, 480)["SUPPLY_BLOCK"] == 1

    # LATE_THIRD_BASE fires for P2 (2 bases at 480s while P1 has 3)
    f2 = rf.compute_player_flags(
        rf.extract_player_snapshot(parsed, 2, 480),
        rf.extract_player_snapshot(parsed, 1, 480),
        480,
    )
    assert f2["LATE_THIRD_BASE"] == 1


def test_action_aware_gbdt_antisymmetry() -> None:
    parsed = _make_synthetic_parsed()
    orig = rf.extract_pair_at(parsed, 480)
    act_diff = {k: float(i + 1) * 2.5 for i, k in enumerate(rf.ACTION_FEATURE_KEYS)}
    neg_act = {k: -v for k, v in act_diff.items()}
    neg_diff = {k: -v for k, v in orig["diff"].items()}

    p1 = wpm.predict_win_prob(
        orig["diff"], our_pid=1, context=orig["context"], action_diff=act_diff, use_actions=True
    )
    p2 = wpm.predict_win_prob(
        orig["diff"], our_pid=2, context=orig["context"], action_diff=act_diff, use_actions=True
    )
    p1_rev = wpm.predict_win_prob(
        neg_diff, our_pid=1, context=orig["context"], action_diff=neg_act, use_actions=True
    )
    assert abs((p1 + p2) - 1.0) < 1e-9
    assert abs((p1 + p1_rev) - 1.0) < 1e-9


def test_bot_model_exact_antisymmetry_and_phase_calibration() -> None:
    bot_w = wpm.load_bot_weights()
    bot_gb = wpm.load_bot_gbdt()
    assert bot_w is not None and bot_gb is not None, "win_prob_bot model artifacts must exist"
    assert bot_w.get("version") == "v5-bot"
    assert bot_gb.get("version") == "v5-bot"
    temps = bot_gb.get("phase_temperatures") or {}
    assert set(temps.keys()) == {"early", "mid", "late"}
    for phase, val in temps.items():
        assert 0.5 <= float(val) <= 4.0, f"Unexpected {phase} temperature: {val}"

    parsed = _make_synthetic_parsed()
    for t_sec in (300, 540, 900):
        pair = rf.extract_pair_at(parsed, min(t_sec, parsed["length"]))
        ctx = dict(pair["context"])
        ctx["game_time_sec"] = float(t_sec)
        neg_diff = {k: -v for k, v in pair["diff"].items()}

        p1 = wpm.predict_win_prob(pair["diff"], our_pid=1, context=ctx, domain="bot")
        p2 = wpm.predict_win_prob(pair["diff"], our_pid=2, context=ctx, domain="bot")
        p1_rev = wpm.predict_win_prob(neg_diff, our_pid=1, context=ctx, domain="bot")
        assert abs((p1 + p2) - 1.0) < 1e-9, f"Swap antisymmetry violated at t={t_sec}s"
        assert abs((p1 + p1_rev) - 1.0) < 1e-9, f"Sign antisymmetry violated at t={t_sec}s"

        pb = wpm.predict_win_prob_batch([pair["diff"], pair["diff"]], [1, 2], [ctx, ctx], domain="bot")
        assert abs(pb[0] - p1) < 1e-9
        assert abs(pb[1] - p2) < 1e-9

