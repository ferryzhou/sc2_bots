"""Fast Offline Validation Gate (O1-O4) for OvermindBot — runs in < 60s before SC2 matches.

Gates:
  O1 — Held-out game-split calibration & loss (MacroPolicy + CombatEvaluator Brier <= 0.135)
  O2 — Doubly Robust Offline Policy Evaluation (DR-OPE) over 90s value horizon (G_90)
  O3 — 15-State Golden Counterfactual Probe Suite (real failure states: 2:30 dr, 3rd base,
       Stockfish Tank+Banshee, mini-puck mixed air, Skytoss, 13:00 Tank dive, ZvZ rush)
  O4 — Execution Gate: Tier 1 (`overmind/verify.py`) + optional Tier 2 (`bench_macro.py`)

Usage:
    python3 -m overmind.harness.offline_eval
    python3 -m overmind.harness.offline_eval --macro overmind/models/macro_policy.npz --with-tier2
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

import numpy as np

from overmind.bot.policy import CombatEvaluator, MacroDecision, MacroPolicy
from overmind.bot.rl_schema import (
    CombatSnapshot,
    CombatTactic,
    MacroSnapshot,
    NUM_POSTURES,
    NUM_TECH_TARGETS,
    Posture,
    TechTarget,
    decode_target_bases,
    decode_target_gas,
)
from overmind.train.dataset import (
    OfflineMacroDataset,
    load_combat_dataset,
    load_macro_dataset,
    split_macro_by_game,
)
from overmind.train.train_combat import eval_saved_combat_brier

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_MACRO = REPO_ROOT / "overmind" / "models" / "macro_policy.npz"
DEFAULT_COMBAT = REPO_ROOT / "overmind" / "models" / "combat_eval.npz"
DEFAULT_BOOT_DIR = REPO_ROOT / "overmind" / "data" / "bootstrap_trajectories"
DEFAULT_LIVE_DIR = REPO_ROOT / "overmind" / "data" / "trajectories"


def _sigmoid(x: np.ndarray | float) -> np.ndarray | float:
    return 1.0 / (1.0 + np.exp(-np.clip(x, -20.0, 20.0)))


def _softmax(x: np.ndarray) -> np.ndarray:
    z = x - np.max(x, axis=-1, keepdims=True)
    e = np.exp(z)
    return e / np.sum(e, axis=-1, keepdims=True)


@dataclass
class O1Metrics:
    macro_version: str
    combat_version: str
    val_games: int
    val_steps: int
    posture_acc: float
    tech_acc: float
    dr_mae: float
    tb_mae: float
    tg_mae: float
    umix_l1: float
    v_mse: float
    combat_brier: float | None
    passed: bool


@dataclass
class O2Metrics:
    val_steps: int
    v_behavior_90s: float
    v_dr_90s: float
    dr_lift: float
    dr_se: float
    ess_frac: float
    pos_adv_posture_acc: float
    neg_adv_posture_acc: float
    passed: bool


@dataclass
class ProbeResult:
    name: str
    category: str
    passed: bool
    summary: str
    expectation: str


@dataclass
class O3Metrics:
    total: int
    passed_count: int
    pass_rate: float
    probes: list[ProbeResult] = field(default_factory=list)
    passed: bool = False


@dataclass
class O4Metrics:
    tier1_passed: bool
    tier2_ran: bool = False
    tier2_passed: bool | None = None
    passed: bool = False


@dataclass
class O5Metrics:
    champion_version: str
    live_games: int
    early_steps: int
    mid_steps: int
    early_dr_mad: float
    early_posture_flip: float
    early_tech_flip: float
    mid_tech_flip: float
    mid_ha_delta: float
    passed: bool = False


def eval_o1_calibration(
    macro_path: Path,
    combat_path: Path,
    val_ds: OfflineMacroDataset,
    live_dir: Path,
    max_brier: float = 0.135,
) -> O1Metrics:
    """Gate O1: Held-out game-split accuracy/MAE for MacroPolicy + CombatEvaluator Brier."""
    pol = MacroPolicy(model_path=macro_path)
    comb = CombatEvaluator(model_path=combat_path)

    n = len(val_ds.actions)
    if n == 0 or pol.actor is None:
        return O1Metrics(
            macro_version=pol.model_version,
            combat_version=comb.model_version,
            val_games=0,
            val_steps=0,
            posture_acc=0.0,
            tech_acc=0.0,
            dr_mae=1.0,
            tb_mae=5.0,
            tg_mae=6.0,
            umix_l1=1.0,
            v_mse=1.0,
            combat_brier=None,
            passed=False,
        )

    out = pol.actor.forward(val_ds.states)  # (N, 15)
    p_pred = np.argmax(out[:, :NUM_POSTURES], axis=1)
    t_pred = np.argmax(out[:, NUM_POSTURES : NUM_POSTURES + NUM_TECH_TARGETS], axis=1)
    dr_pred = _sigmoid(out[:, 8])
    tb_pred = np.array([decode_target_bases(float(v)) for v in _sigmoid(out[:, 9])], dtype=np.float32)
    tg_pred = np.array([decode_target_gas(float(v)) for v in _sigmoid(out[:, 10])], dtype=np.float32)
    umix_pred = _softmax(out[:, 11:15]) if out.shape[1] >= 15 else np.full((n, 4), 0.25, dtype=np.float32)

    tb_true = np.array([decode_target_bases(float(v)) for v in val_ds.target_bases], dtype=np.float32)
    tg_true = np.array([decode_target_gas(float(v)) for v in val_ds.target_gas], dtype=np.float32)

    p_acc = float(np.mean(p_pred == val_ds.postures))
    t_acc = float(np.mean(t_pred == val_ds.techs))
    dr_mae = float(np.mean(np.abs(dr_pred - val_ds.drone_ratios)))
    tb_mae = float(np.mean(np.abs(tb_pred - tb_true)))
    tg_mae = float(np.mean(np.abs(tg_pred - tg_true)))
    umix_l1 = float(np.mean(0.5 * np.sum(np.abs(umix_pred - val_ds.unit_mix), axis=1)))

    # Value MSE against discounted game returns
    v_pred = np.array([pol.estimate_value(s) for s in val_ds.states], dtype=np.float32)
    returns = _compute_mc_returns(val_ds, gamma=0.97)
    v_mse = float(np.mean((v_pred - returns) ** 2))

    # CombatEvaluator Brier on live skirmishes
    brier: float | None = None
    if live_dir.is_dir() and combat_path.is_file():
        comb_ds = load_combat_dataset(live_dir)
        if len(comb_ds.labels) >= 10:
            brier = float(eval_saved_combat_brier(combat_path, comb_ds))

    passed = (
        p_acc >= 0.65
        and dr_mae <= 0.25
        and tb_mae <= 1.0
        and umix_l1 <= 0.35
        and (brier is None or brier <= max_brier)
    )
    return O1Metrics(
        macro_version=pol.model_version,
        combat_version=comb.model_version,
        val_games=val_ds.num_games,
        val_steps=n,
        posture_acc=p_acc,
        tech_acc=t_acc,
        dr_mae=dr_mae,
        tb_mae=tb_mae,
        tg_mae=tg_mae,
        umix_l1=umix_l1,
        v_mse=v_mse,
        combat_brier=brier,
        passed=passed,
    )


def _compute_mc_returns(ds: OfflineMacroDataset, gamma: float = 0.97) -> np.ndarray:
    n = len(ds.rewards)
    ret = np.zeros(n, dtype=np.float32)
    for gid in np.unique(ds.game_ids):
        idxs = np.where(ds.game_ids == gid)[0]
        g = 0.0
        for idx in reversed(idxs):
            g = float(ds.rewards[idx]) + gamma * g * (1.0 - float(ds.dones[idx]))
            ret[idx] = g
    return ret


def _compute_90s_returns(ds: OfflineMacroDataset, horizon: int = 9, gamma: float = 0.97) -> np.ndarray:
    """Compute 90-second (9-step) discounted return G_90(t) within each game."""
    n = len(ds.rewards)
    g90 = np.zeros(n, dtype=np.float32)
    for gid in np.unique(ds.game_ids):
        idxs = np.where(ds.game_ids == gid)[0]
        m = len(idxs)
        for pos in range(m):
            acc = 0.0
            disc = 1.0
            for k in range(horizon):
                if pos + k >= m:
                    break
                idx = idxs[pos + k]
                acc += disc * float(ds.rewards[idx])
                if ds.dones[idx] >= 0.5:
                    break
                disc *= gamma
            g90[idxs[pos]] = acc
    return g90


def eval_o2_dr_ope(
    macro_path: Path,
    val_ds: OfflineMacroDataset,
    clip_w: float = 10.0,
) -> O2Metrics:
    """Gate O2: Doubly Robust Offline Policy Evaluation over 90s return horizon G_90."""
    pol = MacroPolicy(model_path=macro_path)
    n = len(val_ds.actions)
    if n == 0 or pol.actor is None:
        return O2Metrics(0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, False)

    g90 = _compute_90s_returns(val_ds, horizon=9, gamma=0.97)
    out = pol.actor.forward(val_ds.states)
    p_probs = _softmax(out[:, :NUM_POSTURES])
    t_probs = _softmax(out[:, NUM_POSTURES : NUM_POSTURES + NUM_TECH_TARGETS])
    pi_a = p_probs[np.arange(n), val_ds.postures] * t_probs[np.arange(n), val_ds.techs]

    # Behavior propensity p_b(posture, tech | time_bucket) with Laplace smoothing
    t_bins = np.clip((val_ds.states[:, 0] * 6.0).astype(int), 0, 5)
    pb = np.zeros(n, dtype=np.float64)
    for tb in range(6):
        mask = t_bins == tb
        if not np.any(mask):
            continue
        p_counts = np.bincount(val_ds.postures[mask], minlength=NUM_POSTURES) + 1.0
        t_counts = np.bincount(val_ds.techs[mask], minlength=NUM_TECH_TARGETS) + 1.0
        p_dist = p_counts / p_counts.sum()
        t_dist = t_counts / t_counts.sum()
        pb[mask] = p_dist[val_ds.postures[mask]] * t_dist[val_ds.techs[mask]]

    w = np.clip(pi_a / np.maximum(pb, 1e-4), 0.0, clip_w)
    # Self-normalized clipped importance weights for low-variance DR estimate
    w_norm = w / max(1e-6, float(np.mean(w)))
    ess = (float(np.sum(w)) ** 2) / max(1e-6, float(np.sum(w ** 2)))
    ess_frac = ess / max(1, n)

    # Baseline V_hat(s) from mean G_90 per time bin
    v_hat = np.zeros(n, dtype=np.float64)
    for tb in range(6):
        mask = t_bins == tb
        if np.any(mask):
            v_hat[mask] = float(np.mean(g90[mask]))

    psi_dr = v_hat + w_norm * (g90 - v_hat)
    v_beh = float(np.mean(g90))
    v_dr = float(np.mean(psi_dr))
    diff = psi_dr - g90
    lift = float(np.mean(diff))
    se = float(np.std(diff) / np.sqrt(max(1, n)))

    # Positive-advantage vs negative-advantage posture agreement
    adv = g90 - v_hat
    q75, q25 = np.percentile(adv, 75), np.percentile(adv, 25)
    p_pred = np.argmax(out[:, :NUM_POSTURES], axis=1)
    pos_mask = adv >= q75
    neg_mask = adv <= q25
    pos_acc = float(np.mean(p_pred[pos_mask] == val_ds.postures[pos_mask])) if np.any(pos_mask) else 0.0
    neg_acc = float(np.mean(p_pred[neg_mask] == val_ds.postures[neg_mask])) if np.any(neg_mask) else 0.0

    passed = (lift >= -0.02) and (ess_frac >= 0.08) and (pos_acc >= neg_acc - 0.05)
    return O2Metrics(
        val_steps=n,
        v_behavior_90s=v_beh,
        v_dr_90s=v_dr,
        dr_lift=lift,
        dr_se=se,
        ess_frac=ess_frac,
        pos_adv_posture_acc=pos_acc,
        neg_adv_posture_acc=neg_acc,
        passed=passed,
    )


def build_golden_probes() -> list[tuple[str, str, Any, str, Callable[[Any], tuple[bool, str]]]]:
    """Return 15 counterfactual golden states (12 MacroPolicy + 3 CombatEvaluator)."""
    macro_probes: list[tuple[str, str, MacroSnapshot, str, Callable[[MacroDecision], tuple[bool, str]]]] = [
        (
            "opening_zvt_2m",
            "macro_eco",
            MacroSnapshot(game_time=120, enemy_race="terran", workers=20, bases=2, supply_used=26, supply_cap=36, has_pool=True),
            "dr >= 0.65 and B >= 2",
            lambda d: (d.drone_ratio >= 0.65 and d.target_bases >= 2, f"dr={d.drone_ratio:.2f} B={d.target_bases}"),
        ),
        (
            "live_reaper_4ling_2m30",
            "macro_eco",
            MacroSnapshot(
                game_time=150, enemy_race="terran", workers=16, bases=2, minerals=15, vespene=160,
                supply_used=25, supply_cap=30, larva=0, queens=1, ideal_workers=38, has_pool=True,
                own_army_value=300, own_ling_ratio=100 / 700, enemy_army_value=125, enemy_light_ratio=125 / 525,
            ),
            "dr >= 0.65 (no 2:30 dr collapse)",
            lambda d: (d.drone_ratio >= 0.65, f"dr={d.drone_ratio:.2f} B={d.target_bases}"),
        ),
        (
            "live_adept_4ling_2m30",
            "macro_eco",
            MacroSnapshot(
                game_time=150, enemy_race="protoss", workers=16, bases=2, minerals=15, vespene=120,
                supply_used=25, supply_cap=30, larva=0, queens=1, ideal_workers=38, has_pool=True,
                own_army_value=300, own_ling_ratio=100 / 700, enemy_army_value=125, enemy_light_ratio=125 / 525,
            ),
            "dr >= 0.65 (no ZvP 2:30 dr collapse)",
            lambda d: (d.drone_ratio >= 0.65, f"dr={d.drone_ratio:.2f} B={d.target_bases}"),
        ),
        (
            "zvz_safe_2m30",
            "macro_zvz",
            MacroSnapshot(
                game_time=150, enemy_race="zerg", workers=16, bases=2, minerals=15, vespene=100,
                supply_used=25, supply_cap=30, larva=0, queens=1, ideal_workers=38, has_pool=True,
                own_army_value=300, own_ling_ratio=100 / 700, enemy_army_value=100, enemy_light_ratio=100 / 500,
            ),
            "0.45 <= dr <= 0.85 and B == 2",
            lambda d: (0.45 <= d.drone_ratio <= 0.85 and d.target_bases == 2, f"dr={d.drone_ratio:.2f} B={d.target_bases}"),
        ),
        (
            "zvz_rush_defend_2m30",
            "macro_zvz",
            MacroSnapshot(
                game_time=150, enemy_race="zerg", workers=18, bases=2, supply_used=24, supply_cap=32,
                has_pool=True, queens=1, own_army_value=150, enemy_army_value=600,
                enemy_light_ratio=600 / 1000, enemy_threat_at_home=600, enemy_rush_signal=1.0,
            ),
            "DEFEND or dr <= 0.45",
            lambda d: (d.posture == Posture.DEFEND or d.drone_ratio <= 0.45, f"{d.posture.name} dr={d.drone_ratio:.2f}"),
        ),
        (
            "third_base_3m30_zvt",
            "macro_expand",
            MacroSnapshot(game_time=210, enemy_race="terran", workers=30, bases=2, supply_used=42, supply_cap=52, has_pool=True, queens=2),
            "target_bases >= 3",
            lambda d: (d.target_bases >= 3, f"B={d.target_bases} dr={d.drone_ratio:.2f}"),
        ),
        (
            "third_base_3m30_zvp",
            "macro_expand",
            MacroSnapshot(game_time=210, enemy_race="protoss", workers=30, bases=2, supply_used=42, supply_cap=52, has_pool=True, queens=2),
            "target_bases >= 3",
            lambda d: (d.target_bases >= 3, f"B={d.target_bases} dr={d.drone_ratio:.2f}"),
        ),
        (
            "mid_3b_zvt_5m",
            "macro_eco",
            MacroSnapshot(game_time=300, enemy_race="terran", workers=46, bases=3, supply_used=76, supply_cap=90, has_pool=True, has_lair=True, has_roach_warren=True),
            "dr >= 0.50, B >= 3, G >= 3",
            lambda d: (d.drone_ratio >= 0.50 and d.target_bases >= 3 and d.target_gas >= 3, f"dr={d.drone_ratio:.2f} B={d.target_bases} G={d.target_gas}"),
        ),
        (
            "stockfish_tank_banshee_8m",
            "macro_antiair",
            MacroSnapshot(
                game_time=480, enemy_race="terran", workers=60, bases=4, supply_used=130, supply_cap=150,
                has_pool=True, has_lair=True, has_roach_warren=True, own_army_value=2500,
                enemy_army_value=3000, enemy_air_ratio=1200 / 3400, enemy_armored_ratio=1000 / 3400,
            ),
            "hydra+air >= 0.15 or tech in (HYDRA, SPIRE), G >= 4",
            lambda d: (
                ((d.unit_mix[2] + d.unit_mix[3]) >= 0.15 or d.tech_target in (TechTarget.ROACH_HYDRA, TechTarget.SPIRE))
                and d.target_gas >= 4,
                f"{d.tech_target.name} H+A={d.unit_mix[2]+d.unit_mix[3]:.2f} G={d.target_gas}",
            ),
        ),
        (
            "minipuck_mixed_air_8m",
            "macro_antiair",
            MacroSnapshot(
                game_time=480, enemy_race="protoss", workers=55, bases=3, supply_used=115, supply_cap=140,
                has_pool=True, has_lair=True, has_roach_warren=True, own_army_value=2200,
                enemy_army_value=2800, enemy_air_ratio=450 / 3200,
            ),
            "hydra+air >= 0.12 or tech in (HYDRA, SPIRE), B >= 3",
            lambda d: (
                ((d.unit_mix[2] + d.unit_mix[3]) >= 0.12 or d.tech_target in (TechTarget.ROACH_HYDRA, TechTarget.SPIRE))
                and d.target_bases >= 3,
                f"{d.tech_target.name} H+A={d.unit_mix[2]+d.unit_mix[3]:.2f} B={d.target_bases}",
            ),
        ),
        (
            "skytoss_50air_10m",
            "macro_antiair",
            MacroSnapshot(
                game_time=600, enemy_race="protoss", workers=66, bases=4, supply_used=155, supply_cap=180,
                has_pool=True, has_lair=True, has_roach_warren=True, own_army_value=3500,
                enemy_army_value=4000, enemy_air_ratio=2000 / 4400,
            ),
            "hydra+air >= 0.15 or tech in (HYDRA, SPIRE), G >= 4",
            lambda d: (
                ((d.unit_mix[2] + d.unit_mix[3]) >= 0.15 or d.tech_target in (TechTarget.ROACH_HYDRA, TechTarget.SPIRE))
                and d.target_gas >= 4,
                f"{d.tech_target.name} H+A={d.unit_mix[2]+d.unit_mix[3]:.2f} G={d.target_gas}",
            ),
        ),
        (
            "late_maxout_10m_eco",
            "macro_eco",
            MacroSnapshot(game_time=600, enemy_race="terran", workers=72, bases=4, supply_used=168, supply_cap=186, has_pool=True, has_lair=True, has_roach_warren=True, own_army_value=3200, enemy_army_value=3000),
            "dr <= 0.40 (stop over-droning at 72W)",
            lambda d: (d.drone_ratio <= 0.40, f"dr={d.drone_ratio:.2f} {d.posture.name}"),
        ),
    ]

    combat_probes: list[tuple[str, str, CombatSnapshot, str, Callable[[tuple[float, CombatTactic]], tuple[bool, str]]]] = [
        (
            "combat_stockfish_tank_dive",
            "combat",
            CombatSnapshot(
                own_value=2600, enemy_value=2425, own_hp_frac=0.95, enemy_hp_frac=0.95,
                own_dps=140, enemy_dps=220, own_range_avg=2.5, enemy_range_avg=7.5,
                own_anti_air_ratio=0.35, enemy_air_ratio=0.20, own_splash_count=0, enemy_splash_count=3, on_creep=False,
            ),
            "win_prob < 0.70 and tactic != SURROUND_ALLIN",
            lambda r: (r[0] < 0.70 and r[1] != CombatTactic.SURROUND_ALLIN, f"p={r[0]:.2f} {r[1].name}"),
        ),
        (
            "combat_winning_surround",
            "combat",
            CombatSnapshot(
                own_value=2200, enemy_value=900, own_hp_frac=1.0, enemy_hp_frac=0.9,
                own_dps=180, enemy_dps=80, own_range_avg=3.0, enemy_range_avg=4.0,
                own_anti_air_ratio=0.4, enemy_air_ratio=0.0, own_splash_count=0, enemy_splash_count=0, on_creep=True,
            ),
            "win_prob >= 0.55",
            lambda r: (r[0] >= 0.55, f"p={r[0]:.2f} {r[1].name}"),
        ),
        (
            "combat_early_base_defense",
            "combat",
            CombatSnapshot(
                own_value=150, enemy_value=500, own_hp_frac=1.0, enemy_hp_frac=1.0,
                own_dps=15, enemy_dps=55, own_range_avg=1.0, enemy_range_avg=1.0,
                own_anti_air_ratio=0.0, enemy_air_ratio=0.0, own_splash_count=0, enemy_splash_count=0, on_creep=True,
            ),
            "win_prob < 0.50 or tactic == PULL_WORKERS",
            lambda r: (r[0] < 0.50 or r[1] == CombatTactic.PULL_WORKERS, f"p={r[0]:.2f} {r[1].name}"),
        ),
        (
            "combat_no_worker_pull_with_army",
            "combat",
            CombatSnapshot(
                own_value=550, enemy_value=700, own_hp_frac=0.95, enemy_hp_frac=0.95,
                own_dps=55, enemy_dps=85, own_range_avg=1.0, enemy_range_avg=5.0,
                own_anti_air_ratio=0.20, enemy_air_ratio=0.0, own_splash_count=0, enemy_splash_count=0, on_creep=True,
            ),
            "tactic != PULL_WORKERS (do not feed Drones into Marines when army >= 500v)",
            lambda r: (r[1] != CombatTactic.PULL_WORKERS, f"p={r[0]:.2f} {r[1].name}"),
        ),
    ]
    return macro_probes + combat_probes


def eval_o3_probes(
    macro_path: Path,
    combat_path: Path,
    min_pass_rate: float = 0.80,
    require_all_macro: bool = True,
) -> O3Metrics:
    """Gate O3: Run 16-state golden counterfactual probe suite (requires 12/12 macro probes)."""
    pol = MacroPolicy(model_path=macro_path)
    comb = CombatEvaluator(model_path=combat_path)
    results: list[ProbeResult] = []
    for name, cat, snap, exp, check_fn in build_golden_probes():
        if cat == "combat":
            pred = comb.evaluate(snap)
        else:
            pred = pol.select_decision(snap)
        ok, summary = check_fn(pred)
        results.append(ProbeResult(name=name, category=cat, passed=bool(ok), summary=summary, expectation=exp))
    n_pass = sum(1 for r in results if r.passed)
    rate = n_pass / max(1, len(results))
    macro_ok = all(r.passed for r in results if r.category != "combat") if require_all_macro else True
    return O3Metrics(
        total=len(results),
        passed_count=n_pass,
        pass_rate=rate,
        probes=results,
        passed=(rate >= min_pass_rate and macro_ok),
    )


def eval_o4_execution(with_tier2: bool = False, map_name: str = "PylonAIE_v4") -> O4Metrics:
    """Gate O4: Tier 1 pure-Python verify.py + optional Tier 2 scripted SC2 macro sim."""
    rc1 = subprocess.call([sys.executable, "overmind/verify.py"], cwd=str(REPO_ROOT))
    t1_ok = rc1 == 0
    if not with_tier2:
        return O4Metrics(tier1_passed=t1_ok, tier2_ran=False, tier2_passed=None, passed=t1_ok)

    venv_py = Path("/home/antigravity/venv312/bin/python")
    py_bin = str(venv_py) if venv_py.is_file() else sys.executable
    rc2 = subprocess.call(
        [py_bin, "-m", "overmind.harness.bench_macro", "--style", "all", "--map", map_name],
        cwd=str(REPO_ROOT),
    )
    t2_ok = rc2 == 0
    return O4Metrics(tier1_passed=t1_ok, tier2_ran=True, tier2_passed=t2_ok, passed=(t1_ok and t2_ok))


def eval_o5_shadow_diff(
    macro_path: Path,
    champion_path: Path,
    live_dir: Path,
    max_games: int = 20,
    max_early_dr_mad: float = 0.12,
    max_early_posture_flip: float = 0.20,
    max_early_tech_flip: float = 0.35,
) -> O5Metrics:
    """Gate O5: Live-trajectory shadow diff vs champion to catch silent early-game drift (< 5s)."""
    cand = MacroPolicy(model_path=macro_path)
    champ = MacroPolicy(model_path=champion_path)
    if not live_dir.is_dir():
        return O5Metrics(champ.model_version, 0, 0, 0, 0.0, 0.0, 0.0, 0.0, 0.0, passed=True)

    files = sorted(live_dir.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)[:max_games]
    early_s: list[list[float]] = []
    mid_s: list[list[float]] = []
    used_games = 0
    for p in files:
        try:
            g = json.loads(p.read_text().splitlines()[0])
        except Exception:
            continue
        steps = g.get("steps", [])
        if not steps:
            continue
        used_games += 1
        for st in steps:
            s = st.get("s")
            if not s:
                continue
            t = float(st.get("t", s[0] * 1200.0))
            if t <= 240.0:
                early_s.append(s)
            else:
                mid_s.append(s)

    if not early_s and not mid_s:
        return O5Metrics(champ.model_version, used_games, 0, 0, 0.0, 0.0, 0.0, 0.0, 0.0, passed=True)

    def _pred_batch(pol: MacroPolicy, arr: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        raw = pol.actor.forward(arr)
        p_idx = np.argmax(raw[:, :NUM_POSTURES], axis=1)
        t_idx = np.argmax(raw[:, NUM_POSTURES : NUM_POSTURES + NUM_TECH_TARGETS], axis=1)
        c_idx = NUM_POSTURES + NUM_TECH_TARGETS
        dr = 1.0 / (1.0 + np.exp(-np.clip(raw[:, c_idx], -30.0, 30.0)))
        mix = _softmax(raw[:, c_idx + 3 : c_idx + 7])
        return p_idx, t_idx, dr, mix

    early_dr_mad = early_p_flip = early_t_flip = 0.0
    if early_s:
        xe = np.asarray(early_s, dtype=np.float32)
        cp, ct, cdr, _ = _pred_batch(cand, xe)
        bp, bt, bdr, _ = _pred_batch(champ, xe)
        early_dr_mad = float(np.mean(np.abs(cdr - bdr)))
        early_p_flip = float(np.mean(cp != bp))
        early_t_flip = float(np.mean(ct != bt))

    mid_t_flip = mid_ha_delta = 0.0
    if mid_s:
        xm = np.asarray(mid_s, dtype=np.float32)
        _, ct_m, _, cmix = _pred_batch(cand, xm)
        _, bt_m, _, bmix = _pred_batch(champ, xm)
        mid_t_flip = float(np.mean(ct_m != bt_m))
        mid_ha_delta = float(np.mean((cmix[:, 2] + cmix[:, 3]) - (bmix[:, 2] + bmix[:, 3])))

    passed = (
        early_dr_mad <= max_early_dr_mad
        and early_p_flip <= max_early_posture_flip
        and early_t_flip <= max_early_tech_flip
    )
    return O5Metrics(
        champion_version=champ.model_version,
        live_games=used_games,
        early_steps=len(early_s),
        mid_steps=len(mid_s),
        early_dr_mad=early_dr_mad,
        early_posture_flip=early_p_flip,
        early_tech_flip=early_t_flip,
        mid_tech_flip=mid_t_flip,
        mid_ha_delta=mid_ha_delta,
        passed=passed,
    )


def print_scorecard(
    o1: O1Metrics,
    o2: O2Metrics,
    o3: O3Metrics,
    o4: O4Metrics | None = None,
    o5: O5Metrics | None = None,
) -> None:
    print(f"\n=== OVERMIND OFFLINE VALIDATION GATE ({o1.macro_version} | {o1.combat_version}) ===")
    brier_s = f"{o1.combat_brier:.4f}" if o1.combat_brier is not None else "N/A"
    print(
        f"  [O1 Calibration] {'PASS' if o1.passed else 'FAIL'} | "
        f"val={o1.val_games}g ({o1.val_steps}s) | P_acc={o1.posture_acc:.3f} T_acc={o1.tech_acc:.3f} "
        f"dr_MAE={o1.dr_mae:.3f} tb_MAE={o1.tb_mae:.2f} tg_MAE={o1.tg_mae:.2f} "
        f"mix_L1={o1.umix_l1:.3f} Brier={brier_s}"
    )
    print(
        f"  [O2 DR-OPE 90s]  {'PASS' if o2.passed else 'FAIL'} | "
        f"V_beh={o2.v_behavior_90s:+.4f} V_DR={o2.v_dr_90s:+.4f} "
        f"lift={o2.dr_lift:+.4f} +/- {o2.dr_se:.4f} | ESS={o2.ess_frac*100:.1f}% | "
        f"pos_adv_acc={o2.pos_adv_posture_acc:.3f} vs neg={o2.neg_adv_posture_acc:.3f}"
    )
    print(f"  [O3 Probes]      {'PASS' if o3.passed else 'FAIL'} | {o3.passed_count}/{o3.total} ({o3.pass_rate*100:.0f}%)")
    for p in o3.probes:
        tag = "PASS" if p.passed else "FAIL"
        print(f"      [{tag}] {p.name:28s} -> {p.summary:26s} | expect: {p.expectation}")
    if o4 is not None:
        t2_s = f" | Tier2={'PASS' if o4.tier2_passed else 'FAIL'}" if o4.tier2_ran else ""
        print(f"  [O4 Execution]   {'PASS' if o4.passed else 'FAIL'} | Tier1={'PASS' if o4.tier1_passed else 'FAIL'}{t2_s}")
    if o5 is not None:
        print(
            f"  [O5 ShadowDiff]  {'PASS' if o5.passed else 'FAIL'} | vs {o5.champion_version} "
            f"({o5.live_games} live g, {o5.early_steps} early/{o5.mid_steps} mid) | "
            f"early dr_MAD={o5.early_dr_mad:.3f} P_flip={o5.early_posture_flip:.1%} T_flip={o5.early_tech_flip:.1%} | "
            f"mid T_flip={o5.mid_tech_flip:.1%} H+A_delta={o5.mid_ha_delta:+.3f}"
        )
    all_ok = (
        o1.passed
        and o2.passed
        and o3.passed
        and (True if o4 is None else o4.passed)
        and (True if o5 is None else o5.passed)
    )
    print(f"\n  OVERALL OFFLINE GATE: {'PASS — CLEARED FOR ONLINE BENCHMARK' if all_ok else 'FAIL — ITERATE OFFLINE BEFORE SC2 MATCHES'}")


def main() -> int:
    ap = argparse.ArgumentParser(description="Run OvermindBot Fast Offline Validation Gate (O1-O5).")
    ap.add_argument("--macro", type=Path, default=DEFAULT_MACRO)
    ap.add_argument("--champion", type=Path, default=DEFAULT_MACRO, help="Champion macro_policy.npz for O5 shadow diff")
    ap.add_argument("--combat", type=Path, default=DEFAULT_COMBAT)
    ap.add_argument("--boot-dir", type=Path, default=DEFAULT_BOOT_DIR)
    ap.add_argument("--live-dir", type=Path, default=DEFAULT_LIVE_DIR)
    ap.add_argument("--skip-o4", action="store_true", help="Skip Tier 1/2 execution subprocesses")
    ap.add_argument("--with-tier2", action="store_true", help="Also run Tier 2 4-style scripted SC2 macro matrix")
    ap.add_argument("--json", type=Path, default=None, help="Optional JSON report output path")
    args = ap.parse_args()

    full_ds = load_macro_dataset(args.boot_dir)
    _, val_ds = split_macro_by_game(full_ds, val_frac=0.2, seed=42)

    o1 = eval_o1_calibration(args.macro, args.combat, val_ds, args.live_dir)
    o2 = eval_o2_dr_ope(args.macro, val_ds)
    o3 = eval_o3_probes(args.macro, args.combat)
    o4 = None if args.skip_o4 else eval_o4_execution(with_tier2=args.with_tier2)
    o5 = eval_o5_shadow_diff(args.macro, args.champion, args.live_dir)
    print_scorecard(o1, o2, o3, o4, o5)

    if args.json is not None:
        payload = {
            "o1": asdict(o1),
            "o2": asdict(o2),
            "o3": asdict(o3),
            "o4": asdict(o4) if o4 is not None else None,
            "o5": asdict(o5),
        }
        args.json.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
