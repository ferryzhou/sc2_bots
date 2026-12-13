#!/usr/bin/env python3
"""Offline 5-Pillar Replay Evaluator for ArchonBot.

Evaluates `.SC2Replay` files independently of specific opponents to score:
  - Pillar 4 (Execution): Milestone timings (Natural/3rd/4th Nexus, Cyber/Robo/Twilight),
    average unspent minerals/gas (03:00-12:00), Spending Quotient (SQ), and worker scaling.
  - Pillar 5 (Battle Outcome Estimator): Extracts real historical engagements from
    UnitDiedEvent bursts, feeds pre-fight army snapshots into `battle_eval.estimate_battle()`,
    and measures win-prediction accuracy & Brier score against actual resources-lost winners.

Usage:
    python archon/eval/evaluate_replays.py --limit 15
    python archon/eval/evaluate_replays.py --replays archon/replays/versus/*MicroMachine*.SC2Replay
"""

import argparse
import glob
import math
import os
import sys
from collections import Counter
from pathlib import Path

import mpyq
from sc2reader.readers import TrackerEventsReader

# Allow importing `bot.*` from `archon/`
ARCHON_DIR = Path(__file__).resolve().parents[1]
if str(ARCHON_DIR) not in sys.path:
    sys.path.insert(0, str(ARCHON_DIR))

from bot.battle_eval import FREE_SUMMONS, UNIT_VALUE_BY_NAME, estimate_battle  # noqa: E402


class _FakeReplay:
    build = 90000
    base_build = 90000


def _spending_quotient(avg_unspent: float, avg_income_rate: float) -> float:
    """Standard SC2 Spending Quotient: 35 * (0.00137 * I - ln(U)) + 240."""
    if avg_income_rate <= 0.0:
        return 0.0
    return max(0.0, 35.0 * (0.00137 * avg_income_rate - math.log(max(1.0, avg_unspent))) + 240.0)


def _unit_val(name: str) -> float:
    low = name.lower()
    if low in FREE_SUMMONS:
        return 0.0
    m, g = UNIT_VALUE_BY_NAME.get(low, (0, 0))
    return float(m + g)


def evaluate_replay(path: str, my_pid: int = 1) -> dict:
    """Extract Pillar 4 execution metrics and Pillar 5 battle calibration samples from one replay."""
    arc = mpyq.MPQArchive(path)
    evts = TrackerEventsReader()(arc.read_file("replay.tracker.events"), _FakeReplay())

    milestones: dict[str, int] = {}
    nexus_count = 0
    unspent_m: list[float] = []
    unspent_g: list[float] = []
    income_rates: list[float] = []
    workers_at: dict[int, int] = {}

    # Live combat unit tracking for battle extraction (track `counted` flag to prevent Init+Done double-counting)
    unit_info: dict[int, tuple[int, str, bool]] = {}  # unit_id -> (pid, name, counted_in_live)
    live_army: dict[int, Counter] = {1: Counter(), 2: Counter()}
    death_events: list[tuple[int, int, str, float]] = []  # (sec, pid, name, val)
    army_snapshots: list[tuple[int, Counter, Counter]] = []
    last_snap_s = -999
    max_s = 0

    for e in evts:
        s = e.second
        max_s = max(max_s, s)
        n = e.name

        if n == "UnitBornEvent" and e.control_pid in (1, 2):
            name = e.unit_type_name
            if name.lower() in UNIT_VALUE_BY_NAME and name.lower() not in FREE_SUMMONS:
                unit_info[e.unit_id] = (e.control_pid, name, True)
                live_army[e.control_pid][name] += 1
        elif n == "UnitInitEvent" and e.control_pid in (1, 2):
            name = e.unit_type_name
            if e.control_pid == my_pid:
                if name == "Nexus":
                    nexus_count += 1
                    milestones.setdefault(f"nexus_{nexus_count + 1}", s)
                elif name in ("CyberneticsCore", "RoboticsFacility", "RoboticsBay", "TwilightCouncil", "Stargate"):
                    milestones.setdefault(name.lower(), s)
            if name.lower() in UNIT_VALUE_BY_NAME and name.lower() not in FREE_SUMMONS:
                unit_info[e.unit_id] = (e.control_pid, name, False)
        elif n == "UnitDoneEvent":
            info = unit_info.get(e.unit_id)
            if info is not None and not info[2]:
                pid, name, _ = info
                unit_info[e.unit_id] = (pid, name, True)
                live_army[pid][name] += 1
        elif n == "UnitDiedEvent":
            info = unit_info.pop(e.unit_id, None)
            if info is not None:
                pid, name, counted = info
                if counted and live_army[pid][name] > 0:
                    live_army[pid][name] -= 1
                val = _unit_val(name)
                if val > 0:
                    death_events.append((s, pid, name, val))
        elif n == "PlayerStatsEvent" and e.pid == my_pid:
            if 180 <= s <= 720:
                unspent_m.append(float(e.minerals_current))
                unspent_g.append(float(e.vespene_current))
                income_rates.append(float(e.minerals_collection_rate + e.vespene_collection_rate))
            for mark in (240, 360, 480, 600):
                if abs(s - mark) <= 10 and mark not in workers_at:
                    workers_at[mark] = e.workers_active_count

        if s - last_snap_s >= 5:
            army_snapshots.append((s, Counter(live_army[my_pid]), Counter(live_army[3 - my_pid])))
            last_snap_s = s

    # Segment real battles: bursts of combat deaths separated by <= 15s (max 45s per battle) with >= 750 total value lost
    battles: list[dict] = []
    if death_events:
        burst = [death_events[0]]
        for ev in death_events[1:]:
            if ev[0] - burst[-1][0] <= 15 and ev[0] - burst[0][0] <= 45:
                burst.append(ev)
            else:
                battles.append(_score_battle(burst, army_snapshots, my_pid))
                burst = [ev]
        battles.append(_score_battle(burst, army_snapshots, my_pid))
    valid_battles = [b for b in battles if b is not None]

    avg_m = sum(unspent_m) / len(unspent_m) if unspent_m else 0.0
    avg_g = sum(unspent_g) / len(unspent_g) if unspent_g else 0.0
    avg_inc = sum(income_rates) / len(income_rates) if income_rates else 0.0

    return {
        "file": os.path.basename(path),
        "duration_s": max_s,
        "milestones": milestones,
        "workers_at": workers_at,
        "avg_unspent_m": round(avg_m, 1),
        "avg_unspent_g": round(avg_g, 1),
        "sq": round(_spending_quotient(avg_m + avg_g, avg_inc), 1),
        "battles": valid_battles,
    }


def _score_battle(burst: list[tuple[int, int, str, float]], snapshots, my_pid: int) -> dict | None:
    start_s = burst[0][0]
    us_lost = sum(v for _, pid, _, v in burst if pid == my_pid)
    opp_lost = sum(v for _, pid, _, v in burst if pid != my_pid)
    if us_lost + opp_lost < 750.0 or min(us_lost, opp_lost) < 100.0:
        return None
    # Find pre-fight army snapshot right before battle start
    pre_snap = None
    for snap_s, us_c, opp_c in snapshots:
        if snap_s <= start_s:
            pre_snap = (us_c, opp_c)
        else:
            break
    if pre_snap is None:
        return None
    has_siege = any(k.lower() in {"siegetanksieged", "siegetank", "liberatorag"} and v > 0 for k, v in pre_snap[1].items())
    est = estimate_battle(pre_snap[0], pre_snap[1], in_siege_zone=has_siege)
    actual_win = 1.0 if opp_lost >= us_lost else 0.0
    pred_win = 1.0 if est.win_prob >= 0.5 else 0.0
    return {
        "t": start_s,
        "us_lost": round(us_lost),
        "opp_lost": round(opp_lost),
        "actual_win": actual_win,
        "pred_prob": est.win_prob,
        "correct": int(pred_win == actual_win),
        "brier": (est.win_prob - actual_win) ** 2,
    }


def audit_telemetry(paths: list[str]) -> None:
    """Summarize Pillar 1/2/3/4 metrics from opt-in JSONL telemetry logs."""
    import json

    print(f"Auditing {len(paths)} telemetry log(s)...\n")
    print(f"{'Log':<44} {'Ticks':>5} {'MaxT':>5} {'AvgConf':>7} {'VisRatio':>8} {'PlanSw':>6} {'EndPlan':<22}")
    print("-" * 105)
    for p in paths:
        rows = []
        with open(p, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    rows.append(json.loads(line))
        if not rows:
            continue
        max_t = int(rows[-1]["t"])
        confs = [r["assessment"]["confidence"] for r in rows]
        vis_ratios = [
            min(1.0, max(r["intel"]["enemy_army_val"], r["intel"].get("remembered_army_val", 0.0)) / max(200.0, r["assessment"]["est_army_val"]))
            for r in rows
            if r["t"] >= 180.0
        ]
        plan_ids = [r["plan"]["id"] for r in rows]
        switches = sum(1 for a, b in zip(plan_ids, plan_ids[1:]) if a != b)
        avg_conf = sum(confs) / len(confs)
        avg_vis = sum(vis_ratios) / len(vis_ratios) if vis_ratios else 0.0
        print(
            f"{os.path.basename(p)[:43]:<44} {len(rows):>5} {max_t//60:2d}:{max_t%60:02d} "
            f"{avg_conf:7.2f} {avg_vis:8.2f} {switches:>6} {plan_ids[-1]:<22}"
        )


TOWN_HALL_NAMES = {
    "Nexus", "CommandCenter", "OrbitalCommand", "PlanetaryFortress",
    "Hatchery", "Lair", "Hive",
}
TECH_BRANCH_BUILDINGS = {"RoboticsBay", "TemplarArchive", "Stargate"}


def extract_ground_truth_timeline(path: str, my_pid: int = 1) -> dict:
    """Extract real-time (gameloop / 22.4) ground-truth snapshots for joint telemetry scoring."""
    arc = mpyq.MPQArchive(path)
    evts = TrackerEventsReader()(arc.read_file("replay.tracker.events"), _FakeReplay())
    opp_pid = 3 - my_pid

    unit_info: dict[int, tuple[int, str, bool]] = {}
    live_army: dict[int, Counter] = {1: Counter(), 2: Counter()}
    live_bases: dict[int, int] = {1: 0, 2: 0}
    opp_workers_series: list[tuple[float, int]] = []
    my_tech_branches: set[str] = set()
    timeline: list[tuple[float, Counter, Counter, int]] = []  # (real_t, my_army, opp_army, opp_bases)
    last_t = -999.0

    for e in evts:
        real_t = float(e.frame) / 22.4
        n = e.name
        if n == "UnitBornEvent" and e.control_pid in (1, 2):
            name = e.unit_type_name
            if name in TOWN_HALL_NAMES:
                unit_info[e.unit_id] = (e.control_pid, name, True)
                live_bases[e.control_pid] += 1
            elif name.lower() in UNIT_VALUE_BY_NAME and name.lower() not in FREE_SUMMONS:
                unit_info[e.unit_id] = (e.control_pid, name, True)
                live_army[e.control_pid][name] += 1
        elif n == "UnitInitEvent" and e.control_pid in (1, 2):
            name = e.unit_type_name
            if e.control_pid == my_pid and name in TECH_BRANCH_BUILDINGS:
                my_tech_branches.add(name)
            if name in TOWN_HALL_NAMES:
                unit_info[e.unit_id] = (e.control_pid, name, False)
            elif name.lower() in UNIT_VALUE_BY_NAME and name.lower() not in FREE_SUMMONS:
                unit_info[e.unit_id] = (e.control_pid, name, False)
        elif n == "UnitDoneEvent":
            info = unit_info.get(e.unit_id)
            if info is not None and not info[2]:
                pid, name, _ = info
                unit_info[e.unit_id] = (pid, name, True)
                if name in TOWN_HALL_NAMES:
                    live_bases[pid] += 1
                else:
                    live_army[pid][name] += 1
        elif n == "UnitDiedEvent":
            info = unit_info.pop(e.unit_id, None)
            if info is not None:
                pid, name, counted = info
                if counted:
                    if name in TOWN_HALL_NAMES and live_bases[pid] > 0:
                        live_bases[pid] -= 1
                    elif live_army[pid][name] > 0:
                        live_army[pid][name] -= 1
        elif n == "PlayerStatsEvent" and e.pid == opp_pid:
            opp_workers_series.append((real_t, int(e.workers_active_count)))

        if real_t - last_t >= 5.0:
            timeline.append((real_t, Counter(live_army[my_pid]), Counter(live_army[opp_pid]), live_bases[opp_pid]))
            last_t = real_t

    return {
        "timeline": timeline,
        "opp_workers": opp_workers_series,
        "my_tech_branches": sorted(my_tech_branches),
    }


def _nearest(series: list, target_t: float):
    if not series:
        return None
    best = series[0]
    best_d = abs(series[0][0] - target_t)
    for item in series[1:]:
        d = abs(item[0] - target_t)
        if d < best_d:
            best, best_d = item, d
        elif item[0] > target_t:
            break
    return best


def evaluate_pair(replay_path: str, telemetry_path: str, my_pid: int = 1) -> dict:
    """Join a .SC2Replay with its telemetry JSONL to score all 5 pillars against ground truth."""
    import json

    rep = evaluate_replay(replay_path, my_pid=my_pid)
    gt = extract_ground_truth_timeline(replay_path, my_pid=my_pid)
    with open(telemetry_path, encoding="utf-8") as f:
        rows = [json.loads(line) for line in f if line.strip()]

    base_errs: list[float] = []
    vis_ratios: list[float] = []
    est_base_errs: list[float] = []
    est_worker_errs: list[float] = []
    est_army_errs: list[float] = []
    comp_l1_errs: list[float] = []

    for r in rows:
        t = float(r["t"])
        if t < 60.0:
            continue
        snap = _nearest(gt["timeline"], t)
        if snap is None:
            continue
        _, my_army, opp_army, true_opp_bases = snap
        true_opp_val = sum(_unit_val(u) * c for u, c in opp_army.items())
        seen_bases = float(r["intel"]["seen_bases"])
        base_errs.append(abs(seen_bases - true_opp_bases))

        if t >= 180.0 and true_opp_val >= 200.0:
            known_val = max(float(r["intel"]["enemy_army_val"]), float(r["intel"].get("remembered_army_val", 0.0)))
            vis_ratios.append(min(1.0, known_val / true_opp_val))

        a = r["assessment"]
        est_base_errs.append(abs(float(a["est_bases"]) - true_opp_bases))
        est_army_errs.append(abs(float(a["est_army_val"]) - true_opp_val))
        wk = _nearest(gt["opp_workers"], t)
        if wk is not None:
            est_worker_errs.append(abs(float(a["est_workers"]) - wk[1]))

        # Pillar 4 composition L1 error against active plan.comp (combat units only; exclude static defense)
        _STATIC_DEF = {
            "PHOTONCANNON", "SHIELDBATTERY", "BUNKER", "PLANETARYFORTRESS",
            "SPINECRAWLER", "SPORECRAWLER", "MISSILETURRET",
        }
        plan_comp = r["plan"].get("comp", {})
        if t >= 240.0 and plan_comp:
            my_val_by_u: dict[str, float] = {}
            total_my_val = 0.0
            for u, c in my_army.items():
                k = u.upper()
                if k in _STATIC_DEF:
                    continue
                v = _unit_val(u) * c
                if v > 0:
                    my_val_by_u[k] = my_val_by_u.get(k, 0.0) + v
                    total_my_val += v
            if total_my_val >= 500.0:
                keys = set(plan_comp.keys()) | set(my_val_by_u.keys())
                l1 = sum(abs(my_val_by_u.get(k, 0.0) / total_my_val - float(plan_comp.get(k, 0.0))) for k in keys)
                comp_l1_errs.append(l1)

    plan_ids = [r["plan"]["id"] for r in rows]
    switches = sum(1 for a, b in zip(plan_ids, plan_ids[1:]) if a != b)
    max_t = float(rows[-1]["t"]) if rows else 1.0
    battles = rep["battles"]
    bad_engages = sum(1 for b in battles if b["pred_prob"] < 0.35)

    def _avg(xs: list[float]) -> float:
        return round(sum(xs) / len(xs), 3) if xs else 0.0

    return {
        "p1_base_count_mae": _avg(base_errs),
        "p1_army_vis_ratio": _avg(vis_ratios),
        "p2_est_bases_mae": _avg(est_base_errs),
        "p2_est_workers_mae": round(sum(est_worker_errs) / len(est_worker_errs), 1) if est_worker_errs else 0.0,
        "p2_est_army_mae": round(sum(est_army_errs) / len(est_army_errs), 1) if est_army_errs else 0.0,
        "p3_plan_switches": switches,
        "p3_switches_per_5m": round(switches / max(0.5, max_t / 300.0), 2),
        "p3_tech_branches": gt["my_tech_branches"],
        "p4_sq": rep["sq"],
        "p4_avg_unspent_m": rep["avg_unspent_m"],
        "p4_avg_unspent_g": rep["avg_unspent_g"],
        "p4_comp_l1_error": _avg(comp_l1_errs),
        "p5_battles": len(battles),
        "p5_win_acc": round(100.0 * sum(b["correct"] for b in battles) / len(battles), 1) if battles else 0.0,
        "p5_brier": _avg([b["brier"] for b in battles]),
        "p5_bad_engage_rate": round(bad_engages / len(battles), 3) if battles else 0.0,
    }


def _grade(val: float, good: float, ok: float, *, higher_is_better: bool = False) -> str:
    if higher_is_better:
        return "GOOD" if val >= good else ("OK" if val >= ok else "BAD")
    return "GOOD" if val <= good else ("OK" if val <= ok else "BAD")


def main() -> None:
    ap = argparse.ArgumentParser(description="Offline 5-Pillar Replay & Telemetry Evaluator")
    ap.add_argument("--replays", nargs="*", help="Explicit replay paths")
    ap.add_argument("--telemetry", nargs="*", help="Telemetry JSONL paths to audit")
    ap.add_argument("--pair", nargs=2, metavar=("REPLAY", "TELEMETRY"), help="Joint ground-truth 5-pillar score")
    ap.add_argument("--limit", type=int, default=12, help="Most recent N replays from archon/replays/versus/")
    args = ap.parse_args()

    if args.pair:
        m = evaluate_pair(args.pair[0], args.pair[1])
        tb_n = len(m["p3_tech_branches"])
        print("=== 5-Pillar Joint Ground-Truth Scorecard ===")
        print(
            f"  P1 Intel      : base_count_mae={m['p1_base_count_mae']:.2f} [{_grade(m['p1_base_count_mae'], 0.5, 1.0)} <=0.5]  "
            f"army_vis={m['p1_army_vis_ratio']:.2f} [{_grade(m['p1_army_vis_ratio'], 0.70, 0.50, higher_is_better=True)} >=0.70]"
        )
        print(
            f"  P2 Assessment : est_bases_mae={m['p2_est_bases_mae']:.2f} [{_grade(m['p2_est_bases_mae'], 0.5, 1.0)}]  "
            f"est_workers_mae={m['p2_est_workers_mae']:.1f} [{_grade(m['p2_est_workers_mae'], 6.0, 12.0)}]  "
            f"est_army_mae={m['p2_est_army_mae']:.0f} [{_grade(m['p2_est_army_mae'], 600.0, 1200.0)}]"
        )
        print(
            f"  P3 Planner    : switches={m['p3_plan_switches']} ({m['p3_switches_per_5m']}/5m [{_grade(m['p3_switches_per_5m'], 1.0, 2.0)} <=1.0])  "
            f"tech_branches={tb_n} {m['p3_tech_branches']} [{_grade(float(tb_n), 2.0, 2.0)} <=2]"
        )
        print(
            f"  P4 Execution  : SQ={m['p4_sq']:.1f} [{_grade(m['p4_sq'], 130.0, 100.0, higher_is_better=True)} >=130]  "
            f"AvgM={m['p4_avg_unspent_m']:.0f}  AvgG={m['p4_avg_unspent_g']:.0f}  "
            f"comp_l1={m['p4_comp_l1_error']:.2f} [{_grade(m['p4_comp_l1_error'], 0.45, 0.75)} <=0.45]"
        )
        print(
            f"  P5 BattleEval : battles={m['p5_battles']}  "
            f"win_acc={m['p5_win_acc']:.1f}% [{_grade(m['p5_win_acc'], 75.0, 60.0, higher_is_better=True)} >=75%]  "
            f"brier={m['p5_brier']:.3f} [{_grade(m['p5_brier'], 0.16, 0.22)} <=0.16]  "
            f"bad_engage={m['p5_bad_engage_rate']:.2f} [{_grade(m['p5_bad_engage_rate'], 0.20, 0.35)} <=0.20]"
        )
        return

    if args.telemetry:
        audit_telemetry(args.telemetry)
        return

    paths = args.replays or sorted(
        glob.glob(str(ARCHON_DIR / "replays" / "versus" / "*.SC2Replay")),
        key=os.path.getmtime,
    )[-args.limit :]

    if not paths:
        print("No replays found.")
        return

    print(f"Evaluating {len(paths)} replay(s)...\n")
    print(f"{'Replay':<48} {'Dur':>5} {'SQ':>5} {'AvgM':>5} {'AvgG':>5} {'Nat':>5} {'3rd':>5} {'6mW':>4} {'8mW':>4} {'Bt':>3}")
    print("-" * 98)

    all_battles: list[dict] = []
    for p in paths:
        try:
            r = evaluate_replay(p)
        except Exception as exc:
            print(f"SKIP {os.path.basename(p)}: {exc}")
            continue
        ms = r["milestones"]
        nat = f"{ms['nexus_2']//60}:{ms['nexus_2']%60:02d}" if "nexus_2" in ms else "-"
        third = f"{ms['nexus_3']//60}:{ms['nexus_3']%60:02d}" if "nexus_3" in ms else "-"
        w6 = str(r["workers_at"].get(360, "-"))
        w8 = str(r["workers_at"].get(480, "-"))
        all_battles.extend(r["battles"])
        print(
            f"{r['file'][:47]:<48} {r['duration_s']//60:2d}:{r['duration_s']%60:02d} "
            f"{r['sq']:5.1f} {r['avg_unspent_m']:5.0f} {r['avg_unspent_g']:5.0f} "
            f"{nat:>5} {third:>5} {w6:>4} {w8:>4} {len(r['battles']):>3}"
        )

    if all_battles:
        acc = 100.0 * sum(b["correct"] for b in all_battles) / len(all_battles)
        brier = sum(b["brier"] for b in all_battles) / len(all_battles)
        print(f"\n=== Pillar 5: Battle Estimator Calibration ({len(all_battles)} real engagements) ===")
        print(f"  Win-Prediction Accuracy : {acc:.1f}% ({sum(b['correct'] for b in all_battles)}/{len(all_battles)})")
        print(f"  Brier Score (lower=best): {brier:.3f}")


if __name__ == "__main__":
    main()
