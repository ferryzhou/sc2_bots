"""Combat executor for OvermindBot, gated by the learned CombatEvaluator."""

from __future__ import annotations

from typing import Any

from .intel import ZergIntel
from .policy import CombatEvaluator
from .rl_schema import CombatSnapshot, MacroAction, Posture, legacy_action_to_factorized


class ZergCombatExecutor:
    """Controls army posture and unit micro using P(win_fight) from CombatEvaluator."""

    ENGAGE_THRESHOLD = 0.50
    RETREAT_THRESHOLD = 0.34

    def execute(
        self,
        bot: Any,
        posture: Posture | MacroAction,
        intel: ZergIntel,
        evaluator: CombatEvaluator,
    ) -> CombatSnapshot:
        from sc2.ids.ability_id import AbilityId
        from sc2.ids.unit_typeid import UnitTypeId

        if isinstance(posture, MacroAction):
            posture, _ = legacy_action_to_factorized(posture)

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

        # Pull Queens (and emergency Drones on fatal early rush) to defend home threats
        home_threats = bot.enemy_units.filter(
            lambda e: any(e.distance_to(th) < 26.0 for th in bot.townhalls)
        )
        if home_threats.exists:
            focus_home = home_threats.closest_to(bot.start_location)
            for q in bot.units(UnitTypeId.QUEEN):
                if q.energy >= 50:
                    injured = army.closer_than(7.0, q).filter(lambda u: u.health_percentage < 0.6)
                    if injured.exists:
                        q(AbilityId.TRANSFUSION_TRANSFUSION, injured.first)
                        continue
                if q.distance_to(focus_home) < 24.0:
                    q.attack(focus_home)

            # Early-game emergency drone pull if enemies are right on a Hatchery and army is tiny
            if bot.time < 260.0 and army.amount < 8:
                close_threats = home_threats.filter(
                    lambda e: any(e.distance_to(th) < 12.0 for th in bot.townhalls)
                )
                if close_threats.exists and bot.workers.amount >= 10:
                    pull_n = min(8, bot.workers.amount // 2)
                    defenders = bot.workers.filter(lambda w: w.health_percentage > 0.45).closest_n_units(
                        close_threats.first, pull_n
                    )
                    for d in defenders:
                        d.attack(close_threats.closest_to(d))

        if not army:
            return CombatSnapshot()

        # Keep Overseers trailing main army for mobile detection (Banshees, DTs, Mines, Lurkers)
        for ov in bot.units(UnitTypeId.OVERSEER):
            if ov.distance_to(army.center) > 6.0:
                ov.move(army.center)

        rally = (
            bot.townhalls.closest_to(bot.game_info.map_center).position.towards(
                bot.game_info.map_center, 6.0
            )
            if bot.townhalls
            else bot.start_location
        )
        if bot.enemy_structures.exists:
            enemy_target = bot.enemy_structures.closest_to(army.center).position
        else:
            start_target = bot.enemy_start_locations[0]
            if army.center.distance_to(start_target) < 15.0 and getattr(bot, "expansion_locations_list", None):
                exps = list(bot.expansion_locations_list)
                idx = int(bot.time // 15) % len(exps)
                enemy_target = exps[idx]
            else:
                enemy_target = start_target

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

        attacking = (
            posture == Posture.ATTACK and combat_snap.own_value >= 800.0
        ) or (
            posture != Posture.DEFEND
            and win_prob >= 0.52
            and (combat_snap.own_value >= 1200.0 or bot.supply_used >= 145)
        )
        retreating = nearby_enemies.exists and win_prob < self.RETREAT_THRESHOLD and bot.supply_used < 165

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
        if unit.type_id == UnitTypeId.RAVAGER and unit.distance_to(target) <= 9.0:
            unit(AbilityId.EFFECT_CORROSIVEBILE, target.position)
        if unit.type_id in (UnitTypeId.ROACH, UnitTypeId.HYDRALISK, UnitTypeId.RAVAGER):
            if unit.health_percentage < 0.25:
                unit.move(retreat_pos)
                return
            if unit.weapon_cooldown > 0 and unit.distance_to(target) < max(2.5, unit.ground_range - 0.5):
                unit.move(unit.position.towards(target.position, -1.8))
                return
        unit.attack(target)
