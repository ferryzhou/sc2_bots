#!/usr/bin/env python3
"""Full-Field Multi-Opponent 5-Pillar Gauntlet for ArchonBot.

Prevents overfitting to a narrow opponent pool by evaluating ArchonBot across
all races & playstyles (Terran, Protoss, Zerg, Random) and rotating AIE maps,
computing both per-race win rates and aggregate 5-Pillar ground-truth scores.

Usage:
    python archon/eval/gauntlet_5p.py --suite full12 --tag v225_full12
    python archon/eval/gauntlet_5p.py --suite fast6  --tag v225_fast6
"""
import argparse
import glob
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PYTHON = sys.executable
REPLAY_DIR = REPO / "archon/replays/versus"
TELEM_DIR = REPO / "archon/results/telemetry"

# Balanced 10-opponent full-field gauntlet (100% stable local Arena bots across all races & 7 AIE maps)
SUITES: dict[str, list[tuple[str, str, str]]] = {
    "full10": [
        # Terran (3)
        ("MicroMachine", "IncorporealAIE_v4", "T"),
        ("VeTerran-revived", "UltraloveAIE_v2", "T"),
        ("Stockfish", "LeyLinesAIE_v3", "T"),
        # Protoss (3)
        ("mini-puck", "MagannathaAIE_v2", "P"),
        ("PrimordialOrigin", "PersephoneAIE_v4", "P"),
        ("CryptBotRevival", "TorchesAIE_v4", "P"),
        # Zerg (3)
        ("12PoolBot", "IncorporealAIE_v4", "Z"),
        ("QueenBot", "UltraloveAIE_v2", "Z"),
        ("Clicadinha", "LeyLinesAIE_v3", "Z"),
        # Random (1)
        ("who", "PylonAIE_v4", "R"),
    ],
    "fast6": [
        ("MicroMachine", "IncorporealAIE_v4", "T"),
        ("Stockfish", "LeyLinesAIE_v3", "T"),
        ("mini-puck", "MagannathaAIE_v2", "P"),
        ("12PoolBot", "IncorporealAIE_v4", "Z"),
        ("Clicadinha", "UltraloveAIE_v2", "Z"),
        ("who", "PylonAIE_v4", "R"),
    ],
    "full18": [
        # Terran (6 games: 3 bots x 2 maps)
        ("MicroMachine", "IncorporealAIE_v4", "T"),
        ("MicroMachine", "PersephoneAIE_v4", "T"),
        ("VeTerran-revived", "UltraloveAIE_v2", "T"),
        ("VeTerran-revived", "TorchesAIE_v4", "T"),
        ("Stockfish", "LeyLinesAIE_v3", "T"),
        ("Stockfish", "MagannathaAIE_v2", "T"),
        # Protoss (4 games: 2 bots x 2 maps)
        ("mini-puck", "MagannathaAIE_v2", "P"),
        ("mini-puck", "PylonAIE_v4", "P"),
        ("CryptBotRevival", "TorchesAIE_v4", "P"),
        ("CryptBotRevival", "PersephoneAIE_v4", "P"),
        # Zerg (6 games: 3 bots x 2 maps)
        ("12PoolBot", "IncorporealAIE_v4", "Z"),
        ("12PoolBot", "LeyLinesAIE_v3", "Z"),
        ("Clicadinha", "UltraloveAIE_v2", "Z"),
        ("Clicadinha", "MagannathaAIE_v2", "Z"),
        ("monsterbot", "PylonAIE_v4", "Z"),
        ("monsterbot", "TorchesAIE_v4", "Z"),
        # Random (2 games: 1 bot x 2 maps)
        ("who", "PylonAIE_v4", "R"),
        ("who", "IncorporealAIE_v4", "R"),
    ],
}


def _glob_set(directory: Path, pattern: str) -> set[str]:
    return set(glob.glob(str(directory / pattern)))


def _parse_scorecard(text: str) -> dict[str, float]:
    metrics: dict[str, float] = {}
    patterns = {
        "base_mae": r"base_count_mae=([0-9.]+)",
        "army_vis": r"army_vis=([0-9.]+)",
        "est_bases_mae": r"est_bases_mae=([0-9.]+)",
        "est_workers_mae": r"est_workers_mae=([0-9.]+)",
        "est_army_mae": r"est_army_mae=([0-9.]+)",
        "switches_5m": r"\(([0-9.]+)/5m",
        "tech_branches": r"tech_branches=([0-9]+)",
        "sq": r"SQ=([0-9.]+)",
        "comp_l1": r"comp_l1=([0-9.]+)",
        "win_acc": r"win_acc=([0-9.]+)%",
        "brier": r"brier=([0-9.]+)",
        "bad_engage": r"bad_engage=([0-9.]+)",
    }
    for k, pat in patterns.items():
        m = re.search(pat, text)
        if m:
            metrics[k] = float(m.group(1))
    return metrics


def run_one(opponent: str, map_name: str, race: str, timeout_s: int = 1200) -> dict:
    before_rep = _glob_set(REPLAY_DIR, "*.SC2Replay")
    before_tel = _glob_set(TELEM_DIR, "*.jsonl")
    env = os.environ.copy()
    env.setdefault("SC2PATH", "/home/antigravity/StarCraftII")
    env["ARCHON_TELEMETRY_DIR"] = str(TELEM_DIR)
    cmd = [
        PYTHON, "harness/versus.py",
        "--bot", "archon",
        "--opponent", opponent,
        "--map", map_name,
        "--timeout", str(timeout_s),
    ]
    t0 = time.time()
    proc = subprocess.run(cmd, cwd=str(REPO), env=env, capture_output=True, text=True)
    dt = time.time() - t0
    out = (proc.stdout or "") + "\n" + (proc.stderr or "")

    m = re.search(r"Result:\s*(\w+)", out)
    result = m.group(1) if m else ("Victory" if "Victory" in out else ("Defeat" if "Defeat" in out else "Error"))
    new_reps = sorted(_glob_set(REPLAY_DIR, "*.SC2Replay") - before_rep, key=os.path.getmtime)
    new_tels = sorted(_glob_set(TELEM_DIR, "*.jsonl") - before_tel, key=os.path.getmtime)
    replay = new_reps[-1] if new_reps else ""
    telem = new_tels[-1] if new_tels else ""

    scorecard = ""
    replay_line = ""
    if replay and telem:
        ev = subprocess.run(
            [PYTHON, "archon/eval/evaluate_replays.py", "--pair", replay, telem],
            cwd=str(REPO), capture_output=True, text=True,
        )
        ev_out = (ev.stdout or "") + "\n" + (ev.stderr or "")
        for line in ev_out.splitlines():
            if "ArchonBot_vs_" in line:
                replay_line = line.strip()
        if "=== 5-Pillar Joint Ground-Truth Scorecard ===" in ev_out:
            idx = ev_out.index("=== 5-Pillar Joint Ground-Truth Scorecard ===")
            scorecard = ev_out[idx:].strip()

    rec = {
        "opponent": opponent,
        "map": map_name,
        "race": race,
        "result": result,
        "wall_s": round(dt, 1),
        "replay": replay,
        "telemetry": telem,
        "replay_line": replay_line,
        "scorecard": scorecard,
        "metrics": _parse_scorecard(scorecard),
    }
    if result == "Error":
        rec["stderr_tail"] = "\n".join((proc.stderr or "").splitlines()[-15:])
    return rec


def format_aggregate(results: list[dict]) -> str:
    lines = ["=== AGGREGATE FULL-FIELD GAUNTLET SUMMARY ==="]
    wins = sum(1 for r in results if r["result"] == "Victory")
    losses = sum(1 for r in results if r["result"] == "Defeat")
    errors = sum(1 for r in results if r["result"] not in ("Victory", "Defeat"))
    lines.append(f"Overall: {wins}W - {losses}L - {errors}E ({100.0 * wins / max(1, len(results)):.1f}%)")

    by_race: dict[str, list[dict]] = {}
    for r in results:
        by_race.setdefault(r["race"], []).append(r)
    for race in sorted(by_race):
        rs = by_race[race]
        rw = sum(1 for x in rs if x["result"] == "Victory")
        lines.append(f"  vs {race}: {rw}/{len(rs)} ({100.0 * rw / len(rs):.1f}%)")

    metric_keys = [
        ("base_mae", "<=0.50"),
        ("army_vis", ">=0.70"),
        ("switches_5m", "<=1.00"),
        ("tech_branches", "<=2.00"),
        ("sq", ">=130"),
        ("comp_l1", "<=0.45"),
        ("win_acc", ">=75%"),
        ("brier", "<=0.16"),
        ("bad_engage", "<=0.20"),
    ]
    lines.append("Aggregate 5-Pillar Means:")
    for k, tgt in metric_keys:
        vals = [r["metrics"][k] for r in results if k in r.get("metrics", {})]
        if vals:
            mean_v = sum(vals) / len(vals)
            lines.append(f"  {k:15s}: {mean_v:6.2f}  (target {tgt}, n={len(vals)})")
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--suite", choices=sorted(SUITES.keys()), default="full10")
    ap.add_argument("--tag", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--timeout", type=int, default=2400)
    args = ap.parse_args()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    jsonl_path = out_dir / f"gauntlet_{args.tag}.jsonl"
    summary_path = out_dir / f"gauntlet_{args.tag}.summary.txt"
    done_path = out_dir / f"gauntlet_{args.tag}.done"
    if done_path.exists():
        done_path.unlink()

    spec = SUITES[args.suite]
    results: list[dict] = []
    with open(jsonl_path, "w") as jf, open(summary_path, "w") as sf:
        for idx, (opp, mname, race) in enumerate(spec, 1):
            print(f"[{idx}/{len(spec)}] Starting {opp} ({race}) on {mname}...", flush=True)
            rec = run_one(opp, mname, race, timeout_s=args.timeout)
            results.append(rec)
            jf.write(json.dumps(rec) + "\n")
            jf.flush()
            sf.write(f"=== [{idx}/{len(spec)}] {rec['result']} vs {opp} ({race}) on {mname} ({rec['wall_s']}s) ===\n")
            if rec["replay_line"]:
                sf.write(rec["replay_line"] + "\n")
            if rec["scorecard"]:
                sf.write(rec["scorecard"] + "\n")
            if rec.get("stderr_tail"):
                sf.write("STDERR:\n" + rec["stderr_tail"] + "\n")
            sf.write("\n")
            sf.flush()
            print(f"[{idx}/{len(spec)}] Done: {rec['result']} vs {opp} ({rec['wall_s']}s)", flush=True)

        agg = format_aggregate(results)
        sf.write(agg + "\n")
        sf.flush()
        print("\n" + agg, flush=True)

    done_path.write_text(format_aggregate(results) + "\n")


if __name__ == "__main__":
    main()
