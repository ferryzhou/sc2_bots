"""Pre-upload A/B regression gate against the currently live AI Arena commit.

Compares the current working tree (Candidate) against the last live commit
recorded in `<bot>/results/uploads.jsonl` (Baseline, run in a clean detached
`git worktree`) over a fixed multi-race opponent roster.

Gate PASS requires:
  1. All invariant unit tests pass.
  2. Candidate decisive wins >= Baseline decisive wins.
  3. Zero W -> L regressions against any opponent in the roster.

Usage:
    python scripts/ab_gate.py --bot phoenix --dry-run
    python scripts/ab_gate.py --bot phoenix --concurrency 2 --timeout 1000
    python scripts/ab_gate.py --bot phoenix --baseline 50631cd --opponents VeTerran-revived,Krillin,Thssprtssbt_fan,CompetitiveBotTest,who
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ROSTER = "VeTerran-revived,CompetitiveBotTest,Krillin,Thssprtssbt_fan,who"


def latest_live_sha(bot: str) -> str:
    path = REPO_ROOT / bot / "results" / "uploads.jsonl"
    if not path.is_file():
        sys.exit(f"No {path} found — pass --baseline <git_sha> explicitly.")
    lines = [ln.strip() for ln in path.read_text().splitlines() if ln.strip()]
    if not lines:
        sys.exit(f"{path} is empty — pass --baseline <git_sha> explicitly.")
    return json.loads(lines[-1])["git_sha"]


def run_sweep(repo_dir: Path, bot: str, opponents: str, concurrency: int, timeout: int) -> dict[str, dict]:
    since = datetime.now().isoformat(timespec="seconds")
    cmd = [
        sys.executable,
        str(repo_dir / "harness" / "measure_strength.py"),
        "--bot",
        bot,
        "--opponents",
        opponents,
        "--games",
        "1",
        "--concurrency",
        str(concurrency),
        "--timeout",
        str(timeout),
        "--since",
        since,
    ]
    subprocess.run(cmd, cwd=repo_dir, check=False)

    hist = repo_dir / bot / "results" / "history.jsonl"
    results: dict[str, dict] = {}
    if hist.is_file():
        for line in hist.read_text().splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            ts = row.get("timestamp") or row.get("ts") or ""
            if ts >= since:
                opp = row.get("opponent_name") or row.get("opponent") or "?"
                results[opp] = row
    return results


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bot", default="phoenix")
    parser.add_argument("--baseline", default=None, help="git SHA to compare against (default: latest live upload)")
    parser.add_argument("--opponents", default=DEFAULT_ROSTER, help="comma-separated opponent roster")
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument("--timeout", type=int, default=1000)
    parser.add_argument("--dry-run", action="store_true", help="print plan and run unit tests only")
    args = parser.parse_args()

    baseline_sha = args.baseline or latest_live_sha(args.bot)
    opp_list = [o.strip() for o in args.opponents.split(",") if o.strip()]

    print(f"=== Pre-Upload A/B Gate ({args.bot}) ===")
    print(f"  Baseline (live): {baseline_sha}")
    print(f"  Candidate:       working tree")
    print(f"  Opponents ({len(opp_list)}):   {', '.join(opp_list)}")
    print(f"  Settings:        concurrency={args.concurrency}, timeout={args.timeout}s\n")

    test_file = REPO_ROOT / args.bot / "tests" / "test_invariants.py"
    if test_file.is_file():
        print("[1/3] Running invariant unit tests...")
        rc = subprocess.run([sys.executable, "-m", "pytest", str(test_file), "-q"], cwd=REPO_ROOT).returncode
        if rc != 0:
            sys.exit("GATE FAIL: invariant unit tests failed.")

    if args.dry_run:
        print("\nDry run complete — unit tests passed and A/B plan verified.")
        return

    print("\n[2/3] Running Candidate sweep...")
    cand = run_sweep(REPO_ROOT, args.bot, args.opponents, args.concurrency, args.timeout)

    print(f"\n[3/3] Running Baseline sweep ({baseline_sha}) in detached worktree...")
    with tempfile.TemporaryDirectory(prefix="sc2_ab_baseline_") as tmpdir:
        wt = Path(tmpdir) / "baseline"
        subprocess.run(["git", "worktree", "add", "--detach", str(wt), baseline_sha], cwd=REPO_ROOT, check=True)
        try:
            base = run_sweep(wt, args.bot, args.opponents, args.concurrency, args.timeout)
        finally:
            subprocess.run(["git", "worktree", "remove", "--force", str(wt)], cwd=REPO_ROOT, check=False)

    print(f"\n{'Opponent':22s} | {'Baseline':10s} | {'Candidate':10s} | Delta")
    print("-" * 62)
    base_w = cand_w = regressions = improvements = 0
    for opp in opp_list:
        br = (base.get(opp) or {}).get("result", "?")
        cr = (cand.get(opp) or {}).get("result", "?")
        if br == "Victory":
            base_w += 1
        if cr == "Victory":
            cand_w += 1
        delta = ""
        if br == "Victory" and cr == "Defeat":
            delta = "REGRESSION (W->L)"
            regressions += 1
        elif br == "Defeat" and cr == "Victory":
            delta = "IMPROVED (L->W)"
            improvements += 1
        print(f"{opp:22s} | {br:10s} | {cr:10s} | {delta}")

    print(f"\nSummary: Baseline {base_w}W vs Candidate {cand_w}W | +{improvements} flips, {regressions} regressions")
    if regressions > 0 or cand_w < base_w:
        sys.exit("GATE FAIL: DO NOT UPLOAD (regressions or fewer wins than live baseline).")
    print("GATE PASS: Safe to upload to AI Arena.")


if __name__ == "__main__":
    main()
