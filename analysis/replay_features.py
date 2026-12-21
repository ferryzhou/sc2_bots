"""Result-blind, race-agnostic, symmetric SC2 replay feature & flag extractor.

Extracts per-player macro, engine ground-truth army/economy/loss stats, 60s
momentum trajectories, scale-invariant log-ratios, and leak-flag features at
arbitrary time cutoffs strictly using events <= cutoff (zero end-of-game
leakage). Works identically on bot replays (AI Arena / local) and human replays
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

PROD_STRUCTURES = {
    "Gateway", "WarpGate", "RoboticsFacility", "Stargate",
    "Barracks", "Factory", "Starport",
    "Hatchery", "Lair", "Hive",
}

AIR_UNITS = {
    "Phoenix", "VoidRay", "Oracle", "Carrier", "Tempest", "Mothership",
    "Mutalisk", "Corruptor", "BroodLord", "Viper",
    "VikingFighter", "Medivac", "Liberator", "LiberatorAG", "Banshee", "Raven", "Battlecruiser",
}

SPLASH_UNITS = {
    "Colossus", "HighTemplar", "Disruptor", "Archon",
    "Baneling", "LurkerMP", "LurkerMPBurrowed", "Infestor", "Ultralisk",
    "SiegeTank", "SiegeTankSieged", "SiegeTankSCBW", "SiegeTankSCBWSieged",
    "WidowMine", "WidowMineBurrowed", "Hellion", "Hellbat", "HellionTank",
    "Liberator", "LiberatorAG", "Ghost", "GhostAlternate",
}

ANTI_AIR_UNITS = {
    "Stalker", "Archon", "Phoenix", "VoidRay", "Carrier", "Tempest", "Sentry", "HighTemplar", "Mothership",
    "Queen", "Hydralisk", "Mutalisk", "Corruptor", "Infestor", "Viper",
    "Marine", "Ghost", "GhostAlternate", "Cyclone", "Thor", "ThorAP",
    "VikingFighter", "WidowMine", "WidowMineBurrowed", "Battlecruiser", "Liberator", "LiberatorAG",
}

ARMORED_GROUND_UNITS = {
    "Stalker", "Immortal", "Colossus", "Disruptor",
    "Marauder", "SiegeTank", "SiegeTankSieged", "Thor", "ThorAP", "Cyclone", "Hellbat",
    "Roach", "RoachBurrowed", "Ravager", "Ultralisk", "LurkerMP", "LurkerMPBurrowed",
}

LIGHT_GROUND_UNITS = {
    "Zealot", "Adept", "Sentry", "HighTemplar", "DarkTemplar",
    "Marine", "Reaper", "Hellion", "Ghost", "GhostAlternate",
    "Zergling", "Baneling", "Hydralisk", "Infestor",
}

ANTI_ARMORED_UNITS = {
    "Immortal", "VoidRay", "Tempest", "Disruptor", "Stalker",
    "Marauder", "SiegeTank", "SiegeTankSieged", "Cyclone", "Thor", "ThorAP", "LiberatorAG",
    "LurkerMP", "LurkerMPBurrowed", "Ravager", "BroodLord",
}

ANTI_LIGHT_UNITS = {
    "Colossus", "HighTemplar", "Archon", "Disruptor", "Oracle", "Adept",
    "Hellion", "Hellbat", "WidowMine", "WidowMineBurrowed", "SiegeTank", "SiegeTankSieged", "LiberatorAG", "Ghost", "GhostAlternate",
    "Baneling", "LurkerMP", "LurkerMPBurrowed", "Ultralisk",
}

SIEGE_ZONE_UNITS = {
    "Colossus", "Disruptor", "Tempest",
    "SiegeTank", "SiegeTankSieged", "LiberatorAG", "WidowMineBurrowed",
    "LurkerMP", "LurkerMPBurrowed", "BroodLord",
}

CLOAK_THREAT_UNITS = {
    "DarkTemplar", "Banshee", "LurkerMP", "LurkerMPBurrowed",
    "WidowMine", "WidowMineBurrowed", "Ghost", "GhostAlternate",
}

DETECTOR_VALUES: dict[str, float] = {
    "Observer": 100.0,
    "ObserverSiegeMode": 100.0,
    "Overseer": 150.0,
    "OverseerSiegeMode": 150.0,
    "Raven": 300.0,
    "PhotonCannon": 150.0,
    "MissileTurret": 100.0,
    "SporeCrawler": 125.0,
    "OrbitalCommand": 150.0,
}

STATIC_DEF_COSTS: dict[str, float] = {
    "ShieldBattery": 100.0,
    "PhotonCannon": 150.0,
    "Bunker": 100.0,
    "MissileTurret": 100.0,
    "PlanetaryFortress": 300.0,
    "SpineCrawler": 150.0,
    "SporeCrawler": 125.0,
}

COSMETIC_UPGRADE_PREFIXES = ("spray", "rewarddance", "gameheart", "skin")

COMBAT_UPGRADE_TOKENS = (
    "weaponslevel", "armorlevel", "shieldslevel",
    "infantryweapons", "infantryarmors", "vehicleweapons", "shipweapons", "vehicleandshiparmors",
    "meleeweapons", "missileweapons", "groundarmors", "flyerweapons", "flyerarmors",
)

# Per-player scalar features (strictly computed from events <= cutoff).
PLAYER_FEATURE_KEYS = [
    "workers",
    "bases",
    "bases_lost",
    "prod_buildings",
    "food_used",
    "food_made",
    "army_supply",
    "army_supply_frac",
    "income",
    "mined",
    "bank",
    "avg_bank",
    "sq",
    "active_army",
    "in_prog_army",
    "in_prog_eco",
    "eco_val",
    "net_worth",
    "total_wealth",
    "retention_ratio",
    "army_val",
    "army_made",
    "army_share",
    "air_army_val",
    "splash_val",
    "anti_air_val",
    "air_uncontested",
    "siege_zone_val",
    "anti_armored_edge",
    "anti_light_edge",
    "cloak_threat_val",
    "detector_val",
    "cloak_uncontested",
    "static_def_val",
    "tech_val",
    "upgrades",
    "combat_upgrades",
    "supply_block_frac",
    "supply_overbuild_frac",
    "workers_lost",
    "army_lost",
    "res_lost",
    "res_killed",
    "lost_eco",
    "killed_eco",
    "lost_tech",
    "trade_eff",
    "army_trade_eng",
    "total_trade_eff",
    "eco_trade_eff",
    "delta_army_60s",
    "delta_army_120s",
    "delta_net_worth_60s",
    "delta_net_worth_120s",
    "delta_workers_60s",
    "delta_supply_60s",
    "delta_income_60s",
    "recent_lost_60s",
    "recent_trade_60s",
    "recent_army_trade_60s",
    "recent_eco_trade_60s",
    "prod_idle_sec",
    "third_base_delay",
    # v4 spatial & map-control features (normalized by spawn_dist)
    "home_deaths_60s",
    "enemy_base_pressure_60s",
    "frontline_pos_60s",
    "frontline_pos_all",
    "proxy_closeness",
    "exp_spread",
    # v4/v5 peak-to-current drawdown features
    "army_drawdown",
    "worker_drawdown",
    "income_drawdown",
    "supply_drawdown",
    "net_worth_drawdown",
    "is_protoss",
    "is_terran",
    "is_zerg",
]

# Symmetric context keys (invariant to P1 <-> P2 swap, used by time/matchup-aware GBDT).
CONTEXT_KEYS = [
    "game_time_sec",
    "is_mirror",
    "has_protoss",
    "has_terran",
    "has_zerg",
]

# Optional load_level=4 action/ability features (APM, EPM, camera, macro & combat abilities).
ACTION_PLAYER_KEYS = [
    "apm",
    "epm",
    "camera_rate",
    "macro_ab_rate",
    "spell_ab_rate",
    "attack_cmd_rate",
    "apm_recent_60s",
]
ACTION_RATIO_KEYS = [
    "log_epm_ratio",
]
ACTION_FEATURE_KEYS = ACTION_PLAYER_KEYS + ACTION_RATIO_KEYS

MACRO_ABILITIES = {
    "SpawnLarva", "BuildCreepTumor", "CreepTumorQueen", "GenerateCreep",
    "ChronoBoostEnergyCost", "ChronoBoost",
    "CalldownMULE", "ScannerSweep", "SupplyDrop",
}

SPELL_ABILITIES = {
    "Blink", "PsiStorm", "ForceField", "GuardianShield", "Revelation", "PulsarBeamOn",
    "StasisWard", "Feedback", "PurificationNova", "GravitonBeam", "Recall", "MassRecall",
    "Stim", "Stimpack", "MedivacSpeedBoost", "UnloadTargetMedivac", "EMP", "Snipe",
    "Yamato", "SiegeMode", "Unsiege", "AntiArmorMissile", "InterferenceMatrix", "KD8Charge",
    "RavagerCorrosiveBile", "Transfusion", "FungalGrowth", "NeuralParasite", "Abduct",
    "BlindingCloud", "ParasiticBomb", "BurrowDown", "Explode",
}

# Scale-invariant, exact-antisymmetric P1 vs P2 log-ratio features.
RATIO_FEATURE_KEYS = [
    "log_active_army_ratio",
    "log_total_army_ratio",
    "log_supply_ratio",
    "log_food_made_ratio",
    "log_army_supply_ratio",
    "log_workers_ratio",
    "log_income_ratio",
    "log_net_worth_ratio",
    "log_total_wealth_ratio",
    "log_eco_val_ratio",
    "log_mined_ratio",
    "log_res_lost_ratio",
    "log_eco_lost_ratio",
    "log_prod_ratio",
    "log_splash_ratio",
    "log_air_ratio",
    "log_anti_armored_ratio",
    "log_anti_light_ratio",
    "log_static_def_ratio",
    "delta_log_net_worth_120s",
]

FEATURE_KEYS = PLAYER_FEATURE_KEYS + RATIO_FEATURE_KEYS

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


def load_replay_events(path: str | Path, include_actions: bool = False) -> dict[str, Any] | None:
    """Parse a replay at load_level=3 (or 4 when `include_actions=True`) into event tables.

    When `include_actions=True`, attempts `load_level=4` to extract APM, EPM,
    camera rate, and race macro/combat abilities, falling back cleanly to
    `load_level=3` on headless bot replays that raise ReadError at level 4.
    """
    r = None
    has_actions = False
    if include_actions:
        try:
            r = sc2reader.load_replay(str(path), load_level=4)
            has_actions = True
        except Exception:
            r = None
    if r is None:
        try:
            r = sc2reader.load_replay(str(path), load_level=3)
        except Exception:
            return None

    players = getattr(r, "players", []) or []
    if players and len(players) != 2:
        return None
    # Note: sc2reader's `r.game_length.seconds` is real-time seconds, whereas
    # `e.second` on tracker_events is Blizzard game-clock seconds (~1.4x Faster).
    # Use the max tracker event second so `length` matches `e.second` units and
    # never truncates the final ~29% of the replay!
    rt_len = int(getattr(getattr(r, "game_length", None), "seconds", 0) or 0)
    tracker_len = max((int(getattr(e, "second", 0) or 0) for e in r.tracker_events), default=0)
    length = max(tracker_len, rt_len)
    if length < 90:
        return None

    units: dict[int, list[Any]] = {}  # unit_id -> [owner_pid, name, born, died]
    init_by_pid: dict[int, list[tuple[int, str]]] = defaultdict(list)
    born_by_pid: dict[int, list[tuple[int, str]]] = defaultdict(list)
    init_locs: dict[int, list[tuple[int, str, float, float]]] = defaultdict(list)
    death_events: list[tuple[int, int, str, float, float]] = []  # (sec, owner_pid, name, x, y)
    pos_events: list[tuple[int, int, str, float, float, int]] = []  # (sec, owner_pid, name, x, y, uid)
    main_loc: dict[int, tuple[float, float]] = {}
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
                ex, ey = getattr(e, "x", None), getattr(e, "y", None)
                if ex is not None and ey is not None:
                    init_locs[owner].append((e.second, name, float(ex), float(ey)))
        elif ename == "UnitBornEvent":
            owner = getattr(e, "control_pid", None)
            name = getattr(getattr(e, "unit", None), "name", None) or getattr(e, "unit_type_name", None)
            if owner and name:
                units.setdefault(e.unit_id, [owner, name, e.second, None])
                born_by_pid[owner].append((e.second, name))
                if owner in (1, 2) and owner not in main_loc and name in TH_NAMES and e.second <= 10:
                    ex, ey = getattr(e, "x", None), getattr(e, "y", None)
                    if ex is not None and ey is not None:
                        main_loc[owner] = (float(ex), float(ey))
        elif ename == "UnitTypeChangeEvent":
            if e.unit_id in units:
                new_name = getattr(e, "unit_type_name", None)
                if new_name and not new_name.endswith("Cocoon") and not new_name.endswith("Burrowed"):
                    units[e.unit_id][1] = new_name
        elif ename == "UnitDiedEvent":
            if e.unit_id in units:
                units[e.unit_id][3] = e.second
                ex, ey = getattr(e, "x", None), getattr(e, "y", None)
                if ex is not None and ey is not None:
                    owner, uname = units[e.unit_id][0], units[e.unit_id][1]
                    if owner in (1, 2):
                        death_events.append((e.second, owner, uname, float(ex), float(ey)))
        elif ename == "UnitPositionsEvent":
            u_map = getattr(e, "units", None) or {}
            sec = int(getattr(e, "second", 0) or 0)
            for u_obj, xy in u_map.items():
                uid = getattr(u_obj, "id", None)
                if uid in units and xy and len(xy) >= 2:
                    owner, uname = units[uid][0], units[uid][1]
                    if owner in (1, 2):
                        pos_events.append((sec, owner, uname, float(xy[0]), float(xy[1]), int(uid)))
        elif ename == "PlayerStatsEvent":
            stats[e.pid].append(e)
        elif ename == "UpgradeCompleteEvent":
            n = getattr(e, "upgrade_type_name", "") or ""
            if n and not n.lower().startswith(COSMETIC_UPGRADE_PREFIXES):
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
        elif pinfo[pid]["race"] not in ("P", "T", "Z"):
            pinfo[pid]["race"] = _infer_race_from_units(units, pid)

    # Optional load_level=4 action/ability timelines (keyed by player.pid in {1, 2}).
    action_events: dict[int, list[tuple[int, str, str]]] = {1: [], 2: []}
    if has_actions:
        for ge in getattr(r, "game_events", ()) or ():
            pl = getattr(ge, "player", None)
            gpid = getattr(pl, "pid", None)
            if gpid not in (1, 2):
                continue
            gname = ge.name
            sec = int(getattr(ge, "second", 0) or 0)
            if gname == "CameraEvent":
                action_events[gpid].append((sec, "cam", ""))
            elif "CommandEvent" in gname:
                ab = getattr(ge, "ability_name", "") or ""
                action_events[gpid].append((sec, "cmd", ab))
            elif gname in ("SelectionEvent", "GetControlGroupEvent", "SetControlGroupEvent", "AddToControlGroupEvent"):
                action_events[gpid].append((sec, "sel", ""))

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
        "init_locs": init_locs,
        "death_events": death_events,
        "pos_events": pos_events,
        "main_loc": main_loc,
        "stats": stats,
        "upgrades": upgrades,
        "has_actions": has_actions,
        "action_events": action_events,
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


def _sum_fields(stats: dict[int, list[Any]], pid: int, t: int, f1: str, f2: str) -> float:
    return float(stat_at(stats, pid, t, f1, 0) + stat_at(stats, pid, t, f2, 0))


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
    food_used = float(stat_at(stats, pid, cutoff, "food_used", 0))
    food_made = float(stat_at(stats, pid, cutoff, "food_made", 0))
    army_supply = max(0.0, food_used - workers)
    income = _sum_fields(stats, pid, cutoff, "minerals_collection_rate", "vespene_collection_rate")

    m_coll, g_coll = collected_by(stats, pid, cutoff)
    mined = float(m_coll + g_coll)
    bank = _sum_fields(stats, pid, cutoff, "minerals_current", "vespene_current")

    # Engine ground-truth army, economy, tech, in-progress, and kill/loss totals.
    active_army = _sum_fields(stats, pid, cutoff, "minerals_used_active_forces", "vespene_used_active_forces")
    in_prog_army = _sum_fields(stats, pid, cutoff, "minerals_used_in_progress_army", "vespene_used_in_progress_army")
    in_prog_eco = _sum_fields(stats, pid, cutoff, "minerals_used_in_progress_economy", "vespene_used_in_progress_economy")
    eco_val = _sum_fields(stats, pid, cutoff, "minerals_used_current_economy", "vespene_used_current_economy")
    tech_val = _sum_fields(stats, pid, cutoff, "minerals_used_current_technology", "vespene_used_current_technology")
    net_worth = float(
        stat_at(stats, pid, cutoff, "resources_used_current", 0)
        + stat_at(stats, pid, cutoff, "resources_used_in_progress", 0)
    )
    total_wealth = net_worth + bank
    retention_ratio = net_worth / max(100.0, mined)

    res_lost = float(stat_at(stats, pid, cutoff, "resources_lost", 0))
    res_killed = float(stat_at(stats, pid, cutoff, "resources_killed", 0))
    lost_army_eng = _sum_fields(stats, pid, cutoff, "minerals_lost_army", "vespene_lost_army")
    killed_army_eng = _sum_fields(stats, pid, cutoff, "minerals_killed_army", "vespene_killed_army")
    lost_eco = _sum_fields(stats, pid, cutoff, "minerals_lost_economy", "vespene_lost_economy")
    killed_eco = _sum_fields(stats, pid, cutoff, "minerals_killed_economy", "vespene_killed_economy")
    lost_tech = _sum_fields(stats, pid, cutoff, "minerals_lost_technology", "vespene_lost_technology")
    army_trade_eng = math.log((killed_army_eng + 200.0) / (lost_army_eng + 200.0))
    total_trade_eff = math.log((res_killed + 250.0) / (res_lost + 250.0))
    eco_trade_eff = math.log((killed_eco + 150.0) / (lost_eco + 150.0))

    # 60s & 120s momentum trajectories.
    t_prev = max(0, cutoff - 60)
    t_prev120 = max(0, cutoff - 120)
    prev_army = _sum_fields(stats, pid, t_prev, "minerals_used_active_forces", "vespene_used_active_forces")
    prev_army120 = _sum_fields(stats, pid, t_prev120, "minerals_used_active_forces", "vespene_used_active_forces")
    prev_net_worth = float(
        stat_at(stats, pid, t_prev, "resources_used_current", 0)
        + stat_at(stats, pid, t_prev, "resources_used_in_progress", 0)
    )
    prev_net_worth120 = float(
        stat_at(stats, pid, t_prev120, "resources_used_current", 0)
        + stat_at(stats, pid, t_prev120, "resources_used_in_progress", 0)
    )
    prev_workers = float(stat_at(stats, pid, t_prev, "workers_active_count", 0))
    prev_supply = float(stat_at(stats, pid, t_prev, "food_used", 0))
    prev_income = _sum_fields(stats, pid, t_prev, "minerals_collection_rate", "vespene_collection_rate")
    prev_lost = float(stat_at(stats, pid, t_prev, "resources_lost", 0))
    prev_killed = float(stat_at(stats, pid, t_prev, "resources_killed", 0))
    prev_lost_army = _sum_fields(stats, pid, t_prev, "minerals_lost_army", "vespene_lost_army")
    prev_killed_army = _sum_fields(stats, pid, t_prev, "minerals_killed_army", "vespene_killed_army")
    prev_lost_eco = _sum_fields(stats, pid, t_prev, "minerals_lost_economy", "vespene_lost_economy")
    prev_killed_eco = _sum_fields(stats, pid, t_prev, "minerals_killed_economy", "vespene_killed_economy")

    delta_army_60s = active_army - prev_army
    delta_army_120s = active_army - prev_army120
    delta_net_worth_60s = net_worth - prev_net_worth
    delta_net_worth_120s = net_worth - prev_net_worth120
    delta_workers_60s = workers - prev_workers
    delta_supply_60s = food_used - prev_supply
    delta_income_60s = income - prev_income
    recent_lost_60s = max(0.0, res_lost - prev_lost)
    recent_killed_60s = max(0.0, res_killed - prev_killed)
    recent_trade_60s = math.log((recent_killed_60s + 150.0) / (recent_lost_60s + 150.0))
    recent_army_trade_60s = math.log(
        (max(0.0, killed_army_eng - prev_killed_army) + 150.0)
        / (max(0.0, lost_army_eng - prev_lost_army) + 150.0)
    )
    recent_eco_trade_60s = math.log(
        (max(0.0, killed_eco - prev_killed_eco) + 100.0)
        / (max(0.0, lost_eco - prev_lost_eco) + 100.0)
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
    supply_block_max_streak_sec = 0.0
    _sb_streak = 0.0
    _sb_prev_t: float | None = None
    for e in pre_max:
        if getattr(e, "food_used", 0) >= getattr(e, "food_made", 1):
            _sb_streak += float(e.second - _sb_prev_t) if _sb_prev_t is not None else 10.0
            if _sb_streak > supply_block_max_streak_sec:
                supply_block_max_streak_sec = _sb_streak
        else:
            _sb_streak = 0.0
        _sb_prev_t = float(e.second)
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
    upg_count = float(sum(1 for s, _ in upgrades[pid] if s <= cutoff))
    combat_upg = float(
        sum(
            1
            for s, n in upgrades[pid]
            if s <= cutoff and any(tok in n.lower() for tok in COMBAT_UPGRADE_TOKENS)
        )
    )

    # Alive composition buckets, production capacity, and townhalls lost.
    air_val = splash_val = aa_val = enemy_aa_val = 0.0
    siege_zone_val = anti_armored_val = anti_light_val = 0.0
    enemy_armored_val = enemy_light_val = 0.0
    cloak_threat_val = detector_val = enemy_detector_val = static_def_val = 0.0
    prod_buildings = 0.0
    bases_lost = 0.0
    for o, n, b, d in units.values():
        if b > cutoff:
            continue
        alive = d is None or d > cutoff
        if o == pid:
            if alive:
                if n in PROD_STRUCTURES:
                    prod_buildings += 1.0
                if n in DETECTOR_VALUES:
                    detector_val += DETECTOR_VALUES[n]
                if n in STATIC_DEF_COSTS:
                    static_def_val += STATIC_DEF_COSTS[n]
                uv = float(val(n))
                if uv > 0:
                    if n in AIR_UNITS:
                        air_val += uv
                    if n in SPLASH_UNITS:
                        splash_val += uv
                    if n in ANTI_AIR_UNITS:
                        aa_val += uv
                    if n in SIEGE_ZONE_UNITS:
                        siege_zone_val += uv
                    if n in ANTI_ARMORED_UNITS:
                        anti_armored_val += uv
                    if n in ANTI_LIGHT_UNITS:
                        anti_light_val += uv
                    if n in CLOAK_THREAT_UNITS:
                        cloak_threat_val += uv
            elif n in TH_NAMES:
                bases_lost += 1.0
        elif o == enemy and alive:
            if n in DETECTOR_VALUES:
                enemy_detector_val += DETECTOR_VALUES[n]
            uv = float(val(n))
            if uv > 0:
                if n in ANTI_AIR_UNITS:
                    enemy_aa_val += uv
                if n in ARMORED_GROUND_UNITS:
                    enemy_armored_val += uv
                if n in LIGHT_GROUND_UNITS:
                    enemy_light_val += uv

    air_uncontested = max(0.0, air_val - enemy_aa_val)
    cloak_uncontested = (
        cloak_threat_val
        if enemy_detector_val < 100.0
        else max(0.0, cloak_threat_val - enemy_detector_val)
    )
    anti_armored_edge = min(anti_armored_val, enemy_armored_val)
    anti_light_edge = min(anti_light_val, enemy_light_val)
    army_supply_frac = max(0.0, food_used - workers) / max(1.0, food_used)
    race = (parsed["players"].get(pid) or {}).get("race", "?")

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
    if len(exp_starts) >= 2:
        third_base_delay = float(max(0, exp_starts[1] - 330))
    elif cutoff >= 330:
        third_base_delay = float(cutoff - 330)
    else:
        third_base_delay = 0.0

    # v4 peak-to-current drawdowns up to cutoff (catches sudden army/worker collapses).
    peak_army = max(
        (
            float(getattr(e, "minerals_used_active_forces", 0) + getattr(e, "vespene_used_active_forces", 0))
            for e in stats[pid]
            if e.second <= cutoff
        ),
        default=0.0,
    )
    peak_workers = max((float(getattr(e, "workers_active_count", 0)) for e in stats[pid] if e.second <= cutoff), default=0.0)
    peak_income = max(
        (
            float(getattr(e, "minerals_collection_rate", 0) + getattr(e, "vespene_collection_rate", 0))
            for e in stats[pid]
            if e.second <= cutoff
        ),
        default=0.0,
    )
    peak_supply = max((float(getattr(e, "food_used", 0)) for e in stats[pid] if e.second <= cutoff), default=0.0)
    peak_net_worth = max(
        (
            float(getattr(e, "resources_used_current", 0) + getattr(e, "resources_used_in_progress", 0))
            for e in stats[pid]
            if e.second <= cutoff
        ),
        default=0.0,
    )
    army_drawdown = active_army / max(200.0, peak_army)
    worker_drawdown = workers / max(12.0, peak_workers)
    income_drawdown = income / max(400.0, peak_income)
    supply_drawdown = food_used / max(15.0, peak_supply)
    net_worth_drawdown = net_worth / max(500.0, peak_net_worth)

    # v4 spatial fight location, home-defense pressure, proxy closeness & expansion spread.
    home_deaths_60s = 0.0
    enemy_base_pressure_60s = 0.0
    frontline_pos_60s = 0.5
    frontline_pos_all = 0.5
    proxy_closeness = 0.0
    exp_spread = 0.0

    main_loc = parsed.get("main_loc") or {}
    if pid in main_loc and enemy in main_loc:
        mx, my = main_loc[pid]
        ex, ey = main_loc[enemy]
        spawn_dist = max(20.0, math.hypot(ex - mx, ey - my))
        home_r = 0.28 * spawn_dist

        w_sum_60 = pos_sum_60 = 0.0
        w_sum_all = pos_sum_all = 0.0
        for d_sec, d_owner, d_name, dx, dy in parsed.get("death_events") or ():
            if d_sec > cutoff:
                break
            dv = float(val(d_name))
            if dv <= 0.0:
                continue
            d_own = math.hypot(dx - mx, dy - my)
            d_en = math.hypot(dx - ex, dy - ey)
            # Normalized position along own_main (0.0) -> enemy_main (1.0)
            pos = d_own / max(1.0, d_own + d_en)
            w_sum_all += dv
            pos_sum_all += dv * pos
            if d_sec > cutoff - 60:
                w_sum_60 += dv
                pos_sum_60 += dv * pos
                if d_owner == pid and d_own <= home_r:
                    home_deaths_60s += dv
                elif d_owner == enemy and d_en <= home_r:
                    enemy_base_pressure_60s += dv
        if w_sum_60 > 0.0:
            frontline_pos_60s = pos_sum_60 / w_sum_60
        if w_sum_all > 0.0:
            frontline_pos_all = pos_sum_all / w_sum_all

        # Proxy closeness: earliest forward structure built closer than mid-map to enemy main before 5:00
        min_en_ratio = 1.0
        max_exp_ratio = 0.0
        for i_sec, i_name, ix, iy in (parsed.get("init_locs") or {}).get(pid, ()):
            if i_sec > cutoff:
                break
            if i_sec <= 300:
                r_en = math.hypot(ix - ex, iy - ey) / spawn_dist
                if r_en < min_en_ratio:
                    min_en_ratio = r_en
            if i_name in TH_NAMES:
                r_own = math.hypot(ix - mx, iy - my) / spawn_dist
                if r_own > max_exp_ratio:
                    max_exp_ratio = r_own
        proxy_closeness = max(0.0, 0.55 - min_en_ratio)
        exp_spread = max_exp_ratio

    # Optional load_level=4 action/ability rates up to cutoff (zeros if level 3).
    apm = epm = camera_rate = macro_ab_rate = spell_ab_rate = attack_cmd_rate = apm_recent_60s = 0.0
    if parsed.get("has_actions"):
        mins = max(1.0 / 60.0, cutoff / 60.0)
        n_act = n_cmd = n_cam = n_mac = n_spl = n_atk = n_rec = 0
        for asec, kind, ab in (parsed.get("action_events") or {}).get(pid, ()):
            if asec > cutoff:
                break
            if kind == "cam":
                n_cam += 1
            else:
                n_act += 1
                if asec > cutoff - 60:
                    n_rec += 1
                if kind == "cmd":
                    n_cmd += 1
                    if ab in MACRO_ABILITIES:
                        n_mac += 1
                    elif ab in SPELL_ABILITIES:
                        n_spl += 1
                    elif ab == "Attack":
                        n_atk += 1
        apm = n_act / mins
        epm = n_cmd / mins
        camera_rate = n_cam / mins
        macro_ab_rate = n_mac / mins
        spell_ab_rate = n_spl / mins
        attack_cmd_rate = n_atk / mins
        apm_recent_60s = float(n_rec)

    return {
        "workers": workers,
        "bases": bases,
        "bases_lost": bases_lost,
        "prod_buildings": prod_buildings,
        "food_used": food_used,
        "food_made": food_made,
        "army_supply": army_supply,
        "army_supply_frac": army_supply_frac,
        "income": income,
        "mined": mined,
        "bank": bank,
        "avg_bank": avg_bank,
        "sq": sq,
        "active_army": active_army,
        "in_prog_army": in_prog_army,
        "in_prog_eco": in_prog_eco,
        "eco_val": eco_val,
        "net_worth": net_worth,
        "total_wealth": total_wealth,
        "retention_ratio": retention_ratio,
        "army_val": float(army_v),
        "army_made": army_made,
        "army_share": army_share,
        "air_army_val": air_val,
        "splash_val": splash_val,
        "anti_air_val": aa_val,
        "air_uncontested": air_uncontested,
        "siege_zone_val": siege_zone_val,
        "anti_armored_edge": anti_armored_edge,
        "anti_light_edge": anti_light_edge,
        "cloak_threat_val": cloak_threat_val,
        "detector_val": detector_val,
        "cloak_uncontested": cloak_uncontested,
        "static_def_val": static_def_val,
        "tech_val": tech_val,
        "upgrades": upg_count,
        "combat_upgrades": combat_upg,
        "supply_block_frac": supply_block_frac,
        "supply_overbuild_frac": supply_overbuild_frac,
        "workers_lost": workers_lost,
        "army_lost": float(our_lost),
        "res_lost": res_lost,
        "res_killed": res_killed,
        "lost_eco": lost_eco,
        "killed_eco": killed_eco,
        "lost_tech": lost_tech,
        "trade_eff": trade_eff,
        "army_trade_eng": army_trade_eng,
        "total_trade_eff": total_trade_eff,
        "eco_trade_eff": eco_trade_eff,
        "delta_army_60s": delta_army_60s,
        "delta_army_120s": delta_army_120s,
        "delta_net_worth_60s": delta_net_worth_60s,
        "delta_net_worth_120s": delta_net_worth_120s,
        "delta_workers_60s": delta_workers_60s,
        "delta_supply_60s": delta_supply_60s,
        "delta_income_60s": delta_income_60s,
        "recent_lost_60s": recent_lost_60s,
        "recent_trade_60s": recent_trade_60s,
        "recent_army_trade_60s": recent_army_trade_60s,
        "recent_eco_trade_60s": recent_eco_trade_60s,
        "prod_idle_sec": prod_idle,
        "third_base_delay": third_base_delay,
        "home_deaths_60s": home_deaths_60s,
        "enemy_base_pressure_60s": enemy_base_pressure_60s,
        "frontline_pos_60s": frontline_pos_60s,
        "frontline_pos_all": frontline_pos_all,
        "proxy_closeness": proxy_closeness,
        "exp_spread": exp_spread,
        "army_drawdown": army_drawdown,
        "worker_drawdown": worker_drawdown,
        "income_drawdown": income_drawdown,
        "supply_drawdown": supply_drawdown,
        "net_worth_drawdown": net_worth_drawdown,
        "supply_block_max_streak_sec": supply_block_max_streak_sec,
        "_prev_net_worth120": prev_net_worth120,
        "apm": apm,
        "epm": epm,
        "camera_rate": camera_rate,
        "macro_ab_rate": macro_ab_rate,
        "spell_ab_rate": spell_ab_rate,
        "attack_cmd_rate": attack_cmd_rate,
        "apm_recent_60s": apm_recent_60s,
        "is_protoss": 1.0 if race == "P" else 0.0,
        "is_terran": 1.0 if race == "T" else 0.0,
        "is_zerg": 1.0 if race == "Z" else 0.0,
    }


def compute_player_flags(
    own: dict[str, float], enemy: dict[str, float], cutoff: int
) -> dict[str, int]:
    """Compute discrete leak/bug flags for `own` at `cutoff` (result-blind)."""
    flags = {k: 0 for k in FLAG_KEYS}
    if own["supply_block_frac"] >= 0.20 or own.get("supply_block_max_streak_sec", 0.0) >= 60.0:
        flags["SUPPLY_BLOCK"] = 1
    if cutoff >= 240 and own["avg_bank"] >= 1000.0:
        flags["HIGH_BANK"] = 1
    if cutoff >= 240 and own["sq"] < 65.0:
        flags["LOW_SQ"] = 1
    if cutoff >= 240 and own["supply_overbuild_frac"] >= 0.35:
        flags["SUPPLY_OVERBUILD"] = 1
    if (
        own["food_used"] < 170.0
        and own["tech_val"] >= enemy["tech_val"] + 500.0
        and own["active_army"] < 0.75 * enemy["active_army"]
    ):
        flags["TECH_SPRAWL"] = 1
    if (
        own["food_used"] < 170.0
        and own["prod_idle_sec"] >= 120.0
        and own["avg_bank"] >= 500.0
        and own["active_army"] < enemy["active_army"]
    ):
        flags["PROD_IDLE"] = 1
    if cutoff >= 450 and own["bases"] < 3.0 and (enemy["bases"] >= 3.0 or cutoff >= 540):
        flags["LATE_THIRD_BASE"] = 1
    if own["workers_lost"] >= 6.0 and cutoff <= 420:
        flags["EARLY_WORKER_LOSS"] = 1
    if own["res_lost"] >= 1000.0 and own["total_trade_eff"] < math.log(0.70):
        flags["POOR_TRADE"] = 1
    if enemy["workers"] >= 15.0 and own["workers"] < 0.80 * enemy["workers"]:
        flags["WORKER_DEFICIT"] = 1
    return flags


def execution_quality_score(snap: dict[str, float], cutoff: int) -> float:
    """Single-player unforced-error macro hygiene (0..100), opponent- & result-blind.

    Excludes opponent-suppressed metrics (workers/bases) and measures only
    unforced macro leaks normalized to the player's own income: floating bank
    relative to income, supply blocks, early supply overbuild, and idle tech
    production. Best used as a wins-only cleanliness check.
    """
    bank_ratio = snap["avg_bank"] / max(300.0, snap["income"])
    score = 100.0
    score -= min(35.0, bank_ratio * 28.0)
    score -= min(30.0, snap["supply_block_frac"] * 120.0)
    score -= min(20.0, snap["supply_overbuild_frac"] * 35.0)
    score -= min(15.0, (snap["prod_idle_sec"] / 60.0) * 3.5)
    return max(0.0, min(100.0, score))


def _log_ratio(a: float, b: float, pad: float) -> float:
    return math.log(max(0.0, a) + pad) - math.log(max(0.0, b) + pad)


def extract_pair_at(parsed: dict[str, Any], cutoff: int) -> dict[str, Any]:
    """Extract symmetric P1/P2 snapshots, flags, quality scores, and antisymmetric diffs at `cutoff`."""
    s1 = extract_player_snapshot(parsed, 1, cutoff)
    s2 = extract_player_snapshot(parsed, 2, cutoff)
    f1 = compute_player_flags(s1, s2, cutoff)
    f2 = compute_player_flags(s2, s1, cutoff)
    q1 = execution_quality_score(s1, cutoff)
    q2 = execution_quality_score(s2, cutoff)

    diff = {k: s1[k] - s2[k] for k in PLAYER_FEATURE_KEYS}
    diff["log_active_army_ratio"] = _log_ratio(s1["active_army"], s2["active_army"], 200.0)
    diff["log_total_army_ratio"] = _log_ratio(
        s1["active_army"] + s1["in_prog_army"],
        s2["active_army"] + s2["in_prog_army"],
        200.0,
    )
    diff["log_supply_ratio"] = _log_ratio(s1["food_used"], s2["food_used"], 10.0)
    diff["log_food_made_ratio"] = _log_ratio(s1["food_made"], s2["food_made"], 10.0)
    diff["log_army_supply_ratio"] = _log_ratio(s1["army_supply"], s2["army_supply"], 10.0)
    diff["log_workers_ratio"] = _log_ratio(s1["workers"], s2["workers"], 5.0)
    diff["log_income_ratio"] = _log_ratio(s1["income"], s2["income"], 200.0)
    diff["log_net_worth_ratio"] = _log_ratio(s1["net_worth"], s2["net_worth"], 500.0)
    diff["log_total_wealth_ratio"] = _log_ratio(s1["total_wealth"], s2["total_wealth"], 500.0)
    diff["log_eco_val_ratio"] = _log_ratio(s1["eco_val"], s2["eco_val"], 300.0)
    diff["log_mined_ratio"] = _log_ratio(s1["mined"], s2["mined"], 500.0)
    diff["log_res_lost_ratio"] = _log_ratio(s1["res_lost"], s2["res_lost"], 200.0)
    diff["log_eco_lost_ratio"] = _log_ratio(s1["lost_eco"], s2["lost_eco"], 150.0)
    diff["log_prod_ratio"] = _log_ratio(s1["prod_buildings"], s2["prod_buildings"], 2.0)
    diff["log_splash_ratio"] = _log_ratio(s1["splash_val"], s2["splash_val"], 250.0)
    diff["log_air_ratio"] = _log_ratio(s1["air_army_val"], s2["air_army_val"], 250.0)
    diff["log_anti_armored_ratio"] = _log_ratio(s1["anti_armored_edge"], s2["anti_armored_edge"], 250.0)
    diff["log_anti_light_ratio"] = _log_ratio(s1["anti_light_edge"], s2["anti_light_edge"], 250.0)
    diff["log_static_def_ratio"] = _log_ratio(s1["static_def_val"], s2["static_def_val"], 150.0)
    diff["delta_log_net_worth_120s"] = (
        diff["log_net_worth_ratio"]
        - _log_ratio(s1["_prev_net_worth120"], s2["_prev_net_worth120"], 500.0)
    )
    # Only emit action_diff when BOTH players have recorded action streams
    # (prevents zero-EPM computer AI opponents from creating a spurious shortcut).
    if s1["epm"] > 0.0 and s2["epm"] > 0.0:
        action_diff = {k: s1[k] - s2[k] for k in ACTION_PLAYER_KEYS}
        action_diff["log_epm_ratio"] = _log_ratio(s1["epm"], s2["epm"], 10.0)
    else:
        action_diff = {k: 0.0 for k in ACTION_FEATURE_KEYS}

    r1 = (parsed["players"].get(1) or {}).get("race", "?")
    r2 = (parsed["players"].get(2) or {}).get("race", "?")
    context = {
        "game_time_sec": float(cutoff),
        "is_mirror": 1.0 if r1 == r2 else 0.0,
        "has_protoss": 1.0 if "P" in (r1, r2) else 0.0,
        "has_terran": 1.0 if "T" in (r1, r2) else 0.0,
        "has_zerg": 1.0 if "Z" in (r1, r2) else 0.0,
    }

    return {
        "cutoff": cutoff,
        "p1": s1,
        "p2": s2,
        "f1": f1,
        "f2": f2,
        "q1": q1,
        "q2": q2,
        "diff": diff,
        "action_diff": action_diff,
        "context": context,
        "flag_diff": {k: float(f1[k] - f2[k]) for k in FLAG_KEYS},
    }
