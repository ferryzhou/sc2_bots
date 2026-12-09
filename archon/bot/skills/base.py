"""Frozen UnitSkill interface and stateless combat helpers.

Every unit skill lives in its own file under archon/bot/skills/<unit>.py,
implements UnitSkill.execute(ctx: SkillContext), and ONLY issues actions to
ctx.units. It must never mutate macro or strategy state.
"""

from abc import ABC, abstractmethod
import math
from typing import Iterable

from sc2.ids.buff_id import BuffId
from sc2.ids.effect_id import EffectId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.ids.upgrade_id import UpgradeId
from sc2.position import Point2
from sc2.unit import Unit

from bot.types import SkillContext

DANGER_EFFECT_RADIUS: dict[EffectId, float] = {
    EffectId.RAVAGERCORROSIVEBILECP: 1.25,
    EffectId.PSISTORMPERSISTENT: 1.85,
    EffectId.NUKEPERSISTENT: 8.5,
}

DISRUPTOR_NOVA_RADIUS = 1.75

_DODGE_ANGLES_RAD: tuple[float, ...] = tuple(
    math.radians(deg) for deg in (0, 30, -30, 60, -60, 90, -90, 120, -120)
)
_EXTENDED_RETREAT_ANGLES_RAD: tuple[float, ...] = (
    *_DODGE_ANGLES_RAD,
    math.radians(150),
    math.radians(-150),
)


def _get_playable_area(bot):
    game_info = getattr(bot, "game_info", None)
    pa = getattr(game_info, "playable_area", None)
    if pa is None:
        return None
    try:
        if not (pa.right > pa.x + 1.0 and pa.top > pa.y + 1.0):
            return None
        return pa
    except (AttributeError, TypeError):
        return None


def _in_playable_area(pa, point: Point2, margin: float = 0.0) -> bool:
    if pa is None:
        return True
    try:
        return (
            pa.x + margin <= point.x < pa.right - margin
            and pa.y + margin <= point.y < pa.top - margin
        )
    except (TypeError, AttributeError):
        return True


def is_pathable_or_flyable(bot, unit_or_flying, point: Point2) -> bool:
    """Return True if point is inside playable_area (when known) and pathable for ground units."""
    pa = _get_playable_area(bot)
    if pa is not None and not _in_playable_area(pa, point):
        return False

    is_flying = (
        bool(unit_or_flying)
        if isinstance(unit_or_flying, bool)
        else bool(getattr(unit_or_flying, "is_flying", False))
    )
    if is_flying:
        return True

    in_pg = getattr(bot, "in_pathing_grid", None)
    if not callable(in_pg):
        return True
    try:
        return bool(in_pg(point))
    except (AssertionError, IndexError, ValueError, AttributeError):
        return False


def collect_danger_effects(
    bot,
    enemies: Iterable[Unit] | None = None,
    *,
    include_novas: bool = False,
) -> list[tuple[Point2, float]]:
    """Collect active AoE danger zones (Corrosive Bile, Psi Storm, Nuke, optional Novas) as (position, radius) pairs."""
    zones: list[tuple[Point2, float]] = []
    state = getattr(bot, "state", None)
    for eff in getattr(state, "effects", ()) or ():
        radius = DANGER_EFFECT_RADIUS.get(eff.id)
        if radius is not None:
            for pos in eff.positions:
                zones.append((pos, radius))
    if include_novas and enemies is not None:
        for e in enemies:
            if getattr(e, "type_id", None) == UnitID.DISRUPTORPHASED:
                zones.append((e.position, DISRUPTOR_NOVA_RADIUS))
    return zones


def dodge_effect_point(
    bot,
    unit: Unit,
    danger_zones: list[tuple[Point2, float]],
    fallback: Point2,
) -> Point2 | None:
    """Return a safe pathable/flyable point outside active AoE danger zones, or None if unit is already safe."""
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
    for dist_try in (1.9, 1.5, 2.6, 3.2):
        for offset in _DODGE_ANGLES_RAD:
            ang = base_angle + offset
            cand = Point2(
                (unit.position.x + dist_try * math.cos(ang), unit.position.y + dist_try * math.sin(ang))
            )
            if is_pathable_or_flyable(bot, unit, cand) and all(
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


def step_away_point(
    unit: Unit,
    threats: Iterable[Unit],
    distance: float = 3.5,
    fallback: Point2 | None = None,
) -> Point2:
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


def safe_retreat_point(
    bot,
    unit: Unit,
    threats: Iterable[Unit],
    distance: float,
    fallback: Point2,
    *,
    shelter_bias: Point2 | None = None,
    check_midpoint: bool = True,
    tangent_bias: bool = True,
) -> Point2:
    """Compute a pathable/playable retreat point using threat-range inverse-square repulsion.

    Supports optional shelter blending, midpoint pathability validation, and playable-area
    edge tangential fallback so neither ground units nor flyers pin themselves into corners.
    """
    threat_list = list(threats)
    if not threat_list:
        return fallback

    vx = 0.0
    vy = 0.0
    tx_sum = 0.0
    ty_sum = 0.0
    for t in threat_list:
        tx_sum += t.position.x
        ty_sum += t.position.y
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

    threat_center = Point2((tx_sum / len(threat_list), ty_sum / len(threat_list)))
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

    if shelter_bias is not None and shelter_bias.distance_to(threat_center) > unit.position.distance_to(threat_center):
        sdx = shelter_bias.x - unit.position.x
        sdy = shelter_bias.y - unit.position.y
        smag = math.hypot(sdx, sdy)
        if smag > 0.5:
            bx = ux * 0.78 + (sdx / smag) * 0.22
            by = uy * 0.78 + (sdy / smag) * 0.22
            bmag = math.hypot(bx, by)
            if bmag > 1e-4:
                ux, uy = bx / bmag, by / bmag

    pa = _get_playable_area(bot)
    pa_center = None
    if pa is not None:
        pa_center = getattr(pa, "center", None)
        if pa_center is None:
            try:
                pa_center = Point2(((pa.x + pa.right) * 0.5, (pa.y + pa.top) * 0.5))
            except (TypeError, AttributeError):
                pa_center = None
    is_flying = bool(getattr(unit, "is_flying", False))

    def _valid(cand: Point2, dist_try: float, ang: float) -> bool:
        if not is_pathable_or_flyable(bot, unit, cand):
            return False
        if check_midpoint and not is_flying:
            mid = Point2(
                (
                    unit.position.x + 0.5 * dist_try * math.cos(ang),
                    unit.position.y + 0.5 * dist_try * math.sin(ang),
                )
            )
            if not is_pathable_or_flyable(bot, unit, mid):
                return False
        return True

    # If straight-back pushes into a playable_area edge and tangent_bias is enabled,
    # compute an edge-tangential hint toward map center / fallback to avoid corner pinning.
    base_angle = math.atan2(uy, ux)
    straight_cand = Point2((unit.position.x + distance * ux, unit.position.y + distance * uy))
    edge_blocked = pa is not None and not _in_playable_area(pa, straight_cand, margin=0.25)

    for dist_try in (distance, distance * 0.65):
        best_pt: Point2 | None = None
        best_score = -1e9
        for idx, offset in enumerate(_DODGE_ANGLES_RAD):
            ang = base_angle + offset
            cand = Point2(
                (unit.position.x + dist_try * math.cos(ang), unit.position.y + dist_try * math.sin(ang))
            )
            if not _valid(cand, dist_try, ang):
                continue
            if idx == 0 and not edge_blocked:
                return cand
            # Score angled candidates: prefer staying away from threats and near fallback/map_center
            t_dist = cand.distance_to(threat_center)
            fb_dist = cand.distance_to(fallback)
            score = t_dist - 0.35 * fb_dist
            if pa_center is not None and edge_blocked:
                score -= 0.15 * cand.distance_to(pa_center)
            if score > best_score:
                best_score = score
                best_pt = cand
            if not edge_blocked and idx % 2 == 0 and best_pt is not None:
                return best_pt

        if best_pt is not None:
            return best_pt

        # Extended angles (+-150 deg) and explicit boundary tangents for sharp corners
        if tangent_bias:
            tangent_cands: list[Point2] = []
            for offset in _EXTENDED_RETREAT_ANGLES_RAD[len(_DODGE_ANGLES_RAD):]:
                ang = base_angle + offset
                cand = Point2(
                    (unit.position.x + dist_try * math.cos(ang), unit.position.y + dist_try * math.sin(ang))
                )
                if _valid(cand, dist_try, ang):
                    tangent_cands.append(cand)
            if pa is not None:
                for tx, ty in ((1.0, 0.0), (-1.0, 0.0), (0.0, 1.0), (0.0, -1.0)):
                    tang = math.atan2(ty, tx)
                    cand = Point2((unit.position.x + dist_try * tx, unit.position.y + dist_try * ty))
                    if _valid(cand, dist_try, tang):
                        tangent_cands.append(cand)
            if tangent_cands:
                return max(
                    tangent_cands,
                    key=lambda c: c.distance_to(threat_center) - 0.25 * c.distance_to(fallback),
                )

    if pa is not None and not _in_playable_area(pa, fallback):
        cx = min(max(pa.x + 0.5, unit.position.x + distance * ux), pa.right - 0.5)
        cy = min(max(pa.y + 0.5, unit.position.y + distance * uy), pa.top - 0.5)
        return Point2((cx, cy))
    return fallback


BEAM_BOTH_RANGE: dict[UnitID, float] = {
    UnitID.VOIDRAY: 6.0,
    UnitID.CARRIER: 8.0,
}
BEAM_GROUND_RANGE: dict[UnitID, float] = {
    UnitID.ORACLE: 4.0,
}


def can_shoot_target(unit: Unit, enemy: Unit) -> bool:
    if getattr(enemy, "type_id", None) == UnitID.DISRUPTORPHASED:
        return False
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

    if getattr(unit, "is_mine", False):
        upgrades = getattr(getattr(getattr(unit, "_bot_object", None), "state", None), "upgrades", None)
        if upgrades:
            ut = unit.type_id
            if ut == UnitID.PHOENIX and enemy.is_flying and UpgradeId.PHOENIXRANGEUPGRADE in upgrades:
                base += 2.0
            elif ut == UnitID.COLOSSUS and not enemy.is_flying and UpgradeId.EXTENDEDTHERMALLANCE in upgrades:
                base += 2.0

    return base + unit.radius + enemy.radius


def _has_buff_safe(unit: Unit, buff: BuffId) -> bool:
    has_buff = getattr(unit, "has_buff", None)
    if callable(has_buff):
        try:
            return bool(has_buff(buff))
        except Exception:
            pass
    buffs = getattr(unit, "buffs", None)
    if buffs:
        try:
            return buff in buffs
        except Exception:
            pass
    return False


def estimate_unit_damage(unit: Unit, enemy: Unit) -> float:
    """Estimate single-shot/volley damage from unit against enemy, safe for mocks and beam units."""
    ut = getattr(unit, "type_id", None)
    atk_upg = float(getattr(unit, "attack_upgrade_level", 0) or 0)
    is_flying = bool(getattr(enemy, "is_flying", False))
    is_armored = bool(getattr(enemy, "is_armored", False))
    is_light = bool(getattr(enemy, "is_light", False))
    is_bio = bool(getattr(enemy, "is_biological", False))
    is_massive = bool(getattr(enemy, "is_massive", False))

    dmg = 0.0
    calc = getattr(unit, "calculate_damage_vs_target", None)
    if callable(calc):
        res = None
        try:
            res = calc(enemy, include_overkill_damage=True)
        except TypeError:
            try:
                res = calc(enemy)
            except Exception:
                res = None
        except Exception:
            res = None
        if res is not None:
            try:
                dmg = float(res[0]) if isinstance(res, (tuple, list)) else float(res)
            except (TypeError, ValueError, IndexError):
                dmg = 0.0

    if dmg > 0.0:
        # python-sc2's calculate_damage_vs_target omits Void Ray Prismatic Alignment (+6 vs Armored)
        if ut == UnitID.VOIDRAY and is_armored and _has_buff_safe(unit, BuffId.VOIDRAYSWARMDAMAGEBOOST):
            dmg += 6.0
        return dmg

    # Fallback table for beam/interceptor units and mock objects
    enemy_shield = float(getattr(enemy, "shield", 0.0) or 0.0)
    if enemy_shield > 0.0:
        armor = float(getattr(enemy, "shield_upgrade_level", 0) or 0)
    else:
        armor = float(getattr(enemy, "armor", 0) or 0) + float(getattr(enemy, "armor_upgrade_level", 0) or 0)

    attacks = 1
    if ut == UnitID.VOIDRAY:
        raw = 6.0 + atk_upg + (4.0 if is_armored else 0.0)
        if is_armored and _has_buff_safe(unit, BuffId.VOIDRAYSWARMDAMAGEBOOST):
            raw += 6.0
    elif ut == UnitID.ORACLE:
        raw = 15.0 + (7.0 if is_light else 0.0)
    elif ut == UnitID.CARRIER:
        attacks = 2
        raw = 5.0 + atk_upg
    elif ut == UnitID.TEMPEST:
        raw = (30.0 + 3.0 * atk_upg) if is_flying else (40.0 + 4.0 * atk_upg)
        if is_flying and is_massive:
            raw += 22.0 + 2.0 * atk_upg
    elif ut == UnitID.ADEPT:
        raw = 10.0 + atk_upg + ((12.0 + atk_upg) if is_light else 0.0)
    elif ut == UnitID.ZEALOT:
        attacks = 2
        raw = 8.0 + atk_upg
    elif ut == UnitID.DARKTEMPLAR:
        raw = 45.0 + 5.0 * atk_upg
    elif ut == UnitID.IMMORTAL:
        raw = 20.0 + 2.0 * atk_upg + ((30.0 + 3.0 * atk_upg) if is_armored else 0.0)
    elif ut == UnitID.STALKER:
        raw = 13.0 + atk_upg + ((5.0 + atk_upg) if is_armored else 0.0)
    elif ut == UnitID.ARCHON:
        raw = 25.0 + 3.0 * atk_upg + ((10.0 + atk_upg) if is_bio else 0.0)
    elif ut == UnitID.COLOSSUS:
        attacks = 2
        raw = 10.0 + atk_upg + ((5.0 + atk_upg) if is_light else 0.0)
    elif ut == UnitID.PHOENIX:
        attacks = 2
        raw = 5.0 + atk_upg + (5.0 if is_light else 0.0)
    elif ut == UnitID.SENTRY:
        raw = 6.0 + atk_upg
    elif ut == UnitID.HIGHTEMPLAR:
        raw = 4.0 + atk_upg
    elif ut == UnitID.MOTHERSHIP:
        attacks = 6
        raw = 6.0 + atk_upg
    elif ut == UnitID.PROBE:
        raw = 5.0
    else:
        raw = 10.0 + atk_upg

    if attacks == 1:
        return max(1.0, raw - armor)
    return max(0.5 * attacks, attacks * max(0.5, raw - armor))


def get_tick_damage_ledger(bot) -> dict[int, float]:
    """Return a shared per-game_loop damage ledger on bot (fresh dict when game_loop is absent)."""
    loop = getattr(getattr(bot, "state", None), "game_loop", None)
    if isinstance(loop, int) and not isinstance(loop, bool):
        cached = getattr(bot, "_archon_tick_damage", None)
        if isinstance(cached, tuple) and len(cached) == 2 and cached[0] == loop:
            return cached[1]
        ledger: dict[int, float] = {}
        try:
            bot._archon_tick_damage = (loop, ledger)
        except Exception:
            pass
        return ledger
    return {}


def record_assigned_damage(
    ledger: dict[int, float],
    enemy_tag: int,
    dmg: float,
    *,
    splash_enemies: Iterable[Unit] = (),
    splash_center: Point2 | None = None,
    splash_radius: float = 0.0,
) -> None:
    """Record assigned shot damage (and optional splash damage) into the per-tick ledger."""
    if dmg <= 0.0:
        return
    ledger[enemy_tag] = ledger.get(enemy_tag, 0.0) + float(dmg)
    if splash_radius > 0.0 and splash_enemies:
        enemy_list = list(splash_enemies)
        center = splash_center
        if center is None:
            for se in enemy_list:
                if getattr(se, "tag", None) == enemy_tag:
                    center = se.position
                    break
        if center is None:
            return
        for se in enemy_list:
            tag = getattr(se, "tag", None)
            if tag is not None and tag != enemy_tag and se.position.distance_to(center) <= splash_radius:
                ledger[tag] = ledger.get(tag, 0.0) + float(dmg)


class DamageTracker:
    """Tracks per-unit EHP deltas and recent hit timestamps with age-based pruning.

    Age-based pruning (ttl) ensures same-tick split dispatches (e.g. CombatCoordinator's
    anti_trickle_active main_group + reinf_group) never wipe sibling state.
    """

    def __init__(self) -> None:
        self._prev_ehp: dict[int, float] = {}
        self._last_hit_at: dict[int, float] = {}
        self._last_seen: dict[int, float] = {}

    def update(
        self,
        units: Iterable[Unit],
        now: float,
        min_delta: float = 2.0,
        ttl: float = 5.0,
    ) -> dict[int, float]:
        for tag, seen_at in list(self._last_seen.items()):
            if now - seen_at > ttl:
                self._last_seen.pop(tag, None)
                self._prev_ehp.pop(tag, None)
                self._last_hit_at.pop(tag, None)

        ehp_lost: dict[int, float] = {}
        for u in units:
            tag = u.tag
            cur_ehp = float(u.health + u.shield)
            prev_ehp = self._prev_ehp.get(tag, cur_ehp)
            lost = max(0.0, prev_ehp - cur_ehp)
            ehp_lost[tag] = lost
            self._prev_ehp[tag] = cur_ehp
            self._last_seen[tag] = now
            if lost >= min_delta:
                self._last_hit_at[tag] = now
        return ehp_lost

    def recently_hit(self, tag: int, now: float, window: float = 0.65) -> bool:
        last = self._last_hit_at.get(tag)
        return last is not None and (now - last) <= window

    def reset_hit(self, tag: int) -> None:
        self._last_hit_at.pop(tag, None)


class VelocityTracker:
    """Tracks enemy velocity vectors with age-based pruning and same-tick dt < 0.05 protection."""

    def __init__(self) -> None:
        self._prev_pos: dict[int, tuple[Point2, float]] = {}
        self._cached_vel: dict[int, tuple[float, float]] = {}
        self._last_seen: dict[int, float] = {}

    def update(
        self,
        enemies: Iterable[Unit],
        now: float,
        ttl: float = 5.0,
    ) -> dict[int, tuple[float, float]]:
        for tag, seen_at in list(self._last_seen.items()):
            if now - seen_at > ttl:
                self._last_seen.pop(tag, None)
                self._prev_pos.pop(tag, None)
                self._cached_vel.pop(tag, None)

        velocities: dict[int, tuple[float, float]] = {}
        for e in enemies:
            tag = e.tag
            prev = self._prev_pos.get(tag)
            if prev is not None:
                prev_pos, prev_t = prev
                dt = now - prev_t
                if dt < 0.05:
                    # Same-tick or sub-frame double-dispatch: preserve cached velocity and baseline pos/time
                    vel = self._cached_vel.get(tag, (0.0, 0.0))
                    self._last_seen[tag] = now
                    velocities[tag] = vel
                    continue
                if dt <= 1.0:
                    raw_vx = (e.position.x - prev_pos.x) / dt
                    raw_vy = (e.position.y - prev_pos.y) / dt
                    max_spd = max(1.0, float(getattr(e, "real_speed", 4.0) or 4.0) + 1.5)
                    vel = (raw_vx, raw_vy) if math.hypot(raw_vx, raw_vy) <= max_spd else (0.0, 0.0)
                else:
                    vel = (0.0, 0.0)
            else:
                vel = (0.0, 0.0)

            self._cached_vel[tag] = vel
            self._prev_pos[tag] = (e.position, now)
            self._last_seen[tag] = now
            velocities[tag] = vel
        return velocities

    def radial_speed(
        self,
        unit: Unit,
        enemy: Unit,
        vel: dict[int, tuple[float, float]] | tuple[float, float],
    ) -> float:
        """Positive if enemy is moving away from unit, negative if approaching."""
        vx, vy = vel.get(enemy.tag, (0.0, 0.0)) if isinstance(vel, dict) else vel
        dx = enemy.position.x - unit.position.x
        dy = enemy.position.y - unit.position.y
        d = math.hypot(dx, dy)
        return 0.0 if d < 0.05 else (vx * dx + vy * dy) / d

    def intercept_point(
        self,
        bot,
        enemy: Unit,
        vel: dict[int, tuple[float, float]] | tuple[float, float],
        lead_s: float = 0.55,
    ) -> Point2:
        vx, vy = vel.get(enemy.tag, (0.0, 0.0)) if isinstance(vel, dict) else vel
        cand = Point2((enemy.position.x + vx * lead_s, enemy.position.y + vy * lead_s))
        return cand if is_pathable_or_flyable(bot, enemy, cand) else enemy.position


def pick_best_target(
    unit: Unit,
    enemies: Iterable[Unit],
    priority_bonus: dict[UnitID, float] | None = None,
    prefer_armored: bool = False,
    prefer_light: bool = False,
    max_extra_range: float = 2.0,
    assigned_damage: dict[int, float] | None = None,
    shot_dmg_fn=None,
    threat_weight: float = 0.0,
    squad_center: Point2 | None = None,
) -> Unit | None:
    """Select the highest-value reachable target (focus-firing injured enemies with optional anti-overkill)."""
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

        hp_max = max(1.0, float(e.health_max + e.shield_max))
        cur_hp = float(e.health + e.shield)
        if assigned_damage is not None:
            rem_hp = cur_hp - assigned_damage.get(e.tag, 0.0)
            overkill_penalty = -300.0 if rem_hp <= 0.0 else 0.0
            hp_frac = max(0.0, rem_hp) / hp_max
            est_dmg = float(shot_dmg_fn(unit, e)) if shot_dmg_fn is not None else estimate_unit_damage(unit, e)
            finish_kill_bonus = 14.0 if (0.0 < rem_hp <= est_dmg) else 0.0
        else:
            overkill_penalty = 0.0
            hp_frac = cur_hp / hp_max
            finish_kill_bonus = 0.0

        in_range_bonus = 40.0 if dist <= rng + 0.1 else -8.0 * (dist - rng)
        low_hp_bonus = 35.0 * (1.0 - hp_frac)
        type_bonus = bonuses.get(e.type_id, 0.0)
        tag_bonus = 0.0
        if prefer_armored and e.is_armored:
            tag_bonus += 22.0
        if prefer_light and e.is_light:
            tag_bonus += 22.0

        threat_bonus = 0.0
        if threat_weight != 0.0 and getattr(e, "can_attack", False):
            e_rng = effective_range(e, unit)
            if dist <= e_rng + 2.5:
                threat_bonus = threat_weight * max(0.5, e_rng + 2.5 - dist)

        squad_penalty = -0.8 * squad_center.distance_to(e) if squad_center is not None else 0.0

        score = (
            overkill_penalty
            + in_range_bonus
            + low_hp_bonus
            + finish_kill_bonus
            + type_bonus
            + tag_bonus
            + threat_bonus
            + squad_penalty
            - 1.5 * dist
        )
        if score > best_score:
            best_score = score
            best = e

    return best
