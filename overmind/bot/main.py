"""OvermindBot: Hybrid Neuro-Symbolic Offline-RL Zerg bot on ares-sc2."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from ares import AresBot

from .combat import ZergCombatExecutor
from .intel import ZergIntel
from .macro import ZergMacroExecutor
from .policy import CombatEvaluator, MacroPolicy
from .rl_schema import MacroAction
from .trajectory import TrajectoryRecorder

BOT_ROOT = Path(__file__).resolve().parent.parent


class OvermindBot(AresBot):
    """Zerg bot combining Offline-RL macro/combat policies with symbolic execution."""

    DECISION_INTERVAL_SEC = 10.0

    def __init__(self, game_step_override: Optional[int] = None) -> None:
        super().__init__(game_step_override)
        self.intel = ZergIntel()
        self.macro = ZergMacroExecutor()
        self.combat = ZergCombatExecutor()

        model_dir = BOT_ROOT / "models"

        def _resolve_model(env_val: str, default_path: Path) -> Optional[Path]:
            if env_val == "none":
                return None
            if not env_val:
                return default_path
            p = Path(env_val)
            if p.is_file():
                return p
            alt = BOT_ROOT.parent / env_val
            return alt if alt.is_file() else p

        macro_path = _resolve_model(os.environ.get("OVERMIND_MACRO_MODEL", ""), model_dir / "macro_policy.npz")
        combat_path = _resolve_model(os.environ.get("OVERMIND_COMBAT_MODEL", ""), model_dir / "combat_eval.npz")

        persona = os.environ.get("OVERMIND_PERSONA", "macro_roach_hydra")
        temperature = float(os.environ.get("OVERMIND_TEMPERATURE", "0.0"))
        epsilon = float(os.environ.get("OVERMIND_EPSILON", "0.0"))

        self.macro_policy = MacroPolicy(
            model_path=macro_path,
            persona=persona,
            temperature=temperature,
            epsilon=epsilon,
        )
        self.combat_eval = CombatEvaluator(model_path=combat_path)

        self.current_action: MacroAction = MacroAction.DRONE_SAFE
        self.current_drone_ratio: float = 0.65
        self._last_decision_time: float = -999.0
        self.recorder: Optional[TrajectoryRecorder] = None

    async def on_start(self) -> None:
        await super().on_start()
        log_enabled = os.environ.get("OVERMIND_LOG_TRAJECTORIES", "1") != "0"
        self.recorder = TrajectoryRecorder(
            output_dir=BOT_ROOT / "data" / "trajectories",
            policy_version=self.macro_policy.model_version,
            opponent_id=str(getattr(self, "opponent_id", "local")),
            enemy_race=getattr(self.enemy_race, "name", "Random").lower(),
            map_name=getattr(self.game_info, "map_name", "unknown"),
            enabled=log_enabled,
        )
        # Send opening Overlord toward enemy natural to spot early pressure/missing expand
        from sc2.ids.unit_typeid import UnitTypeId
        if self.units(UnitTypeId.OVERLORD).exists and self.enemy_start_locations:
            ov = self.units(UnitTypeId.OVERLORD).first
            scout_pos = self.enemy_start_locations[0].towards(self.game_info.map_center, 16.0)
            ov.move(scout_pos)

    async def on_step(self, iteration: int) -> None:
        await super().on_step(iteration)
        self.intel.update(self)

        # Sample high-level Offline-RL (MacroAction, value, drone_ratio) every DECISION_INTERVAL_SEC
        if self.time - self._last_decision_time >= self.DECISION_INTERVAL_SEC:
            snap = self.intel.build_macro_snapshot(self)
            action, value_est, drone_ratio = self.macro_policy.select_action(snap)
            self.current_action = action
            self.current_drone_ratio = drone_ratio
            self._last_decision_time = float(self.time)
            if self.recorder is not None:
                self.recorder.record_decision(snap, action, value_est=value_est, drone_ratio=drone_ratio)

        await self.macro.execute(
            self,
            self.current_action,
            iteration=iteration,
            drone_ratio=self.current_drone_ratio,
        )
        combat_snap = self.combat.execute(self, self.current_action, self.intel, self.combat_eval)
        if self.recorder is not None:
            self.recorder.update_skirmish(float(self.time), combat_snap)

    async def on_end(self, game_result) -> None:
        await super().on_end(game_result)
        if self.recorder is not None:
            self.recorder.finalize(str(game_result))
