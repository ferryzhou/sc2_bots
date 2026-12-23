"""Unit tests for Unified Post-Game SC2 Replay Coach (`analysis/game_coach.py`)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from analysis.army_style_eval import ARMY_STYLE_MODEL_PATH
from analysis.game_coach import coach_replay, format_text_report, render_coaching_scorecard
from analysis.multilabel_macro import MULTILABEL_MODEL_PATH


def test_game_coach_on_cached_replay(tmp_path: Path) -> None:
    if not ARMY_STYLE_MODEL_PATH.exists() or not MULTILABEL_MODEL_PATH.exists():
        pytest.skip("Two-layer models not trained yet")
    aa_dir = Path("/tmp/bench_replays/aa")
    if not aa_dir.exists():
        pytest.skip("No cached replays in /tmp/bench_replays/aa")

    # Pick first replay >= 5 min
    replays = sorted(aa_dir.glob("*.SC2Replay"))[:15]
    report = None
    for rp in replays:
        try:
            report = coach_replay(rp)
            break
        except ValueError:
            continue
    if report is None:
        pytest.skip("No valid replay found in sample")

    assert report["matchup"][1] == "v"
    assert len(report["timeline"]) >= 2
    for key in ("p_combat", "income", "opp_income", "opp_bases", "bank", "opp_bank", "tech_val", "opp_tech_val", "sq"):
        assert key in report["timeline"][0]
    assert 0.0 <= report["timeline"][0]["p_combat"] <= 1.0
    assert "turning_point" in report
    assert "throw_analysis" in report
    assert isinstance(report["top_takeaways"], list)
    txt = format_text_report(report)
    assert "Unified SC2 Game Coach" in txt

    out_png = tmp_path / "scorecard.png"
    render_coaching_scorecard(report, out_png)
    assert out_png.exists() and out_png.stat().st_size > 10_000

    from analysis.coach_viewer import render_interactive_html

    out_html = tmp_path / "coach.html"
    render_interactive_html([report], out_html)
    html_txt = out_html.read_text(encoding="utf-8")
    assert "__REPORTS_JSON__" not in html_txt
    assert report["replay"] in html_txt
    assert "SC2 Unified Post-Game Coach" in html_txt
    assert "Combat P(win)" in html_txt
    assert "sc2-replay-player" in html_txt
    assert report["replay_player_url"] == "https://ferryzhou.github.io/web-apps/sc2-replay-player/"
    assert "minimap" in report and len(report["minimap"]["bounds"]) == 4
    for svg_id in ("armyChart", "workersChart", "incomeChart", "extraChart", "combatGrid", "minimapCanvas"):
        assert svg_id in html_txt
    assert "engagements" in report


def test_extract_engagements_and_batch_aggregation() -> None:
    from analysis.batch_coach import aggregate_systemic_leaks, format_systemic_report
    from analysis.game_coach import extract_engagements

    ev = {
        "main_loc": {1: (20.0, 20.0), 2: (140.0, 140.0)},
        "death_events": [
            # Disaster fight at HOME (420-430s): P1 loses 4 Stalkers (700) + 10 Probes (500) = 1200, kills 2 Marines (100)
            (420, 1, "Stalker", 28.0, 28.0),
            (421, 1, "Stalker", 28.0, 29.0),
            (422, 1, "Stalker", 29.0, 28.0),
            (423, 1, "Stalker", 30.0, 28.0),
            *[(424 + (i % 5), 1, "Probe", 22.0, 22.0) for i in range(10)],
            (425, 2, "Marine", 30.0, 30.0),
            (426, 2, "Marine", 30.0, 31.0),
        ],
    }
    fights = extract_engagements(ev, target_pid=1)
    assert len(fights) == 1
    f = fights[0]
    assert f["zone"] == "HOME"
    assert f["verdict"] == "DISASTER"
    assert f["our_workers_lost"] == 10
    assert f["our_lost"] == 1200.0
    assert f["opp_lost"] == 100.0
    assert "MINERAL_LINE_RAID" in f["reason_tags"]
    assert f["reasons"] and f["primary_reason"]

    from game_coach import summarize_combat_insights

    ins = summarize_combat_insights(fights)
    assert len(ins) >= 2 and "MINERAL_LINE_RAID" in ins[1]

    fake_rep = {
        "replay": "test.SC2Replay",
        "matchup": "PvT",
        "duration_str": "10:00",
        "summary": {"was_throw": True, "peak_v5": 0.78, "n_stale_intel_windows": 2},
        "turning_point": {"window_str": "7:00 -> 9:00", "delta_v5_pp": -55.0, "bank_at_end": 800.0},
        "missed_lever_summary": {"HARASS": {"count": 3, "total_lift_pp": 12.0}},
        "comp_mismatches": [{"our_style": "GATEWAY_CORE", "opp_style": "BIO_MEDIVAC", "recommended_style": "TEMPLAR_STORM", "expected_gain_pp": 3.5}],
        "unforced_errors": [{"lever": "EXPAND"}],
        "engagements": fights,
        "combat_insights": ins,
        "throw_analysis": {
            "is_throw": True,
            "throw_type": "REAL_THROW",
            "throw_reason": "REAL_THROW_WORKER_RAID",
            "p_fight_at_peak": 0.62,
            "paper_tiger_lead": False,
        },
        "top_takeaways": [{"headline": "Worst fight at 7:00-7:08 (HOME)."}],
    }
    agg = aggregate_systemic_leaks("TestBot", [fake_rep])
    assert agg["throws_detected"] == 1
    assert agg["throw_metrics"]["real_throws"] == 1
    assert agg["throw_metrics"]["throws_by_reason"]["REAL_THROW_WORKER_RAID"] == 1
    assert agg["disaster_fights_by_zone"]["HOME"] == 1
    assert agg["top_combat_loss_reasons"]["MINERAL_LINE_RAID"] == 1
    assert agg["unforced_errors_by_lever"]["EXPAND"] == 1
    txt = format_systemic_report(agg)
    assert "Systemic Leak Audit: TestBot" in txt
    assert "Top Combat Loss Reasons" in txt
    assert "Throw Breakdown" in txt


def test_combat_model_antisymmetry_and_cv_quality():
    """Verify Replay Combat Win Predictor v2 (Omniscient + FoW) antisymmetry and online CV AUC."""
    from combat_model import load_combat_model, predict_combat_fow, predict_combat_outcome

    bundle = load_combat_model()
    assert bundle is not None, "combat_win_model.joblib must exist"
    m = bundle["metrics"]
    assert m["aa_auc"] >= 0.80, f"Expected AI Arena combat AUC >= 0.80, got {m['aa_auc']}"
    assert m["fow_aa_auc"] >= 0.80, f"Expected FoW AI Arena combat AUC >= 0.80, got {m['fow_aa_auc']}"
    assert m["overall_ece"] <= 0.05, f"Expected ECE <= 0.05, got {m['overall_ece']}"

    s1 = {
        "army_val": 3200.0, "active_army": 3000.0, "army_supply": 54.0, "army_share": 0.55,
        "in_prog_army": 400.0, "combat_upgrades": 2.0, "upgrades": 4.0, "tech_val": 1200.0,
        "splash_val": 600.0, "siege_zone_val": 0.0, "air_army_val": 400.0, "air_uncontested": 0.0,
        "anti_air_val": 1200.0, "cloak_uncontested": 0.0, "anti_armored_edge": 0.2, "anti_light_edge": 0.1,
        "static_def_val": 300.0, "bank": 450.0, "supply_block_frac": 0.04, "recent_trade_60s": 200.0,
        "bases": 3.0, "workers": 58.0, "is_protoss": 1.0, "is_terran": 0.0, "is_zerg": 0.0,
    }
    s2 = {
        "army_val": 2400.0, "active_army": 2300.0, "army_supply": 42.0, "army_share": 0.48,
        "in_prog_army": 300.0, "combat_upgrades": 1.0, "upgrades": 2.0, "tech_val": 800.0,
        "splash_val": 0.0, "siege_zone_val": 300.0, "air_army_val": 200.0, "air_uncontested": 0.0,
        "anti_air_val": 900.0, "cloak_uncontested": 0.0, "anti_armored_edge": -0.1, "anti_light_edge": 0.0,
        "static_def_val": 450.0, "bank": 900.0, "supply_block_frac": 0.12, "recent_trade_60s": -200.0,
        "bases": 2.0, "workers": 48.0, "is_protoss": 0.0, "is_terran": 1.0, "is_zerg": 0.0,
    }
    out_p1 = predict_combat_outcome(s1, s2, t_start=540, avg_pos=0.72, zone="ENEMY", bundle=bundle)
    out_p2 = predict_combat_outcome(s2, s1, t_start=540, avg_pos=0.28, zone="HOME", bundle=bundle)
    assert out_p1 is not None and out_p2 is not None
    assert abs((out_p1["p_win_fight"] + out_p2["p_win_fight"]) - 1.0) < 1e-9
    assert abs(out_p1["expected_log_trade"] + out_p2["expected_log_trade"]) < 1e-9

    fow_out = predict_combat_fow(
        s1, t_start=540, avg_pos=0.72, zone="ENEMY", opp_race="T",
        scout_mem={"scouted_enemy_bases": 2.0, "scouted_army_val_lag60": 2200.0, "scouted_enemy_tech_tier": 2.0},
        scout_age_sec=40.0, bundle=bundle,
    )
    assert fow_out is not None
    assert 0.0 <= fow_out["p_win_fight_fow"] <= 1.0


def test_load_combat_frames_and_hd_viewer(tmp_path: Path) -> None:
    """Verify SC2-engine per-frame combat JSON normalization and HD viewer rendering."""
    import json
    from analysis.coach_viewer import render_interactive_html
    from analysis.game_coach import load_combat_frames

    import base64
    from analysis.batch_coach import select_hd_combat_windows

    fj = tmp_path / "sample.frames.json"
    fj.write_text(
        json.dumps(
            {
                "version": "combat_frames_v1",
                "sample_hz": 2.0,
                "bounds": [0.0, 160.0, 0.0, 160.0],
                "terrain": {
                    "x0": 10,
                    "y0": 10,
                    "w": 4,
                    "h": 4,
                    "grid": base64.b64encode(bytes([0, 16, 24, 56] * 4)).decode("ascii"),
                },
                "frames": [
                    [
                        450.0,
                        [
                            [1, 0, 80.0, 80.0, 75, 80, 40, 80, "Stalker"],
                            [2, 2, 86.0, 82.0, 120, 175, 0, 0, "SiegeTankSieged"],
                        ],
                    ]
                ],
            }
        ),
        encoding="utf-8",
    )
    cf = load_combat_frames(fj, target_pid=2)
    assert cf is not None
    assert cf["sample_hz"] == 2.0
    assert len(cf["frames"]) == 1
    assert cf.get("terrain", {}).get("w") == 4
    # Target pid=2 -> Stalker (pid=1) becomes is_own=0, SiegeTankSieged (pid=2) becomes is_own=1
    assert cf["frames"][0][1][0][0] == 0
    assert cf["frames"][0][1][1][0] == 1

    fake_rep = {
        "replay": "hd_test.SC2Replay",
        "duration_sec": 600,
        "duration_str": "10:00",
        "coached_player": {"pid": 2, "name": "ArchonBot", "race": "P", "won": False},
        "opponent": {"pid": 1, "name": "Opp", "race": "T"},
        "matchup": "PvT",
        "summary": {"peak_v5": 0.7, "peak_time": "7:00", "final_v5": 0.1, "was_throw": True, "n_comp_mismatches": 0, "n_missed_levers": 0, "n_unforced_errors": 0, "n_stale_intel_windows": 0},
        "turning_point": {"t_start": 420, "t_end": 480, "window_str": "7:00 -> 8:00", "delta_v5_pp": -50.0, "bank_at_end": 200},
        "top_takeaways": [],
        "engagements": [
            {"t_start": 200, "t_end": 220, "our_lost": 300, "opp_lost": 200},
            {"t_start": 430, "t_end": 465, "our_lost": 2400, "opp_lost": 1200},
        ],
        "combat_insights": [],
        "comp_mismatches": [],
        "missed_lever_summary": {},
        "missed_levers": [],
        "unforced_errors": [],
        "timeline": [{"t": 420, "time_str": "7:00", "v5": 0.7, "v_fow": 0.65, "p_combat": 0.5, "workers": 45, "opp_workers": 42, "army_val": 2000, "opp_army_val": 2000, "bases": 2, "opp_bases": 2, "bank": 200, "opp_bank": 200, "income": 1500, "opp_income": 1400, "tech_val": 400, "opp_tech_val": 400, "sq": 70, "supply_block_frac": 0.05, "scout_age_sec": 30, "our_style": "GATEWAY_CORE", "opp_style": "BIO_MEDIVAC", "rec_style": "ROBO_SPLASH", "comp_gap_pp": 2.0, "obs_levers": {}, "rec_levers": []}],
        "minimap": {"bounds": [0, 160, 0, 160], "mains": [[20, 20], [140, 140]], "structs": [], "deaths": [], "pos_snaps": []},
        "combat_frames": cf,
    }
    wins = select_hd_combat_windows(fake_rep, max_fights=1)
    assert len(wins) == 1 and wins[0][0] == 426.0 and wins[0][1] == 469.0

    out_html = render_interactive_html([fake_rep], tmp_path / "hd_coach.html")
    txt = out_html.read_text(encoding="utf-8")
    assert "HD ENGINE + TERRAIN" in txt and "combat_frames" in txt and "_terrainCanvas" in txt





