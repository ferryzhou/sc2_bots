"""Run ArchonBot against config-driven sparring partners (or PhoenixBot mirror).

Runs ArchonBot in-process against any built-in strategy preset/file or legacy
short alias key (``--bot`` mapped via ``LEGACY_BOT_PRESETS``) via ``run_game``
(deterministic, single SC2 instance), or against PhoenixBot (read-only) via
two-process ladder relay to avoid package/CWD collisions.

Examples:
    python sparring/vs_archon.py --bot fourgate --map PylonAIE_v4
    python sparring/vs_archon.py --bot core --games 1 --json-out archon/benchmarks/sparring_scores.json
    python sparring/vs_archon.py --list-presets
    python sparring/vs_archon.py --preset terran_tank_lib_push --set economy.target_workers=24
    python sparring/vs_archon.py --preset all-presets --map PylonAIE_v4
    python sparring/vs_archon.py --config path/to/custom.yml --map PylonAIE_v4
    python sparring/vs_archon.py --vs-phoenix --map PylonAIE_v4 --games 1
"""

import argparse
import asyncio
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
ARCHON_DIR = REPO / "archon"
PHOENIX_DIR = REPO / "phoenix"
SPARRING_DIR = REPO / "sparring"

if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from sparring.engine.loader import LEGACY_BOT_PRESETS

# Curated core sparring gauntlet covering early rushes, air tech, macro, and siege
CORE_BOTS = [
    "fourgate",
    "twelvepool",
    "stalker",
    "banshee",
    "voidray",
    "macroroach",
    "macroterran",
    "tanklib",
]

ALL_SPARRING_KEYS = sorted(LEGACY_BOT_PRESETS)


def _print_presets() -> None:
    from sparring.engine.loader import load_preset_summaries

    rows = load_preset_summaries()
    print(f"{'KEY':<28} {'RACE':<8} {'ARCHETYPE':<15} DESCRIPTION")
    print("-" * 96)
    for row in rows:
        print(f"{row['key']:<28} {row['race']:<8} {row['archetype']:<15} {row['description']}")


def _run_inprocess_match(
    opp_key: str,
    bot_factory,
    opp_race,
    map_name: str,
    game_idx: int,
    save_replay: bool,
) -> dict:
    """Run one ArchonBot vs sparring bot game in-process."""
    if str(ARCHON_DIR) not in sys.path:
        sys.path.insert(0, str(ARCHON_DIR))
    prev_cwd = os.getcwd()
    os.chdir(ARCHON_DIR)
    try:
        from sc2 import maps
        from sc2.data import Race
        from sc2.main import run_game
        from sc2.player import Bot
        from bot.main import ArchonBot

        archon = ArchonBot()
        opp_bot = bot_factory()
        replay = None
        if save_replay:
            rdir = ARCHON_DIR / "replays" / "sparring"
            rdir.mkdir(parents=True, exist_ok=True)
            replay = str(rdir / f"ArchonBot_vs_{opp_key}_{map_name}_{game_idx}.SC2Replay")

        wall_start = time.time()
        r = run_game(
            maps.get(map_name),
            [
                Bot(Race.Protoss, archon, "ArchonBot"),
                Bot(opp_race, opp_bot, opp_key),
            ],
            realtime=False,
            disable_fog=False,
            save_replay_as=replay,
        )
        wall_s = round(time.time() - wall_start, 1)
        res_obj = r[0] if isinstance(r, list) else r
        res_name = str(res_obj).split(".")[-1] if res_obj is not None else "Unknown"
        return {
            "opponent": opp_key,
            "race": opp_race.name,
            "map": map_name,
            "result": res_name,
            "game_time_s": round(getattr(archon, "time", 0.0), 1),
            "wall_seconds": wall_s,
            "replay": replay,
        }
    finally:
        os.chdir(prev_cwd)


async def _run_phoenix_mirror_async(
    map_name: str, game_idx: int, save_replay: bool, timeout: int
) -> dict:
    """Run ArchonBot vs PhoenixBot (read-only) via two-process ladder relay."""
    if str(REPO / "harness") not in sys.path:
        sys.path.insert(0, str(REPO / "harness"))
    from s2clientprotocol import sc2api_pb2 as sc_pb
    from sc2 import maps
    from sc2.data import PlayerType, Race
    from sc2.player import AbstractPlayer
    from sc2.sc2process import SC2Process
    from versus import find_start_port, free_port, start_relay

    wall_start = time.time()
    result_name = "Unknown"
    replay_path = None
    error_msg = None

    async with SC2Process(fullscreen=False) as ctrl_a:
        async with SC2Process(fullscreen=False) as ctrl_b:
            await ctrl_a.ping()
            await ctrl_b.ping()
            players = [
                AbstractPlayer(PlayerType.Participant, Race.Protoss),
                AbstractPlayer(PlayerType.Participant, Race.Protoss),
            ]
            await ctrl_a.create_game(maps.get(map_name), players, realtime=False)

            proxy_a, proxy_b = free_port(), free_port()
            relay_a = await start_relay(ctrl_a._ws, proxy_a)
            relay_b = await start_relay(ctrl_b._ws, proxy_b)

            start_port = find_start_port()
            common = ["--LadderServer", "127.0.0.1", "--StartPort", str(start_port)]
            archon_cmd = [
                sys.executable, "run.py",
                "--GamePort", str(proxy_a),
                "--OpponentId", "PhoenixBot",
                *common,
            ]
            phoenix_cmd = [
                sys.executable, "run.py",
                "--GamePort", str(proxy_b),
                "--OpponentId", "ArchonBot",
                *common,
            ]

            ours = await asyncio.create_subprocess_exec(
                *archon_cmd,
                cwd=ARCHON_DIR,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            theirs = await asyncio.create_subprocess_exec(
                *phoenix_cmd,
                cwd=PHOENIX_DIR,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.STDOUT,
            )

            try:
                out, _ = await asyncio.wait_for(ours.communicate(), timeout=timeout)
                text = out.decode(errors="replace")
                m = re.search(r"\bResult\.(Victory|Defeat|Tie)\b", text)
                result_name = m.group(1) if m else "Unknown"
                if result_name == "Unknown" and ours.returncode != 0:
                    result_name = "Error"
                    error_msg = text[-400:]
            except asyncio.TimeoutError:
                result_name = "Error"
                error_msg = f"wall timeout after {timeout}s"
                ours.kill()
                await ours.wait()
            finally:
                if theirs.returncode is None:
                    theirs.kill()
                await theirs.wait()
                await relay_a.cleanup()
                await relay_b.cleanup()
                if save_replay and result_name in ("Victory", "Defeat", "Tie"):
                    try:
                        resp = await ctrl_a._execute(
                            save_replay=sc_pb.RequestSaveReplay()
                        )
                        data = resp.save_replay.data
                        if data:
                            rdir = ARCHON_DIR / "replays" / "sparring"
                            rdir.mkdir(parents=True, exist_ok=True)
                            rp = rdir / (
                                f"ArchonBot_vs_PhoenixBot_{map_name}_{result_name}_{game_idx}.SC2Replay"
                            )
                            rp.write_bytes(data)
                            replay_path = str(rp)
                    except Exception:  # noqa: BLE001
                        pass

    rec = {
        "opponent": "phoenix",
        "race": "Protoss",
        "map": map_name,
        "result": result_name,
        "game_time_s": None,
        "wall_seconds": round(time.time() - wall_start, 1),
        "replay": replay_path,
    }
    if error_msg:
        rec["error"] = error_msg
    return rec


def _resolve_targets(bot_arg: str) -> list[str]:
    if bot_arg == "core":
        return list(CORE_BOTS)
    if bot_arg == "all":
        return list(ALL_SPARRING_KEYS)
    keys = [k.strip() for k in bot_arg.split(",") if k.strip()]
    if not keys:
        sys.exit("No sparring bots specified.")
    unknown = [k for k in keys if k not in ALL_SPARRING_KEYS]
    if unknown:
        sys.exit(
            f"Unknown sparring bot(s): {', '.join(unknown)}. "
            f"Valid: {', '.join(ALL_SPARRING_KEYS)}, core, all"
        )
    return keys


def _resolve_presets(preset_arg: str) -> list[str]:
    from sparring.engine.loader import list_presets

    presets = list_presets()
    if preset_arg == "all-presets":
        return sorted(presets)
    keys = [k.strip() for k in preset_arg.split(",") if k.strip()]
    if not keys:
        sys.exit("No presets specified.")
    unknown = [k for k in keys if k not in presets]
    if unknown:
        sys.exit(
            f"Unknown preset(s): {', '.join(unknown)}. "
            f"Valid: {', '.join(sorted(presets))}, all-presets"
        )
    return keys


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Run ArchonBot against hand-scripted or config-driven sparring bots or PhoenixBot."
    )
    ap.add_argument(
        "--bot",
        default="fourgate",
        help=(
            "sparring bot key, comma-separated keys, 'core', or 'all' "
            f"(valid keys: {', '.join(ALL_SPARRING_KEYS)})"
        ),
    )
    ap.add_argument(
        "--preset",
        default=None,
        help="config-driven preset key, comma-separated keys, or 'all-presets'",
    )
    ap.add_argument(
        "--config",
        default=None,
        help="path to a custom YAML/JSON/TOML sparring strategy config",
    )
    ap.add_argument(
        "--set",
        dest="overrides",
        action="append",
        default=[],
        help="override config field path=value (repeatable)",
    )
    ap.add_argument(
        "--list-presets",
        action="store_true",
        help="list built-in config-driven sparring presets and exit",
    )
    ap.add_argument(
        "--vs-phoenix",
        action="store_true",
        help="run ArchonBot vs PhoenixBot mirror (read-only) instead of --bot",
    )
    ap.add_argument("--map", default="PylonAIE_v4", help="SC2 map name")
    ap.add_argument("--games", type=int, default=1, help="games per opponent")
    ap.add_argument("--save-replay", action="store_true", help="save replay files")
    ap.add_argument(
        "--timeout",
        type=int,
        default=900,
        help="wall-clock timeout in seconds for --vs-phoenix matches",
    )
    ap.add_argument(
        "--json-out",
        default=None,
        help="optional path to write structured JSON results",
    )
    args = ap.parse_args()

    if args.list_presets:
        _print_presets()
        return

    matches: list[dict] = []
    if args.vs_phoenix:
        for i in range(args.games):
            rec = asyncio.run(
                _run_phoenix_mirror_async(
                    args.map, i, args.save_replay, args.timeout
                )
            )
            matches.append(rec)
            print(
                f"[{i + 1}/{args.games}] ArchonBot vs PhoenixBot on {args.map}: "
                f"{rec['result']} ({rec['wall_seconds']}s wall)",
                flush=True,
            )
    elif args.config or args.preset:
        from sparring.engine.bot import create_bot_instance
        from sparring.engine.loader import load_strategy

        sources = [args.config] if args.config else _resolve_presets(args.preset)
        for src in sources:
            cfg = load_strategy(src, overrides=args.overrides)
            race = cfg.race.to_sc2_race()
            for i in range(args.games):
                rec = _run_inprocess_match(
                    cfg.name,
                    lambda c=cfg: create_bot_instance(c),
                    race,
                    args.map,
                    i,
                    args.save_replay,
                )
                matches.append(rec)
                print(
                    f"[{i + 1}/{args.games}] ArchonBot vs {cfg.name} ({race.name}) "
                    f"on {args.map}: {rec['result']} "
                    f"({rec['game_time_s']}s game, {rec['wall_seconds']}s wall)",
                    flush=True,
                )
    else:
        from sparring.engine.bot import create_bot_instance
        from sparring.engine.loader import load_strategy

        targets = _resolve_targets(args.bot)
        for key in targets:
            cfg = load_strategy(LEGACY_BOT_PRESETS[key], overrides=args.overrides)
            race = cfg.race.to_sc2_race()
            for i in range(args.games):
                rec = _run_inprocess_match(
                    key,
                    lambda c=cfg: create_bot_instance(c),
                    race,
                    args.map,
                    i,
                    args.save_replay,
                )
                matches.append(rec)
                print(
                    f"[{i + 1}/{args.games}] ArchonBot vs {key} ({race.name}) "
                    f"on {args.map}: {rec['result']} "
                    f"({rec['game_time_s']}s game, {rec['wall_seconds']}s wall)",
                    flush=True,
                )

    by_opp: dict[str, dict] = {}
    for m in matches:
        slot = by_opp.setdefault(
            m["opponent"], {"wins": 0, "losses": 0, "ties": 0, "errors": 0, "total": 0}
        )
        slot["total"] += 1
        if m["result"] == "Victory":
            slot["wins"] += 1
        elif m["result"] == "Defeat":
            slot["losses"] += 1
        elif m["result"] == "Tie":
            slot["ties"] += 1
        else:
            slot["errors"] += 1

    wins = sum(s["wins"] for s in by_opp.values())
    losses = sum(s["losses"] for s in by_opp.values())
    ties = sum(s["ties"] for s in by_opp.values())
    errors = sum(s["errors"] for s in by_opp.values())

    summary = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "map": args.map,
        "matches": matches,
        "by_opponent": by_opp,
        "wins": wins,
        "losses": losses,
        "ties": ties,
        "errors": errors,
        "total": len(matches),
    }

    print(f"\n=== ArchonBot Sparring Summary: {wins}W-{losses}L-{ties}T ({errors}E) ===")
    for opp, s in by_opp.items():
        print(f"  - vs {opp:14s}: {s['wins']}W-{s['losses']}L-{s['ties']}T")

    if args.json_out:
        out_path = Path(args.json_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(summary, indent=2) + "\n")
        print(f"Wrote JSON report: {out_path}")


if __name__ == "__main__":
    main()
