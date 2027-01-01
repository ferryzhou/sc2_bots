"""Run PhoenixBot against a config-driven sparring partner in-process.

Unlike harness/versus.py (two ladder-client subprocesses, flaky), this runs
both bots in one SC2 instance via run_game -- deterministic and fast, ideal for
reproducing a specific loss and testing a fix.

    python sparring/vs_phoenix.py --bot stalker --map PylonAIE_v4
    python sparring/vs_phoenix.py --bot macroroach --games 3
    python sparring/vs_phoenix.py --list-presets
    python sparring/vs_phoenix.py --preset terran_tank_lib_push --set economy.target_workers=24
    python sparring/vs_phoenix.py --config path/to/custom.yml --map PylonAIE_v4
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PHOENIX = REPO / "phoenix"
SPARRING = REPO / "sparring"

if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))
if str(SPARRING) not in sys.path:
    sys.path.insert(0, str(SPARRING))

from sparring.engine.loader import LEGACY_BOT_PRESETS

LEGACY_KEYS = tuple(sorted(LEGACY_BOT_PRESETS))


def _print_presets() -> None:
    from sparring.engine.loader import load_preset_summaries

    rows = load_preset_summaries()
    print(f"{'KEY':<28} {'RACE':<8} {'ARCHETYPE':<15} DESCRIPTION")
    print("-" * 96)
    for row in rows:
        print(f"{row['key']:<28} {row['race']:<8} {row['archetype']:<15} {row['description']}")


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Run PhoenixBot against a config-driven sparring partner."
    )
    ap.add_argument("--bot", default="stalker", choices=LEGACY_KEYS)
    ap.add_argument("--preset", default=None, help="Config-driven preset key (see --list-presets)")
    ap.add_argument("--config", default=None, help="Path to custom YAML/JSON/TOML strategy config")
    ap.add_argument(
        "--set",
        dest="overrides",
        action="append",
        default=[],
        help="Override config field path=value (repeatable)",
    )
    ap.add_argument("--list-presets", action="store_true", help="List built-in strategy presets and exit")
    ap.add_argument("--map", default="PylonAIE_v4")
    ap.add_argument("--games", type=int, default=1)
    ap.add_argument("--save-replay", action="store_true")
    args = ap.parse_args()

    if args.list_presets:
        _print_presets()
        return

    # Delay SC2/PhoenixBot imports and chdir so --help and --list-presets work cleanly anywhere
    sys.path.insert(0, str(PHOENIX))
    os.chdir(PHOENIX)

    from sc2 import maps
    from sc2.data import Race
    from sc2.main import run_game
    from sc2.player import Bot
    from bot.main import PhoenixBot
    from sparring.engine.bot import create_bot_instance
    from sparring.engine.loader import load_strategy

    source = args.config or args.preset or LEGACY_BOT_PRESETS[args.bot]
    cfg = load_strategy(source, overrides=args.overrides)
    race = cfg.race.to_sc2_race()
    opp_name = cfg.name if (args.config or args.preset) else args.bot
    opp_factory = lambda c=cfg: create_bot_instance(c)

    results = []
    for i in range(args.games):
        replay = (
            str(REPO / f"sparring_phoenix_vs_{opp_name}_{i}.SC2Replay")
            if args.save_replay
            else None
        )
        r = run_game(
            maps.get(args.map),
            [
                Bot(Race.Protoss, PhoenixBot(), "PhoenixBot"),
                Bot(race, opp_factory(), opp_name),
            ],
            realtime=False,
            disable_fog=False,
            save_replay_as=replay,
        )
        res = r[0] if isinstance(r, list) else r
        results.append(str(res))
        print(f"[{i + 1}/{args.games}] PhoenixBot vs {opp_name} on {args.map}: {res}")

    w = sum(1 for r in results if "Victory" in r)
    l = sum(1 for r in results if "Defeat" in r)
    t = sum(1 for r in results if "Tie" in r)
    print(f"=== PhoenixBot {w}W-{l}L-{t}T vs {opp_name} ===")


if __name__ == "__main__":
    main()
