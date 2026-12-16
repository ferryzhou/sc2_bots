"""Unified Low-Variance Online Promotion Gate for OvermindBot.

Eliminates the two biggest sources of false promotions / regressions:
  1. Port collisions: runs `harness/measure_strength.py` in a single process.
  2. Binary W/L variance: pairs W/L + MLE Elo with continuous **pre-75% v5 win_prob**
     (`analysis/win_prob_model.py`) and **execution quality** (`audit_execution.py`:
     5:00 workers/bases, avg gas float, NEVER_BUILT tech count) on every game.

Usage:
    # Run core 5-opponent x 2 games (=10 games) promotion gate
    python3 -m overmind.harness.online_gate --suite core5 --games 2

    # Score an existing benchmark window without playing SC2
    python3 -m overmind.harness.online_gate --report-only --since 2026-12-16T05:48:12
"""

from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
HISTORY_PATH = REPO_ROOT / "overmind" / "results" / "history.jsonl"
TRAJ_DIR = REPO_ROOT / "overmind" / "data" / "trajectories"
BASELINE_PATH = REPO_ROOT / "overmind" / "results" / "champion_baseline.json"

SUITES: dict[str, list[str]] = {
    "core5": ["Chance", "CompetitiveBotTest", "Krillin", "Stockfish", "mini-puck"],
    "full7": ["Chance", "CompetitiveBotTest", "Krillin", "Stockfish", "mini-puck", "Thssprtssbt_fan", "Clicadinha"],
    "fast3": ["Chance", "CompetitiveBotTest", "Krillin"],
}


@dataclass
class OnlineGateSummary:
    since: str
    games: int
    wins: int
    losses: int
    errors: int
    mle_elo: float | None
    mean_pre75_win_prob: float | None
    mean_gas_float: float | None
    never_built_tech_count: int
    per_opponent: dict[str, dict[str, int]]


def _estimate_mle_elo(results: list[tuple[float, int]]) -> float | None:
    """Compute logistic MLE Elo from list of (opp_elo, won_0_or_1)."""
    if not results:
        return None
    wins = sum(w for _, w in results)
    if wins == 0 or wins == len(results):
        return None
    elo = 1500.0
    for _ in range(40):
        grad = 0.0
        hess = 0.0
        for opp, w in results:
            p = 1.0 / (1.0 + 10.0 ** ((opp - elo) / 400.0))
            k = math.log(10.0) / 400.0
            grad += k * (w - p)
            hess -= (k * k) * p * (1.0 - p)
        if abs(hess) < 1e-12:
            break
        elo -= grad / hess
    return round(elo, 1)


def _score_replay_pre75(replay_path: Path) -> float | None:
    """Return pre-75% v5 win_prob in [0, 1] using the analysis venv, or None on error."""
    if not replay_path.is_file():
        return None
    analysis_py = Path("/home/antigravity/venv/bin/python")
    if not analysis_py.is_file():
        return None
    try:
        out = subprocess.check_output(
            [str(analysis_py), "analysis/win_prob_model.py", "--explain", str(replay_path)],
            cwd=str(REPO_ROOT),
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=30,
        )
        m = re.search(r"Pre-75%\s*\([^)]+\):\s*win_prob=([0-9.]+)%", out)
        if m:
            return float(m.group(1)) / 100.0
    except Exception:
        return None
    return None


def _audit_recent_trajectories(since_ts: float) -> tuple[float | None, int]:
    """Run audit_execution on trajectories modified after `since_ts` -> (mean_gas_float, never_built_count)."""
    if not TRAJ_DIR.is_dir():
        return None, 0
    recent = [p for p in TRAJ_DIR.glob("*.jsonl") if p.stat().st_mtime >= since_ts]
    if not recent:
        return None, 0
    try:
        out = subprocess.check_output(
            [sys.executable, "-m", "overmind.harness.audit_execution", "--traj", *[str(p) for p in recent]],
            cwd=str(REPO_ROOT),
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=30,
        )
    except Exception:
        return None, 0
    gas_vals = [float(x) for x in re.findall(r"float=\d+m/(\d+)g", out)]
    never_built = len(re.findall(r"\[NEVER_BUILT!\]", out))
    mean_gas = round(sum(gas_vals) / len(gas_vals), 1) if gas_vals else None
    return mean_gas, never_built


def summarize_window(since_iso: str, history_path: Path = HISTORY_PATH, score_v5: bool = True) -> OnlineGateSummary:
    """Aggregate W/L, MLE Elo, pre-75% v5 win_prob, and execution metrics for matches >= `since_iso`."""
    rows: list[dict[str, Any]] = []
    if history_path.is_file():
        for line in history_path.read_text().splitlines():
            line = line.strip()
            if not line:
                continue
            r = json.loads(line)
            if r.get("bot") != "overmind":
                continue
            if str(r.get("started_at", "")) >= since_iso:
                rows.append(r)

    wins = losses = errors = 0
    elo_pairs: list[tuple[float, int]] = []
    per_opp: dict[str, dict[str, int]] = {}
    pre75_vals: list[float] = []

    for r in rows:
        opp = str(r.get("opponent_name", "unknown"))
        res = str(r.get("result", ""))
        slot = per_opp.setdefault(opp, {"W": 0, "L": 0, "E": 0})
        if res == "Victory":
            wins += 1
            slot["W"] += 1
            if r.get("opponent_elo"):
                elo_pairs.append((float(r["opponent_elo"]), 1))
        elif res == "Defeat":
            losses += 1
            slot["L"] += 1
            if r.get("opponent_elo"):
                elo_pairs.append((float(r["opponent_elo"]), 0))
        else:
            errors += 1
            slot["E"] += 1
        if score_v5 and r.get("replay"):
            p75 = _score_replay_pre75(Path(r["replay"]))
            if p75 is not None:
                pre75_vals.append(p75)

    try:
        dt = datetime.fromisoformat(since_iso.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        since_epoch = dt.timestamp()
    except Exception:
        since_epoch = 0.0

    mean_gas, never_built = _audit_recent_trajectories(since_epoch)
    mean_p75 = round(sum(pre75_vals) / len(pre75_vals), 4) if pre75_vals else None

    return OnlineGateSummary(
        since=since_iso,
        games=wins + losses,
        wins=wins,
        losses=losses,
        errors=errors,
        mle_elo=_estimate_mle_elo(elo_pairs),
        mean_pre75_win_prob=mean_p75,
        mean_gas_float=mean_gas,
        never_built_tech_count=never_built,
        per_opponent=per_opp,
    )


def decide_promotion(
    cand: OnlineGateSummary,
    baseline: dict[str, Any] | None,
    min_games: int = 5,
) -> tuple[str, list[str]]:
    """Return ('PROMOTE' | 'REJECT' | 'INCONCLUSIVE', reasons)."""
    reasons: list[str] = []
    if cand.games < min_games:
        return "INCONCLUSIVE", [f"only {cand.games} decisive games (< {min_games} min)"]
    if cand.never_built_tech_count > 2:
        reasons.append(f"NEVER_BUILT tech count={cand.never_built_tech_count} (> 2)")
    if cand.mean_gas_float is not None and cand.mean_gas_float > 450.0:
        reasons.append(f"avg gas float={cand.mean_gas_float:.0f}g (> 450g)")

    if baseline is None:
        return ("PROMOTE" if not reasons else "REJECT"), (reasons or ["no baseline; execution SLAs clean"])

    base_wr = float(baseline.get("win_rate", 0.0))
    cand_wr = cand.wins / max(1, cand.games)
    base_elo = baseline.get("mle_elo")
    base_p75 = baseline.get("mean_pre75_win_prob")

    if cand_wr < base_wr - 0.05:
        reasons.append(f"win_rate {cand_wr:.1%} < baseline {base_wr:.1%}")
    if base_elo is not None and cand.mle_elo is not None and cand.mle_elo < float(base_elo) - 25.0:
        reasons.append(f"MLE Elo {cand.mle_elo:.0f} < baseline {float(base_elo):.0f} (-25 buffer)")
    if base_p75 is not None and cand.mean_pre75_win_prob is not None and cand.mean_pre75_win_prob < float(base_p75) - 0.05:
        reasons.append(f"pre-75% v5 {cand.mean_pre75_win_prob:.1%} < baseline {float(base_p75):.1%}")

    if reasons:
        return "REJECT", reasons
    return "PROMOTE", [f"W-L {cand.wins}-{cand.losses} ({cand_wr:.0%}), Elo={cand.mle_elo}, pre75={cand.mean_pre75_win_prob}"]


def main() -> int:
    ap = argparse.ArgumentParser(description="Run OvermindBot Unified Online Promotion Gate.")
    ap.add_argument("--suite", choices=list(SUITES.keys()), default="core5")
    ap.add_argument("--games", type=int, default=1, help="Games per opponent (use 2 for low-variance promotion)")
    ap.add_argument("--timeout", type=int, default=540, help="Per-game wall-clock timeout in seconds")
    ap.add_argument("--concurrency", type=int, default=2)
    ap.add_argument("--report-only", action="store_true", help="Do not launch SC2; score matches since --since")
    ap.add_argument("--since", type=str, default=None, help="ISO UTC timestamp filter (auto-set when running)")
    ap.add_argument("--save-baseline", action="store_true", help="Save this run as champion_baseline.json")
    ap.add_argument("--no-v5", action="store_true", help="Skip per-replay v5 pre-75% scoring")
    args = ap.parse_args()

    since = args.since or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    if not args.report_only:
        venv_py = Path("/home/antigravity/venv312/bin/python")
        py_bin = str(venv_py) if venv_py.is_file() else sys.executable
        opps = ",".join(SUITES[args.suite])
        cmd = [
            py_bin,
            "harness/measure_strength.py",
            "--bot",
            "overmind",
            "--opponents",
            opps,
            "--games",
            str(args.games),
            "--concurrency",
            str(args.concurrency),
            "--timeout",
            str(args.timeout),
        ]
        subprocess.run(cmd, cwd=str(REPO_ROOT), check=False)

    summary = summarize_window(since, score_v5=(not args.no_v5))
    baseline = json.loads(BASELINE_PATH.read_text()) if BASELINE_PATH.is_file() else None
    verdict, reasons = decide_promotion(summary, baseline)

    print(f"\n=== OVERMIND ONLINE PROMOTION GATE (since {summary.since}) ===")
    print(f"  Record      : {summary.wins}-{summary.losses} ({summary.errors} errors)")
    print(f"  MLE Elo     : {summary.mle_elo if summary.mle_elo is not None else 'N/A'}")
    p75_s = f"{summary.mean_pre75_win_prob:.1%}" if summary.mean_pre75_win_prob is not None else "N/A"
    gas_s = f"{summary.mean_gas_float:.0f}g" if summary.mean_gas_float is not None else "N/A"
    print(f"  Pre-75% v5  : {p75_s} | Avg Gas Float: {gas_s} | NEVER_BUILT tech: {summary.never_built_tech_count}")
    for opp, rec in sorted(summary.per_opponent.items()):
        print(f"    - {opp:20s}: {rec['W']}W-{rec['L']}L ({rec['E']}E)")
    print(f"  VERDICT     : {verdict} ({'; '.join(reasons)})")

    if args.save_baseline:
        payload = asdict(summary)
        payload["win_rate"] = round(summary.wins / max(1, summary.games), 4)
        BASELINE_PATH.parent.mkdir(parents=True, exist_ok=True)
        BASELINE_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        print(f"  Saved champion baseline: {BASELINE_PATH}")

    return 0 if verdict == "PROMOTE" else 1


if __name__ == "__main__":
    raise SystemExit(main())
