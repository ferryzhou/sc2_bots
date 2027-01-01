"""Pure-Python 5-pillar Reproduction Quality Score (RQS) metric.

Zero ``sc2`` imports so trace comparison, calibration, and unit tests run
anywhere. Compares a candidate ``ReplayTrace`` against a reference
``ReplayTrace`` on a shared uniform time grid ``[0, T_eval]``.
"""

from __future__ import annotations

import json
import math
import statistics
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from sparring.engine.catalog import RACE_DEFAULTS, UNITS
from sparring.engine.enums import SparringRace

_DEFAULT_SUPPLY_EXCLUDED = frozenset({"PYLON", "SUPPLYDEPOT", "SUPPLYDEPOTLOWERED"})
_DEFAULT_STARTING_HALLS = frozenset({"NEXUS", "COMMANDCENTER", "HATCHERY"})
_NON_COMBAT_UNITS = frozenset({
    "PROBE",
    "SCV",
    "DRONE",
    "OVERLORD",
    "OVERSEER",
    "QUEEN",
    "LARVA",
    "EGG",
    "MULE",
    "INTERCEPTOR",
    "BROODLING",
    "ADEPTPHASESHIFT",
    "OBSERVER",
    "WARPPRISM",
    "OVERLORDCOCOON",
    "BANELINGCOCOON",
    "RAVAGERCOCOON",
    "LURKERMPEGG",
})

PILLAR_WEIGHTS: dict[str, float] = {
    "build_timing": 0.25,
    "economy": 0.20,
    "composition": 0.25,
    "tactics": 0.20,
    "infrastructure": 0.10,
}


@dataclass
class FrameRecord:
    """Single sampled frame extracted from the headless SC2 binary."""

    step: int
    time_s: float
    workers: int = 0
    bases_total: int = 0
    bases_ready: int = 0
    gas_buildings: int = 0
    supply_used: int = 0
    supply_cap: int = 0
    army_supply: float = 0.0
    minerals: int = 0
    vespene: int = 0
    mineral_rate: float = 0.0
    vespene_rate: float = 0.0
    structure_counts: dict[str, int] = field(default_factory=dict)
    production_counts: dict[str, int] = field(default_factory=dict)
    unit_counts: dict[str, int] = field(default_factory=dict)
    cumulative_units_born: dict[str, int] = field(default_factory=dict)
    upgrades_completed: list[str] = field(default_factory=list)
    prod_progress_to_enemy: float | None = None
    army_centroid_progress: float | None = None
    army_frac_across_map: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "FrameRecord":
        return cls(**data)


@dataclass
class ReplayTrace:
    """Complete per-frame trace + derived milestones for one player in one replay."""

    replay_path: str
    player_id: int
    bot_name: str
    race: str
    enemy_race: str
    map_name: str
    duration_s: float
    result: str = "Unknown"
    start_pos: list[float] = field(default_factory=lambda: [0.0, 0.0])
    enemy_start_pos: list[float] = field(default_factory=lambda: [0.0, 0.0])
    step_size: int = 22
    frames: list[FrameRecord] = field(default_factory=list)
    first_structure_time: dict[str, float] = field(default_factory=dict)
    first_unit_time: dict[str, float] = field(default_factory=dict)
    first_upgrade_time: dict[str, float] = field(default_factory=dict)
    first_attack_time_s: float | None = None
    median_prod_progress: float = 0.0
    peak_workers: int = 0
    peak_bases: int = 0
    peak_army_supply: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "replay_path": self.replay_path,
            "player_id": self.player_id,
            "bot_name": self.bot_name,
            "race": self.race,
            "enemy_race": self.enemy_race,
            "map_name": self.map_name,
            "duration_s": round(self.duration_s, 2),
            "result": self.result,
            "start_pos": [round(x, 2) for x in self.start_pos],
            "enemy_start_pos": [round(x, 2) for x in self.enemy_start_pos],
            "step_size": self.step_size,
            "first_structure_time": {k: round(v, 2) for k, v in sorted(self.first_structure_time.items(), key=lambda kv: kv[1])},
            "first_unit_time": {k: round(v, 2) for k, v in sorted(self.first_unit_time.items(), key=lambda kv: kv[1])},
            "first_upgrade_time": {k: round(v, 2) for k, v in sorted(self.first_upgrade_time.items(), key=lambda kv: kv[1])},
            "first_attack_time_s": round(self.first_attack_time_s, 2) if self.first_attack_time_s is not None else None,
            "median_prod_progress": round(self.median_prod_progress, 4),
            "peak_workers": self.peak_workers,
            "peak_bases": self.peak_bases,
            "peak_army_supply": round(self.peak_army_supply, 2),
            "frames": [f.to_dict() for f in self.frames],
        }

    def save_json(self, path: str | Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(self.to_dict(), indent=1) + "\n", encoding="utf-8")
        return p

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ReplayTrace":
        frames = [FrameRecord.from_dict(f) for f in data.get("frames", [])]
        return cls(
            replay_path=data.get("replay_path", ""),
            player_id=int(data.get("player_id", 1)),
            bot_name=data.get("bot_name", ""),
            race=data.get("race", "unknown"),
            enemy_race=data.get("enemy_race", "unknown"),
            map_name=data.get("map_name", ""),
            duration_s=float(data.get("duration_s", 0.0)),
            result=data.get("result", "Unknown"),
            start_pos=[float(x) for x in data.get("start_pos", [0.0, 0.0])],
            enemy_start_pos=[float(x) for x in data.get("enemy_start_pos", [0.0, 0.0])],
            step_size=int(data.get("step_size", 22)),
            frames=frames,
            first_structure_time={k: float(v) for k, v in data.get("first_structure_time", {}).items()},
            first_unit_time={k: float(v) for k, v in data.get("first_unit_time", {}).items()},
            first_upgrade_time={k: float(v) for k, v in data.get("first_upgrade_time", {}).items()},
            first_attack_time_s=(
                float(data["first_attack_time_s"])
                if data.get("first_attack_time_s") is not None
                else None
            ),
            median_prod_progress=float(data.get("median_prod_progress", 0.0)),
            peak_workers=int(data.get("peak_workers", 0)),
            peak_bases=int(data.get("peak_bases", 0)),
            peak_army_supply=float(data.get("peak_army_supply", 0.0)),
        )

    @classmethod
    def load_json(cls, path: str | Path) -> "ReplayTrace":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


def compute_trace_milestones(trace: ReplayTrace) -> None:
    """Recompute milestone dicts, attack timing, placement median, and peaks from ``trace.frames``."""
    first_struct: dict[str, float] = {}
    first_unit: dict[str, float] = {}
    first_upg: dict[str, float] = {}
    prod_progs: list[float] = []
    first_atk: float | None = None
    peak_w = 0
    peak_b = 0
    peak_a = 0.0

    for fr in trace.frames:
        t = fr.time_s
        for s_name, cnt in fr.structure_counts.items():
            if cnt > 0 and s_name not in first_struct:
                first_struct[s_name] = t
        for u_name, cnt in fr.unit_counts.items():
            if cnt > 0 and u_name not in first_unit:
                first_unit[u_name] = t
        for upg_name in fr.upgrades_completed:
            if upg_name not in first_upg:
                first_upg[upg_name] = t
        if fr.prod_progress_to_enemy is not None:
            prod_progs.append(fr.prod_progress_to_enemy)

        combat_cnt = sum(
            cnt for u_name, cnt in fr.unit_counts.items() if u_name not in _NON_COMBAT_UNITS
        )
        if (
            first_atk is None
            and combat_cnt >= 2
            and (
                (fr.army_centroid_progress is not None and fr.army_centroid_progress >= 0.45)
                or fr.army_frac_across_map >= 0.40
            )
        ):
            first_atk = t

        peak_w = max(peak_w, fr.workers)
        peak_b = max(peak_b, fr.bases_total)
        peak_a = max(peak_a, fr.army_supply)

    trace.first_structure_time = first_struct
    trace.first_unit_time = first_unit
    trace.first_upgrade_time = first_upg
    trace.first_attack_time_s = first_atk
    trace.median_prod_progress = float(statistics.median(prod_progs)) if prod_progs else 0.0
    trace.peak_workers = peak_w
    trace.peak_bases = peak_b
    trace.peak_army_supply = peak_a
    if trace.frames and trace.duration_s <= 0.0:
        trace.duration_s = trace.frames[-1].time_s


@dataclass
class ReproductionReport:
    """5-pillar reproduction quality evaluation comparing candidate vs reference trace."""

    ref_name: str
    cand_name: str
    ref_race: str
    cand_race: str
    eval_window_s: float
    duration_coverage: float
    rqs: float
    build_timing_score: float
    economy_score: float
    composition_score: float
    tactics_score: float
    infrastructure_score: float
    sub_scores: dict[str, float] = field(default_factory=dict)
    missing_milestones: list[str] = field(default_factory=list)
    extra_milestones: list[str] = field(default_factory=list)
    milestone_time_deltas: dict[str, float] = field(default_factory=dict)
    worker_mae: float = 0.0
    army_supply_mae: float = 0.0
    first_attack_delta_s: float | None = None
    ref_prod_progress: float = 0.0
    cand_prod_progress: float = 0.0
    ref_top_units: dict[str, int] = field(default_factory=dict)
    cand_top_units: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def format_report(self) -> str:
        lines = [
            f"=== Reproduction Report: {self.cand_name} vs {self.ref_name} ===",
            f"Window: 0..{self.eval_window_s:.1f}s (coverage={self.duration_coverage:.2f}) | Race: {self.cand_race} vs {self.ref_race}",
            f"Composite RQS: {self.rqs:.1f} / 100",
            f"  - Build & Timing   (25%): {self.build_timing_score:5.1f}  (f1={self.sub_scores.get('milestone_f1', 0):.2f}, timing={self.sub_scores.get('timing_sim', 0):.2f}, placement={self.sub_scores.get('placement_sim', 0):.2f})",
            f"  - Economy          (20%): {self.economy_score:5.1f}  (workers_mae={self.worker_mae:.1f}, bases={self.sub_scores.get('bases_sim', 0):.2f}, gas={self.sub_scores.get('gas_sim', 0):.2f}, supply={self.sub_scores.get('supply_sim', 0):.2f})",
            f"  - Composition      (25%): {self.composition_score:5.1f}  (cosine={self.sub_scores.get('comp_cosine', 0):.2f}, traj_l1={self.sub_scores.get('comp_traj_sim', 0):.2f}, army_mae={self.army_supply_mae:.1f})",
            f"  - Tactics & Timing (20%): {self.tactics_score:5.1f}  (atk_dt={self.first_attack_delta_s}, progress={self.sub_scores.get('progress_sim', 0):.2f}, commit={self.sub_scores.get('commit_sim', 0):.2f})",
            f"  - Infrastructure   (10%): {self.infrastructure_score:5.1f}",
            f"  Placement median: ref={self.ref_prod_progress:.2f}, cand={self.cand_prod_progress:.2f}",
            f"  Top units (ref):  {self.ref_top_units}",
            f"  Top units (cand): {self.cand_top_units}",
        ]
        if self.missing_milestones:
            lines.append(f"  Missing milestones: {', '.join(self.missing_milestones)}")
        if self.extra_milestones:
            lines.append(f"  Extra milestones:   {', '.join(self.extra_milestones)}")
        if self.milestone_time_deltas:
            deltas = ", ".join(f"{k}:{v:+.0f}s" for k, v in sorted(self.milestone_time_deltas.items()))
            lines.append(f"  Timing deltas (cand-ref): {deltas}")
        return "\n".join(lines)


def _sample_at_time(frames: list[FrameRecord], t: float) -> FrameRecord:
    """Return the latest frame with ``frame.time_s <= t`` (or first frame if earlier)."""
    lo, hi = 0, len(frames) - 1
    if t <= frames[0].time_s:
        return frames[0]
    if t >= frames[hi].time_s:
        return frames[hi]
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if frames[mid].time_s <= t:
            lo = mid
        else:
            hi = mid - 1
    return frames[lo]


def _unit_supply_weight(unit_name: str) -> float:
    spec = UNITS.get(unit_name)
    if spec is not None and spec.supply > 0:
        return float(spec.supply)
    return 1.0


def _combat_only(counts: dict[str, int]) -> dict[str, int]:
    return {k: v for k, v in counts.items() if v > 0 and k not in _NON_COMBAT_UNITS}


def _cosine_similarity(a: dict[str, float], b: dict[str, float]) -> float:
    keys = set(a) | set(b)
    if not keys:
        return 1.0
    if not a or not b:
        return 0.0
    dot = sum(a.get(k, 0.0) * b.get(k, 0.0) for k in keys)
    na = math.sqrt(sum(v * v for v in a.values()))
    nb = math.sqrt(sum(v * v for v in b.values()))
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return max(0.0, min(1.0, dot / (na * nb)))


def _distribution_overlap(a: dict[str, float], b: dict[str, float]) -> float:
    sa = sum(a.values())
    sb = sum(b.values())
    if sa <= 0.0 and sb <= 0.0:
        return 1.0
    if sa <= 0.0 or sb <= 0.0:
        return 0.0
    keys = set(a) | set(b)
    l1 = sum(abs(a.get(k, 0.0) / sa - b.get(k, 0.0) / sb) for k in keys)
    return max(0.0, min(1.0, 1.0 - 0.5 * l1))


def _curve_sim(ref_vals: list[float], cand_vals: list[float], min_scale: float, use_max: bool = False) -> tuple[float, float]:
    if not ref_vals:
        return (1.0, 0.0)
    mae = sum(abs(r - c) for r, c in zip(ref_vals, cand_vals)) / len(ref_vals)
    denom_ref = max(ref_vals) if use_max else (sum(ref_vals) / len(ref_vals))
    scale = max(min_scale, denom_ref)
    return (max(0.0, min(1.0, 1.0 - mae / scale)), mae)


def _milestone_set(trace: ReplayTrace, t_eval: float) -> dict[str, float]:
    """Collect key structure & upgrade milestones occurring within ``[0, t_eval]``."""
    out: dict[str, float] = {}
    starting_hall = None
    try:
        starting_hall = RACE_DEFAULTS[SparringRace.parse_race(trace.race)].townhall
    except ValueError:
        pass

    for s_name, t in trace.first_structure_time.items():
        if t > t_eval:
            continue
        if s_name in _DEFAULT_SUPPLY_EXCLUDED:
            continue
        # Exclude the free starting townhall at t=0 (still keep expansion timing via Economy pillar
        # and keep morphed halls like ORBITALCOMMAND / LAIR / HIVE).
        if s_name == starting_hall and t < 5.0:
            continue
        if s_name in _DEFAULT_STARTING_HALLS and t < 5.0:
            continue
        out[f"S:{s_name}"] = t

    for u_name, t in trace.first_upgrade_time.items():
        if t <= t_eval:
            out[f"U:{u_name}"] = t
    return out


def _median_prod_progress_window(frames: list[FrameRecord]) -> float:
    vals = [f.prod_progress_to_enemy for f in frames if f.prod_progress_to_enemy is not None]
    return float(statistics.median(vals)) if vals else 0.0


def score_reproduction(
    ref: ReplayTrace,
    cand: ReplayTrace,
    *,
    max_eval_s: float = 480.0,
    grid_dt: float = 5.0,
) -> ReproductionReport:
    """Compute the 5-pillar Reproduction Quality Score comparing ``cand`` to ``ref``."""
    if not ref.frames or not cand.frames:
        return ReproductionReport(
            ref_name=ref.bot_name,
            cand_name=cand.bot_name,
            ref_race=ref.race,
            cand_race=cand.race,
            eval_window_s=0.0,
            duration_coverage=0.0,
            rqs=0.0,
            build_timing_score=0.0,
            economy_score=0.0,
            composition_score=0.0,
            tactics_score=0.0,
            infrastructure_score=0.0,
        )

    ref_end = ref.duration_s if ref.duration_s > 0 else ref.frames[-1].time_s
    cand_end = cand.duration_s if cand.duration_s > 0 else cand.frames[-1].time_s
    target_window = min(ref_end, max_eval_s)
    t_eval = max(0.0, min(ref_end, cand_end, max_eval_s))
    duration_coverage = min(1.0, cand_end / max(1.0, target_window))

    # Build uniform time grid
    grid: list[float] = []
    t = 0.0
    while t <= t_eval + 1e-6:
        grid.append(t)
        t += grid_dt
    if not grid:
        grid = [0.0]

    ref_grid = [_sample_at_time(ref.frames, tg) for tg in grid]
    cand_grid = [_sample_at_time(cand.frames, tg) for tg in grid]

    # --- Pillar 1: Build & Timing (25%) ---
    ref_ms = _milestone_set(ref, t_eval)
    cand_ms = _milestone_set(cand, t_eval)
    ref_keys = set(ref_ms)
    cand_keys = set(cand_ms)
    matched = sorted(ref_keys & cand_keys)
    missing = sorted(ref_keys - cand_keys)
    extra = sorted(cand_keys - ref_keys)

    if not ref_keys and not cand_keys:
        milestone_f1 = 1.0
        timing_sim = 1.0
    else:
        precision = len(matched) / len(cand_keys) if cand_keys else 0.0
        recall = len(matched) / len(ref_keys) if ref_keys else 0.0
        milestone_f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0
        if matched:
            timing_sim = sum(math.exp(-abs(cand_ms[k] - ref_ms[k]) / 35.0) for k in matched) / len(matched)
        else:
            timing_sim = 0.0
    deltas = {k: round(cand_ms[k] - ref_ms[k], 1) for k in matched}

    ref_prog = _median_prod_progress_window(ref_grid)
    cand_prog = _median_prod_progress_window(cand_grid)
    placement_sim = max(0.0, min(1.0, 1.0 - abs(ref_prog - cand_prog) / 0.35))
    build_timing_score = 100.0 * (0.45 * milestone_f1 + 0.40 * timing_sim + 0.15 * placement_sim)

    # --- Pillar 2: Economy (20%) ---
    workers_sim, worker_mae = _curve_sim(
        [float(f.workers) for f in ref_grid], [float(f.workers) for f in cand_grid], min_scale=10.0
    )
    bases_sim, _ = _curve_sim(
        [float(f.bases_total) for f in ref_grid], [float(f.bases_total) for f in cand_grid], min_scale=1.0, use_max=True
    )
    gas_sim, _ = _curve_sim(
        [float(f.gas_buildings) for f in ref_grid], [float(f.gas_buildings) for f in cand_grid], min_scale=1.0, use_max=True
    )
    supply_sim, _ = _curve_sim(
        [float(f.supply_used) for f in ref_grid], [float(f.supply_used) for f in cand_grid], min_scale=15.0
    )
    economy_score = 100.0 * (0.35 * workers_sim + 0.25 * bases_sim + 0.15 * gas_sim + 0.25 * supply_sim)

    # --- Pillar 3: Army Composition & Volume (25%) ---
    ref_cum_raw = _combat_only(ref_grid[-1].cumulative_units_born)
    cand_cum_raw = _combat_only(cand_grid[-1].cumulative_units_born)
    ref_cum_w = {u: c * _unit_supply_weight(u) for u, c in ref_cum_raw.items()}
    cand_cum_w = {u: c * _unit_supply_weight(u) for u, c in cand_cum_raw.items()}
    comp_cosine = _cosine_similarity(ref_cum_w, cand_cum_w)

    overlaps: list[float] = []
    for rf, cf in zip(ref_grid, cand_grid):
        ra = {u: c * _unit_supply_weight(u) for u, c in _combat_only(rf.unit_counts).items()}
        ca = {u: c * _unit_supply_weight(u) for u, c in _combat_only(cf.unit_counts).items()}
        if ra or ca:
            overlaps.append(_distribution_overlap(ra, ca))
    comp_traj_sim = (sum(overlaps) / len(overlaps)) if overlaps else 1.0

    army_vol_sim, army_supply_mae = _curve_sim(
        [float(f.army_supply) for f in ref_grid],
        [float(f.army_supply) for f in cand_grid],
        min_scale=8.0,
    )
    composition_score = 100.0 * (0.40 * comp_cosine + 0.35 * comp_traj_sim + 0.25 * army_vol_sim)

    # --- Pillar 4: Tactics & Timing (20%) ---
    ref_atk = ref.first_attack_time_s if (ref.first_attack_time_s is not None and ref.first_attack_time_s <= t_eval) else None
    cand_atk = cand.first_attack_time_s if (cand.first_attack_time_s is not None and cand.first_attack_time_s <= t_eval) else None
    atk_delta: float | None = None
    if ref_atk is None and cand_atk is None:
        atk_sim = 1.0
    elif ref_atk is None or cand_atk is None:
        atk_sim = 0.0
    else:
        atk_delta = round(cand_atk - ref_atk, 1)
        atk_sim = math.exp(-abs(atk_delta) / 40.0)

    prog_pairs = [
        (rf.army_centroid_progress, cf.army_centroid_progress)
        for rf, cf in zip(ref_grid, cand_grid)
        if rf.army_centroid_progress is not None or cf.army_centroid_progress is not None
    ]
    if prog_pairs:
        prog_mae = sum(
            abs((rp if rp is not None else 0.0) - (cp if cp is not None else 0.0))
            for rp, cp in prog_pairs
        ) / len(prog_pairs)
        progress_sim = max(0.0, min(1.0, 1.0 - prog_mae / 0.50))
    else:
        progress_sim = 1.0

    mean_across_ref = sum(f.army_frac_across_map for f in ref_grid) / len(ref_grid)
    mean_across_cand = sum(f.army_frac_across_map for f in cand_grid) / len(cand_grid)
    commit_sim = max(0.0, min(1.0, 1.0 - abs(mean_across_ref - mean_across_cand)))
    tactics_score = 100.0 * (0.40 * atk_sim + 0.35 * progress_sim + 0.25 * commit_sim)

    # --- Pillar 5: Infrastructure Scaling (10%) ---
    prod_keys = sorted(
        set().union(*(f.production_counts.keys() for f in ref_grid))
        | set().union(*(f.production_counts.keys() for f in cand_grid))
    )
    if prod_keys:
        infra_sims = []
        for pk in prod_keys:
            s_val, _ = _curve_sim(
                [float(f.production_counts.get(pk, 0)) for f in ref_grid],
                [float(f.production_counts.get(pk, 0)) for f in cand_grid],
                min_scale=1.0,
                use_max=True,
            )
            infra_sims.append(s_val)
        infrastructure_score = 100.0 * (sum(infra_sims) / len(infra_sims))
    else:
        infrastructure_score = 100.0

    rqs = (
        PILLAR_WEIGHTS["build_timing"] * build_timing_score
        + PILLAR_WEIGHTS["economy"] * economy_score
        + PILLAR_WEIGHTS["composition"] * composition_score
        + PILLAR_WEIGHTS["tactics"] * tactics_score
        + PILLAR_WEIGHTS["infrastructure"] * infrastructure_score
    )

    ref_top = dict(sorted(ref_cum_raw.items(), key=lambda kv: -kv[1])[:6])
    cand_top = dict(sorted(cand_cum_raw.items(), key=lambda kv: -kv[1])[:6])

    return ReproductionReport(
        ref_name=ref.bot_name,
        cand_name=cand.bot_name,
        ref_race=ref.race,
        cand_race=cand.race,
        eval_window_s=round(t_eval, 1),
        duration_coverage=round(duration_coverage, 3),
        rqs=round(rqs, 2),
        build_timing_score=round(build_timing_score, 2),
        economy_score=round(economy_score, 2),
        composition_score=round(composition_score, 2),
        tactics_score=round(tactics_score, 2),
        infrastructure_score=round(infrastructure_score, 2),
        sub_scores={
            "milestone_f1": round(milestone_f1, 3),
            "timing_sim": round(timing_sim, 3),
            "placement_sim": round(placement_sim, 3),
            "workers_sim": round(workers_sim, 3),
            "bases_sim": round(bases_sim, 3),
            "gas_sim": round(gas_sim, 3),
            "supply_sim": round(supply_sim, 3),
            "comp_cosine": round(comp_cosine, 3),
            "comp_traj_sim": round(comp_traj_sim, 3),
            "army_vol_sim": round(army_vol_sim, 3),
            "atk_sim": round(atk_sim, 3),
            "progress_sim": round(progress_sim, 3),
            "commit_sim": round(commit_sim, 3),
        },
        missing_milestones=missing,
        extra_milestones=extra,
        milestone_time_deltas=deltas,
        worker_mae=round(worker_mae, 2),
        army_supply_mae=round(army_supply_mae, 2),
        first_attack_delta_s=atk_delta,
        ref_prod_progress=round(ref_prog, 3),
        cand_prod_progress=round(cand_prog, 3),
        ref_top_units=ref_top,
        cand_top_units=cand_top,
    )


__all__ = [
    "FrameRecord",
    "PILLAR_WEIGHTS",
    "ReplayTrace",
    "ReproductionReport",
    "compute_trace_milestones",
    "score_reproduction",
]
