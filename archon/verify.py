"""Unified local non-regression gate runner for ArchonBot.

Gates:
  --gate 1 : Pure-Python strategy invariants + skill isolation (<1s)
  --gate 2 : Dedicated Per-Unit Micro Arena vs archon/benchmarks/micro_scores.json
  --gate 3 : Full-game benchmark suites (--suite {smoke,sparring,arena,all})
  --all    : Run Gates 1, 2, and 3 in sequence
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
ARCHON_DIR = REPO_ROOT / "archon"
MICRO_BASELINE = ARCHON_DIR / "benchmarks" / "micro_scores.json"
FULL_BASELINE = ARCHON_DIR / "benchmarks" / "full_scores.json"
SPARRING_BASELINE = ARCHON_DIR / "benchmarks" / "sparring_scores.json"
ARENA_BASELINE = ARCHON_DIR / "benchmarks" / "arena_scores.json"

CURATED_ARENA_OPPONENTS = [
    # Comp 38 (2026 Season 2)
    "who",
    "Creepy_strategies",
    "sludgement2-revived",
    "mini-puck",
    "PrimordialOrigin",
    "GenesisLotus",
    "CryptBotRevival",
    "monsterbot",
    # Comp 36/37 Terran, Zerg, Random
    "MicroMachine",
    "VeTerran-revived",
    "Stockfish",
    "12PoolBot",
    "Clicadinha",
    "QueenBot",
    "Chance",
]


def run_gate_1() -> None:
    print("\n=== GATE 1: Pure-Python Invariants & Skill Isolation ===")
    r = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", str(ARCHON_DIR / "tests"), "-v"],
        cwd=str(REPO_ROOT),
    )
    if r.returncode != 0:
        sys.exit(r.returncode)


def run_gate_2(skill: str | None, update_baseline: bool, rounds: int | None) -> None:
    print("\n=== GATE 2: Dedicated Per-Unit Micro Arena ===")
    cmd = [sys.executable, str(REPO_ROOT / "micro_arena" / "runner.py")]
    if skill:
        cmd += ["--skill", skill]
    else:
        cmd += ["--all"]
    if rounds is not None:
        cmd += ["--rounds", str(rounds)]
    if update_baseline:
        cmd += ["--update-baseline", str(MICRO_BASELINE)]
    elif MICRO_BASELINE.is_file():
        cmd += ["--compare", str(MICRO_BASELINE)]
    r = subprocess.run(cmd, cwd=str(REPO_ROOT))
    if r.returncode != 0:
        sys.exit(r.returncode)


def _run_smoke_suite(map_name: str, update_baseline: bool) -> bool:
    print("\n=== GATE 3 [smoke]: ArchonBot vs VeryHard (T, Z) + Sparring (fourgate, macroroach) ===")
    script = """
import json, os, sys
from pathlib import Path
from sc2 import maps
from sc2.data import AIBuild, Difficulty, Race
from sc2.main import run_game
from sc2.player import Bot, Computer

repo = Path(sys.argv[1])
map_name = sys.argv[2]

def run_match(opponent_kind):
    os.chdir(repo / "archon")
    sys.path.insert(0, str(repo / "archon"))
    from bot.main import ArchonBot
    archon = ArchonBot()
    if opponent_kind == "terran_veryhard":
        opp = Computer(Race.Terran, Difficulty.VeryHard, ai_build=AIBuild.Macro)
    elif opponent_kind == "zerg_veryhard":
        opp = Computer(Race.Zerg, Difficulty.VeryHard, ai_build=AIBuild.Macro)
    else:
        raise ValueError(opponent_kind)
    res = run_game(maps.get(map_name), [Bot(Race.Protoss, archon, "ArchonBot"), opp], realtime=False)
    return {
        "opponent": opponent_kind,
        "map": map_name,
        "result": str(res).split(".")[-1],
        "game_time_s": round(getattr(archon, "time", 0.0), 1),
        "workers": archon.workers.amount if hasattr(archon, "workers") else 0,
        "bases": archon.townhalls.amount if hasattr(archon, "townhalls") else 0,
    }

out = [run_match("terran_veryhard"), run_match("zerg_veryhard")]
print("GATE3_JSON:" + json.dumps(out))
"""
    r = subprocess.run(
        [sys.executable, "-c", script, str(REPO_ROOT), map_name],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
    )
    print(r.stdout)
    if r.returncode != 0:
        print(r.stderr)
        return False

    parsed = None
    for line in r.stdout.splitlines():
        if line.startswith("GATE3_JSON:"):
            parsed = json.loads(line[len("GATE3_JSON:"):])
    if parsed is None:
        print("Gate 3 [smoke] failed to produce structured Computer results.")
        return False

    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tf:
        tmp_sparring = Path(tf.name)
    try:
        sp_cmd = [
            sys.executable,
            str(REPO_ROOT / "sparring" / "vs_archon.py"),
            "--bot",
            "fourgate,macroroach",
            "--map",
            map_name,
            "--games",
            "1",
            "--json-out",
            str(tmp_sparring),
        ]
        sp_r = subprocess.run(sp_cmd, cwd=str(REPO_ROOT))
        if sp_r.returncode != 0 or not tmp_sparring.is_file():
            print("Gate 3 [smoke] sparring matches failed to execute.")
            return False
        sp_data = json.loads(tmp_sparring.read_text())
        for m in sp_data.get("matches", []):
            parsed.append(
                {
                    "opponent": m["opponent"],
                    "map": m["map"],
                    "result": m["result"],
                    "game_time_s": m.get("game_time_s", 0.0),
                    "workers": m.get("workers", 0),
                    "bases": m.get("bases", 0),
                }
            )
    finally:
        tmp_sparring.unlink(missing_ok=True)

    wins = sum(1 for m in parsed if m["result"] == "Victory")
    print(f"Gate 3 [smoke] summary: {wins}/{len(parsed)} wins")
    for m in parsed:
        print(
            f"  - vs {m['opponent']:16s} on {m['map']}: {m['result']} "
            f"({m['game_time_s']}s)"
        )

    if update_baseline:
        FULL_BASELINE.parent.mkdir(parents=True, exist_ok=True)
        FULL_BASELINE.write_text(
            json.dumps(
                {
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                    "matches": parsed,
                    "wins": wins,
                    "total": len(parsed),
                },
                indent=2,
            )
            + "\n"
        )
        print(f"Updated full-game baseline: {FULL_BASELINE}")

    if wins < len(parsed):
        print(f"FAIL: Gate 3 [smoke] requires all {len(parsed)} matches to win (got {wins}).")
        return False
    return True


def _run_sparring_suite(
    map_name: str, sparring_set: str, update_baseline: bool
) -> bool:
    print(f"\n=== GATE 3 [sparring]: ArchonBot vs sparring ({sparring_set}) ===")
    baseline = None
    if SPARRING_BASELINE.is_file():
        try:
            baseline = json.loads(SPARRING_BASELINE.read_text())
        except ValueError:
            baseline = None

    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tf:
        tmp_out = Path(tf.name)
    try:
        cmd = [
            sys.executable,
            str(REPO_ROOT / "sparring" / "vs_archon.py"),
            "--bot",
            sparring_set,
            "--map",
            map_name,
            "--games",
            "1",
            "--json-out",
            str(tmp_out),
        ]
        r = subprocess.run(cmd, cwd=str(REPO_ROOT))
        if r.returncode != 0 or not tmp_out.is_file():
            print("Gate 3 [sparring] runner failed.")
            return False
        current = json.loads(tmp_out.read_text())
    finally:
        tmp_out.unlink(missing_ok=True)

    if current.get("errors", 0) > 0:
        print(
            f"FAIL: Gate 3 [sparring] recorded {current.get('errors', 0)} error match(es)."
        )
        return False

    regressed = False
    if baseline and not update_baseline:
        base_by = baseline.get("by_opponent", {})
        curr_by = current.get("by_opponent", {})
        for opp, bslot in base_by.items():
            if opp in curr_by and curr_by[opp].get("wins", 0) < bslot.get("wins", 0):
                print(
                    f"REGRESSION vs {opp}: "
                    f"wins {curr_by[opp].get('wins', 0)} < baseline {bslot.get('wins', 0)}"
                )
                regressed = True
        if current.get("wins", 0) < baseline.get("wins", 0) and set(base_by) <= set(curr_by):
            print(
                f"REGRESSION total sparring wins: "
                f"{current.get('wins', 0)} < baseline {baseline.get('wins', 0)}"
            )
            regressed = True

    if update_baseline or not SPARRING_BASELINE.is_file():
        SPARRING_BASELINE.parent.mkdir(parents=True, exist_ok=True)
        SPARRING_BASELINE.write_text(json.dumps(current, indent=2) + "\n")
        print(f"Wrote sparring scores: {SPARRING_BASELINE}")

    if regressed:
        print("FAIL: Gate 3 [sparring] detected regression against baseline.")
        return False
    return True


def _run_arena_suite(
    arena_opponents: str | None,
    concurrency: int,
    timeout: int,
    update_baseline: bool,
) -> bool:
    print("\n=== GATE 3 [arena]: ArchonBot vs Downloaded AI Arena Bots ===")
    bots_dir = Path(os.environ.get("ARENA_BOTS_DIR", str(Path.home() / "arena_bots")))
    manifest_path = REPO_ROOT / "results" / "opponents.json"
    if not manifest_path.is_file():
        print(f"FAIL: Missing opponent manifest {manifest_path}. Run harness/download_bots.py first.")
        return False

    manifest = json.loads(manifest_path.read_text())
    available = {
        o["name"]: o for o in manifest if (bots_dir / o["name"]).is_dir()
    }
    if not available:
        print(f"FAIL: No extracted AI Arena bots found in {bots_dir}. Run harness/download_bots.py first.")
        return False

    if arena_opponents:
        selected = [n.strip() for n in arena_opponents.split(",") if n.strip()]
        missing = [n for n in selected if n not in available]
        if missing:
            print(f"FAIL: Requested arena opponents not extracted in {bots_dir}: {', '.join(missing)}")
            return False
    else:
        selected = [n for n in CURATED_ARENA_OPPONENTS if n in available]
        if not selected:
            selected = sorted(available)

    baseline = None
    if ARENA_BASELINE.is_file():
        try:
            baseline = json.loads(ARENA_BASELINE.read_text())
        except ValueError:
            baseline = None

    since = datetime.now().isoformat(timespec="seconds")
    cmd = [
        sys.executable,
        str(REPO_ROOT / "harness" / "measure_strength.py"),
        "--bot",
        "archon",
        "--opponents",
        ",".join(selected),
        "--games",
        "1",
        "--concurrency",
        str(concurrency),
        "--timeout",
        str(timeout),
        "--since",
        since,
    ]
    r = subprocess.run(cmd, cwd=str(REPO_ROOT))
    if r.returncode != 0:
        print("Gate 3 [arena] measure_strength.py failed.")
        return False

    hist = ARCHON_DIR / "results" / "history.jsonl"
    rows = []
    if hist.is_file():
        for line in hist.read_text().splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if (
                rec.get("mode") == "versus"
                and rec.get("started_at", "") >= since
                and rec.get("opponent_name") in selected
            ):
                rows.append(rec)

    by_opp: dict[str, dict] = {}
    for rec in rows:
        name = rec["opponent_name"]
        slot = by_opp.setdefault(
            name,
            {
                "race": rec.get("opponent_race", "?"),
                "elo": rec.get("opponent_elo"),
                "wins": 0,
                "losses": 0,
                "ties": 0,
                "errors": 0,
                "total": 0,
            },
        )
        slot["total"] += 1
        res = rec.get("result")
        if res == "Victory":
            slot["wins"] += 1
        elif res == "Defeat":
            slot["losses"] += 1
        elif res == "Tie":
            slot["ties"] += 1
        else:
            slot["errors"] += 1

    wins = sum(s["wins"] for s in by_opp.values())
    losses = sum(s["losses"] for s in by_opp.values())
    ties = sum(s["ties"] for s in by_opp.values())
    errors = sum(s["errors"] for s in by_opp.values())
    decisive = wins + losses + ties

    current = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "since": since,
        "opponents": selected,
        "by_opponent": by_opp,
        "wins": wins,
        "losses": losses,
        "ties": ties,
        "errors": errors,
        "decisive": decisive,
        "total": len(rows),
    }

    if selected and (len(rows) == 0 or decisive == 0):
        print(
            f"FAIL: Gate 3 [arena] produced no decisive matches "
            f"(rows={len(rows)}, decisive={decisive}, errors={errors})."
        )
        return False

    regressed = False
    if baseline and not update_baseline:
        base_by = baseline.get("by_opponent", {})
        common = set(base_by) & set(by_opp)
        base_common_wins = sum(base_by[o].get("wins", 0) for o in common)
        curr_common_wins = sum(by_opp[o].get("wins", 0) for o in common)
        if common and curr_common_wins < base_common_wins:
            print(
                f"REGRESSION on common arena opponents: "
                f"wins {curr_common_wins} < baseline {base_common_wins}"
            )
            regressed = True

    if update_baseline or not ARENA_BASELINE.is_file():
        ARENA_BASELINE.parent.mkdir(parents=True, exist_ok=True)
        ARENA_BASELINE.write_text(json.dumps(current, indent=2) + "\n")
        print(f"Wrote arena scores: {ARENA_BASELINE}")

    if regressed:
        print("FAIL: Gate 3 [arena] detected regression against baseline.")
        return False
    return True


def run_gate_3(
    map_name: str,
    suite: str,
    sparring_set: str,
    arena_opponents: str | None,
    concurrency: int,
    timeout: int,
    update_baseline: bool,
) -> None:
    ok = True
    if suite in ("smoke", "all"):
        ok = _run_smoke_suite(map_name, update_baseline) and ok
    if suite in ("sparring", "all"):
        ok = _run_sparring_suite(map_name, sparring_set, update_baseline) and ok
    if suite in ("arena", "all"):
        ok = _run_arena_suite(arena_opponents, concurrency, timeout, update_baseline) and ok
    if not ok:
        sys.exit(1)


def main() -> None:
    parser = argparse.ArgumentParser(description="ArchonBot local verification gates.")
    parser.add_argument("--gate", type=int, choices=[1, 2, 3], action="append")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--skill", default=None, help="limit Gate 2 to a single unit skill")
    parser.add_argument("--rounds", type=int, default=None, help="override Gate 2 rounds per scenario")
    parser.add_argument("--map", default="PylonAIE_v4", help="map for Gate 3")
    parser.add_argument(
        "--suite",
        default="smoke",
        choices=["smoke", "sparring", "arena", "all"],
        help="Gate 3 benchmark suite (default: smoke)",
    )
    parser.add_argument(
        "--sparring-set",
        default="core",
        choices=["core", "all"],
        help="sparring opponent set when --suite is sparring or all (default: core)",
    )
    parser.add_argument(
        "--arena-opponents",
        default=None,
        help="comma-separated opponent override for --suite arena",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=2,
        help="parallel matches for --suite arena (default: 2)",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=600,
        help="per-match wall timeout in seconds for --suite arena (default: 600)",
    )
    parser.add_argument("--update-baseline", action="store_true")
    args = parser.parse_args()

    gates = [1, 2, 3] if args.all else (args.gate or [1])
    if 1 in gates:
        run_gate_1()
    if 2 in gates:
        run_gate_2(args.skill, args.update_baseline, args.rounds)
    if 3 in gates:
        run_gate_3(
            args.map,
            args.suite,
            args.sparring_set,
            args.arena_opponents,
            args.concurrency,
            args.timeout,
            args.update_baseline,
        )


if __name__ == "__main__":
    main()
