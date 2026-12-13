"""Combat executor for OvermindBot, gated by the learned CombatEvaluator."""

from __future__ import annotations

from typing import Any

from .intel import ZergIntel
from .policy import CombatEvaluator
from .rl_schema import CombatSnapshot, MacroAction


class ZergCombatExecutor:
    """Controls army posture and unit micro using P(win_fight) from CombatEvaluator."""

    ENGAGE_THRESHOLD = 0.52
    RETREAT_THRESHOLD = 0.36

    def execute(
        self,
        bot: Any,
        action: MacroAction,
        intel: ZergIntel,
        evaluator: CombatEvaluator,
    ) -> CombatSnapshot:
        from sc2.ids.ability_id import AbilityId
        from sc2.ids.unit_typeid import UnitTypeId

        army = bot.units.filter(
            lambda u: u.type_id not in {
                UnitTypeId.DRONE,
                UnitTypeId.OVERLORD,
                UnitTypeId.OVERSEER,
                UnitTypeId.LARVA,
                UnitTypeId.EGG,
                UnitTypeId.QUEEN,
            }
        )
        if not army:
            return CombatSnapshot()

        rally = bot.townhalls.closest_to(bot.game_info.map_center).position.towards(
            bot.game_info.map_center, 6.0
        ) if bot.townhalls else bot.start_location
        enemy_target = (
            bot.enemy_structures.closest_to(army.center).position
            if bot.enemy_structures
            else bot.enemy_start_locations[0]
        )

        # Check for immediate threats near our bases
        home_threats = bot.enemy_units.filter(
            lambda e: any(e.distance_to(th) < 26.0 for th in bot.townhalls)
        )
        if home_threats.exists:
            combat_snap = intel.build_combat_snapshot(bot, army, home_threats)
            focus = home_threats.closest_to(army.center)
            for u in army:
                self._micro_unit(u, focus, rally, engage=True, AbilityId=AbilityId, UnitTypeId=UnitTypeId)
            return combat_snap

        # Local skirmish evaluation
        nearby_enemies = bot.enemy_units.closer_than(18.0, army.center)
        combat_snap = intel.build_combat_snapshot(bot, army, nearby_enemies)
        win_prob = evaluator.predict_win_prob(combat_snap)

        attacking = action == MacroAction.ATTACK_TIMING or (
            action != MacroAction.DEFEND_RUSH and win_prob >= self.ENGAGE_THRESHOLD and army.amount >= 14
        )
        retreating = nearby_enemies.exists and win_prob < self.RETREAT_THRESHOLD

        for u in army:
            if retreating:
                u.move(rally)
            elif nearby_enemies.exists and (attacking or win_prob >= self.ENGAGE_THRESHOLD):
                target = nearby_enemies.closest_to(u)
                self._micro_unit(u, target, rally, engage=True, AbilityId=AbilityId, UnitTypeId=UnitTypeId)
            elif attacking:
                u.attack(enemy_target)
            else:
                if u.distance_to(rally) > 8.0:
                    u.attack(rally)

        return combat_snap

    def _micro_unit(
        self,
        unit: Any,
        target: Any,
        retreat_pos: Any,
        engage: bool,
        AbilityId: Any,
        UnitTypeId: Any,
    ) -> None:
        if not engage:
            unit.move(retreat_pos)
            return
        # Simple ranged stutter-step / kite when weapon is on cooldown
        if unit.type_id in (UnitTypeId.ROACH, UnitTypeId.HYDRALISK, UnitTypeId.RAVAGER):
            if unit.weapon_cooldown > 0 and unit.distance_to(target) < max(2.5, unit.ground_range - 0.5):
                unit.move(unit.position.towards(target.position, -2.0))
                return
        # Low-HP Roach/Hydra pull-back
        if unit.health_percentage < 0.25 and unit.type_id in (UnitTypeId.ROACH, UnitTypeId.HYDRALISK):
            unit.move(retreat_pos)
            return
        unit.attack(target)
