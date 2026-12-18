"""Bootstrap OvermindBot's offline RL dataset from public AI Arena Zerg replays.

Two subcommands:
  1. `download`: Fetch recent replays for top AI Arena Zerg bots into
     `overmind/data/replays/`.
  2. `convert`:  Parse `.SC2Replay` files via `sc2reader` (`load_level=3`) into
     our exact 36-dim MacroSnapshot + 12-action MacroAction + valid_mask JSONL
     trajectories under `overmind/data/trajectories/bootstrap_<stem>.jsonl`.

Usage:
    AIARENA_API_TOKEN=... /home/antigravity/venv/bin/python -m overmind.train.import_replays \
        download --bot-ids 101,202 --limit-per-bot 25 --wins-only
    /home/antigravity/venv/bin/python -m overmind.train.import_replays convert
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from pathlib import Path
from typing import Any, Optional

from overmind.bot.intel import UNIT_VALUES
from overmind.bot.rl_schema import (
    MacroAction,
    MacroSnapshot,
    Posture,
    TechTarget,
    compute_step_reward,
    encode_target_bases,
    encode_target_gas,
    factorized_to_joint,
    valid_action_mask,
)

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
REPLAY_DIR = REPO_ROOT / "overmind" / "data" / "replays"
TRAJ_DIR = REPO_ROOT / "overmind" / "data" / "bootstrap_trajectories"

TOWNHALLS = {
    "HATCHERY",
    "LAIR",
    "HIVE",
    "COMMANDCENTER",
    "ORBITALCOMMAND",
    "PLANETARYFORTRESS",
    "NEXUS",
}
WORKERS = {"DRONE", "SCV", "PROBE"}
FAST_HARASS_UNITS = {"ZERGLING", "MUTALISK", "BANELING"}
REMOTE_KILL_DIST = 35.0
NON_ARMY = WORKERS | {
    "OVERLORD",
    "OVERSEER",
    "LARVA",
    "EGG",
    "BROODLING",
    "MULE",
    "INTERCEPTOR",
    "AUTOTURRET",
    "LOCUSTMP",
    "OBSERVER",
    "CREEPTUMOR",
    "CREEPTUMORBURROWED",
    "CREEPTUMORQUEEN",
}
AIR_UNITS = {
    "MUTALISK",
    "CORRUPTOR",
    "BROODLORD",
    "VIPER",
    "MEDIVAC",
    "VIKINGFIGHTER",
    "LIBERATOR",
    "BANSHEE",
    "RAVEN",
    "BATTLECRUISER",
    "PHOENIX",
    "VOIDRAY",
    "ORACLE",
    "CARRIER",
    "TEMPEST",
    "MOTHERSHIP",
    "WARPPRISM",
}
LIGHT_UNITS = {
    "ZERGLING",
    "BANELING",
    "HYDRALISK",
    "MUTALISK",
    "MARINE",
    "REAPER",
    "HELLION",
    "HELLBAT",
    "WIDOWMINE",
    "BANSHEE",
    "ZEALOT",
    "ADEPT",
    "SENTRY",
    "HIGHTEMPLAR",
    "DARKTEMPLAR",
    "PHOENIX",
    "ORACLE",
}
ARMORED_UNITS = {
    "ROACH",
    "LURKERMP",
    "CORRUPTOR",
    "ULTRALISK",
    "BROODLORD",
    "MARAUDER",
    "SIEGETANK",
    "SIEGETANKSIEGED",
    "CYCLONE",
    "THOR",
    "VIKINGFIGHTER",
    "BATTLECRUISER",
    "STALKER",
    "IMMORTAL",
    "COLOSSUS",
    "VOIDRAY",
    "CARRIER",
    "TEMPEST",
    "MOTHERSHIP",
}


def _patch_sc2reader() -> Any:
    """Import sc2reader with the repo's AI Arena cache_handles shim."""
    analysis_dir = str(REPO_ROOT / "analysis")
    if analysis_dir not in sys.path:
        sys.path.insert(0, analysis_dir)
    import principle_analyzer  # noqa: F401 - applies patch_sc2reader_for_arena()
    import sc2reader

    return sc2reader


def _dist(p1: tuple[float, float], p2: tuple[float, float]) -> float:
    return math.hypot(p1[0] - p2[0], p1[1] - p2[1])


def _infer_action(
    window_births: dict[str, int],
    window_inits: dict[str, int],
    snap: MacroSnapshot,
    had_remote_enemy_deaths: bool,
) -> MacroAction:
    """Infer the highest-priority MacroAction executed during [t, t+10s)."""
    # 1. Immediate rush defense
    if (
        window_inits.get("SPINECRAWLER", 0) > 0
        or window_inits.get("SPORECRAWLER", 0) > 0
        or (snap.enemy_threat_at_home >= 350.0 and snap.own_army_value < snap.enemy_threat_at_home * 1.2)
    ):
        return MacroAction.DEFEND_RUSH

    # 2. Tech transitions & expansions
    if window_inits.get("HATCHERY", 0) > 0:
        return MacroAction.EXPAND_MACRO
    if window_inits.get("SPIRE", 0) > 0 or window_inits.get("GREATERSPIRE", 0) > 0:
        return MacroAction.TECH_SPIRE_ANTI_AIR
    if window_inits.get("HYDRALISKDEN", 0) > 0 or window_inits.get("LURKERDENMP", 0) > 0:
        return MacroAction.TECH_HYDRA_LURKER
    if window_inits.get("BANELINGNEST", 0) > 0:
        return MacroAction.TECH_LING_BANE
    if window_inits.get("ROACHWARREN", 0) > 0 or window_inits.get("LAIR", 0) > 0:
        return MacroAction.TECH_LAIR_ROACH

    # 3. Larva spending mix (prioritize actual unit production before fallback)
    drones = window_births.get("DRONE", 0)
    lings = window_births.get("ZERGLING", 0) + window_births.get("BANELING", 0) * 2
    roaches = window_births.get("ROACH", 0) + window_births.get("RAVAGER", 0)
    hydras = window_births.get("HYDRALISK", 0) + window_births.get("LURKERMP", 0)
    air = window_births.get("MUTALISK", 0) + window_births.get("CORRUPTOR", 0)

    if air >= 1 and snap.has_lair:
        return MacroAction.TECH_SPIRE_ANTI_AIR
    if hydras >= 1 and (snap.has_hydra_den or snap.has_roach_warren):
        return MacroAction.ARMY_ROACH_HYDRA
    if roaches >= 1 and snap.has_roach_warren:
        return MacroAction.ARMY_ROACH_RAVAGER
    if lings >= 2 and snap.has_pool:
        return MacroAction.ARMY_LING_BANE
    if drones >= 2:
        return MacroAction.DRONE_GREED if snap.workers < 66 else MacroAction.DRONE_SAFE

    # 4. Active offensive engagement only when not actively producing units
    if had_remote_enemy_deaths and snap.own_army_value >= 1400.0:
        return MacroAction.ATTACK_TIMING
    if drones >= 1:
        return MacroAction.DRONE_SAFE
    return MacroAction.ARMY_ROACH_HYDRA if snap.has_hydra_den else (
        MacroAction.ARMY_ROACH_RAVAGER if snap.has_roach_warren else MacroAction.DRONE_SAFE
    )


def _infer_factorized_decision(
    window_births: dict[str, int],
    window_inits: dict[str, int],
    snap: MacroSnapshot,
    had_remote_enemy_deaths: bool,
    fallback_tech: TechTarget,
) -> tuple[Posture, TechTarget]:
    """Infer balanced (Posture[3], TechTarget[4]) on every 10s step."""
    # 1. Posture (orthogonal to TechTarget)
    if (
        window_inits.get("SPINECRAWLER", 0) > 0
        or window_inits.get("SPORECRAWLER", 0) > 0
        or (snap.enemy_threat_at_home >= 350.0 and snap.own_army_value < snap.enemy_threat_at_home * 1.25)
    ):
        posture = Posture.DEFEND
    elif had_remote_enemy_deaths and snap.own_army_value >= 800.0:
        posture = Posture.ATTACK
    else:
        posture = Posture.MACRO_EXPAND

    # 2. TechTarget: dense label from current tech/production/composition, or opening commitment
    air_born = window_births.get("MUTALISK", 0) + window_births.get("CORRUPTOR", 0)
    hydra_born = window_births.get("HYDRALISK", 0) + window_births.get("LURKERMP", 0)
    roach_born = window_births.get("ROACH", 0) + window_births.get("RAVAGER", 0)
    bane_born = window_births.get("BANELING", 0) + window_inits.get("BANELING", 0)

    if (
        window_inits.get("SPIRE", 0) > 0
        or window_inits.get("GREATERSPIRE", 0) > 0
        or air_born >= 1
        or (snap.has_spire and snap.own_air_ratio >= 0.25)
    ):
        tech = TechTarget.SPIRE
    elif (
        window_inits.get("HYDRALISKDEN", 0) > 0
        or window_inits.get("LURKERDENMP", 0) > 0
        or hydra_born >= 1
        or snap.has_hydra_den
    ):
        tech = TechTarget.ROACH_HYDRA
    elif (
        window_inits.get("ROACHWARREN", 0) > 0
        or roach_born >= 1
        or snap.has_roach_warren
    ):
        tech = TechTarget.ROACH_RAVAGER
    elif (
        window_inits.get("BANELINGNEST", 0) > 0
        or bane_born >= 1
        or snap.has_bane_nest
    ):
        tech = TechTarget.LING_BANE
    else:
        tech = fallback_tech

    return posture, tech


def _detect_harass_window(
    posture: Posture,
    snap: MacroSnapshot,
    enemy_worker_kills_remote: int,
    had_remote_fast_kills: bool = False,
    had_remote_core_kills: bool = False,
    had_remote_combat_kills: bool = False,
) -> bool:
    """Detect a clean harass window without altering 3-class Posture labels.

    Returns True when not in DEFEND and either:
      1. At least one enemy worker (SCV/Probe/Drone) was killed remotely
         (dist(pos, own_home) > REMOTE_KILL_DIST), OR
      2. A small fast-unit raid (Zergling/Mutalisk/Baneling) scored remote
         combat kills while own_army_value < 2200 or the main non-raid army
         is not committed to the remote engagement.
    """
    if posture == Posture.DEFEND:
        return False
    if enemy_worker_kills_remote >= 1:
        return True
    if had_remote_fast_kills:
        if snap.own_army_value < 2200.0:
            return True
        fast_share = snap.own_ling_ratio + snap.own_air_ratio
        if not had_remote_core_kills and fast_share < 0.55:
            return True
    elif had_remote_combat_kills and snap.own_army_value < 2200.0:
        if (snap.own_ling_ratio + snap.own_air_ratio) >= 0.45:
            return True
    return False


def _extract_players(replay: Any) -> list[dict]:
    """Extract [{pid, name, race, won}] from replay.details (works on AI Arena load_level=3)."""
    details = replay.raw_data.get("replay.details", {})
    raw_players = details.get("players", [])
    out: list[dict] = []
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


def convert_replay(replay_path: Path, sc2reader_mod: Any, step_sec: float = 10.0) -> list[dict]:
    """Convert one SC2Replay into 0, 1, or 2 Zerg trajectory dicts (2 in ZvZ)."""
    replay = sc2reader_mod.load_replay(str(replay_path), load_level=3)
    players = _extract_players(replay)
    if len(players) != 2:
        return []
    if not any(p["won"] for p in players):
        return []

    # Collect tracker events sorted by second
    events = sorted(replay.tracker_events, key=lambda e: getattr(e, "second", 0))
    if not events:
        return []
    duration = float(getattr(events[-1], "second", 0))
    if duration < 90.0:
        return []

    # Track unit lifecycle per pid: unit_id -> (name, pos, is_done)
    alive: dict[int, dict[int, tuple[str, tuple[float, float], bool]]] = {1: {}, 2: {}}
    stats: dict[int, dict[str, float]] = {
        1: {"minerals": 50.0, "vespene": 0.0, "supply_used": 12.0, "supply_cap": 14.0},
        2: {"minerals": 50.0, "vespene": 0.0, "supply_used": 12.0, "supply_cap": 14.0},
    }
    upgrades: dict[int, int] = {1: 0, 2: 0}
    home_pos: dict[int, tuple[float, float]] = {1: (0.0, 0.0), 2: (0.0, 0.0)}

    # Pre-index events by 10-second bucket
    max_t = int(duration // step_sec) * int(step_sec)
    ev_idx = 0
    num_ev = len(events)

    per_pid_snaps: dict[int, list[MacroSnapshot]] = {1: [], 2: []}
    per_pid_births: dict[int, list[dict[str, int]]] = {1: [], 2: []}
    per_pid_inits: dict[int, list[dict[str, int]]] = {1: [], 2: []}
    per_pid_remote_kills: dict[int, list[bool]] = {1: [], 2: []}
    per_pid_remote_worker_kills: dict[int, list[int]] = {1: [], 2: []}
    per_pid_remote_fast_kills: dict[int, list[bool]] = {1: [], 2: []}
    per_pid_remote_core_kills: dict[int, list[bool]] = {1: [], 2: []}
    per_pid_total_bases: dict[int, list[int]] = {1: [], 2: []}
    per_pid_extractors: dict[int, list[int]] = {1: [], 2: []}

    for t in range(0, max_t + 1, int(step_sec)):
        births: dict[int, dict[str, int]] = {1: {}, 2: {}}
        inits: dict[int, dict[str, int]] = {1: {}, 2: {}}
        remote_kills: dict[int, bool] = {1: False, 2: False}
        remote_worker_kills: dict[int, int] = {1: 0, 2: 0}
        remote_fast_kills: dict[int, bool] = {1: False, 2: False}
        remote_core_kills: dict[int, bool] = {1: False, 2: False}

        while ev_idx < num_ev and getattr(events[ev_idx], "second", 0) <= t:
            ev = events[ev_idx]
            ev_idx += 1
            ename = ev.name

            if ename == "PlayerStatsEvent" and ev.pid in (1, 2):
                stats[ev.pid] = {
                    "minerals": float(getattr(ev, "minerals_current", 0)),
                    "vespene": float(getattr(ev, "vespene_current", 0)),
                    "supply_used": float(getattr(ev, "food_used", 12)),
                    "supply_cap": float(getattr(ev, "food_made", 14)),
                }
            elif ename == "UnitBornEvent" and ev.control_pid in (1, 2):
                pid = ev.control_pid
                uname = str(ev.unit_type_name).upper()
                pos = (float(getattr(ev, "x", 0)), float(getattr(ev, "y", 0)))
                alive[pid][ev.unit_id] = (uname, pos, True)
                if uname in TOWNHALLS and home_pos[pid] == (0.0, 0.0):
                    home_pos[pid] = pos
                if t > 0:
                    births[pid][uname] = births[pid].get(uname, 0) + 1
            elif ename == "UnitInitEvent" and ev.control_pid in (1, 2):
                pid = ev.control_pid
                uname = str(ev.unit_type_name).upper()
                pos = (float(getattr(ev, "x", 0)), float(getattr(ev, "y", 0)))
                alive[pid][ev.unit_id] = (uname, pos, False)
                inits[pid][uname] = inits[pid].get(uname, 0) + 1
            elif ename == "UnitDoneEvent":
                for pid in (1, 2):
                    if ev.unit_id in alive[pid]:
                        uname, pos, _ = alive[pid][ev.unit_id]
                        alive[pid][ev.unit_id] = (uname, pos, True)
            elif ename == "UnitTypeChangeEvent":
                new_name = str(ev.unit_type_name).upper()
                for pid in (1, 2):
                    if ev.unit_id in alive[pid]:
                        _, pos, done = alive[pid][ev.unit_id]
                        alive[pid][ev.unit_id] = (new_name, pos, done)
                        if new_name in ("LAIR", "HIVE", "RAVAGER", "BANELING", "LURKERMP"):
                            inits[pid][new_name] = inits[pid].get(new_name, 0) + 1
            elif ename == "UnitDiedEvent":
                pos = (float(getattr(ev, "x", 0)), float(getattr(ev, "y", 0)))
                killer_pid = getattr(ev, "killing_player_id", None)
                if killer_pid is None:
                    killer_pid = getattr(ev, "killer_pid", None)
                ku = getattr(ev, "killing_unit", None)
                ku_name = str(getattr(ku, "name", "")).upper() if ku is not None else ""
                ku_id = getattr(ev, "killing_unit_id", None)
                for pid in (1, 2):
                    if ev.unit_id in alive[pid]:
                        uname, _, _ = alive[pid].pop(ev.unit_id)
                        other = 2 if pid == 1 else 1
                        if _dist(pos, home_pos[other]) > REMOTE_KILL_DIST:
                            if uname in WORKERS:
                                if killer_pid == other:
                                    remote_worker_kills[other] += 1
                            elif uname not in NON_ARMY:
                                remote_kills[other] = True
                                resolved_ku = ku_name
                                if not resolved_ku and ku_id in alive[other]:
                                    resolved_ku = alive[other][ku_id][0]
                                if resolved_ku in FAST_HARASS_UNITS:
                                    remote_fast_kills[other] = True
                                elif resolved_ku:
                                    remote_core_kills[other] = True
            elif ename == "UpgradeCompleteEvent" and ev.pid in (1, 2):
                if not str(getattr(ev, "upgrade_type_name", "")).startswith("Spray"):
                    upgrades[ev.pid] += 1

        # Build snapshot for each Zerg player at timestamp t
        for p in players:
            if p["race"] != "Zerg":
                continue
            pid = p["pid"]
            opp_pid = 2 if pid == 1 else 1
            opp_player = next(op for op in players if op["pid"] == opp_pid)

            own_units = alive[pid].values()
            opp_units = alive[opp_pid].values()

            workers = sum(1 for n, _, d in own_units if n == "DRONE" and d)
            bases = sum(1 for n, _, d in own_units if n in ("HATCHERY", "LAIR", "HIVE") and d)
            extractors = sum(1 for n, _, d in own_units if n == "EXTRACTOR" and d)
            queens = sum(1 for n, _, d in own_units if n == "QUEEN" and d)
            static_def = sum(1 for n, _, d in own_units if n in ("SPINECRAWLER", "SPORECRAWLER") and d)

            ready_names = {n for n, _, d in own_units if d}
            own_val = ling_v = roach_v = hydra_v = air_v = 0.0
            for n, _, d in own_units:
                if not d or n in NON_ARMY or n not in UNIT_VALUES:
                    continue
                v = UNIT_VALUES[n]
                own_val += v
                if n in ("ZERGLING", "BANELING"):
                    ling_v += v
                elif n in ("ROACH", "RAVAGER"):
                    roach_v += v
                elif n in ("HYDRALISK", "LURKERMP", "LURKERMPBURROWED"):
                    hydra_v += v
                elif n in AIR_UNITS:
                    air_v += v

            opp_bases = max(1, sum(1 for n, _, d in opp_units if n in TOWNHALLS and d))
            opp_val = opp_air = opp_light = opp_arm = threat_home = 0.0
            for n, pos, d in opp_units:
                if not d or n in NON_ARMY or n not in UNIT_VALUES:
                    continue
                v = UNIT_VALUES[n]
                opp_val += v
                if n in AIR_UNITS:
                    opp_air += v
                if n in LIGHT_UNITS:
                    opp_light += v
                if n in ARMORED_UNITS:
                    opp_arm += v
                if _dist(pos, home_pos[pid]) <= 36.0:
                    threat_home += v

            rush_sig = 0.0
            if t < 300:
                if threat_home >= 200.0:
                    rush_sig = min(1.0, threat_home / 600.0)
                elif opp_val >= 500.0 and opp_bases <= 1:
                    rush_sig = 0.75

            st = stats[pid]
            snap = MacroSnapshot(
                game_time=float(t),
                enemy_race=opp_player["race"].lower(),
                workers=workers,
                bases=max(1, bases),
                minerals=int(st["minerals"]),
                vespene=int(st["vespene"]),
                supply_used=int(st["supply_used"]),
                supply_cap=int(st["supply_cap"]),
                larva=max(0, bases),
                queens=queens,
                ideal_workers=max(16, bases * 16 + extractors * 3),
                has_pool="SPAWNINGPOOL" in ready_names,
                has_lair=("LAIR" in ready_names or "HIVE" in ready_names),
                has_hive="HIVE" in ready_names,
                has_roach_warren="ROACHWARREN" in ready_names,
                has_bane_nest="BANELINGNEST" in ready_names,
                has_hydra_den="HYDRALISKDEN" in ready_names,
                has_spire=("SPIRE" in ready_names or "GREATERSPIRE" in ready_names),
                has_lurker_den="LURKERDENMP" in ready_names,
                static_defense=static_def,
                own_army_value=own_val,
                own_ling_ratio=ling_v / (own_val + 400.0),
                own_roach_ravager_ratio=roach_v / (own_val + 400.0),
                own_hydra_ratio=hydra_v / (own_val + 400.0),
                own_air_ratio=air_v / (own_val + 400.0),
                own_upgrade_count=upgrades[pid],
                enemy_bases_est=opp_bases,
                enemy_army_value=opp_val,
                enemy_air_ratio=opp_air / (opp_val + 400.0),
                enemy_light_ratio=opp_light / (opp_val + 400.0),
                enemy_armored_ratio=opp_arm / (opp_val + 400.0),
                enemy_threat_at_home=threat_home,
                enemy_rush_signal=rush_sig,
            )
            total_bases_all = max(1, sum(1 for n, _, _ in own_units if n in ("HATCHERY", "LAIR", "HIVE")))
            total_ext_all = sum(1 for n, _, _ in own_units if n == "EXTRACTOR")
            per_pid_snaps[pid].append(snap)
            per_pid_births[pid].append(births[pid])
            per_pid_inits[pid].append(inits[pid])
            per_pid_remote_kills[pid].append(remote_kills[pid])
            per_pid_remote_worker_kills[pid].append(remote_worker_kills[pid])
            per_pid_remote_fast_kills[pid].append(remote_fast_kills[pid])
            per_pid_remote_core_kills[pid].append(remote_core_kills[pid])
            per_pid_total_bases[pid].append(total_bases_all)
            per_pid_extractors[pid].append(total_ext_all)

    # Optional Ng-style potential-based dense shaping powered by the frozen v5 win-prob model
    v5_ev = None
    v5_rf = None
    v5_wpm = None
    v5_shaping_fn = None
    try:
        from analysis import replay_features as _rf, shaping as _shaping, win_prob_model as _wpm

        v5_ev = _rf.load_replay_events(replay_path)
        v5_rf = _rf
        v5_wpm = _wpm
        v5_shaping_fn = _shaping.shaping_reward
    except Exception:
        v5_ev = None

    trajectories: list[dict] = []
    map_name = str(replay.raw_data.get("replay.details", {}).get("map_name", "unknown"))
    for p in players:
        if p["race"] != "Zerg":
            continue
        pid = p["pid"]
        snaps = per_pid_snaps[pid]
        if len(snaps) < 6:
            continue
        won = bool(p["won"])
        terminal_r = 1.0 if won else -1.0
        opp_player = next(op for op in players if op["pid"] != pid)

        v5_probs: list[float] | None = None
        if v5_ev is not None and v5_rf is not None and v5_wpm is not None:
            try:
                pair_diffs, our_pids, contexts = [], [], []
                eval_indices = []
                for idx_s, s_obj in enumerate(snaps):
                    if s_obj.game_time >= 60.0:
                        pair = v5_rf.extract_pair_at(v5_ev, int(round(s_obj.game_time)))
                        pair_diffs.append(pair["diff"])
                        our_pids.append(pid)
                        contexts.append(pair.get("context", {}))
                        eval_indices.append(idx_s)
                v5_probs = [0.5] * len(snaps)
                if eval_indices:
                    preds = v5_wpm.predict_win_prob_batch(pair_diffs, our_pids, contexts)
                    for idx_s, pv in zip(eval_indices, preds):
                        v5_probs[idx_s] = float(pv)
            except Exception:
                v5_probs = None

        # Before the GM initiates any tech structure (within the 60s lookahead),
        # label as ECONOMY_QUEEN so the model learns exact GM tech timing (Queens + Natural first).
        steps: list[dict] = []
        last_tech = TechTarget.ECONOMY_QUEEN
        num_buckets = len(per_pid_inits[pid])
        for i in range(len(snaps) - 1):
            curr = snaps[i]
            nxt = snaps[i + 1]
            # Action executed between snaps[i] and snaps[i+1] is recorded in bucket i+1
            b_next = per_pid_births[pid][i + 1]
            # Aggregate tech structure starts & unit births over the next 90s (9 buckets)
            # so the model learns to *initiate* tech transitions before buildings exist
            # (breaks causal confusion where has_rw=0 -> ECONOMY_QUEEN forever).
            la_inits: dict[str, int] = {}
            la_births: dict[str, int] = {}
            hi = min(num_buckets, i + 10)
            for k in range(i + 1, hi):
                for uname, cnt in per_pid_inits[pid][k].items():
                    la_inits[uname] = la_inits.get(uname, 0) + cnt
                for uname, cnt in per_pid_births[pid][k].items():
                    la_births[uname] = la_births.get(uname, 0) + cnt
            la_bases = max(per_pid_total_bases[pid][i : min(num_buckets, i + 7)])
            la_gas = max(per_pid_extractors[pid][i : min(num_buckets, i + 7)])

            # Only label genuine early-game opening (<3:30) as ECONOMY_QUEEN;
            # post-3:30 steps without a later tech building transition to ROACH_RAVAGER / last_tech.
            step_fallback = (
                TechTarget.ECONOMY_QUEEN
                if curr.game_time < 210.0 and last_tech == TechTarget.ECONOMY_QUEEN
                else (TechTarget.ROACH_RAVAGER if last_tech == TechTarget.ECONOMY_QUEEN else last_tech)
            )
            posture, _ = _infer_factorized_decision(
                b_next,
                per_pid_inits[pid][i + 1],
                curr,
                per_pid_remote_kills[pid][i + 1],
                fallback_tech=step_fallback,
            )
            _, tech = _infer_factorized_decision(
                la_births,
                la_inits,
                curr,
                False,
                fallback_tech=step_fallback,
            )
            enemy_wk_remote = per_pid_remote_worker_kills[pid][i + 1]
            harass_window = _detect_harass_window(
                posture=posture,
                snap=curr,
                enemy_worker_kills_remote=enemy_wk_remote,
                had_remote_fast_kills=per_pid_remote_fast_kills[pid][i + 1],
                had_remote_core_kills=per_pid_remote_core_kills[pid][i + 1],
                had_remote_combat_kills=per_pid_remote_kills[pid][i + 1],
            )
            last_tech = tech
            joint_a = factorized_to_joint(int(posture), int(tech))
            # Smooth observed drone ratio over the next 40s (4 buckets) to eliminate
            # single-bucket noise (e.g., 4 safety Lings dropping obs_dr from 0.80 -> 0.33).
            dr_hi = min(num_buckets, i + 5)
            drones_born = sum(per_pid_births[pid][k].get("DRONE", 0) for k in range(i + 1, dr_hi))
            army_larva = sum(
                per_pid_births[pid][k].get("ZERGLING", 0) * 0.5
                + per_pid_births[pid][k].get("ROACH", 0)
                + per_pid_births[pid][k].get("HYDRALISK", 0)
                + per_pid_births[pid][k].get("MUTALISK", 0)
                + per_pid_births[pid][k].get("CORRUPTOR", 0)
                for k in range(i + 1, dr_hi)
            )
            if drones_born + army_larva > 0:
                obs_dr = drones_born / (drones_born + army_larva)
            else:
                obs_dr = 0.0 if posture == Posture.DEFEND else (0.65 if (posture == Posture.MACRO_EXPAND and curr.workers < 55) else 0.15)
            mask = valid_action_mask(curr)
            if v5_probs is not None and v5_shaping_fn is not None:
                r = float(
                    v5_shaping_fn(
                        v5_probs[i],
                        v5_probs[i + 1],
                        gamma=0.97,
                        scale=0.5,
                        mode="win_prob",
                        terminal=False,
                    )["shaping_reward"]
                )
            else:
                r = compute_step_reward(curr, nxt)
            u_ling = la_births.get("ZERGLING", 0) * 0.5 + la_births.get("BANELING", 0)
            u_roach = la_births.get("ROACH", 0) + la_births.get("RAVAGER", 0)
            u_hydra = la_births.get("HYDRALISK", 0) + la_births.get("LURKERMP", 0)
            u_air = la_births.get("MUTALISK", 0) + la_births.get("CORRUPTOR", 0)
            u_sum = u_ling + u_roach + u_hydra + u_air
            if u_sum > 0.0:
                umix = [u_ling / u_sum, u_roach / u_sum, u_hydra / u_sum, u_air / u_sum]
            else:
                c_sum = (
                    curr.own_ling_ratio
                    + curr.own_roach_ravager_ratio
                    + curr.own_hydra_ratio
                    + curr.own_air_ratio
                )
                if c_sum > 0.05:
                    umix = [
                        curr.own_ling_ratio / c_sum,
                        curr.own_roach_ravager_ratio / c_sum,
                        curr.own_hydra_ratio / c_sum,
                        curr.own_air_ratio / c_sum,
                    ]
                else:
                    from overmind.bot.rl_schema import tech_target_to_unit_mix
                    umix = list(tech_target_to_unit_mix(tech))

            steps.append(
                {
                    "t": round(curr.game_time, 1),
                    "s": curr.to_vector().astype(float).tolist(),
                    "posture": int(posture),
                    "tech": int(tech),
                    "a": int(joint_a),
                    "dr": round(float(obs_dr), 4),
                    "tb": round(encode_target_bases(la_bases), 4),
                    "tg": round(encode_target_gas(la_gas), 4),
                    "umix": [round(float(v), 4) for v in umix],
                    "mask": mask.astype(int).tolist(),
                    "r": round(r, 5),
                    "s_next": nxt.to_vector().astype(float).tolist(),
                    "done": False,
                    "v_est": round(v5_probs[i], 4) if v5_probs is not None else 0.0,
                    "harass_window": bool(harass_window),
                    "enemy_worker_kills_remote": int(enemy_wk_remote),
                }
            )
        # Terminal transition
        last = snaps[-1]
        last_vec = last.to_vector().astype(float).tolist()
        term_p = Posture.ATTACK if won else Posture.DEFEND
        if v5_probs is not None and v5_shaping_fn is not None:
            term_r = float(
                v5_shaping_fn(
                    v5_probs[-1],
                    0.5,
                    gamma=0.97,
                    scale=0.5,
                    mode="win_prob",
                    terminal=True,
                    won=won,
                    terminal_weight=1.0,
                )["total_reward"]
            )
        else:
            term_r = terminal_r
        from overmind.bot.rl_schema import tech_target_to_unit_mix
        steps.append(
            {
                "t": round(last.game_time, 1),
                "s": last_vec,
                "posture": int(term_p),
                "tech": int(last_tech),
                "a": int(factorized_to_joint(int(term_p), int(last_tech))),
                "dr": 0.0 if not won else 0.1,
                "tb": round(encode_target_bases(per_pid_total_bases[pid][-1]), 4),
                "tg": round(encode_target_gas(per_pid_extractors[pid][-1]), 4),
                "umix": [round(float(v), 4) for v in tech_target_to_unit_mix(last_tech)],
                "mask": valid_action_mask(last).astype(int).tolist(),
                "r": round(term_r, 5),
                "s_next": last_vec,
                "done": True,
                "v_est": round(v5_probs[-1], 4) if v5_probs is not None else 0.0,
                "harass_window": False,
                "enemy_worker_kills_remote": 0,
            }
        )

        trajectories.append(
            {
                "game_id": f"bootstrap_{replay_path.stem}_p{pid}",
                "policy_version": f"replay:{p['name']}",
                "opponent_id": opp_player["name"],
                "enemy_race": opp_player["race"].lower(),
                "map_name": map_name,
                "result": "Result.Victory" if won else "Result.Defeat",
                "terminal_reward": terminal_r,
                "num_steps": len(steps),
                "num_skirmishes": 0,
                "steps": steps,
                "skirmishes": [],
            }
        )
    return trajectories


def cmd_download(args: argparse.Namespace) -> int:
    import requests

    token = os.environ.get("AIARENA_API_TOKEN")
    if not token:
        raise SystemExit("Set AIARENA_API_TOKEN to download AI Arena replays.")

    REPLAY_DIR.mkdir(parents=True, exist_ok=True)
    api = requests.Session()
    api.headers["Authorization"] = f"Token {token}"
    s3 = requests.Session()  # omit Authorization for S3 presigned URLs

    bot_ids = [int(x.strip()) for x in args.bot_ids.split(",") if x.strip()]
    bot_race_cache: dict[int, str] = {}

    def _get_bot_race(b_id: int) -> str:
        if b_id not in bot_race_cache:
            br = api.get(f"https://aiarena.net/api/bots/{b_id}/", timeout=20)
            if br.status_code == 200:
                pr = br.json().get("plays_race") or {}
                bot_race_cache[b_id] = str(pr.get("label", "")).upper()
            else:
                bot_race_cache[b_id] = ""
        return bot_race_cache[b_id]

    downloaded = 0
    for bid in bot_ids:
        want_res = "loss" if args.losses_to_zerg else ("win" if args.wins_only else "")
        page_limit = min(200, args.limit_per_bot * (6 if args.losses_to_zerg else 2))
        url = f"https://aiarena.net/api/match-participations/?bot={bid}&ordering=-match&limit={page_limit}"
        if want_res:
            url += f"&result={want_res}"
        r = api.get(url, timeout=30)
        r.raise_for_status()
        parts = r.json().get("results", [])
        got_for_bot = 0
        for part in parts:
            if got_for_bot >= args.limit_per_bot:
                break
            res_str = str(part.get("result", "")).lower()
            if want_res and res_str != want_res:
                continue
            mid = part.get("match")
            out_path = REPLAY_DIR / f"match_{mid}.SC2Replay"
            if out_path.is_file():
                got_for_bot += 1
                continue
            mr = api.get(f"https://aiarena.net/api/matches/{mid}/", timeout=30)
            if mr.status_code != 200:
                continue
            mdata = mr.json()
            if args.losses_to_zerg:
                # Verify the winning opponent is Zerg before downloading
                mp_r = api.get(f"https://aiarena.net/api/match-participations/?match={mid}", timeout=20)
                if mp_r.status_code != 200:
                    continue
                opp_parts = [p for p in mp_r.json().get("results", []) if int(p.get("bot", -1)) != bid]
                if not opp_parts or str(opp_parts[0].get("result", "")).lower() != "win":
                    continue
                if _get_bot_race(int(opp_parts[0]["bot"])) != "Z":
                    continue
            result_obj = mdata.get("result") or {}
            replay_url = result_obj.get("replay_file") if isinstance(result_obj, dict) else None
            if not replay_url:
                continue
            dl = s3.get(replay_url, timeout=60)
            if dl.status_code == 200 and len(dl.content) > 1000:
                out_path.write_bytes(dl.content)
                downloaded += 1
                got_for_bot += 1
                tag = "Zerg-win-vs" if args.losses_to_zerg else res_str
                print(f"  [bot {bid}] downloaded match_{mid}.SC2Replay ({tag})", flush=True)
    print(f"Downloaded {downloaded} new replays into {REPLAY_DIR}", flush=True)
    return 0


def cmd_convert(args: argparse.Namespace) -> int:
    sc2reader_mod = _patch_sc2reader()
    TRAJ_DIR.mkdir(parents=True, exist_ok=True)
    replays = sorted(Path(args.replay_dir).glob("*.SC2Replay"))
    if not replays:
        raise SystemExit(f"No .SC2Replay files found in {args.replay_dir}")

    converted_games = 0
    skipped = 0
    total_steps = 0
    errors = 0
    for rp in replays:
        if args.skip_existing:
            existing = list(TRAJ_DIR.glob(f"bootstrap_{rp.stem}_p*.jsonl"))
            if existing:
                skipped += len(existing)
                continue
        try:
            trajs = convert_replay(rp, sc2reader_mod)
        except Exception as exc:
            errors += 1
            print(f"  skip {rp.name}: {exc}", flush=True)
            continue
        for tr in trajs:
            if args.wins_only and tr["terminal_reward"] <= 0:
                continue
            out = TRAJ_DIR / f"{tr['game_id']}.jsonl"
            out.write_text(json.dumps(tr) + "\n")
            converted_games += 1
            total_steps += tr["num_steps"]
    print(
        f"Converted {converted_games} new Zerg trajectories ({total_steps} steps, skipped={skipped}, {errors} parse errors) -> {TRAJ_DIR}",
        flush=True,
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Bootstrap OvermindBot from AI Arena Zerg replays")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_dl = sub.add_parser("download", help="Download AI Arena replays for top Zerg bots")
    p_dl.add_argument("--bot-ids", required=True, help="Comma-separated AI Arena bot IDs")
    p_dl.add_argument("--limit-per-bot", type=int, default=15)
    p_dl.add_argument("--wins-only", action="store_true")
    p_dl.add_argument("--losses-to-zerg", action="store_true", help="Download replays where a Zerg opponent beat these bots")

    p_cv = sub.add_parser("convert", help="Convert .SC2Replay files into OvermindBot JSONL trajectories")
    p_cv.add_argument("--replay-dir", type=Path, default=REPLAY_DIR)
    p_cv.add_argument("--wins-only", action="store_true")
    p_cv.add_argument("--skip-existing", action="store_true")

    args = parser.parse_args()
    if args.cmd == "download":
        return cmd_download(args)
    return cmd_convert(args)


if __name__ == "__main__":
    raise SystemExit(main())
