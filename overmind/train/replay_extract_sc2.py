"""Headless SC2 binary replay extractor for zero-mismatch Offline-RL training data.

Replays `.SC2Replay` files through the actual headless StarCraft II binary with
`observed_player_id` and `disable_fog=False`, feeding observations directly into
the exact live `ZergIntel` class used by OvermindBot.

Eliminates the `sc2reader` train/serve mismatch:
  - Exact fog-of-war enemy visibility (only what the Zerg player actually saw)
  - Exact `enemy_threat_at_home`, `enemy_rush_signal`, `larva`, `minerals`, `vespene`, `queens`
  - Exact lookahead action labels (`dr`, `tb`, `tg`, `umix`, `tech`, `posture`, `harass_window`)
  - Exact live-identical `CombatSnapshot` skirmishes with real unit positions, HP, and creep

Usage:
    /home/antigravity/venv312/bin/python -m overmind.train.replay_extract_sc2 \
        --replay-dir overmind/data/replays \
        --out-dir overmind/data/sc2_trajectories \
        --limit 10 --workers 2
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from overmind.bot.intel import ZergIntel
from overmind.bot.rl_schema import (
    CombatSnapshot,
    MacroSnapshot,
    Posture,
    TechTarget,
    compute_step_reward,
    encode_target_bases,
    encode_target_gas,
    factorized_to_joint,
    tech_target_to_unit_mix,
    valid_action_mask,
)
from overmind.bot.trajectory import TrajectoryRecorder

DEFAULT_MAPS_DIR = Path(os.environ.get("SC2PATH", "/home/antigravity/StarCraftII")) / "Maps"

_LING_TYPES = frozenset({"ZERGLING", "BANELING", "BANELINGCOCOON"})
_ROACH_TYPES = frozenset({"ROACH", "RAVAGER", "RAVAGERCOCOON"})
_HYDRA_TYPES = frozenset({"HYDRALISK", "LURKERMP", "LURKERMPBURROWED", "LURKERMPEGG"})
_AIR_TYPES = frozenset({"MUTALISK", "CORRUPTOR", "BROODLORD", "BROODLORDCOCOON", "VIPER"})
_WORKER_TYPES = frozenset({"DRONE", "SCV", "PROBE"})
_NON_ARMY_TYPES = frozenset({"DRONE", "OVERLORD", "OVERSEER", "OVERLORDCOCOON", "LARVA", "EGG", "QUEEN"})
_HARASS_UNIT_TYPES = frozenset({"ZERGLING", "BANELING", "MUTALISK"})


def resolve_map_path(local_map_path: str, maps_dir: Path = DEFAULT_MAPS_DIR) -> Optional[Path]:
    """Locate an installed `.SC2Map` file with exact filename match (SC2 enforces exact map hashes)."""
    if not local_map_path:
        return None
    base = Path(local_map_path).name
    direct = maps_dir / base
    if direct.is_file():
        return direct
    low = base.lower()
    if maps_dir.is_dir():
        for p in maps_dir.glob("*.SC2Map"):
            if p.name.lower() == low:
                return p
    return None


def classify_army_bucket(type_name: str) -> Optional[int]:
    """Map unit type name to unit_mix bucket: 0=ling, 1=roach, 2=hydra, 3=air."""
    up = type_name.upper()
    if up in _LING_TYPES:
        return 0
    if up in _ROACH_TYPES:
        return 1
    if up in _HYDRA_TYPES:
        return 2
    if up in _AIR_TYPES:
        return 3
    return None


@dataclass
class RawFrameSample:
    """Intermediate observation captured at each decision tick during headless replay."""

    t: float
    snap: MacroSnapshot
    bases_total: int
    gas_total: int
    drones_born_cum: int
    army_larva_born_cum: int
    bucket_born_cum: tuple[float, float, float, float]
    army_attacking_far: bool
    harass_active: bool
    remote_worker_kills_cum: int


def infer_labels_from_samples(
    samples: list[RawFrameSample],
    terminal_reward: float,
    interval_sec: float = 10.0,
) -> list[dict[str, Any]]:
    """Convert raw headless-SC2 replay samples into dataset.py-compatible training steps."""
    if len(samples) < 2:
        return []

    steps_out: list[dict[str, Any]] = []
    n = len(samples)
    look_dr = max(1, int(round(10.0 / max(1.0, interval_sec))))
    look_tb = max(1, int(round(30.0 / max(1.0, interval_sec))))
    look_tg = max(1, int(round(20.0 / max(1.0, interval_sec))))

    for i in range(n):
        cur = samples[i]
        nxt = samples[min(i + 1, n - 1)]
        j_dr = samples[min(i + look_dr, n - 1)]
        j_tb = samples[min(i + look_tb, n - 1)]
        j_tg = samples[min(i + look_tg, n - 1)]

        # 1. Exact lookahead drone_ratio over next ~15s
        d_drones = max(0, j_dr.drones_born_cum - cur.drones_born_cum)
        d_army = max(0, j_dr.army_larva_born_cum - cur.army_larva_born_cum)
        if d_drones + d_army > 0:
            dr = float(d_drones) / float(d_drones + d_army)
        else:
            dr = 0.75 if (cur.t < 180.0 and cur.snap.workers < 30) else (0.15 if cur.snap.workers >= 66 else 0.45)

        # 2. Exact lookahead target_bases (+30s) and target_gas (+20s)
        tb = max(1, min(6, j_tb.bases_total))
        tg = max(0, min(6, j_tg.gas_total))

        # 3. Exact lookahead unit_mix over next ~30s (fallback to current army ratios)
        db = [max(0.0, j_tb.bucket_born_cum[k] - cur.bucket_born_cum[k]) for k in range(4)]
        db_sum = sum(db)
        if db_sum > 0.5:
            umix = [round(v / db_sum, 4) for v in db]
        else:
            s = cur.snap
            cur_r = [s.own_ling_ratio, s.own_roach_ravager_ratio, s.own_hydra_ratio, s.own_air_ratio]
            cur_sum = sum(cur_r)
            if cur_sum > 1e-3:
                umix = [round(v / cur_sum, 4) for v in cur_r]
            else:
                umix = [0.35, 0.45, 0.15, 0.05]

        # 4. TechTarget from structures + lookahead unit_mix
        s = cur.snap
        if s.has_spire or umix[3] >= 0.25:
            tech = TechTarget.SPIRE
        elif s.has_hydra_den or s.has_lurker_den or umix[2] >= 0.20:
            tech = TechTarget.ROACH_HYDRA
        elif s.has_roach_warren or umix[1] >= 0.35:
            tech = TechTarget.ROACH_RAVAGER
        elif s.has_bane_nest or (s.has_pool and umix[0] >= 0.55 and cur.t >= 120.0):
            tech = TechTarget.LING_BANE
        else:
            tech = TechTarget.ECONOMY_QUEEN

        # 5. Posture from exact live-identical threat & army position
        if s.enemy_threat_at_home >= 250.0 and (s.own_army_value < s.enemy_threat_at_home * 1.25 or dr <= 0.25):
            posture = Posture.DEFEND
        elif cur.army_attacking_far and s.own_army_value >= 400.0:
            posture = Posture.ATTACK
        else:
            posture = Posture.MACRO_EXPAND

        # 6. Harass window (remote enemy worker kill or fast Ling/Muta squad near enemy mineral line)
        rem_wk = max(0, j_dr.remote_worker_kills_cum - cur.remote_worker_kills_cum)
        harass_win = bool((rem_wk > 0 or cur.harass_active) and posture != Posture.DEFEND)

        done = i == n - 1
        step_r = float(terminal_reward) if done else float(compute_step_reward(cur.snap, nxt.snap))
        joint_a = factorized_to_joint(int(posture), int(tech))
        mask = [bool(m) for m in valid_action_mask(cur.snap).tolist()]

        steps_out.append(
            {
                "t": round(cur.t, 1),
                "s": [round(float(v), 5) for v in cur.snap.to_vector().tolist()],
                "posture": int(posture),
                "tech": int(tech),
                "a": int(joint_a),
                "dr": round(float(dr), 4),
                "tb": round(float(encode_target_bases(tb)), 4),
                "tg": round(float(encode_target_gas(tg)), 4),
                "umix": umix,
                "mask": mask,
                "r": round(step_r, 5),
                "s_next": [round(float(v), 5) for v in nxt.snap.to_vector().tolist()],
                "done": done,
                "harass_window": harass_win,
                "enemy_worker_kills_remote": int(rem_wk),
            }
        )
    return steps_out


async def _extract_one_player(
    server: Any,
    replay_path: Path,
    map_bytes: bytes,
    player_id: int,
    result_str: str,
    interval_sec: float = 10.0,
    step_size: int = 22,
) -> Optional[dict[str, Any]]:
    """Run one Zerg player perspective through an open SC2Process and extract Macro + Combat data."""
    from sc2.bot_ai import BotAI
    from sc2.client import Client
    from sc2.game_state import GameState
    from sc2.ids.unit_typeid import UnitTypeId
    from s2clientprotocol import sc2api_pb2 as sc_pb

    ifopts = sc_pb.InterfaceOptions(
        raw=True,
        score=True,
        show_cloaked=True,
        show_burrowed_shadows=True,
        show_placeholders=True,
        raw_affects_selection=True,
        raw_crop_to_playable_area=False,
    )
    req = sc_pb.RequestStartReplay(
        replay_data=replay_path.read_bytes(),
        map_data=map_bytes,
        observed_player_id=player_id,
        realtime=False,
        disable_fog=False,
        options=ifopts,
    )
    resp = await server._execute(start_replay=req)
    if resp.start_replay.HasField("error") or resp.status != 4:
        return None

    client = Client(server._ws)
    client.game_step = step_size
    game_data = await client.get_game_data()
    game_info = await client.get_game_info()
    ping_resp = await client.ping()

    bot = BotAI()
    bot._initialize_variables()
    bot._prepare_start(
        client,
        player_id,
        game_info,
        game_data,
        realtime=False,
        base_build=ping_resp.ping.base_build,
    )

    state = await client.observation()
    if client._game_result:
        return None
    gs = GameState(state.observation)
    proto_game_info = await client._execute(game_info=sc_pb.RequestGameInfo())
    await bot._prepare_step(gs, proto_game_info)
    bot._prepare_first_step()

    intel = ZergIntel()
    recorder = TrajectoryRecorder(
        output_dir=Path("/tmp"),
        opponent_id=replay_path.stem,
        enemy_race=str(bot.enemy_race.name).lower(),
        map_name=str(bot.game_info.map_name),
        policy_version="sc2_headless_replay",
    )

    seen_own_tags: set[int] = {u.tag for u in bot.units}
    seen_enemy_workers: dict[int, Any] = {}
    drones_born = 0
    army_larva_born = 0
    bucket_born = [0.0, 0.0, 0.0, 0.0]
    remote_worker_kills = 0
    samples: list[RawFrameSample] = []
    last_sample_t = -999.0

    while True:
        intel.update(bot)
        now = float(bot.time)

        # Track unit births since last step (exact Drone vs Army larva production)
        for u in bot.units:
            if u.tag in seen_own_tags:
                continue
            seen_own_tags.add(u.tag)
            tname = getattr(u.type_id, "name", "").upper()
            if tname == "DRONE":
                drones_born += 1
            else:
                b = classify_army_bucket(tname)
                if b is not None:
                    # Zerglings hatch 2 per larva; count 0.5 larva per Ling
                    w = 0.5 if tname == "ZERGLING" else 1.0
                    army_larva_born += int(round(w)) if tname != "ZERGLING" else 0
                    bucket_born[b] += w
        # Reconcile half-larva ling count cleanly
        army_larva_eff = int(round(sum(bucket_born)))

        # Track remote enemy worker disappearances near our harass/army units
        cur_ew_tags: set[int] = set()
        for e in bot.enemy_units:
            ename = getattr(e.type_id, "name", "").upper()
            if ename in _WORKER_TYPES:
                cur_ew_tags.add(e.tag)
                seen_enemy_workers[e.tag] = e.position
        for dead_tag in getattr(gs, "dead_units", ()):
            if dead_tag in seen_enemy_workers:
                pos = seen_enemy_workers.pop(dead_tag)
                if pos.distance_to(bot.start_location) > 35.0:
                    remote_worker_kills += 1

        # Build combat snapshot on active skirmishes for CombatEvaluator training
        army = bot.units.filter(lambda u: getattr(u.type_id, "name", "").upper() not in _NON_ARMY_TYPES)
        if army.exists and bot.enemy_units.exists:
            nearby_e = bot.enemy_units.closer_than(18.0, army.center)
            if nearby_e.exists:
                csnap = intel.build_combat_snapshot(bot, army, nearby_e)
                recorder.update_skirmish(now, csnap, tactic=0)

        # Sample MacroSnapshot every `interval_sec`
        if now - last_sample_t >= interval_sec:
            snap = intel.build_macro_snapshot(bot)
            bases_total = bot.townhalls.amount + int(bot.already_pending(UnitTypeId.HATCHERY))
            gas_total = bot.gas_buildings.amount + int(bot.already_pending(UnitTypeId.EXTRACTOR))

            e_start = bot.enemy_start_locations[0] if bot.enemy_start_locations else bot.game_info.map_center
            attacking_far = False
            harass_active = False
            if army.exists:
                far_units = army.filter(
                    lambda u: u.distance_to(e_start) < u.distance_to(bot.start_location)
                )
                attacking_far = far_units.amount >= max(4, int(army.amount * 0.45))
                fast_far = far_units.filter(
                    lambda u: getattr(u.type_id, "name", "").upper() in _HARASS_UNIT_TYPES
                )
                harass_active = (
                    fast_far.amount >= 3
                    and fast_far.amount <= max(10, int(army.amount * 0.45))
                    and snap.enemy_threat_at_home < 250.0
                )

            samples.append(
                RawFrameSample(
                    t=now,
                    snap=snap,
                    bases_total=bases_total,
                    gas_total=gas_total,
                    drones_born_cum=drones_born,
                    army_larva_born_cum=army_larva_eff,
                    bucket_born_cum=tuple(bucket_born),  # type: ignore[arg-type]
                    army_attacking_far=attacking_far,
                    harass_active=harass_active,
                    remote_worker_kills_cum=remote_worker_kills,
                )
            )
            last_sample_t = now

        # Advance simulation
        await client._execute(step=sc_pb.RequestStep(count=step_size))
        state = await client.observation()
        if client._game_result or not client.in_game:
            break
        gs = GameState(state.observation)
        await bot._prepare_step(gs, None)

    term_r = 1.0 if result_str == "Victory" else (-1.0 if result_str == "Defeat" else 0.0)
    steps = infer_labels_from_samples(samples, terminal_reward=term_r, interval_sec=interval_sec)
    if len(steps) < 5:
        return None

    return {
        "game_id": f"sc2_{replay_path.stem}_p{player_id}",
        "policy_version": "sc2_headless_replay",
        "source": "sc2_headless_replay",
        "opponent_id": replay_path.stem,
        "enemy_race": str(bot.enemy_race.name).lower(),
        "map_name": str(bot.game_info.map_name),
        "result": result_str,
        "terminal_reward": term_r,
        "num_steps": len(steps),
        "num_skirmishes": len(recorder.skirmishes),
        "steps": steps,
        "skirmishes": recorder.skirmishes,
    }


def _worker_extract_batch(
    replay_paths: list[str],
    out_dir: str,
    maps_dir: str,
    interval_sec: float,
    step_size: int,
    skip_existing: bool,
) -> dict[str, int]:
    """Run a batch of replays inside ONE persistent headless SC2Process."""
    from loguru import logger

    logger.disable("sc2")
    from sc2.sc2process import SC2Process
    from s2clientprotocol import sc2api_pb2 as sc_pb

    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    m_dir = Path(maps_dir)
    map_cache: dict[str, bytes] = {}
    stats = {"replays_ok": 0, "trajs_written": 0, "skirmishes": 0, "skipped": 0, "errors": 0}

    async def _run() -> None:
        async with SC2Process(fullscreen=False) as server:
            for rp_str in replay_paths:
                rp = Path(rp_str)
                try:
                    info = await server._execute(replay_info=sc_pb.RequestReplayInfo(replay_path=str(rp.resolve())))
                    ri = info.replay_info
                    if ri.HasField("error") or ri.game_duration_loops < 2240:
                        stats["skipped"] += 1
                        continue
                    zerg_players = [
                        (pl.player_info.player_id, "Victory" if pl.player_result.result == 1 else "Defeat")
                        for pl in ri.player_info
                        if pl.player_info.race_actual == 2
                    ]
                    if not zerg_players:
                        stats["skipped"] += 1
                        continue
                    mpath = resolve_map_path(ri.local_map_path, m_dir)
                    if mpath is None:
                        stats["skipped"] += 1
                        continue
                    mkey = str(mpath)
                    if mkey not in map_cache:
                        map_cache[mkey] = mpath.read_bytes()
                    mbytes = map_cache[mkey]

                    wrote_any = False
                    for pid, res_str in zerg_players:
                        dest = out_path / f"sc2_{rp.stem}_p{pid}.jsonl"
                        if skip_existing and dest.is_file():
                            stats["skipped"] += 1
                            continue
                        traj = await _extract_one_player(
                            server,
                            rp.resolve(),
                            mbytes,
                            player_id=pid,
                            result_str=res_str,
                            interval_sec=interval_sec,
                            step_size=step_size,
                        )
                        if traj is not None:
                            dest.write_text(json.dumps(traj) + "\n")
                            stats["trajs_written"] += 1
                            stats["skirmishes"] += int(traj["num_skirmishes"])
                            wrote_any = True
                    if wrote_any:
                        stats["replays_ok"] += 1
                except Exception:
                    stats["errors"] += 1

    asyncio.run(_run())
    return stats


def main() -> int:
    parser = argparse.ArgumentParser(description="Extract zero-mismatch trajectories via headless SC2 binary.")
    parser.add_argument("--replay-dir", type=Path, default=Path("overmind/data/replays"))
    parser.add_argument("--out-dir", type=Path, default=Path("overmind/data/sc2_trajectories"))
    parser.add_argument("--maps-dir", type=Path, default=DEFAULT_MAPS_DIR)
    parser.add_argument("--interval", type=float, default=10.0, help="Macro decision interval in game-seconds")
    parser.add_argument("--step-size", type=int, default=22, help="SC2 loops per observation (~22 = 1s)")
    parser.add_argument("--workers", type=int, default=2, help="Parallel headless SC2 processes")
    parser.add_argument("--limit", type=int, default=0, help="Max replays to process (0 = all)")
    parser.add_argument("--skip-existing", action="store_true")
    args = parser.parse_args()

    replays = sorted(args.replay_dir.glob("*.SC2Replay"))
    if args.limit > 0:
        replays = replays[: args.limit]
    if not replays:
        print(f"No .SC2Replay files found in {args.replay_dir}")
        return 1

    n_workers = max(1, min(args.workers, len(replays)))
    chunks = [[str(p) for p in replays[i::n_workers]] for i in range(n_workers)]
    t0 = time.time()
    totals = {"replays_ok": 0, "trajs_written": 0, "skirmishes": 0, "skipped": 0, "errors": 0}
    if n_workers == 1:
        totals = _worker_extract_batch(
            chunks[0], str(args.out_dir), str(args.maps_dir), args.interval, args.step_size, args.skip_existing
        )
    else:
        with ProcessPoolExecutor(max_workers=n_workers) as ex:
            futs = [
                ex.submit(
                    _worker_extract_batch,
                    ch,
                    str(args.out_dir),
                    str(args.maps_dir),
                    args.interval,
                    args.step_size,
                    args.skip_existing,
                )
                for ch in chunks
            ]
            for fut in as_completed(futs):
                st = fut.result()
                for k in totals:
                    totals[k] += st[k]

    elapsed = time.time() - t0
    print(
        f"Headless SC2 extraction done in {elapsed:.1f}s ({len(replays)} replays, {n_workers} workers): "
        f"ok={totals['replays_ok']} trajs={totals['trajs_written']} skirmishes={totals['skirmishes']} "
        f"skipped={totals['skipped']} errors={totals['errors']} -> {args.out_dir}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
