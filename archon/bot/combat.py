"""Combat coordinator: decides army objective & dispatches each unit to its UnitSkill."""

from collections import defaultdict

from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.position import Point2

from bot.skills.registry import build_skill_registry
from bot.types import EnemyRead, Plan, Posture, SkillContext

ARMY_EXCLUDED = {UnitID.PROBE, UnitID.INTERCEPTOR}


class CombatCoordinator:
    """Routes each unit type cleanly to its isolated UnitSkill."""

    def __init__(self) -> None:
        self._by_unit, self._by_name = build_skill_registry()
        self._attack_committed = False
        self._search_idx = 0

    def step(self, bot, plan: Plan, intel: EnemyRead) -> None:
        all_army = [u for u in bot.units if u.type_id not in ARMY_EXCLUDED]
        if not all_army:
            return

        # Hysteresis on attack commitment so army doesn't oscillate at threshold
        army_supply = sum(bot.calculate_supply_cost(u.type_id) for u in all_army)
        if plan.posture == Posture.DEFEND:
            self._attack_committed = False
        elif plan.posture == Posture.ATTACK:
            self._attack_committed = True
        elif self._attack_committed and army_supply < max(14, plan.attack_supply * 0.55):
            self._attack_committed = False

        retreat_point = self._rally_point(bot)
        target = self._pick_objective(bot, plan, intel, retreat_point)

        # Group combat units by UnitTypeId and dispatch each group to its isolated skill
        by_type = defaultdict(list)
        for u in all_army:
            by_type[u.type_id].append(u)

        enemies = list(bot.enemy_units)
        if self._attack_committed and not enemies:
            enemies = list(bot.enemy_structures)

        grid = bot.mediator.get_ground_grid
        air_grid = bot.mediator.get_air_grid

        for unit_type, group in by_type.items():
            skill = self._by_unit.get(unit_type)
            if skill is not None:
                ctx = SkillContext(
                    bot=bot,
                    units=group,
                    allies=all_army,
                    enemies=enemies,
                    target=target,
                    retreat_point=retreat_point,
                    posture=Posture.ATTACK if self._attack_committed else plan.posture,
                    grid=grid,
                    air_grid=air_grid,
                    in_arena=False,
                )
                skill.execute(ctx)
            else:
                for u in group:
                    if u.distance_to(target) > 4.0:
                        u.attack(target)

        # Probe evacuation skill when bases are threatened
        probe_skill = self._by_unit.get(UnitID.PROBE)
        if probe_skill is not None and intel.home_threat_value > 0:
            probe_ctx = SkillContext(
                bot=bot,
                units=list(bot.workers),
                allies=all_army,
                enemies=list(bot.enemy_units),
                target=retreat_point,
                retreat_point=bot.start_location,
                posture=Posture.DEFEND,
                grid=grid,
                air_grid=air_grid,
                in_arena=False,
            )
            probe_skill.execute(probe_ctx)

    def _rally_point(self, bot) -> Point2:
        if bot.townhalls.amount >= 2:
            nat = bot.mediator.get_own_nat
            if nat:
                return nat.towards(bot.game_info.map_center, 5.5)
        return bot.main_base_ramp.top_center.towards(bot.start_location, 2.5)

    def _pick_objective(self, bot, plan: Plan, intel: EnemyRead, rally: Point2) -> Point2:
        # 1. Defend threatened bases first
        if bot.townhalls and bot.enemy_units:
            near_base = [
                e for e in bot.enemy_units
                if not e.is_cloaked or e.is_revealed
                if bot.townhalls.closest_distance_to(e) < 28.0
            ]
            if near_base:
                return min(near_base, key=lambda e: bot.townhalls.closest_distance_to(e)).position

        # 2. Hold rally if not committed to attacking
        if not self._attack_committed:
            return rally

        # 3. Attack visible enemy structures or army, else sweep expansions
        if bot.enemy_structures:
            return bot.enemy_structures.closest_to(bot.start_location).position
        if bot.enemy_units:
            visible = [e for e in bot.enemy_units if not e.is_cloaked or e.is_revealed]
            if visible:
                return visible[0].position

        exps = list(bot.expansion_locations_list)
        if exps:
            tgt = exps[self._search_idx % len(exps)]
            if any(u.distance_to(tgt) < 7.0 for u in bot.units if u.type_id != UnitID.PROBE):
                self._search_idx += 1
            return tgt
        return bot.enemy_start_locations[0]
