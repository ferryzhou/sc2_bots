"""Multi-race headless SC2 benchmark and comparison CLI for ``micro/``.

Zero top-level ``sc2`` or ``ares`` imports so ``--list`` and ``--compare`` run
in bare Python without StarCraft II installed.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any, Sequence

SCENARIOS_DIR = Path(__file__).resolve().parent / "scenarios"


def _load_yaml_dict(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    try:
        import yaml  # type: ignore[import-untyped]

        return yaml.safe_load(text) or {}
    except ImportError:
        from sparring.engine.loader import parse_simple_yaml

        return parse_simple_yaml(text) or {}


def list_scenario_specs(scenarios_dir: Path | None = None) -> list[dict[str, Any]]:
    """Return metadata for all YAML scenario files without importing ``sc2``."""
    root = Path(scenarios_dir) if scenarios_dir is not None else SCENARIOS_DIR
    out: list[dict[str, Any]] = []
    for path in sorted(root.glob("*.yml")):
        data = _load_yaml_dict(path)
        skill = str(data.get("skill", path.stem))
        default_race = str(data.get("our_race", "protoss")).lower()
        default_ai = str(data.get("enemy_ai", "smart"))
        for item in data.get("scenarios", []) or []:
            out.append(
                {
                    "skill": skill,
                    "name": str(item["name"]),
                    "our_race": str(item.get("our_race", default_race)).lower(),
                    "our_units": dict(item.get("our_units", {})),
                    "enemy_units": dict(item.get("enemy_units", {})),
                    "tier": str(item.get("tier", "standard")),
                    "enemy_ai": str(item.get("enemy_ai", default_ai)),
                    "upgrades": bool(item.get("upgrades", False)),
                    "rounds": int(item.get("rounds", 3)),
                }
            )
    return out


def format_scenario_list(specs: Sequence[dict[str, Any]]) -> str:
    lines = [
        f"{'skill':10s} | {'race':7s} | {'scenario':34s} | {'tier':8s} | {'enemy_ai':10s} | {'upg':3s} | match",
        "-" * 105,
    ]
    for s in specs:
        ours = ", ".join(f"{v} {k}" for k, v in s["our_units"].items())
        enms = ", ".join(f"{v} {k}" for k, v in s["enemy_units"].items())
        upg = "yes" if s["upgrades"] else "no"
        lines.append(
            f"{s['skill']:10s} | {s['our_race']:7s} | {s['name']:34s} | {s['tier']:8s} | "
            f"{s['enemy_ai']:10s} | {upg:3s} | {ours} vs {enms}"
        )
    return "\n".join(lines)


def format_comparison(before: dict[str, Any], after: dict[str, Any]) -> str:
    """Render a before → after delta table across skills and scenarios."""
    before_skills = before.get("skills", {})
    after_skills = after.get("skills", {})
    lines = [
        f"{'skill/scenario':42s} | {'score(b->a)':15s} | {'d_score':7s} | {'win(b->a)':13s} | {'trade(b->a)':13s} | {'d_dps':6s}",
        "-" * 110,
    ]
    all_skills = sorted(set(before_skills) | set(after_skills))
    tot_b: list[float] = []
    tot_a: list[float] = []
    for sk in all_skills:
        b_sk = before_skills.get(sk, {})
        a_sk = after_skills.get(sk, {})
        bc = b_sk.get("composite_score")
        ac = a_sk.get("composite_score")
        if bc is not None:
            tot_b.append(float(bc))
        if ac is not None:
            tot_a.append(float(ac))
        d_comp = f"{ac - bc:+6.2f}" if (bc is not None and ac is not None) else "   -  "
        sc_pair = f"{bc:5.1f} -> {ac:5.1f}" if (bc is not None and ac is not None) else f"{str(bc):>5s} -> {str(ac):>5s}"
        lines.append(f"[{sk}] COMPOSITE{' ' * max(1, 30 - len(sk))} | {sc_pair:15s} | {d_comp:7s} | {'':13s} | {'':13s} |")
        b_scs = b_sk.get("scenarios", {})
        a_scs = a_sk.get("scenarios", {})
        for nm in sorted(set(b_scs) | set(a_scs)):
            bm = b_scs.get(nm, {})
            am = a_scs.get(nm, {})
            bs, as_ = bm.get("score"), am.get("score")
            ds = f"{as_ - bs:+6.2f}" if (bs is not None and as_ is not None) else "   -  "
            s_str = f"{bs:5.1f} -> {as_:5.1f}" if (bs is not None and as_ is not None) else "   -   "
            bw, aw = bm.get("win_pct"), am.get("win_pct")
            w_str = f"{bw:4.0f}% -> {aw:4.0f}%" if (bw is not None and aw is not None) else "      -      "
            bt, at = bm.get("trade_ratio"), am.get("trade_ratio")
            t_str = f"{bt:4.2f} -> {at:4.2f}" if (bt is not None and at is not None) else "      -      "
            bd, ad = bm.get("dps_uptime_pct"), am.get("dps_uptime_pct")
            d_dps = f"{ad - bd:+5.1f}" if (bd is not None and ad is not None) else "  -  "
            lines.append(f"  {nm:40s} | {s_str:15s} | {ds:7s} | {w_str:13s} | {t_str:13s} | {d_dps:6s}")
    if tot_b and tot_a:
        mb = sum(tot_b) / len(tot_b)
        ma = sum(tot_a) / len(tot_a)
        lines.append("-" * 110)
        lines.append(f"{'OVERALL MEAN COMPOSITE':42s} | {mb:5.1f} -> {ma:5.1f} | {ma - mb:+6.2f}  |")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Multi-race standalone micro/ benchmark CLI.")
    parser.add_argument("--list", action="store_true", help="List available micro scenarios (no SC2 required).")
    parser.add_argument("--compare", nargs=2, metavar=("BEFORE_JSON", "AFTER_JSON"), help="Compare two result JSON files (no SC2 required).")
    parser.add_argument("--all", action="store_true", help="Run all multi-race scenarios in micro/scenarios/.")
    parser.add_argument("--skill", default=None, help="Comma-separated skill names (e.g. marine,zergling).")
    parser.add_argument("--scenario", default=None, help="Comma-separated scenario names.")
    parser.add_argument("--engine", choices=("micro", "a_move"), default="micro", help="Controller under test.")
    parser.add_argument("--rounds", type=int, default=3, help="Rounds per scenario (default: 3).")
    parser.add_argument("--game-step", type=int, default=None, help="Optional SC2 client.game_step override.")
    parser.add_argument("--map", default=None, help="SC2 map name (default: PylonAIE_v4).")
    parser.add_argument("--json-out", default=None, help="Write JSON results to this path.")
    parser.add_argument("--save-replay", default=None, help="Optional replay output path.")
    args = parser.parse_args(argv)

    if args.list:
        print(format_scenario_list(list_scenario_specs()))
        return

    if args.compare:
        b = json.loads(Path(args.compare[0]).read_text(encoding="utf-8"))
        a = json.loads(Path(args.compare[1]).read_text(encoding="utf-8"))
        print(format_comparison(b, a))
        return

    if not args.all and not args.skill and not args.scenario:
        sys.exit("Pass --list, --compare <b.json> <a.json>, --all, --skill <name>, or --scenario <name>.")

    from sc2.data import Race
    from micro_arena.runner import _resolve_registry_options, load_scenarios, pick_map, print_summary, run_skill_group

    scenarios = load_scenarios(
        skill_filter=None if args.all else args.skill,
        scenario_filter=args.scenario,
        scenarios_dir=SCENARIOS_DIR,
    )
    for sc in scenarios:
        sc.rounds = args.rounds

    reg_builder, ctx_cls, pmap = _resolve_registry_options(args.engine)
    map_name = pick_map(args.map)
    results = run_skill_group(
        scenarios,
        map_name,
        Race.Terran,
        save_replay=args.save_replay,
        registry_builder=reg_builder,
        context_cls=ctx_cls,
        posture_map=pmap,
        game_step=args.game_step,
    )
    print_summary(results)

    if args.json_out:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
