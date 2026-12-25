"""Unit tests for PhoenixBot release verification gates (`scripts/ab_gate.py`, `scripts/upload_to_aiarena.py`)."""

from __future__ import annotations

import pathlib
import sys
from unittest.mock import patch

import pytest

SCRIPTS_DIR = pathlib.Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import ab_gate  # noqa: E402
import upload_to_aiarena  # noqa: E402


def test_build_slots_and_roster_validity() -> None:
    slots = ab_gate.build_slots(["VeTerran-revived", "norman"], ["PersephoneAIE_v4", "LeyLinesAIE_v3"])
    assert slots == [
        ("VeTerran-revived", "PersephoneAIE_v4"),
        ("VeTerran-revived", "LeyLinesAIE_v3"),
        ("norman", "PersephoneAIE_v4"),
        ("norman", "LeyLinesAIE_v3"),
    ]
    manifest = ab_gate.load_manifest_index()
    default_ops = ab_gate.DEFAULT_ROSTER.split(",")
    fast_ops = ab_gate.FAST_ROSTER.split(",")
    for name in default_ops:
        assert name in manifest, f"{name} missing from results/opponents.json"
    for name in fast_ops:
        assert name in manifest, f"{name} missing from results/opponents.json"
    for broken in ("Thssprtssbt", "sludgement2-revived"):
        assert broken not in default_ops, f"{broken} should not be in DEFAULT_ROSTER"
        assert broken not in fast_ops, f"{broken} should not be in FAST_ROSTER"
    pool = ab_gate.load_map_pool()
    assert set(ab_gate.DEFAULT_MAPS.split(",")).issubset(pool)
    assert set(ab_gate.FAST_MAPS.split(",")).issubset(pool)


def test_evaluate_gate_passes_clean_upgrade() -> None:
    base_c = {"avg_v5_mean": 0.55, "real_throws": 1, "avg_sb_pct": 4.0}
    cand_c = {"avg_v5_mean": 0.58, "real_throws": 1, "avg_sb_pct": 3.5}
    ok, failures = ab_gate.evaluate_gate(
        base_wins=8,
        cand_wins=9,
        regressions=0,
        candidate_missing=0,
        base_coach=base_c,
        cand_coach=cand_c,
    )
    assert ok is True
    assert failures == []


def test_evaluate_gate_blocks_missing_wl_and_coach_regressions() -> None:
    base_c = {"avg_v5_mean": 0.62, "real_throws": 0, "avg_sb_pct": 3.0}
    cand_c = {"avg_v5_mean": 0.56, "real_throws": 2, "avg_sb_pct": 7.5}
    ok, failures = ab_gate.evaluate_gate(
        base_wins=8,
        cand_wins=7,
        regressions=1,
        candidate_missing=1,
        base_coach=base_c,
        cand_coach=cand_c,
        max_v5_drop_pp=3.0,
        max_extra_throws=0,
        max_sb_increase_pp=3.0,
    )
    assert ok is False
    assert len(failures) == 6

    # Disabling coach_gate ignores continuous metrics but still enforces discrete checks.
    ok2, failures2 = ab_gate.evaluate_gate(
        base_wins=8,
        cand_wins=8,
        regressions=0,
        candidate_missing=0,
        base_coach=base_c,
        cand_coach=cand_c,
        coach_gate=False,
    )
    assert ok2 is True
    assert failures2 == []


def test_evaluate_gate_ignores_throw_on_strictly_improved_loss() -> None:
    base_c = {
        "avg_v5_mean": 0.3963,
        "real_throws": 0,
        "avg_sb_pct": 6.8,
        "per_slot": {
            "VeTerran-revived|LeyLinesAIE_v3": {
                "result": "Defeat",
                "v5_mean": 0.205,
                "peak_v5": 0.474,
                "was_throw": False,
            },
        },
    }
    cand_c = {
        "avg_v5_mean": 0.5506,
        "real_throws": 1,
        "avg_sb_pct": 4.3,
        "per_slot": {
            "VeTerran-revived|LeyLinesAIE_v3": {
                "result": "Defeat",
                "v5_mean": 0.365,
                "peak_v5": 0.868,
                "was_throw": True,
            },
        },
    }
    ok, failures = ab_gate.evaluate_gate(
        base_wins=2,
        cand_wins=4,
        regressions=0,
        candidate_missing=0,
        base_coach=base_c,
        cand_coach=cand_c,
    )
    assert ok is True
    assert failures == []


def test_evaluate_gate_blocks_throw_on_regressed_loss() -> None:
    base_c = {
        "avg_v5_mean": 0.50,
        "real_throws": 0,
        "avg_sb_pct": 4.0,
        "per_slot": {
            "VeTerran-revived|LeyLinesAIE_v3": {
                "result": "Defeat",
                "v5_mean": 0.45,
                "peak_v5": 0.55,
                "was_throw": False,
            },
        },
    }
    cand_c = {
        "avg_v5_mean": 0.49,
        "real_throws": 1,
        "avg_sb_pct": 4.0,
        "per_slot": {
            "VeTerran-revived|LeyLinesAIE_v3": {
                "result": "Defeat",
                "v5_mean": 0.30,
                "peak_v5": 0.82,
                "was_throw": True,
            },
        },
    }
    ok, failures = ab_gate.evaluate_gate(
        base_wins=2,
        cand_wins=2,
        regressions=0,
        candidate_missing=0,
        base_coach=base_c,
        cand_coach=cand_c,
    )
    assert ok is False
    assert any("real_throws" in msg for msg in failures)


def test_ab_gate_default_concurrency_is_one() -> None:
    src = (SCRIPTS_DIR / "ab_gate.py").read_text()
    assert 'parser.add_argument("--concurrency", type=int, default=1)' in src


def test_ab_gate_fast_dry_run_succeeds() -> None:
    import subprocess

    res = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "ab_gate.py"), "--bot", "phoenix", "--fast", "--dry-run"],
        cwd=SCRIPTS_DIR.parent,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    assert "concurrency=1" in res.stdout
    assert "Dry run complete" in res.stdout


def test_upload_blocks_dirty_tree_by_default(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    fake_zip = tmp_path / "PhoenixBot.zip"
    fake_zip.write_bytes(b"zip")
    monkeypatch.setenv("AIARENA_API_TOKEN", "dummy-token-for-unit-test")
    monkeypatch.setattr(sys, "argv", ["upload_to_aiarena.py", "--bot", "phoenix", "--bot-id", "772", "--zip", str(fake_zip)])

    with patch.object(upload_to_aiarena, "_git_meta", return_value=("abc1234", "wip", True)):
        with patch.object(upload_to_aiarena, "upload_zip") as mock_up:
            with pytest.raises(SystemExit, match="UPLOAD BLOCKED"):
                upload_to_aiarena.main()
            mock_up.assert_not_called()

    # --allow-dirty explicitly bypasses the lock.
    monkeypatch.setattr(
        sys, "argv",
        ["upload_to_aiarena.py", "--bot", "phoenix", "--bot-id", "772", "--zip", str(fake_zip), "--allow-dirty"],
    )
    with patch.object(upload_to_aiarena, "_git_meta", return_value=("abc1234", "wip", True)):
        with patch.object(upload_to_aiarena, "upload_zip") as mock_up:
            with patch.object(upload_to_aiarena, "record_upload"):
                upload_to_aiarena.main()
            mock_up.assert_called_once()
