"""Isolated Zealot micro skill.

Core behaviors:
- Charge immediately into enemy lines without pre-engagement move delays.
- Prioritize Siege Tanks strongly so Zealots jump on tanks first (forcing splash & shutting down siege DPS).
- Spread melee assignments across enemies by unit radius and spatial anti-Baneling clustering
  to eliminate body-blocking, avoid multi-Zealot Baneling splash, and maximize surround DPS.
- Shared per-tick anti-overkill ledger (`get_tick_damage_ledger`) strictly write-gated on melee swing.
- Pull back critically wounded Zealots taking fire when healthy allies are engaged, and dodge
  AoE danger zones (Biles/Storms/Nukes/Novas) when not mid-swing.
- Never issue move commands in melee range that cancel the Zealot's 2-hit Psi Blades swing.
"""

from sc2.ids.effect_id import EffectId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.unit import Unit

from bot.skills.base import (
    DANGER_EFFECT_RADIUS,
    DamageTracker,
    UnitSkill,
    can_shoot_target,
    collect_danger_effects,
    dodge_effect_point,
    effective_range,
    estimate_unit_damage,
    get_tick_damage_ledger,
    record_assigned_damage,
    safe_retreat_point,
)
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


def _melee_slot_capacity(enemy: Unit) -> int:
    """Estimate how many Zealots can swing at this enemy simultaneously without body-blocking."""
    if enemy.type_id in (UnitID.SIEGETANKSIEGED, UnitID.SIEGETANK, UnitID.THOR, UnitID.ULTRALISK, UnitID.COLOSSUS):
        return 3
    rad = float(getattr(enemy, "radius", 0.5))
    if rad >= 0.7:
        return 3
    if rad >= 0.5:
        return 2
    return 1


class ZealotSkill(UnitSkill):
    name = "zealot"
    unit_types = (UnitID.ZEALOT,)

    def __init__(self) -> None:
        self._dmg_tracker = DamageTracker()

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
        now = float(getattr(bot, "time", 0.0))
        game_step = float(getattr(getattr(bot, "client", None), "game_step", 4))
        ready_cd = game_step + 2.0

        self._dmg_tracker.update(units, now, min_delta=2.0, ttl=5.0)
        danger_zones = collect_danger_effects(bot, ctx.enemies, include_novas=True)
        # Never make charging Zealots flee friendly High Templar Psi Storms
        if danger_zones and any(a.type_id == UnitID.HIGHTEMPLAR for a in ctx.allies):
            storm_positions = set()
            state = getattr(bot, "state", None)
            for eff in getattr(state, "effects", ()) or ():
                if eff.id == EffectId.PSISTORMPERSISTENT:
                    for pos in eff.positions:
                        storm_positions.add((round(pos.x, 2), round(pos.y, 2)))
            if storm_positions:
                storm_rad = DANGER_EFFECT_RADIUS[EffectId.PSISTORMPERSISTENT]
                danger_zones = [
                    (pos, rad)
                    for pos, rad in danger_zones
                    if not (
                        abs(rad - storm_rad) < 1e-6
                        and (round(pos.x, 2), round(pos.y, 2)) in storm_positions
                    )
                ]
        ledger = get_tick_damage_ledger(bot)

        has_ranged_allies = any(
            a.type_id
            not in (
                UnitID.ZEALOT,
                UnitID.DARKTEMPLAR,
                UnitID.PROBE,
                UnitID.OBSERVER,
                UnitID.HIGHTEMPLAR,
                UnitID.WARPPRISM,
                UnitID.WARPPRISMPHASING,
                UnitID.DISRUPTOR,
                UnitID.DISRUPTORPHASED,
            )
            for a in ctx.allies
        )
        healthy_zealots = sum(1 for u in units if (u.health + u.shield) >= 70.0)

        # Sort closest-to-enemy Zealots first so frontline units claim natural adjacent targets
        # and trailing Zealots fan out to unoccupied flanking targets without body-blocking.
        units_sorted = sorted(
            units,
            key=lambda u: (min(u.distance_to(e) for e in ground_enemies), u.tag),
        )
        assigned_count: dict[int, int] = {}

        for u in units_sorted:
            nearby = [e for e in ground_enemies if u.distance_to(e) <= 15.0]
            if not nearby:
                closest_e = min(ground_enemies, key=lambda e: u.distance_to(e))
                u.attack(closest_e.position)
                continue

            w_cd = float(getattr(u, "weapon_cooldown", 0.0))
            in_melee = any(u.distance_to(e) <= effective_range(u, e) + 0.5 for e in nearby)

            # Dodge AoE danger zones (Biles/Storms/Nukes/Novas) when not mid-swing in melee
            if danger_zones and (w_cd > ready_cd or not in_melee):
                dodge_pt = dodge_effect_point(bot, u, danger_zones, ctx.retreat_point)
                if dodge_pt is not None:
                    u.move(dodge_pt)
                    continue

            # Pull back critically low Zealot taking fire when healthier Zealots are alive to tank
            # (only if not already swinging in melee range, where turning around forfeits DPS for free hits).
            recently_hit = self._dmg_tracker.recently_hit(u.tag, now, window=0.65)
            if (
                not in_melee
                and healthy_zealots >= 2
                and u.shield <= 5.0
                and u.health <= 45.0
                and (recently_hit or u.health <= 30.0)
            ):
                shooters = [e for e in nearby if u.distance_to(e) <= effective_range(e, u) + 1.8]
                if shooters:
                    pt = safe_retreat_point(bot, u, shooters, distance=4.5, fallback=ctx.retreat_point)
                    u.move(pt)
                    continue

            target = self._pick_surround_target(
                u,
                nearby,
                assigned_count,
                ledger,
                has_ranged_allies,
            )
            if target is None:
                u.attack(ctx.target)
                continue

            assigned_count[target.tag] = assigned_count.get(target.tag, 0) + 1
            # Always issue attack(target) so Charge triggers cleanly and the 2-hit Psi Blades swing is never canceled
            u.attack(target)

            rng = effective_range(u, target)
            if w_cd <= ready_cd and u.distance_to(target) <= rng + 0.35:
                record_assigned_damage(ledger, target.tag, estimate_unit_damage(u, target))

    @staticmethod
    def _pick_surround_target(
        unit: Unit,
        nearby: list[Unit],
        assigned_count: dict[int, int],
        ledger: dict[int, float],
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
            slot_penalty = -28.0 * (cur_assigned - cap + 1) if cur_assigned >= cap else 0.0

            # Overkill avoidance only for immediate melee swings (never push charging Zealots past frontline)
            hp_max = max(1.0, float(e.health_max + e.shield_max))
            cur_hp = float(e.health + e.shield)
            rem_hp = cur_hp - ledger.get(e.tag, 0.0)
            overkill_penalty = -18.0 if (rem_hp <= 0.0 and dist <= rng + 0.6) else 0.0

            # Strong bonus to keep swinging at an enemy already in melee reach
            in_range_bonus = 36.0 if dist <= rng + 0.35 else 0.0
            hp_frac = max(0.0, rem_hp) / hp_max
            low_hp_bonus = 24.0 * (1.0 - hp_frac) if cur_assigned == 0 else 5.0 * (1.0 - hp_frac)

            type_bonus = ZEALOT_PRIORITY.get(e.type_id, 0.0)
            if e.type_id == UnitID.BANELING and has_ranged_allies:
                type_bonus -= 20.0

            # Distance penalty keeps each Zealot on its own side of the concave
            score = (
                overkill_penalty
                + in_range_bonus
                + low_hp_bonus
                + type_bonus
                + slot_penalty
                - 3.6 * dist
            )
            if score > best_score:
                best_score = score
                best = e

        return best
