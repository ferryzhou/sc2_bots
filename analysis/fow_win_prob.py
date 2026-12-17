"""Fog-of-War (partial-observability) SC2 win-probability model and benchmark (v2).

Evaluates how much predictive accuracy (AUC, Brier, ECE) survives when removing
omniscient opponent economy/tech/army diffs and keeping ONLY features a live bot
can observe under fog of war:
  1. `self_only`:        Our own economy, army, tech, losses, drawdowns, clock, matchup.
  2. `self_plus_combat`: `self_only` + combat-visible kill/trade & frontline geometry
                         + derived efficiency ratios (`tech_to_army`, `workers_per_min`,
                         `army_per_min`, `bank_to_income`, `kill_to_loss`, `loss_to_made`,
                         `eco_kill_to_loss`, `workers_per_base`) + combat-observed enemy
                         kills (`enemy_bases_killed`, `enemy_air_killed`, `enemy_cloak_killed`),
                         scored with a calibrated Logistic + HistGBDT ensemble (0.20 / 0.80).
  3. `omniscient_v5`:    Full P1-P2 diff v5 model (upper-bound oracle).

Usage:
    python analysis/fow_win_prob.py \\
        --pool aa:/tmp/bench_replays/aa --pool human:/tmp/bench_replays/human \\
        --workers 4 --save-model --out-json /tmp/fow_benchmark.json
"""

from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

import joblib
import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, roc_auc_score
from sklearn.model_selection import GroupKFold
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

_ANALYSIS_DIR = str(Path(__file__).resolve().parent)
if _ANALYSIS_DIR not in sys.path:
    sys.path.insert(0, _ANALYSIS_DIR)

import replay_features as rf
import win_prob_model as wpm

FOW_GBDT_PATH = Path(__file__).resolve().parent / "fow_win_prob_gbdt.joblib"
FOW_SCOUT_GBDT_PATH = Path(__file__).resolve().parent / "fow_scout_win_prob_gbdt.joblib"
_CACHED_FOW_BUNDLE: dict[str, Any] | None = None
_CACHED_FOW_SCOUT_BUNDLE: dict[str, Any] | None = None

_AIR_KILL_TYPES: frozenset[str] = frozenset(
    {
        "Mutalisk",
        "Corruptor",
        "BroodLord",
        "Viper",
        "VoidRay",
        "Phoenix",
        "Oracle",
        "Carrier",
        "Tempest",
        "Mothership",
        "Banshee",
        "VikingFighter",
        "Medivac",
        "Liberator",
        "LiberatorAG",
        "Raven",
        "Battlecruiser",
    }
)
_CLOAK_KILL_TYPES: frozenset[str] = frozenset(
    {
        "DarkTemplar",
        "Banshee",
        "Oracle",
        "WidowMine",
        "WidowMineBurrowed",
        "LurkerMP",
        "LurkerMPBurrowed",
        "Ghost",
    }
)
_TOWNHALL_TYPES: frozenset[str] = frozenset(
    {"Nexus", "CommandCenter", "OrbitalCommand", "PlanetaryFortress", "Hatchery", "Lair", "Hive"}
)

FOW_SELF_KEYS: tuple[str, ...] = (
    "workers",
    "bases",
    "income",
    "mined",
    "eco_val",
    "in_prog_eco",
    "bank",
    "avg_bank",
    "sq",
    "prod_buildings",
    "in_prog_army",
    "supply_block_frac",
    "supply_overbuild_frac",
    "prod_idle_sec",
    "food_used",
    "food_made",
    "active_army",
    "army_val",
    "army_made",
    "army_share",
    "army_supply",
    "army_supply_frac",
    "net_worth",
    "total_wealth",
    "tech_val",
    "upgrades",
    "combat_upgrades",
    "splash_val",
    "air_army_val",
    "anti_air_val",
    "cloak_threat_val",
    "detector_val",
    "static_def_val",
    "army_lost",
    "res_lost",
    "workers_lost",
    "bases_lost",
    "lost_eco",
    "lost_tech",
    "recent_lost_60s",
    "delta_workers_60s",
    "delta_income_60s",
    "delta_army_60s",
    "delta_army_120s",
    "delta_net_worth_60s",
    "delta_supply_60s",
    "worker_drawdown",
    "army_drawdown",
    "supply_drawdown",
    "home_deaths_60s",
    "is_protoss",
    "is_terran",
    "is_zerg",
)

FOW_COMBAT_EXTRA_KEYS: tuple[str, ...] = (
    "res_killed",
    "killed_eco",
    "trade_eff",
    "army_trade_eng",
    "total_trade_eff",
    "eco_trade_eff",
    "recent_trade_60s",
    "recent_army_trade_60s",
    "recent_eco_trade_60s",
    "frontline_pos_60s",
    "frontline_pos_all",
    "enemy_base_pressure_60s",
    "retention_ratio",
)

FOW_COMBAT_KEYS: tuple[str, ...] = FOW_SELF_KEYS + FOW_COMBAT_EXTRA_KEYS

_KEY_SPIKE_UPGRADES: frozenset[str] = frozenset(
    {
        "BlinkTech", "Charge", "ExtendedThermalLance", "WarpGateResearch", "PsiStormTech",
        "ProtossGroundWeaponsLevel1", "ProtossGroundWeaponsLevel2",
        "Stimpack", "ShieldWall", "PunisherGrenades", "TerranInfantryWeaponsLevel1",
        "TerranInfantryWeaponsLevel2", "TerranVehicleWeaponsLevel1", "BansheeCloak",
        "zerglingmovementspeed", "CentrificalHooks", "GlialReconstitution",
        "EvolveMuscularAugments", "EvolveGroovedSpines", "ZergMeleeWeaponsLevel1",
        "ZergMissileWeaponsLevel1",
    }
)
_POWER_SPLASH_UNITS: frozenset[str] = frozenset(
    {"Colossus", "HighTemplar", "Archon", "SiegeTank", "Medivac", "Liberator", "LurkerMP", "Mutalisk", "BroodLord"}
)

DERIVED_RATIO_KEYS: tuple[str, ...] = (
    "workers_per_min",
    "army_per_min",
    "tech_to_army",
    "bank_to_income",
    "loss_to_made",
    "workers_per_base",
    "kill_to_loss",
    "eco_kill_to_loss",
    "enemy_bases_killed",
    "enemy_air_killed",
    "enemy_cloak_killed",
    "recent_upgrades_60s",
    "key_spike_just_finished_60s",
    "key_spike_imminent_30s",
    "splash_unit_spike_60s",
)

SCOUT_MEMORY_KEYS: tuple[str, ...] = (
    "scouted_enemy_bases",
    "scouted_base_diff",
    "scouted_enemy_tech_tier",
    "scouted_enemy_air",
    "scouted_enemy_cloak",
    "scouted_army_val_lag60",
)

_TIER2_TECH: frozenset[str] = frozenset(
    {"RoboticsFacility", "TwilightCouncil", "Stargate", "Factory", "Starport", "Lair", "RoachWarren", "BanelingNest"}
)
_TIER3_TECH: frozenset[str] = frozenset(
    {"RoboticsBay", "TemplarArchive", "DarkShrine", "FleetBeacon", "Armory", "FusionCore", "GhostAcademy", "Hive", "Spire", "GreaterSpire", "LurkerDenMP", "InfestationPit", "UltraliskCavern"}
)
_AIR_TECH_STRUCTS: frozenset[str] = frozenset({"Stargate", "FleetBeacon", "Starport", "Spire", "GreaterSpire"})
_CLOAK_TECH_STRUCTS: frozenset[str] = frozenset({"DarkShrine", "GhostAcademy", "LurkerDenMP", "StarportTechLab"})

META_KEYS: tuple[str, ...] = (
    "game_time_sec",
    "opp_is_protoss",
    "opp_is_terran",
    "opp_is_zerg",
)


def _opp_race_flags(opp_race: str) -> tuple[float, float, float]:
    r = (opp_race or "").upper()
    return (
        1.0 if r.startswith("P") else 0.0,
        1.0 if r.startswith("T") else 0.0,
        1.0 if r.startswith("Z") else 0.0,
    )


def build_fow_vector(
    snap: dict[str, Any],
    time_sec: float,
    opp_race: str,
    keys: tuple[str, ...] = FOW_COMBAT_KEYS,
    *,
    include_derived: bool = False,
    combat_intel: dict[str, float] | None = None,
    scout_intel: dict[str, float] | None = None,
) -> list[float]:
    """Convert a single-player snapshot + clock + opponent race into a flat feature vector."""
    opp_p, opp_t, opp_z = _opp_race_flags(opp_race)
    vec = [float(snap.get(k, 0.0)) for k in keys]
    if include_derived:
        t_min = max(float(time_sec) / 60.0, 1.0)
        workers = float(snap.get("workers", 0.0))
        bases = float(snap.get("bases", 1.0))
        army_v = float(snap.get("army_val", 0.0))
        tech_v = float(snap.get("tech_val", 0.0))
        bank = float(snap.get("bank", 0.0))
        inc = float(snap.get("income", 0.0))
        a_lost = float(snap.get("army_lost", 0.0))
        a_made = float(snap.get("army_made", 0.0))
        r_kill = float(snap.get("res_killed", 0.0))
        r_lost = float(snap.get("res_lost", 0.0))
        e_kill = float(snap.get("killed_eco", 0.0))
        e_lost = float(snap.get("lost_eco", 0.0))
        intel = combat_intel or {}
        vec.extend(
            [
                workers / t_min,
                army_v / t_min,
                min(tech_v / max(army_v, 200.0), 10.0),
                min(bank / max(inc, 100.0), 10.0),
                min(a_lost / max(a_made, 200.0), 2.0),
                workers / max(bases, 1.0),
                min(r_kill / max(r_lost, 200.0), 10.0),
                min(e_kill / max(e_lost, 100.0), 10.0),
                float(intel.get("enemy_bases_killed", snap.get("enemy_bases_killed", 0.0))),
                float(intel.get("enemy_air_killed", snap.get("enemy_air_killed", 0.0))),
                float(intel.get("enemy_cloak_killed", snap.get("enemy_cloak_killed", 0.0))),
                float(intel.get("recent_upgrades_60s", snap.get("recent_upgrades_60s", 0.0))),
                float(intel.get("key_spike_just_finished_60s", snap.get("key_spike_just_finished_60s", 0.0))),
                float(intel.get("key_spike_imminent_30s", snap.get("key_spike_imminent_30s", 0.0))),
                float(intel.get("splash_unit_spike_60s", snap.get("splash_unit_spike_60s", 0.0))),
            ]
        )
    if scout_intel is not None:
        our_bases = float(snap.get("bases", 1.0))
        s_bases = float(scout_intel.get("scouted_enemy_bases", 1.0))
        vec.extend(
            [
                s_bases,
                our_bases - s_bases,
                float(scout_intel.get("scouted_enemy_tech_tier", 1.0)),
                float(scout_intel.get("scouted_enemy_air", 0.0)),
                float(scout_intel.get("scouted_enemy_cloak", 0.0)),
                float(scout_intel.get("scouted_army_val_lag60", 0.0)),
            ]
        )
    vec.extend([float(time_sec), opp_p, opp_t, opp_z])
    return vec


def _scout_memory_at(ev: dict[str, Any], opp_pid: int, cutoff: int, lag_sec: int = 60) -> dict[str, float]:
    """Realistic 60s-lagged scouted enemy memory (bases, tech tier, air/cloak spotted, army)."""
    t_s = max(0, cutoff - lag_sec)
    bases = 0
    tier = 1.0
    air_seen = 0.0
    cloak_seen = 0.0
    army_val = 0.0
    for u in ev["units"].values():
        u_pid, u_name, born_s, died_s = u[0], u[1], u[2], u[3]
        if u_pid != opp_pid or born_s is None or born_s > t_s:
            continue
        alive = died_s is None or died_s > t_s
        if alive:
            if u_name in _TOWNHALL_TYPES:
                bases += 1
            if rf.is_army(u_name):
                army_val += float(rf.val(u_name))
        if u_name in _TIER3_TECH:
            tier = max(tier, 3.0)
        elif u_name in _TIER2_TECH:
            tier = max(tier, 2.0)
        if u_name in _AIR_TECH_STRUCTS or u_name in _AIR_KILL_TYPES:
            air_seen = 1.0
        if u_name in _CLOAK_TECH_STRUCTS or u_name in _CLOAK_KILL_TYPES:
            cloak_seen = 1.0
    return {
        "scouted_enemy_bases": float(max(bases, 1)),
        "scouted_enemy_tech_tier": tier,
        "scouted_enemy_air": air_seen,
        "scouted_enemy_cloak": cloak_seen,
        "scouted_army_val_lag60": army_val,
    }


def _combat_intel_at(ev: dict[str, Any], opp_pid: int, cutoff: int) -> dict[str, float]:
    """Strictly live-observable enemy unit kills + own power-spike timing signals at `cutoff`."""
    our_pid = 3 - opp_pid
    bases_k = 0
    air_k = 0
    cloak_k = 0
    splash_new = 0
    for u in ev["units"].values():
        u_pid, u_name, born_s, died_s = u[0], u[1], u[2], u[3]
        if u_pid == opp_pid and died_s is not None and died_s <= cutoff:
            if u_name in _TOWNHALL_TYPES:
                bases_k += 1
            if u_name in _AIR_KILL_TYPES:
                air_k += 1
            if u_name in _CLOAK_KILL_TYPES:
                cloak_k += 1
        elif u_pid == our_pid and u_name in _POWER_SPLASH_UNITS and born_s is not None and cutoff - 60 <= born_s <= cutoff:
            splash_new += 1
    upgs = ev["upgrades"][our_pid]
    return {
        "enemy_bases_killed": float(bases_k),
        "enemy_air_killed": float(air_k),
        "enemy_cloak_killed": float(cloak_k),
        "recent_upgrades_60s": float(sum(1 for sec, _ in upgs if cutoff - 60 <= sec <= cutoff)),
        "key_spike_just_finished_60s": float(
            sum(1 for sec, name in upgs if name in _KEY_SPIKE_UPGRADES and cutoff - 60 <= sec <= cutoff)
        ),
        "key_spike_imminent_30s": float(
            sum(1 for sec, name in upgs if name in _KEY_SPIKE_UPGRADES and cutoff < sec <= cutoff + 30)
        ),
        "splash_unit_spike_60s": float(min(splash_new, 5)),
    }


def _resolve_meta_winners(pdir: Path) -> dict[str, int]:
    """Load winner_pid overrides from aa_meta.json if present (AI Arena replays strip winners)."""
    meta_path = pdir / "aa_meta.json"
    if not meta_path.exists():
        return {}
    raw = json.loads(meta_path.read_text())
    out: dict[str, int] = {}
    for mid, info in raw.items():
        t = info.get("type", "")
        if t == "Player1Win":
            out[str(mid)] = 1
        elif t == "Player2Win":
            out[str(mid)] = 2
    return out


def _extract_replay_rows(args: tuple[str, str, int | None]) -> list[dict[str, Any]]:
    """Worker-safe replay parser (NO joblib/GBDT calls inside forked workers)."""
    pool_label, rp_str, winner_override = args
    ev = rf.load_replay_events(rp_str)
    if not ev:
        return []
    winner = ev.get("winner_pid")
    if winner not in (1, 2):
        winner = winner_override
    if winner not in (1, 2):
        return []
    dur = int(ev["length"])
    if dur < 180:
        return []
    r1 = (ev["players"][1]["race"] or "?")[0].upper()
    r2 = (ev["players"][2]["race"] or "?")[0].upper()
    if r1 not in ("P", "T", "Z") or r2 not in ("P", "T", "Z"):
        return []  # Skip custom-mod replays (e.g. SCBW)

    rows: list[dict[str, Any]] = []
    cutoffs = list(range(120, min(dur, 1080) + 1, 60))
    for t in cutoffs:
        pair = rf.extract_pair_at(ev, t)
        ctx = pair["context"]
        diff = pair["diff"]
        for pid in (1, 2):
            opp_pid = 3 - pid
            snap = pair[f"p{pid}"]
            opp_race = ev["players"][opp_pid]["race"]
            intel = _combat_intel_at(ev, opp_pid, t)
            scout = _scout_memory_at(ev, opp_pid, t, lag_sec=60)
            rows.append(
                {
                    "replay_id": Path(rp_str).name,
                    "pool": pool_label,
                    "t": t,
                    "pid": pid,
                    "won": 1 if winner == pid else 0,
                    "self_vec": build_fow_vector(snap, t, opp_race, FOW_SELF_KEYS),
                    "combat_vec": build_fow_vector(
                        snap, t, opp_race, FOW_COMBAT_KEYS, include_derived=True, combat_intel=intel
                    ),
                    "scout_vec": build_fow_vector(
                        snap,
                        t,
                        opp_race,
                        FOW_COMBAT_KEYS,
                        include_derived=True,
                        combat_intel=intel,
                        scout_intel=scout,
                    ),
                    "diff": diff,
                    "context": ctx,
                }
            )
    return rows


def _ece(y_true: np.ndarray, probs: np.ndarray, n_bins: int = 10) -> float:
    bins = np.linspace(0.0, 1.0, n_bins + 1)
    ece = 0.0
    n = len(y_true)
    for i in range(n_bins):
        mask = (probs >= bins[i]) & (probs < bins[i + 1] if i < n_bins - 1 else probs <= bins[i + 1])
        if np.any(mask):
            ece += (np.sum(mask) / n) * abs(float(np.mean(y_true[mask])) - float(np.mean(probs[mask])))
    return float(ece)


def _metrics_slice(y: np.ndarray, p: np.ndarray) -> dict[str, float]:
    if len(y) < 10 or len(np.unique(y)) < 2:
        return {"n": int(len(y)), "auc": float("nan"), "brier": float("nan"), "ece": float("nan")}
    return {
        "n": int(len(y)),
        "auc": round(float(roc_auc_score(y, p)), 4),
        "brier": round(float(brier_score_loss(y, p)), 4),
        "ece": round(_ece(y, p), 4),
    }


def _make_gbdt() -> HistGradientBoostingClassifier:
    return HistGradientBoostingClassifier(
        max_iter=260,
        learning_rate=0.04,
        max_leaf_nodes=24,
        min_samples_leaf=45,
        l2_regularization=2.5,
        random_state=42,
    )


def _make_logreg() -> Pipeline:
    return Pipeline(
        [
            ("scaler", StandardScaler()),
            ("lr", LogisticRegression(C=0.25, max_iter=500)),
        ]
    )


def run_benchmark(
    pools: list[tuple[str, Path]],
    workers: int = 4,
    save_model: bool = False,
) -> dict[str, Any]:
    """Run 5-fold GroupKFold Fog-of-War benchmark vs omniscient v5."""
    tasks: list[tuple[str, str, int | None]] = []
    for label, pdir in pools:
        meta_w = _resolve_meta_winners(pdir)
        for rp in sorted(pdir.glob("*.SC2Replay")):
            parts = rp.stem.split("_")
            mid = parts[1] if len(parts) > 1 and parts[0] == "aa" else rp.stem
            tasks.append((label, str(rp), meta_w.get(mid)))

    all_rows: list[dict[str, Any]] = []
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for chunk in ex.map(_extract_replay_rows, tasks, chunksize=8):
            all_rows.extend(chunk)

    if not all_rows:
        raise RuntimeError("No valid replays parsed for FoW benchmark.")

    X_self = np.asarray([r["self_vec"] for r in all_rows], dtype=np.float32)
    X_combat = np.asarray([r["combat_vec"] for r in all_rows], dtype=np.float32)
    X_scout = np.asarray([r["scout_vec"] for r in all_rows], dtype=np.float32)
    y = np.asarray([r["won"] for r in all_rows], dtype=np.int32)
    groups = np.asarray([r["replay_id"] for r in all_rows])
    times = np.asarray([r["t"] for r in all_rows], dtype=np.int32)
    pool_arr = np.asarray([r["pool"] for r in all_rows])

    p_omni = np.asarray(
        wpm.predict_win_prob_batch(
            [r["diff"] for r in all_rows],
            [r["pid"] for r in all_rows],
            [r["context"] for r in all_rows],
        ),
        dtype=np.float64,
    )

    gkf = GroupKFold(n_splits=5)
    oof_self = np.zeros(len(y), dtype=np.float64)
    oof_combat = np.zeros(len(y), dtype=np.float64)
    oof_scout = np.zeros(len(y), dtype=np.float64)
    for tr_idx, va_idx in gkf.split(X_self, y, groups):
        m_s = _make_gbdt()
        m_s.fit(X_self[tr_idx], y[tr_idx])
        oof_self[va_idx] = m_s.predict_proba(X_self[va_idx])[:, 1]

        m_c = _make_gbdt()
        m_c.fit(X_combat[tr_idx], y[tr_idx])
        lr_c = _make_logreg()
        lr_c.fit(X_combat[tr_idx], y[tr_idx])
        oof_combat[va_idx] = (
            0.80 * m_c.predict_proba(X_combat[va_idx])[:, 1]
            + 0.20 * lr_c.predict_proba(X_combat[va_idx])[:, 1]
        )

        m_sc = _make_gbdt()
        m_sc.fit(X_scout[tr_idx], y[tr_idx])
        lr_sc = _make_logreg()
        lr_sc.fit(X_scout[tr_idx], y[tr_idx])
        oof_scout[va_idx] = (
            0.80 * m_sc.predict_proba(X_scout[va_idx])[:, 1]
            + 0.20 * lr_sc.predict_proba(X_scout[va_idx])[:, 1]
        )

    if save_model:
        final_gbdt = _make_gbdt()
        final_gbdt.fit(X_combat, y)
        final_lr = _make_logreg()
        final_lr.fit(X_combat, y)
        bundle = {
            "version": "fow_v3",
            "feature_keys": list(FOW_COMBAT_KEYS) + list(DERIVED_RATIO_KEYS) + list(META_KEYS),
            "include_derived": True,
            "include_scout": False,
            "model": final_gbdt,
            "logreg": final_lr,
            "gbdt_weight": 0.80,
            "n_replays": int(len(set(groups))),
            "n_rows": int(len(y)),
            "oof_auc": round(float(roc_auc_score(y, oof_combat)), 4),
        }
        joblib.dump(bundle, FOW_GBDT_PATH, compress=3)

        sc_gbdt = _make_gbdt()
        sc_gbdt.fit(X_scout, y)
        sc_lr = _make_logreg()
        sc_lr.fit(X_scout, y)
        sc_bundle = {
            "version": "fow_scout_v1",
            "feature_keys": list(FOW_COMBAT_KEYS) + list(DERIVED_RATIO_KEYS) + list(SCOUT_MEMORY_KEYS) + list(META_KEYS),
            "include_derived": True,
            "include_scout": True,
            "model": sc_gbdt,
            "logreg": sc_lr,
            "gbdt_weight": 0.80,
            "n_replays": int(len(set(groups))),
            "n_rows": int(len(y)),
            "oof_auc": round(float(roc_auc_score(y, oof_scout)), 4),
        }
        joblib.dump(sc_bundle, FOW_SCOUT_GBDT_PATH, compress=3)

    phases = {
        "overall": np.ones(len(y), dtype=bool),
        "early_2_5m": (times >= 120) & (times <= 300),
        "mid_6_10m": (times >= 360) & (times <= 600),
        "late_11_18m": times >= 660,
    }
    for pname in sorted(set(pool_arr)):
        phases[f"pool_{pname}"] = pool_arr == pname

    report: dict[str, Any] = {
        "n_replays": int(len(set(groups))),
        "n_samples": int(len(y)),
        "models": {},
    }
    for name, preds in (
        ("self_only", oof_self),
        ("self_plus_combat", oof_combat),
        ("fow_plus_scout", oof_scout),
        ("omniscient_v5", p_omni),
    ):
        report["models"][name] = {
            sl: _metrics_slice(y[mask], preds[mask]) for sl, mask in phases.items()
        }
    return report


def load_fow_bundle() -> dict[str, Any]:
    """Load the saved Fog-of-War model bundle from disk (cached)."""
    global _CACHED_FOW_BUNDLE
    if _CACHED_FOW_BUNDLE is None:
        if not FOW_GBDT_PATH.exists():
            raise FileNotFoundError(
                f"Fog-of-War model not found at {FOW_GBDT_PATH}. Train with --save-model."
            )
        _CACHED_FOW_BUNDLE = joblib.load(FOW_GBDT_PATH)
    return _CACHED_FOW_BUNDLE


def load_fow_scout_bundle() -> dict[str, Any]:
    """Load the saved Scout-Memory Fog-of-War model bundle from disk (cached)."""
    global _CACHED_FOW_SCOUT_BUNDLE
    if _CACHED_FOW_SCOUT_BUNDLE is None:
        if not FOW_SCOUT_GBDT_PATH.exists():
            raise FileNotFoundError(
                f"Scout FoW model not found at {FOW_SCOUT_GBDT_PATH}. Train with --save-model."
            )
        _CACHED_FOW_SCOUT_BUNDLE = joblib.load(FOW_SCOUT_GBDT_PATH)
    return _CACHED_FOW_SCOUT_BUNDLE


def predict_fow_win_prob(
    snap: dict[str, Any],
    time_sec: float,
    opp_race: str,
    bundle: dict[str, Any] | None = None,
    combat_intel: dict[str, float] | None = None,
    scout_intel: dict[str, float] | None = None,
) -> float:
    """Predict live win probability from strictly fog-of-war observable features.

    When `scout_intel` is provided (e.g. `scouted_enemy_bases`, `scouted_enemy_tech_tier`,
    `scouted_enemy_air`, `scouted_enemy_cloak`, `scouted_army_val_lag60`), automatically
    uses the scout-memory bundle (`fow_scout_win_prob_gbdt.joblib`) if available.
    """
    if bundle is not None:
        b = bundle
    elif scout_intel is not None and FOW_SCOUT_GBDT_PATH.exists():
        b = load_fow_scout_bundle()
    else:
        b = load_fow_bundle()
    inc_d = bool(b.get("include_derived", False))
    inc_s = bool(b.get("include_scout", False))
    vec = np.asarray(
        [
            build_fow_vector(
                snap,
                time_sec,
                opp_race,
                FOW_COMBAT_KEYS,
                include_derived=inc_d,
                combat_intel=combat_intel,
                scout_intel=(scout_intel or {}) if inc_s else None,
            )
        ],
        dtype=np.float32,
    )
    p_gb = float(b["model"].predict_proba(vec)[0, 1])
    if "logreg" in b:
        w = float(b.get("gbdt_weight", 0.80))
        p_lr = float(b["logreg"].predict_proba(vec)[0, 1])
        return w * p_gb + (1.0 - w) * p_lr
    return p_gb


def _parse_pool(spec: str) -> tuple[str, Path]:
    if ":" in spec:
        label, path = spec.split(":", 1)
        return label, Path(path)
    p = Path(spec)
    return p.name, p


def main() -> None:
    ap = argparse.ArgumentParser(description="Fog-of-War SC2 win-probability benchmark & trainer")
    ap.add_argument("--pool", action="append", required=True, help="Replay dir or label:dir")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--save-model", action="store_true", help="Save trained FoW model to joblib")
    ap.add_argument("--out-json", type=str, default="")
    args = ap.parse_args()

    pools = [_parse_pool(s) for s in args.pool]
    rep = run_benchmark(pools, workers=args.workers, save_model=args.save_model)
    if args.out_json:
        Path(args.out_json).write_text(json.dumps(rep, indent=2))
    print(json.dumps(rep, indent=2))


if __name__ == "__main__":
    main()
