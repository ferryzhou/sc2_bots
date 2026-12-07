"""Frozen UnitSkill interface and stateless combat helpers.

Every unit skill lives in its own file under archon/bot/skills/<unit>.py,
implements UnitSkill.execute(ctx: SkillContext), and ONLY issues actions to
ctx.units. It must never mutate macro or strategy state.
"""

from abc import ABC, abstractmethod
import math
from typing import Iterable

from sc2.ids.effect_id import EffectId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.position import Point2
from sc2.unit import Unit

from bot.types import SkillContext

DANGER_EFFECT_RADIUS: dict[EffectId, float] = {
    EffectId.RAVAGERCORROSIVEBILECP: 0.95,
    EffectId.PSISTORMPERSISTENT: 1.85,
    EffectId.NUKEPERSISTENT: 8.5,
}

_DODGE_ANGLES_RAD: tuple[float, ...] = tuple(
    math.radians(deg) for deg in (0, 30, -30, 60, -60, 90, -90, 120, -120)
)


def collect_danger_effects(bot) -> list[tuple[Point2, float]]:
    """Collect active AoE danger zones (Corrosive Bile, Psi Storm, Nuke) as (position, radius) pairs."""
    zones: list[tuple[Point2, float]] = []
    state = getattr(bot, "state", None)
    for eff in getattr(state, "effects", ()):
        radius = DANGER_EFFECT_RADIUS.get(eff.id)
        if radius is not None:
            for pos in eff.positions:
                zones.append((pos, radius))
    return zones


def dodge_effect_point(
    bot,
    unit: Unit,
    danger_zones: list[tuple[Point2, float]],
    fallback: Point2,
) -> Point2 | None:
    """Return a safe pathable point outside active AoE danger zones, or None if unit is already safe."""
    if not danger_zones:
        return None
    u_rad = float(getattr(unit, "radius", 0.625))
    hit_zones = [(pos, r) for pos, r in danger_zones if unit.distance_to(pos) <= r + u_rad]
    if not hit_zones:
        return None

    vx, vy = 0.0, 0.0
    for pos, _ in hit_zones:
        dx = unit.position.x - pos.x
        dy = unit.position.y - pos.y
        d = math.hypot(dx, dy)
        if d < 0.05:
            dx = fallback.x - unit.position.x
            dy = fallback.y - unit.position.y
            d = max(0.05, math.hypot(dx, dy))
        vx += dx / d
        vy += dy / d

    mag = math.hypot(vx, vy)
    base_angle = math.atan2(vy / mag, vx / mag) if mag > 1e-4 else 0.0
    for dist_try in (1.9, 1.5, 2.6):
        for offset in _DODGE_ANGLES_RAD:
            ang = base_angle + offset
            cand = Point2(
                (unit.position.x + dist_try * math.cos(ang), unit.position.y + dist_try * math.sin(ang))
            )
            if bot.in_pathing_grid(cand) and all(
                cand.distance_to(pos) > r + u_rad + 0.1 for pos, r in danger_zones
            ):
                return cand
    return fallback


class UnitSkill(ABC):
    """Isolated per-unit-type micro skill."""

    name: str = ""
    unit_types: tuple[UnitID, ...] = ()

    @abstractmethod
    def execute(self, ctx: SkillContext) -> None:
        """Issue micro commands for ctx.units using only read-only ctx."""


def step_away_point(unit: Unit, threats: Iterable[Unit], distance: float = 3.5, fallback: Point2 | None = None) -> Point2:
    """Compute a retreat point directly away from the weighted centroid of threats."""
    threat_list = list(threats)
    if not threat_list:
        return fallback or unit.position
    cx = sum(t.position.x for t in threat_list) / len(threat_list)
    cy = sum(t.position.y for t in threat_list) / len(threat_list)
    center = Point2((cx, cy))
    if unit.position.distance_to(center) < 0.1:
        return fallback or unit.position
    return unit.position.towards(center, -distance)


BEAM_BOTH_RANGE: dict[UnitID, float] = {
    UnitID.VOIDRAY: 6.0,
    UnitID.CARRIER: 8.0,
}
BEAM_GROUND_RANGE: dict[UnitID, float] = {
    UnitID.ORACLE: 4.0,
}


def can_shoot_target(unit: Unit, enemy: Unit) -> bool:
    if enemy.is_cloaked and not enemy.is_revealed:
        return False
    if unit.type_id in BEAM_BOTH_RANGE:
        return True
    if unit.type_id in BEAM_GROUND_RANGE:
        return not enemy.is_flying
    if enemy.is_flying:
        return unit.can_attack_air
    return unit.can_attack_ground


def effective_range(unit: Unit, enemy: Unit) -> float:
    if unit.type_id in BEAM_BOTH_RANGE:
        base = BEAM_BOTH_RANGE[unit.type_id]
    elif unit.type_id in BEAM_GROUND_RANGE:
        base = BEAM_GROUND_RANGE[unit.type_id]
    else:
        base = unit.air_range if enemy.is_flying else unit.ground_range
    return base + unit.radius + enemy.radius


def pick_best_target(
    unit: Unit,
    enemies: Iterable[Unit],
    priority_bonus: dict[UnitID, float] | None = None,
    prefer_armored: bool = False,
    prefer_light: bool = False,
    max_extra_range: float = 2.0,
) -> Unit | None:
    """Select the highest-value reachable target (focus-firing injured enemies)."""
    best: Unit | None = None
    best_score = -1e9
    bonuses = priority_bonus or {}

    for e in enemies:
        if not can_shoot_target(unit, e):
            continue
        dist = unit.distance_to(e)
        rng = effective_range(unit, e)
        if dist > rng + max_extra_range:
            continue

        hp_max = max(1.0, e.health_max + e.shield_max)
        hp_frac = (e.health + e.shield) / hp_max
        in_range_bonus = 40.0 if dist <= rng + 0.1 else -8.0 * (dist - rng)
        low_hp_bonus = 35.0 * (1.0 - hp_frac)
        type_bonus = bonuses.get(e.type_id, 0.0)
        tag_bonus = 0.0
        if prefer_armored and e.is_armored:
            tag_bonus += 22.0
        if prefer_light and e.is_light:
            tag_bonus += 22.0

        score = in_range_bonus + low_hp_bonus + type_bonus + tag_bonus - 1.5 * dist
        if score > best_score:
            best_score = score
            best = e

    return best
