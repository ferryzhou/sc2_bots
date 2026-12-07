"""Isolated High Templar micro skill.

Core behaviors:
- Non-stacking Psi Storm placement on the highest-value enemy clusters (ground & air), tracking
  both active PSISTORMPERSISTENT effects and recently cast storms so HTs never double-storm.
- Priority Feedback on lethal enemy spellcasters (High Templar, Ghost, Infestor, Viper, Raven)
  and high-energy support casters (Medivac, Oracle, Queen, Sentry).
- Fragile spellcaster preservation: dodge AoE effects, stay behind friendly frontline, and
  retreat safely when out of energy (<50) instead of walking into range for weak auto-attacks.
"""

from sc2.ids.ability_id import AbilityId
from sc2.ids.effect_id import EffectId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.position import Point2
from sc2.unit import Unit

from bot.skills.base import (
    UnitSkill,
    collect_danger_effects,
    dodge_effect_point,
    effective_range,
    step_away_point,
)
from bot.types import SkillContext

# Lethal enemy casters that must be Feedbacked before they cast EMP / Storm / Fungal / Abduct
LETHAL_FEEDBACK_TYPES: dict[UnitID, float] = {
    UnitID.HIGHTEMPLAR: 55.0,
    UnitID.GHOST: 55.0,
    UnitID.INFESTOR: 50.0,
    UnitID.VIPER: 50.0,
    UnitID.RAVEN: 45.0,
}

# Secondary high-value energy targets (strips healing/utility and deals burst damage)
SUPPORT_FEEDBACK_TYPES: dict[UnitID, float] = {
    UnitID.MEDIVAC: 36.0,
    UnitID.ORACLE: 34.0,
    UnitID.BANSHEE: 30.0,
    UnitID.SENTRY: 28.0,
    UnitID.QUEEN: 24.0,
    UnitID.PHOENIX: 22.0,
    UnitID.OVERSEER: 18.0,
}

# Per-unit weights for Psi Storm cluster scoring (favors fragile clumped bio/air)
STORM_TARGET_WEIGHT: dict[UnitID, float] = {
    UnitID.MARINE: 1.35,
    UnitID.HYDRALISK: 1.75,
    UnitID.MUTALISK: 1.90,
    UnitID.BANELING: 1.50,
    UnitID.ZERGLING: 0.75,
    UnitID.ZEALOT: 1.15,
    UnitID.ADEPT: 1.25,
    UnitID.STALKER: 1.20,
    UnitID.MARAUDER: 1.10,
    UnitID.GHOST: 1.80,
    UnitID.MEDIVAC: 1.40,
    UnitID.VIKINGFIGHTER: 1.40,
    UnitID.CORRUPTOR: 1.25,
    UnitID.ROACH: 1.00,
    UnitID.RAVAGER: 1.35,
    UnitID.LURKERMPBURROWED: 1.80,
    UnitID.HIGHTEMPLAR: 1.80,
}

STORM_RADIUS = 1.65
STORM_OVERLAP_DIST = 1.85
STORM_CAST_RANGE = 9.0
FEEDBACK_CAST_RANGE = 10.0


def _is_already_stormed(pos: Point2, active_storms: list[Point2]) -> bool:
    return any(pos.distance_to(s) <= STORM_OVERLAP_DIST for s in active_storms)


def _pick_storm_point(
    unit: Unit,
    enemies: list[Unit],
    active_storms: list[Point2],
    min_value: float = 2.2,
) -> Point2 | None:
    """Find the highest-value non-overlapping Psi Storm center within cast reach."""
    candidates = [
        e
        for e in enemies
        if not e.is_structure
        and unit.distance_to(e) <= STORM_CAST_RANGE + 2.5
        and not _is_already_stormed(e.position, active_storms)
    ]
    if not candidates:
        return None

    best_pt: Point2 | None = None
    best_score = -1e9
    all_non_struct = [e for e in enemies if not e.is_structure]

    for anchor in candidates:
        cluster = [o for o in all_non_struct if o.position.distance_to(anchor.position) <= STORM_RADIUS + 0.35]
        if not cluster:
            continue
        wx = 0.0
        wy = 0.0
        w_sum = 0.0
        for o in cluster:
            w = STORM_TARGET_WEIGHT.get(o.type_id, 1.0 if o.is_biological else 0.8)
            wx += o.position.x * w
            wy += o.position.y * w
            w_sum += w
        if w_sum < min_value:
            continue

        center = Point2((wx / w_sum, wy / w_sum))
        if _is_already_stormed(center, active_storms):
            continue
        dist = unit.distance_to(center)
        if dist > STORM_CAST_RANGE + 2.5:
            continue

        in_range_bonus = 1.5 if dist <= STORM_CAST_RANGE + 0.2 else -0.4 * (dist - STORM_CAST_RANGE)
        score = w_sum + in_range_bonus
        if score > best_score:
            best_score = score
            best_pt = center

    return best_pt


def _pick_feedback_target(
    unit: Unit,
    enemies: list[Unit],
    assigned: set[int],
    *,
    lethal_only: bool = False,
    min_energy: float = 45.0,
    max_extra: float = 2.0,
) -> Unit | None:
    """Select the highest-value enemy spellcaster in Feedback reach."""
    best: Unit | None = None
    best_score = -1e9
    for e in enemies:
        if e.tag in assigned or e.is_structure:
            continue
        energy = float(getattr(e, "energy", 0.0))
        if energy < min_energy:
            continue
        if lethal_only and e.type_id not in LETHAL_FEEDBACK_TYPES:
            continue
        dist = unit.distance_to(e)
        if dist > FEEDBACK_CAST_RANGE + max_extra:
            continue

        type_bonus = LETHAL_FEEDBACK_TYPES.get(
            e.type_id, SUPPORT_FEEDBACK_TYPES.get(e.type_id, 10.0)
        )
        in_range = 20.0 if dist <= FEEDBACK_CAST_RANGE + 0.2 else -5.0 * (dist - FEEDBACK_CAST_RANGE)
        score = type_bonus + 0.65 * energy + in_range
        if score > best_score:
            best_score = score
            best = e
    return best


class HighTemplarSkill(UnitSkill):
    name = "high_templar"
    unit_types = (UnitID.HIGHTEMPLAR,)

    def __init__(self) -> None:
        self._recent_storms: list[tuple[Point2, float]] = []
        self._cast_cd: dict[int, float] = {}

    def execute(self, ctx: SkillContext) -> None:
        units = list(ctx.units)
        if not units:
            return
        enemies = [e for e in ctx.enemies if not (e.is_cloaked and not e.is_revealed)]
        if not enemies:
            for u in units:
                if u.distance_to(ctx.target) > 5.0:
                    u.move(ctx.target)
            return

        bot = ctx.bot
        now = float(getattr(bot, "time", 0.0))

        # Prune expired storm records (Psi Storm lasts ~2.86s)
        self._recent_storms = [(pt, ts) for pt, ts in self._recent_storms if now - ts <= 3.1]

        # Combine active engine storm effects with recently issued storm orders
        active_storms: list[Point2] = [pt for pt, _ in self._recent_storms]
        state = getattr(bot, "state", None)
        for eff in getattr(state, "effects", ()):
            if eff.id == EffectId.PSISTORMPERSISTENT:
                for pos in eff.positions:
                    active_storms.append(pos)

        danger_zones = collect_danger_effects(bot)

        frontline = [
            a
            for a in ctx.allies
            if a.type_id not in (UnitID.HIGHTEMPLAR, UnitID.PROBE, UnitID.OBSERVER)
        ]
        enemy_cx = sum(e.position.x for e in enemies) / len(enemies)
        enemy_cy = sum(e.position.y for e in enemies) / len(enemies)
        enemy_center = Point2((enemy_cx, enemy_cy))

        shelter_pt = ctx.retreat_point
        if frontline:
            fcx = sum(a.position.x for a in frontline) / len(frontline)
            fcy = sum(a.position.y for a in frontline) / len(frontline)
            shelter_pt = Point2((fcx, fcy)).towards(enemy_center, -4.0)

        feedback_assigned: set[int] = set()
        min_storm_val = 1.4 if len(enemies) <= 4 else 2.2

        for u in units:
            # 0a. Never cancel an in-flight Psi Storm or Feedback cast order before it fires
            orders = getattr(u, "orders", ())
            if orders and orders[0].ability.id in (
                AbilityId.PSISTORM_PSISTORM,
                AbilityId.FEEDBACK_FEEDBACK,
            ):
                continue

            # 0b. Step out of active AoE danger zones (Corrosive Bile / enemy Psi Storm / Nuke)
            if danger_zones:
                dodge_pt = dodge_effect_point(bot, u, danger_zones, shelter_pt)
                if dodge_pt is not None:
                    u.move(dodge_pt)
                    continue

            threats = [
                e
                for e in enemies
                if e.can_attack and u.distance_to(e) <= effective_range(e, u) + 1.8
            ]
            energy = float(getattr(u, "energy", 0.0))
            ready_to_cast = now >= self._cast_cd.get(u.tag, 0.0)

            # 1. Retreat immediately if out of spell energy or critically wounded
            if threats and (energy < 50.0 or not ready_to_cast or u.health_percentage < 0.45):
                u.move(step_away_point(u, threats, distance=4.5, fallback=shelter_pt))
                continue

            # 2. Priority Feedback on lethal enemy spellcasters (Ghost, HT, Infestor, Viper, Raven)
            if energy >= 50.0 and ready_to_cast:
                lethal_fb = _pick_feedback_target(
                    u, enemies, feedback_assigned, lethal_only=True, min_energy=45.0
                )
                if lethal_fb is not None:
                    u(AbilityId.FEEDBACK_FEEDBACK, lethal_fb)
                    feedback_assigned.add(lethal_fb.tag)
                    self._cast_cd[u.tag] = now + 0.35
                    continue

            # 3. Non-stacking Psi Storm on highest-value enemy cluster
            if energy >= 75.0 and ready_to_cast:
                storm_pt = _pick_storm_point(u, enemies, active_storms, min_value=min_storm_val)
                if storm_pt is not None:
                    u(AbilityId.PSISTORM_PSISTORM, storm_pt)
                    active_storms.append(storm_pt)
                    self._recent_storms.append((storm_pt, now))
                    self._cast_cd[u.tag] = now + 0.4
                    continue

            # 4. Secondary Feedback on high-energy support casters (Medivacs, Oracles, Queens, etc.)
            if energy >= 50.0 and ready_to_cast:
                support_fb = _pick_feedback_target(
                    u,
                    enemies,
                    feedback_assigned,
                    lethal_only=False,
                    min_energy=45.0,
                    max_extra=0.4 if threats else 2.0,
                )
                if support_fb is not None:
                    u(AbilityId.FEEDBACK_FEEDBACK, support_fb)
                    feedback_assigned.add(support_fb.tag)
                    self._cast_cd[u.tag] = now + 0.35
                    continue

            # 5. Safe positioning: never dive for weak Psi Blast auto-attack; stay behind frontline
            if threats:
                u.move(step_away_point(u, threats, distance=4.5, fallback=shelter_pt))
            elif energy < 50.0:
                if u.distance_to(shelter_pt) > 2.0:
                    u.move(shelter_pt)
            else:
                # Approach gently to ~8.8 range of enemy center to get in Storm/Feedback range
                closest_e = min(enemies, key=lambda e: u.distance_to(e))
                if u.distance_to(closest_e) > STORM_CAST_RANGE + 0.5:
                    u.move(closest_e.position)
                elif u.distance_to(shelter_pt) > 3.5:
                    u.move(shelter_pt)
