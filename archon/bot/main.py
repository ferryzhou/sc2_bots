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
from bot.combat import CombatCoordinator
from bot.intel import NON_COMBAT, IntelTracker, unit_value
from bot.macro import MacroExecutor
from bot.strategy import compute_plan
from bot.types import MacroSnapshot, Posture


class ArchonBot(AresBot):
    def __init__(self, game_step_override: Optional[int] = None):
        super().__init__(game_step_override)
        self.intel = IntelTracker()
        self.macro = MacroExecutor()
        self.combat = CombatCoordinator()
        self._last_logged_posture: str = ""

    async def on_start(self) -> None:
        await super().on_start()

    async def on_step(self, iteration: int) -> None:
        await super().on_step(iteration)

        # 1. Read opponent intelligence
        enemy_read = self.intel.update(self)

        # 2. Build immutable snapshot of our own state
        snap = self._snapshot()

        # 3. Compute declarative strategic Plan (pure function)
        plan = compute_plan(snap, enemy_read)

        # L009 / L026: Abort the ares build runner if Strategy switches to HOLD/DEFEND, OR if
        # the opening stalls (natural blocked by cannon/pylon/hatchery -> banking >=500m or >=175s).
        opening_stalled = (self.time >= 175.0) or (self.time >= 110.0 and self.minerals >= 500)
        if not self.build_order_runner.build_completed and (
            plan.posture in (Posture.HOLD, Posture.DEFEND) or opening_stalled
        ):
            self.build_order_runner.set_build_completed()

        # 4. Execute macro strictly from Plan
        await self.macro.step(self, plan, opening_complete=snap.opening_complete or self.build_order_runner.build_completed)

        # 5. Execute combat by dispatching each unit type to its isolated UnitSkill
        self.combat.step(self, plan, enemy_read)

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
            has_robo_bay=bool(self.structures(UnitID.ROBOTICSBAY).ready),
            has_templar=bool(self.structures(UnitID.TEMPLARARCHIVE).ready),
            army_value=army_value,
            army_supply=army_supply,
            opening_complete=opening_complete,
            unit_counts=dict(counts),
            fleet_beacons=self.structures(UnitID.FLEETBEACON).ready.amount,
        )
