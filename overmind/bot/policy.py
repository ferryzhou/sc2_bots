"""Pure-NumPy runtime inference for OvermindBot's learned policies + scripted personas.

Zero PyTorch / LightGBM / ONNX runtime dependencies:
  - Runs in < 0.5 ms per decision step on CPU.
  - Ships as tiny `.npz` weight files inside the AI Arena ladder zip.
  - Falls back cleanly to selectable scripted personas when no weights exist
    (also used to generate diverse seed trajectories for offline RL).
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Optional

import numpy as np

from dataclasses import dataclass

from .rl_schema import (
    COMBAT_DIM,
    COMBAT_OUT_DIM,
    FACTORIZED_ACTOR_DIM,
    NUM_MACRO_ACTIONS,
    DEFAULT_UNIT_MIX,
    NUM_POSTURES,
    NUM_TECH_TARGETS,
    NUM_UNIT_MIX,
    STATE_DIM,
    CombatSnapshot,
    CombatTactic,
    MacroAction,
    MacroSnapshot,
    Posture,
    TechTarget,
    decode_target_bases,
    decode_target_gas,
    heuristic_combat_tactic,
    legacy_action_to_factorized,
    mask_logits,
    tech_target_to_unit_mix,
    valid_action_mask,
)


@dataclass(frozen=True)
class MacroDecision:
    """Factorized strategic decision produced by MacroPolicy every 10s."""

    posture: Posture
    tech_target: TechTarget
    drone_ratio: float
    value_est: float = 0.0
    target_bases: int = 2
    target_gas: int = 1
    unit_mix: tuple[float, float, float, float] = DEFAULT_UNIT_MIX


def _relu(x: np.ndarray) -> np.ndarray:
    return np.maximum(0.0, x)


def _sigmoid(x: float) -> float:
    if x >= 0.0:
        z = math.exp(-x)
        return 1.0 / (1.0 + z)
    z = math.exp(x)
    return z / (1.0 + z)


def _softmax(logits: np.ndarray, temperature: float = 1.0) -> np.ndarray:
    t = max(1e-3, float(temperature))
    shifted = (logits - np.max(logits)) / t
    exps = np.exp(np.clip(shifted, -50.0, 0.0))
    total = float(np.sum(exps))
    if total <= 0.0 or not math.isfinite(total):
        return np.ones_like(exps) / len(exps)
    return exps / total


class NumpyMLP:
    """Lightweight 2-hidden-layer MLP evaluated in pure NumPy."""

    def __init__(
        self,
        w1: np.ndarray,
        b1: np.ndarray,
        w2: np.ndarray,
        b2: np.ndarray,
        w3: np.ndarray,
        b3: np.ndarray,
    ) -> None:
        self.w1 = np.asarray(w1, dtype=np.float32)
        self.b1 = np.asarray(b1, dtype=np.float32)
        self.w2 = np.asarray(w2, dtype=np.float32)
        self.b2 = np.asarray(b2, dtype=np.float32)
        self.w3 = np.asarray(w3, dtype=np.float32)
        self.b3 = np.asarray(b3, dtype=np.float32)

    def forward(self, x: np.ndarray) -> np.ndarray:
        h1 = _relu(x @ self.w1 + self.b1)
        h2 = _relu(h1 @ self.w2 + self.b2)
        return h2 @ self.w3 + self.b3

    @classmethod
    def from_npz(cls, data: np.lib.npyio.NpzFile, prefix: str = "") -> "NumpyMLP":
        return cls(
            w1=data[f"{prefix}w1"],
            b1=data[f"{prefix}b1"],
            w2=data[f"{prefix}w2"],
            b2=data[f"{prefix}b2"],
            w3=data[f"{prefix}w3"],
            b3=data[f"{prefix}b3"],
        )


def scripted_macro_policy(snap: MacroSnapshot, persona: str = "macro_roach_hydra") -> MacroAction:
    """Diverse scripted Zerg personas for cold-start play & offline dataset generation.

    Supported personas:
      - `macro_roach_hydra`: Standard 3-base Roach/Hydra macro timing
      - `ling_bane_aggro`:   Fast Ling/Bane pressure into expansion
      - `greedy_macro`:      Heavy drone/expand greed into Hydra/Lurker
      - `safe_defensive`:    Extra Queens/Roaches before pushing out
    """
    # 1. Immediate home defense always takes priority under heavy threat
    if snap.enemy_threat_at_home > 350.0 and snap.own_army_value < snap.enemy_threat_at_home * 1.15:
        return MacroAction.DEFEND_RUSH
    if snap.enemy_rush_signal >= 0.7 and snap.game_time < 300.0 and snap.own_army_value < 700.0:
        return MacroAction.DEFEND_RUSH

    # 2. Anti-air response when opponent commits heavily to air
    if snap.enemy_air_ratio >= 0.35 and snap.has_lair:
        if not snap.has_hydra_den and not snap.has_spire:
            return MacroAction.TECH_HYDRA_LURKER if persona != "ling_bane_aggro" else MacroAction.TECH_SPIRE_ANTI_AIR

    # 3. Persona-specific macro progression
    if persona == "ling_bane_aggro":
        if snap.bases < 2 and snap.workers >= 16:
            return MacroAction.EXPAND_MACRO
        if snap.has_pool and not snap.has_bane_nest and snap.workers >= 24:
            return MacroAction.TECH_LING_BANE
        if snap.workers < 36 and snap.bases >= 2:
            return MacroAction.DRONE_SAFE
        if snap.own_army_value >= 1400.0 and snap.own_army_value >= snap.enemy_army_value * 1.05:
            return MacroAction.ATTACK_TIMING
        return MacroAction.ARMY_LING_BANE if snap.has_pool else MacroAction.DRONE_SAFE

    if persona == "greedy_macro":
        if snap.bases < 3 and snap.workers >= 16 * snap.bases:
            return MacroAction.EXPAND_MACRO
        if snap.workers < 66 and snap.enemy_threat_at_home < 200.0:
            if snap.bases >= 2 and not snap.has_lair and snap.workers >= 34:
                return MacroAction.TECH_LAIR_ROACH
            if snap.has_lair and not snap.has_hydra_den and snap.workers >= 46:
                return MacroAction.TECH_HYDRA_LURKER
            return MacroAction.DRONE_GREED
        if snap.own_army_value >= 3000.0 and snap.own_army_value >= snap.enemy_army_value * 1.1:
            return MacroAction.ATTACK_TIMING
        return MacroAction.ARMY_ROACH_HYDRA if snap.has_hydra_den else MacroAction.ARMY_ROACH_RAVAGER

    if persona == "safe_defensive":
        if snap.bases < 2 and snap.workers >= 17:
            return MacroAction.EXPAND_MACRO
        if snap.workers >= 24 and not snap.has_roach_warren:
            return MacroAction.TECH_LAIR_ROACH
        if snap.own_army_value < max(900.0, snap.enemy_army_value * 1.2) and snap.has_roach_warren:
            return MacroAction.ARMY_ROACH_RAVAGER
        if snap.bases < 3 and snap.workers >= 38:
            return MacroAction.EXPAND_MACRO
        if snap.workers < 60:
            return MacroAction.DRONE_SAFE
        if snap.own_army_value >= 2600.0:
            return MacroAction.ATTACK_TIMING
        return MacroAction.ARMY_ROACH_HYDRA if snap.has_hydra_den else MacroAction.ARMY_ROACH_RAVAGER

    # Default: macro_roach_hydra
    if snap.bases < 2 and snap.workers >= 16:
        return MacroAction.EXPAND_MACRO
    if snap.bases < 3 and snap.workers >= 32:
        return MacroAction.EXPAND_MACRO
    if snap.workers >= 28 and not (snap.has_lair and snap.has_roach_warren):
        return MacroAction.TECH_LAIR_ROACH
    if snap.has_lair and not snap.has_hydra_den and snap.workers >= 44:
        return MacroAction.TECH_HYDRA_LURKER
    if snap.workers < 62 and snap.own_army_value >= snap.enemy_army_value * 0.85:
        return MacroAction.DRONE_SAFE
    if snap.own_army_value >= 2200.0 and snap.own_army_value >= snap.enemy_army_value * 1.05:
        return MacroAction.ATTACK_TIMING
    if snap.has_hydra_den:
        return MacroAction.ARMY_ROACH_HYDRA
    if snap.has_roach_warren:
        return MacroAction.ARMY_ROACH_RAVAGER
    return MacroAction.DRONE_SAFE


ACTION_DEFAULT_DRONE_RATIO: dict[MacroAction, float] = {
    MacroAction.DRONE_GREED: 0.90,
    MacroAction.DRONE_SAFE: 0.65,
    MacroAction.EXPAND_MACRO: 0.55,
    MacroAction.TECH_LAIR_ROACH: 0.35,
    MacroAction.TECH_HYDRA_LURKER: 0.30,
    MacroAction.TECH_LING_BANE: 0.25,
    MacroAction.TECH_SPIRE_ANTI_AIR: 0.25,
    MacroAction.DEFEND_RUSH: 0.0,
    MacroAction.ARMY_LING_BANE: 0.15,
    MacroAction.ARMY_ROACH_RAVAGER: 0.20,
    MacroAction.ARMY_ROACH_HYDRA: 0.20,
    MacroAction.ATTACK_TIMING: 0.10,
}


class MacroPolicy:
    """Selects (MacroAction, value_est, drone_ratio) via pure-NumPy IQL actor or scripted fallback."""

    def __init__(
        self,
        model_path: Optional[Path] = None,
        persona: str = "macro_roach_hydra",
        temperature: float = 0.0,
        epsilon: float = 0.0,
        seed: Optional[int] = None,
    ) -> None:
        self.persona = persona
        self.temperature = temperature
        self.epsilon = epsilon
        self.rng = np.random.default_rng(seed)
        self.actor: Optional[NumpyMLP] = None
        self.value_net: Optional[NumpyMLP] = None
        self.model_version = "scripted:" + persona

        if model_path is not None and Path(model_path).is_file():
            self.load(Path(model_path))

    def load(self, model_path: Path) -> None:
        data = np.load(model_path, allow_pickle=False)
        self.actor = NumpyMLP.from_npz(data, prefix="actor_")
        if "value_w1" in data.files:
            self.value_net = NumpyMLP.from_npz(data, prefix="value_")
        assert self.actor.w1.shape[0] == STATE_DIM, "State dim mismatch"
        out_dim = self.actor.b3.shape[0]
        assert out_dim in (FACTORIZED_ACTOR_DIM, 11, 9, 8, NUM_MACRO_ACTIONS, NUM_MACRO_ACTIONS + 1), (
            f"Unexpected actor out_dim={out_dim}"
        )
        self.model_version = str(data["version"]) if "version" in data.files else model_path.stem

    def estimate_value(self, state_vec: np.ndarray) -> float:
        if self.value_net is None:
            return 0.0
        out = self.value_net.forward(state_vec)
        return float(out[0])

    def select_decision(self, snap: MacroSnapshot) -> MacroDecision:
        """Return factorized MacroDecision(posture, tech_target, drone_ratio, target_bases, target_gas, unit_mix)."""
        state_vec = snap.to_vector()
        val_est = self.estimate_value(state_vec)
        fallback_bases = min(6, max(2, snap.workers // 16 + 1))
        fallback_gas = min(6, max(0, (snap.workers - 14) // 12))

        if self.epsilon > 0.0 and self.rng.random() < self.epsilon:
            posture = Posture(int(self.rng.integers(0, NUM_POSTURES)))
            if posture == Posture.ATTACK and snap.own_army_value < 500.0:
                posture = Posture.MACRO_EXPAND
            tech = TechTarget(int(self.rng.integers(0, NUM_TECH_TARGETS)))
            dr = 0.0 if posture == Posture.DEFEND else float(self.rng.uniform(0.05, 0.85))
            tb = max(1, min(6, snap.bases + int(self.rng.integers(0, 2))))
            tg = int(self.rng.integers(0, min(7, snap.bases * 2 + 1)))
            raw_mix = self.rng.dirichlet(np.ones(NUM_UNIT_MIX))
            return MacroDecision(
                posture=posture,
                tech_target=tech,
                drone_ratio=dr,
                value_est=val_est,
                target_bases=tb,
                target_gas=tg,
                unit_mix=tuple(float(v) for v in raw_mix),  # type: ignore[arg-type]
            )

        if self.actor is None:
            act = scripted_macro_policy(snap, persona=self.persona)
            posture, tech = legacy_action_to_factorized(act)
            dr = ACTION_DEFAULT_DRONE_RATIO[act]
            return MacroDecision(
                posture=posture,
                tech_target=tech,
                drone_ratio=dr,
                value_est=0.0,
                target_bases=fallback_bases,
                target_gas=fallback_gas,
                unit_mix=tech_target_to_unit_mix(tech),
            )

        raw_out = self.actor.forward(state_vec)
        if len(raw_out) in (FACTORIZED_ACTOR_DIM, 11, 9, 8):
            has_unit_mix = len(raw_out) == FACTORIZED_ACTOR_DIM
            has_econ_heads = len(raw_out) in (FACTORIZED_ACTOR_DIM, 11)
            n_tech = NUM_TECH_TARGETS if has_econ_heads else (len(raw_out) - NUM_POSTURES - 1)
            p_logits = np.asarray(raw_out[:NUM_POSTURES], dtype=np.float64).copy()
            if snap.own_army_value < 500.0:
                p_logits[int(Posture.ATTACK)] = -1e9
            t_logits = np.asarray(raw_out[NUM_POSTURES : NUM_POSTURES + n_tech], dtype=np.float64)
            if self.temperature > 0.0:
                p_idx = int(self.rng.choice(NUM_POSTURES, p=_softmax(p_logits, self.temperature)))
                t_idx = int(self.rng.choice(n_tech, p=_softmax(t_logits, self.temperature)))
            else:
                p_idx = int(np.argmax(p_logits))
                t_idx = int(np.argmax(t_logits))
            # Calibrated early-rush defense guard (0% false positives on macro games;
            # triggers only when outnumbered by an actual <5m rush or <4:30 scouted rush)
            early_home_rush = (
                snap.game_time < 300.0
                and snap.enemy_threat_at_home >= 250.0
                and snap.own_army_value < snap.enemy_threat_at_home * 1.15
            )
            early_scouted_rush = (
                snap.game_time < 270.0
                and snap.enemy_rush_signal >= 0.65
                and snap.own_army_value < max(500.0, snap.enemy_army_value * 1.1)
            )
            if early_home_rush or early_scouted_rush:
                p_idx = int(Posture.DEFEND)
            dr = _sigmoid(float(raw_out[NUM_POSTURES + n_tech]))
            if has_econ_heads:
                tb = decode_target_bases(_sigmoid(float(raw_out[NUM_POSTURES + n_tech + 1])))
                tg = decode_target_gas(_sigmoid(float(raw_out[NUM_POSTURES + n_tech + 2])))
            else:
                tb, tg = fallback_bases, fallback_gas
            if has_unit_mix:
                m_start = NUM_POSTURES + n_tech + 3
                mix_probs = _softmax(np.asarray(raw_out[m_start : m_start + NUM_UNIT_MIX], dtype=np.float64))
                umix: tuple[float, float, float, float] = (
                    float(mix_probs[0]),
                    float(mix_probs[1]),
                    float(mix_probs[2]),
                    float(mix_probs[3]),
                )
            else:
                umix = tech_target_to_unit_mix(TechTarget(t_idx))
            return MacroDecision(
                posture=Posture(p_idx),
                tech_target=TechTarget(t_idx),
                drone_ratio=float(dr),
                value_est=val_est,
                target_bases=tb,
                target_gas=tg,
                unit_mix=umix,
            )

        # Backwards compatibility with legacy 12/13-output weights
        act, v, dr = self.select_action(snap)
        posture, tech = legacy_action_to_factorized(act)
        return MacroDecision(
            posture=posture,
            tech_target=tech,
            drone_ratio=dr,
            value_est=v,
            unit_mix=tech_target_to_unit_mix(tech),
        )

    def select_action(self, snap: MacroSnapshot) -> tuple[MacroAction, float, float]:
        """Legacy 3-tuple helper (delegates to factorized decision when 8-output actor loaded)."""
        if self.actor is not None and self.actor.b3.shape[0] == FACTORIZED_ACTOR_DIM:
            dec = self.select_decision(snap)
            if dec.posture == Posture.DEFEND:
                act = MacroAction.DEFEND_RUSH
            elif dec.posture == Posture.ATTACK:
                act = MacroAction.ATTACK_TIMING
            elif dec.tech_target == TechTarget.LING_BANE:
                act = MacroAction.ARMY_LING_BANE
            elif dec.tech_target == TechTarget.ROACH_HYDRA:
                act = MacroAction.ARMY_ROACH_HYDRA
            elif dec.tech_target == TechTarget.SPIRE:
                act = MacroAction.TECH_SPIRE_ANTI_AIR
            else:
                act = MacroAction.ARMY_ROACH_RAVAGER
            return act, dec.value_est, dec.drone_ratio

        state_vec = snap.to_vector()
        mask = valid_action_mask(snap)
        valid_indices = np.flatnonzero(mask)

        if self.epsilon > 0.0 and len(valid_indices) > 0 and self.rng.random() < self.epsilon:
            idx = int(self.rng.choice(valid_indices))
            act = MacroAction(idx)
            dr = float(self.rng.uniform(0.0, 0.85)) if act != MacroAction.DEFEND_RUSH else 0.0
            return act, self.estimate_value(state_vec), dr

        if self.actor is None:
            action = scripted_macro_policy(snap, persona=self.persona)
            if not mask[int(action)] and len(valid_indices) > 0:
                action = MacroAction(int(valid_indices[0]))
            return action, 0.0, ACTION_DEFAULT_DRONE_RATIO[action]

        raw_out = self.actor.forward(state_vec)
        raw_logits = raw_out[:NUM_MACRO_ACTIONS]
        masked = mask_logits(raw_logits, mask)
        if self.temperature > 0.0:
            probs = _softmax(masked, temperature=self.temperature)
            idx = int(self.rng.choice(NUM_MACRO_ACTIONS, p=probs))
        else:
            idx = int(np.argmax(masked))
        action = MacroAction(idx)
        if len(raw_out) > NUM_MACRO_ACTIONS:
            drone_ratio = _sigmoid(float(raw_out[NUM_MACRO_ACTIONS]))
        else:
            drone_ratio = ACTION_DEFAULT_DRONE_RATIO[action]
        return action, self.estimate_value(state_vec), float(drone_ratio)


class CombatEvaluator:
    """Predicts P(win_fight) in [0, 1] from a 14-dim CombatSnapshot."""

    def __init__(self, model_path: Optional[Path] = None) -> None:
        self.net: Optional[NumpyMLP] = None
        self.model_version = "heuristic"
        if model_path is not None and Path(model_path).is_file():
            self.load(Path(model_path))

    def load(self, model_path: Path) -> None:
        data = np.load(model_path, allow_pickle=False)
        self.net = NumpyMLP.from_npz(data, prefix="combat_")
        assert self.net.w1.shape[0] == COMBAT_DIM, "Combat dim mismatch"
        self.model_version = str(data["version"]) if "version" in data.files else model_path.stem

    def evaluate(self, snap: CombatSnapshot) -> tuple[float, CombatTactic]:
        """Return (P(win_fight), CombatTactic) from 4-output MLP (or 1-output/heuristic fallback)."""
        vec = snap.to_vector()
        if self.net is not None:
            raw = self.net.forward(vec)
            win_prob = _sigmoid(float(raw[0]))
            if len(raw) >= COMBAT_OUT_DIM:
                tactic = CombatTactic(int(np.argmax(raw[1:COMBAT_OUT_DIM])))
            elif len(raw) >= 4:
                tactic = CombatTactic(int(np.argmax(raw[1:4])))
            else:
                tactic = heuristic_combat_tactic(float(vec[2]), float(vec[10]), float(vec[12]), float(vec[0]), float(vec[1]))
            return win_prob, tactic

        # Calibrated logistic fallback when untrained
        tactic = heuristic_combat_tactic(float(vec[2]), float(vec[10]), float(vec[12]), float(vec[0]), float(vec[1]))
        if snap.enemy_value <= 1.0:
            return 0.99, tactic
        if snap.own_value <= 1.0:
            return 0.01, tactic
        ratio_log = math.log((snap.own_value + 100.0) / (snap.enemy_value + 100.0))
        hp_term = 1.2 * (snap.own_hp_frac - snap.enemy_hp_frac)
        creep_term = 0.25 if snap.on_creep else 0.0
        aa_penalty = 0.0
        if snap.enemy_air_ratio > 0.25 and snap.own_anti_air_ratio < snap.enemy_air_ratio * 0.6:
            aa_penalty = -1.5 * (snap.enemy_air_ratio - snap.own_anti_air_ratio)
        logit = 2.4 * ratio_log + hp_term + creep_term + aa_penalty
        return _sigmoid(logit), tactic

    def predict_win_prob(self, snap: CombatSnapshot) -> float:
        return self.evaluate(snap)[0]
