"""HD SC2-engine combat geometry, terrain, and micro-execution diagnostics.

Consumes `combat_frames` (exported by `render_replay_video.py --export-combat-frames`
and normalized by `game_coach.load_combat_frames`) to compute:
  1. Strictly result-blind, exact player-swap-antisymmetric PRE-FIGHT features
     (local participating EHP, pre-fight HP/shield readiness, army concentration,
     terrain elevation advantage, ramp/choke constriction, formation spread).
  2. In-fight MICRO EXECUTION diagnostics (`active_firing_pct` from weapon cooldown,
     `trickle_ratio`, `opp_wounded_survivors_pct`) and actionable throw sub-reasons
     (`TRICKLE_FEED`, `SPLIT_ARMY`, `UPHILL_CHOKE_TRAP`, `IDLE_OR_STUTTER_DPS`,
     `NO_FOCUS_FIRE`, `SPLASH_CLUMP`, `LOW_PRE_FIGHT_EHP`).
"""

from __future__ import annotations

import base64
import math
from typing import Any

WORKER_SHAPES = {1}
WORKER_NAMES = {"Probe", "SCV", "Drone", "MULE", "Larva", "Egg", "Cocoon", "Overlord", "Overseer", "Observer"}
STRUCTURE_NAMES = {
    "Nexus", "Pylon", "Assimilator", "AssimilatorRich", "Gateway", "WarpGate", "Forge",
    "CyberneticsCore", "TwilightCouncil", "RoboticsFacility", "RoboticsBay", "Stargate",
    "FleetBeacon", "TemplarArchive", "DarkShrine", "PhotonCannon", "ShieldBattery",
    "CommandCenter", "OrbitalCommand", "PlanetaryFortress", "SupplyDepot", "SupplyDepotLowered",
    "Refinery", "RefineryRich", "Barracks", "Factory", "Starport", "EngineeringBay", "Armory",
    "GhostAcademy", "FusionCore", "Bunker", "MissileTurret", "SensorTower", "TechLab", "Reactor",
    "BarracksTechLab", "BarracksReactor", "FactoryTechLab", "FactoryReactor", "StarportTechLab", "StarportReactor",
    "Hatchery", "Lair", "Hive", "Extractor", "ExtractorRich", "SpawningPool", "EvolutionChamber",
    "RoachWarren", "BanelingNest", "HydraliskDen", "LurkerDenMP", "Spire", "GreaterSpire",
    "InfestationPit", "UltraliskCavern", "NydusNetwork", "NydusCanal", "SpineCrawler", "SporeCrawler",
    "CreepTumor", "CreepTumorBurrowed", "CreepTumorQueen",
}

HD_PRE_FEATURE_KEYS: list[str] = [
    "hd_log_local_ehp_ratio",
    "hd_log_local_count_ratio",
    "hd_local_hp_pct_diff",
    "hd_local_ehp_share_diff",
    "hd_elev_diff",
    "hd_ramp_frac_diff",
    "hd_choke_diff",
    "hd_log_spread_ratio",
    "hd_frontline_dist_diff",
    "hd_log_total_ehp_ratio",
    "hd_shield_share_diff",
]


class _TerrainLookup:
    """Fast O(1) lookup of elevation (0..15), pathability, and ramp bit from base64 terrain grid."""

    def __init__(self, terrain: dict[str, Any] | None) -> None:
        self.ok = False
        if not isinstance(terrain, dict) or not terrain.get("grid"):
            return
        try:
            self.x0 = int(terrain["x0"])
            self.y0 = int(terrain["y0"])
            self.w = int(terrain["w"])
            self.h = int(terrain["h"])
            self.grid = base64.b64decode(terrain["grid"])
            self.ok = len(self.grid) >= self.w * self.h and self.w > 0 and self.h > 0
        except Exception:
            self.ok = False

    def sample(self, x: float, y: float) -> tuple[float, bool, bool]:
        """Return (elev_0_to_15, pathable, is_ramp) at world coordinate (x, y)."""
        if not self.ok:
            return (7.5, True, False)
        rx = max(0, min(self.w - 1, int(round(x)) - self.x0))
        ry = max(0, min(self.h - 1, int(round(y)) - self.y0))
        v = self.grid[ry * self.w + rx]
        return (float(v & 15), bool(v & 16), bool(v & 32))

    def choke_density(self, cx: float, cy: float, radius: int = 4) -> float:
        """Fraction of unpathable tiles in a (2r+1)x(2r+1) window around (cx, cy)."""
        if not self.ok:
            return 0.0
        bx = int(round(cx)) - self.x0
        by = int(round(cy)) - self.y0
        unpath = 0
        total = 0
        for dy in range(-radius, radius + 1):
            ry = by + dy
            if ry < 0 or ry >= self.h:
                continue
            row_off = ry * self.w
            for dx in range(-radius, radius + 1):
                rx = bx + dx
                if rx < 0 or rx >= self.w:
                    continue
                total += 1
                if (self.grid[row_off + rx] & 16) == 0:
                    unpath += 1
        return unpath / max(1, total)


def _is_combat_unit(u: list[Any]) -> bool:
    # u = [is_own, sh, x, y, hp, hp_max, shield, shield_max, uname, (opt) cd]
    if len(u) < 9:
        return False
    if int(u[1]) in WORKER_SHAPES:
        return False
    uname = str(u[8])
    if uname in WORKER_NAMES or uname in STRUCTURE_NAMES:
        return False
    return True


def _side_prefight_stats(
    units: list[list[Any]],
    opp_local: list[list[Any]],
    cx: float,
    cy: float,
    local_radius: float,
    ter: _TerrainLookup,
) -> dict[str, float]:
    r2 = local_radius * local_radius
    total_ehp = 0.0
    local_u: list[list[Any]] = []
    local_ehp = 0.0
    local_max_ehp = 0.0
    local_shield = 0.0

    for u in units:
        if not _is_combat_unit(u):
            continue
        ehp = float(u[4]) + float(u[6])
        max_ehp = max(1.0, float(u[5]) + float(u[7]))
        total_ehp += ehp
        dx = float(u[2]) - cx
        dy = float(u[3]) - cy
        if dx * dx + dy * dy <= r2:
            local_u.append(u)
            local_ehp += ehp
            local_max_ehp += max_ehp
            local_shield += float(u[6])

    n = len(local_u)
    if n == 0:
        return {
            "local_ehp": 0.0,
            "total_ehp": total_ehp,
            "local_count": 0.0,
            "hp_pct": 1.0,
            "local_share": 0.0,
            "mean_elev": 7.5,
            "ramp_frac": 0.0,
            "choke_density": 0.0,
            "spread": 0.0,
            "dist_to_enemy": local_radius,
            "shield_share": 0.0,
        }

    mx = sum(float(u[2]) for u in local_u) / n
    my = sum(float(u[3]) for u in local_u) / n
    spread = sum(math.hypot(float(u[2]) - mx, float(u[3]) - my) for u in local_u) / n

    elevs = []
    ramps = 0
    for u in local_u:
        ev, _path, is_r = ter.sample(float(u[2]), float(u[3]))
        elevs.append(ev)
        if is_r:
            ramps += 1

    if opp_local:
        ox = sum(float(u[2]) for u in opp_local) / len(opp_local)
        oy = sum(float(u[3]) for u in opp_local) / len(opp_local)
        dist_to_enemy = sum(math.hypot(float(u[2]) - ox, float(u[3]) - oy) for u in local_u) / n
    else:
        dist_to_enemy = math.hypot(mx - cx, my - cy)

    return {
        "local_ehp": local_ehp,
        "total_ehp": total_ehp,
        "local_count": float(n),
        "hp_pct": local_ehp / max(1.0, local_max_ehp),
        "local_share": local_ehp / max(1.0, total_ehp),
        "mean_elev": sum(elevs) / len(elevs),
        "ramp_frac": ramps / n,
        "choke_density": ter.choke_density(mx, my, radius=4),
        "spread": spread,
        "dist_to_enemy": dist_to_enemy,
        "shield_share": local_shield / max(1.0, local_ehp),
    }


def _find_prefight_frame(
    frames: list[list[Any]], t_start: float, max_gap_sec: float = 8.0
) -> tuple[float, list[list[Any]]] | None:
    """Select the latest frame <= t_start + 1.5s (strictly pre-fight, zero future leakage)."""
    best = None
    best_t = -1e9
    for item in frames:
        ft = float(item[0])
        if ft <= t_start + 1.5 and ft > best_t:
            best_t = ft
            best = item
    if best is None or abs(best_t - t_start) > max_gap_sec:
        return None
    return best_t, best[1]


def extract_hd_prefight_features(
    combat_frames: dict[str, Any] | None,
    t_start: float,
    cx: float,
    cy: float,
    *,
    local_radius: float = 24.0,
) -> tuple[dict[str, float], dict[str, Any]] | None:
    """Extract strictly result-blind, exact player-swap-antisymmetric pre-fight HD features.

    Returns (feature_dict, raw_stats_dict) or None if no HD frame covers `t_start`.
    """
    if not combat_frames or not combat_frames.get("frames"):
        return None
    found = _find_prefight_frame(combat_frames["frames"], t_start)
    if found is None:
        return None
    ft, units = found
    ter = _TerrainLookup(combat_frames.get("terrain"))

    our_all = [u for u in units if len(u) >= 9 and int(u[0]) == 1]
    opp_all = [u for u in units if len(u) >= 9 and int(u[0]) == 0]
    r2 = local_radius * local_radius
    our_loc = [u for u in our_all if _is_combat_unit(u) and (float(u[2]) - cx) ** 2 + (float(u[3]) - cy) ** 2 <= r2]
    opp_loc = [u for u in opp_all if _is_combat_unit(u) and (float(u[2]) - cx) ** 2 + (float(u[3]) - cy) ** 2 <= r2]

    s_our = _side_prefight_stats(our_all, opp_loc, cx, cy, local_radius, ter)
    s_opp = _side_prefight_stats(opp_all, our_loc, cx, cy, local_radius, ter)

    feats = {
        "hd_log_local_ehp_ratio": math.log((s_our["local_ehp"] + 200.0) / (s_opp["local_ehp"] + 200.0)),
        "hd_log_local_count_ratio": math.log((s_our["local_count"] + 2.0) / (s_opp["local_count"] + 2.0)),
        "hd_local_hp_pct_diff": s_our["hp_pct"] - s_opp["hp_pct"],
        "hd_local_ehp_share_diff": s_our["local_share"] - s_opp["local_share"],
        "hd_elev_diff": (s_our["mean_elev"] - s_opp["mean_elev"]) / 15.0,
        "hd_ramp_frac_diff": s_our["ramp_frac"] - s_opp["ramp_frac"],
        "hd_choke_diff": s_our["choke_density"] - s_opp["choke_density"],
        "hd_log_spread_ratio": math.log((s_our["spread"] + 1.5) / (s_opp["spread"] + 1.5)),
        "hd_frontline_dist_diff": (s_opp["dist_to_enemy"] - s_our["dist_to_enemy"]) / 12.0,
        "hd_log_total_ehp_ratio": math.log((s_our["total_ehp"] + 200.0) / (s_opp["total_ehp"] + 200.0)),
        "hd_shield_share_diff": s_our["shield_share"] - s_opp["shield_share"],
    }
    raw_stats = {"frame_t": ft, "has_terrain": ter.ok, "our": s_our, "opp": s_opp}
    return feats, raw_stats


def diagnose_hd_fight(
    combat_frames: dict[str, Any] | None,
    eng: dict[str, Any],
    *,
    local_radius: float = 24.0,
) -> dict[str, Any] | None:
    """Compute full HD pre-fight geometry + in-fight micro scorecard & root-cause tags for one fight."""
    cx = eng.get("cx")
    cy = eng.get("cy")
    if cx is None or cy is None:
        return None
    t_start = float(eng.get("t_start") or 0.0)
    t_end = float(eng.get("t_end") or t_start)

    pre = extract_hd_prefight_features(combat_frames, t_start, float(cx), float(cy), local_radius=local_radius)
    if pre is None:
        return None
    feats, raw = pre
    s_our = raw["our"]
    s_opp = raw["opp"]

    # In-fight micro execution scan over [t_start, min(t_end + 2, t_start + 35)]
    frames = combat_frames["frames"]  # type: ignore[index]
    win_hi = min(t_end + 2.0, t_start + 35.0)
    r2 = local_radius * local_radius
    engage_r2 = 14.0 * 14.0

    our_in_range = 0
    our_firing = 0
    opp_in_range = 0
    opp_firing = 0
    has_cd_data = False
    peak_our_ehp = s_our["local_ehp"]
    opp_wounded_samples: list[float] = []
    n_fight_frames = 0

    for item in frames:
        ft = float(item[0])
        if ft < t_start - 0.5 or ft > win_hi:
            continue
        n_fight_frames += 1
        units = item[1]
        our_loc = [
            u for u in units
            if len(u) >= 9 and int(u[0]) == 1 and _is_combat_unit(u)
            and (float(u[2]) - float(cx)) ** 2 + (float(u[3]) - float(cy)) ** 2 <= r2
        ]
        opp_loc = [
            u for u in units
            if len(u) >= 9 and int(u[0]) == 0 and _is_combat_unit(u)
            and (float(u[2]) - float(cx)) ** 2 + (float(u[3]) - float(cy)) ** 2 <= r2
        ]
        cur_our_ehp = sum(float(u[4]) + float(u[6]) for u in our_loc)
        if cur_our_ehp > peak_our_ehp:
            peak_our_ehp = cur_our_ehp

        if opp_loc:
            wounded = sum(
                1 for u in opp_loc
                if (float(u[4]) + float(u[6])) / max(1.0, float(u[5]) + float(u[7])) < 0.5
            )
            opp_wounded_samples.append(wounded / len(opp_loc))

        # Check active firing rate among units within engage range of any enemy
        for u in our_loc:
            if len(u) >= 10:
                has_cd_data = True
                if any((float(u[2]) - float(e[2])) ** 2 + (float(u[3]) - float(e[3])) ** 2 <= engage_r2 for e in opp_loc):
                    our_in_range += 1
                    if int(u[9]) > 0:
                        our_firing += 1
        for u in opp_loc:
            if len(u) >= 10:
                has_cd_data = True
                if any((float(u[2]) - float(e[2])) ** 2 + (float(u[3]) - float(e[3])) ** 2 <= engage_r2 for e in our_loc):
                    opp_in_range += 1
                    if int(u[9]) > 0:
                        opp_firing += 1

    our_active_firing_pct = round(100.0 * our_firing / our_in_range, 1) if (has_cd_data and our_in_range >= 5 and our_firing > 0) else None
    opp_active_firing_pct = round(100.0 * opp_firing / opp_in_range, 1) if (has_cd_data and opp_in_range >= 5 and opp_firing > 0) else None
    trickle_ratio = round(peak_our_ehp / max(200.0, s_our["local_ehp"]), 2) if s_our["local_ehp"] > 0 else 1.0
    opp_wounded_pct = round(100.0 * sum(opp_wounded_samples) / len(opp_wounded_samples), 1) if opp_wounded_samples else 0.0
    elev_delta = round(s_our["mean_elev"] - s_opp["mean_elev"], 1)

    # Actionable HD sub-reasons (only flag clear, high-signal micro/terrain issues on lost/bad fights)
    hd_tags: list[str] = []
    hd_notes: list[str] = []
    lost_fight = float(eng.get("net_trade") or 0.0) < -150.0 or str(eng.get("verdict") or "") in ("LOSS", "DISASTER")

    if s_our["local_share"] < 0.62 and s_our["total_ehp"] >= 800.0:
        hd_tags.append("SPLIT_ARMY")
        hd_notes.append(f"Only {round(s_our['local_share'] * 100)}% of army EHP was at the fight ({int(s_our['local_ehp'])}/{int(s_our['total_ehp'])})")
    if trickle_ratio >= 1.45 and s_our["local_count"] >= 3:
        hd_tags.append("TRICKLE_FEED")
        hd_notes.append(f"Units arrived staggered (peak EHP {trickle_ratio:.2f}x initial -> conga-line feeding)")
    if raw["has_terrain"] and elev_delta <= -1.5 and (s_our["ramp_frac"] >= 0.08 or s_our["choke_density"] >= 0.25):
        hd_tags.append("UPHILL_CHOKE_TRAP")
        hd_notes.append(f"Fought uphill (elev Δ {elev_delta:+.1f}) through choke/ramp ({round(s_our['choke_density'] * 100)}% wall density)")
    elif raw["has_terrain"] and elev_delta <= -2.5:
        hd_tags.append("UPHILL_DISADVANTAGE")
        hd_notes.append(f"Fought from low ground (elev Δ {elev_delta:+.1f} vs enemy high ground)")
    if our_active_firing_pct is not None and our_active_firing_pct < 38.0 and (
        opp_active_firing_pct is None or our_active_firing_pct <= opp_active_firing_pct - 10.0
    ):
        hd_tags.append("IDLE_OR_STUTTER_DPS")
        opp_s = f" vs opp {opp_active_firing_pct:.0f}%" if opp_active_firing_pct is not None else ""
        hd_notes.append(f"Low active firing rate: only {our_active_firing_pct:.0f}% of in-range units shooting{opp_s}")
    if lost_fight and opp_wounded_pct >= 38.0 and s_opp["local_count"] >= 4:
        hd_tags.append("NO_FOCUS_FIRE")
        hd_notes.append(f"Poor focus fire: {opp_wounded_pct:.0f}% of surviving enemies sat below 50% EHP")
    if s_our["local_count"] >= 8 and s_our["spread"] < 3.4:
        hd_tags.append("SPLASH_CLUMP")
        hd_notes.append(f"Tightly clumped army (spread {s_our['spread']:.1f} tiles across {int(s_our['local_count'])} units)")
    if s_our["local_count"] >= 4 and s_our["hp_pct"] < 0.72:
        hd_tags.append("LOW_PRE_FIGHT_EHP")
        hd_notes.append(f"Engaged pre-damaged ({round(s_our['hp_pct'] * 100)}% starting HP+Shields)")

    return {
        "n_fight_frames": n_fight_frames,
        "has_terrain": raw["has_terrain"],
        "our_local_ehp": int(round(s_our["local_ehp"])),
        "opp_local_ehp": int(round(s_opp["local_ehp"])),
        "our_local_share_pct": round(s_our["local_share"] * 100.0, 1),
        "our_hp_pct": round(s_our["hp_pct"] * 100.0, 1),
        "opp_hp_pct": round(s_opp["hp_pct"] * 100.0, 1),
        "elev_diff": elev_delta,
        "our_choke_pct": round(s_our["choke_density"] * 100.0, 1),
        "our_spread": round(s_our["spread"], 2),
        "our_active_firing_pct": our_active_firing_pct,
        "opp_active_firing_pct": opp_active_firing_pct,
        "trickle_ratio": trickle_ratio,
        "opp_wounded_survivors_pct": opp_wounded_pct,
        "hd_tags": hd_tags,
        "hd_notes": hd_notes,
        "prefight_features": {k: round(v, 4) for k, v in feats.items()},
    }
