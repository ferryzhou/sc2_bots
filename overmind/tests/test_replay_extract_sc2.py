"""Pure-Python unit tests for headless SC2 replay extractor (`replay_extract_sc2.py`)."""

from __future__ import annotations

import json
from pathlib import Path

from overmind.bot.rl_schema import MacroSnapshot, Posture, TechTarget
from overmind.train.dataset import load_macro_dataset
from overmind.train.replay_extract_sc2 import (
    RawFrameSample,
    classify_army_bucket,
    infer_labels_from_samples,
    resolve_map_path,
)


def test_resolve_map_path_exact_match_only(tmp_path: Path) -> None:
    (tmp_path / "PersephoneAIE_v4.SC2Map").write_bytes(b"map1")
    (tmp_path / "UltraloveAIE.SC2Map").write_bytes(b"map2")

    assert resolve_map_path("PersephoneAIE_v4.SC2Map", tmp_path) == tmp_path / "PersephoneAIE_v4.SC2Map"
    assert resolve_map_path("UltraloveAIE_v2.SC2Map", tmp_path) is None
    assert resolve_map_path("NonExistentMap.SC2Map", tmp_path) is None


def test_classify_army_bucket() -> None:
    assert classify_army_bucket("ZERGLING") == 0
    assert classify_army_bucket("BANELING") == 0
    assert classify_army_bucket("ROACH") == 1
    assert classify_army_bucket("RAVAGER") == 1
    assert classify_army_bucket("HYDRALISK") == 2
    assert classify_army_bucket("MUTALISK") == 3
    assert classify_army_bucket("DRONE") is None


def test_infer_labels_from_samples_and_dataset_compatibility(tmp_path: Path) -> None:
    samples = [
        RawFrameSample(
            t=120.0,
            snap=MacroSnapshot(game_time=120.0, enemy_race="terran", workers=20, bases=2, has_pool=True),
            bases_total=2,
            gas_total=1,
            drones_born_cum=8,
            army_larva_born_cum=2,
            bucket_born_cum=(2.0, 0.0, 0.0, 0.0),
            army_attacking_far=False,
            harass_active=False,
            remote_worker_kills_cum=0,
        ),
        RawFrameSample(
            t=130.0,
            snap=MacroSnapshot(
                game_time=130.0,
                enemy_race="terran",
                workers=24,
                bases=2,
                has_pool=True,
                has_roach_warren=True,
                own_army_value=200.0,
                enemy_threat_at_home=500.0,
            ),
            bases_total=3,
            gas_total=2,
            drones_born_cum=12,
            army_larva_born_cum=4,
            bucket_born_cum=(2.0, 2.0, 0.0, 0.0),
            army_attacking_far=False,
            harass_active=False,
            remote_worker_kills_cum=0,
        ),
        RawFrameSample(
            t=140.0,
            snap=MacroSnapshot(
                game_time=140.0,
                enemy_race="terran",
                workers=26,
                bases=3,
                has_pool=True,
                has_roach_warren=True,
                own_army_value=900.0,
                enemy_threat_at_home=0.0,
            ),
            bases_total=3,
            gas_total=2,
            drones_born_cum=12,
            army_larva_born_cum=10,
            bucket_born_cum=(4.0, 6.0, 0.0, 0.0),
            army_attacking_far=True,
            harass_active=True,
            remote_worker_kills_cum=2,
        ),
    ]
    steps = infer_labels_from_samples(samples, terminal_reward=1.0, interval_sec=10.0)
    assert len(steps) == 3
    # Step 0: MACRO_EXPAND with high drone ratio (4 drones / (4+2) = 0.6667)
    assert steps[0]["posture"] == int(Posture.MACRO_EXPAND)
    assert steps[0]["dr"] > 0.5
    # Step 1: outnumbered home threat -> DEFEND and harass_window=False
    assert steps[1]["posture"] == int(Posture.DEFEND)
    assert steps[1]["harass_window"] is False
    # Step 2: far army + harass_active -> ATTACK + harass_window=True
    assert steps[2]["posture"] == int(Posture.ATTACK)
    assert steps[2]["harass_window"] is True
    assert steps[2]["done"] is True
    assert steps[2]["r"] == 1.0

    # Verify 100% compatibility with dataset.py
    traj = {
        "game_id": "test_sc2_p1",
        "policy_version": "sc2_headless_replay",
        "enemy_race": "terran",
        "result": "Victory",
        "terminal_reward": 1.0,
        "steps": steps,
    }
    (tmp_path / "test_sc2_p1.jsonl").write_text(json.dumps(traj) + "\n")
    ds = load_macro_dataset(tmp_path)
    assert ds.num_games == 1
    assert len(ds.actions) == 3
    assert ds.techs[1] == int(TechTarget.ROACH_RAVAGER)
