"""Combat executor for OvermindBot, gated by the learned CombatEvaluator."""

from __future__ import annotations

from typing import Any

from .intel import ZergIntel
from .policy import CombatEvaluator
from .rl_schema import CombatSnapshot, CombatTactic, MacroAction, Posture, legacy_action_to_factorized

HIGH_VALUE_NAMES = frozenset({
    "SIEGETANK",
    "SIEGETANKSIEGED",
    "MEDIVAC",
    "BANSHEE",
    "LIBERATOR",
    "LIBERATORAG",
    "WIDOWMINE",
    "WIDOWMINEBURROWED",
    "THOR",
    "COLOSSUS",
    "IMMORTAL",
    "HIGHTEMPLAR",
    "DISRUPTOR",
    "VOIDRAY",
    "TEMPEST",
    "CARRIER",
    "WARPPRISM",
    "LURKERMP",
    "LURKERMPBURROWED",
    "INFESTOR",
    "VIPER",
})

LIGHT_BIO_NAMES = frozenset({
    "MARINE",
    "ZERGLING",
    "BANELING",
    "ZEALOT",
    "ADEPT",
    "HYDRALISK",
    "SCV",
    "PROBE",
    "DRONE",
})

SIEGED_STATIC_NAMES = frozenset({
    "SIEGETANKSIEGED",
    "LURKERMPBURROWED",
    "LIBERATORAG",
    "PLANETARYFORTRESS",
    "BUNKER",
    "PHOTONCANNON",
    "SHIELDBATTERY",
})


class ZergCombatExecutor:
    """Controls army posture and unit micro using (P(win_fight), CombatTactic) from CombatEvaluator."""

    ENGAGE_THRESHOLD = 0.50
    RETREAT_THRESHOLD = 0.34

    def __init__(self) -> None:
        self.last_tactic: CombatTactic = CombatTactic.KITE_SKIRMISH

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

        scout_tags = getattr(bot, "scout_unit_tags", ())
        army = bot.units.filter(
            lambda u: u.type_id not in {
                UnitTypeId.DRONE,
                UnitTypeId.OVERLORD,
                UnitTypeId.OVERSEER,
                UnitTypeId.LARVA,
                UnitTypeId.EGG,
                UnitTypeId.QUEEN,
            }
            and getattr(u, "tag", None) not in scout_tags
        )

        # Pull Queens (and workers when CombatEvaluator selects PULL_WORKERS) to defend home threats
        home_threats = bot.enemy_units.filter(
            lambda e: any(e.distance_to(th) < 26.0 for th in bot.townhalls)
        )
        if home_threats.exists:
            home_snap = intel.build_combat_snapshot(bot, army, home_threats)
            _, home_tactic = evaluator.evaluate(home_snap)
            self.last_tactic = home_tactic

            focus_home = home_threats.closest_to(bot.start_location)
            for q in bot.units(UnitTypeId.QUEEN):
                if q.energy >= 50:
                    injured = army.closer_than(7.0, q).filter(lambda u: u.health_percentage < 0.6)
                    if injured.exists:
                        q(AbilityId.TRANSFUSION_TRANSFUSION, injured.first)
                        continue
                if q.distance_to(focus_home) < 24.0:
                    q.attack(focus_home)

            # Model-directed worker pull when CombatEvaluator outputs PULL_WORKERS
            if home_tactic == CombatTactic.PULL_WORKERS and bot.workers.amount >= 3:
                close_threats = home_threats.filter(
                    lambda e: any(e.distance_to(th) < 15.0 for th in bot.townhalls)
                )
                if close_threats.exists:
                    pull_n = min(bot.workers.amount - 1, close_threats.amount + 3)
                    healthy = bot.workers.filter(lambda w: w.health_percentage > 0.35)
                    defenders = healthy.closest_n_units(close_threats.first, pull_n) if healthy.exists else []
                    for d in defenders:
                        d.attack(close_threats.closest_to(d))

            if not army:
                return home_snap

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
            for u in army:
                target = self._pick_target(u, home_threats, home_tactic)
                self._micro_unit(u, target, rally, engage=True, tactic=home_tactic, AbilityId=AbilityId, UnitTypeId=UnitTypeId)
            return home_snap

        # Local skirmish evaluation: learned (P(win_fight), CombatTactic)
        nearby_enemies = bot.enemy_units.closer_than(18.0, army.center)
        combat_snap = intel.build_combat_snapshot(bot, army, nearby_enemies)
        win_prob, tactic = evaluator.evaluate(combat_snap)
        self.last_tactic = tactic

        known_enemy_val = sum(mu.value for mu in getattr(intel, "enemy_memory", {}).values())
        army_advantage = combat_snap.own_value >= max(1200.0, known_enemy_val * 1.15)
        attacking = (
            posture == Posture.ATTACK and combat_snap.own_value >= max(800.0, known_enemy_val * 0.90)
        ) or (
            posture != Posture.DEFEND
            and win_prob >= 0.52
            and (army_advantage or bot.supply_used >= 165)
        )
        retreating = (
            nearby_enemies.exists
            and win_prob < self.RETREAT_THRESHOLD
            and (bot.supply_used < 165 or combat_snap.enemy_splash_count >= 2)
        )

        # Ball up army before marching across the map when no enemies are nearby
        army_list = list(army)
        need_regroup = (
            attacking
            and not nearby_enemies.exists
            and len(army_list) >= 8
            and sum(1 for u in army_list if u.distance_to(army.center) <= 14.0) < len(army_list) * 0.60
        )

        for u in army_list:
            if retreating:
                if u.type_id == UnitTypeId.LURKERMPBURROWED:
                    u(AbilityId.BURROWUP_LURKER)
                else:
                    u.move(rally)
            elif nearby_enemies.exists and (attacking or win_prob >= self.ENGAGE_THRESHOLD):
                target = self._pick_target(u, nearby_enemies, tactic)
                self._micro_unit(u, target, rally, engage=True, tactic=tactic, AbilityId=AbilityId, UnitTypeId=UnitTypeId)
            elif attacking:
                if u.type_id == UnitTypeId.LURKERMPBURROWED:
                    u(AbilityId.BURROWUP_LURKER)
                elif need_regroup:
                    u.attack(army.center)
                else:
                    u.attack(enemy_target)
            else:
                if u.type_id == UnitTypeId.LURKERMPBURROWED:
                    u(AbilityId.BURROWUP_LURKER)
                elif u.distance_to(rally) > 8.0:
                    u.attack(rally)

        return combat_snap

    def _pick_target(self, unit: Any, enemies: Any, tactic: CombatTactic) -> Any:
        # Ground-only units (Roach, Ling, Ravager, Bane, Lurker) must never freeze targeting flying units
        if not getattr(unit, "can_attack_air", False):
            ground = enemies.filter(lambda e: not getattr(e, "is_flying", False))
            if ground.exists:
                enemies = ground

        uname = getattr(unit.type_id, "name", "")
        if uname == "BANELING":
            light = enemies.filter(lambda e: getattr(e.type_id, "name", "") in LIGHT_BIO_NAMES)
            if light.exists:
                near_light = light.closer_than(10.0, unit)
                if near_light.exists:
                    return near_light.closest_to(unit)
        if uname == "RAVAGER":
            sieged = enemies.filter(lambda e: getattr(e.type_id, "name", "") in SIEGED_STATIC_NAMES)
            if sieged.exists:
                near_sieged = sieged.closer_than(9.5, unit)
                if near_sieged.exists:
                    return near_sieged.closest_to(unit)
        if tactic == CombatTactic.FOCUS_HIGH_VALUE:
            hv = enemies.filter(
                lambda e: getattr(e.type_id, "name", "") in HIGH_VALUE_NAMES
                and (not getattr(e, "is_flying", False) or getattr(unit, "can_attack_air", False))
            )
            if hv.exists:
                near_hv = hv.closer_than(12.0, unit)
                if near_hv.exists:
                    return near_hv.closest_to(unit)
        return enemies.closest_to(unit)

    def _micro_unit(
        self,
        unit: Any,
        target: Any,
        retreat_pos: Any,
        engage: bool,
        tactic: CombatTactic,
        AbilityId: Any,
        UnitTypeId: Any,
    ) -> None:
        if not engage:
            if unit.type_id == UnitTypeId.LURKERMPBURROWED:
                unit(AbilityId.BURROWUP_LURKER)
            else:
                unit.move(retreat_pos)
            return
        if unit.type_id == UnitTypeId.LURKERMP:
            if not getattr(target, "is_flying", False) and unit.distance_to(target) <= 8.0:
                unit(AbilityId.BURROWDOWN_LURKER)
            else:
                unit.move(target.position)
            return
        if unit.type_id == UnitTypeId.LURKERMPBURROWED:
            if getattr(target, "is_flying", False) or unit.distance_to(target) > 9.5:
                unit(AbilityId.BURROWUP_LURKER)
            return
        if unit.type_id == UnitTypeId.RAVAGER and unit.distance_to(target) <= 9.0:
            unit(AbilityId.EFFECT_CORROSIVEBILE, target.position)
        if unit.type_id in (UnitTypeId.ROACH, UnitTypeId.HYDRALISK, UnitTypeId.RAVAGER):
            hp_retreat = 0.18 if tactic == CombatTactic.SURROUND_ALLIN else 0.25
            if unit.health_percentage < hp_retreat:
                unit.move(retreat_pos)
                return
            if (
                tactic != CombatTactic.SURROUND_ALLIN
                and unit.weapon_cooldown > 0
                and unit.distance_to(target) < max(2.5, unit.ground_range - 0.5)
            ):
                unit.move(unit.position.towards(target.position, -1.8))
                return
        unit.attack(target)
