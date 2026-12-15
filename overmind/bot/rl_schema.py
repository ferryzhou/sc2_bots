"""Single source of truth for OvermindBot's Offline-RL state, action, and reward schema.

Shared across:
  - runtime feature extraction (bot/intel.py)
  - runtime pure-NumPy inference (bot/policy.py)
  - trajectory recording (bot/trajectory.py)
  - offline IQL & combat-eval training (train/train_iql.py, train/train_combat.py)
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import IntEnum
from typing import Sequence

import numpy as np


class MacroAction(IntEnum):
    """High-level Zerg macro & posture decisions (sampled every ~10s game time)."""

    DRONE_GREED = 0          # Heavy drone focus + fast expand
    DRONE_SAFE = 1           # Balanced drones + defensive Queens/Lings
    EXPAND_MACRO = 2         # Prioritize next Hatchery + gas/mineral saturation
    TECH_LAIR_ROACH = 3      # Lair + Roach Warren + Roach Speed / +1 Missile
    TECH_HYDRA_LURKER = 4    # Hydra Den + upgrades + Lurker transition
    TECH_LING_BANE = 5       # Baneling Nest + Ling Speed + Melee upgrades
    TECH_SPIRE_ANTI_AIR = 6  # Spire / Corruptor-Muta air response
    DEFEND_RUSH = 7          # Halt drones, pump Lings/Queens/Spines at natural
    ARMY_LING_BANE = 8       # Spend larva on Zergling / Baneling
    ARMY_ROACH_RAVAGER = 9   # Spend larva on Roach / Ravager
    ARMY_ROACH_HYDRA = 10    # Spend larva on Roach / Hydra mix
    ATTACK_TIMING = 11       # Commit army to attack + rally reinforcements


NUM_MACRO_ACTIONS = len(MacroAction)


class Posture(IntEnum):
    """High-level strategic posture (3 balanced classes)."""

    DEFEND = 0        # Hold home, no expand/tech, drone_ratio=0, pump defense
    MACRO_EXPAND = 1  # Grow economy, expand, build tech, defend favorably
    ATTACK = 2        # Commit army to attack and rally reinforcements


class TechTarget(IntEnum):
    """Active Zerg tech & army composition track (5 balanced classes)."""

    LING_BANE = 0      # Spawning Pool -> Baneling Nest -> Lair -> Ling/Bane
    ROACH_RAVAGER = 1  # Roach Warren -> Lair -> Roach/Ravager
    ROACH_HYDRA = 2    # Roach Warren -> Lair -> Hydra Den -> Roach/Hydra
    SPIRE = 3          # Lair -> Spire -> Corruptor/Muta anti-air
    ECONOMY_QUEEN = 4  # Pure Hatch/Pool/Queen/Overlord/Larva macro (no tech buildings yet)


NUM_POSTURES = len(Posture)
NUM_TECH_TARGETS = len(TechTarget)
NUM_JOINT_ACTIONS = NUM_POSTURES * NUM_TECH_TARGETS
NUM_UNIT_MIX = 4  # [ling_frac, roach_frac, hydra_frac, air_frac]
DEFAULT_UNIT_MIX: tuple[float, float, float, float] = (0.35, 0.45, 0.15, 0.05)
# Actor outputs: 3 posture + 5 tech_target + 3 econ (dr, tb, tg) + 4 unit_mix = 15
FACTORIZED_ACTOR_DIM = NUM_POSTURES + NUM_TECH_TARGETS + 3 + NUM_UNIT_MIX
MAX_TARGET_BASES = 6
MAX_TARGET_GAS = 6


def tech_target_to_unit_mix(tech: TechTarget) -> tuple[float, float, float, float]:
    """Fallback unit-mix mapping for legacy 8/9/11-output weights."""
    if tech == TechTarget.LING_BANE:
        return (0.75, 0.15, 0.05, 0.05)
    if tech == TechTarget.ROACH_HYDRA:
        return (0.10, 0.45, 0.40, 0.05)
    if tech == TechTarget.SPIRE:
        return (0.20, 0.25, 0.15, 0.40)
    if tech == TechTarget.ECONOMY_QUEEN:
        return (0.60, 0.30, 0.05, 0.05)
    return (0.20, 0.60, 0.15, 0.05)


def encode_target_bases(bases: int) -> float:
    return max(0.0, min(1.0, (float(bases) - 1.0) / float(MAX_TARGET_BASES - 1)))


def decode_target_bases(norm_val: float) -> int:
    return max(1, min(MAX_TARGET_BASES, int(round(1.0 + float(norm_val) * (MAX_TARGET_BASES - 1)))))


def encode_target_gas(extractors: int) -> float:
    return max(0.0, min(1.0, float(extractors) / float(MAX_TARGET_GAS)))


def decode_target_gas(norm_val: float) -> int:
    return max(0, min(MAX_TARGET_GAS, int(round(float(norm_val) * MAX_TARGET_GAS))))


def factorized_to_joint(posture: int, tech_target: int) -> int:
    """Map (Posture[3], TechTarget[5]) -> joint Q-table index in [0, 14]."""
    return int(posture) * NUM_TECH_TARGETS + int(tech_target)


def joint_to_factorized(joint_idx: int) -> tuple[Posture, TechTarget]:
    """Invert joint Q-table index in [0, 14] -> (Posture, TechTarget)."""
    p = max(0, min(NUM_POSTURES - 1, int(joint_idx) // NUM_TECH_TARGETS))
    t = max(0, min(NUM_TECH_TARGETS - 1, int(joint_idx) % NUM_TECH_TARGETS))
    return Posture(p), TechTarget(t)


def legacy_action_to_factorized(action: MacroAction | int) -> tuple[Posture, TechTarget]:
    """Map legacy flat 12-action MacroAction into (Posture, TechTarget)."""
    act = MacroAction(int(action))
    if act == MacroAction.DEFEND_RUSH:
        return Posture.DEFEND, TechTarget.ECONOMY_QUEEN
    if act == MacroAction.ATTACK_TIMING:
        return Posture.ATTACK, TechTarget.ROACH_HYDRA
    if act in (MacroAction.DRONE_GREED, MacroAction.DRONE_SAFE, MacroAction.EXPAND_MACRO):
        return Posture.MACRO_EXPAND, TechTarget.ECONOMY_QUEEN
    if act in (MacroAction.TECH_LING_BANE, MacroAction.ARMY_LING_BANE):
        return Posture.MACRO_EXPAND, TechTarget.LING_BANE
    if act in (MacroAction.TECH_HYDRA_LURKER, MacroAction.ARMY_ROACH_HYDRA):
        return Posture.MACRO_EXPAND, TechTarget.ROACH_HYDRA
    if act == MacroAction.TECH_SPIRE_ANTI_AIR:
        return Posture.MACRO_EXPAND, TechTarget.SPIRE
    return Posture.MACRO_EXPAND, TechTarget.ROACH_RAVAGER

STATE_FEATURES: tuple[str, ...] = (
    # Clock & matchup (4)
    "game_time_norm",
    "vs_terran",
    "vs_protoss",
    "vs_zerg",
    # Own economy (9)
    "workers_norm",
    "bases_norm",
    "minerals_norm",
    "vespene_norm",
    "supply_used_norm",
    "supply_free_norm",
    "larva_norm",
    "queens_norm",
    "saturation_ratio",
    # Own tech & static defense (9)
    "has_pool",
    "has_lair",
    "has_hive",
    "has_roach_warren",
    "has_bane_nest",
    "has_hydra_den",
    "has_spire",
    "has_lurker_den",
    "static_defense_norm",
    # Own army (6)
    "own_army_value_norm",
    "own_ling_ratio",
    "own_roach_ravager_ratio",
    "own_hydra_ratio",
    "own_air_ratio",
    "own_upgrade_score",
    # Enemy intel with fog-of-war memory (8)
    "enemy_bases_est",
    "enemy_army_value_norm",
    "enemy_air_ratio",
    "enemy_light_ratio",
    "enemy_armored_ratio",
    "enemy_threat_at_home",
    "enemy_rush_signal",
    "army_ratio_log",
)

STATE_DIM = len(STATE_FEATURES)

COMBAT_FEATURES: tuple[str, ...] = (
    "own_value_norm",
    "enemy_value_norm",
    "value_ratio_log",
    "own_hp_frac",
    "enemy_hp_frac",
    "own_dps_norm",
    "enemy_dps_norm",
    "own_range_norm",
    "enemy_range_norm",
    "own_anti_air_ratio",
    "enemy_air_ratio",
    "own_splash_norm",
    "enemy_splash_norm",
    "on_creep",
)

COMBAT_DIM = len(COMBAT_FEATURES)


class CombatTactic(IntEnum):
    """Learned army micro & target-priority tactic predicted alongside P(win_fight)."""

    KITE_SKIRMISH = 0     # Focus closest, kite on cooldown, pull low-HP ranged units
    FOCUS_HIGH_VALUE = 1  # Prioritize high-value siege/splash/air threats (Tanks, Banshees, Colossi, etc.)
    SURROUND_ALLIN = 2    # Aggressive surround commit without kiting back
    PULL_WORKERS = 3      # Pull healthy workers to defend home against worker/early rushes


NUM_COMBAT_TACTICS = len(CombatTactic)
# CombatEvaluator outputs: 1 win_prob logit + 4 CombatTactic logits
COMBAT_OUT_DIM = 1 + NUM_COMBAT_TACTICS


def heuristic_combat_tactic(
    value_ratio_log: float,
    enemy_air_ratio: float,
    enemy_splash_norm: float,
    own_value_norm: float = 1.0,
    enemy_value_norm: float = 0.0,
) -> CombatTactic:
    """Fallback & historical skirmish tactic labeler from combat snapshot features."""
    if own_value_norm < 0.08 and enemy_value_norm >= 0.04:
        return CombatTactic.PULL_WORKERS
    if enemy_splash_norm >= 0.12 or enemy_air_ratio >= 0.25:
        return CombatTactic.FOCUS_HIGH_VALUE
    if value_ratio_log >= 0.25:
        return CombatTactic.SURROUND_ALLIN
    return CombatTactic.KITE_SKIRMISH


def _clip01(val: float) -> float:
    if val < 0.0:
        return 0.0
    if val > 1.0:
        return 1.0
    return float(val)


def _clip11(val: float) -> float:
    if val < -1.0:
        return -1.0
    if val > 1.0:
        return 1.0
    return float(val)


@dataclass
class MacroSnapshot:
    """Raw structured snapshot of game state before normalization."""

    game_time: float = 0.0
    enemy_race: str = "random"  # "terran", "protoss", "zerg", "random"
    workers: int = 12
    bases: int = 1
    minerals: int = 50
    vespene: int = 0
    supply_used: int = 12
    supply_cap: int = 14
    larva: int = 3
    queens: int = 0
    ideal_workers: int = 16
    has_pool: bool = False
    has_lair: bool = False
    has_hive: bool = False
    has_roach_warren: bool = False
    has_bane_nest: bool = False
    has_hydra_den: bool = False
    has_spire: bool = False
    has_lurker_den: bool = False
    static_defense: int = 0
    own_army_value: float = 0.0
    own_ling_ratio: float = 0.0
    own_roach_ravager_ratio: float = 0.0
    own_hydra_ratio: float = 0.0
    own_air_ratio: float = 0.0
    own_upgrade_count: int = 0
    enemy_bases_est: int = 1
    enemy_army_value: float = 0.0
    enemy_air_ratio: float = 0.0
    enemy_light_ratio: float = 0.0
    enemy_armored_ratio: float = 0.0
    enemy_threat_at_home: float = 0.0  # enemy army value within home radius
    enemy_rush_signal: float = 0.0     # [0, 1] heuristic rush probability
    supply_blocked_sec: float = 0.0    # cumulative supply-blocked seconds

    def to_vector(self) -> np.ndarray:
        """Encode snapshot as a float32 array of shape (STATE_DIM,)."""
        race = self.enemy_race.lower()
        sat = self.workers / max(1, self.ideal_workers)
        army_log = math.log((self.own_army_value + 200.0) / (self.enemy_army_value + 200.0))
        vec = np.array(
            [
                _clip01(self.game_time / 900.0),
                1.0 if race == "terran" else 0.0,
                1.0 if race == "protoss" else 0.0,
                1.0 if race == "zerg" else 0.0,
                _clip01(self.workers / 85.0),
                _clip01(self.bases / 6.0),
                _clip01(self.minerals / 2000.0),
                _clip01(self.vespene / 1500.0),
                _clip01(self.supply_used / 200.0),
                _clip01(max(0, self.supply_cap - self.supply_used) / 24.0),
                _clip01(self.larva / 20.0),
                _clip01(self.queens / 8.0),
                _clip01(sat),
                1.0 if self.has_pool else 0.0,
                1.0 if self.has_lair else 0.0,
                1.0 if self.has_hive else 0.0,
                1.0 if self.has_roach_warren else 0.0,
                1.0 if self.has_bane_nest else 0.0,
                1.0 if self.has_hydra_den else 0.0,
                1.0 if self.has_spire else 0.0,
                1.0 if self.has_lurker_den else 0.0,
                _clip01(self.static_defense / 6.0),
                _clip01(self.own_army_value / 8000.0),
                _clip01(self.own_ling_ratio),
                _clip01(self.own_roach_ravager_ratio),
                _clip01(self.own_hydra_ratio),
                _clip01(self.own_air_ratio),
                _clip01(self.own_upgrade_count / 6.0),
                _clip01(self.enemy_bases_est / 6.0),
                _clip01(self.enemy_army_value / 8000.0),
                _clip01(self.enemy_air_ratio),
                _clip01(self.enemy_light_ratio),
                _clip01(self.enemy_armored_ratio),
                _clip01(self.enemy_threat_at_home / 3000.0),
                _clip01(self.enemy_rush_signal),
                _clip11(army_log / 2.5),
            ],
            dtype=np.float32,
        )
        assert vec.shape == (STATE_DIM,)
        return vec


@dataclass
class CombatSnapshot:
    """Features describing a local engagement for the learned CombatEvaluator."""

    own_value: float = 0.0
    enemy_value: float = 0.0
    own_hp_frac: float = 1.0
    enemy_hp_frac: float = 1.0
    own_dps: float = 0.0
    enemy_dps: float = 0.0
    own_range_avg: float = 1.0
    enemy_range_avg: float = 1.0
    own_anti_air_ratio: float = 0.0
    enemy_air_ratio: float = 0.0
    own_splash_count: int = 0
    enemy_splash_count: int = 0
    on_creep: bool = False

    def to_vector(self) -> np.ndarray:
        ratio_log = math.log((self.own_value + 150.0) / (self.enemy_value + 150.0))
        vec = np.array(
            [
                _clip01(self.own_value / 6000.0),
                _clip01(self.enemy_value / 6000.0),
                _clip11(ratio_log / 2.5),
                _clip01(self.own_hp_frac),
                _clip01(self.enemy_hp_frac),
                _clip01(self.own_dps / 400.0),
                _clip01(self.enemy_dps / 400.0),
                _clip01(self.own_range_avg / 9.0),
                _clip01(self.enemy_range_avg / 9.0),
                _clip01(self.own_anti_air_ratio),
                _clip01(self.enemy_air_ratio),
                _clip01(self.own_splash_count / 8.0),
                _clip01(self.enemy_splash_count / 8.0),
                1.0 if self.on_creep else 0.0,
            ],
            dtype=np.float32,
        )
        assert vec.shape == (COMBAT_DIM,)
        return vec


def compute_step_reward(prev: MacroSnapshot, curr: MacroSnapshot) -> float:
    """Potential-based dense shaping reward between consecutive macro ticks.

    Kept small relative to terminal (+1 / -1) so offline RL still optimizes
    winning the game while getting clean credit assignment for macro & trades.
    """
    d_workers = (curr.workers - prev.workers) / 40.0
    d_bases = (curr.bases - prev.bases) * 0.03
    d_army_diff = (
        (curr.own_army_value - curr.enemy_army_value)
        - (prev.own_army_value - prev.enemy_army_value)
    ) / 6000.0
    d_supply_block = max(0.0, curr.supply_blocked_sec - prev.supply_blocked_sec)
    block_penalty = 0.004 * d_supply_block

    reward = 0.05 * d_workers + d_bases + 0.08 * d_army_diff - block_penalty
    return float(max(-0.25, min(0.25, reward)))


def valid_action_mask(snap: MacroSnapshot) -> np.ndarray:
    """Return boolean mask of shape (NUM_MACRO_ACTIONS,) for legal/sensible actions."""
    mask = np.ones(NUM_MACRO_ACTIONS, dtype=bool)
    if not snap.has_pool:
        mask[MacroAction.ARMY_LING_BANE] = False
        mask[MacroAction.TECH_LING_BANE] = False
    if not snap.has_roach_warren:
        mask[MacroAction.ARMY_ROACH_RAVAGER] = False
    if not (snap.has_roach_warren or snap.has_hydra_den):
        mask[MacroAction.ARMY_ROACH_HYDRA] = False
    if not snap.has_lair:
        mask[MacroAction.TECH_HYDRA_LURKER] = False
        mask[MacroAction.TECH_SPIRE_ANTI_AIR] = False
    if snap.own_army_value < 400.0:
        mask[MacroAction.ATTACK_TIMING] = False
    return mask


def mask_logits(logits: Sequence[float], mask: np.ndarray) -> np.ndarray:
    """Set invalid action logits to -1e9 so softmax/argmax never selects them."""
    arr = np.asarray(logits, dtype=np.float64).copy()
    arr[~mask] = -1e9
    return arr
