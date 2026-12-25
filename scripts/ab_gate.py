"""Pre-upload fixed-map paired A/B + continuous Game Coach regression gate.

Compares the current working tree (Candidate) against the last live commit
recorded in `<bot>/results/uploads.jsonl` (Baseline, run in a clean detached
`git worktree`) over a fixed multi-race `(opponent, map)` roster.

Gate PASS requires:
  1. All unit & snapshot tests in `<bot>/tests/` pass.
  2. Zero missing or launch-errored Candidate `(opponent, map)` slots.
  3. Candidate decisive wins >= Baseline decisive wins.
  4. Zero W -> L regressions on any `(opponent, map)` slot.
  5. Continuous Game Coach non-regression (unless `--no-coach-gate`):
     - `avg_v5_mean` drop <= `--max-v5-drop-pp` (default 3.0 pp)
     - `real_throws` increase <= `--max-extra-throws` (default 0)
     - `avg_sb_pct` increase <= `--max-sb-increase-pp` (default 3.0 pp)

Usage:
    python scripts/ab_gate.py --bot phoenix --dry-run
    python scripts/ab_gate.py --bot phoenix --fast --dry-run
    python scripts/ab_gate.py --bot phoenix --concurrency 1 --timeout 2400
    python scripts/ab_gate.py --bot phoenix --baseline 68d8824 --maps PersephoneAIE_v4,LeyLinesAIE_v3
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
BOTS_DIR = Path(os.environ.get("ARENA_BOTS_DIR", str(Path.home() / "arena_bots")))
MANIFEST = REPO_ROOT / "results" / "opponents.json"
MAP_POOL_FILE = REPO_ROOT / "harness" / "map_pool.txt"

# 10 balanced Div 1-7 playable opponents across all races (3T / 3Z / 3P / 1R).
# Excludes Thssprtssbt (burnysc2 ImportError at launch) and sludgement2-revived (deterministic rc=-11 crash).
DEFAULT_ROSTER = ",".join([
    # Terran (3)
    "VeTerran-revived",
    "Mulebot",
    "Stockfish",
    # Zerg (3)
    "12PoolBot",
    "Clicadinha",
    "Krillin",
    # Protoss (3)
    "norman",
    "mini-puck",
    "GenesisLotus",
    # Random (1)
    "who",
])

# 6-opponent fast smoke roster (1T / 2Z / 2P / 1R).
FAST_ROSTER = "VeTerran-revived,Krillin,Clicadinha,norman,mini-puck,who"
DEFAULT_MAPS = "PersephoneAIE_v4,LeyLinesAIE_v3"
FAST_MAPS = "LeyLinesAIE_v3"


def latest_live_sha(bot: str) -> str:
    path = REPO_ROOT / bot / "results" / "uploads.jsonl"
    if not path.is_file():
        sys.exit(f"No {path} found — pass --baseline <git_sha> explicitly.")
    lines = [ln.strip() for ln in path.read_text().splitlines() if ln.strip()]
    if not lines:
        sys.exit(f"{path} is empty — pass --baseline <git_sha> explicitly.")
    return json.loads(lines[-1])["git_sha"]


def load_manifest_index() -> dict[str, dict[str, Any]]:
    if not MANIFEST.is_file():
        return {}
    return {o["name"]: o for o in json.loads(MANIFEST.read_text())}


def load_map_pool() -> set[str]:
    if not MAP_POOL_FILE.is_file():
        return set()
    return {ln.strip() for ln in MAP_POOL_FILE.read_text().splitlines() if ln.strip()}


def validate_roster(opp_list: list[str], manifest: dict[str, dict[str, Any]]) -> None:
    missing_manifest = [o for o in opp_list if o not in manifest]
    missing_dir = [o for o in opp_list if not (BOTS_DIR / o).is_dir()]
    if missing_manifest:
        sys.exit(f"Roster opponents missing from {MANIFEST}: {', '.join(missing_manifest)}")
    if missing_dir:
        sys.exit(f"Roster opponents missing from {BOTS_DIR}: {', '.join(missing_dir)}")


def validate_maps(map_list: list[str], map_pool: set[str]) -> None:
    if not map_list:
        sys.exit("Map list cannot be empty.")
    if map_pool:
        unknown = [m for m in map_list if m not in map_pool]
        if unknown:
            sys.exit(f"Maps missing from {MAP_POOL_FILE}: {', '.join(unknown)}")


def build_slots(opp_list: list[str], map_list: list[str]) -> list[tuple[str, str]]:
    """Build deterministic `(opponent, map_name)` paired test slots."""
    return [(opp, map_name) for opp in opp_list for map_name in map_list]


def read_slot_results(repo_dir: Path, bot: str, since: str) -> dict[tuple[str, str], dict[str, Any]]:
    hist = repo_dir / bot / "results" / "history.jsonl"
    results: dict[tuple[str, str], dict[str, Any]] = {}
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
            map_name = row.get("map") or row.get("map_name") or ""
            key = (opp, map_name)
            prev = results.get(key)
            # Prefer decisive outcomes over Unknown/error retries.
            if prev is None or row.get("result") in ("Victory", "Defeat", "Tie"):
                results[key] = row
    return results


def _run_one_slot(repo_dir: Path, bot: str, opp: str, map_name: str, timeout: int) -> None:
    cmd = [
        sys.executable,
        str(repo_dir / "harness" / "versus.py"),
        "--bot",
        bot,
        "--opponent",
        opp,
        "--map",
        map_name,
        "--games",
        "1",
        "--timeout",
        str(timeout),
    ]
    subprocess.run(cmd, cwd=repo_dir, check=False)


def _is_valid_result(row: dict[str, Any] | None) -> bool:
    return bool(row) and row.get("result") in ("Victory", "Defeat", "Tie")


def run_sweep(
    repo_dir: Path,
    bot: str,
    slots: list[tuple[str, str]],
    concurrency: int,
    timeout: int,
    max_retries: int = 2,
) -> dict[tuple[str, str], dict[str, Any]]:
    since = datetime.now().isoformat(timespec="seconds")
    if concurrency <= 1:
        for opp, map_name in slots:
            _run_one_slot(repo_dir, bot, opp, map_name, timeout)
    else:
        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            futs = [pool.submit(_run_one_slot, repo_dir, bot, opp, map_name, timeout) for opp, map_name in slots]
            for f in futs:
                f.result()

    results = read_slot_results(repo_dir, bot, since)
    for attempt in range(1, max_retries + 1):
        missing = [s for s in slots if not _is_valid_result(results.get(s))]
        if not missing:
            break
        print(f"  Retry {attempt}/{max_retries} sequentially for {len(missing)} incomplete slot(s): {missing}")
        for opp, map_name in missing:
            _run_one_slot(repo_dir, bot, opp, map_name, timeout)
        results = read_slot_results(repo_dir, bot, since)
    return results


def _summarize_replays_coach(
    rows: dict[tuple[str, str], dict[str, Any]],
    slots: list[tuple[str, str]],
) -> dict[str, Any]:
    """Run continuous Game Coach metrics across all decisive replays (wins AND losses)."""
    analysis_dir = str(REPO_ROOT / "analysis")
    if analysis_dir not in sys.path:
        sys.path.insert(0, analysis_dir)
    try:
        from game_coach import coach_replay
    except Exception:
        return {}

    v5_means: list[float] = []
    v5_peaks: list[float] = []
    sb_pcts: list[float] = []
    banks_tp: list[float] = []
    stale_counts: list[float] = []
    comp_mms: list[float] = []
    pre_pwins: list[float] = []
    per_slot: dict[str, dict[str, Any]] = {}
    real_throws = 0

    for slot in slots:
        row = rows.get(slot) or {}
        res = row.get("result")
        rp = row.get("replay")
        if res not in ("Victory", "Defeat", "Tie") or not rp or not Path(rp).is_file():
            continue
        winner_override = 1 if res == "Victory" else (2 if res == "Defeat" else None)
        try:
            rep = coach_replay(rp, pid=1, winner_override=winner_override)
        except Exception:
            continue
        tl = rep.get("timeline") or []
        slot_v5_mean = (sum(float(x.get("v5", 0.5)) for x in tl) / len(tl)) if tl else None
        if tl and slot_v5_mean is not None:
            v5_means.append(slot_v5_mean)
            sb_pcts.append(float(tl[-1].get("supply_block_frac", 0.0)) * 100.0)
        sm = rep.get("summary") or {}
        slot_peak_v5 = float(sm.get("peak_v5", 0.0))
        v5_peaks.append(slot_peak_v5)
        slot_was_throw = bool(sm.get("was_throw"))
        if slot_was_throw:
            real_throws += 1
        if slot_v5_mean is not None:
            per_slot[f"{slot[0]}|{slot[1]}"] = {
                "result": res,
                "v5_mean": round(slot_v5_mean, 4),
                "peak_v5": round(slot_peak_v5, 4),
                "was_throw": slot_was_throw,
            }
        tp = rep.get("turning_point") or {}
        banks_tp.append(float(tp.get("bank_at_end", 0.0)))
        stale_counts.append(float(sm.get("n_stale_intel_windows", 0.0)))
        comp_mms.append(float(sm.get("n_comp_mismatches", 0.0)))
        for eng in rep.get("engagements") or []:
            pw = eng.get("p_win_fight")
            if pw is not None:
                pre_pwins.append(float(pw) * 100.0)

    if not v5_means:
        return {}
    return {
        "n": len(v5_means),
        "avg_v5_mean": round(sum(v5_means) / len(v5_means), 4),
        "avg_peak_v5": round(sum(v5_peaks) / len(v5_peaks), 4),
        "real_throws": real_throws,
        "avg_sb_pct": round(sum(sb_pcts) / len(sb_pcts), 2),
        "avg_bank_tp": round(sum(banks_tp) / len(banks_tp), 1),
        "avg_stale_intel": round(sum(stale_counts) / len(stale_counts), 2),
        "avg_comp_mismatches": round(sum(comp_mms) / len(comp_mms), 2),
        "avg_pre_fight_pwin": round(sum(pre_pwins) / len(pre_pwins), 1) if pre_pwins else None,
        "per_slot": per_slot,
    }


def evaluate_gate(
    *,
    base_wins: int,
    cand_wins: int,
    regressions: int,
    candidate_missing: int,
    base_coach: dict[str, Any] | None = None,
    cand_coach: dict[str, Any] | None = None,
    coach_gate: bool = True,
    max_v5_drop_pp: float = 3.0,
    max_extra_throws: int = 0,
    max_sb_increase_pp: float = 3.0,
) -> tuple[bool, list[str]]:
    """Evaluate pass/fail gate from discrete W/L, completeness, and Game Coach metrics."""
    failures: list[str] = []
    if candidate_missing > 0:
        failures.append(f"{candidate_missing} incomplete/missing Candidate slot(s)")
    if regressions > 0:
        failures.append(f"{regressions} W->L regression(s)")
    if cand_wins < base_wins:
        failures.append(f"fewer decisive wins than baseline ({cand_wins} < {base_wins})")

    if coach_gate and base_coach and cand_coach:
        v5_delta_pp = (cand_coach["avg_v5_mean"] - base_coach["avg_v5_mean"]) * 100.0
        if v5_delta_pp < -max_v5_drop_pp:
            failures.append(f"avg_v5_mean dropped {v5_delta_pp:+.1f} pp (< -{max_v5_drop_pp:.1f} pp)")
        extra_throws = cand_coach["real_throws"] - base_coach["real_throws"]
        if extra_throws > max_extra_throws:
            base_ps = base_coach.get("per_slot")
            cand_ps = cand_coach.get("per_slot")
            if isinstance(base_ps, dict) and base_ps and isinstance(cand_ps, dict) and cand_ps:
                effective_cand_throws = sum(
                    1
                    for k, c in cand_ps.items()
                    if c.get("was_throw")
                    and not (
                        base_ps.get(k, {}).get("result") == "Defeat"
                        and c.get("result") == "Defeat"
                        and float(c.get("v5_mean", 0.0)) > float(base_ps.get(k, {}).get("v5_mean", 0.0))
                    )
                )
                effective_extra = effective_cand_throws - base_coach["real_throws"]
                if effective_extra > max_extra_throws:
                    failures.append(f"real_throws increased by {effective_extra} (> {max_extra_throws})")
            else:
                failures.append(f"real_throws increased by {extra_throws} (> {max_extra_throws})")
        sb_delta_pp = cand_coach["avg_sb_pct"] - base_coach["avg_sb_pct"]
        if sb_delta_pp > max_sb_increase_pp:
            failures.append(f"avg_sb_pct increased {sb_delta_pp:+.1f} pp (> +{max_sb_increase_pp:.1f} pp)")

    return (len(failures) == 0), failures


def _print_coach_diff(base_c: dict[str, Any], cand_c: dict[str, Any]) -> None:
    if not base_c or not cand_c:
        print("\nGame Coach continuous diff: unavailable (insufficient replays coached).")
        return
    print(f"\nContinuous Game Coach diff (all decisive replays, Base n={base_c['n']} vs Cand n={cand_c['n']}):")
    print(f"  Avg v5 mean:       {base_c['avg_v5_mean']:.1%} -> {cand_c['avg_v5_mean']:.1%} ({(cand_c['avg_v5_mean']-base_c['avg_v5_mean'])*100:+.1f} pp)")
    print(f"  Avg peak v5:       {base_c['avg_peak_v5']:.1%} -> {cand_c['avg_peak_v5']:.1%} ({(cand_c['avg_peak_v5']-base_c['avg_peak_v5'])*100:+.1f} pp)")
    print(f"  Real throws:       {base_c['real_throws']} -> {cand_c['real_throws']} ({cand_c['real_throws']-base_c['real_throws']:+d})")
    print(f"  Avg SB% (end):     {base_c['avg_sb_pct']:.1f}% -> {cand_c['avg_sb_pct']:.1f}% ({cand_c['avg_sb_pct']-base_c['avg_sb_pct']:+.1f} pp)")
    print(f"  Avg bank @ TP:     {base_c['avg_bank_tp']:.0f} -> {cand_c['avg_bank_tp']:.0f} ({cand_c['avg_bank_tp']-base_c['avg_bank_tp']:+.0f})")
    print(f"  Avg stale intel:   {base_c['avg_stale_intel']:.2f} -> {cand_c['avg_stale_intel']:.2f} ({cand_c['avg_stale_intel']-base_c['avg_stale_intel']:+.2f})")
    print(f"  Avg comp mismatch: {base_c['avg_comp_mismatches']:.2f} -> {cand_c['avg_comp_mismatches']:.2f} ({cand_c['avg_comp_mismatches']-base_c['avg_comp_mismatches']:+.2f})")
    if base_c.get("avg_pre_fight_pwin") is not None and cand_c.get("avg_pre_fight_pwin") is not None:
        print(f"  Avg pre-fight P(w):{base_c['avg_pre_fight_pwin']:.1f}% -> {cand_c['avg_pre_fight_pwin']:.1f}% ({cand_c['avg_pre_fight_pwin']-base_c['avg_pre_fight_pwin']:+.1f} pp)")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bot", default="phoenix")
    parser.add_argument("--baseline", default=None, help="git SHA to compare against (default: latest live upload)")
    parser.add_argument("--opponents", default=None, help="comma-separated opponent roster")
    parser.add_argument("--maps", default=None, help="comma-separated fixed map list from harness/map_pool.txt")
    parser.add_argument("--fast", action="store_true", help="use 6-opponent x 1-map smoke suite")
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument("--timeout", type=int, default=2400)
    parser.add_argument("--max-retries", type=int, default=2)
    parser.add_argument("--max-v5-drop-pp", type=float, default=3.0)
    parser.add_argument("--max-extra-throws", type=int, default=0)
    parser.add_argument("--max-sb-increase-pp", type=float, default=3.0)
    parser.add_argument("--no-coach-gate", action="store_true", help="print Game Coach diff without enforcing thresholds")
    parser.add_argument("--out-json", default=None, help="structured JSON output path (default: /tmp/ab_gate_<bot>_latest.json)")
    parser.add_argument("--dry-run", action="store_true", help="print plan, validate roster/maps, and run unit tests only")
    args = parser.parse_args()

    baseline_sha = args.baseline or latest_live_sha(args.bot)
    raw_opponents = args.opponents or (FAST_ROSTER if args.fast else DEFAULT_ROSTER)
    raw_maps = args.maps or (FAST_MAPS if args.fast else DEFAULT_MAPS)
    opp_list = [o.strip() for o in raw_opponents.split(",") if o.strip()]
    map_list = [m.strip() for m in raw_maps.split(",") if m.strip()]

    manifest = load_manifest_index()
    validate_roster(opp_list, manifest)
    validate_maps(map_list, load_map_pool())
    slots = build_slots(opp_list, map_list)

    race_counts = Counter(manifest[o].get("race", "?") for o in opp_list)
    race_summary = " / ".join(f"{race_counts[r]}{r}" for r in ("T", "Z", "P", "R") if race_counts[r])

    print(f"=== Pre-Upload Fixed-Map Paired A/B Gate ({args.bot}) ===")
    print(f"  Baseline (live): {baseline_sha}")
    print(f"  Candidate:       working tree")
    print(f"  Opponents ({len(opp_list)}):   {', '.join(opp_list)}")
    print(f"  Maps ({len(map_list)}):        {', '.join(map_list)}")
    print(f"  Total slots:     {len(slots)} paired games per build")
    print(f"  Race balance:    {race_summary}")
    print(f"  Settings:        concurrency={args.concurrency}, timeout={args.timeout}s, max_retries={args.max_retries}")
    print(
        f"  Coach gate:      {'OFF' if args.no_coach_gate else f'ON (v5_drop<={args.max_v5_drop_pp}pp, extra_throws<={args.max_extra_throws}, sb_inc<={args.max_sb_increase_pp}pp)'}\n"
    )

    tests_dir = REPO_ROOT / args.bot / "tests"
    test_target = tests_dir if tests_dir.is_dir() else (tests_dir / "test_invariants.py")
    if test_target.exists():
        print(f"[1/3] Running unit & decision-snapshot tests ({test_target.relative_to(REPO_ROOT)})...")
        rc = subprocess.run([sys.executable, "-m", "pytest", str(test_target), "-q"], cwd=REPO_ROOT).returncode
        if rc != 0:
            sys.exit("GATE FAIL: unit/snapshot tests failed.")

    if args.dry_run:
        print("\nDry run complete — tests passed, roster and maps verified.")
        return

    print("\n[2/3] Running Candidate fixed-map sweep...")
    cand = run_sweep(REPO_ROOT, args.bot, slots, args.concurrency, args.timeout, args.max_retries)

    print(f"\n[3/3] Running Baseline sweep ({baseline_sha}) in detached worktree...")
    with tempfile.TemporaryDirectory(prefix="sc2_ab_baseline_") as tmpdir:
        wt = Path(tmpdir) / "baseline"
        subprocess.run(["git", "worktree", "add", "--detach", str(wt), baseline_sha], cwd=REPO_ROOT, check=True)
        try:
            base = run_sweep(wt, args.bot, slots, args.concurrency, args.timeout, args.max_retries)
            base_coach = _summarize_replays_coach(base, slots)
        finally:
            subprocess.run(["git", "worktree", "remove", "--force", str(wt)], cwd=REPO_ROOT, check=False)

    print(f"\n{'Opponent':22s} | {'Map':18s} | {'R':2s} | {'Elo':4s} | {'Baseline':9s} | {'Candidate':9s} | Delta")
    print("-" * 92)
    base_w = cand_w = regressions = improvements = cand_missing = 0
    race_base: Counter[str] = Counter()
    race_cand: Counter[str] = Counter()
    race_decisive: Counter[str] = Counter()
    loss_replays: list[str] = []
    slot_rows: list[dict[str, Any]] = []

    for opp, map_name in slots:
        meta = manifest.get(opp, {})
        race = meta.get("race", "?")
        elo = str(meta.get("elo") or "-")
        br = (base.get((opp, map_name)) or {}).get("result", "?")
        cr = (cand.get((opp, map_name)) or {}).get("result", "?")
        if not _is_valid_result(cand.get((opp, map_name))):
            cand_missing += 1
        if br == "Victory":
            base_w += 1
            race_base[race] += 1
        if cr == "Victory":
            cand_w += 1
            race_cand[race] += 1
        if br in ("Victory", "Defeat") or cr in ("Victory", "Defeat"):
            race_decisive[race] += 1
        if cr == "Defeat":
            rp = (cand.get((opp, map_name)) or {}).get("replay")
            if rp:
                loss_replays.append(rp)
        delta = ""
        if br == "Victory" and cr == "Defeat":
            delta = "REGRESSION (W->L)"
            regressions += 1
        elif br == "Defeat" and cr == "Victory":
            delta = "IMPROVED (L->W)"
            improvements += 1
        elif cr not in ("Victory", "Defeat", "Tie"):
            delta = "MISSING/ERROR"
        slot_rows.append({"opponent": opp, "map": map_name, "race": race, "baseline": br, "candidate": cr, "delta": delta})
        print(f"{opp:22s} | {map_name:18s} | {race:2s} | {elo:>4s} | {br:9s} | {cr:9s} | {delta}")

    race_parts = [f"vs {r}: {race_base[r]}->{race_cand[r]}W/{race_decisive[r]}" for r in ("T", "Z", "P", "R") if race_counts[r]]
    print(f"\nBy race: {' | '.join(race_parts)}")
    print(f"Summary: Baseline {base_w}W vs Candidate {cand_w}W | +{improvements} flips, {regressions} regressions, {cand_missing} missing")

    cand_coach = _summarize_replays_coach(cand, slots)
    _print_coach_diff(base_coach, cand_coach)

    passed, failures = evaluate_gate(
        base_wins=base_w,
        cand_wins=cand_w,
        regressions=regressions,
        candidate_missing=cand_missing,
        base_coach=base_coach,
        cand_coach=cand_coach,
        coach_gate=not args.no_coach_gate,
        max_v5_drop_pp=args.max_v5_drop_pp,
        max_extra_throws=args.max_extra_throws,
        max_sb_increase_pp=args.max_sb_increase_pp,
    )

    out_path = Path(args.out_json or f"/tmp/ab_gate_{args.bot}_latest.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({
        "bot": args.bot,
        "baseline_sha": baseline_sha,
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "slots": slot_rows,
        "base_wins": base_w,
        "cand_wins": cand_w,
        "regressions": regressions,
        "improvements": improvements,
        "candidate_missing": cand_missing,
        "base_coach": base_coach,
        "cand_coach": cand_coach,
        "passed": passed,
        "failures": failures,
    }, indent=2))
    print(f"\nWrote gate report JSON -> {out_path}")

    if loss_replays:
        print("\nCandidate loss replays (run analysis/batch_coach.py):")
        for rp in loss_replays:
            print(f"  - {rp}")
    if not passed:
        sys.exit(f"GATE FAIL: DO NOT UPLOAD ({'; '.join(failures)}).")
    print("GATE PASS: Safe to upload to AI Arena.")


if __name__ == "__main__":
    main()
