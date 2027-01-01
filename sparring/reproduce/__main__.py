"""CLI for headless replay extraction, RQS scoring, and live mimic benchmarking.

Usage:
    python3 -m sparring.reproduce extract REPLAY --player 1 --out trace.json
    python3 -m sparring.reproduce score ref_trace.json cand_trace.json
    python3 -m sparring.reproduce benchmark ref.SC2Replay --player 1 --preset mimic_zealocalypse
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .metrics import ReplayTrace, score_reproduction


def _cmd_extract(args: argparse.Namespace) -> int:
    from .extractor import extract_replay_trace

    trace = extract_replay_trace(
        args.replay,
        player_id=args.player,
        bot_name=args.bot_name,
        step_size=args.step_size,
        max_time_s=args.max_time_s,
    )
    out = trace.save_json(args.out)
    print(
        f"Extracted {len(trace.frames)} frames ({trace.duration_s:.1f}s) for "
        f"{trace.bot_name} ({trace.race} vs {trace.enemy_race} on {trace.map_name}) -> {out}"
    )
    return 0


def _cmd_score(args: argparse.Namespace) -> int:
    ref = ReplayTrace.load_json(args.ref_trace)
    cand = ReplayTrace.load_json(args.cand_trace)
    report = score_reproduction(ref, cand, max_eval_s=args.max_eval_s)
    print(report.format_report())
    if args.json_out:
        out_p = Path(args.json_out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(report.to_dict(), indent=2) + "\n", encoding="utf-8")
        print(f"Wrote report JSON: {out_p}")
    return 0


def _resolve_installed_map_stem(map_name: str) -> str:
    maps_dir = Path(os.environ.get("SC2PATH", str(Path.home() / "StarCraftII"))) / "Maps"
    compact = map_name.replace(" ", "")
    for cand in (compact, map_name):
        if (maps_dir / f"{cand}.SC2Map").is_file():
            return cand
    slug = "".join(ch for ch in map_name.lower() if ch.isalnum())
    for p in sorted(maps_dir.glob("*.SC2Map"), reverse=True):
        pslug = "".join(ch for ch in p.stem.lower() if ch.isalnum())
        if pslug == slug:
            return p.stem
    raise FileNotFoundError(f"Map {map_name!r} not found in {maps_dir}")


def _cmd_benchmark(args: argparse.Namespace) -> int:
    from sc2 import maps
    from sc2.data import Difficulty, Race
    from sc2.main import run_game
    from sc2.player import Bot, Computer
    from sparring.engine import create_bot_instance, load_strategy

    from .extractor import extract_replay_trace

    work_dir = Path(args.work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    ref_path = Path(args.ref_replay)

    ref_trace_path = work_dir / f"ref_{ref_path.stem}_p{args.player}.json"
    if ref_trace_path.is_file() and not args.reextract:
        ref = ReplayTrace.load_json(ref_trace_path)
    else:
        ref = extract_replay_trace(ref_path, player_id=args.player, step_size=args.step_size)
        ref.save_json(ref_trace_path)

    cfg = load_strategy(args.preset, overrides=args.overrides)
    bot = create_bot_instance(cfg)
    map_stem = _resolve_installed_map_stem(ref.map_name)
    opp_race_name = args.opponent_race or (ref.enemy_race.capitalize() if ref.enemy_race in ("protoss", "terran", "zerg") else "Protoss")
    cap_s = args.cap_time_s if args.cap_time_s is not None else min(max(ref.duration_s + 20.0, 240.0), args.max_eval_s + 30.0)

    orig_step = bot.on_step

    async def capped_step(iteration: int) -> None:
        await orig_step(iteration)
        if bot.time >= cap_s:
            await bot.client.leave()

    bot.on_step = capped_step  # type: ignore[method-assign]
    cand_replay = work_dir / f"mimic_{cfg.name}_vs_{opp_race_name}_{map_stem}.SC2Replay"
    run_game(
        maps.get(map_stem),
        [Bot(cfg.race.to_sc2_race(), bot), Computer(Race[opp_race_name], Difficulty[args.difficulty])],
        realtime=False,
        disable_fog=False,
        save_replay_as=str(cand_replay),
    )

    cand = extract_replay_trace(cand_replay, player_id=1, bot_name=cfg.name, step_size=args.step_size)
    cand_trace_path = work_dir / f"cand_{cfg.name}_{ref_path.stem}.json"
    cand.save_json(cand_trace_path)

    report = score_reproduction(ref, cand, max_eval_s=args.max_eval_s)
    print(report.format_report())
    if args.json_out:
        out_p = Path(args.json_out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(report.to_dict(), indent=2) + "\n", encoding="utf-8")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python3 -m sparring.reproduce",
        description="Extract per-frame SC2 replay traces and measure bot reproduction quality (RQS).",
    )
    sub = ap.add_subparsers(dest="command", required=True)

    p_ext = sub.add_parser("extract", help="Extract per-frame trace JSON from a .SC2Replay")
    p_ext.add_argument("replay", help="Path to .SC2Replay file")
    p_ext.add_argument("--player", type=int, default=1, choices=(1, 2))
    p_ext.add_argument("--bot-name", default=None)
    p_ext.add_argument("--step-size", type=int, default=22)
    p_ext.add_argument("--max-time-s", type=float, default=None)
    p_ext.add_argument("--out", required=True, help="Output JSON trace path")

    p_sc = sub.add_parser("score", help="Score candidate trace JSON against reference trace JSON")
    p_sc.add_argument("ref_trace")
    p_sc.add_argument("cand_trace")
    p_sc.add_argument("--max-eval-s", type=float, default=480.0)
    p_sc.add_argument("--json-out", default=None)

    p_bm = sub.add_parser("benchmark", help="Run a live mimic preset on the same map & score vs reference replay")
    p_bm.add_argument("ref_replay")
    p_bm.add_argument("--player", type=int, default=1, choices=(1, 2))
    p_bm.add_argument("--preset", required=True)
    p_bm.add_argument("--set", dest="overrides", action="append", default=[])
    p_bm.add_argument("--difficulty", default="Hard")
    p_bm.add_argument("--opponent-race", default=None)
    p_bm.add_argument("--step-size", type=int, default=22)
    p_bm.add_argument("--max-eval-s", type=float, default=480.0)
    p_bm.add_argument("--cap-time-s", type=float, default=None)
    p_bm.add_argument("--reextract", action="store_true")
    p_bm.add_argument("--work-dir", default="/tmp/reproduce_study")
    p_bm.add_argument("--json-out", default=None)

    args = ap.parse_args(argv)
    if args.command == "extract":
        return _cmd_extract(args)
    if args.command == "score":
        return _cmd_score(args)
    if args.command == "benchmark":
        return _cmd_benchmark(args)
    return 1


if __name__ == "__main__":
    sys.exit(main())
