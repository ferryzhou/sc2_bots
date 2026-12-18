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
    for svg_id in ("armyChart", "workersChart", "incomeChart", "extraChart"):
        assert svg_id in html_txt

