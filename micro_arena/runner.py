"""CLI runner for the dedicated Per-Unit Micro Arena.

Benchmarks isolated UnitSkill modules from archon/bot/skills/ in fast,
single-process multi-round SC2 combat scenarios and enforces non-regression
against committed baselines.

Examples:
    # Benchmark a single unit skill (fast, ideal for parallel subagents)
    ~/venv312/bin/python micro_arena/runner.py --skill stalker

    # Benchmark all unit skills and save initial baseline
    ~/venv312/bin/python micro_arena/runner.py --all --update-baseline archon/benchmarks/micro_scores.json

    # Gate check: fail if stalker composite or any scenario regresses vs baseline
    ~/venv312/bin/python micro_arena/runner.py --skill stalker --compare archon/benchmarks/micro_scores.json
"""

import argparse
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


def load_scenarios(skill_filter: str | None) -> list[Scenario]:
    files = sorted(SCENARIOS_DIR.glob("*.yml"))
    if skill_filter:
        files = [f for f in files if f.stem == skill_filter]
        if not files:
            avail = ", ".join(p.stem for p in sorted(SCENARIOS_DIR.glob("*.yml")))
            sys.exit(f"No scenario file for skill '{skill_filter}'. Available: {avail}")

    scenarios: list[Scenario] = []
    for f in files:
        data = yaml.safe_load(f.read_text()) or {}
        skill = data.get("skill", f.stem)
        for item in data.get("scenarios", []):
            scenarios.append(
                Scenario(
                    name=item["name"],
                    skill=skill,
                    our_units=item["our_units"],
                    enemy_units=item["enemy_units"],
                    spawn_distance=float(item.get("spawn_distance", 14.0)),
                    rounds=int(item.get("rounds", 3)),
                    max_seconds=float(item.get("max_seconds", 40.0)),
                    upgrades=bool(item.get("upgrades", False)),
                    objective=str(item.get("objective", "destroy")),
                )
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


def run_skill_group(scenarios: list[Scenario], map_name: str, enemy_race: Race) -> dict:
    # Split by upgrades flag because debug_upgrade() is irreversible within one SC2 match
    no_upg = [s for s in scenarios if not s.upgrades]
    with_upg = [s for s in scenarios if s.upgrades]
    merged: dict = {"skills": {}}

    for batch in (no_upg, with_upg):
        if not batch:
            continue
        with tempfile.TemporaryDirectory(prefix="micro_arena_") as td:
            out_path = Path(td) / "results.json"
            arena_bot = MicroArenaBot(batch, out_json=out_path)
            run_game(
                maps.get(map_name),
                [
                    Bot(Race.Protoss, arena_bot, "ArchonMicroArena"),
                    Computer(enemy_race, Difficulty.VeryHard),
                ],
                realtime=False,
            )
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
            print(
                f"  - {sc_name:36s} score={m['score']:6.2f}{b_str} | "
                f"win={m['win_pct']:5.1f}% surv={m['survival_pct']:5.1f}% "
                f"kill={m['killed_pct']:5.1f}% trade={m['trade_ratio']:.2f}"
            )


def check_regression(results: dict, baseline: dict, tolerance: float) -> list[str]:
    failures: list[str] = []
    base_skills = baseline.get("skills", {})
    for sk, sk_data in results["skills"].items():
        if sk not in base_skills:
            continue
        b_comp = base_skills[sk]["composite_score"]
        if sk_data["composite_score"] < b_comp - tolerance:
            failures.append(
                f"[{sk}] composite regressed: {sk_data['composite_score']:.2f} < {b_comp:.2f} (tol {tolerance})"
            )
        for sc_name, m in sk_data["scenarios"].items():
            b_sc = base_skills[sk].get("scenarios", {}).get(sc_name)
            if b_sc and m["score"] < b_sc["score"] - (tolerance * 1.5):
                failures.append(
                    f"[{sk}/{sc_name}] regressed: {m['score']:.2f} < {b_sc['score']:.2f}"
                )
    return failures


def main() -> None:
    parser = argparse.ArgumentParser(description="Run dedicated Per-Unit Micro Arena benchmarks.")
    parser.add_argument("--skill", default=None, help="single unit skill name (e.g. stalker, void_ray, observer)")
    parser.add_argument("--all", action="store_true", help="run all unit skill scenario suites")
    parser.add_argument("--map", default=None, help="SC2 map name (default: PylonAIE_v4)")
    parser.add_argument("--rounds", type=int, default=None, help="override rounds per scenario")
    parser.add_argument("--compare", default=None, help="baseline JSON to enforce non-regression against")
    parser.add_argument("--tolerance", type=float, default=3.0, help="allowed score noise tolerance (default: 3.0)")
    parser.add_argument("--update-baseline", default=None, help="merge/write results into baseline JSON path")
    args = parser.parse_args()

    if not args.skill and not args.all:
        sys.exit("Pass --skill <name> or --all")

    scenarios = load_scenarios(None if args.all else args.skill)
    if args.rounds is not None:
        for s in scenarios:
            s.rounds = args.rounds

    map_name = pick_map(args.map)
    results = run_skill_group(scenarios, map_name, Race.Terran)

    baseline = None
    if args.compare and Path(args.compare).is_file():
        baseline = json.loads(Path(args.compare).read_text())

    print_summary(results, baseline)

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
            existing.setdefault("skills", {})[sk] = {
                "composite_score": sk_data["composite_score"],
                "scenarios": clean_scenarios,
            }
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(existing, indent=2) + "\n")
        print(f"\nUpdated baseline: {out}")

    if baseline is not None:
        failures = check_regression(results, baseline, args.tolerance)
        if failures:
            print("\nREGRESSION GATE FAILED:")
            for f in failures:
                print(f"  - {f}")
            sys.exit(1)
        print("\nNON-REGRESSION GATE PASSED.")


if __name__ == "__main__":
    main()
