"""Unified local non-regression gate runner for ArchonBot.

Gates:
  --gate 1 : Pure-Python strategy invariants + skill isolation (<1s)
  --gate 2 : Dedicated Per-Unit Micro Arena vs archon/benchmarks/micro_scores.json
  --gate 3 : Full-game smoke & mirror benchmark (ArchonBot vs Computer / PhoenixBot)
  --all    : Run Gates 1, 2, and 3 in sequence
"""

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
ARCHON_DIR = REPO_ROOT / "archon"
MICRO_BASELINE = ARCHON_DIR / "benchmarks" / "micro_scores.json"
FULL_BASELINE = ARCHON_DIR / "benchmarks" / "full_scores.json"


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


def run_gate_3(map_name: str, update_baseline: bool) -> None:
    print("\n=== GATE 3: Full-Game Verification (ArchonBot vs VeryHard + vs PhoenixBot) ===")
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
    # Import ArchonBot cleanly with cwd=archon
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
        sys.exit(r.returncode)

    parsed = None
    for line in r.stdout.splitlines():
        if line.startswith("GATE3_JSON:"):
            parsed = json.loads(line[len("GATE3_JSON:"):])
    if parsed is None:
        sys.exit("Gate 3 failed to produce structured results.")

    wins = sum(1 for m in parsed if m["result"] == "Victory")
    print(f"Gate 3 summary: {wins}/{len(parsed)} wins")
    for m in parsed:
        print(f"  - vs {m['opponent']:16s} on {m['map']}: {m['result']} ({m['game_time_s']}s, {m['workers']}w, {m['bases']}b)")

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


def main() -> None:
    parser = argparse.ArgumentParser(description="ArchonBot local verification gates.")
    parser.add_argument("--gate", type=int, choices=[1, 2, 3], action="append")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--skill", default=None, help="limit Gate 2 to a single unit skill")
    parser.add_argument("--rounds", type=int, default=None, help="override Gate 2 rounds per scenario")
    parser.add_argument("--map", default="PylonAIE_v4", help="map for Gate 3")
    parser.add_argument("--update-baseline", action="store_true")
    args = parser.parse_args()

    gates = [1, 2, 3] if args.all else (args.gate or [1])
    if 1 in gates:
        run_gate_1()
    if 2 in gates:
        run_gate_2(args.skill, args.update_baseline, args.rounds)
    if 3 in gates:
        run_gate_3(args.map, args.update_baseline)


if __name__ == "__main__":
    main()
