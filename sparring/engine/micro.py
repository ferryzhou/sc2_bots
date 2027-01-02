"""Configurable tactical and micro controller for the sparring bot engine.

Uses duck-typed ``bot`` and ``ids`` objects (zero top-level ``sc2`` imports)
so every attack policy, micro style, harass squad, and active ability rule can
be verified in fast pure-Python unit tests.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .catalog import RACE_DEFAULTS, equivalent_unit_names
from .conditions import GameSnapshot, evaluate_condition
from .enums import (
    AttackPolicy,
    MicroStyle,
    RallyLocation,
    SparringRace,
    TargetPriority,
    UnitAbilityRule,
)
from .macro_exec import extract_trigger_upgrades, should_pre_march
from .schema import HarassSquadConfig, TacticsConfig

_WORKER_NAMES = frozenset({"PROBE", "SCV", "DRONE"})
_NON_COMBAT_UNITS = frozenset(
    {
        "MULE",
        "OVERLORD",
        "OVERLORDCOCOON",
        "OVERSEER",
        "OVERSEERSIEGEMODE",
        "LARVA",
        "EGG",
        "QUEEN",
        "BANELINGCOCOON",
        "RAVAGERCOCOON",
        "LURKERMPEGG",
        "BROODLORDCOCOON",
        "INTERCEPTOR",
        "CREEPTUMOR",
        "CREEPTUMORBURROWED",
        "CREEPTUMORQUEEN",
    }
)


@dataclass
class SC2Ids:
    """Container for SC2 enum namespaces (real ``sc2.ids.*`` or test mocks)."""

    UnitTypeId: Any
    AbilityId: Any
    BuffId: Any
    UpgradeId: Any

    def unit(self, name: str) -> Any | None:
        return getattr(self.UnitTypeId, name, None)

    def ability(self, name: str) -> Any | None:
        return getattr(self.AbilityId, name, None)

    def buff(self, name: str) -> Any | None:
        return getattr(self.BuffId, name, None)

    def upgrade(self, name: str) -> Any | None:
        return getattr(self.UpgradeId, name, None)


def _safe_type_name(unit: Any) -> str:
    tid = getattr(unit, "type_id", None)
    return getattr(tid, "name", str(tid))


def _safe_dist(a: Any, b: Any) -> float:
    return float(a.distance_to(b))


def _centroid(units: list[Any], fallback: Any) -> Any:
    if not units:
        return fallback
    pos0 = units[0].position
    cls = type(pos0)
    xs = [float(u.position.x) for u in units]
    ys = [float(u.position.y) for u in units]
    cx = sum(xs) / len(xs)
    cy = sum(ys) / len(ys)
    try:
        return cls((cx, cy))
    except TypeError:
        return pos0


def _units_within(collection: Any, center: Any, radius: float) -> list[Any]:
    return [u for u in collection if _safe_dist(u, center) <= radius]


def _closest(collection: list[Any], ref: Any) -> Any | None:
    if not collection:
        return None
    return min(collection, key=lambda u: _safe_dist(u, ref))


def _has_buff(unit: Any, buff_obj: Any) -> bool:
    if buff_obj is None:
        return False
    fn = getattr(unit, "has_buff", None)
    return bool(fn(buff_obj)) if callable(fn) else False


def _can_shoot(unit: Any, target: Any) -> bool:
    if getattr(target, "is_cloaked", False) and not getattr(target, "is_revealed", True):
        return False
    if getattr(target, "is_flying", False):
        return bool(getattr(unit, "can_attack_air", True))
    return bool(getattr(unit, "can_attack_ground", True))


def _unit_range(unit: Any, target: Any) -> float:
    if getattr(target, "is_flying", False):
        return float(getattr(unit, "air_range", 5.0))
    return float(getattr(unit, "ground_range", 5.0))


def _is_armored(unit: Any) -> bool:
    return bool(getattr(unit, "is_armored", False))


def _hp_pct(unit: Any) -> float:
    return float(getattr(unit, "health_percentage", 1.0))


def _shield_pct(unit: Any) -> float:
    return float(getattr(unit, "shield_percentage", 1.0))


def _energy(unit: Any) -> float:
    return float(getattr(unit, "energy", 0.0))


class TacticalController:
    """Executes attack timing policies, harass squads, defense, and micro rules."""

    def __init__(self, race: SparringRace, ids: SC2Ids) -> None:
        self.race = race
        self.ids = ids
        self.attacking: bool = False
        self.committed_once: bool = False
        self.attack_count: int = 0
        self.harass_active: dict[str, bool] = {}
        self._micro_controller: Any = None

    def reset(self) -> None:
        self.attacking = False
        self.committed_once = False
        self.attack_count = 0
        self.harass_active.clear()
        if self._micro_controller is not None:
            self._micro_controller.reset()

    def _get_micro_controller(self) -> Any:
        if self._micro_controller is None:
            from micro import MicroController

            self._micro_controller = MicroController()
        return self._micro_controller

    def resolve_rally(
        self,
        bot: Any,
        location: RallyLocation,
        proxy_pos: Any,
        forward_pos: Any,
    ) -> Any:
        start = bot.start_location
        center = bot.game_info.map_center
        if location == RallyLocation.MAIN:
            return start
        if location == RallyLocation.MAIN_RAMP:
            ramp = getattr(bot, "main_base_ramp", None)
            top = getattr(ramp, "top_center", None)
            if top is not None:
                return top.towards(start, 2.5)
            return start.towards(center, 8.0)
        if location == RallyLocation.NATURAL:
            return start.towards(center, 18.0)
        if location == RallyLocation.PROXY:
            return proxy_pos if proxy_pos is not None else start.towards(center, 24.0)
        if location == RallyLocation.FORWARD:
            return forward_pos if forward_pos is not None else start.towards(center, 16.0)
        return start.towards(center, 8.0)

    def resolve_target(
        self,
        bot: Any,
        priority: TargetPriority,
        army_center: Any,
    ) -> Any:
        enemy_main = bot.enemy_start_locations[0]
        enemy_units = list(getattr(bot, "enemy_units", []))
        enemy_structures = list(getattr(bot, "enemy_structures", []))

        if priority == TargetPriority.ENEMY_MAIN:
            return enemy_main
        if priority == TargetPriority.ENEMY_NATURAL:
            return enemy_main.towards(bot.game_info.map_center, 14.0)
        if priority == TargetPriority.WORKERS_FIRST:
            workers = [u for u in enemy_units if _safe_type_name(u) in _WORKER_NAMES]
            if workers:
                return _closest(workers, army_center)
            if enemy_units:
                return _closest(enemy_units, army_center)
            if enemy_structures:
                return _closest(enemy_structures, army_center).position
            return enemy_main
        if priority == TargetPriority.ARMY_FIRST:
            combat = [u for u in enemy_units if _safe_type_name(u) not in _WORKER_NAMES]
            if combat:
                return _closest(combat, army_center)
            if enemy_structures:
                return _closest(enemy_structures, army_center).position
            return enemy_main
        if priority == TargetPriority.RANDOM_STRUCTURE:
            if enemy_structures:
                # Deterministic selection avoiding state drift across replays
                return enemy_structures[0].position
            return enemy_main
        # Default: CLOSEST_STRUCTURE
        if enemy_structures:
            return _closest(enemy_structures, army_center).position
        return enemy_main

    def _collect_combat_units(self, bot: Any, exclude_worker: bool = True) -> list[Any]:
        worker_name = RACE_DEFAULTS[self.race].worker
        non_combat = set(_NON_COMBAT_UNITS)
        if exclude_worker:
            non_combat.add(worker_name)
        out: list[Any] = []
        for u in bot.units:
            name = _safe_type_name(u)
            if name in non_combat:
                continue
            out.append(u)
        return out

    def _update_attack_state(
        self,
        tactics: TacticsConfig,
        snap: GameSnapshot,
        army_blocked: bool,
    ) -> bool:
        if army_blocked or tactics.attack_policy in (AttackPolicy.NEVER, AttackPolicy.HARASS_ONLY):
            self.attacking = False
            return False

        trigger_ok = evaluate_condition(tactics.attack_trigger, snap)
        retreat_ok = (
            evaluate_condition(tactics.retreat_trigger, snap)
            if tactics.retreat_trigger is not None
            else False
        )

        if tactics.attack_policy == AttackPolicy.CONTINUOUS_FLOOD:
            if not self.attacking and trigger_ok:
                self.attacking = True
                self.attack_count += 1
        elif tactics.attack_policy == AttackPolicy.SINGLE_TIMING:
            if not self.committed_once and trigger_ok:
                self.committed_once = True
                self.attacking = True
                self.attack_count += 1
        elif tactics.attack_policy == AttackPolicy.WAVE_RETREAT:
            if not self.attacking and trigger_ok:
                self.attacking = True
                self.attack_count += 1
            elif self.attacking and retreat_ok:
                self.attacking = False
        elif tactics.attack_policy == AttackPolicy.POKE_THEN_PUSH:
            if not self.attacking and trigger_ok:
                self.attacking = True
                self.attack_count += 1
            elif self.attacking and retreat_ok:
                self.attacking = False

        return self.attacking

    def step(
        self,
        bot: Any,
        tactics: TacticsConfig,
        snap: GameSnapshot,
        proxy_pos: Any,
        forward_pos: Any,
        army_blocked: bool = False,
        upgrade_progress: dict[str, float] | None = None,
    ) -> None:
        """Issue tactical orders for harass squads, home defenders, and the main army."""
        if not bot.townhalls:
            if tactics.all_in_pull_workers_when_no_townhall:
                target = bot.enemy_start_locations[0]
                for u in self._collect_combat_units(bot, exclude_worker=False):
                    u.attack(target)
                return

        all_combat = self._collect_combat_units(bot, exclude_worker=True)
        assigned: set[int] = set()

        # 1. Partition and command dedicated harass squads
        for squad in tactics.harass_squads:
            family_set: set[str] = set()
            for u_name in squad.units:
                family_set.update(equivalent_unit_names(u_name))
            members = [u for u in all_combat if u.tag not in assigned and _safe_type_name(u) in family_set]
            if not members:
                continue
            for m in members:
                assigned.add(m.tag)
            self._command_harass_squad(bot, squad, members, snap, tactics, proxy_pos, forward_pos)

        # 2. Partition home defenders
        defenders: list[Any] = []
        if tactics.defender_units:
            remaining_need: dict[str, int] = dict(tactics.defender_units)
            for u in all_combat:
                if u.tag in assigned:
                    continue
                uname = _safe_type_name(u)
                for req_name, need in remaining_need.items():
                    if need <= 0:
                        continue
                    if uname in equivalent_unit_names(req_name):
                        defenders.append(u)
                        assigned.add(u.tag)
                        remaining_need[req_name] = need - 1
                        break

        home_rally = self.resolve_rally(bot, RallyLocation.MAIN_RAMP, proxy_pos, forward_pos)
        if defenders:
            self._command_defenders(bot, defenders, tactics, home_rally)

        # 3. Command main army
        army = [u for u in all_combat if u.tag not in assigned]
        if not army:
            return

        is_attacking = self._update_attack_state(tactics, snap, army_blocked)
        if not is_attacking:
            rally = self.resolve_rally(bot, tactics.rally_location, proxy_pos, forward_pos)
            if tactics.pre_march_lead_s > 0.0:
                req_upgrades = extract_trigger_upgrades(tactics.attack_trigger)
                if should_pre_march(
                    req_upgrades,
                    snap.completed_upgrades,
                    upgrade_progress or {},
                    tactics.pre_march_lead_s,
                    len(army),
                ):
                    start = bot.start_location
                    enemy = bot.enemy_start_locations[0]
                    rally = start.towards(enemy, _safe_dist(start, enemy) * tactics.pre_march_progress)
            self._command_rally(bot, army, tactics, rally)
            return

        army_center = _centroid(army, bot.start_location)
        target = self.resolve_target(bot, tactics.target_priority, army_center)
        self._command_army(bot, army, tactics, target, army_center)

    def _command_harass_squad(
        self,
        bot: Any,
        squad: HarassSquadConfig,
        members: list[Any],
        snap: GameSnapshot,
        tactics: TacticsConfig,
        proxy_pos: Any,
        forward_pos: Any,
    ) -> None:
        stopped = evaluate_condition(squad.stop_when, snap) if squad.stop_when is not None else False
        active = (not stopped) and evaluate_condition(squad.trigger, snap)
        self.harass_active[squad.name] = active
        if not active:
            wait_pos = self.resolve_rally(bot, squad.wait_rally, proxy_pos, forward_pos)
            for u in members:
                if _safe_dist(u, wait_pos) > 7.0:
                    u.move(wait_pos)
            return

        center = _centroid(members, bot.start_location)
        target = self.resolve_target(bot, squad.target_priority, center)
        sub_tactics = TacticsConfig(
            attack_policy=tactics.attack_policy,
            micro_style=squad.micro_style,
            target_priority=squad.target_priority,
            abilities=squad.abilities or tactics.abilities,
            siege_engage_radius=tactics.siege_engage_radius,
            siege_release_radius=tactics.siege_release_radius,
            liberator_engage_radius=tactics.liberator_engage_radius,
            liberator_release_radius=tactics.liberator_release_radius,
            kite_hp_threshold=tactics.kite_hp_threshold,
        )
        self._command_army(bot, members, sub_tactics, target, center)

    def _command_defenders(
        self,
        bot: Any,
        defenders: list[Any],
        tactics: TacticsConfig,
        home_rally: Any,
    ) -> None:
        near_home = _units_within(bot.enemy_units, bot.start_location, tactics.defend_home_radius)
        near_ground = [e for e in near_home if not getattr(e, "is_flying", False)]
        bunker_id = self.ids.unit("BUNKER")
        ready_bunkers = (
            list(bot.structures(bunker_id).ready)
            if (bunker_id is not None and UnitAbilityRule.BUNKER_LOAD in tactics.abilities)
            else []
        )

        for u in defenders:
            uname = _safe_type_name(u)
            if uname == "SIEGETANK":
                close = _closest(near_ground, u)
                if close is not None and _safe_dist(u, close) <= tactics.siege_engage_radius:
                    ab = self.ids.ability("SIEGEMODE_SIEGEMODE")
                    if ab is not None:
                        u(ab)
                        continue
            elif uname == "SIEGETANKSIEGED":
                if not near_ground:
                    ab = self.ids.ability("UNSIEGE_UNSIEGE")
                    if ab is not None:
                        u(ab)
                continue
            elif uname == "LIBERATOR":
                close = _closest(near_ground, u)
                if close is not None and _safe_dist(u, close) <= tactics.liberator_engage_radius:
                    ab = self.ids.ability("MORPH_LIBERATORAGMODE")
                    if ab is not None:
                        u(ab, close.position)
                        continue
            elif uname == "LIBERATORAG":
                if not near_ground:
                    ab = self.ids.ability("MORPH_LIBERATORAAMODE")
                    if ab is not None:
                        u(ab)
                continue

            if (
                uname == "MARINE"
                and ready_bunkers
                and getattr(ready_bunkers[0], "cargo_left", 0) > 0
                and _safe_dist(u, ready_bunkers[0]) < 12.0
            ):
                u.smart(ready_bunkers[0])
                continue

            if near_home:
                target = _closest([e for e in near_home if _can_shoot(u, e)], u)
                if target is not None:
                    u.attack(target)
                    continue
            if _safe_dist(u, home_rally) > 4.5:
                u.attack(home_rally)

    def _command_rally(
        self,
        bot: Any,
        army: list[Any],
        tactics: TacticsConfig,
        rally: Any,
    ) -> None:
        near_home = _units_within(bot.enemy_units, bot.start_location, tactics.defend_home_radius)
        near_ground = [e for e in near_home if not getattr(e, "is_flying", False)]

        if tactics.use_unit_skills and near_home:
            from micro.types import Posture

            home_target = _closest(near_home, bot.start_location).position
            army = self._get_micro_controller().step(
                bot,
                army,
                near_home,
                home_target,
                bot.start_location,
                allies=army,
                posture=Posture.DEFEND,
            )
            if not army:
                return

        for u in army:
            uname = _safe_type_name(u)
            if uname == "SIEGETANK" and UnitAbilityRule.TANK_SIEGE in tactics.abilities:
                close = _closest(near_ground, u)
                if close is not None and _safe_dist(u, close) <= tactics.siege_engage_radius:
                    ab = self.ids.ability("SIEGEMODE_SIEGEMODE")
                    if ab is not None:
                        u(ab)
                        continue
            elif uname == "SIEGETANKSIEGED" and UnitAbilityRule.TANK_SIEGE in tactics.abilities:
                if not near_ground:
                    ab = self.ids.ability("UNSIEGE_UNSIEGE")
                    if ab is not None:
                        u(ab)
                continue
            elif uname == "LIBERATOR" and UnitAbilityRule.LIBERATOR_ZONE in tactics.abilities:
                close = _closest(near_ground, u)
                if close is not None and _safe_dist(u, close) <= tactics.liberator_engage_radius:
                    ab = self.ids.ability("MORPH_LIBERATORAGMODE")
                    if ab is not None:
                        u(ab, close.position)
                        continue
            elif uname == "LIBERATORAG" and UnitAbilityRule.LIBERATOR_ZONE in tactics.abilities:
                if not near_ground:
                    ab = self.ids.ability("MORPH_LIBERATORAAMODE")
                    if ab is not None:
                        u(ab)
                continue

            if near_home:
                shootable = [e for e in near_home if _can_shoot(u, e)]
                target = _closest(shootable, u)
                if target is not None:
                    u.attack(target)
                    continue
            if _safe_dist(u, rally) > 6.0:
                u.move(rally)

    def _apply_ability_rules(
        self,
        bot: Any,
        unit: Any,
        tactics: TacticsConfig,
        enemy_units: list[Any],
        enemy_ground_all: list[Any],
        target: Any,
        siege_anchor: Any,
    ) -> bool:
        """Apply enabled active abilities to ``unit``. Return True if unit order is consumed."""
        uname = _safe_type_name(unit)
        rules = set(tactics.abilities)

        if UnitAbilityRule.STIM_ON_ENGAGE in rules and uname in ("MARINE", "MARAUDER"):
            stim_buff = self.ids.buff("STIMPACK")
            stim_ab = self.ids.ability("EFFECT_STIM")
            if (
                stim_ab is not None
                and not _has_buff(unit, stim_buff)
                and _hp_pct(unit) > 0.5
                and _units_within(enemy_units, unit, 7.0)
            ):
                unit(stim_ab)

        if UnitAbilityRule.BANSHEE_CLOAK in rules and uname == "BANSHEE":
            cloak_buff = self.ids.buff("BANSHEECLOAK")
            cloak_ab = self.ids.ability("BEHAVIOR_CLOAKON_BANSHEE")
            if (
                cloak_ab is not None
                and not _has_buff(unit, cloak_buff)
                and _energy(unit) >= 25.0
                and _units_within(enemy_units, unit, 12.0)
            ):
                unit(cloak_ab)

        if UnitAbilityRule.TANK_SIEGE in rules:
            if uname == "SIEGETANK":
                threats = _units_within(enemy_ground_all, unit, tactics.siege_engage_radius)
                if threats:
                    ab = self.ids.ability("SIEGEMODE_SIEGEMODE")
                    if ab is not None:
                        unit(ab)
                        return True
            elif uname == "SIEGETANKSIEGED":
                threats = _units_within(enemy_ground_all, unit, tactics.siege_release_radius)
                if not threats:
                    ab = self.ids.ability("UNSIEGE_UNSIEGE")
                    if ab is not None:
                        unit(ab)
                return True

        if UnitAbilityRule.LIBERATOR_ZONE in rules:
            if uname == "LIBERATOR":
                ground_enemies = [e for e in enemy_units if not getattr(e, "is_flying", False)]
                close_units = _units_within(ground_enemies, unit, tactics.liberator_engage_radius)
                if close_units:
                    ab = self.ids.ability("MORPH_LIBERATORAGMODE")
                    if ab is not None:
                        unit(ab, _closest(close_units, unit).position)
                        return True
                close_structs = _units_within(
                    list(bot.enemy_structures), unit, max(1.0, tactics.liberator_engage_radius - 1.0)
                )
                if close_structs:
                    ab = self.ids.ability("MORPH_LIBERATORAGMODE")
                    if ab is not None:
                        unit(ab, _closest(close_structs, unit).position)
                        return True
                if siege_anchor is not None:
                    unit.move(siege_anchor.towards(target.position if hasattr(target, "position") else target, 3.0))
                    return True
            elif uname == "LIBERATORAG":
                if not _units_within(enemy_ground_all, unit, tactics.liberator_release_radius):
                    ab = self.ids.ability("MORPH_LIBERATORAAMODE")
                    if ab is not None:
                        unit(ab)
                return True

        if UnitAbilityRule.VOIDRAY_ALIGN in rules and uname == "VOIDRAY":
            align_buff = self.ids.buff("VOIDRAYSWARMDAMAGEBOOST")
            align_ab = self.ids.ability("EFFECT_VOIDRAYPRISMATICALIGNMENT")
            if align_ab is not None and not _has_buff(unit, align_buff):
                near = _units_within(enemy_ground_all, unit, 7.0) + _units_within(
                    [e for e in enemy_units if getattr(e, "is_flying", False)], unit, 7.0
                )
                if any(_is_armored(e) for e in near):
                    unit(align_ab)

        if UnitAbilityRule.STALKER_BLINK in rules and uname == "STALKER":
            blink_upg = self.ids.upgrade("BLINKTECH")
            blink_ab = self.ids.ability("EFFECT_BLINK_STALKER")
            upgrades = getattr(getattr(bot, "state", None), "upgrades", set())
            if (
                blink_ab is not None
                and blink_upg is not None
                and blink_upg in upgrades
                and _shield_pct(unit) < 0.25
            ):
                threats = _units_within(enemy_units, unit, 8.0)
                if threats:
                    close = _closest(threats, unit)
                    dest = unit.position.towards(close.position, -6.0)
                    unit(blink_ab, dest)
                    return True

        if UnitAbilityRule.RAVAGER_BILE in rules and uname == "RAVAGER":
            bile_ab = self.ids.ability("EFFECT_CORROSIVEBILE")
            if bile_ab is not None:
                near = _units_within(enemy_ground_all, unit, 9.0)
                if near:
                    unit(bile_ab, _closest(near, unit).position)
                    return True

        return False

    def _command_army(
        self,
        bot: Any,
        army: list[Any],
        tactics: TacticsConfig,
        target: Any,
        army_center: Any,
    ) -> None:
        enemy_units = list(getattr(bot, "enemy_units", []))
        enemy_structures = list(getattr(bot, "enemy_structures", []))
        enemy_ground_all = [e for e in enemy_units if not getattr(e, "is_flying", False)] + enemy_structures
        siege_units = [u for u in army if _safe_type_name(u) in ("SIEGETANK", "SIEGETANKSIEGED")]
        siege_anchor = _centroid(siege_units, army_center) if siege_units else None
        target_pos = target.position if hasattr(target, "position") else target

        if tactics.use_unit_skills and army:
            from micro.types import Posture

            near_units = [e for e in enemy_units if _safe_dist(e, army_center) <= 16.0]
            if near_units:
                skill_enemies = near_units
            else:
                near_structs = [s for s in enemy_structures if _safe_dist(s, army_center) <= 16.0]
                skill_enemies = near_structs if near_structs else (enemy_units or enemy_structures)
            army = self._get_micro_controller().step(
                bot,
                army,
                skill_enemies,
                target_pos,
                bot.start_location,
                allies=army,
                posture=Posture.ATTACK,
            )
            if not army:
                return

        medivac_follow = UnitAbilityRule.MEDIVAC_FOLLOW in tactics.abilities
        bio_units = [u for u in army if _safe_type_name(u) in ("MARINE", "MARAUDER", "GHOST")]
        bio_center = _centroid(bio_units, army_center) if bio_units else target_pos

        for u in army:
            uname = _safe_type_name(u)
            if medivac_follow and uname == "MEDIVAC":
                u.attack(bio_center)
                continue

            if self._apply_ability_rules(
                bot, u, tactics, enemy_units, enemy_ground_all, target, siege_anchor
            ):
                continue

            # Siege screen discipline: keep escort near tanks while pushing
            if (
                tactics.micro_style == MicroStyle.SIEGE_LEAPFROG
                and siege_anchor is not None
                and uname not in ("SIEGETANK", "SIEGETANKSIEGED", "LIBERATOR", "LIBERATORAG")
            ):
                close_threats = _units_within(enemy_units, siege_anchor, 11.0)
                if close_threats:
                    u.attack(_closest(close_threats, u))
                    continue
                if _safe_dist(u, siege_anchor) > 6.5:
                    u.attack(siege_anchor.towards(target_pos, 3.0))
                    continue

            if tactics.micro_style == MicroStyle.HARASS_WORKERS:
                workers = [e for e in enemy_units if _safe_type_name(e) in _WORKER_NAMES and _can_shoot(u, e)]
                if workers:
                    u.attack(_closest(workers, u))
                    continue

            if tactics.micro_style in (MicroStyle.FOCUS_FIRE, MicroStyle.KITE, MicroStyle.SMART_ABILITIES):
                shootable = [e for e in enemy_units if _can_shoot(u, e)]
                in_range = [e for e in shootable if _safe_dist(u, e) <= _unit_range(u, e) + 1.0]
                if in_range:
                    if (
                        tactics.micro_style in (MicroStyle.KITE, MicroStyle.SMART_ABILITIES)
                        and float(getattr(u, "weapon_cooldown", 0.0)) > 0.0
                        and _hp_pct(u) <= tactics.kite_hp_threshold
                    ):
                        threat = _closest(in_range, u)
                        u.move(u.position.towards(threat.position, -2.5))
                        continue
                    # Focus lowest current HP in weapon range
                    weakest = min(
                        in_range,
                        key=lambda e: float(getattr(e, "health", 100.0)) + float(getattr(e, "shield", 0.0)),
                    )
                    u.attack(weakest)
                    continue

            u.attack(target)


__all__ = ["SC2Ids", "TacticalController"]
