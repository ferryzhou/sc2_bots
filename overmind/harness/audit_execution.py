"""Offline Macro Order Feasibility & Execution Compliance Auditor.

Separates Policy errors (infeasible / contradictory / missing counter orders)
from Executor errors (tech starvation lag, base/mix tracking error, supply block)
using recorded trajectory `.jsonl` files (and optional `.SC2Replay` timelines).

Usage:
    python3 -m overmind.harness.audit_execution --last 5
    python3 -m overmind.harness.audit_execution --traj overmind/data/trajectories/<id>.jsonl
"""

from __future__ import annotations

import argparse
import glob
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from overmind.bot.rl_schema import (
    Posture,
    STATE_FEATURES,
    TechTarget,
    decode_target_bases,
    decode_target_gas,
)

# Exact state feature indices from rl_schema.STATE_FEATURES
IDX = {name: i for i, name in enumerate(STATE_FEATURES)}

# SC2 build durations (game seconds) to infer INIT time from `has_<tech>` ready flags
TECH_SPECS: dict[str, dict[str, Any]] = {
    "RoachWarren": {
        "flag": "has_roach_warren",
        "prereq": "has_pool",
        "mix_idx": 1,
        "mix_thresh": 0.18,
        "build_sec": 39.0,
        "minerals": 150,
        "vespene": 0,
    },
    "BanelingNest": {
        "flag": "has_bane_nest",
        "prereq": "has_pool",
        "mix_idx": 0,
        "mix_thresh": 0.38,
        "build_sec": 43.0,
        "minerals": 100,
        "vespene": 50,
    },
    "HydraliskDen": {
        "flag": "has_hydra_den",
        "prereq": "has_lair",
        "mix_idx": 2,
        "mix_thresh": 0.12,
        "build_sec": 29.0,
        "minerals": 100,
        "vespene": 100,
    },
    "Spire": {
        "flag": "has_spire",
        "prereq": "has_lair",
        "mix_idx": 3,
        "mix_thresh": 0.15,
        "build_sec": 71.0,
        "minerals": 200,
        "vespene": 200,
    },
}


@dataclass
class TechLagReport:
    name: str
    t_first_req: float | None = None
    t_est_init: float | None = None
    t_ready: float | None = None
    req_steps: int = 0
    lag_sec: float | None = None
    starved: bool = False


@dataclass
class TrajectoryAudit:
    file_name: str
    enemy_race: str
    result: str
    policy_version: str
    num_steps: int
    duration_sec: float
    # Policy feasibility counters
    infeasible_steps: dict[str, int] = field(default_factory=dict)
    # Executor tracking metrics
    tech_lags: dict[str, TechLagReport] = field(default_factory=dict)
    base_mae: float = 0.0
    expand_starve_steps: int = 0
    raw_mix_l1: float = 0.0
    feasible_mix_l1: float = 0.0
    supply_block_frac: float = 0.0
    mean_float_minerals: float = 0.0
    mean_float_vespene: float = 0.0
    lair_est_init_sec: float | None = None


def _decode_step(st: dict[str, Any]) -> dict[str, Any]:
    s = st["s"]
    t = float(st.get("t", s[IDX["game_time_norm"]] * 900.0))
    umix = st.get("umix")
    if umix is None or len(umix) != 4:
        umix = [0.35, 0.45, 0.15, 0.05]
    return {
        "t": t,
        "workers": s[IDX["workers_norm"]] * 85.0,
        "bases": round(s[IDX["bases_norm"]] * 6.0),
        "minerals": s[IDX["minerals_norm"]] * 2000.0,
        "vespene": s[IDX["vespene_norm"]] * 1500.0,
        "supply_used": s[IDX["supply_used_norm"]] * 200.0,
        "supply_free": s[IDX["supply_free_norm"]] * 24.0,
        "has_pool": s[IDX["has_pool"]] >= 0.5,
        "has_lair": s[IDX["has_lair"]] >= 0.5,
        "has_roach_warren": s[IDX["has_roach_warren"]] >= 0.5,
        "has_bane_nest": s[IDX["has_bane_nest"]] >= 0.5,
        "has_hydra_den": s[IDX["has_hydra_den"]] >= 0.5,
        "has_spire": s[IDX["has_spire"]] >= 0.5,
        "own_army_val": s[IDX["own_army_value_norm"]] * 8000.0,
        "own_mix": [
            float(s[IDX["own_ling_ratio"]]),
            float(s[IDX["own_roach_ravager_ratio"]]),
            float(s[IDX["own_hydra_ratio"]]),
            float(s[IDX["own_air_ratio"]]),
        ],
        "enemy_air_ratio": float(s[IDX["enemy_air_ratio"]]),
        "posture": Posture(int(st.get("posture", 1))),
        "tech": TechTarget(int(st.get("tech", 1))),
        "dr": float(st.get("dr", 0.5)),
        "target_bases": decode_target_bases(float(st.get("tb", 0.2))),
        "target_gas": decode_target_gas(float(st.get("tg", 0.2))),
        "umix": [float(x) for x in umix],
    }


def audit_trajectory(traj_path: str | Path) -> TrajectoryAudit:
    """Compute policy feasibility and executor tracking metrics for one trajectory."""
    p = Path(traj_path)
    data = json.loads(p.read_text(encoding="utf-8"))
    raw_steps = data.get("steps", [])
    steps = [_decode_step(st) for st in raw_steps]

    infeas: dict[str, int] = {
        "GAS_STARVED_TECH": 0,
        "ECON_LOCK_VS_TECH_MIX": 0,
        "NO_ANTI_AIR_ORDER": 0,
        "UNREALISTIC_BASES": 0,
    }
    tech_reports = {name: TechLagReport(name=name) for name in TECH_SPECS}

    base_errs: list[float] = []
    expand_starve = 0
    raw_l1s: list[float] = []
    feas_l1s: list[float] = []
    sup_blocks = 0
    sup_elig = 0
    float_m: list[float] = []
    float_g: list[float] = []
    lair_est_init: float | None = None

    for st in steps:
        t = st["t"]
        posture = st["posture"]
        tech = st["tech"]
        ling_f, roach_f, hydra_f, air_f = st["umix"]

        # Track first Lair completion -> estimated INIT time
        if lair_est_init is None and st["has_lair"]:
            lair_est_init = max(0.0, t - 57.0)

        # --- 1. Policy Feasibility Checks ---
        if (hydra_f >= 0.12 or air_f >= 0.15 or roach_f >= 0.25) and st["target_gas"] == 0 and t >= 150.0:
            infeas["GAS_STARVED_TECH"] += 1
        if (
            tech == TechTarget.ECONOMY_QUEEN
            and t >= 180.0
            and (hydra_f >= 0.12 or air_f >= 0.15 or roach_f >= 0.25)
        ):
            infeas["ECON_LOCK_VS_TECH_MIX"] += 1
        if t >= 300.0 and st["enemy_air_ratio"] >= 0.12 and (hydra_f + air_f) < 0.10:
            infeas["NO_ANTI_AIR_ORDER"] += 1
        if st["target_bases"] >= 4 and (st["workers"] < 24.0 or t < 150.0):
            infeas["UNREALISTIC_BASES"] += 1

        # --- 2. Tech Unlock Lag Checks ---
        for name, spec in TECH_SPECS.items():
            rep = tech_reports[name]
            has_tech = st[spec["flag"]]
            if has_tech and rep.t_ready is None:
                rep.t_ready = t
                rep.t_est_init = max(0.0, t - spec["build_sec"])
            wants_tech = (
                posture != Posture.DEFEND
                and tech != TechTarget.ECONOMY_QUEEN
                and st["bases"] >= 2
                and st[spec["prereq"]]
                and st["umix"][spec["mix_idx"]] >= spec["mix_thresh"]
                and not has_tech
            )
            if wants_tech:
                rep.req_steps += 1
                if rep.t_first_req is None:
                    rep.t_first_req = t

        # --- 3. Base Tracking ---
        if t >= 120.0 and posture != Posture.DEFEND:
            base_errs.append(abs(st["bases"] - st["target_bases"]))
            if st["bases"] < st["target_bases"] and st["minerals"] >= 350.0:
                expand_starve += 1

        # --- 4. Unit-Mix Tracking ---
        if st["own_army_val"] >= 400.0:
            own = st["own_mix"]
            tgt = st["umix"]
            raw_l1s.append(0.5 * sum(abs(own[i] - tgt[i]) for i in range(4)))

            # Feasible mix: zero out locked tech slots and renormalize
            unlocked = [
                st["has_pool"],
                st["has_roach_warren"],
                st["has_hydra_den"],
                st["has_spire"],
            ]
            feas_tgt = [tgt[i] if unlocked[i] else 0.0 for i in range(4)]
            s_feas = sum(feas_tgt)
            if s_feas > 1e-6:
                feas_tgt = [x / s_feas for x in feas_tgt]
                feas_l1s.append(0.5 * sum(abs(own[i] - feas_tgt[i]) for i in range(4)))

        # --- 5. Supply & Bank ---
        if st["supply_used"] < 194.0:
            sup_elig += 1
            if st["supply_free"] <= 0.5:
                sup_blocks += 1
            if t >= 180.0:
                float_m.append(st["minerals"])
                float_g.append(st["vespene"])

    # Finalize tech lags
    for name, rep in tech_reports.items():
        if rep.t_first_req is not None:
            if rep.t_est_init is not None:
                rep.lag_sec = max(0.0, rep.t_est_init - rep.t_first_req)
                rep.starved = rep.lag_sec > 25.0
            else:
                # Requested for >= 40s (4+ steps) and never completed
                rep.lag_sec = None
                rep.starved = rep.req_steps >= 4

    duration = steps[-1]["t"] if steps else 0.0
    return TrajectoryAudit(
        file_name=p.name,
        enemy_race=str(data.get("enemy_race", "?")),
        result=str(data.get("result", "?")).replace("Result.", ""),
        policy_version=str(data.get("policy_version", "?")),
        num_steps=len(steps),
        duration_sec=duration,
        infeasible_steps={k: v for k, v in infeas.items() if v > 0},
        tech_lags=tech_reports,
        base_mae=sum(base_errs) / max(1, len(base_errs)),
        expand_starve_steps=expand_starve,
        raw_mix_l1=sum(raw_l1s) / max(1, len(raw_l1s)),
        feasible_mix_l1=sum(feas_l1s) / max(1, len(feas_l1s)),
        supply_block_frac=sup_blocks / max(1, sup_elig),
        mean_float_minerals=sum(float_m) / max(1, len(float_m)),
        mean_float_vespene=sum(float_g) / max(1, len(float_g)),
        lair_est_init_sec=lair_est_init,
    )


def format_audit(a: TrajectoryAudit) -> str:
    lines = [
        f"=== {a.file_name} | vs {a.enemy_race} | {a.result} | {a.duration_sec:.0f}s ({a.num_steps} steps) | {a.policy_version} ===",
        (
            f"  [Executor] base_MAE={a.base_mae:.2f} (expand_starve={a.expand_starve_steps}) | "
            f"mix_L1 raw={a.raw_mix_l1:.2f} feasible={a.feasible_mix_l1:.2f} | "
            f"sup_blk={a.supply_block_frac*100:.1f}% | float={a.mean_float_minerals:.0f}m/{a.mean_float_vespene:.0f}g"
        ),
    ]
    if a.lair_est_init_sec is not None:
        early = " [EARLY_LAIR!]" if a.lair_est_init_sec < 180.0 else ""
        lines.append(f"  [Timing]   est_Lair_INIT={a.lair_est_init_sec:.0f}s{early}")
    for name, rep in a.tech_lags.items():
        if rep.t_first_req is None and rep.t_ready is None:
            continue
        if rep.t_first_req is not None and rep.lag_sec is not None:
            flag = " [STARVED!]" if rep.starved else " [OK]"
            lines.append(
                f"  [TechLag]  {name}: req@{rep.t_first_req:.0f}s -> est_init@{rep.t_est_init:.0f}s "
                f"(lag={rep.lag_sec:.0f}s){flag}"
            )
        elif rep.t_first_req is not None:
            flag = " [NEVER_BUILT!]" if rep.starved else ""
            lines.append(
                f"  [TechLag]  {name}: req@{rep.t_first_req:.0f}s ({rep.req_steps} steps) -> never ready{flag}"
            )
    if a.infeasible_steps:
        flags = ", ".join(f"{k}={v}" for k, v in a.infeasible_steps.items())
        lines.append(f"  [Policy]   infeasible/missing orders: {flags}")
    else:
        lines.append("  [Policy]   infeasible/missing orders: NONE")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description="Audit OvermindBot macro order feasibility & executor compliance.")
    ap.add_argument("--traj", nargs="*", help="Specific .jsonl trajectory file(s)")
    ap.add_argument("--last", type=int, default=5, help="Audit last N trajectories when --traj not set")
    ap.add_argument("--dir", default="overmind/data/trajectories", help="Trajectories directory")
    args = ap.parse_args()

    paths = args.traj
    if not paths:
        all_files = sorted(glob.glob(os.path.join(args.dir, "*.jsonl")), key=os.path.getmtime)
        paths = all_files[-args.last :]

    for p in paths:
        print(format_audit(audit_trajectory(p)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
