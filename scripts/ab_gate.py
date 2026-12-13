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
    python scripts/ab_gate.py --bot phoenix --fast --concurrency 2 --timeout 1000
    python scripts/ab_gate.py --bot phoenix --baseline 50631cd --opponents VeTerran-revived,Krillin,Thssprtssbt_fan,CompetitiveBotTest,who
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from collections import Counter
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BOTS_DIR = Path(os.environ.get("ARENA_BOTS_DIR", str(Path.home() / "arena_bots")))
MANIFEST = REPO_ROOT / "results" / "opponents.json"

# 12 balanced, fast-finishing multi-race playable opponents (3T / 3Z / 4P / 2R).
# Excludes slow/flaky outliers (e.g. QueenBot ~2100s avg wall, MicroMachine Torches crash).
DEFAULT_ROSTER = ",".join([
    # Terran (3)
    "VeTerran-revived",
    "Stockfish",
    "CompetitiveBotTest",
    # Zerg (3)
    "12PoolBot",
    "Clicadinha",
    "Krillin",
    # Protoss (4)
    "mini-puck",
    "Thssprtssbt_fan",
    "PrimordialOrigin",
    "CryptBotRevival",
    # Random (2)
    "who",
    "Chance",
])

# 5-opponent fast smoke roster (2T / 1Z / 1P / 1R).
FAST_ROSTER = "VeTerran-revived,CompetitiveBotTest,Krillin,Thssprtssbt_fan,who"


def latest_live_sha(bot: str) -> str:
    path = REPO_ROOT / bot / "results" / "uploads.jsonl"
    if not path.is_file():
        sys.exit(f"No {path} found — pass --baseline <git_sha> explicitly.")
    lines = [ln.strip() for ln in path.read_text().splitlines() if ln.strip()]
    if not lines:
        sys.exit(f"{path} is empty — pass --baseline <git_sha> explicitly.")
    return json.loads(lines[-1])["git_sha"]


def load_manifest_index() -> dict[str, dict]:
    if not MANIFEST.is_file():
        return {}
    return {o["name"]: o for o in json.loads(MANIFEST.read_text())}


def validate_roster(opp_list: list[str], manifest: dict[str, dict]) -> None:
    missing_manifest = [o for o in opp_list if o not in manifest]
    missing_dir = [o for o in opp_list if not (BOTS_DIR / o).is_dir()]
    if missing_manifest:
        sys.exit(f"Roster opponents missing from {MANIFEST}: {', '.join(missing_manifest)}")
    if missing_dir:
        sys.exit(f"Roster opponents missing from {BOTS_DIR}: {', '.join(missing_dir)}")


def read_sweep_results(repo_dir: Path, bot: str, since: str) -> dict[str, dict]:
    hist = repo_dir / bot / "results" / "history.jsonl"
    results: dict[str, dict] = {}
    if not hist.is_file():
        return results
    for line in hist.read_text().splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("mode") not in (None, "versus"):
            continue
        ts = row.get("started_at") or row.get("timestamp") or row.get("ts") or ""
        if ts >= since:
            opp = row.get("opponent_name") or row.get("opponent") or "?"
            results[opp] = row
    return results


def _invoke_measure_strength(
    repo_dir: Path, bot: str, opponents: str, concurrency: int, timeout: int, since: str
) -> None:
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


def run_sweep(repo_dir: Path, bot: str, opp_list: list[str], concurrency: int, timeout: int) -> dict[str, dict]:
    since = datetime.now().isoformat(timespec="seconds")
    _invoke_measure_strength(repo_dir, bot, ",".join(opp_list), concurrency, timeout, since)
    results = read_sweep_results(repo_dir, bot, since)

    # Retry once sequentially for any opponent that dropped out (e.g. SC2 port-contention flake).
    missing = [o for o in opp_list if o not in results]
    if missing:
        print(f"  Retrying {len(missing)} missing opponent(s) sequentially: {', '.join(missing)}")
        _invoke_measure_strength(repo_dir, bot, ",".join(missing), 1, timeout, since)
        results = read_sweep_results(repo_dir, bot, since)
    return results


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bot", default="phoenix")
    parser.add_argument("--baseline", default=None, help="git SHA to compare against (default: latest live upload)")
    parser.add_argument("--opponents", default=None, help="comma-separated opponent roster")
    parser.add_argument("--fast", action="store_true", help="use 5-opponent smoke roster instead of 12-opponent default")
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument("--timeout", type=int, default=1000)
    parser.add_argument("--dry-run", action="store_true", help="print plan, validate roster, and run unit tests only")
    args = parser.parse_args()

    baseline_sha = args.baseline or latest_live_sha(args.bot)
    raw_opponents = args.opponents or (FAST_ROSTER if args.fast else DEFAULT_ROSTER)
    opp_list = [o.strip() for o in raw_opponents.split(",") if o.strip()]

    manifest = load_manifest_index()
    validate_roster(opp_list, manifest)

    race_counts = Counter(manifest[o].get("race", "?") for o in opp_list)
    race_summary = " / ".join(f"{race_counts[r]}{r}" for r in ("T", "Z", "P", "R") if race_counts[r])

    print(f"=== Pre-Upload A/B Gate ({args.bot}) ===")
    print(f"  Baseline (live): {baseline_sha}")
    print(f"  Candidate:       working tree")
    print(f"  Opponents ({len(opp_list)}):   {', '.join(opp_list)}")
    print(f"  Race balance:    {race_summary}")
    print(f"  Settings:        concurrency={args.concurrency}, timeout={args.timeout}s\n")

    test_file = REPO_ROOT / args.bot / "tests" / "test_invariants.py"
    if test_file.is_file():
        print("[1/3] Running invariant unit tests...")
        rc = subprocess.run([sys.executable, "-m", "pytest", str(test_file), "-q"], cwd=REPO_ROOT).returncode
        if rc != 0:
            sys.exit("GATE FAIL: invariant unit tests failed.")

    if args.dry_run:
        print("\nDry run complete — unit tests passed and roster verified.")
        return

    print("\n[2/3] Running Candidate sweep...")
    cand = run_sweep(REPO_ROOT, args.bot, opp_list, args.concurrency, args.timeout)

    print(f"\n[3/3] Running Baseline sweep ({baseline_sha}) in detached worktree...")
    with tempfile.TemporaryDirectory(prefix="sc2_ab_baseline_") as tmpdir:
        wt = Path(tmpdir) / "baseline"
        subprocess.run(["git", "worktree", "add", "--detach", str(wt), baseline_sha], cwd=REPO_ROOT, check=True)
        try:
            base = run_sweep(wt, args.bot, opp_list, args.concurrency, args.timeout)
        finally:
            subprocess.run(["git", "worktree", "remove", "--force", str(wt)], cwd=REPO_ROOT, check=False)

    print(f"\n{'Opponent':22s} | {'Race':4s} | {'Elo':4s} | {'Baseline':10s} | {'Candidate':10s} | Delta")
    print("-" * 76)
    base_w = cand_w = regressions = improvements = 0
    race_base: Counter[str] = Counter()
    race_cand: Counter[str] = Counter()
    race_decisive: Counter[str] = Counter()
    loss_replays: list[str] = []

    for opp in opp_list:
        meta = manifest.get(opp, {})
        race = meta.get("race", "?")
        elo = str(meta.get("elo") or "-")
        br = (base.get(opp) or {}).get("result", "?")
        cr = (cand.get(opp) or {}).get("result", "?")
        if br == "Victory":
            base_w += 1
            race_base[race] += 1
        if cr == "Victory":
            cand_w += 1
            race_cand[race] += 1
        if br in ("Victory", "Defeat") or cr in ("Victory", "Defeat"):
            race_decisive[race] += 1
        if cr == "Defeat":
            rp = (cand.get(opp) or {}).get("replay")
            if rp:
                loss_replays.append(rp)
        delta = ""
        if br == "Victory" and cr == "Defeat":
            delta = "REGRESSION (W->L)"
            regressions += 1
        elif br == "Defeat" and cr == "Victory":
            delta = "IMPROVED (L->W)"
            improvements += 1
        print(f"{opp:22s} | {race:4s} | {elo:>4s} | {br:10s} | {cr:10s} | {delta}")

    race_parts = [
        f"vs {r}: {race_base[r]}->{race_cand[r]}W/{race_decisive[r]}"
        for r in ("T", "Z", "P", "R")
        if race_counts[r]
    ]
    print(f"\nBy race: {' | '.join(race_parts)}")
    print(f"Summary: Baseline {base_w}W vs Candidate {cand_w}W | +{improvements} flips, {regressions} regressions")
    _print_macro_health_diff(base, cand, opp_list)
    if loss_replays:
        print("\nCandidate loss replays (run analysis/loss_analysis.py):")
        for rp in loss_replays:
            print(f"  - {rp}")
    if regressions > 0 or cand_w < base_w:
        sys.exit("GATE FAIL: DO NOT UPLOAD (regressions or fewer wins than live baseline).")
    print("GATE PASS: Safe to upload to AI Arena.")


def _summarize_replays_v3(rows: dict[str, dict], opp_list: list[str]) -> dict[str, float | int | dict]:
    """Run result-blind v3 analyzer across all decisive replays (wins AND losses)."""
    analysis_dir = str(REPO_ROOT / "analysis")
    if analysis_dir not in sys.path:
        sys.path.insert(0, analysis_dir)
    try:
        from win_prob_model import analyze_replay_trajectory
    except Exception:
        return {}

    win_probs: list[float] = []
    sqs: list[float] = []
    workers: list[float] = []
    flag_counts: Counter[str] = Counter()
    for opp in opp_list:
        row = rows.get(opp) or {}
        rp = row.get("replay")
        if not rp or not Path(rp).is_file():
            continue
        traj = analyze_replay_trajectory(rp, our_pid=1, step=120)
        if not traj:
            continue
        win_probs.append(traj["pre75_win_prob"])
        snap = traj["pre75_snap"]
        sqs.append(snap["sq"])
        workers.append(snap["workers"])
        for f in traj["pre75_flags"]:
            flag_counts[f] += 1
    if not win_probs:
        return {}
    return {
        "n": len(win_probs),
        "avg_win_prob": sum(win_probs) / len(win_probs),
        "avg_sq": sum(sqs) / len(sqs),
        "avg_workers": sum(workers) / len(workers),
        "flags": dict(flag_counts),
    }


def _print_macro_health_diff(base: dict[str, dict], cand: dict[str, dict], opp_list: list[str]) -> None:
    bs = _summarize_replays_v3(base, opp_list)
    cs = _summarize_replays_v3(cand, opp_list)
    if not bs or not cs:
        return
    print("\nMacro-health check @ pre-75% (all games, including wins):")
    print(f"  Avg win-prob: {bs['avg_win_prob']:.1%} -> {cs['avg_win_prob']:.1%} ({cs['avg_win_prob'] - bs['avg_win_prob']:+.1%})")
    print(f"  Avg SQ:       {bs['avg_sq']:.1f} -> {cs['avg_sq']:.1f} ({cs['avg_sq'] - bs['avg_sq']:+.1f})")
    print(f"  Avg workers:  {bs['avg_workers']:.1f} -> {cs['avg_workers']:.1f} ({cs['avg_workers'] - bs['avg_workers']:+.1f})")
    print(f"  Baseline flags:  {bs['flags'] or 'none'}")
    print(f"  Candidate flags: {cs['flags'] or 'none'}")


if __name__ == "__main__":
    main()
