"""Mine localized Zerg skirmishes from AI Arena `.SC2Replay` files and train CombatEvaluator v7.

Two subcommands:
  1. `mine`:  Scan `.SC2Replay` files in `overmind/data/replays/`, reconstruct local
              combat squads via `sc2reader` (`load_level=3`, with `cache_handles` shim),
              encode each skirmish with the exact `COMBAT_DIM`-dim `CombatSnapshot.to_vector()`,
              label with continuous trade efficiency `y = enemy_lost / (own_lost + enemy_lost)`,
              and save to `overmind/data/mined_skirmishes.jsonl`.
  2. `train`: Train a win-prob-only (`out_dim=1`) `CombatEvaluator` MLP on live trajectories
              (`overmind/data/trajectories/`) + mined AI Arena skirmishes, holding out the
              exact same live game-level validation split used by `bench_combat_model.py`.

Usage:
    /home/antigravity/venv/bin/python -m overmind.train.mine_replay_skirmishes mine --limit 20
    /home/antigravity/venv/bin/python -m overmind.train.mine_replay_skirmishes mine
    python3 -m overmind.train.mine_replay_skirmishes train \
        --out overmind/data/candidates/combat_v7_mined.npz
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Sequence

import numpy as np

from overmind.bot.intel import SPLASH_UNITS, UNIT_VALUES
from overmind.bot.rl_schema import (
    COMBAT_DIM,
    CombatSnapshot,
    heuristic_combat_tactic,
)
from overmind.train.dataset import (
    OfflineCombatDataset,
    load_combat_dataset,
    split_combat_by_game,
)
from overmind.train.train_combat import _sigmoid_arr, save_combat_evaluator
from overmind.train.train_iql import TrainableMLP

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
REPLAY_DIR = REPO_ROOT / "overmind" / "data" / "replays"
LIVE_TRAJ_DIR = REPO_ROOT / "overmind" / "data" / "trajectories"
DEFAULT_MINED_PATH = REPO_ROOT / "overmind" / "data" / "mined_skirmishes.jsonl"
DEFAULT_OUT_MODEL = REPO_ROOT / "overmind" / "data" / "candidates" / "combat_v7_mined.npz"

CREEP_SOURCES = frozenset({
    "HATCHERY",
    "LAIR",
    "HIVE",
    "CREEPTUMOR",
    "CREEPTUMORBURROWED",
    "CREEPTUMORQUEEN",
})

# Normalize alternate SC2 unit mode/burrow names to their canonical UNIT_VALUES key
UNIT_ALIASES: dict[str, str] = {
    "LURKERMPBURROWED": "LURKERMP",
    "HELLIONTANK": "HELLION",
    "HELLBAT": "HELLION",
    "VIKINGASSAULT": "VIKINGFIGHTER",
    "LIBERATORAG": "LIBERATOR",
    "WIDOWMINEBURROWED": "WIDOWMINE",
    "ROACHBURROWED": "ROACH",
    "ZERGLINGBURROWED": "ZERGLING",
    "BANELINGBURROWED": "BANELING",
    "ULTRALISKBURROWED": "ULTRALISK",
    "HYDRALISKBURROWED": "HYDRALISK",
    "QUEENBURROWED": "QUEEN",
    "THORAP": "THOR",
    "SIEGETANK": "SIEGETANK",
    "SIEGETANKSIEGED": "SIEGETANKSIEGED",
}

# Approximate SC2 LotV unit combat stats: (dps, range, can_attack_air, is_flying)
# Mirrors python-sc2's max(ground_dps, air_dps), max(ground_range, air_range),
# can_attack_air, and is_flying used by ZergIntel.build_combat_snapshot().
UNIT_STATS: dict[str, tuple[float, float, bool, bool]] = {
    # Zerg
    "ZERGLING": (10.0, 0.1, False, False),
    "BANELING": (20.0, 0.25, False, False),
    "ROACH": (11.2, 4.0, False, False),
    "RAVAGER": (14.0, 6.0, False, False),
    "HYDRALISK": (20.4, 5.0, True, False),
    "LURKERMP": (14.0, 8.0, False, False),
    "MUTALISK": (8.3, 3.0, True, True),
    "CORRUPTOR": (10.3, 6.0, True, True),
    "QUEEN": (11.2, 7.0, True, False),
    "ULTRALISK": (57.4, 1.0, False, False),
    "BROODLORD": (22.4, 10.0, False, True),
    # Terran
    "MARINE": (9.8, 5.0, True, False),
    "MARAUDER": (14.0, 6.0, False, False),
    "REAPER": (10.1, 5.0, False, False),
    "HELLION": (4.5, 5.0, False, False),
    "SIEGETANK": (20.3, 7.0, False, False),
    "SIEGETANKSIEGED": (23.4, 13.0, False, False),
    "THOR": (65.9, 10.0, True, False),
    "MEDIVAC": (0.0, 0.0, False, True),
    "VIKINGFIGHTER": (14.0, 9.0, True, True),
    "LIBERATOR": (15.0, 5.0, True, True),
    "BANSHEE": (27.0, 6.0, False, True),
    "BATTLECRUISER": (49.8, 6.0, True, True),
    "CYCLONE": (25.0, 6.0, True, False),
    "WIDOWMINE": (15.0, 5.0, True, False),
    # Protoss
    "ZEALOT": (18.6, 0.1, False, False),
    "STALKER": (9.7, 6.0, True, False),
    "ADEPT": (9.0, 4.0, False, False),
    "SENTRY": (8.4, 5.0, True, False),
    "IMMORTAL": (19.2, 6.0, False, False),
    "COLOSSUS": (18.7, 7.0, False, False),
    "DISRUPTOR": (20.0, 8.0, False, False),
    "ARCHON": (20.0, 3.0, True, False),
    "HIGHTEMPLAR": (4.0, 6.0, False, False),
    "DARKTEMPLAR": (37.2, 0.1, False, False),
    "PHOENIX": (12.7, 5.0, True, True),
    "VOIDRAY": (16.8, 6.0, True, True),
    "ORACLE": (24.4, 4.0, False, True),
    "CARRIER": (37.4, 8.0, True, True),
    "TEMPEST": (16.9, 10.0, True, True),
}


def canonical_unit_name(name: str) -> str:
    upper = str(name).upper()
    return UNIT_ALIASES.get(upper, upper)


def _dist(p1: tuple[float, float], p2: tuple[float, float]) -> float:
    return math.hypot(p1[0] - p2[0], p1[1] - p2[1])


def _patch_sc2reader() -> Any:
    """Import sc2reader with the repo's AI Arena cache_handles shim."""
    analysis_dir = str(REPO_ROOT / "analysis")
    if analysis_dir not in sys.path:
        sys.path.insert(0, analysis_dir)
    import principle_analyzer  # noqa: F401 - applies patch_sc2reader_for_arena()
    import sc2reader

    return sc2reader


def _extract_players(replay: Any) -> list[dict[str, Any]]:
    """Extract [{pid, name, race, won}] from replay.details (AI Arena load_level=3)."""
    details = replay.raw_data.get("replay.details", {})
    raw_players = details.get("players", [])
    out: list[dict[str, Any]] = []
    for idx, pl in enumerate(raw_players, start=1):
        res = pl.get("result")
        if res not in (1, 2):
            continue
        race = str(pl.get("race", "")).strip()
        if race not in ("Zerg", "Terran", "Protoss"):
            continue
        out.append(
            {
                "pid": idx,
                "name": str(pl.get("name", f"p{idx}")),
                "race": race,
                "won": res == 1,
            }
        )
    return out


def build_combat_snapshot_from_units(
    own_units: Sequence[str],
    enemy_units: Sequence[str],
    own_hp_frac: float = 0.95,
    enemy_hp_frac: float = 0.95,
    on_creep: bool = False,
) -> CombatSnapshot:
    """Construct a CombatSnapshot from canonical unit type name lists."""
    own_val = 0.0
    own_dps = 0.0
    own_rng_sum = 0.0
    own_aa_val = 0.0
    own_splash = 0
    for raw_name in own_units:
        name = canonical_unit_name(raw_name)
        val = UNIT_VALUES.get(name, 100.0)
        dps, rng, can_aa, _ = UNIT_STATS.get(name, (10.0, 3.0, False, False))
        own_val += val
        own_dps += dps
        own_rng_sum += rng
        if can_aa:
            own_aa_val += val
        if name in SPLASH_UNITS:
            own_splash += 1

    enemy_val = 0.0
    enemy_dps = 0.0
    enemy_rng_sum = 0.0
    enemy_air_val = 0.0
    enemy_splash = 0
    for raw_name in enemy_units:
        name = canonical_unit_name(raw_name)
        val = UNIT_VALUES.get(name, 100.0)
        dps, rng, _, is_fly = UNIT_STATS.get(name, (10.0, 3.0, False, False))
        enemy_val += val
        enemy_dps += dps
        enemy_rng_sum += rng
        if is_fly:
            enemy_air_val += val
        if name in SPLASH_UNITS:
            enemy_splash += 1

    return CombatSnapshot(
        own_value=own_val,
        enemy_value=enemy_val,
        own_hp_frac=float(own_hp_frac),
        enemy_hp_frac=float(enemy_hp_frac),
        own_dps=own_dps,
        enemy_dps=enemy_dps,
        own_range_avg=own_rng_sum / max(1, len(own_units)),
        enemy_range_avg=enemy_rng_sum / max(1, len(enemy_units)),
        own_anti_air_ratio=own_aa_val / max(1.0, own_val),
        enemy_air_ratio=enemy_air_val / max(1.0, enemy_val),
        own_splash_count=own_splash,
        enemy_splash_count=enemy_splash,
        on_creep=bool(on_creep),
    )


@dataclass
class DeathEvent:
    second: float
    pid: int
    unit_id: int
    unit_name: str
    pos: tuple[float, float]
    value: float


@dataclass
class SkirmishCluster:
    t_start: float
    t_last: float
    cx: float
    cy: float
    deaths: list[DeathEvent] = field(default_factory=list)

    def add(self, d: DeathEvent) -> None:
        n = len(self.deaths)
        self.cx = (self.cx * n + d.pos[0]) / (n + 1)
        self.cy = (self.cy * n + d.pos[1]) / (n + 1)
        self.t_last = max(self.t_last, d.second)
        self.deaths.append(d)


def cluster_death_events(
    deaths: Sequence[DeathEvent],
    window_sec: float = 12.0,
    radius: float = 20.0,
    max_duration: float = 24.0,
    min_deaths: int = 2,
) -> list[SkirmishCluster]:
    """Group sorted combat unit deaths into localized spatio-temporal skirmish clusters."""
    ordered = sorted(deaths, key=lambda d: d.second)
    active: list[SkirmishCluster] = []
    closed: list[SkirmishCluster] = []

    for d in ordered:
        still_active: list[SkirmishCluster] = []
        best_cluster: Optional[SkirmishCluster] = None
        best_dist = float("inf")
        for cl in active:
            if d.second - cl.t_last > window_sec or d.second - cl.t_start > max_duration:
                closed.append(cl)
                continue
            still_active.append(cl)
            dist = _dist(d.pos, (cl.cx, cl.cy))
            if dist <= radius and dist < best_dist:
                best_dist = dist
                best_cluster = cl
        active = still_active
        if best_cluster is not None:
            best_cluster.add(d)
        else:
            active.append(
                SkirmishCluster(
                    t_start=d.second,
                    t_last=d.second,
                    cx=d.pos[0],
                    cy=d.pos[1],
                    deaths=[d],
                )
            )

    closed.extend(active)
    return [cl for cl in closed if len(cl.deaths) >= min_deaths]


@dataclass
class _UnitRecord:
    pid: int
    name: str
    born_t: float
    done_t: float
    died_t: float  # inf if survived
    pos_samples: list[tuple[float, tuple[float, float]]]


def _unit_pos_near(rec: _UnitRecord, t: float, max_lookahead: float = 16.0) -> tuple[float, float]:
    """Return best position estimate for a unit around skirmish start `t`."""
    best_pre: Optional[tuple[float, tuple[float, float]]] = None
    best_post: Optional[tuple[float, tuple[float, float]]] = None
    for ts, pos in rec.pos_samples:
        if ts <= t:
            best_pre = (ts, pos)
        elif ts <= t + max_lookahead and best_post is None:
            best_post = (ts, pos)
            break
    if best_pre is None:
        return best_post[1] if best_post is not None else (0.0, 0.0)
    if best_post is None:
        return best_pre[1]
    # Prefer whichever timestamp is closer to t (UnitPositionsEvent fires every ~15s)
    if (best_post[0] - t) < (t - best_pre[0]):
        return best_post[1]
    return best_pre[1]


def mine_replay(
    replay_path: Path,
    sc2reader_mod: Any,
    window_sec: float = 12.0,
    cluster_radius: float = 20.0,
    local_radius: float = 24.0,
    min_deaths: int = 2,
    min_army_value: float = 150.0,
    min_total_lost: float = 150.0,
) -> list[dict[str, Any]]:
    """Mine localized Zerg skirmishes from one `.SC2Replay` file."""
    replay = sc2reader_mod.load_replay(str(replay_path), load_level=3)
    players = _extract_players(replay)
    if len(players) != 2:
        return []
    zerg_pids = [p["pid"] for p in players if p["race"] == "Zerg"]
    if not zerg_pids:
        return []

    events = sorted(replay.tracker_events, key=lambda e: getattr(e, "second", 0))
    if not events:
        return []

    records: dict[int, _UnitRecord] = {}
    deaths: list[DeathEvent] = []
    creep_structures: dict[int, list[tuple[float, float, float, float]]] = {1: [], 2: []}
    creep_unit_map: dict[int, tuple[int, int]] = {}  # unit_id -> (pid, idx in creep_structures[pid])

    for ev in events:
        ename = ev.name
        sec = float(getattr(ev, "second", 0.0))

        if ename == "UnitBornEvent" and ev.control_pid in (1, 2):
            pid = int(ev.control_pid)
            uname = canonical_unit_name(ev.unit_type_name)
            pos = (float(getattr(ev, "x", 0.0)), float(getattr(ev, "y", 0.0)))
            if uname in UNIT_VALUES:
                records[ev.unit_id] = _UnitRecord(
                    pid=pid,
                    name=uname,
                    born_t=sec,
                    done_t=sec,
                    died_t=float("inf"),
                    pos_samples=[(sec, pos)],
                )
            elif uname in CREEP_SOURCES:
                idx = len(creep_structures[pid])
                creep_structures[pid].append((pos[0], pos[1], sec, float("inf")))
                creep_unit_map[ev.unit_id] = (pid, idx)

        elif ename == "UnitInitEvent" and ev.control_pid in (1, 2):
            pid = int(ev.control_pid)
            uname = canonical_unit_name(ev.unit_type_name)
            pos = (float(getattr(ev, "x", 0.0)), float(getattr(ev, "y", 0.0)))
            if uname in UNIT_VALUES:
                records[ev.unit_id] = _UnitRecord(
                    pid=pid,
                    name=uname,
                    born_t=sec,
                    done_t=float("inf"),
                    died_t=float("inf"),
                    pos_samples=[(sec, pos)],
                )
            elif uname in CREEP_SOURCES:
                idx = len(creep_structures[pid])
                creep_structures[pid].append((pos[0], pos[1], sec, float("inf")))
                creep_unit_map[ev.unit_id] = (pid, idx)

        elif ename == "UnitDoneEvent":
            rec = records.get(ev.unit_id)
            if rec is not None and math.isinf(rec.done_t):
                rec.done_t = sec

        elif ename == "UnitTypeChangeEvent":
            new_name = canonical_unit_name(ev.unit_type_name)
            rec = records.get(ev.unit_id)
            if rec is not None and new_name in UNIT_VALUES:
                rec.name = new_name

        elif ename == "UnitOwnerChangeEvent":
            rec = records.get(ev.unit_id)
            new_pid = getattr(ev, "control_pid", None)
            if rec is not None and new_pid in (1, 2):
                rec.pid = int(new_pid)

        elif ename == "UnitPositionsEvent":
            units_map = getattr(ev, "units", None)
            if isinstance(units_map, dict):
                for u_obj, pos in units_map.items():
                    rec = records.get(getattr(u_obj, "id", -1))
                    if rec is not None and pos is not None:
                        rec.pos_samples.append((sec, (float(pos[0]), float(pos[1]))))

        elif ename == "UnitDiedEvent":
            pos = (float(getattr(ev, "x", 0.0)), float(getattr(ev, "y", 0.0)))
            rec = records.get(ev.unit_id)
            if rec is not None:
                rec.died_t = sec
                rec.pos_samples.append((sec, pos))
                if rec.done_t <= sec and rec.name in UNIT_VALUES:
                    deaths.append(
                        DeathEvent(
                            second=sec,
                            pid=rec.pid,
                            unit_id=ev.unit_id,
                            unit_name=rec.name,
                            pos=pos,
                            value=UNIT_VALUES[rec.name],
                        )
                    )
            elif ev.unit_id in creep_unit_map:
                cpid, cidx = creep_unit_map[ev.unit_id]
                cx0, cy0, cstart, _ = creep_structures[cpid][cidx]
                creep_structures[cpid][cidx] = (cx0, cy0, cstart, sec)

    clusters = cluster_death_events(
        deaths,
        window_sec=window_sec,
        radius=cluster_radius,
        min_deaths=min_deaths,
    )
    if not clusters:
        return []

    all_records = list(records.values())
    pid_to_player = {p["pid"]: p for p in players}
    skirmishes: list[dict[str, Any]] = []

    for cl in clusters:
        t0 = cl.t_start
        center = (cl.cx, cl.cy)
        died_ids = {d.unit_id for d in cl.deaths}

        # Gather local combat squads for pid 1 and pid 2 at skirmish start
        squads: dict[int, list[str]] = {1: [], 2: []}
        for d in cl.deaths:
            squads[d.pid].append(d.unit_name)

        for uid, rec in records.items():
            if uid in died_ids:
                continue
            # Must be alive & completed at skirmish start
            if rec.done_t > t0 or rec.died_t <= t0:
                continue
            pos = _unit_pos_near(rec, t0)
            if _dist(pos, center) <= local_radius:
                squads[rec.pid].append(rec.name)

        for zpid in zerg_pids:
            opp_pid = 2 if zpid == 1 else 1
            own_names = squads[zpid]
            enemy_names = squads[opp_pid]
            if not own_names or not enemy_names:
                continue

            own_val = sum(UNIT_VALUES.get(n, 100.0) for n in own_names)
            enemy_val = sum(UNIT_VALUES.get(n, 100.0) for n in enemy_names)
            if own_val < min_army_value or enemy_val < min_army_value:
                continue

            own_lost = sum(d.value for d in cl.deaths if d.pid == zpid)
            enemy_lost = sum(d.value for d in cl.deaths if d.pid == opp_pid)
            total_lost = own_lost + enemy_lost
            if total_lost < min_total_lost:
                continue

            on_creep = any(
                cstart <= t0 < cend and _dist((cx0, cy0), center) <= 16.0
                for cx0, cy0, cstart, cend in creep_structures[zpid]
            )

            snap = build_combat_snapshot_from_units(
                own_names,
                enemy_names,
                own_hp_frac=0.95,
                enemy_hp_frac=0.95,
                on_creep=on_creep,
            )
            vec = snap.to_vector()
            trade_eff = max(0.0, min(1.0, enemy_lost / total_lost))
            tactic = int(
                heuristic_combat_tactic(
                    float(vec[2]),
                    float(vec[10]),
                    float(vec[12]),
                    float(vec[0]),
                    float(vec[1]),
                )
            )
            skirmishes.append(
                {
                    "game_id": f"{replay_path.stem}_p{zpid}",
                    "replay": replay_path.name,
                    "pid": zpid,
                    "enemy_race": pid_to_player[opp_pid]["race"].lower(),
                    "t": round(t0, 1),
                    "t_end": round(cl.t_last, 1),
                    "x": [round(float(v), 5) for v in vec],
                    "y": round(float(trade_eff), 4),
                    "tactic": tactic,
                    "own_lost": round(own_lost, 1),
                    "enemy_lost": round(enemy_lost, 1),
                    "own_value": round(own_val, 1),
                    "enemy_value": round(enemy_val, 1),
                    "num_deaths": len(cl.deaths),
                }
            )

    # Suppress unused variable warning for all_records if refactored later
    _ = all_records
    return skirmishes


def mine_replays_dir(
    replay_dir: Path = REPLAY_DIR,
    out_path: Path = DEFAULT_MINED_PATH,
    limit: Optional[int] = None,
    window_sec: float = 12.0,
    cluster_radius: float = 20.0,
    local_radius: float = 24.0,
    min_deaths: int = 2,
    min_army_value: float = 150.0,
    min_total_lost: float = 150.0,
) -> dict[str, int]:
    """Scan all `.SC2Replay` files in `replay_dir` and write skirmishes to `out_path` JSONL."""
    sc2reader_mod = _patch_sc2reader()
    replays = sorted(Path(replay_dir).glob("*.SC2Replay"))
    if limit is not None and limit > 0:
        replays = replays[:limit]
    if not replays:
        raise SystemExit(f"No .SC2Replay files found in {replay_dir}")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    total_skirmishes = 0
    replays_ok = 0
    replays_with_skirmishes = 0
    errors = 0

    with out_path.open("w", encoding="utf-8") as fh:
        for idx, rp in enumerate(replays, start=1):
            try:
                sks = mine_replay(
                    rp,
                    sc2reader_mod,
                    window_sec=window_sec,
                    cluster_radius=cluster_radius,
                    local_radius=local_radius,
                    min_deaths=min_deaths,
                    min_army_value=min_army_value,
                    min_total_lost=min_total_lost,
                )
            except Exception as exc:
                errors += 1
                if errors <= 10:
                    print(f"  [skip] {rp.name}: {exc}", flush=True)
                continue
            replays_ok += 1
            if sks:
                replays_with_skirmishes += 1
                for sk in sks:
                    fh.write(json.dumps(sk) + "\n")
                total_skirmishes += len(sks)
            if idx % 50 == 0 or idx == len(replays):
                print(
                    f"  [{idx}/{len(replays)}] ok={replays_ok} with_skirmishes={replays_with_skirmishes} "
                    f"skirmishes={total_skirmishes} errors={errors}",
                    flush=True,
                )

    return {
        "replays_scanned": len(replays),
        "replays_ok": replays_ok,
        "replays_with_skirmishes": replays_with_skirmishes,
        "skirmishes": total_skirmishes,
        "errors": errors,
    }


def load_mined_skirmishes(
    jsonl_path: Path,
    min_army_value: float = 0.0,
    min_total_lost: float = 0.0,
) -> OfflineCombatDataset:
    """Load flat per-line mined skirmish records from `mined_skirmishes.jsonl`."""
    xs: list[list[float]] = []
    ys: list[float] = []
    gids: list[int] = []
    tactics: list[int] = []
    gid_map: dict[str, int] = {}

    if not jsonl_path.is_file():
        return OfflineCombatDataset(
            features=np.zeros((0, COMBAT_DIM), dtype=np.float32),
            labels=np.zeros((0,), dtype=np.float32),
            game_ids=np.zeros((0,), dtype=np.int64),
            tactics=np.zeros((0,), dtype=np.int64),
            num_games=0,
        )

    for line in jsonl_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        rec = json.loads(line)
        x = rec["x"]
        if len(x) != COMBAT_DIM:
            continue
        if min_army_value > 0.0:
            if float(rec.get("own_value", 0.0)) < min_army_value or float(rec.get("enemy_value", 0.0)) < min_army_value:
                continue
        if min_total_lost > 0.0:
            if float(rec.get("own_lost", 0.0)) + float(rec.get("enemy_lost", 0.0)) < min_total_lost:
                continue
        gid_key = str(rec.get("game_id", rec.get("replay", len(xs))))
        if gid_key not in gid_map:
            gid_map[gid_key] = len(gid_map)
        xs.append(x)
        ys.append(float(rec["y"]))
        gids.append(gid_map[gid_key])
        tactics.append(int(rec.get("tactic", 0)))

    if not xs:
        return OfflineCombatDataset(
            features=np.zeros((0, COMBAT_DIM), dtype=np.float32),
            labels=np.zeros((0,), dtype=np.float32),
            game_ids=np.zeros((0,), dtype=np.int64),
            tactics=np.zeros((0,), dtype=np.int64),
            num_games=0,
        )

    return OfflineCombatDataset(
        features=np.asarray(xs, dtype=np.float32),
        labels=np.asarray(ys, dtype=np.float32),
        game_ids=np.asarray(gids, dtype=np.int64),
        tactics=np.asarray(tactics, dtype=np.int64),
        num_games=len(gid_map),
    )


def _eval_winprob(net: TrainableMLP, x: np.ndarray, y: np.ndarray) -> tuple[float, float, float]:
    logits, _ = net.forward(x)
    probs = _sigmoid_arr(logits[:, 0])
    eps = 1e-7
    bce = float(
        -np.mean(
            y * np.log(np.clip(probs, eps, 1.0))
            + (1.0 - y) * np.log(np.clip(1.0 - probs, eps, 1.0))
        )
    )
    brier = float(np.mean((probs - y) ** 2))
    acc = float(np.mean((probs >= 0.5) == (y >= 0.5)))
    return bce, brier, acc


def _train_single_winprob_mlp(
    x_tr: np.ndarray,
    y_tr: np.ndarray,
    w_tr: np.ndarray,
    x_val: np.ndarray,
    y_val: np.ndarray,
    hidden: int,
    lr: float,
    weight_decay: float,
    dropout: float,
    epochs: int,
    batch_size: int,
    seed: int,
) -> tuple[TrainableMLP, int]:
    """Train one win-prob-only 2-layer MLP with cosine LR, dropout, and best-val-Brier restore."""
    rng = np.random.default_rng(seed)
    net = TrainableMLP(COMBAT_DIM, hidden, 1, rng, lr=lr, weight_decay=weight_decay)
    best_brier = float("inf")
    best_params = net.clone_params()
    best_epoch = 0
    n = len(y_tr)

    for ep in range(1, epochs + 1):
        net.lr = lr * 0.5 * (1.0 + math.cos(math.pi * ep / max(1, epochs)))
        perm = rng.permutation(n)
        for start in range(0, n, batch_size):
            idx = perm[start : start + batch_size]
            xb = x_tr[idx]
            z1 = xb @ net.params["w1"] + net.params["b1"]
            h1 = np.maximum(0.0, z1)
            if dropout > 0.0:
                m1 = (rng.random(h1.shape) >= dropout).astype(np.float32) / (1.0 - dropout)
                h1 = h1 * m1
                z1 = z1 * m1
            z2 = h1 @ net.params["w2"] + net.params["b2"]
            h2 = np.maximum(0.0, z2)
            if dropout > 0.0:
                m2 = (rng.random(h2.shape) >= dropout).astype(np.float32) / (1.0 - dropout)
                h2 = h2 * m2
                z2 = z2 * m2
            raw = h2 @ net.params["w3"] + net.params["b3"]
            probs = _sigmoid_arr(raw[:, 0])
            d_out = (((probs - y_tr[idx]) * w_tr[idx]) / len(idx))[:, None]
            net.backward_and_step(d_out, (xb, z1, h1, z2, h2))

        _, val_brier, _ = _eval_winprob(net, x_val, y_val)
        if val_brier < best_brier:
            best_brier = val_brier
            best_params = net.clone_params()
            best_epoch = ep

    net.load_params(best_params)
    return net, best_epoch


def train_combat_v7(
    live_dir: Path = LIVE_TRAJ_DIR,
    mined_path: Path = DEFAULT_MINED_PATH,
    out_path: Path = DEFAULT_OUT_MODEL,
    hidden: int = 48,
    epochs: int = 120,
    batch_size: int = 64,
    lr: float = 4e-3,
    weight_decay: float = 1e-4,
    dropout: float = 0.08,
    mined_weight: float = 0.10,
    min_mined_army: float = 300.0,
    min_mined_lost: float = 250.0,
    num_teachers: int = 7,
    teacher_dropout: float = 0.18,
    distill_alpha: float = 0.75,
    val_frac: float = 0.2,
    seed: int = 42,
    version: str = "combat_v7_mined",
) -> dict[str, Any]:
    """Train win-prob-only CombatEvaluator v7 on live_train + mined skirmishes.

    Uses a multi-seed dropout teacher ensemble distilled into a single pure-NumPy
    MLP (`out_dim=1`), strictly holding out the exact same live game-level validation
    split `split_combat_by_game(live_ds, val_frac=0.2, seed=42)` as `bench_combat_model.py`.
    """
    live_ds = load_combat_dataset(live_dir)
    if len(live_ds.labels) == 0:
        raise ValueError(f"No live combat skirmishes found in {live_dir}")
    live_tr, live_val = split_combat_by_game(live_ds, val_frac=val_frac, seed=seed)
    mined_ds = load_mined_skirmishes(
        mined_path,
        min_army_value=min_mined_army,
        min_total_lost=min_mined_lost,
    )

    if len(mined_ds.labels) > 0 and mined_weight > 0.0:
        x_tr = np.concatenate([live_tr.features, mined_ds.features], axis=0)
        y_tr = np.concatenate([live_tr.labels, mined_ds.labels], axis=0)
        w_tr = np.concatenate(
            [
                np.ones(len(live_tr.labels), dtype=np.float32),
                np.full(len(mined_ds.labels), float(mined_weight), dtype=np.float32),
            ],
            axis=0,
        )
        w_tr = w_tr / float(np.mean(w_tr))
    else:
        x_tr = live_tr.features
        y_tr = live_tr.labels
        w_tr = np.ones(len(y_tr), dtype=np.float32)

    if num_teachers > 1:
        teachers = [
            _train_single_winprob_mlp(
                x_tr=x_tr,
                y_tr=y_tr,
                w_tr=w_tr,
                x_val=live_val.features,
                y_val=live_val.labels,
                hidden=hidden,
                lr=5e-3,
                weight_decay=weight_decay,
                dropout=teacher_dropout,
                epochs=max(10, epochs - 10),
                batch_size=batch_size,
                seed=100 + i,
            )[0]
            for i in range(num_teachers)
        ]
        soft_tr = np.mean(
            [_sigmoid_arr(t.forward(x_tr)[0][:, 0]) for t in teachers],
            axis=0,
        ).astype(np.float32)
        y_student = (distill_alpha * soft_tr + (1.0 - distill_alpha) * y_tr).astype(np.float32)
    else:
        y_student = y_tr

    net, best_epoch = _train_single_winprob_mlp(
        x_tr=x_tr,
        y_tr=y_student,
        w_tr=w_tr,
        x_val=live_val.features,
        y_val=live_val.labels,
        hidden=hidden,
        lr=lr,
        weight_decay=weight_decay,
        dropout=dropout,
        epochs=epochs,
        batch_size=batch_size,
        seed=seed,
    )

    tr_bce, tr_brier, tr_acc = _eval_winprob(net, live_tr.features, live_tr.labels)
    val_bce, val_brier, val_acc = _eval_winprob(net, live_val.features, live_val.labels)
    save_combat_evaluator(out_path, net, version=version)

    return {
        "live_train_n": int(len(live_tr.labels)),
        "live_val_n": int(len(live_val.labels)),
        "mined_n": int(len(mined_ds.labels)),
        "mined_games": int(mined_ds.num_games),
        "num_teachers": int(num_teachers),
        "best_epoch": int(best_epoch),
        "live_train_brier": round(tr_brier, 4),
        "live_val_bce": round(val_bce, 4),
        "live_val_brier": round(val_brier, 4),
        "live_val_acc": round(val_acc, 4),
        "out_path": str(out_path),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Mine AI Arena Zerg skirmishes & train CombatEvaluator v7.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_mine = sub.add_parser("mine", help="Mine localized Zerg skirmishes from .SC2Replay files.")
    p_mine.add_argument("--replay-dir", type=Path, default=REPLAY_DIR)
    p_mine.add_argument("--out", type=Path, default=DEFAULT_MINED_PATH)
    p_mine.add_argument("--limit", type=int, default=None, help="Limit number of replays to scan.")
    p_mine.add_argument("--window-sec", type=float, default=12.0)
    p_mine.add_argument("--cluster-radius", type=float, default=20.0)
    p_mine.add_argument("--local-radius", type=float, default=24.0)
    p_mine.add_argument("--min-deaths", type=int, default=2)
    p_mine.add_argument("--min-army-value", type=float, default=150.0)
    p_mine.add_argument("--min-total-lost", type=float, default=150.0)

    p_tr = sub.add_parser("train", help="Train combat_v7_mined.npz on live + mined skirmishes.")
    p_tr.add_argument("--live-dir", type=Path, default=LIVE_TRAJ_DIR)
    p_tr.add_argument("--mined", type=Path, default=DEFAULT_MINED_PATH)
    p_tr.add_argument("--out", type=Path, default=DEFAULT_OUT_MODEL)
    p_tr.add_argument("--hidden", type=int, default=48)
    p_tr.add_argument("--epochs", type=int, default=120)
    p_tr.add_argument("--batch-size", type=int, default=64)
    p_tr.add_argument("--lr", type=float, default=4e-3)
    p_tr.add_argument("--weight-decay", type=float, default=1e-4)
    p_tr.add_argument("--dropout", type=float, default=0.08)
    p_tr.add_argument("--mined-weight", type=float, default=0.10)
    p_tr.add_argument("--min-mined-army", type=float, default=300.0)
    p_tr.add_argument("--min-mined-lost", type=float, default=250.0)
    p_tr.add_argument("--num-teachers", type=int, default=7)
    p_tr.add_argument("--teacher-dropout", type=float, default=0.18)
    p_tr.add_argument("--distill-alpha", type=float, default=0.75)
    p_tr.add_argument("--seed", type=int, default=42)
    p_tr.add_argument("--version", type=str, default="combat_v7_mined")

    args = ap.parse_args()
    if args.cmd == "mine":
        summary = mine_replays_dir(
            replay_dir=args.replay_dir,
            out_path=args.out,
            limit=args.limit,
            window_sec=args.window_sec,
            cluster_radius=args.cluster_radius,
            local_radius=args.local_radius,
            min_deaths=args.min_deaths,
            min_army_value=args.min_army_value,
            min_total_lost=args.min_total_lost,
        )
        print(f"Mining complete: {json.dumps(summary)}", flush=True)
        return 0

    if args.cmd == "train":
        res = train_combat_v7(
            live_dir=args.live_dir,
            mined_path=args.mined,
            out_path=args.out,
            hidden=args.hidden,
            epochs=args.epochs,
            batch_size=args.batch_size,
            lr=args.lr,
            weight_decay=args.weight_decay,
            dropout=args.dropout,
            mined_weight=args.mined_weight,
            min_mined_army=args.min_mined_army,
            min_mined_lost=args.min_mined_lost,
            num_teachers=args.num_teachers,
            teacher_dropout=args.teacher_dropout,
            distill_alpha=args.distill_alpha,
            seed=args.seed,
            version=args.version,
        )
        print(f"Training complete: {json.dumps(res)}", flush=True)
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
