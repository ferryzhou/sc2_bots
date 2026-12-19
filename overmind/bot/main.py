"""OvermindBot: Hybrid Neuro-Symbolic Offline-RL Zerg bot on ares-sc2."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from ares import AresBot

from .combat import ZergCombatExecutor
from .intel import ZergIntel
from .macro import ZergMacroExecutor
from .policy import CombatEvaluator, MacroDecision, MacroPolicy
from .rl_schema import Posture, TechTarget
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

        self.current_decision = MacroDecision(
            posture=Posture.MACRO_EXPAND,
            tech_target=TechTarget.ROACH_RAVAGER,
            drone_ratio=0.65,
            value_est=0.0,
        )
        self._last_decision_time: float = -999.0
        self.recorder: Optional[TrajectoryRecorder] = None
        self._first_ov_tag: Optional[int] = None
        self._second_ov_sent: bool = False
        self._main_scout_ov_sent: bool = False
        self._ling_scout_tag: Optional[int] = None
        self._last_ling_scout_time: float = -999.0
        self._ling_scout_idx: int = 0
        self.scout_unit_tags: set[int] = set()

    def _get_own_natural(self):
        mediator = getattr(self, "mediator", None)
        if mediator is not None:
            nat = getattr(mediator, "get_own_nat", None)
            if nat is not None:
                return nat
        exps = getattr(self, "expansion_locations_list", None)
        if exps:
            candidates = [p for p in exps if p.distance_to(self.start_location) > 5.0]
            if candidates:
                return min(candidates, key=lambda p: p.distance_to(self.start_location))
        return self.start_location.towards(self.game_info.map_center, 22.0)

    def _get_enemy_natural(self):
        mediator = getattr(self, "mediator", None)
        if mediator is not None:
            nat = getattr(mediator, "get_enemy_nat", None)
            if nat is not None:
                return nat
        if not self.enemy_start_locations:
            return None
        e_start = self.enemy_start_locations[0]
        exps = getattr(self, "expansion_locations_list", None)
        if exps:
            candidates = [p for p in exps if p.distance_to(e_start) > 5.0]
            if candidates:
                return min(candidates, key=lambda p: p.distance_to(e_start))
        return e_start.towards(self.game_info.map_center, 22.0)

    def _get_enemy_scout_targets(self, enemy_start) -> list:
        exps = getattr(self, "expansion_locations_list", None)
        if exps:
            candidates = sorted(
                (p for p in exps if p.distance_to(enemy_start) > 5.0),
                key=lambda p: p.distance_to(enemy_start),
            )
            if candidates:
                return candidates[:2]
        enemy_nat = self._get_enemy_natural()
        if enemy_nat is not None:
            return [enemy_nat]
        return [enemy_start.towards(self.game_info.map_center, 22.0)]

    def _update_scouting(self) -> None:
        from sc2.ids.unit_typeid import UnitTypeId

        if not self.enemy_start_locations:
            return
        enemy_start = self.enemy_start_locations[0]
        overlords = self.units(UnitTypeId.OVERLORD)

        # (a) Send 2nd Overlord to watch our natural/front approach for early rushes
        if not self._second_ov_sent and overlords.amount >= 2:
            candidates = overlords.filter(lambda u: u.tag != self._first_ov_tag)
            if candidates.exists:
                own_nat = self._get_own_natural()
                if own_nat is not None:
                    candidates.first.move(own_nat.towards(self.game_info.map_center, 12.0))
                    self._second_ov_sent = True

        # (b) Periodically send 1 idle Zergling (>= 6 lings, t >= 180s) to scout enemy nat / 3rd
        #     Track tag in self.scout_unit_tags so combat.py never pulls it into army.center.
        lings = self.units(UnitTypeId.ZERGLING)
        active_scout = (
            next((u for u in lings if u.tag == self._ling_scout_tag), None)
            if self._ling_scout_tag is not None
            else None
        )
        if active_scout is None:
            self._ling_scout_tag = None
        if self.time >= 180.0 and lings.amount >= 6:
            if active_scout is None or active_scout.is_idle:
                if self.time - self._last_ling_scout_time >= 30.0:
                    idle_lings = lings.idle
                    if idle_lings.exists:
                        targets = self._get_enemy_scout_targets(enemy_start)
                        if targets:
                            target = targets[self._ling_scout_idx % len(targets)]
                            self._ling_scout_idx += 1
                            scout_ling = idle_lings.first
                            scout_ling.move(target)
                            self._ling_scout_tag = scout_ling.tag
                            self._last_ling_scout_time = float(self.time)

        self.scout_unit_tags = {self._ling_scout_tag} if self._ling_scout_tag is not None else set()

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
        # Send opening Overlord to safe standoff outside enemy natural (sight=11 sees nat without dying)
        from sc2.ids.unit_typeid import UnitTypeId
        if self.units(UnitTypeId.OVERLORD).exists and self.enemy_start_locations:
            ov = self.units(UnitTypeId.OVERLORD).first
            self._first_ov_tag = ov.tag
            enemy_nat = self._get_enemy_natural()
            if enemy_nat is not None:
                scout_pos = enemy_nat.towards(self.game_info.map_center, 8.0)
            else:
                scout_pos = self.enemy_start_locations[0].towards(self.game_info.map_center, 22.0)
            ov.move(scout_pos)

    async def on_step(self, iteration: int) -> None:
        await super().on_step(iteration)
        self.intel.update(self)
        if iteration % 22 == 0:
            self._update_scouting()

        # Sample factorized Offline-RL MacroDecision(posture, tech_target, drone_ratio) every 10s
        if self.time - self._last_decision_time >= self.DECISION_INTERVAL_SEC:
            snap = self.intel.build_macro_snapshot(self)
            dec = self.macro_policy.select_decision(snap)
            self.current_decision = dec
            self._last_decision_time = float(self.time)
            if self.recorder is not None:
                self.recorder.record_decision(
                    snap,
                    posture=dec.posture,
                    tech_target=dec.tech_target,
                    drone_ratio=dec.drone_ratio,
                    value_est=dec.value_est,
                    target_bases=dec.target_bases,
                    target_gas=dec.target_gas,
                    unit_mix=dec.unit_mix,
                )

        await self.macro.execute(
            self,
            self.current_decision,
            iteration=iteration,
        )
        combat_snap = self.combat.execute(self, self.current_decision.posture, self.intel, self.combat_eval)
        if self.recorder is not None:
            self.recorder.update_skirmish(float(self.time), combat_snap, tactic=int(self.combat.last_tactic))

    async def on_end(self, game_result) -> None:
        await super().on_end(game_result)
        if self.recorder is not None:
            self.recorder.finalize(str(game_result))
