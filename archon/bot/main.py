"""ArchonBot: thin orchestrator wiring Intel -> Strategy -> Macro -> Combat(Skills).

All strategic decisions live in bot/strategy.py (pure, unit-tested).
All economy/tech/production lives in bot/macro.py.
All per-unit micro lives in isolated modules under bot/skills/<unit>.py.
"""

from collections import Counter
from typing import Optional

from ares import AresBot
from sc2.ids.unit_typeid import UnitTypeId as UnitID

import bot.compat  # noqa: F401 - 4.10 linux client compatibility patches
from bot.assessment import assess_opponent
from bot.combat import CombatCoordinator
from bot.intel import NON_COMBAT, IntelTracker, unit_value
from bot.macro import MacroExecutor
from bot.scout import ScoutController
from bot.strategy import StrategyPlanner
from bot.telemetry import TelemetryLogger
from bot.types import MacroSnapshot, Posture


class ArchonBot(AresBot):
    def __init__(self, game_step_override: Optional[int] = None):
        super().__init__(game_step_override)
        self.intel = IntelTracker()
        self.scout = ScoutController()
        self.planner = StrategyPlanner()
        self.macro = MacroExecutor()
        self.combat = CombatCoordinator()
        self.telemetry = TelemetryLogger()
        self._last_logged_posture: str = ""

    async def on_start(self) -> None:
        await super().on_start()

    async def on_end(self, game_result) -> None:
        self.telemetry.close()
        await super().on_end(game_result)

    async def on_step(self, iteration: int) -> None:
        await super().on_step(iteration)

        # 1. Pillar 1: Read opponent intelligence
        enemy_read = self.intel.update(self)

        # 2. Pillar 2: Infer hidden opponent state, archetype, and weaknesses
        assessment = assess_opponent(enemy_read, self.time)

        # 3. Build immutable snapshot & compute Pillar 3 declarative strategic Plan (with v2 hysteresis)
        snap = self._snapshot()
        plan = self.planner.step(snap, enemy_read, assessment)

        # Opt-in structured telemetry (inactive on ladder unless ARCHON_TELEMETRY_DIR is set)
        self.telemetry.maybe_log(self, snap, enemy_read, assessment, plan)

        # L009 / L026 / L036: Abort the ares build runner if Strategy switches to HOLD/DEFEND, OR if
        # the opening stalls (natural blocked -> banking >=500m or >=175s). Also stop any Probe walking
        # to start a Natural Nexus and cancel an early (<75%) Natural Nexus against a 12-Pool ling flood.
        opening_stalled = (self.time >= 175.0) or (self.time >= 110.0 and self.minerals >= 500)
        if not self.build_order_runner.build_completed and (
            plan.posture in (Posture.HOLD, Posture.DEFEND) or opening_stalled
        ):
            self.build_order_runner.set_build_completed()

        if plan.posture in (Posture.HOLD, Posture.DEFEND) and not plan.allow_expand and self.time < 165.0:
            from sc2.ids.ability_id import AbilityId

            for probe in self.workers:
                if probe.orders and probe.orders[0].ability.id == AbilityId.PROTOSSBUILD_NEXUS:
                    probe.stop()
            if enemy_read.seen_ling_flood:
                for nexus in self.townhalls.not_ready:
                    if nexus.build_progress < 0.75:
                        nexus(AbilityId.CANCEL_BUILDINPROGRESS)

        # 4. Pillar 4: Execute macro strictly from Plan
        await self.macro.step(self, plan, opening_complete=snap.opening_complete or self.build_order_runner.build_completed)

        # 5. Pillar 5: Execute combat by dispatching each unit type to its isolated UnitSkill
        self.combat.step(self, plan, enemy_read)

        # Pillar 1 active scouting (spare Observer #2+ only, runs after combat so Observer #1 stays with army)
        self.scout.step(self, enemy_read, assessment)

    def _snapshot(self) -> MacroSnapshot:
        combat_units = [u for u in self.units if u.type_id not in NON_COMBAT]
        army_value = sum(unit_value(self, u) for u in combat_units)
        army_supply = sum(self.calculate_supply_cost(u.type_id) for u in combat_units)
        counts = Counter(u.type_id for u in combat_units)
        opening_complete = (
            bool(self.build_order_runner.build_completed)
            or self.time >= 175.0
            or (self.time >= 110.0 and self.minerals >= 500)
        )

        return MacroSnapshot(
            time=self.time,
            minerals=self.minerals,
            vespene=self.vespene,
            supply_used=self.supply_used,
            supply_cap=self.supply_cap,
            supply_left=self.supply_left,
            workers=self.workers.amount,
            bases=self.townhalls.amount,
            pending_bases=int(self.already_pending(UnitID.NEXUS)),
            gateways=self.structures({UnitID.GATEWAY, UnitID.WARPGATE}).amount,
            robos=self.structures(UnitID.ROBOTICSFACILITY).amount,
            stargates=self.structures(UnitID.STARGATE).amount,
            forges=self.structures(UnitID.FORGE).amount,
            has_cyber=bool(self.structures(UnitID.CYBERNETICSCORE).ready),
            has_twilight=bool(self.structures(UnitID.TWILIGHTCOUNCIL).ready),
            has_robo_bay=bool(self.structures(UnitID.ROBOTICSBAY) or self.already_pending(UnitID.ROBOTICSBAY)),
            has_templar=bool(self.structures(UnitID.TEMPLARARCHIVE) or self.already_pending(UnitID.TEMPLARARCHIVE)),
            army_value=army_value,
            army_supply=army_supply,
            opening_complete=opening_complete,
            unit_counts=dict(counts),
            fleet_beacons=self.structures(UnitID.FLEETBEACON).ready.amount,
        )
