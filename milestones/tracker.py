"""Pure-Python, read-only milestone tracker and waste diagnostics.

Operates on any duck-typed ``BotAI``-compatible instance with zero ``sc2`` or
``ares`` imports so full timing simulations can be unit-tested without SC2.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from sparring.engine.catalog import (
    RACE_DEFAULTS,
    STRUCTURES,
    UNITS,
    equivalent_structure_names,
    equivalent_unit_names,
)
from sparring.engine.enums import SparringRace

from .schema import MilestoneBenchmarkSpec, MilestoneRequirement

_NON_WARPGATE_PROD = frozenset(
    {"GATEWAY", "ROBOTICSFACILITY", "STARGATE", "BARRACKS", "FACTORY", "STARPORT"}
)
_NON_COMBAT_UNITS = frozenset(
    {
        "PROBE",
        "SCV",
        "DRONE",
        "MULE",
        "LARVA",
        "EGG",
        "OVERLORD",
        "OVERLORDCOCOON",
        "OVERSEER",
        "OVERSEERSIEGEMODE",
        "QUEEN",
        "BANELINGCOCOON",
        "RAVAGERCOCOON",
        "LURKERMPEGG",
        "BROODLORDCOCOON",
        "INTERCEPTOR",
        "CREEPTUMOR",
        "CREEPTUMORBURROWED",
        "CREEPTUMORQUEEN",
    }
)


def _xy(obj: Any) -> tuple[float, float]:
    pos = getattr(obj, "position", obj)
    if isinstance(pos, (tuple, list)) and len(pos) >= 2:
        return (float(pos[0]), float(pos[1]))
    return (float(pos.x), float(pos.y))


def _dist_sq(a: tuple[float, float], b: tuple[float, float]) -> float:
    dx = a[0] - b[0]
    dy = a[1] - b[1]
    return dx * dx + dy * dy


def _type_name(obj: Any) -> str:
    tid = getattr(obj, "type_id", obj)
    return getattr(tid, "name", str(tid)).upper()


def _is_ready(struct: Any) -> bool:
    if hasattr(struct, "is_ready"):
        return bool(struct.is_ready)
    return float(getattr(struct, "build_progress", 1.0)) >= 1.0


def _upgrade_names(bot: Any) -> set[str]:
    state = getattr(bot, "state", None)
    upgrades = getattr(state, "upgrades", None) or ()
    return {_type_name(u) for u in upgrades}


@dataclass
class TrackTiming:
    """Completion timestamp and critical-path slack for a single milestone track."""

    name: str
    completed_at_s: float | None = None
    slack_s: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TrackTiming":
        return cls(
            name=data["name"],
            completed_at_s=data.get("completed_at_s"),
            slack_s=data.get("slack_s"),
        )


@dataclass
class BuilderDelayRecord:
    """Gap between when a structure became affordable/prereq-ready and when it started."""

    structure: str
    target_count: int
    first_affordable_s: float | None = None
    first_started_s: float | None = None
    delay_s: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "BuilderDelayRecord":
        return cls(
            structure=data["structure"],
            target_count=int(data["target_count"]),
            first_affordable_s=data.get("first_affordable_s"),
            first_started_s=data.get("first_started_s"),
            delay_s=data.get("delay_s"),
        )


@dataclass
class WasteMetrics:
    """Diagnostic waste accumulated over ``[0, T_arrive]`` (or end of run)."""

    supply_block_s: float = 0.0
    idle_worker_s: float = 0.0
    mean_mineral_float: float = 0.0
    mean_vespene_float: float = 0.0
    idle_prod_s: float = 0.0
    total_builder_delay_s: float = 0.0
    builder_delays: list[BuilderDelayRecord] = field(default_factory=list)
    march_gap_s: float | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["builder_delays"] = [b.to_dict() for b in self.builder_delays]
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "WasteMetrics":
        return cls(
            supply_block_s=float(data.get("supply_block_s", 0.0)),
            idle_worker_s=float(data.get("idle_worker_s", 0.0)),
            mean_mineral_float=float(data.get("mean_mineral_float", 0.0)),
            mean_vespene_float=float(data.get("mean_vespene_float", 0.0)),
            idle_prod_s=float(data.get("idle_prod_s", 0.0)),
            total_builder_delay_s=float(data.get("total_builder_delay_s", 0.0)),
            builder_delays=[BuilderDelayRecord.from_dict(b) for b in data.get("builder_delays", [])],
            march_gap_s=data.get("march_gap_s"),
        )


@dataclass
class MilestoneReport:
    """Complete result from one solitaire milestone benchmark run."""

    name: str
    race: str
    strategy: str
    map_name: str
    reached_m0: bool
    t_m0_s: float | None
    reached_m1_built: bool
    t_built_s: float | None
    reached_m1_arrive: bool
    t_arrive_s: float | None
    bottleneck_track: str | None
    tracks: list[TrackTiming]
    sustain_60s_supply: float
    sustain_60s_rate: float
    sustain_window_actual_s: float
    sustain_units: dict[str, int]
    workers_at_arrive: int
    bases_at_arrive: int
    army_supply_at_arrive: float
    waste: WasteMetrics
    duration_s: float
    wall_s: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "race": self.race,
            "strategy": self.strategy,
            "map_name": self.map_name,
            "reached_m0": self.reached_m0,
            "t_m0_s": self.t_m0_s,
            "reached_m1_built": self.reached_m1_built,
            "t_built_s": self.t_built_s,
            "reached_m1_arrive": self.reached_m1_arrive,
            "t_arrive_s": self.t_arrive_s,
            "bottleneck_track": self.bottleneck_track,
            "tracks": [t.to_dict() for t in self.tracks],
            "sustain_60s_supply": round(self.sustain_60s_supply, 2),
            "sustain_60s_rate": round(self.sustain_60s_rate, 2),
            "sustain_window_actual_s": round(self.sustain_window_actual_s, 2),
            "sustain_units": dict(self.sustain_units),
            "workers_at_arrive": self.workers_at_arrive,
            "bases_at_arrive": self.bases_at_arrive,
            "army_supply_at_arrive": round(self.army_supply_at_arrive, 2),
            "waste": self.waste.to_dict(),
            "duration_s": round(self.duration_s, 2),
            "wall_s": round(self.wall_s, 2),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MilestoneReport":
        return cls(
            name=data["name"],
            race=data["race"],
            strategy=data.get("strategy", ""),
            map_name=data.get("map_name", ""),
            reached_m0=bool(data.get("reached_m0", False)),
            t_m0_s=data.get("t_m0_s"),
            reached_m1_built=bool(data.get("reached_m1_built", False)),
            t_built_s=data.get("t_built_s"),
            reached_m1_arrive=bool(data.get("reached_m1_arrive", False)),
            t_arrive_s=data.get("t_arrive_s"),
            bottleneck_track=data.get("bottleneck_track"),
            tracks=[TrackTiming.from_dict(t) for t in data.get("tracks", [])],
            sustain_60s_supply=float(data.get("sustain_60s_supply", 0.0)),
            sustain_60s_rate=float(data.get("sustain_60s_rate", 0.0)),
            sustain_window_actual_s=float(data.get("sustain_window_actual_s", 0.0)),
            sustain_units={k: int(v) for k, v in (data.get("sustain_units") or {}).items()},
            workers_at_arrive=int(data.get("workers_at_arrive", 0)),
            bases_at_arrive=int(data.get("bases_at_arrive", 0)),
            army_supply_at_arrive=float(data.get("army_supply_at_arrive", 0.0)),
            waste=WasteMetrics.from_dict(data.get("waste") or {}),
            duration_s=float(data.get("duration_s", 0.0)),
            wall_s=float(data.get("wall_s", 0.0)),
        )


def _derive_tracked_structures(spec: MilestoneBenchmarkSpec) -> list[tuple[str, int]]:
    if spec.tracked_structures:
        return list(spec.tracked_structures)
    seen: set[str] = set()
    out: list[tuple[str, int]] = []
    race_enum = SparringRace(spec.race)
    th_name = RACE_DEFAULTS[race_enum].townhall
    reqs = [r for r in (spec.m0, spec.m1) if r is not None]
    for req in reqs:
        if req.min_bases >= 2 or req.min_ready_bases >= 2:
            if th_name not in seen:
                seen.add(th_name)
                out.append((th_name, 2))
        for s_name in list(req.structures.keys()) + list(req.structures_started.keys()):
            if s_name not in seen:
                seen.add(s_name)
                out.append((s_name, 1))
    return out


class MilestoneTracker:
    """Read-only stopwatch, critical-path slack analyzer, and waste accumulator."""

    def __init__(self, spec: MilestoneBenchmarkSpec, strategy_name: str = "") -> None:
        self.spec = spec
        self.strategy_name = strategy_name or spec.default_strategy
        self._race = SparringRace(spec.race)
        self._defaults = RACE_DEFAULTS[self._race]
        self._track_names: list[str] = self._build_track_names(spec.m1)
        self._tracked_structs: list[tuple[str, int]] = _derive_tracked_structures(spec)
        self._reset_state()

    @staticmethod
    def _build_track_names(req: MilestoneRequirement) -> list[str]:
        names: list[str] = []
        if req.min_bases > 0:
            names.append(f"BASES>={req.min_bases}")
        if req.min_ready_bases > 0:
            names.append(f"READY_BASES>={req.min_ready_bases}")
        if req.min_workers > 0:
            names.append(f"WORKERS>={req.min_workers}")
        for s_name, cnt in sorted(req.structures.items()):
            names.append(f"S:{s_name}>={cnt}")
        for s_name, cnt in sorted(req.structures_started.items()):
            names.append(f"S_STARTED:{s_name}>={cnt}")
        for upg in sorted(req.upgrades):
            names.append(f"U:{upg}")
        for u_name, cnt in sorted(req.units.items()):
            names.append(f"A:{u_name}>={cnt}")
        if req.min_army_supply > 0:
            names.append(f"ARMY_SUPPLY>={req.min_army_supply:g}")
        if req.require_staging:
            names.append("STAGING")
        return names

    def _reset_state(self) -> None:
        self._start_xy: tuple[float, float] = (0.0, 0.0)
        self._enemy_xy: tuple[float, float] = (1.0, 1.0)
        self._vx: float = 1.0
        self._vy: float = 1.0
        self._norm_sq: float = 1.0
        self._prev_time_s: float = 0.0
        self._now_s: float = 0.0
        self.t_m0_s: float | None = None
        self.t_built_s: float | None = None
        self.t_arrive_s: float | None = None
        self._track_times: dict[str, float | None] = {n: None for n in self._track_names}
        self._builder_records: dict[tuple[str, int], BuilderDelayRecord] = {
            pair: BuilderDelayRecord(structure=pair[0], target_count=pair[1])
            for pair in self._tracked_structs
        }
        self._supply_block_s: float = 0.0
        self._idle_worker_int_s: float = 0.0
        self._score_idle_worker_s: float | None = None
        self._idle_prod_s: float = 0.0
        self._mineral_float_int: float = 0.0
        self._vespene_float_int: float = 0.0
        self._waste_time_s: float = 0.0
        self._seen_combat_tags: set[int] = set()
        self._sustain_supply: float = 0.0
        self._sustain_units: dict[str, int] = {}
        self._sustain_window_actual_s: float = 0.0
        self._workers_at_arrive: int = 0
        self._bases_at_arrive: int = 0
        self._army_supply_at_arrive: float = 0.0

    def on_start(self, bot: Any) -> None:
        self._reset_state()
        start = getattr(bot, "start_location", (0.0, 0.0))
        enemies = getattr(bot, "enemy_start_locations", None) or [(1.0, 1.0)]
        self._start_xy = _xy(start)
        self._enemy_xy = _xy(enemies[0])
        self._vx = self._enemy_xy[0] - self._start_xy[0]
        self._vy = self._enemy_xy[1] - self._start_xy[1]
        self._norm_sq = max(1e-6, self._vx * self._vx + self._vy * self._vy)
        self._prev_time_s = float(getattr(bot, "time", 0.0))
        self._now_s = self._prev_time_s
        for u in getattr(bot, "units", ()):
            u_name = _type_name(u)
            if u_name not in _NON_COMBAT_UNITS:
                tag = getattr(u, "tag", None)
                if tag is not None:
                    self._seen_combat_tags.add(int(tag))

    def _progress(self, obj: Any) -> float:
        px, py = _xy(obj)
        dot = (px - self._start_xy[0]) * self._vx + (py - self._start_xy[1]) * self._vy
        frac = dot / self._norm_sq
        if frac < 0.0:
            return 0.0
        if frac > 1.0:
            return 1.0
        return frac

    def _collect_state(self, bot: Any) -> dict[str, Any]:
        units = list(getattr(bot, "units", ()))
        raw_structs = getattr(bot, "structures", ())
        structs = list(raw_structs if hasattr(raw_structs, "__iter__") else raw_structs())
        townhalls = list(getattr(bot, "townhalls", ()))
        upgrades = _upgrade_names(bot)

        ready_structs: dict[str, int] = {}
        started_structs: dict[str, int] = {}
        for s in structs:
            nm = _type_name(s)
            started_structs[nm] = started_structs.get(nm, 0) + 1
            if _is_ready(s):
                ready_structs[nm] = ready_structs.get(nm, 0) + 1

        # Include explicit pending_counts map when present in pure-Python mocks.
        pending_map = getattr(bot, "pending_counts", None) or {}
        pending_by_name: dict[str, int] = {
            _type_name(k): int(v) for k, v in pending_map.items()
        }

        unit_counts: dict[str, int] = {}
        army_supply = 0.0
        combat_units: list[tuple[str, Any, float]] = []
        for u in units:
            nm = _type_name(u)
            unit_counts[nm] = unit_counts.get(nm, 0) + 1
            if nm not in _NON_COMBAT_UNITS:
                spec = UNITS.get(nm)
                sup = (float(spec.supply) / max(1, spec.batch_size)) if spec is not None else 1.0
                army_supply += sup
                combat_units.append((nm, u, sup))

        worker_name = self._defaults.worker
        workers = int(getattr(bot, "supply_workers", unit_counts.get(worker_name, 0)))
        if townhalls:
            bases_total = len(townhalls)
            bases_ready = sum(1 for th in townhalls if _is_ready(th))
        else:
            th_fam = set(self._defaults.townhall_family)
            bases_total = sum(started_structs.get(n, 0) for n in th_fam)
            bases_ready = sum(ready_structs.get(n, 0) for n in th_fam)

        return {
            "units": units,
            "structs": structs,
            "townhalls": townhalls,
            "ready_structs": ready_structs,
            "started_structs": started_structs,
            "pending_by_name": pending_by_name,
            "unit_counts": unit_counts,
            "upgrades": upgrades,
            "workers": workers,
            "bases_total": bases_total,
            "bases_ready": bases_ready,
            "army_supply": army_supply,
            "combat_units": combat_units,
        }

    def _struct_ready_count(self, state: dict[str, Any], name: str) -> int:
        fam = equivalent_structure_names(name)
        return sum(state["ready_structs"].get(n, 0) for n in fam)

    def _struct_started_count(self, state: dict[str, Any], name: str) -> int:
        fam = equivalent_structure_names(name)
        return sum(
            state["started_structs"].get(n, 0) + state["pending_by_name"].get(n, 0)
            for n in fam
        )

    def _unit_count(self, state: dict[str, Any], name: str) -> int:
        fam = equivalent_unit_names(name)
        return sum(state["unit_counts"].get(n, 0) for n in fam)

    def _eval_tracks(self, req: MilestoneRequirement, state: dict[str, Any]) -> tuple[dict[str, bool], bool, bool]:
        status: dict[str, bool] = {}
        if req.min_bases > 0:
            status[f"BASES>={req.min_bases}"] = state["bases_total"] >= req.min_bases
        if req.min_ready_bases > 0:
            status[f"READY_BASES>={req.min_ready_bases}"] = state["bases_ready"] >= req.min_ready_bases
        if req.min_workers > 0:
            status[f"WORKERS>={req.min_workers}"] = state["workers"] >= req.min_workers
        for s_name, cnt in sorted(req.structures.items()):
            status[f"S:{s_name}>={cnt}"] = self._struct_ready_count(state, s_name) >= cnt
        for s_name, cnt in sorted(req.structures_started.items()):
            status[f"S_STARTED:{s_name}>={cnt}"] = self._struct_started_count(state, s_name) >= cnt
        for upg in sorted(req.upgrades):
            status[f"U:{upg}"] = upg in state["upgrades"]
        for u_name, cnt in sorted(req.units.items()):
            status[f"A:{u_name}>={cnt}"] = self._unit_count(state, u_name) >= cnt
        if req.min_army_supply > 0:
            status[f"ARMY_SUPPLY>={req.min_army_supply:g}"] = state["army_supply"] >= req.min_army_supply

        built_ok = all(status.values())
        staging_ok = True
        if req.require_staging:
            staging_ok = self._check_staging(req, state)
            status["STAGING"] = staging_ok
        return status, built_ok, (built_ok and staging_ok)

    def _check_staging(self, req: MilestoneRequirement, state: dict[str, Any]) -> bool:
        prog_thr = req.staging_progress
        staged_units = [(nm, sup) for nm, u, sup in state["combat_units"] if self._progress(u) >= prog_thr]
        if req.units:
            staged_counts: dict[str, int] = {}
            for nm, _ in staged_units:
                staged_counts[nm] = staged_counts.get(nm, 0) + 1
            for u_name, cnt in req.units.items():
                fam = equivalent_unit_names(u_name)
                if sum(staged_counts.get(n, 0) for n in fam) < cnt:
                    return False
            return True
        if req.min_army_supply > 0:
            return sum(sup for _, sup in staged_units) >= req.min_army_supply
        return len(staged_units) > 0

    def _update_waste(self, bot: Any, state: dict[str, Any], dt: float, now: float) -> None:
        self._waste_time_s += dt
        supply_left = float(getattr(bot, "supply_left", 1))
        supply_cap = float(getattr(bot, "supply_cap", 200))
        if supply_left <= 0.0 and supply_cap < 200.0:
            self._supply_block_s += dt

        minerals = int(getattr(bot, "minerals", 0))
        vespene = int(getattr(bot, "vespene", 0))
        self._mineral_float_int += minerals * dt
        self._vespene_float_int += vespene * dt

        score = getattr(getattr(bot, "state", None), "score", None)
        score_idle = getattr(score, "idle_worker_time", None) if score is not None else None
        if isinstance(score_idle, (int, float)):
            self._score_idle_worker_s = float(score_idle)
        else:
            workers = getattr(bot, "workers", ())
            idle_cnt = sum(1 for w in workers if getattr(w, "is_idle", False))
            self._idle_worker_int_s += idle_cnt * dt

        if self._race == SparringRace.ZERG:
            ready_ths = [th for th in state["townhalls"] if _is_ready(th)]
            larva = list(getattr(bot, "larva", ()))
            if ready_ths and larva:
                larva_xys = [_xy(lv) for lv in larva]
                for th in ready_ths:
                    th_xy = _xy(th)
                    near_cnt = sum(1 for lxy in larva_xys if _dist_sq(lxy, th_xy) <= 100.0)
                    if near_cnt >= 3:
                        self._idle_prod_s += dt
                if not any(_dist_sq(lxy, _xy(ready_ths[0])) <= 100.0 for lxy in larva_xys) and len(larva) >= 3 * len(ready_ths):
                    self._idle_prod_s += dt * len(ready_ths)
        else:
            for s in state["structs"]:
                if _type_name(s) in _NON_WARPGATE_PROD and _is_ready(s) and getattr(s, "is_idle", False):
                    self._idle_prod_s += dt

        # Builder delay tracking for each configured/derived structure milestone.
        for (s_name, target_cnt), rec in self._builder_records.items():
            if rec.first_started_s is not None:
                continue
            started_now = self._struct_started_count(state, s_name)
            if started_now >= target_cnt:
                rec.first_started_s = now
                if rec.first_affordable_s is None:
                    rec.first_affordable_s = now
                rec.delay_s = max(0.0, rec.first_started_s - rec.first_affordable_s)
                continue
            if rec.first_affordable_s is not None:
                continue
            spec = STRUCTURES.get(s_name)
            if spec is None:
                continue
            prereqs_ok = all(self._struct_ready_count(state, p) >= 1 for p in spec.tech_prereqs)
            pylon_ok = (
                True
                if not (self._race == SparringRace.PROTOSS and spec.needs_pylon)
                else self._struct_ready_count(state, "PYLON") >= 1
            )
            if prereqs_ok and pylon_ok and minerals >= spec.minerals and vespene >= spec.vespene:
                rec.first_affordable_s = now

    def step(self, bot: Any) -> None:
        now = float(getattr(bot, "time", 0.0))
        dt = max(0.0, now - self._prev_time_s)
        self._prev_time_s = now
        self._now_s = now
        state = self._collect_state(bot)

        # Record M0 once.
        if self.spec.m0 is not None and self.t_m0_s is None:
            _, _, m0_done = self._eval_tracks(self.spec.m0, state)
            if m0_done:
                self.t_m0_s = now

        # Evaluate M1 tracks, built time, and arrival time.
        was_arrived = self.t_arrive_s is not None
        status, built_ok, arrive_ok = self._eval_tracks(self.spec.m1, state)
        for track_name, ok in status.items():
            if ok and self._track_times.get(track_name) is None:
                self._track_times[track_name] = now

        if built_ok and self.t_built_s is None:
            self.t_built_s = now

        if not was_arrived:
            self._update_waste(bot, state, dt, now)
            if arrive_ok:
                self.t_arrive_s = now
                self._workers_at_arrive = state["workers"]
                self._bases_at_arrive = state["bases_total"]
                self._army_supply_at_arrive = state["army_supply"]

        # Sustain60s: track new combat unit tags strictly after the arrival step.
        if was_arrived and self.t_arrive_s is not None:
            elapsed = now - self.t_arrive_s
            if elapsed <= self.spec.sustain_window_s + 1e-6:
                self._sustain_window_actual_s = max(self._sustain_window_actual_s, elapsed)
                for nm, u, sup in state["combat_units"]:
                    tag = getattr(u, "tag", None)
                    if tag is None:
                        continue
                    t_int = int(tag)
                    if t_int not in self._seen_combat_tags:
                        self._seen_combat_tags.add(t_int)
                        self._sustain_supply += sup
                        self._sustain_units[nm] = self._sustain_units.get(nm, 0) + 1
        else:
            for _, u, _ in state["combat_units"]:
                tag = getattr(u, "tag", None)
                if tag is not None:
                    self._seen_combat_tags.add(int(tag))

    def should_stop(self, bot: Any) -> bool:
        now = float(getattr(bot, "time", self._now_s))
        if now >= self.spec.max_duration_s:
            return True
        if self.t_arrive_s is not None and now >= self.t_arrive_s + self.spec.sustain_window_s:
            return True
        return False

    def build_report(self, wall_s: float = 0.0) -> MilestoneReport:
        ref_t = self.t_arrive_s if self.t_arrive_s is not None else self.t_built_s
        tracks: list[TrackTiming] = []
        bottleneck: str | None = None
        best_slack: float | None = None
        for nm in self._track_names:
            ct = self._track_times.get(nm)
            slack: float | None = None
            if ref_t is not None and ct is not None:
                slack = round(ref_t - ct, 2)
                if best_slack is None or slack < best_slack:
                    best_slack = slack
                    bottleneck = nm
            tracks.append(
                TrackTiming(
                    name=nm,
                    completed_at_s=round(ct, 2) if ct is not None else None,
                    slack_s=slack,
                )
            )

        builder_list: list[BuilderDelayRecord] = []
        total_delay = 0.0
        for rec in self._builder_records.values():
            delay = rec.delay_s
            if delay is None and rec.first_affordable_s is not None:
                delay = max(0.0, self._now_s - rec.first_affordable_s)
            if delay is not None:
                total_delay += delay
            builder_list.append(
                BuilderDelayRecord(
                    structure=rec.structure,
                    target_count=rec.target_count,
                    first_affordable_s=round(rec.first_affordable_s, 2) if rec.first_affordable_s is not None else None,
                    first_started_s=round(rec.first_started_s, 2) if rec.first_started_s is not None else None,
                    delay_s=round(delay, 2) if delay is not None else None,
                )
            )

        wt = max(1e-6, self._waste_time_s)
        idle_worker = self._score_idle_worker_s if self._score_idle_worker_s is not None else self._idle_worker_int_s
        march_gap = (
            round(self.t_arrive_s - self.t_built_s, 2)
            if self.t_arrive_s is not None and self.t_built_s is not None
            else None
        )
        waste = WasteMetrics(
            supply_block_s=round(self._supply_block_s, 2),
            idle_worker_s=round(idle_worker, 2),
            mean_mineral_float=round(self._mineral_float_int / wt, 1),
            mean_vespene_float=round(self._vespene_float_int / wt, 1),
            idle_prod_s=round(self._idle_prod_s, 2),
            total_builder_delay_s=round(total_delay, 2),
            builder_delays=builder_list,
            march_gap_s=march_gap,
        )

        sustain_rate = (
            self._sustain_supply * (60.0 / self._sustain_window_actual_s)
            if self._sustain_window_actual_s > 1.0
            else 0.0
        )
        return MilestoneReport(
            name=self.spec.name,
            race=self.spec.race,
            strategy=self.strategy_name,
            map_name=self.spec.map_name,
            reached_m0=self.t_m0_s is not None,
            t_m0_s=round(self.t_m0_s, 2) if self.t_m0_s is not None else None,
            reached_m1_built=self.t_built_s is not None,
            t_built_s=round(self.t_built_s, 2) if self.t_built_s is not None else None,
            reached_m1_arrive=self.t_arrive_s is not None,
            t_arrive_s=round(self.t_arrive_s, 2) if self.t_arrive_s is not None else None,
            bottleneck_track=bottleneck,
            tracks=tracks,
            sustain_60s_supply=round(self._sustain_supply, 2),
            sustain_60s_rate=round(sustain_rate, 2),
            sustain_window_actual_s=round(self._sustain_window_actual_s, 2),
            sustain_units=dict(sorted(self._sustain_units.items())),
            workers_at_arrive=self._workers_at_arrive,
            bases_at_arrive=self._bases_at_arrive,
            army_supply_at_arrive=round(self._army_supply_at_arrive, 2),
            waste=waste,
            duration_s=round(self._now_s, 2),
            wall_s=round(wall_s, 2),
        )


__all__ = [
    "BuilderDelayRecord",
    "MilestoneReport",
    "MilestoneTracker",
    "TrackTiming",
    "WasteMetrics",
]
