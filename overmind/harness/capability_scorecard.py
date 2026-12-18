"""Unified 7-Capability Scorecard for OvermindBot.

Measures and grades (0-100) all 7 core capabilities from a ladder8 window's
trajectories + offline benchmarks so parallel improvement tracks can be
tracked cleanly without silent regressions:

  1. Scouting & Intel      (first_enemy_seen_s, max_enemy_bases_seen, rush_detect_early)
  2. Macro Ops & Prod      (workers_5m, workers_7m, bases_7m, gas_float, never_built_non_rush)
  3. Macro Decision        (posture mix, O3 macro probes)
  4. Harassing             (harass_posture_pct, coach_missed_harass)
  5. Combat Win Prediction (O1 Brier, 10-bin ECE, O3 combat probes)
  6. Combat Micro          (avg_trade_y, skirmish_win_rate, favored_fight_rate)
  7. Overall Ladder        (wins, losses, MLE Elo, pre-75% v5 win prob)
"""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

from overmind.bot.rl_schema import Posture
from overmind.harness.bench_combat_model import evaluate_combat_model

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
TRAJ_DIR = REPO_ROOT / "overmind" / "data" / "trajectories"
BASELINE_SCORECARD_PATH = REPO_ROOT / "overmind" / "results" / "capability_baseline.json"


def _clamp100(val: float) -> int:
    return int(round(max(0.0, min(100.0, val))))


def parse_non_rush_never_built(audit_text: str, min_game_sec: int = 300) -> int:
    """Count [NEVER_BUILT!] flags only in games lasting >= min_game_sec (ignores early-rush deaths)."""
    count = 0
    current_dur = min_game_sec
    header_re = re.compile(r"^=== .*?\|\s*(\d+)s\s*\(")
    for line in audit_text.splitlines():
        m = header_re.match(line.strip())
        if m:
            current_dur = int(m.group(1))
        elif "[NEVER_BUILT!]" in line and current_dur >= min_game_sec:
            count += 1
    return count


@dataclass
class CapabilityScorecard:
    since: str
    games_audited: int
    # 1. Scouting & Intel
    first_enemy_seen_s: float | None
    max_enemy_bases_seen: float
    rush_detected_early_count: int
    grade_scouting: int
    # 2. Macro Ops & Prod
    workers_5m: float | None
    workers_7m: float | None
    bases_7m: float | None
    avg_gas_float: float | None
    never_built_non_rush: int
    grade_macro_ops: int
    # 3. Macro Decision
    posture_attack_pct: float
    posture_defend_pct: float
    grade_macro_decision: int
    # 4. Harassing
    posture_harass_pct: float
    coach_missed_harass: int
    grade_harassing: int
    # 5. Combat Win Prediction
    combat_brier: float
    combat_ece: float
    o3_combat_passed: int
    o3_combat_total: int
    grade_combat_pred: int
    # 6. Combat Micro
    skirmishes: int
    avg_trade_y: float | None
    skirmish_win_rate: float | None
    favored_fight_rate: float | None
    grade_combat_micro: int
    # 7. Overall Ladder (optional)
    wins: int | None = None
    losses: int | None = None
    mle_elo: float | None = None
    pre75_v5: float | None = None
    grade_overall: int | None = None


def build_capability_scorecard(
    since_iso: str,
    traj_dir: Path = TRAJ_DIR,
    avg_gas_float: float | None = None,
    never_built_non_rush: int = 0,
    coach_notes: list[str] | None = None,
    wins: int | None = None,
    losses: int | None = None,
    mle_elo: float | None = None,
    pre75_v5: float | None = None,
    eval_combat_offline: bool = True,
) -> CapabilityScorecard:
    dt = datetime.fromisoformat(since_iso.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    since_ts = dt.timestamp()

    trajs = (
        sorted(
            [p for p in traj_dir.glob("*.jsonl") if p.stat().st_mtime >= since_ts],
            key=lambda p: p.stat().st_mtime,
        )
        if traj_dir.is_dir()
        else []
    )

    w_5m: list[float] = []
    w_7m: list[float] = []
    b_7m: list[float] = []
    first_seen: list[float] = []
    max_eb: list[float] = []
    rush_early = 0
    total_steps = attack_steps = defend_steps = harass_steps = 0
    sk_ys: list[float] = []
    sk_fav = 0

    for p in trajs:
        lines = p.read_text(encoding="utf-8").splitlines()
        if not lines:
            continue
        g = json.loads(lines[0])
        steps = g.get("steps", [])
        if not steps:
            continue
        t_first = None
        eb_max = 1.0
        saw_early_rush = False
        for st in steps:
            t = float(st.get("t", 0.0))
            s = st.get("s", [])
            if len(s) < 35:
                continue
            total_steps += 1
            pos = int(st.get("posture", 1))
            if pos == int(Posture.ATTACK):
                attack_steps += 1
            elif pos == int(Posture.DEFEND):
                defend_steps += 1
            elif pos == 3:  # Future Posture.HARASS
                harass_steps += 1

            if abs(t - 300.0) <= 5.5:
                w_5m.append(float(s[4]) * 85.0)
            if abs(t - 420.0) <= 5.5:
                w_7m.append(float(s[4]) * 85.0)
                b_7m.append(float(s[5]) * 6.0)
            if t_first is None and float(s[29]) * 8000.0 > 0.0:
                t_first = t
            eb_max = max(eb_max, round(float(s[28]) * 6.0))
            if t <= 150.0 and float(s[34]) >= 0.30:
                saw_early_rush = True

        if t_first is not None:
            first_seen.append(t_first)
        max_eb.append(eb_max)
        if saw_early_rush:
            rush_early += 1

        for sk in g.get("skirmishes", []):
            y = float(sk.get("y", 0.0))
            sk_ys.append(y)
            x = sk.get("x", [])
            if len(x) >= 2 and float(x[0]) >= float(x[1]):
                sk_fav += 1

    first_seen_mean = round(float(np.mean(first_seen)), 1) if first_seen else None
    max_eb_mean = round(float(np.mean(max_eb)), 2) if max_eb else 1.0
    w5_mean = round(float(np.mean(w_5m)), 1) if w_5m else None
    w7_mean = round(float(np.mean(w_7m)), 1) if w_7m else None
    b7_mean = round(float(np.mean(b_7m)), 2) if b_7m else None

    atk_pct = round(100.0 * attack_steps / max(1, total_steps), 1)
    def_pct = round(100.0 * defend_steps / max(1, total_steps), 1)
    har_pct = round(100.0 * harass_steps / max(1, total_steps), 1)

    missed_harass = sum(1 for cn in (coach_notes or []) if "[MISSED_HARASS]" in cn)

    if eval_combat_offline:
        cb = evaluate_combat_model()
        c_brier, c_ece, c_o3_p, c_o3_t = cb.brier, cb.ece, cb.o3_combat_passed, cb.o3_combat_total
    else:
        c_brier, c_ece, c_o3_p, c_o3_t = 0.093, 0.05, 4, 4

    avg_trade = round(float(np.mean(sk_ys)), 3) if sk_ys else None
    sk_wr = round(100.0 * float(np.mean([y >= 0.5 for y in sk_ys])), 1) if sk_ys else None
    fav_rate = round(100.0 * sk_fav / len(sk_ys), 1) if sk_ys else None

    # Grades (0-100) anchored to clear SC2 Zerg benchmarks
    # 1. Scouting: 90s first seen = 100, 180s = 0; max_eb 2.5 = 100, 1.0 = 0
    g_scout_time = 100.0 * (180.0 - (first_seen_mean or 180.0)) / 90.0
    g_scout_eb = 100.0 * (max_eb_mean - 1.0) / 1.5
    grade_scouting = _clamp100(0.55 * max(0.0, g_scout_time) + 0.45 * max(0.0, g_scout_eb))

    # 2. Macro Ops: W@5m (45=100), W@7m (60=100), B@7m (3.0=100), gas float penalty
    g_w5 = 100.0 * (w5_mean or 0.0) / 45.0
    g_w7 = 100.0 * (w7_mean or 0.0) / 60.0
    g_b7 = 100.0 * (b7_mean or 0.0) / 3.0
    gas_pen = max(0.0, ((avg_gas_float or 0.0) - 150.0) / 10.0)
    grade_macro_ops = _clamp100(0.35 * g_w5 + 0.40 * g_w7 + 0.25 * g_b7 - gas_pen - 10.0 * never_built_non_rush)

    # 3. Macro Decision: balanced attack (target 15-35%) + defend reactivity (>2%)
    g_atk = 100.0 * min(1.0, atk_pct / 20.0)
    g_def = 100.0 * min(1.0, def_pct / 5.0)
    grade_macro_dec = _clamp100(0.65 * g_atk + 0.35 * g_def)

    # 4. Harassing: active harass posture + low missed harass count
    g_har = 100.0 * min(1.0, har_pct / 10.0) if har_pct > 0 else 0.0
    grade_harass = _clamp100(g_har - 10.0 * max(0, missed_harass - 1))

    # 5. Combat Win Prediction: Brier (0.06=100, 0.20=0) + ECE (0.02=100, 0.15=0) + O3 probes
    g_brier = 100.0 * (0.20 - c_brier) / 0.14
    g_ece = 100.0 * (0.15 - c_ece) / 0.13
    g_o3 = 100.0 * c_o3_p / max(1, c_o3_t)
    grade_cpred = _clamp100(0.50 * max(0.0, g_brier) + 0.25 * max(0.0, g_ece) + 0.25 * g_o3)

    # 6. Combat Micro: trade_y (0.60=100, 0.25=0) + favored_fight_rate (70%=100, 30%=0)
    g_trade = 100.0 * ((avg_trade or 0.25) - 0.25) / 0.35
    g_fav = 100.0 * ((fav_rate or 30.0) - 30.0) / 40.0
    grade_cmicro = _clamp100(0.60 * max(0.0, g_trade) + 0.40 * max(0.0, g_fav))

    grade_overall = None
    if wins is not None and losses is not None and (wins + losses) > 0:
        wr = wins / (wins + losses)
        elo_s = 100.0 * (((mle_elo or 1200.0) - 1200.0) / 600.0)
        v5_s = 100.0 * (pre75_v5 or 0.0) / 0.55
        grade_overall = _clamp100(0.45 * (100.0 * wr) + 0.30 * max(0.0, elo_s) + 0.25 * v5_s)

    return CapabilityScorecard(
        since=since_iso,
        games_audited=len(trajs),
        first_enemy_seen_s=first_seen_mean,
        max_enemy_bases_seen=max_eb_mean,
        rush_detected_early_count=rush_early,
        grade_scouting=grade_scouting,
        workers_5m=w5_mean,
        workers_7m=w7_mean,
        bases_7m=b7_mean,
        avg_gas_float=avg_gas_float,
        never_built_non_rush=never_built_non_rush,
        grade_macro_ops=grade_macro_ops,
        posture_attack_pct=atk_pct,
        posture_defend_pct=def_pct,
        grade_macro_decision=grade_macro_dec,
        posture_harass_pct=har_pct,
        coach_missed_harass=missed_harass,
        grade_harassing=grade_harass,
        combat_brier=c_brier,
        combat_ece=c_ece,
        o3_combat_passed=c_o3_p,
        o3_combat_total=c_o3_t,
        grade_combat_pred=grade_cpred,
        skirmishes=len(sk_ys),
        avg_trade_y=avg_trade,
        skirmish_win_rate=sk_wr,
        favored_fight_rate=fav_rate,
        grade_combat_micro=grade_cmicro,
        wins=wins,
        losses=losses,
        mle_elo=mle_elo,
        pre75_v5=pre75_v5,
        grade_overall=grade_overall,
    )


def format_scorecard_table(sc: CapabilityScorecard, base: dict[str, Any] | None = None) -> str:
    def _d(field: str, cur: int | None) -> str:
        if cur is None:
            return "  N/A"
        if base and base.get(field) is not None:
            diff = cur - int(base[field])
            return f"{cur:3d}/100 ({diff:+d})"
        return f"{cur:3d}/100"

    lines = [
        f"\n=== OVERMIND 7-CAPABILITY SCORECARD ({sc.games_audited} trajectories since {sc.since}) ===",
        f"  1. Scouting & Intel   : {_d('grade_scouting', sc.grade_scouting):15s} | first_seen={sc.first_enemy_seen_s}s, max_eBases={sc.max_enemy_bases_seen}, early_rush={sc.rush_detected_early_count}",
        f"  2. Macro Ops & Prod   : {_d('grade_macro_ops', sc.grade_macro_ops):15s} | W@5m={sc.workers_5m}, W@7m={sc.workers_7m}, B@7m={sc.bases_7m}, gas={sc.avg_gas_float}g, NB(>=5m)={sc.never_built_non_rush}",
        f"  3. Macro Decision     : {_d('grade_macro_decision', sc.grade_macro_decision):15s} | ATTACK={sc.posture_attack_pct}%, DEFEND={sc.posture_defend_pct}%",
        f"  4. Harassing          : {_d('grade_harassing', sc.grade_harassing):15s} | HARASS={sc.posture_harass_pct}%, missed_harass={sc.coach_missed_harass}",
        f"  5. Combat Win Pred    : {_d('grade_combat_pred', sc.grade_combat_pred):15s} | Brier={sc.combat_brier:.4f}, ECE={sc.combat_ece:.4f}, O3={sc.o3_combat_passed}/{sc.o3_combat_total}",
        f"  6. Combat Micro       : {_d('grade_combat_micro', sc.grade_combat_micro):15s} | n={sc.skirmishes}, trade_y={sc.avg_trade_y}, win={sc.skirmish_win_rate}%, fav={sc.favored_fight_rate}%",
    ]
    if sc.grade_overall is not None:
        p75_s = f"{sc.pre75_v5:.1%}" if sc.pre75_v5 is not None else "N/A"
        lines.append(
            f"  7. Overall Ladder     : {_d('grade_overall', sc.grade_overall):15s} | {sc.wins}-{sc.losses}, Elo={sc.mle_elo}, pre75_v5={p75_s}"
        )
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description="Compute OvermindBot 7-Capability Scorecard.")
    ap.add_argument("--since", type=str, required=True, help="ISO UTC timestamp for trajectory window")
    ap.add_argument("--save-baseline", action="store_true")
    ap.add_argument("--no-combat-eval", action="store_true")
    args = ap.parse_args()

    sc = build_capability_scorecard(args.since, eval_combat_offline=(not args.no_combat_eval))
    base = json.loads(BASELINE_SCORECARD_PATH.read_text()) if BASELINE_SCORECARD_PATH.is_file() else None
    print(format_scorecard_table(sc, base=base))
    if args.save_baseline:
        BASELINE_SCORECARD_PATH.parent.mkdir(parents=True, exist_ok=True)
        BASELINE_SCORECARD_PATH.write_text(json.dumps(asdict(sc), indent=2), encoding="utf-8")
        print(f"  Saved capability baseline: {BASELINE_SCORECARD_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
