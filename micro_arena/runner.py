"""CLI runner for the dedicated Per-Unit Micro Arena.

Benchmarks isolated UnitSkill modules from archon/bot/skills/ in fast,
single-process multi-round SC2 combat scenarios and enforces non-regression
against committed baselines.

Examples:
    # Benchmark a single unit skill (fast, ideal for iterative micro tuning)
    ~/venv312/bin/python micro_arena/runner.py --skill stalker

    # Run a single scenario for ultra-fast iteration (~10s)
    ~/venv312/bin/python micro_arena/runner.py --skill stalker --scenario blink_stalkers_vs_stim_bio_parity

    # Run only hard-tier scenarios with smart sparring opponent
    ~/venv312/bin/python micro_arena/runner.py --all --tier hard

    # Benchmark all unit skills and save baseline
    ~/venv312/bin/python micro_arena/runner.py --all --update-baseline archon/benchmarks/micro_scores.json

    # Gate check: fail if stalker composite or any scenario regresses vs baseline
    ~/venv312/bin/python micro_arena/runner.py --skill stalker --compare archon/benchmarks/micro_scores.json
"""

import argparse
from collections import defaultdict
import json
import sys
import tempfile
from datetime import datetime, timezone
from os import environ, path
from pathlib import Path

import yaml
from sc2 import maps
from sc2.data import Difficulty, Race
from sc2.main import run_game
from sc2.player import Bot, Computer

REPO_ROOT = Path(__file__).resolve().parent.parent
SCENARIOS_DIR = Path(__file__).resolve().parent / "scenarios"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from micro_arena.arena_bot import MicroArenaBot, Scenario
from micro_arena.opponent_bot import ArenaSharedState, MicroOpponentBot, VALID_ENEMY_AI_MODES


def load_scenarios(
    skill_filter: str | None = None,
    scenario_filter: str | None = None,
    tier_filter: str = "all",
    enemy_ai_override: str | None = None,
    enemy_scale: float = 1.0,
    scenarios_dir: Path | None = None,
) -> list[Scenario]:
    root = Path(scenarios_dir) if scenarios_dir is not None else SCENARIOS_DIR
    files = sorted(root.glob("*.yml"))
    if skill_filter:
        wanted_skills = {s.strip() for s in skill_filter.split(",") if s.strip()}
        files = [f for f in files if f.stem in wanted_skills]
        if not files:
            avail = ", ".join(p.stem for p in sorted(root.glob("*.yml")))
            sys.exit(f"No scenario file for skill '{skill_filter}'. Available: {avail}")

    wanted_scenarios = (
        {s.strip() for s in scenario_filter.split(",") if s.strip()}
        if scenario_filter
        else None
    )

    scenarios: list[Scenario] = []
    for f in files:
        data = yaml.safe_load(f.read_text()) or {}
        skill = data.get("skill", f.stem)
        default_ai = str(data.get("enemy_ai", "smart"))
        default_formation = str(data.get("formation", "layered"))
        default_our_race = str(data.get("our_race", "protoss")).lower()
        for item in data.get("scenarios", []):
            name = str(item["name"])
            if wanted_scenarios is not None and name not in wanted_scenarios:
                continue
            tier = str(item.get("tier", "standard"))
            if tier_filter != "all" and tier != tier_filter:
                continue
            enemy_ai = enemy_ai_override or str(item.get("enemy_ai", default_ai))
            if enemy_ai not in VALID_ENEMY_AI_MODES:
                sys.exit(f"Invalid enemy_ai '{enemy_ai}' in {f.name}:{name}. Valid: {VALID_ENEMY_AI_MODES}")
            enemy_upg = item.get("enemy_upgrades", None)
            raw_enemy_units = item["enemy_units"]
            if enemy_scale != 1.0:
                enemy_units = {
                    k: max(1, int(round(v * enemy_scale)))
                    for k, v in raw_enemy_units.items()
                }
            else:
                enemy_units = raw_enemy_units
            scenarios.append(
                Scenario(
                    name=name,
                    skill=skill,
                    our_units=item["our_units"],
                    enemy_units=enemy_units,
                    spawn_distance=float(item.get("spawn_distance", 14.0)),
                    rounds=int(item.get("rounds", 3)),
                    max_seconds=float(item.get("max_seconds", 40.0)),
                    upgrades=bool(item.get("upgrades", False)),
                    objective=str(item.get("objective", "destroy")),
                    enemy_ai=enemy_ai,
                    tier=tier,
                    formation=str(item.get("formation", default_formation)),
                    enemy_upgrades=None if enemy_upg is None else bool(enemy_upg),
                    posture=str(item.get("posture", "attack")),
                    our_race=str(item.get("our_race", default_our_race)).lower(),
                )
            )

    if not scenarios:
        sys.exit(
            f"No scenarios matched filters (skill={skill_filter}, scenario={scenario_filter}, tier={tier_filter})."
        )
    return scenarios


def pick_map(preferred: str | None) -> str:
    sc2_path = Path(environ.get("SC2PATH", path.expanduser("~/StarCraftII"))) / "Maps"
    available = sorted(p.stem for p in sc2_path.glob("*.SC2Map") if p.is_file())
    if not available:
        sys.exit(f"No .SC2Map files found in {sc2_path}")
    if preferred:
        if preferred in available:
            return preferred
        sys.exit(f"Map '{preferred}' not found in {sc2_path}. Available: {', '.join(available)}")
    for m in ("PylonAIE_v4", "PersephoneAIE_v4", "IncorporealAIE_v4"):
        if m in available:
            return m
    return available[0]


_RACE_MAP: dict[str, Race] = {
    "protoss": Race.Protoss,
    "terran": Race.Terran,
    "zerg": Race.Zerg,
}


def run_skill_group(
    scenarios: list[Scenario],
    map_name: str,
    enemy_race: Race,
    save_replay: str | None = None,
    *,
    registry_builder=None,
    context_cls=None,
    posture_map=None,
    game_step: int | None = None,
) -> dict:
    # Split by (engine_mode, our_race, our_upgrades, enemy_upgrades) because race is fixed per game
    # and debug_upgrade() is irreversible.
    batches: dict[tuple[str, str, bool, bool], list[Scenario]] = defaultdict(list)
    for sc in scenarios:
        engine = "computer" if sc.enemy_ai == "computer" else "bot"
        our_race = sc.our_race.lower() if sc.our_race else "protoss"
        key = (engine, our_race, sc.upgrades, sc.effective_enemy_upgrades if engine == "bot" else False)
        batches[key].append(sc)

    merged: dict = {"skills": {}}
    batch_idx = 0
    max_per_game = 12
    chunked_batches: list[tuple[str, str, list[Scenario]]] = []
    for (engine, our_race, _our_upg, _enemy_upg), batch in batches.items():
        for i in range(0, len(batch), max_per_game):
            chunked_batches.append((engine, our_race, batch[i : i + max_per_game]))

    for engine, our_race, batch in chunked_batches:
        if not batch:
            continue
        batch_idx += 1
        replay_arg = None
        if save_replay:
            rp = Path(save_replay)
            replay_arg = str(rp if len(chunked_batches) == 1 else rp.with_stem(f"{rp.stem}_{batch_idx}"))

        p1_race = _RACE_MAP.get(our_race)
        if p1_race is None:
            sys.exit(f"Unsupported our_race '{our_race}'. Valid: {sorted(_RACE_MAP)}")

        with tempfile.TemporaryDirectory(prefix="micro_arena_") as td:
            out_path = Path(td) / "results.json"
            shared = ArenaSharedState()
            arena_bot = MicroArenaBot(
                batch,
                out_json=out_path,
                shared=shared,
                registry_builder=registry_builder,
                context_cls=context_cls,
                posture_map=posture_map,
                game_step=game_step,
            )
            if engine == "bot":
                p2 = Bot(enemy_race, MicroOpponentBot(shared), "MicroSparringBot")
            else:
                p2 = Computer(enemy_race, Difficulty.VeryHard)

            try:
                run_game(
                    maps.get(map_name),
                    [
                        Bot(p1_race, arena_bot, "ArchonMicroArena"),
                        p2,
                    ],
                    realtime=False,
                    save_replay_as=replay_arg,
                )
            except AssertionError:
                if not out_path.is_file():
                    raise
            if not out_path.is_file():
                sys.exit("MicroArenaBot exited without writing results JSON.")
            part = json.loads(out_path.read_text())
            for sk, sk_data in part.get("skills", {}).items():
                dst = merged["skills"].setdefault(sk, {"scenarios": {}, "composite_score": 0.0})
                dst["scenarios"].update(sk_data["scenarios"])

    for sk, sk_data in merged["skills"].items():
        scores = [v["score"] for v in sk_data["scenarios"].values()]
        sk_data["composite_score"] = round(sum(scores) / max(1, len(scores)), 2)

    return merged


def print_summary(results: dict, baseline: dict | None = None) -> None:
    print("\n=== Micro Arena Benchmark Results ===")
    for sk, sk_data in sorted(results["skills"].items()):
        base_sk = (baseline or {}).get("skills", {}).get(sk, {})
        base_comp = base_sk.get("composite_score")
        delta = f" ({sk_data['composite_score'] - base_comp:+.2f} vs baseline)" if base_comp is not None else ""
        print(f"\n[{sk}] composite={sk_data['composite_score']:.2f}{delta}")
        for sc_name, m in sk_data["scenarios"].items():
            b_sc = base_sk.get("scenarios", {}).get(sc_name, {})
            b_str = f" (base {b_sc['score']:.2f}, {m['score'] - b_sc['score']:+.2f})" if "score" in b_sc else ""
            tier_tag = f"[{m.get('tier', 'std')[:3]}/{m.get('enemy_ai', '?')}]"
            hp_str = f" hp={m['hp_surv_pct']:5.1f}%" if "hp_surv_pct" in m else ""
            dps_str = f" dps={m['dps_uptime_pct']:4.1f}%" if "dps_uptime_pct" in m else ""
            el_str = f" t={m['avg_elapsed_s']:4.1f}s" if "avg_elapsed_s" in m else ""
            print(
                f"  - {sc_name:36s} {tier_tag:16s} score={m['score']:6.2f}{b_str} | "
                f"win={m['win_pct']:5.1f}% surv={m['survival_pct']:5.1f}%{hp_str} "
                f"kill={m['killed_pct']:5.1f}% trade={m['trade_ratio']:5.2f}{dps_str}{el_str}"
            )


def check_regression(results: dict, baseline: dict, tolerance: float) -> list[str]:
    failures: list[str] = []
    base_skills = baseline.get("skills", {})
    for sk, sk_data in results["skills"].items():
        if sk not in base_skills:
            continue
        base_scs = base_skills[sk].get("scenarios", {})
        # Compare composite only across scenarios present in the baseline so newly added tiers don't skew the gate
        shared_scores = [
            m["score"] for sc_name, m in sk_data["scenarios"].items() if sc_name in base_scs
        ]
        comp_to_check = (
            round(sum(shared_scores) / len(shared_scores), 2)
            if shared_scores
            else sk_data["composite_score"]
        )
        b_comp = base_skills[sk]["composite_score"]
        if comp_to_check < b_comp - tolerance:
            failures.append(
                f"[{sk}] composite regressed: {comp_to_check:.2f} < {b_comp:.2f} (tol {tolerance})"
            )
        for sc_name, m in sk_data["scenarios"].items():
            b_sc = base_scs.get(sc_name)
            if b_sc and m["score"] < b_sc["score"] - (tolerance * 1.5):
                failures.append(
                    f"[{sk}/{sc_name}] regressed: {m['score']:.2f} < {b_sc['score']:.2f}"
                )
    return failures


def _resolve_registry_options(registry_name: str):
    if registry_name == "archon":
        return None, None, None
    if registry_name == "a_move":
        return (lambda: ({}, {})), None, None
    if registry_name == "micro":
        from micro.registry import build_sc2_skill_registry
        from micro.types import Posture as MicroPosture, SkillContext as MicroSkillContext

        pmap = {
            "attack": MicroPosture.ATTACK,
            "defend": MicroPosture.DEFEND,
            "hold": MicroPosture.HOLD,
            "pressure": MicroPosture.PRESSURE,
        }
        return build_sc2_skill_registry, MicroSkillContext, pmap
    sys.exit(f"Unknown registry '{registry_name}'.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run dedicated Per-Unit Micro Arena benchmarks.")
    parser.add_argument("--skill", default=None, help="unit skill name(s), comma-separated (e.g. stalker,adept)")
    parser.add_argument("--scenario", default=None, help="specific scenario name(s), comma-separated")
    parser.add_argument("--tier", choices=("all", "standard", "hard", "elite", "extreme"), default="all", help="filter by difficulty tier")
    parser.add_argument("--enemy-ai", choices=VALID_ENEMY_AI_MODES, default=None, help="override enemy_ai mode")
    parser.add_argument("--enemy-scale", type=float, default=1.0, help="multiply enemy unit counts by this factor (default: 1.0)")
    parser.add_argument("--registry", choices=("archon", "micro", "a_move"), default="archon", help="skill registry to benchmark (default: archon)")
    parser.add_argument("--scenarios-dir", default=None, help="override directory containing scenario YAML files")
    parser.add_argument("--game-step", type=int, default=None, help="optional SC2 client.game_step override")
    parser.add_argument("--all", action="store_true", help="run all unit skill scenario suites")
    parser.add_argument("--map", default=None, help="SC2 map name (default: PylonAIE_v4)")
    parser.add_argument("--rounds", type=int, default=None, help="override rounds per scenario")
    parser.add_argument("--save-replay", default=None, help="optional path to save arena SC2Replay")
    parser.add_argument("--json-out", default=None, help="optional path to write full benchmark results JSON")
    parser.add_argument("--compare", default=None, help="baseline JSON to enforce non-regression against")
    parser.add_argument("--tolerance", type=float, default=3.0, help="allowed score noise tolerance (default: 3.0)")
    parser.add_argument("--update-baseline", default=None, help="merge/write results into baseline JSON path")
    args = parser.parse_args()

    if not args.skill and not args.all and not args.scenario:
        sys.exit("Pass --skill <name>, --scenario <name>, or --all")

    scenarios = load_scenarios(
        skill_filter=None if args.all else args.skill,
        scenario_filter=args.scenario,
        tier_filter=args.tier,
        enemy_ai_override=args.enemy_ai,
        enemy_scale=args.enemy_scale,
        scenarios_dir=Path(args.scenarios_dir) if args.scenarios_dir else None,
    )
    if args.rounds is not None:
        for s in scenarios:
            s.rounds = args.rounds

    reg_builder, ctx_cls, pmap = _resolve_registry_options(args.registry)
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

    baseline = None
    if args.compare and Path(args.compare).is_file():
        baseline = json.loads(Path(args.compare).read_text())

    print_summary(results, baseline)

    if args.json_out:
        jout = Path(args.json_out)
        jout.parent.mkdir(parents=True, exist_ok=True)
        jout.write_text(json.dumps(results, indent=2) + "\n")

    if baseline is not None:
        failures = check_regression(results, baseline, args.tolerance)
        if failures:
            print("\nREGRESSION GATE FAILED:")
            for f in failures:
                print(f"  - {f}")
            sys.exit(1)
        print("\nNON-REGRESSION GATE PASSED.")

    if args.update_baseline:
        out = Path(args.update_baseline)
        existing = json.loads(out.read_text()) if out.is_file() else {"skills": {}}
        existing["updated_at"] = datetime.now(timezone.utc).isoformat()
        existing["map"] = map_name
        # Strip verbose per-round raw arrays from committed baseline for clean diffs
        for sk, sk_data in results["skills"].items():
            clean_scenarios = {
                name: {k: v for k, v in m.items() if k != "raw"}
                for name, m in sk_data["scenarios"].items()
            }
            prev_scenarios = dict(existing.setdefault("skills", {}).get(sk, {}).get("scenarios", {}))
            prev_scenarios.update(clean_scenarios)
            merged_comp = round(
                sum(float(m["score"]) for m in prev_scenarios.values()) / max(1, len(prev_scenarios)),
                2,
            )
            existing["skills"][sk] = {
                "composite_score": merged_comp,
                "scenarios": prev_scenarios,
            }
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(existing, indent=2) + "\n")
        print(f"\nUpdated baseline: {out}")


if __name__ == "__main__":
    main()
