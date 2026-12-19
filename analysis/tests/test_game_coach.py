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
    for key in ("income", "opp_income", "opp_bases", "bank", "opp_bank", "tech_val", "opp_tech_val", "sq"):
        assert key in report["timeline"][0]
    assert "turning_point" in report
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
    for svg_id in ("armyChart", "workersChart", "incomeChart", "extraChart", "combatGrid"):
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
        "top_takeaways": [{"headline": "Worst fight at 7:00-7:08 (HOME)."}],
    }
    agg = aggregate_systemic_leaks("TestBot", [fake_rep])
    assert agg["throws_detected"] == 1
    assert agg["disaster_fights_by_zone"]["HOME"] == 1
    assert agg["top_combat_loss_reasons"]["MINERAL_LINE_RAID"] == 1
    assert agg["unforced_errors_by_lever"]["EXPAND"] == 1
    txt = format_systemic_report(agg)
    assert "Systemic Leak Audit: TestBot" in txt
    assert "Top Combat Loss Reasons" in txt



