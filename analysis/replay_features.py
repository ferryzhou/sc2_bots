"""Result-blind, race-agnostic, symmetric SC2 replay feature & flag extractor.

Extracts per-player macro, army, fight-trade, and leak-flag features at arbitrary
time cutoffs strictly using events <= cutoff (zero end-of-game target leakage).
Designed to work identically on bot replays (local / AI Arena) and human replays
across all 3 races (Protoss, Terran, Zerg) and on both wins and losses.
"""

from __future__ import annotations

import math
import os
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

# Ensure analysis/ is importable when invoked from repo root or elsewhere.
_ANALYSIS_DIR = str(Path(__file__).resolve().parent)
if _ANALYSIS_DIR not in sys.path:
    sys.path.insert(0, _ANALYSIS_DIR)

import principle_analyzer as pa  # noqa: F401  (installs sc2reader arena shim)
import sc2reader
from loss_analysis import (
    COST,
    ROBO_UNITS,
    STARGATE_UNITS,
    TH_NAMES,
    WORKERS,
    alive_army,
    bases_at,
    collected_by,
    deaths_in,
    is_army,
    stat_at,
    val,
)

# Race-agnostic tech production structures -> units they build.
TECH_PROD_BUILDINGS: dict[str, set[str]] = {
    "RoboticsFacility": ROBO_UNITS,
    "Stargate": STARGATE_UNITS,
    "Factory": {"Hellion", "Hellbat", "WidowMine", "SiegeTank", "Cyclone", "Thor"},
    "Starport": {"VikingFighter", "Medivac", "Liberator", "Banshee", "Raven", "Battlecruiser"},
}

FEATURE_KEYS = [
    "workers",
    "bases",
    "income",
    "mined",
    "bank",
    "avg_bank",
    "sq",
    "army_val",
    "army_made",
    "army_share",
    "tech_val",
    "upgrades",
    "supply_block_frac",
    "supply_overbuild_frac",
    "workers_lost",
    "army_lost",
    "trade_eff",
    "prod_idle_sec",
    "third_base_delay",
]

FLAG_KEYS = [
    "SUPPLY_BLOCK",
    "HIGH_BANK",
    "LOW_SQ",
    "SUPPLY_OVERBUILD",
    "TECH_SPRAWL",
    "PROD_IDLE",
    "LATE_THIRD_BASE",
    "EARLY_WORKER_LOSS",
    "POOR_TRADE",
    "WORKER_DEFICIT",
]


def _infer_race_from_units(units: dict[int, list[Any]], pid: int) -> str:
    for owner, name, _, _ in units.values():
        if owner != pid:
            continue
        if name in ("Nexus", "Probe"):
            return "P"
        if name in ("CommandCenter", "OrbitalCommand", "PlanetaryFortress", "SCV"):
            return "T"
        if name in ("Hatchery", "Lair", "Hive", "Drone", "Overlord"):
            return "Z"
    return "?"


def load_replay_events(path: str | Path) -> dict[str, Any] | None:
    """Parse a replay at load_level=3 into lightweight event tables.

    Works on both human replays (populated `r.players`) and headless bot replays
    (AI Arena / versus.py, where `r.players` is often empty but tracker events
    contain full pid 1 & 2 timelines). Returns None if unparseable or <90s.
    """
    try:
        r = sc2reader.load_replay(str(path), load_level=3)
    except Exception:
        return None

    players = getattr(r, "players", []) or []
    if players and len(players) != 2:
        return None
    length = int(getattr(getattr(r, "game_length", None), "seconds", 0) or 0)
    if length < 90:
        return None

    units: dict[int, list[Any]] = {}  # unit_id -> [owner_pid, name, born, died]
    init_by_pid: dict[int, list[tuple[int, str]]] = defaultdict(list)
    born_by_pid: dict[int, list[tuple[int, str]]] = defaultdict(list)
    stats: dict[int, list[Any]] = defaultdict(list)
    upgrades: dict[int, list[tuple[int, str]]] = defaultdict(list)

    for e in r.tracker_events:
        ename = e.name
        if ename == "UnitInitEvent":
            owner = getattr(e, "control_pid", None)
            name = getattr(getattr(e, "unit", None), "name", None) or getattr(e, "unit_type_name", None)
            if owner and name:
                units.setdefault(e.unit_id, [owner, name, e.second, None])
                init_by_pid[owner].append((e.second, name))
        elif ename == "UnitBornEvent":
            owner = getattr(e, "control_pid", None)
            name = getattr(getattr(e, "unit", None), "name", None) or getattr(e, "unit_type_name", None)
            if owner and name:
                units.setdefault(e.unit_id, [owner, name, e.second, None])
                born_by_pid[owner].append((e.second, name))
        elif ename == "UnitDiedEvent":
            if e.unit_id in units:
                units[e.unit_id][3] = e.second
        elif ename == "PlayerStatsEvent":
            stats[e.pid].append(e)
        elif ename == "UpgradeCompleteEvent":
            n = getattr(e, "upgrade_type_name", "") or ""
            if n and not n.lower().startswith("spray"):
                upgrades[e.pid].append((e.second, n))

    if not stats[1] or not stats[2]:
        return None

    winner_pid: int | None = None
    winner = getattr(r, "winner", None)
    if winner is not None:
        w_players = getattr(winner, "players", []) or []
        if len(w_players) == 1:
            winner_pid = getattr(w_players[0], "pid", None)

    pinfo: dict[int, dict[str, Any]] = {}
    for p in players:
        race = (getattr(p, "play_race", None) or getattr(p, "pick_race", None) or "?")[0].upper()
        pinfo[p.pid] = {
            "name": getattr(p, "name", f"P{p.pid}"),
            "race": race,
            "result": getattr(p, "result", None),
        }
    for pid in (1, 2):
        if pid not in pinfo:
            pinfo[pid] = {
                "name": f"P{pid}",
                "race": _infer_race_from_units(units, pid),
                "result": None,
            }
        elif pinfo[pid]["race"] == "?":
            pinfo[pid]["race"] = _infer_race_from_units(units, pid)

    return {
        "path": str(path),
        "filename": os.path.basename(str(path)),
        "map_name": getattr(r, "map_name", "?"),
        "length": length,
        "players": pinfo,
        "winner_pid": winner_pid,
        "units": units,
        "init_by_pid": init_by_pid,
        "born_by_pid": born_by_pid,
        "stats": stats,
        "upgrades": upgrades,
    }


def _spending_quotient(avg_income: float, avg_bank: float) -> float:
    """Standard SC2 Spending Quotient (SQ), bounded for numerical stability."""
    if avg_income <= 10.0:
        return 0.0
    u = max(avg_bank, 25.0)
    sq = 35.0 * (0.00137 * avg_income - math.log(u)) + 240.0
    return max(0.0, min(150.0, sq))


def _prod_idle_seconds(
    init_events: list[tuple[int, str]],
    born_events: list[tuple[int, str]],
    cutoff: int,
) -> int:
    """Total seconds where a built tech production building produced zero units in >=120s stretches."""
    total_idle = 0
    for struct_name, unit_set in TECH_PROD_BUILDINGS.items():
        starts = [t for t, u in init_events if u == struct_name and t <= cutoff]
        if not starts:
            continue
        ready_t = starts[0] + 55
        if ready_t + 120 > cutoff:
            continue
        run_start: int | None = None
        for m_start in range((ready_t // 60) * 60 + 60, cutoff, 60):
            m_end = min(cutoff, m_start + 60)
            if m_end - m_start < 45:
                continue
            produced = any(m_start < t <= m_end and u in unit_set for t, u in born_events)
            if not produced:
                if run_start is None:
                    run_start = m_start
            else:
                if run_start is not None and (m_start - run_start) >= 120:
                    total_idle += m_start - run_start
                run_start = None
        if run_start is not None and (cutoff - run_start) >= 120:
            total_idle += cutoff - run_start
    return total_idle


def extract_player_snapshot(parsed: dict[str, Any], pid: int, cutoff: int) -> dict[str, float]:
    """Compute strictly result-blind features for `pid` using ONLY events <= `cutoff`."""
    enemy = 2 if pid == 1 else 1
    units = parsed["units"]
    stats = parsed["stats"]
    upgrades = parsed["upgrades"]
    init_events = parsed["init_by_pid"][pid]
    born_events = parsed["born_by_pid"][pid]

    workers = float(stat_at(stats, pid, cutoff, "workers_active_count", 0))
    bases = float(bases_at(units, pid, cutoff))
    m_rate = float(stat_at(stats, pid, cutoff, "minerals_collection_rate", 0))
    g_rate = float(stat_at(stats, pid, cutoff, "vespene_collection_rate", 0))
    income = m_rate + g_rate

    m_coll, g_coll = collected_by(stats, pid, cutoff)
    mined = float(m_coll + g_coll)

    bank = float(
        stat_at(stats, pid, cutoff, "minerals_current", 0)
        + stat_at(stats, pid, cutoff, "vespene_current", 0)
    )

    # Pre-max samples from 90s..cutoff for bank, income, supply block & overbuild.
    samples = [e for e in stats[pid] if 90 <= e.second <= cutoff]
    pre_max = [e for e in samples if getattr(e, "food_made", 0) < 200]
    bank_samples = [
        getattr(e, "minerals_current", 0) + getattr(e, "vespene_current", 0)
        for e in pre_max
        if e.second >= 180
    ]
    inc_samples = [
        getattr(e, "minerals_collection_rate", 0) + getattr(e, "vespene_collection_rate", 0)
        for e in pre_max
        if e.second >= 180
    ]
    avg_bank = sum(bank_samples) / len(bank_samples) if bank_samples else bank
    avg_income = sum(inc_samples) / len(inc_samples) if inc_samples else income
    sq = _spending_quotient(avg_income, avg_bank)

    supply_block_frac = (
        sum(1 for e in pre_max if getattr(e, "food_used", 0) >= getattr(e, "food_made", 1))
        / len(pre_max)
        if pre_max
        else 0.0
    )
    early_samples = [e for e in pre_max if 120 <= e.second <= min(cutoff, 600)]
    supply_overbuild_frac = (
        sum(1 for e in early_samples if (getattr(e, "food_made", 0) - getattr(e, "food_used", 0)) >= 20)
        / len(early_samples)
        if early_samples
        else 0.0
    )

    army_v, _, _ = alive_army(units, pid, cutoff)
    army_made = float(
        sum(val(n) for o, n, b, _ in units.values() if o == pid and is_army(n) and b <= cutoff)
    )
    army_share = army_made / max(1.0, mined)
    tech_val = float(
        stat_at(stats, pid, cutoff, "minerals_used_current_technology", 0)
        + stat_at(stats, pid, cutoff, "vespene_used_current_technology", 0)
    )
    upg_count = float(sum(1 for s, _ in upgrades[pid] if s <= cutoff))

    workers_lost = float(
        sum(
            1
            for o, n, _, d in units.values()
            if o == pid and n in WORKERS and d is not None and d <= cutoff
        )
    )
    our_lost, _ = deaths_in(units, pid, 0, cutoff)
    en_lost, _ = deaths_in(units, enemy, 0, cutoff)
    trade_eff = math.log((en_lost + 200.0) / (our_lost + 200.0))

    prod_idle = float(_prod_idle_seconds(init_events, born_events, cutoff))

    exp_starts = sorted(t for t, u in init_events if u in TH_NAMES and t <= cutoff)
    # 2nd expansion started = 3rd base (index 1 in init events, since starting TH is born, not init).
    if len(exp_starts) >= 2:
        third_base_delay = float(max(0, exp_starts[1] - 330))
    elif cutoff >= 330:
        third_base_delay = float(cutoff - 330)
    else:
        third_base_delay = 0.0

    return {
        "workers": workers,
        "bases": bases,
        "income": income,
        "mined": mined,
        "bank": bank,
        "avg_bank": avg_bank,
        "sq": sq,
        "army_val": float(army_v),
        "army_made": army_made,
        "army_share": army_share,
        "tech_val": tech_val,
        "upgrades": upg_count,
        "supply_block_frac": supply_block_frac,
        "supply_overbuild_frac": supply_overbuild_frac,
        "workers_lost": workers_lost,
        "army_lost": float(our_lost),
        "trade_eff": trade_eff,
        "prod_idle_sec": prod_idle,
        "third_base_delay": third_base_delay,
    }


def compute_player_flags(
    own: dict[str, float], enemy: dict[str, float], cutoff: int
) -> dict[str, int]:
    """Compute discrete leak/bug flags for `own` at `cutoff` (result-blind)."""
    flags = {k: 0 for k in FLAG_KEYS}
    if own["supply_block_frac"] >= 0.12:
        flags["SUPPLY_BLOCK"] = 1
    if cutoff >= 240 and own["avg_bank"] >= 1000.0:
        flags["HIGH_BANK"] = 1
    if cutoff >= 240 and own["sq"] < 65.0:
        flags["LOW_SQ"] = 1
    if cutoff >= 240 and own["supply_overbuild_frac"] >= 0.35:
        flags["SUPPLY_OVERBUILD"] = 1
    if own["tech_val"] >= enemy["tech_val"] + 500.0 and own["army_val"] < enemy["army_val"]:
        flags["TECH_SPRAWL"] = 1
    if own["prod_idle_sec"] >= 120.0 and own["avg_bank"] >= 350.0:
        flags["PROD_IDLE"] = 1
    if cutoff >= 450 and own["bases"] < 3.0 and (enemy["bases"] >= 3.0 or cutoff >= 540):
        flags["LATE_THIRD_BASE"] = 1
    if own["workers_lost"] >= 6.0 and cutoff <= 420:
        flags["EARLY_WORKER_LOSS"] = 1
    if own["army_lost"] >= 1000.0 and own["trade_eff"] < math.log(0.70):
        flags["POOR_TRADE"] = 1
    if enemy["workers"] >= 15.0 and own["workers"] < 0.80 * enemy["workers"]:
        flags["WORKER_DEFICIT"] = 1
    return flags


def execution_quality_score(snap: dict[str, float], cutoff: int) -> float:
    """Single-player macro execution quality (0..100), completely opponent- & result-blind.

    Designed for Pillar 2: should correlate with true player Elo across BOTH wins and losses.
    """
    score = 50.0
    # Spending quotient (typical range 50..110; pro ~85-105, weak bot ~45-65)
    score += max(-25.0, min(25.0, (snap["sq"] - 72.0) * 0.75))
    # Supply block penalty (0..20 pts)
    score -= min(20.0, snap["supply_block_frac"] * 80.0)
    # Idle tech production penalty (0..12 pts)
    score -= min(12.0, (snap["prod_idle_sec"] / 60.0) * 3.0)
    # Early supply overbuild penalty (0..8 pts)
    score -= min(8.0, snap["supply_overbuild_frac"] * 12.0)
    # Worker progression vs time-expected target (~8.5 workers/min + 12 start, capped at 72)
    expected_w = min(72.0, 12.0 + (cutoff / 60.0) * 8.5)
    w_ratio = snap["workers"] / max(1.0, expected_w)
    score += max(-15.0, min(15.0, (w_ratio - 0.85) * 35.0))
    return max(0.0, min(100.0, score))


def extract_pair_at(parsed: dict[str, Any], cutoff: int) -> dict[str, Any]:
    """Extract symmetric P1/P2 snapshots, flags, quality scores, and (P1 - P2) deltas at `cutoff`."""
    s1 = extract_player_snapshot(parsed, 1, cutoff)
    s2 = extract_player_snapshot(parsed, 2, cutoff)
    f1 = compute_player_flags(s1, s2, cutoff)
    f2 = compute_player_flags(s2, s1, cutoff)
    q1 = execution_quality_score(s1, cutoff)
    q2 = execution_quality_score(s2, cutoff)
    return {
        "cutoff": cutoff,
        "p1": s1,
        "p2": s2,
        "f1": f1,
        "f2": f2,
        "q1": q1,
        "q2": q2,
        "diff": {k: s1[k] - s2[k] for k in FEATURE_KEYS},
        "flag_diff": {k: float(f1[k] - f2[k]) for k in FLAG_KEYS},
    }
