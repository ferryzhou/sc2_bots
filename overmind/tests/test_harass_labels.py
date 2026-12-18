"""Unit tests for harass window labeling & remote worker kill telemetry in import_replays.py."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from overmind.bot.rl_schema import MacroSnapshot, Posture
from overmind.train.dataset import load_macro_dataset
from overmind.train.import_replays import _detect_harass_window, convert_replay


def _make_snap(**overrides: object) -> MacroSnapshot:
    defaults: dict[str, object] = dict(
        game_time=240.0,
        enemy_race="terran",
        workers=42,
        bases=3,
        minerals=250,
        vespene=100,
        supply_used=64,
        supply_cap=78,
        larva=5,
        queens=4,
        ideal_workers=54,
        has_pool=True,
        has_lair=True,
        own_army_value=1100.0,
        own_ling_ratio=0.35,
        own_roach_ravager_ratio=0.35,
        own_hydra_ratio=0.0,
        own_air_ratio=0.0,
        enemy_bases_est=2,
        enemy_army_value=1000.0,
        enemy_threat_at_home=0.0,
    )
    defaults.update(overrides)
    return MacroSnapshot(**defaults)  # type: ignore[arg-type]


def test_worker_kill_near_enemy_base_triggers_harass_window() -> None:
    snap = _make_snap(own_army_value=900.0)
    assert _detect_harass_window(
        posture=Posture.MACRO_EXPAND,
        snap=snap,
        enemy_worker_kills_remote=1,
    ) is True
    assert _detect_harass_window(
        posture=Posture.ATTACK,
        snap=snap,
        enemy_worker_kills_remote=3,
    ) is True


def test_home_defense_never_triggers_harass_window() -> None:
    snap = _make_snap(enemy_threat_at_home=800.0, own_army_value=600.0)
    assert _detect_harass_window(
        posture=Posture.DEFEND,
        snap=snap,
        enemy_worker_kills_remote=2,
        had_remote_fast_kills=True,
        had_remote_combat_kills=True,
    ) is False


def test_pure_macro_returns_false() -> None:
    snap = _make_snap(own_army_value=800.0)
    assert _detect_harass_window(
        posture=Posture.MACRO_EXPAND,
        snap=snap,
        enemy_worker_kills_remote=0,
        had_remote_fast_kills=False,
        had_remote_core_kills=False,
        had_remote_combat_kills=False,
    ) is False


def test_small_fast_unit_raid_triggers_harass_window() -> None:
    snap = _make_snap(own_army_value=1400.0, own_ling_ratio=0.55)
    assert _detect_harass_window(
        posture=Posture.ATTACK,
        snap=snap,
        enemy_worker_kills_remote=0,
        had_remote_fast_kills=True,
        had_remote_core_kills=False,
        had_remote_combat_kills=True,
    ) is True


def test_side_fast_raid_with_uncommitted_main_army_triggers_harass_window() -> None:
    snap = _make_snap(
        own_army_value=3200.0,
        own_ling_ratio=0.18,
        own_roach_ravager_ratio=0.55,
        own_air_ratio=0.12,
    )
    assert _detect_harass_window(
        posture=Posture.ATTACK,
        snap=snap,
        enemy_worker_kills_remote=0,
        had_remote_fast_kills=True,
        had_remote_core_kills=False,
        had_remote_combat_kills=True,
    ) is True


def test_full_army_push_without_worker_kills_is_not_harass() -> None:
    # Core army committed at high army value
    snap_core = _make_snap(own_army_value=3200.0, own_ling_ratio=0.20, own_roach_ravager_ratio=0.60)
    assert _detect_harass_window(
        posture=Posture.ATTACK,
        snap=snap_core,
        enemy_worker_kills_remote=0,
        had_remote_fast_kills=True,
        had_remote_core_kills=True,
        had_remote_combat_kills=True,
    ) is False

    # Maxed pure Ling/Muta army push without worker kills
    snap_ling_muta = _make_snap(own_army_value=3400.0, own_ling_ratio=0.45, own_air_ratio=0.35)
    assert _detect_harass_window(
        posture=Posture.ATTACK,
        snap=snap_ling_muta,
        enemy_worker_kills_remote=0,
        had_remote_fast_kills=True,
        had_remote_core_kills=False,
        had_remote_combat_kills=True,
    ) is False


def _make_mock_replay(events: list[SimpleNamespace], opp_race: str = "Terran") -> SimpleNamespace:
    return SimpleNamespace(
        raw_data={
            "replay.details": {
                "map_name": "TestMap",
                "players": [
                    {"name": "OvermindTest", "race": "Zerg", "result": 1},
                    {"name": "OpponentTest", "race": opp_race, "result": 2},
                ],
            }
        },
        tracker_events=events,
    )


def _ev(name: str, second: int, **kwargs: object) -> SimpleNamespace:
    return SimpleNamespace(name=name, second=second, **kwargs)


def test_convert_replay_tracks_remote_worker_kills_and_backward_compat(tmp_path: Path) -> None:
    """End-to-end synthetic replay checking worker kill, morph filter, home defense, macro, and dataset load."""
    own_home = (30.0, 30.0)
    enemy_home = (140.0, 140.0)
    events = [
        # t=0: Townhalls & initial units
        _ev("UnitBornEvent", 0, control_pid=1, unit_id=1, unit_type_name="Hatchery", x=own_home[0], y=own_home[1]),
        _ev("UnitBornEvent", 0, control_pid=2, unit_id=2, unit_type_name="Hatchery", x=enemy_home[0], y=enemy_home[1]),
        _ev("UnitBornEvent", 0, control_pid=1, unit_id=10, unit_type_name="SpawningPool", x=own_home[0], y=own_home[1]),
        _ev("UnitBornEvent", 0, control_pid=1, unit_id=11, unit_type_name="Zergling", x=own_home[0], y=own_home[1]),
        # Enemy workers at enemy base + one scouting worker at our home
        _ev("UnitBornEvent", 10, control_pid=2, unit_id=20, unit_type_name="Drone", x=enemy_home[0], y=enemy_home[1]),
        _ev("UnitBornEvent", 10, control_pid=2, unit_id=21, unit_type_name="Drone", x=enemy_home[0], y=enemy_home[1]),
        _ev("UnitBornEvent", 10, control_pid=2, unit_id=22, unit_type_name="Drone", x=own_home[0] + 5.0, y=own_home[1]),
        # Bucket t=20->30 (step at t=20): Pure macro (Drone born, no kills)
        _ev("UnitBornEvent", 25, control_pid=1, unit_id=12, unit_type_name="Drone", x=own_home[0], y=own_home[1]),
        # Bucket t=30->40 (step at t=30): Enemy Drone morphs into building (killing_player_id=None) -> NOT a worker kill
        _ev(
            "UnitDiedEvent",
            35,
            unit_id=20,
            x=enemy_home[0],
            y=enemy_home[1],
            killing_player_id=None,
            killing_unit=None,
        ),
        # Bucket t=40->50 (step at t=40): Enemy scouting Drone killed near OWN home (dist <= 35) -> NOT remote
        _ev(
            "UnitDiedEvent",
            45,
            unit_id=22,
            x=own_home[0] + 5.0,
            y=own_home[1],
            killing_player_id=1,
            killing_unit=SimpleNamespace(name="Zergling"),
        ),
        # Bucket t=50->60 (step at t=50): Enemy Drone killed near ENEMY base (dist > 35) by our Zergling -> HARASS!
        _ev(
            "UnitDiedEvent",
            55,
            unit_id=21,
            x=enemy_home[0],
            y=enemy_home[1],
            killing_player_id=1,
            killing_unit=SimpleNamespace(name="Zergling"),
        ),
        # Bucket t=60->70 (step at t=60): Home defense (SpineCrawler started) -> DEFEND, harass_window=False
        _ev("UnitInitEvent", 65, control_pid=1, unit_id=30, unit_type_name="SpineCrawler", x=own_home[0], y=own_home[1]),
        # Ensure replay duration >= 90s
        _ev("PlayerStatsEvent", 100, pid=1, minerals_current=300, vespene_current=100, food_used=30, food_made=36),
        _ev("PlayerStatsEvent", 100, pid=2, minerals_current=200, vespene_current=50, food_used=24, food_made=36),
    ]

    mock_replay = _make_mock_replay(events, opp_race="Zerg")
    mock_sc2reader = SimpleNamespace(load_replay=lambda path, load_level=3: mock_replay)

    trajs = convert_replay(Path("synthetic_test.SC2Replay"), mock_sc2reader, step_sec=10.0)
    # ZvZ produces 2 trajectories; pick pid=1 (OvermindTest)
    p1_traj = next(tr for tr in trajs if tr["game_id"].endswith("_p1"))
    by_t = {st["t"]: st for st in p1_traj["steps"]}

    # Pure macro at t=20
    assert by_t[20.0]["harass_window"] is False
    assert by_t[20.0]["enemy_worker_kills_remote"] == 0

    # Enemy Drone morph at t=30 (killing_player_id=None) must NOT trigger harass
    assert by_t[30.0]["harass_window"] is False
    assert by_t[30.0]["enemy_worker_kills_remote"] == 0

    # Local worker kill at t=40 (dist <= 35 from own home) must NOT count as remote
    assert by_t[40.0]["harass_window"] is False
    assert by_t[40.0]["enemy_worker_kills_remote"] == 0

    # Remote enemy worker kill at t=50 MUST trigger harass_window and count=1
    assert by_t[50.0]["harass_window"] is True
    assert by_t[50.0]["enemy_worker_kills_remote"] == 1
    # Existing 3-class Posture remains backward-compatible
    assert by_t[50.0]["posture"] in (int(Posture.DEFEND), int(Posture.MACRO_EXPAND), int(Posture.ATTACK))

    # Home defense at t=60 -> DEFEND and harass_window=False
    assert by_t[60.0]["posture"] == int(Posture.DEFEND)
    assert by_t[60.0]["harass_window"] is False

    # Every emitted step (including terminal) carries both fields with exact types
    for st in p1_traj["steps"]:
        assert isinstance(st["harass_window"], bool)
        assert isinstance(st["enemy_worker_kills_remote"], int)

    # 100% backward-compatible with dataset.py loader
    out_file = tmp_path / "synthetic_p1.jsonl"
    out_file.write_text(json.dumps(p1_traj) + "\n")
    ds = load_macro_dataset(tmp_path)
    assert ds.num_games == 1
    assert len(ds.actions) == len(p1_traj["steps"])
    assert set(ds.postures.tolist()).issubset({0, 1, 2})
