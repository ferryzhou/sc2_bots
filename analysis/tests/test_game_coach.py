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
    assert agg["games"][0]["replay"] == "test.SC2Replay"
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


def test_load_combat_frames_gzip_and_metadata(tmp_path: Path) -> None:
    """Verify .frames.json.gz round-trip loading, legacy 22.4 lps rescaling, and rich metadata tolerance."""
    import base64
    import gzip
    import json
    from analysis.coach_viewer import render_interactive_html
    from analysis.game_coach import load_combat_frames

    payload_16 = {
        "version": "combat_frames_v1",
        "replay": "sample.SC2Replay",
        "loops_per_sec": 16.0,
        "sample_hz": 2.0,
        "bounds": [0.0, 160.0, 0.0, 160.0],
        "meta": {
            "map_name": "Magannatha AIE",
            "players": [
                {"player_id": 1, "name": "BotA", "race": "Protoss", "result": "Win", "team": 0, "color": "#b4141e", "is_human": False},
                {"player_id": 2, "name": "ArchonBot", "race": "Protoss", "result": "Loss", "team": 1, "color": "#0042ff", "is_human": False},
            ],
            "game_loops": 15651,
            "duration_seconds": 978.19,
        },
        "stats": {"1": [{"t": 20.0, "supply_used": 14, "supply_made": 15, "army_value": 0, "workers": 13, "income_min": 780, "income_gas": 0, "unspent_min": 90, "unspent_gas": 0}]},
        "buildings": [[1, "Nexus", 40.0, 40.0, 0.0, -1, 0.0]],
        "features": [["m", 33.0, 40.0], ["g", 36.0, 46.0]],
        "terrain": {"x0": 10, "y0": 10, "w": 2, "h": 2, "grid": base64.b64encode(bytes([16, 20, 48, 56])).decode("ascii")},
        "frames": [[300.0, [[1, 0, 70.0, 70.0, 60, 80, 30, 80, "Stalker", 5], [2, 0, 75.0, 71.0, 100, 100, 50, 50, "Zealot", 0]]]],
    }
    gz_16 = tmp_path / "sample.frames.json.gz"
    with gzip.open(gz_16, "wt", encoding="utf-8") as fh:
        json.dump(payload_16, fh)
    cf_16 = load_combat_frames(gz_16, target_pid=2)
    assert cf_16 is not None
    assert cf_16["loops_per_sec"] == 16.0
    assert cf_16["frames"][0][0] == 300.0
    assert cf_16["frames"][0][1][0][0] == 0
    assert cf_16["frames"][0][1][1][0] == 1
    assert cf_16["frames"][0][1][0][9] == 5

    # Legacy gzipped file omitting loops_per_sec -> auto-rescaled by 22.4 / 16.0 = 1.4x
    payload_legacy = {k: v for k, v in payload_16.items() if k != "loops_per_sec"}
    payload_legacy["frames"] = [[100.0, [[1, 0, 70.0, 70.0, 80, 80, 80, 80, "Stalker"]]]]
    gz_legacy = tmp_path / "legacy.frames.json.gz"
    with gzip.open(gz_legacy, "wt", encoding="utf-8") as fh:
        json.dump(payload_legacy, fh)
    cf_legacy = load_combat_frames(gz_legacy, target_pid=1)
    assert cf_legacy is not None
    assert abs(cf_legacy["frames"][0][0] - 140.0) < 1e-6
    assert cf_legacy["frames"][0][1][0][0] == 1

    fake_rep = {
        "replay": "gz_test.SC2Replay",
        "duration_sec": 600,
        "duration_str": "10:00",
        "coached_player": {"pid": 2, "name": "ArchonBot", "race": "P", "won": False},
        "opponent": {"pid": 1, "name": "BotA", "race": "P"},
        "matchup": "PvP",
        "summary": {"peak_v5": 0.5, "peak_time": "5:00", "final_v5": 0.2, "was_throw": False, "n_comp_mismatches": 0, "n_missed_levers": 0, "n_unforced_errors": 0, "n_stale_intel_windows": 0},
        "turning_point": {"t_start": 280, "t_end": 320, "window_str": "4:40 -> 5:20", "delta_v5_pp": -25.0, "bank_at_end": 100},
        "top_takeaways": [],
        "engagements": [],
        "combat_insights": [],
        "comp_mismatches": [],
        "missed_lever_summary": {},
        "missed_levers": [],
        "unforced_errors": [],
        "timeline": [],
        "minimap": {"bounds": [0, 160, 0, 160], "mains": [[20, 20], [140, 140]], "structs": [], "deaths": [], "pos_snaps": []},
        "combat_frames": cf_16,
    }
    out_html = render_interactive_html([fake_rep], tmp_path / "gz_coach.html")
    assert "HD ENGINE + TERRAIN" in out_html.read_text(encoding="utf-8")


def test_hd_combat_metrics_antisymmetry_and_diagnostics() -> None:
    """Verify exact player-swap antisymmetry (<1e-9) of HD pre-fight features and micro root-cause tags."""
    import base64
    from analysis.hd_combat_metrics import (
        HD_PRE_FEATURE_KEYS,
        _is_combat_unit,
        diagnose_hd_fight,
        extract_hd_prefight_features,
    )

    assert _is_combat_unit([1, 0, 80.0, 80.0, 80, 80, 80, 80, "Stalker", 4])
    assert not _is_combat_unit([1, 0, 80.0, 80.0, 500, 500, 500, 500, "WarpGate", 0])
    assert not _is_combat_unit([1, 0, 80.0, 80.0, 200, 200, 200, 200, "Pylon", 0])

    # 20x20 terrain: left half (x<10) low ground (elev=2, pathable), right half high ground (elev=12, pathable),
    # x==10 ramp (bit 32), top/bottom borders unpathable cliffs.
    w, h = 20, 20
    grid = bytearray(w * h)
    for ry in range(h):
        for rx in range(w):
            if ry < 3 or ry >= h - 3:
                grid[ry * w + rx] = 2  # unpathable cliff
            elif rx == 10:
                grid[ry * w + rx] = 7 | 16 | 32  # ramp
            elif rx < 10:
                grid[ry * w + rx] = 2 | 16  # low ground
            else:
                grid[ry * w + rx] = 12 | 16  # high ground
    ter = {"x0": 70, "y0": 70, "w": w, "h": h, "grid": base64.b64encode(bytes(grid)).decode("ascii")}

    # Frame at t=450: Ours (1) on low ground/ramp with pre-damaged HP, idle cd=0; Opp (0) on high ground firing cd=6
    f_start_units = [
        [1, 0, 78.0, 79.0, 40, 80, 10, 80, "Stalker", 4],
        [1, 0, 79.0, 80.0, 45, 80, 15, 80, "Stalker", 0],
        [1, 0, 80.0, 80.0, 50, 80, 10, 80, "Stalker", 0],
        [1, 0, 79.0, 81.0, 40, 80, 10, 80, "Stalker", 0],
        # Split army far away
        [1, 2, 20.0, 20.0, 200, 200, 100, 100, "Immortal", 0],
        [1, 2, 22.0, 20.0, 200, 200, 100, 100, "Immortal", 0],
        [1, 2, 24.0, 20.0, 200, 200, 100, 100, "Immortal", 0],
        # Opp on high ground
        [0, 0, 84.0, 78.0, 55, 55, 0, 0, "Marine", 6],
        [0, 0, 85.0, 80.0, 55, 55, 0, 0, "Marine", 6],
        [0, 0, 84.0, 82.0, 55, 55, 0, 0, "Marine", 6],
        [0, 2, 86.0, 80.0, 175, 175, 0, 0, "SiegeTankSieged", 8],
    ]
    cf = {"sample_hz": 2.0, "terrain": ter, "frames": [[450.0, f_start_units], [452.0, f_start_units]]}
    swapped_units = [[1 - u[0], *u[1:]] for u in f_start_units]
    cf_swap = {"sample_hz": 2.0, "terrain": ter, "frames": [[450.0, swapped_units], [452.0, swapped_units]]}

    res1 = extract_hd_prefight_features(cf, 450.0, 81.0, 80.0)
    res2 = extract_hd_prefight_features(cf_swap, 450.0, 81.0, 80.0)
    assert res1 is not None and res2 is not None
    f1, _ = res1
    f2, _ = res2
    for k in HD_PRE_FEATURE_KEYS:
        assert abs(f1[k] + f2[k]) < 1e-9, f"Antisymmetry violated on {k}: {f1[k]} vs {f2[k]}"

    diag = diagnose_hd_fight(cf, {"t_start": 450.0, "t_end": 465.0, "cx": 81.0, "cy": 80.0, "net_trade": -600.0, "verdict": "DISASTER"})
    assert diag is not None
    assert "SPLIT_ARMY" in diag["hd_tags"]
    assert "LOW_PRE_FIGHT_EHP" in diag["hd_tags"]
    assert "IDLE_OR_STUTTER_DPS" in diag["hd_tags"]
    assert diag["elev_diff"] < -5.0
    assert any(t in diag["hd_tags"] for t in ("UPHILL_CHOKE_TRAP", "UPHILL_DISADVANTAGE"))


def test_combat_frames_timescale_alignment(tmp_path: Path) -> None:
    """Verify 16.0 lps files stay 1:1 and legacy 22.4 lps files auto-rescale by 1.4x."""
    import json
    from analysis.game_coach import load_combat_frames

    unit_row = [1, 0, 80.0, 80.0, 80, 80, 80, 80, "Stalker", 4]
    f16 = tmp_path / "new_16.frames.json"
    f16.write_text(json.dumps({"loops_per_sec": 16.0, "sample_hz": 2.0, "frames": [[450.0, [unit_row]]]}), encoding="utf-8")
    c16 = load_combat_frames(f16, target_pid=1)
    assert c16 is not None and abs(c16["frames"][0][0] - 450.0) < 1e-6

    f_legacy = tmp_path / "legacy_224.frames.json"
    f_legacy.write_text(json.dumps({"sample_hz": 2.0, "frames": [[400.0, [unit_row]]]}), encoding="utf-8")
    c_leg = load_combat_frames(f_legacy, target_pid=1)
    assert c_leg is not None and abs(c_leg["frames"][0][0] - 560.0) < 1e-6


def test_extract_engagements_splits_chained_megafight() -> None:
    """Verify continuous skirmishes spaced <=12s apart split cleanly at max_duration_sec."""
    from analysis.game_coach import extract_engagements

    deaths = [(200 + i * 8, 1 if i % 2 == 0 else 2, "Stalker", 80.0, 80.0) for i in range(40)]
    ev = {
        "length": 600,
        "death_events": deaths,
        "pos_events": [],
        "main_loc": {1: (20.0, 20.0), 2: (140.0, 140.0)},
        "players": {1: {"race": "P", "name": "P1"}, 2: {"race": "P", "name": "P2"}},
        "unit_born": [],
        "unit_init": [],
        "unit_done": [],
        "upgrades": [],
        "stats": [],
    }
    engs = extract_engagements(ev, target_pid=1, max_duration_sec=90)
    assert len(engs) >= 3, f"Expected >=3 split fights, got {len(engs)}"
    for e in engs:
        assert (e["t_end"] - e["t_start"]) <= 90, f"Fight exceeded 90s cap: {e['t_start']}..{e['t_end']}"


def test_batch_coach_format_leak_diff() -> None:
    import batch_coach as bc

    prev = {
        "bot_name": "iter56",
        "recent_record": {"win_rate_pct": 54.5},
        "throws_detected": 4,
        "throw_metrics": {"throw_rate_of_losses_pct": 40.0, "real_throws": 4},
        "median_tp_drop_pp": -30.0,
        "games_with_stale_intel_90s": 5,
        "avg_pre_fight_win_prob_pct": 42.0,
        "top_combat_loss_reasons": {"COMP_MISMATCH": 10, "BAD_FIGHT_SELECTION": 8},
        "top_missed_levers": {"HARASS": {"total_lift_pp": 200.0}},
    }
    curr = {
        "bot_name": "iter67",
        "recent_record": {"win_rate_pct": 43.9},
        "throws_detected": 8,
        "throw_metrics": {"throw_rate_of_losses_pct": 66.7, "real_throws": 8},
        "median_tp_drop_pp": -45.5,
        "games_with_stale_intel_90s": 8,
        "avg_pre_fight_win_prob_pct": 33.9,
        "top_combat_loss_reasons": {"COMP_MISMATCH": 20, "BAD_FIGHT_SELECTION": 21},
        "top_missed_levers": {"HARASS": {"total_lift_pp": 402.6}},
    }
    txt = bc.format_leak_diff(prev, curr)
    assert "iter56 -> iter67" in txt
    assert "-10.6 pp" in txt
    assert "4 -> 8 (+4)" in txt
    assert "COMP_MISMATCH 10->20 (+10)" in txt
    assert "HARASS 200->403pp" in txt


def test_accuracy_dashboard_renders(tmp_path: Path) -> None:
    """Verify analysis/accuracy_history.json loads cleanly and renders valid HTML and Markdown."""
    from analysis.render_accuracy_dashboard import (
        load_accuracy_history,
        render_dashboard_html,
        render_markdown_log,
    )

    import re
    hist = load_accuracy_history()
    assert len(hist.get("iterations", [])) >= 10
    assert len(hist.get("kpis", [])) == 4
    for it in hist["iterations"]:
        assert re.fullmatch(r"#\d+", str(it.get("pr", ""))), f"Expected numeric PR label, got {it.get('pr')!r}"
    md = render_markdown_log(hist, tmp_path / "MODEL_ACCURACY_LOG.md")
    assert "Omniscient Win Prob (v5)" in md and "0.9041" in md
    assert "#370" in md and "v5-bot" in md
    out_html = render_dashboard_html(hist, tmp_path / "dashboard.html")
    htxt = out_html.read_text(encoding="utf-8")
    assert "Model Accuracy" in htxt and "trendChart" in htxt
    assert "#370" in htxt and "v5-bot" in htxt and "v5_bot" in htxt


def test_replay_player_gz_deeplinks(tmp_path: Path) -> None:
    from urllib.parse import parse_qs, urlparse
    from analysis.batch_coach import (
        aggregate_systemic_leaks,
        attach_frames_gz_links,
        build_replay_player_gz_url,
    )
    from analysis.coach_viewer import render_interactive_html

    base_player = "https://ferryzhou.github.io/web-apps/sc2-replay-player/"
    gz = "https://ferryzhou.github.io/web-apps/sc2-replay-player/replays/aa_12345.frames.json.gz"
    deep = build_replay_player_gz_url(base_player, gz, seek_sec=420.4)
    qs = parse_qs(urlparse(deep).query)
    assert qs["gz"] == [gz]
    assert qs["t"] == ["420.4"]

    rep = {
        "replay": "aa_12345.SC2Replay",
        "match_id": 12345,
        "match_url": "https://aiarena.net/matches/12345/",
        "replay_url": None,
        "replay_player_url": base_player,
        "matchup": "PvP",
        "duration_str": "10:00",
        "coached_player": {"pid": 1, "name": "ArchonBot", "race": "P", "won": False},
        "opponent": {"pid": 2, "name": "Opp", "race": "P"},
        "summary": {
            "peak_v5": 0.72, "peak_time": "6:00", "final_v5": 0.05, "was_throw": True,
            "n_comp_mismatches": 0, "n_missed_levers": 0, "n_unforced_errors": 0, "n_stale_intel_windows": 0,
        },
        "turning_point": {"t_start": 420.0, "t_end": 540.0, "window_str": "7:00 -> 9:00", "delta_v5_pp": -50.0, "bank_at_end": 300.0},
        "throw_analysis": {"is_throw": True, "throw_type": "REAL_THROW", "throw_reason": "REAL_THROW_BAD_ENGAGEMENT"},
        "timeline": [{
            "t": 360.0, "v5": 0.72, "fow_v5": 0.65, "p_combat": 0.6,
            "income": 1200, "opp_income": 1100, "bases": 3, "opp_bases": 3,
            "workers": 55, "opp_workers": 52, "army": 2000, "opp_army": 1800,
            "bank": 200, "opp_bank": 200, "tech_val": 400, "opp_tech_val": 400,
            "sq": 120, "supply_block_frac": 0.02,
        }],
        "missed_lever_summary": {},
        "missed_levers": [],
        "comp_mismatches": [],
        "unforced_errors": [],
        "engagements": [],
        "top_takeaways": [],
    }
    attach_frames_gz_links(rep, Path("/tmp/aa_12345.SC2Replay"), "https://ferryzhou.github.io/web-apps/sc2-replay-player/replays/")
    assert rep["frames_gz_url"] == gz
    assert rep["replay_player_gz_url"] == build_replay_player_gz_url(base_player, gz, seek_sec=420.0)

    summary = aggregate_systemic_leaks("ArchonBot", [rep])
    assert summary["games"][0]["frames_gz_url"] == gz
    assert summary["games"][0]["replay_player_gz_url"] == rep["replay_player_gz_url"]

    out_html = tmp_path / "coach_gz.html"
    render_interactive_html([rep], out_html)
    html_txt = out_html.read_text(encoding="utf-8")
    assert "Watch HD Replay" in html_txt
    assert "aa_12345.frames.json.gz" in html_txt


def test_classify_throw_distinguishes_outmacroed_and_single_tick_spikes() -> None:
    from analysis.batch_coach import aggregate_systemic_leaks, format_systemic_report
    from analysis.game_coach import _compute_macro_summary, classify_throw

    def _snap(workers: float, bases: float, income: float, army: float, bank: float = 200.0, sb: float = 0.02) -> dict[str, float]:
        return {
            "workers": workers, "bases": bases, "income": income, "army_val": army,
            "active_army": army, "army_supply": max(0.0, army / 65.0), "army_share": 0.5,
            "in_prog_army": 200.0, "combat_upgrades": 1.0, "upgrades": 2.0, "tech_val": 900.0,
            "splash_val": 300.0, "siege_zone_val": 0.0, "air_army_val": 0.0, "air_uncontested": 0.0,
            "anti_air_val": 600.0, "cloak_uncontested": 0.0, "anti_armored_edge": 0.0, "anti_light_edge": 0.0,
            "static_def_val": 150.0, "bank": bank, "supply_block_frac": sb, "recent_trade_60s": 0.0,
            "is_protoss": 1.0, "is_terran": 0.0, "is_zerg": 0.0,
        }

    ev = {"units": {}, "players": {1: {"race": "P"}, 2: {"race": "P"}}}

    # 1. Single 30s tick 68% spike while down in income/bases -> NOT a throw, classified OUTMACROED
    tl_spike = [
        {"t": 450, "v5": 0.52, "workers": 45, "opp_workers": 52, "income": 2000, "opp_income": 2600, "bases": 2, "opp_bases": 3, "army_val": 1500, "opp_army_val": 1800},
        {"t": 480, "v5": 0.68, "workers": 48, "opp_workers": 55, "income": 2100, "opp_income": 2700, "bases": 2, "opp_bases": 3, "army_val": 1800, "opp_army_val": 1900},
        {"t": 510, "v5": 0.44, "workers": 48, "opp_workers": 60, "income": 2000, "opp_income": 3200, "bases": 2, "opp_bases": 4, "army_val": 1600, "opp_army_val": 2600},
    ]
    ms_spike = _compute_macro_summary(tl_spike)
    assert ms_spike["outmacroed"] is True
    pairs_spike = {
        450: {"p1": _snap(45, 2, 2000, 1500), "p2": _snap(52, 3, 2600, 1800)},
        480: {"p1": _snap(48, 2, 2100, 1800), "p2": _snap(55, 3, 2700, 1900)},
        510: {"p1": _snap(48, 2, 2000, 1600), "p2": _snap(60, 4, 3200, 2600)},
    }
    ta_spike = classify_throw(
        ev, 1, pairs=pairs_spike, peak_t=480, peak_v5=0.68, won=False,
        turning_point={"t_start": 480, "t_end": 510, "window_str": "8:00 -> 8:30", "delta_v5_pp": -24.0},
        engagements=[], timeline=tl_spike, macro_summary=ms_spike,
    )
    assert ta_spike["is_throw"] is False
    assert ta_spike["throw_type"] == "OUTMACROED"
    assert ta_spike["throw_reason"] == "OUTMACROED_ECO_DEFICIT"

    # 2. SLOW_BLEED_OR_OUTMACROED on sustained lead without decisive blunder -> is_throw=False, OUTMACROED (never REAL_THROW)
    tl_bleed = [
        {"t": 540, "v5": 0.74, "workers": 60, "opp_workers": 58, "income": 3000, "opp_income": 2900, "bases": 3, "opp_bases": 3, "army_val": 2600, "opp_army_val": 2500},
        {"t": 570, "v5": 0.72, "workers": 60, "opp_workers": 60, "income": 2900, "opp_income": 3000, "bases": 3, "opp_bases": 3, "army_val": 2500, "opp_army_val": 2600},
        {"t": 600, "v5": 0.56, "workers": 60, "opp_workers": 68, "income": 2800, "opp_income": 3600, "bases": 3, "opp_bases": 4, "army_val": 2500, "opp_army_val": 3100},
    ]
    pairs_bleed = {
        540: {"p1": _snap(60, 3, 3000, 2600), "p2": _snap(58, 3, 2900, 2500)},
        570: {"p1": _snap(60, 3, 2900, 2500), "p2": _snap(60, 3, 3000, 2600)},
        600: {"p1": _snap(60, 3, 2800, 2500), "p2": _snap(68, 4, 3600, 3100)},
    }
    ta_bleed = classify_throw(
        ev, 1, pairs=pairs_bleed, peak_t=540, peak_v5=0.74, won=False,
        turning_point={"t_start": 540, "t_end": 600, "window_str": "9:00 -> 10:00", "delta_v5_pp": -18.0},
        engagements=[], timeline=tl_bleed, macro_summary=_compute_macro_summary(tl_bleed),
    )
    assert ta_bleed["throw_reason"] == "SLOW_BLEED_OR_OUTMACROED"
    assert ta_bleed["throw_type"] == "OUTMACROED"
    assert ta_bleed["is_throw"] is False

    # 3. Sustained mid/late lead (>=75% across multiple windows at >=8:00, ahead in army/eco) lost in bad fight -> REAL_THROW
    tl_throw = [
        {"t": 810, "v5": 0.88, "workers": 74, "opp_workers": 68, "income": 4200, "opp_income": 3000, "bases": 4, "opp_bases": 3, "army_val": 6200, "opp_army_val": 3800},
        {"t": 840, "v5": 0.92, "workers": 76, "opp_workers": 68, "income": 4500, "opp_income": 2900, "bases": 4, "opp_bases": 3, "army_val": 7000, "opp_army_val": 3600},
        {"t": 900, "v5": 0.18, "workers": 70, "opp_workers": 70, "income": 3200, "opp_income": 3600, "bases": 4, "opp_bases": 4, "army_val": 1800, "opp_army_val": 5000},
    ]
    pairs_throw = {
        810: {"p1": _snap(74, 4, 4200, 6200), "p2": _snap(68, 3, 3000, 3800)},
        840: {"p1": _snap(76, 4, 4500, 7000), "p2": _snap(68, 3, 2900, 3600)},
        900: {"p1": _snap(70, 4, 3200, 1800), "p2": _snap(70, 4, 3600, 5000)},
    }
    ta_real = classify_throw(
        ev, 1, pairs=pairs_throw, peak_t=840, peak_v5=0.92, won=False,
        turning_point={"t_start": 840, "t_end": 900, "window_str": "14:00 -> 15:00", "delta_v5_pp": -74.0},
        engagements=[{
            "t_start": 850, "t_end": 885, "our_lost": 5200.0, "opp_lost": 1200.0,
            "net_trade": -4000.0, "our_workers_lost": 0, "zone": "ENEMY",
            "p_win_fight": 0.72, "execution_residual": -0.95,
        }],
        timeline=tl_throw, macro_summary=_compute_macro_summary(tl_throw),
    )
    assert ta_real["is_throw"] is True
    assert ta_real["throw_type"] == "REAL_THROW"
    assert ta_real["throw_reason"] == "REAL_THROW_MICRO_OR_DIVE"

    # 4. aggregate_systemic_leaks reports outmacroed_losses & loss_categories
    fake_out = {
        "replay": "out.SC2Replay", "matchup": "PvZ", "duration_str": "12:00",
        "summary": {"was_throw": False, "peak_v5": 0.68, "sustained_peak_v5": 0.52, "n_stale_intel_windows": 0, "throw_type": "OUTMACROED", "throw_reason": "OUTMACROED_ECO_DEFICIT"},
        "macro_summary": ms_spike,
        "turning_point": {"window_str": "8:00 -> 8:30", "delta_v5_pp": -24.0, "bank_at_end": 200.0},
        "missed_lever_summary": {}, "comp_mismatches": [], "unforced_errors": [],
        "engagements": [], "combat_insights": [], "throw_analysis": ta_spike, "top_takeaways": [],
    }
    fake_real = {
        "replay": "real.SC2Replay", "matchup": "PvT", "duration_str": "18:00",
        "summary": {"was_throw": True, "peak_v5": 0.92, "sustained_peak_v5": 0.88, "n_stale_intel_windows": 0, "throw_type": "REAL_THROW", "throw_reason": "REAL_THROW_MICRO_OR_DIVE"},
        "macro_summary": _compute_macro_summary(tl_throw),
        "turning_point": {"window_str": "14:00 -> 15:00", "delta_v5_pp": -74.0, "bank_at_end": 400.0},
        "missed_lever_summary": {}, "comp_mismatches": [], "unforced_errors": [],
        "engagements": [], "combat_insights": [], "throw_analysis": ta_real, "top_takeaways": [],
    }
    agg = aggregate_systemic_leaks("ArchonBot", [fake_out, fake_real])
    assert agg["throws_detected"] == 1
    assert agg["outmacroed_losses"] == 1
    assert agg["throw_metrics"]["outmacroed_losses"] == 1
    assert agg["loss_categories"] == {"REAL_THROW": 1, "OUTMACROED": 1}
    txt = format_systemic_report(agg)
    assert "Out-macro'd: 1" in txt
    assert "Loss Categories" in txt









