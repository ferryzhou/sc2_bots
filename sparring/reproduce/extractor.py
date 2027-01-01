"""Headless StarCraft II binary per-frame replay telemetry extractor.

Runs ``.SC2Replay`` files through the real StarCraft II 4.10 headless engine
(``disable_fog=True``) to record exact per-frame economy, infrastructure,
unit births, upgrade completions, production placement progress, and army
map-position curves. Uses ``game_loop / 22.4`` (Faster speed) so timestamps
match live ``python-sc2`` ``bot.time`` and YAML config timers 1:1.
"""

from __future__ import annotations

import asyncio
import math
import os
from pathlib import Path
from typing import Any, Sequence

from sparring.engine.catalog import (
    EQUIVALENT_STRUCTURES,
    EQUIVALENT_UNITS,
    RACE_DEFAULTS,
    STRUCTURES,
    UNITS,
    normalize_structure_name,
    normalize_unit_name,
)
from sparring.engine.enums import SparringRace

from .metrics import FrameRecord, ReplayTrace, compute_trace_milestones

DEFAULT_MAPS_DIR = Path(os.environ.get("SC2PATH", str(Path.home() / "StarCraftII"))) / "Maps"
LOOPS_PER_SEC = 22.4

_RACE_MAP = {1: "terran", 2: "zerg", 3: "protoss", 4: "random"}
_RESULT_MAP = {1: "Victory", 2: "Defeat", 3: "Tie", 4: "Undecided"}
_TOWNHALL_ALL = frozenset({"NEXUS", "COMMANDCENTER", "ORBITALCOMMAND", "PLANETARYFORTRESS", "HATCHERY", "LAIR", "HIVE"})
_GAS_ALL = frozenset({"ASSIMILATOR", "ASSIMILATORRICH", "REFINERY", "REFINERYRICH", "EXTRACTOR", "EXTRACTORRICH"})
_PROD_FAMILIES = {
    "GATEWAY": ("GATEWAY", "WARPGATE"),
    "ROBOTICSFACILITY": ("ROBOTICSFACILITY",),
    "STARGATE": ("STARGATE",),
    "BARRACKS": ("BARRACKS",),
    "FACTORY": ("FACTORY",),
    "STARPORT": ("STARPORT",),
    "HATCHERY": ("HATCHERY", "LAIR", "HIVE"),
}
_TECHLAB_NAMES = frozenset({"BARRACKSTECHLAB", "FACTORYTECHLAB", "STARPORTTECHLAB"})
_REACTOR_NAMES = frozenset({"BARRACKSREACTOR", "FACTORYREACTOR", "STARPORTREACTOR"})
_IGNORED_UNIT_NAMES = frozenset({
    "LARVA",
    "EGG",
    "OVERLORDCOCOON",
    "BANELINGCOCOON",
    "RAVAGERCOCOON",
    "LURKERMPEGG",
    "MULE",
    "INTERCEPTOR",
    "BROODLING",
    "ADEPTPHASESHIFT",
    "KD8CHARGE",
    "PARASITICBOMBDUMMY",
})
_NON_COMBAT_UNITS = frozenset({
    "PROBE",
    "SCV",
    "DRONE",
    "OVERLORD",
    "OVERSEER",
    "QUEEN",
    "OBSERVER",
    "WARPPRISM",
    "LARVA",
    "EGG",
    "MULE",
})

# Inverse maps for rolling up mode toggles (e.g. SIEGETANKSIEGED -> SIEGETANK)
_UNIT_MODE_CANON: dict[str, str] = {}
for _canon, _fam in EQUIVALENT_UNITS.items():
    for _member in _fam:
        _UNIT_MODE_CANON[_member] = _canon

_STRUCT_CANON: dict[str, str] = {}
for _canon, _fam in EQUIVALENT_STRUCTURES.items():
    for _member in _fam:
        if _member != _canon:
            _STRUCT_CANON[_member] = _canon


def _resolve_map_bytes(
    local_map_path: str,
    map_name: str,
    maps_dir: Path = DEFAULT_MAPS_DIR,
) -> tuple[bytes | None, Path | None]:
    """Locate `.SC2Map` bytes under ``maps_dir`` by exact filename or normalized map name."""
    candidates: list[str] = []
    if local_map_path:
        candidates.append(Path(local_map_path).name)
    if map_name:
        compact = map_name.replace(" ", "")
        candidates.extend([f"{compact}.SC2Map", f"{map_name}.SC2Map"])

    if maps_dir.is_dir():
        for name in candidates:
            p = maps_dir / name
            if p.is_file():
                return p.read_bytes(), p
        # Case-insensitive fallback scan
        lower_files = {p.name.lower(): p for p in maps_dir.glob("*.SC2Map")}
        for name in candidates:
            hit = lower_files.get(name.lower())
            if hit is not None:
                return hit.read_bytes(), hit
        # Prefix match fallback (e.g., "Pylon AIE" -> "PylonAIE_v4.SC2Map" if exact absent)
        if map_name:
            slug = "".join(ch for ch in map_name.lower() if ch.isalnum())
            for p in sorted(maps_dir.glob("*.SC2Map"), reverse=True):
                pslug = "".join(ch for ch in p.stem.lower() if ch.isalnum())
                if pslug == slug:
                    return p.read_bytes(), p
    return None, None


def _project_progress(px: float, py: float, sx: float, sy: float, ex: float, ey: float) -> float:
    dx = ex - sx
    dy = ey - sy
    denom = dx * dx + dy * dy
    if denom <= 1e-6:
        return 0.0
    t = ((px - sx) * dx + (py - sy) * dy) / denom
    return max(0.0, min(1.0, t))


def _median(vals: list[float]) -> float | None:
    if not vals:
        return None
    s = sorted(vals)
    m = len(s) // 2
    if len(s) % 2 == 1:
        return s[m]
    return 0.5 * (s[m - 1] + s[m])


def _is_structure_name(name: str) -> bool:
    if name in STRUCTURES or name in _TOWNHALL_ALL or name in _GAS_ALL:
        return True
    if name.startswith("CREEPTUMOR") or name in ("PHOTONCANNON", "SHIELDBATTERY", "AUTOTURRET", "KD8CHARGE"):
        return True
    return False


async def _extract_with_server(
    server: Any,
    replay_path: Path,
    *,
    player_id: int = 1,
    bot_name: str | None = None,
    step_size: int = 22,
    max_time_s: float | None = None,
    maps_dir: Path = DEFAULT_MAPS_DIR,
    map_cache: dict[str, bytes] | None = None,
) -> ReplayTrace:
    from s2clientprotocol import sc2api_pb2 as sc_pb
    from sc2.ids.unit_typeid import UnitTypeId
    from sc2.ids.upgrade_id import UpgradeId

    replay_bytes = replay_path.read_bytes()
    ri_resp = await server._execute(
        replay_info=sc_pb.RequestReplayInfo(replay_data=replay_bytes, download_data=False)
    )
    if not ri_resp.HasField("replay_info"):
        raise RuntimeError(f"RequestReplayInfo failed for {replay_path}: {ri_resp.error}")
    ri = ri_resp.replay_info

    map_name = str(ri.map_name or "")
    local_map_path = str(ri.local_map_path or "")
    cache_key = local_map_path or map_name
    map_bytes: bytes | None = None
    if map_cache is not None and cache_key in map_cache:
        map_bytes = map_cache[cache_key]
    else:
        map_bytes, map_file = _resolve_map_bytes(local_map_path, map_name, maps_dir=maps_dir)
        if map_bytes is not None and map_cache is not None:
            map_cache[cache_key] = map_bytes
        if map_bytes is None:
            raise FileNotFoundError(
                f"Could not find installed map for {replay_path.name} "
                f"(local_map_path={local_map_path!r}, map_name={map_name!r}) in {maps_dir}"
            )

    p_race = "unknown"
    e_race = "unknown"
    result_str = "Unknown"
    detected_name = bot_name or f"player{player_id}"
    for pi in ri.player_info:
        pid = int(pi.player_info.player_id)
        r_actual = int(pi.player_info.race_actual or pi.player_info.race_requested or 0)
        if pid == player_id:
            p_race = _RACE_MAP.get(r_actual, "unknown")
            result_str = _RESULT_MAP.get(int(pi.player_result.result or 0), "Unknown")
            if not bot_name and getattr(pi.player_info, "player_name", ""):
                detected_name = str(pi.player_info.player_name)
        else:
            e_race = _RACE_MAP.get(r_actual, "unknown")

    ifopts = sc_pb.InterfaceOptions(
        raw=True,
        score=True,
        show_cloaked=True,
        show_burrowed_shadows=True,
        show_placeholders=False,
        raw_affects_selection=False,
        raw_crop_to_playable_area=False,
    )
    start_req = sc_pb.RequestStartReplay(
        replay_data=replay_bytes,
        map_data=map_bytes,
        observed_player_id=int(player_id),
        realtime=False,
        disable_fog=True,
        options=ifopts,
    )
    s_resp = await server._execute(start_replay=start_req)
    if s_resp.start_replay.HasField("error") or s_resp.status != 4:
        raise RuntimeError(
            f"RequestStartReplay failed for {replay_path.name} (p{player_id}): "
            f"status={s_resp.status}, err={s_resp.start_replay.error}, "
            f"details={s_resp.start_replay.error_details}"
        )

    ginfo = (await server._execute(game_info=sc_pb.RequestGameInfo())).game_info
    start_locs = [(float(p.x), float(p.y)) for p in ginfo.start_raw.start_locations]

    # Cache enum ID -> name lookups
    unit_name_cache: dict[int, str] = {}
    upg_name_cache: dict[int, str] = {}

    def _u_name(ut_val: int) -> str:
        if ut_val not in unit_name_cache:
            try:
                unit_name_cache[ut_val] = UnitTypeId(ut_val).name
            except ValueError:
                unit_name_cache[ut_val] = f"UNKNOWN_{ut_val}"
        return unit_name_cache[ut_val]

    def _upg_name(uid_val: int) -> str:
        if uid_val not in upg_name_cache:
            try:
                upg_name_cache[uid_val] = UpgradeId(uid_val).name
            except ValueError:
                upg_name_cache[uid_val] = f"UNKNOWN_{uid_val}"
        return upg_name_cache[uid_val]

    start_pos: tuple[float, float] | None = None
    enemy_start_pos: tuple[float, float] | None = None
    last_unit_type_by_tag: dict[int, str] = {}
    cum_born: dict[str, int] = {}
    frames: list[FrameRecord] = []
    step_idx = 0

    while True:
        obs_resp = await server._execute(observation=sc_pb.RequestObservation())
        obs = obs_resp.observation
        if not obs.HasField("observation"):
            break
        o = obs.observation
        game_loop = int(o.game_loop)
        time_s = game_loop / LOOPS_PER_SEC

        pc = o.player_common
        sd = o.score.score_details if o.HasField("score") and o.score.HasField("score_details") else None

        struct_counts: dict[str, int] = {}
        raw_struct_counts: dict[str, int] = {}
        unit_counts: dict[str, int] = {}
        prod_progs: list[float] = []
        army_xs: list[float] = []
        army_ys: list[float] = []
        bases_total = 0
        bases_ready = 0
        gas_buildings = 0
        army_across = 0
        army_total_combat = 0

        self_units = [u for u in o.raw_data.units if int(u.alliance) == 1]

        # Resolve own start_pos and enemy_start_pos on first frame
        if start_pos is None:
            halls = [u for u in self_units if _u_name(int(u.unit_type)) in _TOWNHALL_ALL]
            if halls:
                start_pos = (float(halls[0].pos.x), float(halls[0].pos.y))
            elif self_units:
                start_pos = (float(self_units[0].pos.x), float(self_units[0].pos.y))
            else:
                start_pos = (0.0, 0.0)
            if start_locs:
                enemy_start_pos = max(
                    start_locs,
                    key=lambda p: math.hypot(p[0] - start_pos[0], p[1] - start_pos[1]),
                )
            else:
                enemy_start_pos = start_pos

        sx, sy = start_pos
        ex, ey = enemy_start_pos if enemy_start_pos is not None else start_pos

        for u in self_units:
            raw_name = _u_name(int(u.unit_type))
            if raw_name.startswith("UNKNOWN_") or raw_name in _IGNORED_UNIT_NAMES:
                continue
            if raw_name.startswith("CHANGELING") or raw_name.startswith("BEACON"):
                continue

            if _is_structure_name(raw_name):
                s_name = raw_name.replace("RICH", "") if raw_name in _GAS_ALL else raw_name
                if s_name == "SUPPLYDEPOTLOWERED":
                    s_name_key = "SUPPLYDEPOT"
                else:
                    s_name_key = s_name
                raw_struct_counts[s_name] = raw_struct_counts.get(s_name, 0) + 1
                struct_counts[s_name_key] = struct_counts.get(s_name_key, 0) + 1
                if s_name in _TOWNHALL_ALL:
                    bases_total += 1
                    if float(u.build_progress) >= 0.999:
                        bases_ready += 1
                elif s_name in _GAS_ALL:
                    gas_buildings += 1
                elif s_name_key in (
                    "GATEWAY",
                    "WARPGATE",
                    "ROBOTICSFACILITY",
                    "STARGATE",
                    "BARRACKS",
                    "FACTORY",
                    "STARPORT",
                ):
                    prod_progs.append(_project_progress(float(u.pos.x), float(u.pos.y), sx, sy, ex, ey))
                continue

            # Mobile unit
            canon = _UNIT_MODE_CANON.get(raw_name, raw_name)
            unit_counts[canon] = unit_counts.get(canon, 0) + 1
            tag = int(u.tag)
            prev = last_unit_type_by_tag.get(tag)
            if prev is None or prev != canon:
                last_unit_type_by_tag[tag] = canon
                cum_born[canon] = cum_born.get(canon, 0) + 1

            if canon not in _NON_COMBAT_UNITS:
                army_total_combat += 1
                ux, uy = float(u.pos.x), float(u.pos.y)
                army_xs.append(ux)
                army_ys.append(uy)
                if _project_progress(ux, uy, sx, sy, ex, ey) >= 0.50:
                    army_across += 1

        # Roll up production counts by canonical family (+ Terran TECHLAB/REACTOR aggregates)
        prod_counts: dict[str, int] = {}
        for fam_key, members in _PROD_FAMILIES.items():
            cnt = sum(raw_struct_counts.get(m, 0) for m in members)
            if cnt > 0:
                prod_counts[fam_key] = cnt
        tl_cnt = sum(raw_struct_counts.get(m, 0) for m in _TECHLAB_NAMES)
        rc_cnt = sum(raw_struct_counts.get(m, 0) for m in _REACTOR_NAMES)
        if tl_cnt > 0:
            prod_counts["TECHLAB"] = tl_cnt
        if rc_cnt > 0:
            prod_counts["REACTOR"] = rc_cnt

        upgs = sorted(
            nm
            for uid in o.raw_data.player.upgrade_ids
            if not (nm := _upg_name(int(uid))).startswith(("SPRAY", "UNKNOWN_"))
        )

        # Infer army_supply if pc.food_army looks zero while combat units exist
        army_supply = float(getattr(pc, "food_army", 0.0))
        if army_supply <= 0.0 and army_total_combat > 0:
            army_supply = sum(
                cnt * (UNITS[u].supply if u in UNITS else 1.0)
                for u, cnt in unit_counts.items()
                if u not in _NON_COMBAT_UNITS
            )

        centroid_prog: float | None = None
        if army_xs:
            cx = sum(army_xs) / len(army_xs)
            cy = sum(army_ys) / len(army_ys)
            centroid_prog = _project_progress(cx, cy, sx, sy, ex, ey)

        frames.append(
            FrameRecord(
                step=step_idx,
                time_s=round(time_s, 2),
                workers=int(pc.food_workers),
                bases_total=bases_total,
                bases_ready=bases_ready,
                gas_buildings=gas_buildings,
                supply_used=int(pc.food_used),
                supply_cap=int(pc.food_cap),
                army_supply=round(army_supply, 2),
                minerals=int(pc.minerals),
                vespene=int(pc.vespene),
                mineral_rate=round(float(getattr(sd, "collection_rate_minerals", 0.0)), 1) if sd else 0.0,
                vespene_rate=round(float(getattr(sd, "collection_rate_vespene", 0.0)), 1) if sd else 0.0,
                structure_counts=dict(sorted(struct_counts.items())),
                production_counts=dict(sorted(prod_counts.items())),
                unit_counts=dict(sorted(unit_counts.items())),
                cumulative_units_born=dict(sorted(cum_born.items())),
                upgrades_completed=upgs,
                prod_progress_to_enemy=round(_median(prod_progs), 4) if prod_progs else None,
                army_centroid_progress=round(centroid_prog, 4) if centroid_prog is not None else None,
                army_frac_across_map=round(army_across / army_total_combat, 4) if army_total_combat else 0.0,
            )
        )

        if max_time_s is not None and time_s >= max_time_s:
            break
        if obs.player_result or obs_resp.status != 4:
            break

        step_resp = await server._execute(step=sc_pb.RequestStep(count=int(step_size)))
        if step_resp.status != 4:
            break
        step_idx += 1

    trace = ReplayTrace(
        replay_path=str(replay_path),
        player_id=int(player_id),
        bot_name=detected_name,
        race=p_race,
        enemy_race=e_race,
        map_name=map_name or local_map_path,
        duration_s=frames[-1].time_s if frames else 0.0,
        result=result_str,
        start_pos=list(start_pos) if start_pos else [0.0, 0.0],
        enemy_start_pos=list(enemy_start_pos) if enemy_start_pos else [0.0, 0.0],
        step_size=int(step_size),
        frames=frames,
    )
    compute_trace_milestones(trace)
    return trace


def extract_replay_trace(
    replay_path: str | Path,
    *,
    player_id: int = 1,
    bot_name: str | None = None,
    step_size: int = 22,
    max_time_s: float | None = None,
    maps_dir: Path = DEFAULT_MAPS_DIR,
) -> ReplayTrace:
    """Extract a single ``ReplayTrace`` using a headless ``SC2Process``."""
    from loguru import logger
    from sc2.sc2process import SC2Process

    logger.disable("sc2")
    rp = Path(replay_path)

    async def _run() -> ReplayTrace:
        async with SC2Process(fullscreen=False) as server:
            return await _extract_with_server(
                server,
                rp,
                player_id=player_id,
                bot_name=bot_name,
                step_size=step_size,
                max_time_s=max_time_s,
                maps_dir=maps_dir,
            )

    return asyncio.run(_run())


def extract_batch(
    jobs: Sequence[dict[str, Any]],
    *,
    step_size: int = 22,
    max_time_s: float | None = None,
    maps_dir: Path = DEFAULT_MAPS_DIR,
) -> list[ReplayTrace]:
    """Extract multiple replay traces reusing ONE persistent headless ``SC2Process``."""
    from loguru import logger
    from sc2.sc2process import SC2Process

    logger.disable("sc2")
    map_cache: dict[str, bytes] = {}

    async def _run() -> list[ReplayTrace]:
        results: list[ReplayTrace] = []
        async with SC2Process(fullscreen=False) as server:
            for job in jobs:
                rp = Path(job["replay_path"])
                trace = await _extract_with_server(
                    server,
                    rp,
                    player_id=int(job.get("player_id", 1)),
                    bot_name=job.get("bot_name"),
                    step_size=int(job.get("step_size", step_size)),
                    max_time_s=job.get("max_time_s", max_time_s),
                    maps_dir=maps_dir,
                    map_cache=map_cache,
                )
                out = job.get("out_path")
                if out:
                    trace.save_json(out)
                results.append(trace)
        return results

    return asyncio.run(_run())


__all__ = [
    "DEFAULT_MAPS_DIR",
    "LOOPS_PER_SEC",
    "extract_batch",
    "extract_replay_trace",
]
