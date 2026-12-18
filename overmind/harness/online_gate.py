"""Unified Fixed-Map Paired Online Promotion Gate for OvermindBot (Harness v3).

Eliminates the 3 main sources of false promotions / regressions:
  1. Random map & random race variance: runs fixed-race opponents on fixed maps
     (default: `PersephoneAIE_v4` [short rush] + `LeyLinesAIE_v3` [long macro])
     via `harness/versus.py`, enforcing paired per-(opponent, map) W->L checks.
  2. Port collisions & `Unknown` drops: cleans stale `SC2_x64` processes, runs
     sequentially, auto-retries launch glitches (`Unknown`) up to `--max-retries 2`,
     and blocks `PROMOTE` whenever any expected slot is missing.
  3. Blind binary W/L: pairs W/L + MLE Elo with continuous **pre-75% v5 win_prob**,
     **execution SLAs** (`avg_gas_float`, `NEVER_BUILT`), and automatic
     **Unified Game Coach** (`analysis/game_coach.py`) top takeaways on every loss.

Usage:
    # Run paired 5-opponent x 2-map (=10 games) fixed promotion gate
    python3 -m overmind.harness.online_gate --suite fixed5 --maps PersephoneAIE_v4,LeyLinesAIE_v3

    # Score an existing benchmark window without playing SC2
    python3 -m overmind.harness.online_gate --report-only --since 2026-12-16T21:31:06
"""

from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
HISTORY_PATH = REPO_ROOT / "overmind" / "results" / "history.jsonl"
TRAJ_DIR = REPO_ROOT / "overmind" / "data" / "trajectories"
BASELINE_PATH = REPO_ROOT / "overmind" / "results" / "champion_baseline.json"

SUITES: dict[str, list[str]] = {
    # All 8 verified runnable ranked bots installed in ~/arena_bots (2T, 2P, 2Z, 2R; Elo 1290-2044).
    # 8 opponents x 2 fixed maps = 16 games (or x 3 maps = 24 games).
    "ladder8": [
        # Terran (2): 1482 - 1571
        "CompetitiveBotTest",
        "Stockfish",
        # Protoss (2): 1562 - 1590
        "Thssprtssbt_fan",
        "mini-puck",
        # Zerg (2): 1600 - 1731
        "Krillin",
        "Clicadinha",
        # Random (2): 1290 (lower Elo anchor) & 2044 (upper Elo anchor)
        "Chance",
        "who",
    ],
    # Pure fixed-race verified roster (zero Random race variance): 6 opps x 2 maps = 12 games (x 3 = 18).
    "fixed6": [
        "CompetitiveBotTest",
        "Stockfish",
        "Thssprtssbt_fan",
        "mini-puck",
        "Krillin",
        "Clicadinha",
    ],
    "fixed5": ["CompetitiveBotTest", "Krillin", "Stockfish", "mini-puck", "Thssprtssbt_fan"],
    "core5": ["Chance", "CompetitiveBotTest", "Krillin", "Stockfish", "mini-puck"],
    "fast3": ["CompetitiveBotTest", "Krillin", "Stockfish"],
}

DEFAULT_FIXED_MAPS: list[str] = ["PersephoneAIE_v4", "LeyLinesAIE_v3"]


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
    per_slot: dict[str, str] = field(default_factory=dict)
    per_slot_v5: dict[str, float] = field(default_factory=dict)
    per_slot_wall_s: dict[str, float] = field(default_factory=dict)
    coach_notes: list[str] = field(default_factory=list)
    expected_slots: int = 0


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


def _coach_top_takeaway(replay_path: Path) -> str | None:
    """Run analysis/game_coach.py on a loss replay and extract its #1 takeaway."""
    if not replay_path.is_file():
        return None
    analysis_py = Path("/home/antigravity/venv/bin/python")
    if not analysis_py.is_file():
        return None
    try:
        out = subprocess.check_output(
            [str(analysis_py), "analysis/game_coach.py", str(replay_path), "--pid", "1"],
            cwd=str(REPO_ROOT),
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=45,
        )
        for line in out.splitlines():
            s = line.strip()
            if s.startswith("1. ["):
                return s[3:]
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
    from overmind.harness.capability_scorecard import parse_non_rush_never_built

    gas_vals = [float(x) for x in re.findall(r"float=\d+m/(\d+)g", out)]
    never_built = parse_non_rush_never_built(out, min_game_sec=300)
    mean_gas = round(sum(gas_vals) / len(gas_vals), 1) if gas_vals else None
    return mean_gas, never_built


def _read_history_since(since_iso: str, history_path: Path = HISTORY_PATH) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not history_path.is_file():
        return rows
    for line in history_path.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        r = json.loads(line)
        if r.get("bot") != "overmind":
            continue
        if str(r.get("started_at", "")) >= since_iso:
            rows.append(r)
    return rows


def _run_fixed_slot_with_retry(
    opp: str,
    map_name: str,
    timeout_s: int,
    max_retries: int,
    history_path: Path = HISTORY_PATH,
) -> str:
    """Run one fixed (opponent, map) match via harness/versus.py, retrying Unknown/launch glitches."""
    venv_py = Path("/home/antigravity/venv312/bin/python")
    py_bin = str(venv_py) if venv_py.is_file() else sys.executable
    for attempt in range(max_retries + 1):
        subprocess.run(["pkill", "-x", "SC2_x64"], check=False, stderr=subprocess.DEVNULL)
        time.sleep(1.0)
        slot_ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        cmd = [
            py_bin,
            "harness/versus.py",
            "--bot",
            "overmind",
            "--opponent",
            opp,
            "--map",
            map_name,
            "--games",
            "1",
            "--timeout",
            str(timeout_s),
        ]
        subprocess.run(cmd, cwd=str(REPO_ROOT), check=False)
        rows = [
            r for r in _read_history_since(slot_ts, history_path)
            if r.get("opponent_name") == opp and r.get("map") == map_name
        ]
        if rows:
            res = str(rows[-1].get("result", ""))
            if res in ("Victory", "Defeat"):
                return "W" if res == "Victory" else "L"
        if attempt < max_retries:
            print(f"  [retry {attempt + 1}/{max_retries}] {opp} @ {map_name} exited Unknown/Error; retrying...", flush=True)
    return "E"


def summarize_window(
    since_iso: str,
    history_path: Path = HISTORY_PATH,
    score_v5: bool = True,
    run_coach: bool = True,
    expected_slots: int = 0,
    allowed_slots: set[str] | None = None,
) -> OnlineGateSummary:
    """Aggregate W/L, MLE Elo, pre-75% v5 win_prob, execution SLAs, and Coach notes >= `since_iso`."""
    rows = _read_history_since(since_iso, history_path)
    if allowed_slots is not None:
        # Keep the latest decisive row per (opponent@map) slot (or latest row if only errors).
        latest_by_slot: dict[str, dict[str, Any]] = {}
        for r in rows:
            sk = f"{r.get('opponent_name', 'unknown')}@{r.get('map', 'unknown')}"
            if sk not in allowed_slots:
                continue
            prev = latest_by_slot.get(sk)
            if prev is None or r.get("result") in ("Victory", "Defeat") or prev.get("result") not in ("Victory", "Defeat"):
                latest_by_slot[sk] = r
        rows = list(latest_by_slot.values())

    wins = losses = errors = 0
    elo_pairs: list[tuple[float, int]] = []
    per_opp: dict[str, dict[str, int]] = {}
    per_slot: dict[str, str] = {}
    per_slot_v5: dict[str, float] = {}
    per_slot_wall_s: dict[str, float] = {}
    pre75_vals: list[float] = []
    coach_notes: list[str] = []

    for r in rows:
        opp = str(r.get("opponent_name", "unknown"))
        mname = str(r.get("map", "unknown"))
        slot_key = f"{opp}@{mname}"
        res = str(r.get("result", ""))
        if r.get("wall_seconds") is not None:
            per_slot_wall_s[slot_key] = round(float(r["wall_seconds"]), 1)
        slot = per_opp.setdefault(opp, {"W": 0, "L": 0, "E": 0})
        if res == "Victory":
            wins += 1
            slot["W"] += 1
            per_slot[slot_key] = "W"
            if r.get("opponent_elo"):
                elo_pairs.append((float(r["opponent_elo"]), 1))
        elif res == "Defeat":
            losses += 1
            slot["L"] += 1
            per_slot[slot_key] = "L"
            if r.get("opponent_elo"):
                elo_pairs.append((float(r["opponent_elo"]), 0))
            if run_coach and r.get("replay"):
                note = _coach_top_takeaway(Path(r["replay"]))
                if note:
                    coach_notes.append(f"{slot_key}: {note}")
        else:
            errors += 1
            slot["E"] += 1
            per_slot.setdefault(slot_key, "E")
        if score_v5 and r.get("replay"):
            p75 = _score_replay_pre75(Path(r["replay"]))
            if p75 is not None:
                pre75_vals.append(p75)
                per_slot_v5[slot_key] = round(p75, 4)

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
        per_slot=per_slot,
        per_slot_v5=per_slot_v5,
        per_slot_wall_s=per_slot_wall_s,
        coach_notes=coach_notes,
        expected_slots=expected_slots,
    )


def decide_promotion(
    cand: OnlineGateSummary,
    baseline: dict[str, Any] | None,
    min_games: int = 5,
    max_paired_wl_regressions: int = 0,
) -> tuple[str, list[str]]:
    """Return ('PROMOTE' | 'REJECT' | 'INCONCLUSIVE', reasons).

    Enforces:
      - 100% expected slot coverage (missing/Unknown slots -> INCONCLUSIVE, never PROMOTE).
      - Hard execution SLAs (NEVER_BUILT <= 2, avg gas float <= 450g).
      - Paired (opponent@map) W->L regression budget (default 0).
      - Aggregate win-rate, MLE Elo, and pre-75% v5 win_prob floors vs champion baseline.
    """
    reasons: list[str] = []
    if cand.expected_slots > 0:
        decisive_slots = sum(1 for v in cand.per_slot.values() if v in ("W", "L"))
        if decisive_slots < cand.expected_slots:
            return "INCONCLUSIVE", [
                f"incomplete coverage: {decisive_slots}/{cand.expected_slots} decisive (opponent@map) slots"
            ]
    if cand.games < min_games:
        return "INCONCLUSIVE", [f"only {cand.games} decisive games (< {min_games} min)"]
    if cand.never_built_tech_count > 2:
        reasons.append(f"NEVER_BUILT tech count={cand.never_built_tech_count} (> 2)")
    if cand.mean_gas_float is not None and cand.mean_gas_float > 450.0:
        reasons.append(f"avg gas float={cand.mean_gas_float:.0f}g (> 450g)")

    if baseline is None:
        return ("PROMOTE" if not reasons else "REJECT"), (reasons or ["no baseline; execution SLAs clean"])

    # Paired per-(opponent@map) W->L regression check
    base_slots: dict[str, str] = baseline.get("per_slot") or {}
    if base_slots and cand.per_slot:
        wl_regs = [
            k for k, bv in base_slots.items()
            if bv == "W" and cand.per_slot.get(k) == "L"
        ]
        if len(wl_regs) > max_paired_wl_regressions:
            reasons.append(f"paired W->L regressions ({len(wl_regs)}): {', '.join(wl_regs)}")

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
    ap = argparse.ArgumentParser(description="Run OvermindBot Fixed-Map Paired Online Promotion Gate (Harness v3).")
    ap.add_argument("--suite", choices=list(SUITES.keys()), default="ladder8")
    ap.add_argument(
        "--maps",
        type=str,
        default=",".join(DEFAULT_FIXED_MAPS),
        help="Comma-separated fixed maps (default: PersephoneAIE_v4,LeyLinesAIE_v3)",
    )
    ap.add_argument("--timeout", type=int, default=1200, help="Per-game wall-clock timeout in seconds (default 20m)")
    ap.add_argument("--max-retries", type=int, default=2, help="Auto-retry count on Unknown/launch glitches")
    ap.add_argument(
        "--max-games",
        type=int,
        default=0,
        help="Optional cap on games to run in this invocation (use with --since to resume in chunks)",
    )
    ap.add_argument("--report-only", action="store_true", help="Do not launch SC2; score matches since --since")
    ap.add_argument("--since", type=str, default=None, help="ISO UTC timestamp filter (auto-set when running)")
    ap.add_argument("--save-baseline", action="store_true", help="Save this run as champion_baseline.json")
    ap.add_argument("--no-v5", action="store_true", help="Skip per-replay v5 pre-75% scoring")
    ap.add_argument("--no-coach", action="store_true", help="Skip per-loss game_coach.py summary")
    args = ap.parse_args()

    since = args.since or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    opps = SUITES[args.suite]
    map_list = [m.strip() for m in args.maps.split(",") if m.strip()]
    allowed_slots = {f"{opp}@{mname}" for mname in map_list for opp in opps}
    expected_slots = len(allowed_slots)

    if not args.report_only:
        arena_dir = Path.home() / "arena_bots"
        missing_bots = [opp for opp in opps if not (arena_dir / opp).is_dir()]
        if missing_bots:
            print(f"ERROR: Missing opponent dirs in {arena_dir}: {missing_bots}", file=sys.stderr)
            return 2
        existing_rows = _read_history_since(since)
        done_slots = {
            f"{r.get('opponent_name')}@{r.get('map')}"
            for r in existing_rows
            if r.get("result") in ("Victory", "Defeat")
            and f"{r.get('opponent_name')}@{r.get('map')}" in allowed_slots
        }
        pending = [
            (opp, mname)
            for mname in map_list
            for opp in opps
            if f"{opp}@{mname}" not in done_slots
        ]
        to_run = pending[: args.max_games] if args.max_games > 0 else pending
        print(
            f"Running fixed-map paired gate ({args.suite}): {len(done_slots)}/{expected_slots} already done, "
            f"running {len(to_run)}/{len(pending)} pending (since {since})",
            flush=True,
        )
        for opp, mname in to_run:
            tag = _run_fixed_slot_with_retry(opp, mname, args.timeout, args.max_retries)
            print(f"  [{tag}] {opp:20s} @ {mname}", flush=True)

    summary = summarize_window(
        since,
        score_v5=(not args.no_v5),
        run_coach=(not args.no_coach),
        expected_slots=expected_slots,
        allowed_slots=allowed_slots,
    )
    baseline = json.loads(BASELINE_PATH.read_text()) if BASELINE_PATH.is_file() else None
    verdict, reasons = decide_promotion(summary, baseline, min_games=min(5, expected_slots))

    print(f"\n=== OVERMIND ONLINE PROMOTION GATE ({args.suite}, since {summary.since}) ===")
    print(f"  Record      : {summary.wins}-{summary.losses} ({summary.errors} errors) | slots {len(summary.per_slot)}/{expected_slots}")
    print(f"  MLE Elo     : {summary.mle_elo if summary.mle_elo is not None else 'N/A'}")
    p75_s = f"{summary.mean_pre75_win_prob:.1%}" if summary.mean_pre75_win_prob is not None else "N/A"
    gas_s = f"{summary.mean_gas_float:.0f}g" if summary.mean_gas_float is not None else "N/A"
    print(f"  Pre-75% v5  : {p75_s} | Avg Gas Float: {gas_s} | NEVER_BUILT tech: {summary.never_built_tech_count}")
    base_v5_map: dict[str, float] = (baseline or {}).get("per_slot_v5") or {}
    for slot_k, res in sorted(summary.per_slot.items()):
        v5_val = summary.per_slot_v5.get(slot_k)
        v5_str = ""
        if v5_val is not None:
            if slot_k in base_v5_map:
                dv5 = (v5_val - float(base_v5_map[slot_k])) * 100.0
                v5_str = f"  (v5={v5_val:.1%}, {dv5:+.1f} pp)"
            else:
                v5_str = f"  (v5={v5_val:.1%})"
        print(f"    - {slot_k:38s}: {res}{v5_str}")
    if summary.coach_notes:
        print("  Coach Loss Takeaways:")
        for cn in summary.coach_notes:
            print(f"    * {cn}")
    print(f"  VERDICT     : {verdict} ({'; '.join(reasons)})")

    from overmind.harness.capability_scorecard import (
        BASELINE_SCORECARD_PATH,
        build_capability_scorecard,
        format_scorecard_table,
    )

    cap_sc = build_capability_scorecard(
        since_iso=summary.since,
        avg_gas_float=summary.mean_gas_float,
        never_built_non_rush=summary.never_built_tech_count,
        coach_notes=summary.coach_notes,
        wins=summary.wins,
        losses=summary.losses,
        mle_elo=summary.mle_elo,
        pre75_v5=summary.mean_pre75_win_prob,
    )
    cap_base = json.loads(BASELINE_SCORECARD_PATH.read_text()) if BASELINE_SCORECARD_PATH.is_file() else None
    print(format_scorecard_table(cap_sc, base=cap_base))

    if args.save_baseline:
        payload = asdict(summary)
        payload["win_rate"] = round(summary.wins / max(1, summary.games), 4)
        BASELINE_PATH.parent.mkdir(parents=True, exist_ok=True)
        BASELINE_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        print(f"  Saved champion baseline: {BASELINE_PATH}")
        BASELINE_SCORECARD_PATH.parent.mkdir(parents=True, exist_ok=True)
        BASELINE_SCORECARD_PATH.write_text(json.dumps(asdict(cap_sc), indent=2), encoding="utf-8")
        print(f"  Saved capability baseline: {BASELINE_SCORECARD_PATH}")

    return 0 if verdict == "PROMOTE" else 1


if __name__ == "__main__":
    raise SystemExit(main())
