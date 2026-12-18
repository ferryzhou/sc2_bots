"""Unit tests for overmind/train/mine_replay_skirmishes.py."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

_REPO_ROOT = str(Path(__file__).resolve().parents[2])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from overmind.bot.policy import CombatEvaluator
from overmind.bot.rl_schema import COMBAT_DIM
from overmind.train.mine_replay_skirmishes import (
    DeathEvent,
    build_combat_snapshot_from_units,
    canonical_unit_name,
    cluster_death_events,
    load_mined_skirmishes,
    mine_replay,
    train_combat_v7,
)


def test_canonical_unit_name_aliases() -> None:
    assert canonical_unit_name("LurkerMPBurrowed") == "LURKERMP"
    assert canonical_unit_name("SiegeTankSieged") == "SIEGETANKSIEGED"
    assert canonical_unit_name("HellionTank") == "HELLION"
    assert canonical_unit_name("Roach") == "ROACH"


def test_build_combat_snapshot_shape_bounds_and_antisymmetry() -> None:
    own = ["ROACH", "ROACH", "HYDRALISK", "BANELING"]
    enemy = ["MARINE", "MARINE", "MARAUDER", "SIEGETANKSIEGED"]

    snap_a = build_combat_snapshot_from_units(own, enemy, own_hp_frac=0.95, enemy_hp_frac=0.95, on_creep=True)
    vec_a = snap_a.to_vector()
    assert vec_a.shape == (COMBAT_DIM,)
    assert vec_a.dtype == np.float32
    assert np.all(np.isfinite(vec_a))
    # All normalized features except value_ratio_log (idx 2, in [-1, 1]) are in [0, 1]
    for i in range(COMBAT_DIM):
        if i == 2:
            assert -1.0 <= vec_a[i] <= 1.0
        else:
            assert 0.0 <= vec_a[i] <= 1.0

    # Swapping own <-> enemy must negate value_ratio_log and swap value/dps/range/splash
    snap_b = build_combat_snapshot_from_units(enemy, own, own_hp_frac=0.95, enemy_hp_frac=0.95, on_creep=True)
    vec_b = snap_b.to_vector()
    assert vec_b.shape == (COMBAT_DIM,)
    assert vec_a[0] == pytest.approx(vec_b[1], abs=1e-6)
    assert vec_a[1] == pytest.approx(vec_b[0], abs=1e-6)
    assert vec_a[2] == pytest.approx(-vec_b[2], abs=1e-6)
    assert vec_a[5] == pytest.approx(vec_b[6], abs=1e-6)
    assert vec_a[6] == pytest.approx(vec_b[5], abs=1e-6)
    assert vec_a[7] == pytest.approx(vec_b[8], abs=1e-6)
    assert vec_a[8] == pytest.approx(vec_b[7], abs=1e-6)
    assert vec_a[11] == pytest.approx(vec_b[12], abs=1e-6)
    assert vec_a[12] == pytest.approx(vec_b[11], abs=1e-6)


def test_cluster_death_events_splits_space_and_time() -> None:
    deaths = [
        # Cluster 1 at (50, 50), t=100..105
        DeathEvent(100.0, 1, 1, "ROACH", (50.0, 50.0), 112.5),
        DeathEvent(102.0, 2, 2, "MARINE", (54.0, 51.0), 50.0),
        DeathEvent(105.0, 2, 3, "MARAUDER", (52.0, 48.0), 137.5),
        # Distant simultaneous cluster 2 at (120, 120), t=101..104
        DeathEvent(101.0, 1, 4, "ZERGLING", (120.0, 120.0), 25.0),
        DeathEvent(104.0, 2, 5, "ZEALOT", (122.0, 118.0), 100.0),
        # Lone death far later (filtered out by min_deaths=2)
        DeathEvent(200.0, 1, 6, "ROACH", (50.0, 50.0), 112.5),
    ]
    clusters = cluster_death_events(deaths, window_sec=12.0, radius=20.0, min_deaths=2)
    assert len(clusters) == 2
    sizes = sorted(len(c.deaths) for c in clusters)
    assert sizes == [2, 3]


def test_mine_replay_zvz_antisymmetry_and_label_bounds() -> None:
    """In a synthetic ZvZ skirmish, both Zerg perspectives have exact y1 + y2 == 1 and opposite ratio_log."""
    events = [
        # Spawn 3 Roaches for P1 and 2 Roaches for P2 near (60, 60)
        SimpleNamespace(name="UnitBornEvent", second=10, control_pid=1, unit_id=101, unit_type_name="Hatchery", x=60, y=60),
        SimpleNamespace(name="UnitBornEvent", second=100, control_pid=1, unit_id=1, unit_type_name="Roach", x=58, y=60),
        SimpleNamespace(name="UnitBornEvent", second=100, control_pid=1, unit_id=2, unit_type_name="Roach", x=59, y=60),
        SimpleNamespace(name="UnitBornEvent", second=100, control_pid=1, unit_id=3, unit_type_name="Roach", x=60, y=61),
        SimpleNamespace(name="UnitBornEvent", second=100, control_pid=2, unit_id=4, unit_type_name="Roach", x=63, y=60),
        SimpleNamespace(name="UnitBornEvent", second=100, control_pid=2, unit_id=5, unit_type_name="Roach", x=64, y=60),
        # Skirmish at t=110..114: P1 loses 1 Roach (112.5), P2 loses 2 Roaches (225.0)
        SimpleNamespace(name="UnitDiedEvent", second=110, unit_id=4, x=62, y=60),
        SimpleNamespace(name="UnitDiedEvent", second=112, unit_id=1, x=60, y=60),
        SimpleNamespace(name="UnitDiedEvent", second=114, unit_id=5, x=63, y=60),
    ]
    fake_replay = SimpleNamespace(
        raw_data={
            "replay.details": {
                "players": [
                    {"name": "ZergA", "race": "Zerg", "result": 1},
                    {"name": "ZergB", "race": "Zerg", "result": 2},
                ]
            }
        },
        tracker_events=events,
    )
    fake_sc2reader = SimpleNamespace(load_replay=lambda path, load_level=3: fake_replay)

    sks = mine_replay(Path("synthetic_zvz.SC2Replay"), fake_sc2reader)
    assert len(sks) == 2
    by_pid = {s["pid"]: s for s in sks}
    s1, s2 = by_pid[1], by_pid[2]

    assert len(s1["x"]) == COMBAT_DIM
    assert len(s2["x"]) == COMBAT_DIM
    assert 0.0 <= s1["y"] <= 1.0
    assert 0.0 <= s2["y"] <= 1.0
    # P1 lost 1 Roach, P2 lost 2 Roaches -> y1 = 2/3, y2 = 1/3
    assert s1["y"] == pytest.approx(2.0 / 3.0, abs=1e-3)
    assert s2["y"] == pytest.approx(1.0 / 3.0, abs=1e-3)
    assert s1["y"] + s2["y"] == pytest.approx(1.0, abs=1e-3)
    # value_ratio_log (idx 2) is exact negative across P1 <-> P2
    assert s1["x"][2] > 0.0
    assert s1["x"][2] == pytest.approx(-s2["x"][2], abs=1e-4)
    # P1 has a Hatchery at (60, 60) so on_creep == 1.0 for P1, 0.0 for P2
    assert s1["x"][13] == 1.0
    assert s2["x"][13] == 0.0


def test_load_mined_and_train_v7_smoke(tmp_path: Path) -> None:
    """Verify mined JSONL loader and train_combat_v7 produce a valid CombatEvaluator .npz."""
    # Create tiny synthetic live trajectories (2 games) + mined skirmishes
    live_dir = tmp_path / "live"
    live_dir.mkdir()
    win_vec = build_combat_snapshot_from_units(["ROACH"] * 6, ["MARINE"] * 3, on_creep=True).to_vector().tolist()
    lose_vec = build_combat_snapshot_from_units(["ZERGLING"] * 4, ["SIEGETANKSIEGED"] * 2, on_creep=False).to_vector().tolist()

    for gid in range(2):
        game = {
            "game_id": f"g{gid}",
            "skirmishes": [
                {"t": 100.0, "x": win_vec, "y": 0.9, "tactic": 2},
                {"t": 200.0, "x": lose_vec, "y": 0.1, "tactic": 1},
            ],
        }
        (live_dir / f"g{gid}.jsonl").write_text(json.dumps(game) + "\n", encoding="utf-8")

    mined_path = tmp_path / "mined.jsonl"
    mined_lines = [
        json.dumps({"game_id": "m1", "x": win_vec, "y": 0.95, "tactic": 2}),
        json.dumps({"game_id": "m1", "x": lose_vec, "y": 0.05, "tactic": 1}),
    ]
    mined_path.write_text("\n".join(mined_lines) + "\n", encoding="utf-8")

    mds = load_mined_skirmishes(mined_path)
    assert mds.features.shape == (2, COMBAT_DIM)
    assert np.all((mds.labels >= 0.0) & (mds.labels <= 1.0))

    out_npz = tmp_path / "combat_v7_test.npz"
    res = train_combat_v7(
        live_dir=live_dir,
        mined_path=mined_path,
        out_path=out_npz,
        hidden=16,
        epochs=10,
        batch_size=4,
        min_mined_army=0.0,
        min_mined_lost=0.0,
        num_teachers=2,
    )
    assert out_npz.is_file()
    assert res["mined_n"] == 2
    ev = CombatEvaluator(out_npz)
    p_win = ev.predict_win_prob(build_combat_snapshot_from_units(["ROACH"] * 6, ["MARINE"] * 3, on_creep=True))
    p_lose = ev.predict_win_prob(build_combat_snapshot_from_units(["ZERGLING"] * 4, ["SIEGETANKSIEGED"] * 2, on_creep=False))
    assert 0.0 <= p_win <= 1.0
    assert 0.0 <= p_lose <= 1.0
