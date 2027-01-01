"""Run a config-driven sparring partner locally (vs built-in AI) or as a ladder client.

All 10 legacy ``--bot`` short keys (``fourgate``, ``twelvepool``, ``massling``, etc.)
map to built-in YAML presets via ``sparring.engine.LEGACY_BOT_PRESETS``.

    python sparring/run.py --list-presets
    python sparring/run.py --preset terran_tank_lib_push --set economy.target_workers=24
    python sparring/run.py --config path/to/custom.yml --map PylonAIE_v4
    python sparring/run.py --bot massling --dump-config

Ladder-client mode (used by harness/versus.py): any ``--LadderServer`` invocation
joins an external game instead. Environment variables honored:
  - ``SPARRING_CONFIG``: path to a YAML/JSON/TOML strategy config file
  - ``SPARRING_PRESET``: built-in preset key under ``sparring/configs/``
  - ``SPARRING_SET``: semicolon-separated ``path=value`` overrides
  - ``SPARRING_BOT``: legacy alias key (default ``fourgate``)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SPARRING_DIR = Path(__file__).resolve().parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(SPARRING_DIR) not in sys.path:
    sys.path.insert(0, str(SPARRING_DIR))

from sparring.engine.loader import (
    LEGACY_BOT_PRESETS,
    load_preset_summaries,
    load_strategy,
    parse_env_overrides,
)

LEGACY_BOT_KEYS = tuple(sorted(LEGACY_BOT_PRESETS))


def _print_presets() -> None:
    rows = load_preset_summaries()
    print(f"{'KEY':<28} {'RACE':<8} {'ARCHETYPE':<15} DESCRIPTION")
    print("-" * 96)
    for row in rows:
        print(f"{row['key']:<28} {row['race']:<8} {row['archetype']:<15} {row['description']}")


def _resolve_config_source(preset: str | None, config: str | None, bot_alias: str) -> str:
    if config:
        return config
    if preset:
        return preset
    return LEGACY_BOT_PRESETS.get(bot_alias.lower(), bot_alias)


def main() -> None:
    if "--LadderServer" in sys.argv:
        from sc2.player import Bot
        from sparring.engine.bot import create_sparring_bot

        env_config = os.environ.get("SPARRING_CONFIG")
        env_preset = os.environ.get("SPARRING_PRESET")
        env_bot = os.environ.get("SPARRING_BOT", "fourgate")
        env_overrides = parse_env_overrides()
        source = _resolve_config_source(env_preset, env_config, env_bot)
        bot_inst, race = create_sparring_bot(source, overrides=env_overrides)

        sys.path.insert(0, str(REPO_ROOT / "phoenix"))
        from ladder import run_ladder_game

        print("Starting ladder game...")
        result, opponent_id = run_ladder_game(Bot(race, bot_inst))
        print(result, " against opponent ", opponent_id)
        return

    parser = argparse.ArgumentParser(
        description="Run a config-driven sparring partner locally."
    )
    parser.add_argument(
        "--bot",
        default="fourgate",
        choices=LEGACY_BOT_KEYS,
        help="Short alias for a built-in YAML preset (ignored when --preset or --config is set)",
    )
    parser.add_argument("--preset", default=None, help="Config-driven preset key (see --list-presets)")
    parser.add_argument("--config", default=None, help="Path to custom YAML/JSON/TOML strategy config")
    parser.add_argument(
        "--set",
        dest="overrides",
        action="append",
        default=[],
        help="Override config field path=value (repeatable)",
    )
    parser.add_argument("--list-presets", action="store_true", help="List built-in strategy presets and exit")
    parser.add_argument(
        "--dump-config",
        action="store_true",
        help="Print resolved JSON config for --preset/--config/--bot and exit",
    )
    parser.add_argument("--map", default="PersephoneAIE", help="SC2 map name")
    parser.add_argument("--opponent-race", default="Protoss", help="Built-in AI race")
    parser.add_argument("--difficulty", default="VeryHard", help="Built-in AI difficulty")
    args = parser.parse_args()

    if args.list_presets:
        _print_presets()
        return

    source = _resolve_config_source(args.preset, args.config, args.bot)
    cfg = load_strategy(source, overrides=args.overrides)
    if args.dump_config:
        print(json.dumps(cfg.model_dump(mode="json"), indent=2))
        return

    from sc2 import maps
    from sc2.data import Difficulty, Race
    from sc2.main import run_game
    from sc2.player import Bot, Computer
    from sparring.engine.bot import create_sparring_bot

    bot_inst, race = create_sparring_bot(cfg)
    label = cfg.name if (args.config or args.preset) else args.bot

    sparring = Bot(race, bot_inst)
    opponent = Computer(Race[args.opponent_race], Difficulty[args.difficulty])

    run_game(
        maps.get(args.map),
        [sparring, opponent],
        realtime=False,
        disable_fog=False,
        save_replay_as=f"sparring_{label}.SC2Replay",
    )


if __name__ == "__main__":
    main()
