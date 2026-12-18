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

FAST_LONE_NAMES = frozenset({
    "ZERGLING",
    "BANELING",
    "REAPER",
    "HELLION",
    "STALKER",
    "ADEPT",
    "CYCLONE",
    "MUTALISK",
    "PHOENIX",
    "ORACLE",
    "SCV",
    "PROBE",
    "DRONE",
})


class ZergCombatExecutor:
    """Controls army posture and unit micro using (P(win_fight), CombatTactic) from CombatEvaluator."""

    ENGAGE_THRESHOLD = 0.50
    RETREAT_THRESHOLD = 0.34

    def __init__(self) -> None:
        self.last_tactic: CombatTactic = CombatTactic.KITE_SKIRMISH

    @staticmethod
    def _main_army_center(army_list: list[Any], fallback: Any = None) -> Any:
        """Return centroid of the densest army cluster so stray units don't skew army center."""
        if not army_list:
            return fallback
        if len(army_list) == 1:
            return army_list[0].position
        coords = [(u.position.x, u.position.y) for u in army_list]
        r_anchor_sq = 16.0 * 16.0
        best_idx = 0
        best_count = -1
        for i, (xi, yi) in enumerate(coords):
            cnt = 0
            for xj, yj in coords:
                dx = xi - xj
                dy = yi - yj
                if dx * dx + dy * dy <= r_anchor_sq:
                    cnt += 1
            if cnt > best_count:
                best_count = cnt
                best_idx = i
        ax, ay = coords[best_idx]
        r_cluster_sq = 18.0 * 18.0
        sx = 0.0
        sy = 0.0
        n = 0
        for xj, yj in coords:
            dx = ax - xj
            dy = ay - yj
            if dx * dx + dy * dy <= r_cluster_sq:
                sx += xj
                sy += yj
                n += 1
        if n == 0:
            return fallback if fallback is not None else army_list[0].position
        avg_x = sx / n
        avg_y = sy / n
        pos = army_list[best_idx].position
        pos_cls = type(pos)
        if issubclass(pos_cls, tuple):
            return pos_cls((avg_x, avg_y))
        return pos_cls(avg_x, avg_y)

    @staticmethod
    def _collect_anti_air_shelters(bot: Any, UnitTypeId: Any) -> list[Any]:
        shelters: list[Any] = []
        queens = bot.units(UnitTypeId.QUEEN)
        if queens:
            shelters.extend(queens)
        structures = getattr(bot, "structures", None)
        if structures is not None:
            spores = structures(UnitTypeId.SPORECRAWLER)
            ready_spores = getattr(spores, "ready", spores)
            if ready_spores:
                shelters.extend(ready_spores)
        return shelters

    @staticmethod
    def _anti_air_shelter(unit: Any, shelters: list[Any], rally: Any) -> Any:
        if shelters:
            return min(shelters, key=lambda s: unit.distance_to(s)).position
        return rally

    @staticmethod
    def _should_cast_bile(unit: Any, target: Any, enemies: Any = None) -> bool:
        """Cast Corrosive Bile on high-value/sieged/stationary/clumped or non-fast ground targets in range."""
        if target is None or unit.distance_to(target) > 9.0:
            return False
        tname = getattr(getattr(target, "type_id", None), "name", "")
        if tname in SIEGED_STATIC_NAMES or tname in HIGH_VALUE_NAMES:
            return True
        speed = getattr(target, "movement_speed", None)
        if getattr(target, "is_structure", False) or getattr(target, "is_burrowed", False) or speed == 0:
            return True
        if enemies is not None:
            clump = enemies.closer_than(2.5, target)
            if len(clump) >= 3:
                return True
        if getattr(target, "is_flying", False):
            return False
        if tname in FAST_LONE_NAMES:
            return False
        if speed is not None and speed >= 3.8:
            return False
        return True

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

        army_list = list(army)
        main_center = self._main_army_center(army_list, fallback=army.center)
        aa_shelters: list[Any] | None = None

        # Keep Overseers trailing main army for mobile detection (Banshees, DTs, Mines, Lurkers)
        for ov in bot.units(UnitTypeId.OVERSEER):
            if ov.distance_to(main_center) > 6.0:
                ov.move(main_center)

        rally = (
            bot.townhalls.closest_to(bot.game_info.map_center).position.towards(
                bot.game_info.map_center, 6.0
            )
            if bot.townhalls
            else bot.start_location
        )
        if bot.enemy_structures.exists:
            enemy_target = bot.enemy_structures.closest_to(main_center).position
        else:
            start_target = bot.enemy_start_locations[0]
            if main_center.distance_to(start_target) < 15.0 and getattr(bot, "expansion_locations_list", None):
                exps = list(bot.expansion_locations_list)
                idx = int(bot.time // 15) % len(exps)
                enemy_target = exps[idx]
            else:
                enemy_target = start_target

        if home_threats.exists:
            for u in army_list:
                target = self._pick_target(u, home_threats, home_tactic)
                if target is None:
                    if aa_shelters is None:
                        aa_shelters = self._collect_anti_air_shelters(bot, UnitTypeId)
                    retreat_pos = self._anti_air_shelter(u, aa_shelters, rally)
                    self._micro_unit(
                        u, None, retreat_pos, engage=False, tactic=home_tactic,
                        AbilityId=AbilityId, UnitTypeId=UnitTypeId, enemies=home_threats,
                    )
                else:
                    self._micro_unit(
                        u, target, rally, engage=True, tactic=home_tactic,
                        AbilityId=AbilityId, UnitTypeId=UnitTypeId, enemies=home_threats,
                    )
            return home_snap

        # Local skirmish evaluation: learned (P(win_fight), CombatTactic)
        nearby_enemies = bot.enemy_units.closer_than(18.0, main_center)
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
        need_regroup = (
            attacking
            and not nearby_enemies.exists
            and len(army_list) >= 8
            and sum(1 for u in army_list if u.distance_to(main_center) <= 14.0) < len(army_list) * 0.60
        )

        for u in army_list:
            if retreating:
                if u.type_id == UnitTypeId.LURKERMPBURROWED:
                    u(AbilityId.BURROWUP_LURKER)
                else:
                    u.move(rally)
            elif nearby_enemies.exists and (attacking or win_prob >= self.ENGAGE_THRESHOLD):
                target = self._pick_target(u, nearby_enemies, tactic)
                if target is None:
                    if aa_shelters is None:
                        aa_shelters = self._collect_anti_air_shelters(bot, UnitTypeId)
                    retreat_pos = self._anti_air_shelter(u, aa_shelters, rally)
                    self._micro_unit(
                        u, None, retreat_pos, engage=False, tactic=tactic,
                        AbilityId=AbilityId, UnitTypeId=UnitTypeId, enemies=nearby_enemies,
                    )
                else:
                    self._micro_unit(
                        u, target, rally, engage=True, tactic=tactic,
                        AbilityId=AbilityId, UnitTypeId=UnitTypeId, enemies=nearby_enemies,
                    )
            elif attacking:
                if u.type_id == UnitTypeId.LURKERMPBURROWED:
                    u(AbilityId.BURROWUP_LURKER)
                elif need_regroup:
                    u.attack(main_center)
                else:
                    u.attack(enemy_target)
            else:
                if u.type_id == UnitTypeId.LURKERMPBURROWED:
                    u(AbilityId.BURROWUP_LURKER)
                elif u.distance_to(rally) > 8.0:
                    u.attack(rally)

        return combat_snap

    def _pick_target(self, unit: Any, enemies: Any, tactic: CombatTactic) -> Any:
        if not enemies.exists:
            return None
        # Ground-only units (Roach, Ling, Ravager, Bane, Lurker) must never engage pure-air enemies
        if not getattr(unit, "can_attack_air", False):
            ground = enemies.filter(lambda e: not getattr(e, "is_flying", False))
            if not ground.exists:
                return None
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
        enemies: Any = None,
    ) -> None:
        if not engage or target is None:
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
        if unit.type_id == UnitTypeId.RAVAGER and self._should_cast_bile(unit, target, enemies=enemies):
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


_main_army_center = ZergCombatExecutor._main_army_center

