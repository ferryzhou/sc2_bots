"""Isolated Zealot micro skill.

Core behaviors:
- Charge immediately into enemy lines without pre-engagement move delays.
- Prioritize Siege Tanks strongly so Zealots jump on tanks first (forcing splash & shutting down siege DPS).
- Spread melee assignments across enemies by unit radius to eliminate body-blocking and maximize surround DPS.
- Pull back critically wounded Zealots taking fire when healthy allies are engaged so enemies switch aggro.
- Never issue move commands in melee range that cancel the Zealot's 2-hit Psi Blades swing.
"""

import math

from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.position import Point2
from sc2.unit import Unit

from bot.skills.base import UnitSkill, can_shoot_target, effective_range
from bot.types import SkillContext

ZEALOT_PRIORITY: dict[UnitID, float] = {
    UnitID.SIEGETANKSIEGED: 78.0,
    UnitID.SIEGETANK: 64.0,
    UnitID.IMMORTAL: 28.0,
    UnitID.COLOSSUS: 26.0,
    UnitID.MARAUDER: 20.0,
    UnitID.MARINE: 20.0,
    UnitID.STALKER: 18.0,
    UnitID.HYDRALISK: 26.0,
    UnitID.LURKERMPBURROWED: 32.0,
    UnitID.BANELING: -25.0,  # let ranged units snipe banelings first
}

_SEARCH_ANGLES_RAD: tuple[float, ...] = tuple(
    math.radians(deg) for deg in (0, 30, -30, 60, -60, 90, -90, 120, -120)
)


def _melee_slot_capacity(enemy: Unit) -> int:
    """Estimate how many Zealots can swing at this enemy simultaneously without body-blocking."""
    if enemy.type_id in (UnitID.SIEGETANKSIEGED, UnitID.SIEGETANK, UnitID.THOR, UnitID.ULTRALISK, UnitID.COLOSSUS):
        return 3
    if enemy.radius >= 0.7:
        return 3
    if enemy.radius >= 0.5:
        return 2
    return 1


def _safe_retreat_point(
    bot,
    unit: Unit,
    threats: list[Unit],
    distance: float,
    fallback: Point2,
) -> Point2:
    """Compute a pathable retreat point weighted away from closest threats."""
    if not threats:
        return fallback

    vx = 0.0
    vy = 0.0
    for t in threats:
        dx = unit.position.x - t.position.x
        dy = unit.position.y - t.position.y
        d = math.hypot(dx, dy)
        if d < 0.05:
            continue
        w = 1.0 / max(0.5, d * d)
        vx += (dx / d) * w
        vy += (dy / d) * w

    mag = math.hypot(vx, vy)
    if mag < 1e-4:
        dx = fallback.x - unit.position.x
        dy = fallback.y - unit.position.y
        mag = math.hypot(dx, dy)
        if mag < 1e-4:
            return fallback
        ux, uy = dx / mag, dy / mag
    else:
        ux, uy = vx / mag, vy / mag

    base_angle = math.atan2(uy, ux)
    for dist_try in (distance, distance * 0.65):
        for offset in _SEARCH_ANGLES_RAD:
            ang = base_angle + offset
            cand = Point2(
                (unit.position.x + dist_try * math.cos(ang), unit.position.y + dist_try * math.sin(ang))
            )
            if bot.in_pathing_grid(cand):
                return cand
    return fallback


class ZealotSkill(UnitSkill):
    name = "zealot"
    unit_types = (UnitID.ZEALOT,)

    def __init__(self) -> None:
        self._prev_ehp: dict[int, float] = {}
        self._last_hit_at: dict[int, float] = {}

    def execute(self, ctx: SkillContext) -> None:
        units = list(ctx.units)
        if not units:
            return
        ground_enemies = [e for e in ctx.enemies if not e.is_flying and can_shoot_target(units[0], e)]
        if not ground_enemies:
            for u in units:
                if u.distance_to(ctx.target) > 4.0:
                    u.attack(ctx.target)
            return

        bot = ctx.bot
        now = bot.time

        # Update Zealot damage tracking
        live_tags = {u.tag for u in units}
        for store in (self._prev_ehp, self._last_hit_at):
            for tag in list(store.keys()):
                if tag not in live_tags:
                    del store[tag]
        for u in units:
            cur_ehp = float(u.health + u.shield)
            prev_ehp = self._prev_ehp.get(u.tag, cur_ehp)
            if prev_ehp - cur_ehp >= 2.0:
                self._last_hit_at[u.tag] = now
            self._prev_ehp[u.tag] = cur_ehp

        has_ranged_allies = any(
            a.type_id not in (UnitID.ZEALOT, UnitID.PROBE, UnitID.OBSERVER) for a in ctx.allies
        )
        healthy_zealots = sum(1 for u in units if (u.health + u.shield) >= 70.0)

        # Sort closest-to-enemy Zealots first so frontline units claim natural adjacent targets
        # and trailing Zealots fan out to unoccupied flanking targets without body-blocking.
        units_sorted = sorted(units, key=lambda u: (min(u.distance_to(e) for e in ground_enemies), u.tag))
        assigned_count: dict[int, int] = {}

        for u in units_sorted:
            nearby = [e for e in ground_enemies if u.distance_to(e) <= 15.0]
            if not nearby:
                closest_e = min(ground_enemies, key=lambda e: u.distance_to(e))
                u.attack(closest_e.position)
                continue

            # Pull back critically low Zealot taking fire when healthier Zealots are alive to tank
            # (only if not already swinging in melee range, where turning around forfeits DPS for free hits).
            recently_hit = (now - self._last_hit_at.get(u.tag, -10.0)) <= 0.65
            in_melee = any(u.distance_to(e) <= effective_range(u, e) + 0.5 for e in nearby)
            if (
                not in_melee
                and healthy_zealots >= 2
                and u.shield <= 5.0
                and u.health <= 45.0
                and (recently_hit or u.health <= 30.0)
            ):
                shooters = [e for e in nearby if u.distance_to(e) <= effective_range(e, u) + 1.8]
                if shooters:
                    pt = _safe_retreat_point(bot, u, shooters, distance=4.5, fallback=ctx.retreat_point)
                    u.move(pt)
                    continue

            target = self._pick_surround_target(u, nearby, assigned_count, has_ranged_allies)
            if target is None:
                u.attack(ctx.target)
                continue

            assigned_count[target.tag] = assigned_count.get(target.tag, 0) + 1
            # Always issue attack(target) so Charge triggers cleanly and the 2-hit Psi Blades swing is never canceled
            u.attack(target)

    @staticmethod
    def _pick_surround_target(
        unit: Unit,
        nearby: list[Unit],
        assigned_count: dict[int, int],
        has_ranged_allies: bool,
    ) -> Unit | None:
        best: Unit | None = None
        best_score = -1e9

        for e in nearby:
            dist = unit.distance_to(e)
            rng = effective_range(unit, e)
            cap = _melee_slot_capacity(e)
            cur_assigned = assigned_count.get(e.tag, 0)

            # Spread Zealots across enemies without forcing long cross-path detours
            if cur_assigned >= cap:
                slot_penalty = -28.0 * (cur_assigned - cap + 1)
            else:
                slot_penalty = 0.0

            # Strong bonus to keep swinging at an enemy already in melee reach
            in_range_bonus = 36.0 if dist <= rng + 0.35 else 0.0
            hp_max = max(1.0, float(e.health_max + e.shield_max))
            hp_frac = float(e.health + e.shield) / hp_max
            low_hp_bonus = 24.0 * (1.0 - hp_frac) if cur_assigned == 0 else 5.0 * (1.0 - hp_frac)

            type_bonus = ZEALOT_PRIORITY.get(e.type_id, 0.0)
            if e.type_id == UnitID.BANELING and has_ranged_allies:
                type_bonus -= 20.0

            # Distance penalty keeps each Zealot on its own side of the concave
            score = in_range_bonus + low_hp_bonus + type_bonus + slot_penalty - 3.6 * dist
            if score > best_score:
                best_score = score
                best = e

        return best



