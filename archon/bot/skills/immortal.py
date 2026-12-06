"""Isolated Immortal micro skill.

Core behaviors:
- Squad-level anti-overkill focus-fire on high-value armored ground units (Roaches, Marauders, Siege Tanks, Ultralisks).
- Stutter-step between shots using pathing-grid-safe weighted retreat to leverage range advantage vs shorter-range threats.
- Barrier-aware retreat: keep firing while Barrier absorbs damage; pull back shieldless damaged Immortals safely to drop aggro.
"""

import math

from sc2.ids.buff_id import BuffId
from sc2.ids.effect_id import EffectId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.position import Point2
from sc2.unit import Unit

from bot.skills.base import UnitSkill, can_shoot_target, effective_range
from bot.types import SkillContext

DANGER_EFFECT_RADIUS: dict[EffectId, float] = {
    EffectId.RAVAGERCORROSIVEBILECP: 2.0,
    EffectId.PSISTORMPERSISTENT: 2.2,
    EffectId.NUKEPERSISTENT: 8.5,
}

IMMORTAL_PRIORITY: dict[UnitID, float] = {
    UnitID.SIEGETANKSIEGED: 42.0,
    UnitID.SIEGETANK: 34.0,
    UnitID.ULTRALISK: 36.0,
    UnitID.THOR: 34.0,
    UnitID.COLOSSUS: 32.0,
    UnitID.IMMORTAL: 28.0,
    UnitID.ROACH: 26.0,
    UnitID.MARAUDER: 26.0,
    UnitID.RAVAGER: 22.0,
    UnitID.STALKER: 22.0,
    UnitID.LURKERMPBURROWED: 34.0,
}

_SEARCH_ANGLES_RAD: tuple[float, ...] = tuple(
    math.radians(deg) for deg in (0, 30, -30, 60, -60, 90, -90, 120, -120)
)


def _dodge_effect_point(bot, unit: Unit, danger_centers: list[Point2], fallback: Point2) -> Point2:
    vx, vy = 0.0, 0.0
    for c in danger_centers:
        dx = unit.position.x - c.x
        dy = unit.position.y - c.y
        d = math.hypot(dx, dy)
        if d < 0.05:
            dx = fallback.x - unit.position.x
            dy = fallback.y - unit.position.y
            d = max(0.05, math.hypot(dx, dy))
        vx += dx / d
        vy += dy / d
    mag = math.hypot(vx, vy)
    base_angle = math.atan2(vy / mag, vx / mag) if mag > 1e-4 else 0.0
    for dist_try in (2.8, 2.2, 3.6):
        for offset in _SEARCH_ANGLES_RAD:
            ang = base_angle + offset
            cand = Point2(
                (unit.position.x + dist_try * math.cos(ang), unit.position.y + dist_try * math.sin(ang))
            )
            if bot.in_pathing_grid(cand) and all(cand.distance_to(c) > 1.8 for c in danger_centers):
                return cand
    return fallback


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
        t_rng = effective_range(t, unit)
        margin = max(0.5, d - t_rng + 1.5)
        w = 1.0 / (margin * margin)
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
        best_pt: Point2 | None = None
        best_fb_dist = 1e9
        for idx, offset in enumerate(_SEARCH_ANGLES_RAD):
            ang = base_angle + offset
            cand = Point2(
                (unit.position.x + dist_try * math.cos(ang), unit.position.y + dist_try * math.sin(ang))
            )
            mid = Point2(
                (unit.position.x + 0.5 * dist_try * math.cos(ang), unit.position.y + 0.5 * dist_try * math.sin(ang))
            )
            if not (bot.in_pathing_grid(cand) and bot.in_pathing_grid(mid)):
                continue
            if idx == 0:
                return cand
            fb_dist = cand.distance_to(fallback)
            if fb_dist < best_fb_dist:
                best_fb_dist = fb_dist
                best_pt = cand
            if idx % 2 == 0 and best_pt is not None:
                return best_pt
        if best_pt is not None:
            return best_pt

    return fallback


def _estimate_shot_damage(immortal: Unit, enemy: Unit) -> float:
    """Estimate single-shot Immortal damage (20 base, 50 vs armored, including upgrades & armor)."""
    try:
        dmg = immortal.calculate_damage_vs_target(enemy, include_overkill_damage=True)[0]
        if dmg > 0:
            return float(dmg)
    except Exception:
        pass
    base = 20.0 + 2.0 * immortal.attack_upgrade_level
    if enemy.is_armored:
        base += 30.0 + 3.0 * immortal.attack_upgrade_level
    armor = enemy.shield_upgrade_level if enemy.shield > 0 else (enemy.armor + enemy.armor_upgrade_level)
    return max(1.0, base - armor)


class ImmortalSkill(UnitSkill):
    name = "immortal"
    unit_types = (UnitID.IMMORTAL,)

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
        game_step = float(getattr(getattr(bot, "client", None), "game_step", 4))
        ready_cd = game_step + 1.5

        # Collect active ground-splash danger zones (Corrosive Bile, Psi Storm, Nuke)
        danger_effects: list[tuple[Point2, float]] = []
        state = getattr(bot, "state", None)
        for eff in getattr(state, "effects", ()) or ():
            rad = DANGER_EFFECT_RADIUS.get(eff.id)
            if rad is not None:
                for pos in eff.positions:
                    danger_effects.append((Point2((pos.x, pos.y)), rad))

        # Track damage taken per Immortal for Barrier-aware aggro drop
        live_tags = {u.tag for u in units}
        for store in (self._prev_ehp, self._last_hit_at):
            for tag in list(store.keys()):
                if tag not in live_tags:
                    del store[tag]
        for u in units:
            cur_ehp = float(u.health + u.shield)
            prev_ehp = self._prev_ehp.get(u.tag, cur_ehp)
            if prev_ehp - cur_ehp >= 3.0:
                self._last_hit_at[u.tag] = now
            self._prev_ehp[u.tag] = cur_ehp

        squad_center = Point2(
            (sum(u.position.x for u in units) / len(units), sum(u.position.y for u in units) / len(units))
        )
        sample_u = units[0]
        dmg_cache: dict[int, float] = {e.tag: _estimate_shot_damage(sample_u, e) for e in ground_enemies}
        assigned_damage: dict[int, float] = {}

        # Process ready-to-fire Immortals first so 50-dmg anti-overkill assignment is exact
        units_sorted = sorted(units, key=lambda s: (s.weapon_cooldown > ready_cd, s.weapon_cooldown, s.tag))

        for u in units_sorted:
            # 0. Immediately sidestep Corrosive Biles / Psi Storms
            if danger_effects:
                hitting = [pos for pos, rad in danger_effects if u.position.distance_to(pos) <= rad]
                if hitting:
                    u.move(_dodge_effect_point(bot, u, hitting, ctx.retreat_point))
                    continue

            nearby = [e for e in ground_enemies if u.distance_to(e) <= 13.0]
            if not nearby:
                closest_e = min(ground_enemies, key=lambda e: u.distance_to(e))
                u.attack(closest_e.position)
                continue

            shield_frac = u.shield / max(1.0, u.shield_max)
            hp_frac = u.health / max(1.0, u.health_max)
            barrier_active = u.has_buff(BuffId.IMMORTALOVERLOAD)
            recently_hit = (now - self._last_hit_at.get(u.tag, -10.0)) <= 0.70

            danger_threats = [e for e in nearby if u.distance_to(e) <= effective_range(e, u) + 1.5]

            # Barrier-aware critical pull-back: never flee while Barrier is active; once Barrier
            # is spent and shields are gone under focus fire, pull back so healthy allies take aggro.
            if len(units) > 1 and danger_threats and not barrier_active:
                if shield_frac < 0.05 and hp_frac < 0.55 and recently_hit:
                    pt = _safe_retreat_point(bot, u, danger_threats, distance=4.2, fallback=ctx.retreat_point)
                    u.move(pt)
                    continue
                if shield_frac < 0.22 and hp_frac < 0.85 and recently_hit and u.weapon_cooldown > ready_cd:
                    pt = _safe_retreat_point(bot, u, danger_threats, distance=3.4, fallback=ctx.retreat_point)
                    u.move(pt)
                    continue

            target = self._pick_squad_target(u, nearby, squad_center, dmg_cache, assigned_damage)
            if target is None:
                closest_e = min(nearby, key=lambda e: u.distance_to(e))
                u.attack(closest_e)
                continue

            dist = u.distance_to(target)
            rng = effective_range(u, target)

            if u.weapon_cooldown <= ready_cd:
                u.attack(target)
                if dist <= rng + 0.35:
                    assigned_damage[target.tag] = assigned_damage.get(target.tag, 0.0) + dmg_cache[target.tag]
                continue

            # Weapon on cooldown: kite shorter-range threats (e.g. Roaches) or pull back if shieldless
            shorter_close = [
                e for e in nearby
                if effective_range(e, u) < effective_range(u, e) - 0.5
                and u.distance_to(e) < effective_range(u, e) - 0.55
            ]
            if shorter_close:
                pt = _safe_retreat_point(bot, u, shorter_close, distance=2.6, fallback=ctx.retreat_point)
                u.move(pt)
            elif not barrier_active and shield_frac < 0.20 and danger_threats and len(units) > 1:
                pt = _safe_retreat_point(bot, u, danger_threats, distance=2.8, fallback=ctx.retreat_point)
                u.move(pt)
            elif dist > rng - 0.2:
                u.move(target.position)
            else:
                u.attack(target)

    @staticmethod
    def _pick_squad_target(
        unit: Unit,
        nearby: list[Unit],
        squad_center: Point2,
        dmg_cache: dict[int, float],
        assigned_damage: dict[int, float],
    ) -> Unit | None:
        best: Unit | None = None
        best_score = -1e9

        for e in nearby:
            dist = unit.distance_to(e)
            rng = effective_range(unit, e)
            if dist > rng + 4.5:
                continue

            hp_max = max(1.0, float(e.health_max + e.shield_max))
            cur_hp = float(e.health + e.shield)
            rem_hp = cur_hp - assigned_damage.get(e.tag, 0.0)

            # Prevent wasting 50-damage Immortal shots on already-lethal targets
            overkill_penalty = -300.0 if rem_hp <= 0.0 else 0.0
            range_score = 60.0 if dist <= rng + 0.15 else -12.0 * (dist - rng)

            hp_frac = max(0.0, rem_hp) / hp_max
            low_hp_score = 52.0 * (1.0 - hp_frac)
            focus_lock_bonus = 18.0 if (0.0 < rem_hp < hp_max - 1.0) else 0.0
            finish_kill_bonus = 16.0 if (0.0 < rem_hp <= dmg_cache[e.tag]) else 0.0

            type_bonus = IMMORTAL_PRIORITY.get(e.type_id, 0.0)
            tag_bonus = 24.0 if e.is_armored else 0.0
            dist_penalty = -1.1 * squad_center.distance_to(e) - 0.4 * dist

            score = (
                overkill_penalty
                + range_score
                + low_hp_score
                + focus_lock_bonus
                + finish_kill_bonus
                + type_bonus
                + tag_bonus
                + dist_penalty
            )
            if score > best_score:
                best_score = score
                best = e

        return best

