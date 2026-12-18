#!/usr/bin/env python3
"""Offline Shadow Decision Diff Gate for ArchonBot (Tier 0, <3 seconds).

Replays recorded telemetry traces (`MacroSnapshot + EnemyRead + OpponentAssessment`)
from real gauntlet games through the current `StrategyPlanner` and `allocate_production`
without launching SC2. Use it before any multi-hour gauntlet to see *exact* timestamps,
matchups, and fields where a PR changes strategic or allocator decisions.

Examples:
    # 1. Save a baseline decision trace on main (v2.29):
    python archon/eval/shadow_diff.py \
        --manifest archon/results/gauntlet_v229_full18/gauntlet_v229_full18.jsonl \
        --save-baseline /tmp/v229_shadow_baseline.json

    # 2. On a feature branch, diff candidate decisions vs baseline (fail if any t<480s diff):
    python archon/eval/shadow_diff.py \
        --manifest archon/results/gauntlet_v229_full18/gauntlet_v229_full18.jsonl \
        --compare /tmp/v229_shadow_baseline.json \
        --max-early-diffs 0
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
ARCHON_DIR = REPO_ROOT / "archon"
if str(ARCHON_DIR) not in sys.path:
    sys.path.insert(0, str(ARCHON_DIR))

from sc2.ids.unit_typeid import UnitTypeId as UnitID  # noqa: E402

from bot.allocator import ProductionState, allocate_production  # noqa: E402
from bot.assessment import assess_opponent  # noqa: E402
from bot.strategy import StrategyPlanner  # noqa: E402
from bot.types import EnemyRead, MacroSnapshot, ThreatProfile  # noqa: E402

_RACE_MAP = {
    "T": "Terran",
    "P": "Protoss",
    "Z": "Zerg",
    "R": "Random",
    "Terran": "Terran",
    "Protoss": "Protoss",
    "Zerg": "Zerg",
    "Random": "Random",
}


def _parse_supply(val: Any) -> tuple[int, int]:
    if isinstance(val, str) and "/" in val:
        a, b = val.split("/", 1)
        return int(float(a)), int(float(b))
    return 12, 15


def _infer_race(record: dict[str, Any], meta_race: str, telem_path: Path) -> str:
    rec_race = record.get("intel", {}).get("race")
    if rec_race in _RACE_MAP:
        return _RACE_MAP[rec_race]
    if meta_race in _RACE_MAP:
        return _RACE_MAP[meta_race]
    name = telem_path.name
    for full in ("Terran", "Protoss", "Zerg", "Random"):
        if f"_{full}_" in name:
            return full
    return "Unknown"


def reconstruct_state(
    record: dict[str, Any],
    *,
    meta_race: str = "Unknown",
    telem_path: Path | None = None,
) -> tuple[MacroSnapshot, EnemyRead]:
    """Reconstruct frozen MacroSnapshot and EnemyRead from a telemetry JSONL record.

    Supports both full enriched telemetry (v2.30+) and legacy v2.29 telemetry.
    """
    t = float(record.get("t", 0.0))
    s = record.get("snap", {})
    i = record.get("intel", {})
    th = i.get("threat", {})
    flags = i.get("flags", {})

    sup_used, sup_cap = _parse_supply(s.get("supply", "12/15"))
    gates = int(s.get("gates", 0))
    robos = int(s.get("robos", 0))
    sgs = int(s.get("sgs", 0))
    bases = int(s.get("bases", 1))
    workers = int(s.get("w", 12))

    has_cyber = bool(s["has_cyber"]) if "has_cyber" in s else (t >= 120.0 or gates >= 1)
    has_twilight = bool(s["has_twilight"]) if "has_twilight" in s else (t >= 270.0 and bases >= 2)
    has_robo_bay = bool(s["has_robo_bay"]) if "has_robo_bay" in s else (robos >= 1 and t >= 360.0)
    has_templar = bool(s["has_templar"]) if "has_templar" in s else (t >= 420.0 and bases >= 3)
    forges = int(s["forges"]) if "forges" in s else (1 if t >= 360.0 else 0)
    fleet_beacons = int(s["fleet_beacons"]) if "fleet_beacons" in s else (1 if sgs >= 2 and t >= 600.0 else 0)
    opening_complete = bool(s["opening_complete"]) if "opening_complete" in s else (t >= 165.0)

    snap = MacroSnapshot(
        time=t,
        minerals=int(s.get("m", 0)),
        vespene=int(s.get("g", 0)),
        supply_used=sup_used,
        supply_cap=sup_cap,
        supply_left=max(0, sup_cap - sup_used),
        workers=workers,
        bases=bases,
        pending_bases=int(s.get("pending_bases", 0)),
        gateways=gates,
        robos=robos,
        stargates=sgs,
        forges=forges,
        has_cyber=has_cyber,
        has_twilight=has_twilight,
        has_robo_bay=has_robo_bay,
        has_templar=has_templar,
        army_value=float(s.get("army_val", 0.0)),
        army_supply=float(s.get("army_sup", 0.0)),
        opening_complete=opening_complete,
        unit_counts={},
        fleet_beacons=fleet_beacons,
    )

    race = _infer_race(record, meta_race, telem_path or Path(""))
    threat = ThreatProfile(
        light_ground=float(th.get("lg", 0.0)),
        armored_ground=float(th.get("ag", 0.0)),
        light_air=float(th.get("la", 0.0)),
        armored_air=float(th.get("aa", 0.0)),
        long_range_siege=float(th.get("siege", 0.0)),
    )
    e_val = float(i.get("enemy_army_val", 0.0))
    air_share = min(1.0, threat.air_share)
    intel = EnemyRead(
        race=race,
        seen_bases=int(i.get("seen_bases", 1)),
        seen_early_aggression=bool(flags.get("early_aggro", float(i.get("home_threat", 0.0)) >= 400.0 and t < 270.0)),
        seen_air_combat=bool(flags.get("air_combat", air_share >= 0.15)),
        seen_mass_air=bool(flags.get("mass_air", air_share >= 0.45)),
        seen_cloak_or_burrow=bool(flags.get("cloak", False)),
        seen_siege_tanks=bool(flags.get("siege", threat.long_range_siege >= 0.20)),
        seen_bio=bool(flags.get("bio", race == "Terran" and threat.light_ground >= 0.30)),
        seen_mech=bool(flags.get("mech", race == "Terran" and threat.armored_ground >= 0.35)),
        seen_splash=bool(flags.get("splash", threat.long_range_siege >= 0.20)),
        enemy_army_value=e_val,
        enemy_air_value=e_val * air_share,
        enemy_ground_value=e_val * (1.0 - air_share),
        home_threat_value=float(i.get("home_threat", 0.0)),
        lethal_home_threat=bool(i.get("lethal", False)),
        seen_greater_spire_or_broodlord=bool(flags.get("broodlord", False)),
        seen_lurker=bool(flags.get("lurker", False)),
        seen_mass_roach=bool(flags.get("mass_roach", race == "Zerg" and threat.armored_ground >= 0.45)),
        seen_one_base_allin=bool(flags.get("one_base_allin", False)),
        seen_ling_flood=bool(flags.get("ling_flood", False)),
        seen_tempest=bool(flags.get("tempest", False)),
        seen_capital_air=bool(flags.get("capital_air", threat.armored_air >= 0.35)),
        threat=threat,
        remembered_army_value=float(i.get("remembered_army_val", e_val)),
    )
    return snap, intel


def _build_prod_state(snap: MacroSnapshot) -> ProductionState:
    ready_tech: set[UnitID] = set()
    if snap.has_cyber:
        ready_tech.add(UnitID.CYBERNETICSCORE)
    if snap.has_twilight:
        ready_tech.add(UnitID.TWILIGHTCOUNCIL)
    if snap.has_robo_bay:
        ready_tech.add(UnitID.ROBOTICSBAY)
    if snap.has_templar:
        ready_tech.add(UnitID.TEMPLARARCHIVE)
    if snap.fleet_beacons > 0:
        ready_tech.add(UnitID.FLEETBEACON)
    prod_count = snap.gateways + snap.robos + snap.stargates
    supply_buf = max(6, min(18, 4 + prod_count))
    return ProductionState(
        minerals=snap.minerals,
        vespene=snap.vespene,
        supply_left=snap.supply_left,
        idle_robos=min(1, snap.robos),
        idle_stargates=min(1, snap.stargates),
        idle_gates=min(2, snap.gateways),
        total_gates=snap.gateways,
        pending_gates=0,
        total_bases=snap.bases + snap.pending_bases,
        workers=snap.workers,
        unit_counts=dict(snap.unit_counts),
        ready_tech=frozenset(ready_tech),
        want_supply=snap.supply_cap < 200 and snap.supply_left <= supply_buf,
        want_observer_now=False,
        total_robos=snap.robos,
        total_stargates=snap.stargates,
        has_cyber=snap.has_cyber,
        has_ready_gate=snap.gateways > 0,
        existing_batteries=1 if snap.bases >= 2 else 0,
    )


def evaluate_telemetry_game(
    telem_path: Path,
    *,
    game_id: str,
    race: str = "Unknown",
) -> list[dict[str, Any]]:
    """Run StrategyPlanner + ProductionAllocator over one telemetry JSONL file."""
    planner = StrategyPlanner()
    out: list[dict[str, Any]] = []
    with open(telem_path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            snap, intel = reconstruct_state(rec, meta_race=race, telem_path=telem_path)
            assessment = assess_opponent(intel, snap.time)
            plan = planner.step(snap, intel, assessment)
            alloc = allocate_production(_build_prod_state(snap), plan)
            out.append(
                {
                    "game": game_id,
                    "race": intel.race,
                    "t": round(snap.time, 1),
                    "plan_id": plan.plan_id,
                    "posture": plan.posture.value,
                    "target_bases": plan.target_bases,
                    "allow_expand": plan.allow_expand,
                    "target_gates": plan.target_gateways,
                    "target_robos": plan.target_robos,
                    "target_sgs": plan.target_stargates,
                    "want_twilight": plan.want_twilight,
                    "want_robo_bay": plan.want_robo_bay,
                    "want_templar": plan.want_templar_archive,
                    "want_fleet_beacon": plan.want_fleet_beacon,
                    "freeze_gas": plan.freeze_gas_and_tech,
                    "upgrades": [u.name for u in plan.upgrades],
                    "comp": {u.name: round(w, 2) for u, w in sorted(plan.composition.items(), key=lambda kv: kv[0].name)},
                    "alloc_expand": alloc.allow_expand,
                    "alloc_sec_tech": alloc.allow_secondary_tech,
                    "alloc_gw": [u.name for u in alloc.train_gateway],
                    "alloc_robo": [u.name for u in alloc.train_robo],
                    "alloc_sg": [u.name for u in alloc.train_stargate],
                }
            )
    return out


def load_manifest_games(manifest_path: Path) -> list[tuple[str, str, Path]]:
    """Load (game_id, race, telemetry_path) entries from a gauntlet .jsonl manifest."""
    games: list[tuple[str, str, Path]] = []
    with open(manifest_path, encoding="utf-8") as fh:
        for idx, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            tel = row.get("telemetry", "")
            if tel and Path(tel).exists():
                gid = f"{idx:02d}_{row.get('opponent', 'opp')}_{row.get('map', 'map')}"
                games.append((gid, row.get("race", "Unknown"), Path(tel)))
    return games


def evaluate_corpus(manifest_path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for gid, race, tpath in load_manifest_games(manifest_path):
        rows.extend(evaluate_telemetry_game(tpath, game_id=gid, race=race))
    return rows


_DIFF_FIELDS = (
    "plan_id",
    "posture",
    "target_bases",
    "allow_expand",
    "target_gates",
    "target_robos",
    "target_sgs",
    "want_twilight",
    "want_robo_bay",
    "want_templar",
    "want_fleet_beacon",
    "freeze_gas",
    "upgrades",
    "comp",
    "alloc_expand",
    "alloc_sec_tech",
    "alloc_gw",
    "alloc_robo",
    "alloc_sg",
)


def compare_traces(
    baseline: list[dict[str, Any]],
    candidate: list[dict[str, Any]],
    *,
    early_cutoff_s: float = 480.0,
) -> dict[str, Any]:
    """Compare baseline and candidate decision traces snapshot-by-snapshot."""
    base_map = {(r["game"], r["t"]): r for r in baseline}
    cand_map = {(r["game"], r["t"]): r for r in candidate}
    common_keys = sorted(set(base_map) & set(cand_map))

    by_field: Counter[str] = Counter()
    by_race: Counter[str] = Counter()
    early_diffs = 0
    late_diffs = 0
    changed_snaps = 0
    examples: list[str] = []

    for key in common_keys:
        b = base_map[key]
        c = cand_map[key]
        diffs = [f for f in _DIFF_FIELDS if b.get(f) != c.get(f)]
        if not diffs:
            continue
        changed_snaps += 1
        t = float(b["t"])
        if t < early_cutoff_s:
            early_diffs += 1
        else:
            late_diffs += 1
        by_race[b["race"]] += 1
        for f in diffs:
            by_field[f] += 1
        if len(examples) < 15:
            detail = ", ".join(f"{f}: {b.get(f)} -> {c.get(f)}" for f in diffs[:3])
            examples.append(f"  [{b['game']} @ {t:5.1f}s ({b['race']})] {detail}")

    return {
        "total_snapshots": len(common_keys),
        "changed_snapshots": changed_snaps,
        "early_diffs": early_diffs,
        "late_diffs": late_diffs,
        "early_cutoff_s": early_cutoff_s,
        "by_race": dict(by_race),
        "by_field": dict(by_field.most_common()),
        "examples": examples,
    }


def format_diff_report(summary: dict[str, Any]) -> str:
    total = summary["total_snapshots"]
    changed = summary["changed_snapshots"]
    pct = 100.0 * changed / max(1, total)
    lines = [
        "=== ARCHON OFFLINE SHADOW DIFF REPORT ===",
        f"Snapshots evaluated : {total}",
        f"Changed snapshots   : {changed} ({pct:.1f}%)  [early <{summary['early_cutoff_s']:.0f}s: {summary['early_diffs']}, late >= {summary['early_cutoff_s']:.0f}s: {summary['late_diffs']}]",
    ]
    if summary["by_race"]:
        race_str = ", ".join(f"{k}={v}" for k, v in sorted(summary["by_race"].items()))
        lines.append(f"Diffs by race       : {race_str}")
    if summary["by_field"]:
        field_str = ", ".join(f"{k}={v}" for k, v in list(summary["by_field"].items())[:8])
        lines.append(f"Diffs by field      : {field_str}")
    if summary["examples"]:
        lines.append("Sample diffs:")
        lines.extend(summary["examples"])
    else:
        lines.append("Sample diffs: NONE (100% identical to baseline)")
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description="ArchonBot 3-second offline shadow decision diff gate.")
    ap.add_argument("--manifest", required=True, help="Path to gauntlet .jsonl manifest containing telemetry paths.")
    ap.add_argument("--save-baseline", help="Save baseline decision trace JSON to this path.")
    ap.add_argument("--compare", help="Compare current working tree against saved baseline JSON.")
    ap.add_argument("--early-cutoff", type=float, default=480.0, help="Early/late split timestamp in seconds (default: 480).")
    ap.add_argument("--max-early-diffs", type=int, default=None, help="Fail (exit 1) if early diffs exceed this count.")
    args = ap.parse_args()

    manifest = Path(args.manifest)
    trace = evaluate_corpus(manifest)
    if args.save_baseline:
        out_p = Path(args.save_baseline)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(trace), encoding="utf-8")
        print(f"Saved {len(trace)} shadow decision snapshots to {out_p}")
        return

    if args.compare:
        baseline = json.loads(Path(args.compare).read_text(encoding="utf-8"))
        summary = compare_traces(baseline, trace, early_cutoff_s=args.early_cutoff)
        print(format_diff_report(summary))
        if args.max_early_diffs is not None and summary["early_diffs"] > args.max_early_diffs:
            print(f"GATE FAIL: early_diffs={summary['early_diffs']} > max_early_diffs={args.max_early_diffs}")
            sys.exit(1)
        return

    print(f"Evaluated {len(trace)} snapshots across {len(load_manifest_games(manifest))} games.")


if __name__ == "__main__":
    main()
