"""CLI utility for inspecting and validating config-driven sparring strategies.

Usage:
    python3 -m sparring.engine list
    python3 -m sparring.engine validate terran_tank_lib_push --set economy.target_workers=24
    python3 -m sparring.engine dump protoss_proxy_4gate --set economy.proxy_fraction=0.65
    python3 -m sparring.engine schema
"""

from __future__ import annotations

import argparse
import json
import sys

from .loader import load_preset_summaries, load_strategy
from .schema import StrategyConfig


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python3 -m sparring.engine",
        description="List, validate, dump, or export schema for config-driven SC2 sparring bots.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="List all built-in sparring strategy presets")

    p_val = sub.add_parser("validate", help="Validate a preset or YAML/JSON/TOML config file")
    p_val.add_argument("source", help="Preset name or path to config file")
    p_val.add_argument("--set", dest="overrides", action="append", default=[], help="Override path=value")

    p_dump = sub.add_parser("dump", help="Print resolved StrategyConfig JSON")
    p_dump.add_argument("source", help="Preset name or path to config file")
    p_dump.add_argument("--set", dest="overrides", action="append", default=[], help="Override path=value")

    sub.add_parser("schema", help="Print StrategyConfig JSON Schema")

    args = parser.parse_args(argv)

    if args.command == "list":
        rows = load_preset_summaries()
        print(f"{'KEY':<28} {'RACE':<8} {'ARCHETYPE':<15} DESCRIPTION")
        print("-" * 96)
        for row in rows:
            print(f"{row['key']:<28} {row['race']:<8} {row['archetype']:<15} {row['description']}")
        return 0

    if args.command == "validate":
        cfg = load_strategy(args.source, overrides=args.overrides)
        print(
            f"VALID: {cfg.name} ({cfg.race.value}, {cfg.archetype.value}) "
            f"| opening_steps={len(cfg.opening_build)} | phases={len(cfg.phases)} "
            f"| unit_mix={len(cfg.production.unit_mix)}"
        )
        return 0

    if args.command == "dump":
        cfg = load_strategy(args.source, overrides=args.overrides)
        print(json.dumps(cfg.model_dump(mode="json"), indent=2))
        return 0

    if args.command == "schema":
        print(json.dumps(StrategyConfig.model_json_schema(), indent=2))
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
