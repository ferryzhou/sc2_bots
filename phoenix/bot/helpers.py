"""Shared query and unit-command helpers mixed into PhoenixBot."""

from typing import Iterable, Optional

from ares.behaviors.combat import CombatManeuver
from ares.behaviors.combat.individual import UseAbility
from ares.behaviors.macro import BuildStructure
from ares.behaviors.macro.macro_plan import MacroPlan
from ares.consts import WORKER_TYPES
from sc2.ids.ability_id import AbilityId
from sc2.ids.buff_id import BuffId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.ids.upgrade_id import UpgradeId
from sc2.position import Point2
from sc2.unit import Unit

from bot.consts import COMMON_UNIT_IGNORE_TYPES, WIDOW_MINE_TYPES


class BotHelpersMixin:
    """Concise, side-effect-free queries and shared macro/micro actions."""

    def _army_supply(self) -> float:
        return self.supply_used - self.supply_workers

    def _unit_total(self, unit_id: UnitID) -> int:
        return self.units(unit_id).amount + self.already_pending(unit_id)

    def _gate_counts(self) -> tuple[int, int, int]:
        """Return `(placed_gates_and_warpgates, pending_gates, total_gates)`."""
        placed = (
            self.structures(UnitID.GATEWAY).amount
            + self.structures(UnitID.WARPGATE).amount
        )
        pending = self.already_pending(UnitID.GATEWAY)
        return placed, pending, placed + pending

    def _gate_total(self) -> int:
        return self._gate_counts()[2]

    def _can_queue_unique(self, structure_id: UnitID) -> bool:
        return not self.structure_present_or_pending(
            structure_id
        ) and not self.not_started_but_in_building_tracker(structure_id)

    def _upgrade_needed(self, upgrade_id: UpgradeId) -> bool:
        return (
            upgrade_id not in self.state.upgrades
            and not self.already_pending_upgrade(upgrade_id)
        )

    def _has_psionic_3x3_slot(
        self, base_location: Point2, production: bool
    ) -> bool:
        stype = UnitID.GATEWAY if production else UnitID.ROBOTICSFACILITY
        return (
            self.mediator.request_building_placement(
                base_location=base_location,
                structure_type=stype,
                within_psionic_matrix=True,
                reserve_placement=False,
                production=production,
            )
            is not None
        )

    def _tech_slot_is_prod(
        self, base_location: Point2, has_prod_3x3: Optional[bool] = None
    ) -> bool:
        """Use non-production 3x3 slot when available; fall back to production slot."""
        if self._has_psionic_3x3_slot(base_location, False):
            return False
        if has_prod_3x3 is None:
            has_prod_3x3 = self._has_psionic_3x3_slot(base_location, True)
        return has_prod_3x3

    @staticmethod
    def _queue_structure(
        macro_plan: MacroPlan,
        base_location: Point2,
        structure_id: UnitID,
        *,
        to_count: int = 0,
        production: bool = True,
        closest_to: Optional[Point2] = None,
    ) -> None:
        macro_plan.add(
            BuildStructure(
                base_location=base_location,
                structure_id=structure_id,
                to_count=to_count,
                production=production,
                closest_to=closest_to,
            )
        )

    @staticmethod
    def _is_real_enemy_combat(u: Unit, allow_memory: bool = False) -> bool:
        return (
            (allow_memory or not u.is_memory)
            and not u.is_hallucination
            and u.type_id not in WORKER_TYPES
            and u.type_id not in COMMON_UNIT_IGNORE_TYPES
        )

    def _effective_threat_supply(self, units: Iterable[Unit]) -> float:
        """Combat supply of enemy units, counting 0-supply Locusts and Broodlings."""
        total = 0.0
        for u in units:
            if u.type_id in (UnitID.LOCUSTMP, UnitID.LOCUSTMPFLYING):
                total += 1.5
            elif u.type_id == UnitID.BROODLING:
                total += 0.5
            else:
                total += self.calculate_supply_cost(u.type_id)
        return total

    @staticmethod
    def _unrevealed_non_mine(units: Iterable[Unit]) -> list[Unit]:
        harmless = (
            WIDOW_MINE_TYPES
            | COMMON_UNIT_IGNORE_TYPES
            | {UnitID.OBSERVER, UnitID.OBSERVERSIEGEMODE}
        )
        return [
            u
            for u in units
            if (u.is_cloaked or u.is_burrowed)
            and not u.is_revealed
            and u.type_id not in harmless
        ]

    def _try_prismatic_alignment(
        self, unit: Unit, targets: Iterable[Unit]
    ) -> None:
        if (
            unit.type_id == UnitID.VOIDRAY
            and any(u.is_armored for u in targets)
            and not unit.has_buff(BuffId.VOIDRAYSWARMDAMAGEBOOST)
            and self.time - self._aligned_at.get(unit.tag, -100.0) > 43.0
        ):
            unit(AbilityId.EFFECT_VOIDRAYPRISMATICALIGNMENT)
            self._aligned_at[unit.tag] = self.time

    def _can_blink(self, unit: Unit) -> bool:
        return (
            unit.type_id == UnitID.STALKER
            and UpgradeId.BLINKTECH in self.state.upgrades
            and self.time - self._blinked_at.get(unit.tag, -100.0) > 11.0
        )

    def _queue_blink(
        self, unit: Unit, dest: Point2, maneuver: CombatManeuver
    ) -> None:
        maneuver.add(UseAbility(AbilityId.EFFECT_BLINK_STALKER, unit, dest))
        self._blinked_at[unit.tag] = self.time
