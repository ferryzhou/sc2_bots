"""Structured offline-RL trajectory and combat-skirmish logger."""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .rl_schema import (
    CombatSnapshot,
    MacroAction,
    MacroSnapshot,
    Posture,
    TechTarget,
    compute_step_reward,
    encode_target_bases,
    encode_target_gas,
    factorized_to_joint,
    legacy_action_to_factorized,
    valid_action_mask,
)


@dataclass
class PendingSkirmish:
    """Tracks an ongoing local fight until resolution so we can label its outcome."""

    start_time: float
    combat_vec: list[float]
    own_value_start: float
    enemy_value_start: float
    tactic: int = 0


@dataclass
class TrajectoryRecorder:
    """Records (s, posture, tech, dr, tb, tg, a, mask, r, s', done) transitions + skirmishes."""

    output_dir: Path
    policy_version: str = "scripted"
    opponent_id: str = "unknown"
    enemy_race: str = "random"
    map_name: str = "unknown"
    enabled: bool = True

    game_id: str = field(default_factory=lambda: f"{int(time.time())}_{uuid.uuid4().hex[:8]}")
    steps: list[dict] = field(default_factory=list)
    skirmishes: list[dict] = field(default_factory=list)
    _prev_snap: Optional[MacroSnapshot] = None
    _prev_vec: Optional[list[float]] = None
    _prev_mask: Optional[list[int]] = None
    _prev_posture: Optional[int] = None
    _prev_tech: Optional[int] = None
    _prev_action: Optional[int] = None
    _prev_drone_ratio: float = 0.5
    _prev_tb: float = 0.2
    _prev_tg: float = 0.17
    _prev_umix: tuple[float, float, float, float] = (0.35, 0.45, 0.15, 0.05)
    _active_skirmish: Optional[PendingSkirmish] = None

    def record_decision(
        self,
        snap: MacroSnapshot,
        action: Optional[MacroAction] = None,
        value_est: float = 0.0,
        drone_ratio: float = 0.5,
        posture: Optional[Posture] = None,
        tech_target: Optional[TechTarget] = None,
        target_bases: Optional[int] = None,
        target_gas: Optional[int] = None,
        unit_mix: Optional[tuple[float, float, float, float]] = None,
    ) -> None:
        if not self.enabled:
            return
        if posture is None or tech_target is None:
            if action is not None:
                p, t = legacy_action_to_factorized(action)
            else:
                p, t = Posture.MACRO_EXPAND, TechTarget.ROACH_RAVAGER
        else:
            p, t = Posture(int(posture)), TechTarget(int(tech_target))
        joint_a = factorized_to_joint(int(p), int(t))
        tb_norm = encode_target_bases(snap.bases if target_bases is None else target_bases)
        tg_norm = encode_target_gas(1 if target_gas is None else target_gas)
        umix = (0.35, 0.45, 0.15, 0.05) if unit_mix is None else tuple(round(float(v), 4) for v in unit_mix)

        curr_vec = snap.to_vector().astype(float).tolist()
        curr_mask = valid_action_mask(snap).astype(int).tolist()
        if (
            self._prev_snap is not None
            and self._prev_vec is not None
            and self._prev_mask is not None
            and self._prev_action is not None
            and self._prev_posture is not None
            and self._prev_tech is not None
        ):
            reward = compute_step_reward(self._prev_snap, snap)
            self.steps.append(
                {
                    "t": round(self._prev_snap.game_time, 1),
                    "s": self._prev_vec,
                    "posture": int(self._prev_posture),
                    "tech": int(self._prev_tech),
                    "a": int(self._prev_action),
                    "dr": round(float(self._prev_drone_ratio), 4),
                    "tb": round(float(self._prev_tb), 4),
                    "tg": round(float(self._prev_tg), 4),
                    "umix": list(self._prev_umix),
                    "mask": self._prev_mask,
                    "r": round(reward, 5),
                    "s_next": curr_vec,
                    "done": False,
                    "v_est": round(float(value_est), 4),
                }
            )
        self._prev_snap = snap
        self._prev_vec = curr_vec
        self._prev_mask = curr_mask
        self._prev_posture = int(p)
        self._prev_tech = int(t)
        self._prev_action = int(joint_a)
        self._prev_drone_ratio = float(drone_ratio)
        self._prev_tb = float(tb_norm)
        self._prev_tg = float(tg_norm)
        self._prev_umix = umix  # type: ignore[assignment]

    def update_skirmish(self, game_time: float, snap: CombatSnapshot, tactic: int = 0) -> None:
        """Start or resolve a tracked fight with a calibrated trade-efficiency label + tactic."""
        if not self.enabled:
            return
        in_fight = snap.own_value >= 300.0 and snap.enemy_value >= 300.0
        if self._active_skirmish is None and in_fight:
            self._active_skirmish = PendingSkirmish(
                start_time=game_time,
                combat_vec=snap.to_vector().astype(float).tolist(),
                own_value_start=snap.own_value,
                enemy_value_start=snap.enemy_value,
                tactic=int(tactic),
            )
            return

        if self._active_skirmish is not None:
            elapsed = game_time - self._active_skirmish.start_time
            if elapsed >= 15.0 or not in_fight:
                own_lost = max(0.0, self._active_skirmish.own_value_start - snap.own_value)
                enemy_lost = max(0.0, self._active_skirmish.enemy_value_start - snap.enemy_value)
                total_lost = own_lost + enemy_lost
                if total_lost >= 250.0:
                    # Continuous trade efficiency in [0, 1] for calibrated BCE/Brier training
                    trade_eff = round(enemy_lost / total_lost, 4)
                    self.skirmishes.append(
                        {
                            "t": round(self._active_skirmish.start_time, 1),
                            "x": self._active_skirmish.combat_vec,
                            "y": trade_eff,
                            "tactic": int(self._active_skirmish.tactic),
                            "own_lost": round(own_lost, 1),
                            "enemy_lost": round(enemy_lost, 1),
                        }
                    )
                self._active_skirmish = None

    def finalize(self, result: str) -> Optional[Path]:
        """Attach terminal outcome (+1 / -1 / 0) and flush JSONL trajectory."""
        if not self.enabled:
            return None
        res_lower = str(result).lower()
        if "victory" in res_lower:
            terminal_r = 1.0
        elif "defeat" in res_lower:
            terminal_r = -1.0
        else:
            terminal_r = 0.0

        if (
            self._prev_snap is not None
            and self._prev_vec is not None
            and self._prev_mask is not None
            and self._prev_action is not None
            and self._prev_posture is not None
            and self._prev_tech is not None
        ):
            self.steps.append(
                {
                    "t": round(self._prev_snap.game_time, 1),
                    "s": self._prev_vec,
                    "posture": int(self._prev_posture),
                    "tech": int(self._prev_tech),
                    "a": int(self._prev_action),
                    "dr": round(float(self._prev_drone_ratio), 4),
                    "mask": self._prev_mask,
                    "r": terminal_r,
                    "s_next": self._prev_vec,
                    "done": True,
                    "v_est": 0.0,
                }
            )

        self.output_dir.mkdir(parents=True, exist_ok=True)
        out_path = self.output_dir / f"{self.game_id}.jsonl"
        payload = {
            "game_id": self.game_id,
            "policy_version": self.policy_version,
            "opponent_id": self.opponent_id,
            "enemy_race": self.enemy_race,
            "map_name": self.map_name,
            "result": str(result),
            "terminal_reward": terminal_r,
            "num_steps": len(self.steps),
            "num_skirmishes": len(self.skirmishes),
            "steps": self.steps,
            "skirmishes": self.skirmishes,
        }
        out_path.write_text(json.dumps(payload) + "\n")
        return out_path
