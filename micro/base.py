"""Frozen ``UnitSkill`` interface and race-agnostic stateless combat helpers.

Consolidated from ``archon/bot/skills/base.py`` with zero ``ares-sc2`` and zero
top-level ``sc2`` imports so every skill and helper can be unit-tested in bare
Python and shared across Protoss, Terran, and Zerg bots.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
import math
from typing import Any, Iterable

from .types import SkillContext, has_buff_name, has_upgrade_name, make_point, type_name

DANGER_EFFECT_RADIUS: dict[str, float] = {
    "RAVAGERCORROSIVEBILECP": 1.25,
    "PSISTORMPERSISTENT": 1.85,
    "NUKEPERSISTENT": 8.5,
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

BEAM_BOTH_RANGE: dict[str, float] = {
    "VOIDRAY": 6.0,
    "CARRIER": 8.0,
}
BEAM_GROUND_RANGE: dict[str, float] = {
    "ORACLE": 4.0,
}


def _get_playable_area(bot: Any) -> Any:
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


def _in_playable_area(pa: Any, point: Any, margin: float = 0.0) -> bool:
    if pa is None:
        return True
    try:
        return (
            pa.x + margin <= float(point.x) < pa.right - margin
            and pa.y + margin <= float(point.y) < pa.top - margin
        )
    except (TypeError, AttributeError):
        return True


def is_pathable_or_flyable(bot: Any, unit_or_flying: Any, point: Any) -> bool:
    """Return True if ``point`` is inside ``playable_area`` (when known) and pathable for ground units."""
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
    bot: Any,
    enemies: Iterable[Any] | None = None,
    *,
    include_novas: bool = False,
) -> list[tuple[Any, float]]:
    """Collect active AoE danger zones (Corrosive Bile, Psi Storm, Nuke, optional Novas)."""
    zones: list[tuple[Any, float]] = []
    state = getattr(bot, "state", None)
    for eff in getattr(state, "effects", ()) or ():
        eff_name = type_name(getattr(eff, "id", eff))
        radius = DANGER_EFFECT_RADIUS.get(eff_name)
        if radius is not None:
            for pos in getattr(eff, "positions", ()) or ():
                zones.append((pos, radius))
    if include_novas and enemies is not None:
        for e in enemies:
            if type_name(e) == "DISRUPTORPHASED":
                zones.append((e.position, DISRUPTOR_NOVA_RADIUS))
    return zones


def dodge_effect_point(
    bot: Any,
    unit: Any,
    danger_zones: list[tuple[Any, float]],
    fallback: Any,
) -> Any | None:
    """Return a safe pathable/flyable point outside active AoE danger zones, or None if safe."""
    if not danger_zones:
        return None
    u_rad = float(getattr(unit, "radius", 0.625))
    hit_zones = [(pos, r) for pos, r in danger_zones if float(unit.distance_to(pos)) <= r + u_rad]
    if not hit_zones:
        return None

    vx, vy = 0.0, 0.0
    for pos, _ in hit_zones:
        dx = float(unit.position.x) - float(pos.x)
        dy = float(unit.position.y) - float(pos.y)
        d = math.hypot(dx, dy)
        if d < 0.05:
            dx = float(fallback.x) - float(unit.position.x)
            dy = float(fallback.y) - float(unit.position.y)
            d = max(0.05, math.hypot(dx, dy))
        vx += dx / d
        vy += dy / d

    mag = math.hypot(vx, vy)
    base_angle = math.atan2(vy / mag, vx / mag) if mag > 1e-4 else 0.0
    for dist_try in (1.9, 1.5, 2.6, 3.2):
        for offset in _DODGE_ANGLES_RAD:
            ang = base_angle + offset
            cand = make_point(
                float(unit.position.x) + dist_try * math.cos(ang),
                float(unit.position.y) + dist_try * math.sin(ang),
                unit.position,
            )
            if is_pathable_or_flyable(bot, unit, cand) and all(
                float(cand.distance_to(pos)) > r + u_rad + 0.1 for pos, r in danger_zones
            ):
                return cand
    return fallback


class UnitSkill(ABC):
    """Isolated per-unit-type micro skill."""

    name: str = ""
    unit_types: tuple[str, ...] = ()

    @abstractmethod
    def execute(self, ctx: SkillContext) -> None:
        """Issue micro commands for ``ctx.units`` using only read-only ``ctx``."""


def step_away_point(
    unit: Any,
    threats: Iterable[Any],
    distance: float = 3.5,
    fallback: Any = None,
) -> Any:
    """Compute a retreat point directly away from the centroid of ``threats``."""
    threat_list = list(threats)
    if not threat_list:
        return fallback or unit.position
    cx = sum(float(t.position.x) for t in threat_list) / len(threat_list)
    cy = sum(float(t.position.y) for t in threat_list) / len(threat_list)
    center = make_point(cx, cy, unit.position)
    if float(unit.position.distance_to(center)) < 0.1:
        return fallback or unit.position
    return unit.position.towards(center, -distance)


def safe_retreat_point(
    bot: Any,
    unit: Any,
    threats: Iterable[Any],
    distance: float,
    fallback: Any,
    *,
    shelter_bias: Any = None,
    check_midpoint: bool = True,
    tangent_bias: bool = True,
) -> Any:
    """Compute a pathable/playable retreat point using inverse-square threat repulsion."""
    threat_list = list(threats)
    if not threat_list:
        return fallback

    ux_pos = float(unit.position.x)
    uy_pos = float(unit.position.y)
    vx = 0.0
    vy = 0.0
    tx_sum = 0.0
    ty_sum = 0.0
    for t in threat_list:
        tx = float(t.position.x)
        ty = float(t.position.y)
        tx_sum += tx
        ty_sum += ty
        dx = ux_pos - tx
        dy = uy_pos - ty
        d = math.hypot(dx, dy)
        if d < 0.05:
            continue
        t_rng = effective_range(t, unit)
        margin = max(0.5, d - t_rng + 1.5)
        w = 1.0 / (margin * margin)
        vx += (dx / d) * w
        vy += (dy / d) * w

    threat_center = make_point(tx_sum / len(threat_list), ty_sum / len(threat_list), unit.position)
    mag = math.hypot(vx, vy)
    if mag < 1e-4:
        dx = float(fallback.x) - ux_pos
        dy = float(fallback.y) - uy_pos
        mag = math.hypot(dx, dy)
        if mag < 1e-4:
            return fallback
        ux, uy = dx / mag, dy / mag
    else:
        ux, uy = vx / mag, vy / mag

    if shelter_bias is not None and float(shelter_bias.distance_to(threat_center)) > float(
        unit.position.distance_to(threat_center)
    ):
        sdx = float(shelter_bias.x) - ux_pos
        sdy = float(shelter_bias.y) - uy_pos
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
                pa_center = make_point((pa.x + pa.right) * 0.5, (pa.y + pa.top) * 0.5, unit.position)
            except (TypeError, AttributeError):
                pa_center = None
    is_flying = bool(getattr(unit, "is_flying", False))

    def _valid(cand: Any, dist_try: float, ang: float) -> bool:
        if not is_pathable_or_flyable(bot, unit, cand):
            return False
        if check_midpoint and not is_flying:
            mid = make_point(
                ux_pos + 0.5 * dist_try * math.cos(ang),
                uy_pos + 0.5 * dist_try * math.sin(ang),
                unit.position,
            )
            if not is_pathable_or_flyable(bot, unit, mid):
                return False
        return True

    base_angle = math.atan2(uy, ux)
    straight_cand = make_point(ux_pos + distance * ux, uy_pos + distance * uy, unit.position)
    edge_blocked = pa is not None and not _in_playable_area(pa, straight_cand, margin=0.25)

    for dist_try in (distance, distance * 0.65):
        best_pt: Any = None
        best_score = -1e9
        for idx, offset in enumerate(_DODGE_ANGLES_RAD):
            ang = base_angle + offset
            cand = make_point(
                ux_pos + dist_try * math.cos(ang),
                uy_pos + dist_try * math.sin(ang),
                unit.position,
            )
            if not _valid(cand, dist_try, ang):
                continue
            if idx == 0 and not edge_blocked:
                return cand
            t_dist = float(cand.distance_to(threat_center))
            fb_dist = float(cand.distance_to(fallback))
            score = t_dist - 0.35 * fb_dist
            if pa_center is not None and edge_blocked:
                score -= 0.15 * float(cand.distance_to(pa_center))
            if score > best_score:
                best_score = score
                best_pt = cand
            if not edge_blocked and idx % 2 == 0 and best_pt is not None:
                return best_pt

        if best_pt is not None:
            return best_pt

        if tangent_bias:
            tangent_cands: list[Any] = []
            for offset in _EXTENDED_RETREAT_ANGLES_RAD[len(_DODGE_ANGLES_RAD) :]:
                ang = base_angle + offset
                cand = make_point(
                    ux_pos + dist_try * math.cos(ang),
                    uy_pos + dist_try * math.sin(ang),
                    unit.position,
                )
                if _valid(cand, dist_try, ang):
                    tangent_cands.append(cand)
            if pa is not None:
                for tx, ty in ((1.0, 0.0), (-1.0, 0.0), (0.0, 1.0), (0.0, -1.0)):
                    tang = math.atan2(ty, tx)
                    cand = make_point(ux_pos + dist_try * tx, uy_pos + dist_try * ty, unit.position)
                    if _valid(cand, dist_try, tang):
                        tangent_cands.append(cand)
            if tangent_cands:
                return max(
                    tangent_cands,
                    key=lambda c: float(c.distance_to(threat_center)) - 0.25 * float(c.distance_to(fallback)),
                )

    if pa is not None and not _in_playable_area(pa, fallback):
        cx = min(max(pa.x + 0.5, ux_pos + distance * ux), pa.right - 0.5)
        cy = min(max(pa.y + 0.5, uy_pos + distance * uy), pa.top - 0.5)
        return make_point(cx, cy, unit.position)
    return fallback


def can_shoot_target(unit: Any, enemy: Any) -> bool:
    if type_name(enemy) == "DISRUPTORPHASED":
        return False
    if getattr(enemy, "is_cloaked", False) and not getattr(enemy, "is_revealed", True):
        return False
    ut = type_name(unit)
    if ut in BEAM_BOTH_RANGE:
        return True
    if ut in BEAM_GROUND_RANGE:
        return not bool(getattr(enemy, "is_flying", False))
    if getattr(enemy, "is_flying", False):
        return bool(getattr(unit, "can_attack_air", False))
    return bool(getattr(unit, "can_attack_ground", True))


def effective_range(unit: Any, enemy: Any) -> float:
    ut = type_name(unit)
    is_flying = bool(getattr(enemy, "is_flying", False))
    if ut in BEAM_BOTH_RANGE:
        base = BEAM_BOTH_RANGE[ut]
    elif ut in BEAM_GROUND_RANGE:
        base = BEAM_GROUND_RANGE[ut]
    else:
        base = float(getattr(unit, "air_range", 0.0) if is_flying else getattr(unit, "ground_range", 0.0))

    if getattr(unit, "is_mine", False):
        bot_obj = getattr(unit, "_bot_object", None)
        if bot_obj is not None:
            if ut == "PHOENIX" and is_flying and has_upgrade_name(bot_obj, "PHOENIXRANGEUPGRADE"):
                base += 2.0
            elif ut == "COLOSSUS" and not is_flying and has_upgrade_name(bot_obj, "EXTENDEDTHERMALLANCE"):
                base += 2.0

    return base + float(getattr(unit, "radius", 0.5)) + float(getattr(enemy, "radius", 0.5))


def _fallback_weapon_damage(
    ut: str,
    atk_upg: float,
    *,
    is_flying: bool,
    is_armored: bool,
    is_light: bool,
    is_bio: bool,
    is_massive: bool,
    enemy_shield: float,
    armor: float,
    aligned_vr: bool,
) -> float:
    attacks = 1
    # Protoss
    if ut == "VOIDRAY":
        raw = 6.0 + atk_upg + (4.0 if is_armored else 0.0) + (6.0 if (is_armored and aligned_vr) else 0.0)
    elif ut == "ORACLE":
        raw = 15.0 + (7.0 if is_light else 0.0)
    elif ut == "CARRIER":
        attacks = 2
        raw = 5.0 + atk_upg
    elif ut == "TEMPEST":
        raw = (30.0 + 3.0 * atk_upg) if is_flying else (40.0 + 4.0 * atk_upg)
        if is_flying and is_massive:
            raw += 22.0 + 2.0 * atk_upg
    elif ut == "ADEPT":
        raw = 10.0 + atk_upg + ((12.0 + atk_upg) if is_light else 0.0)
    elif ut == "ZEALOT":
        attacks = 2
        raw = 8.0 + atk_upg
    elif ut == "DARKTEMPLAR":
        raw = 45.0 + 5.0 * atk_upg
    elif ut == "IMMORTAL":
        raw = 20.0 + 2.0 * atk_upg + ((30.0 + 3.0 * atk_upg) if is_armored else 0.0)
    elif ut == "STALKER":
        raw = 13.0 + atk_upg + ((5.0 + atk_upg) if is_armored else 0.0)
    elif ut == "ARCHON":
        raw = 25.0 + 3.0 * atk_upg + ((10.0 + atk_upg) if is_bio else 0.0)
    elif ut == "COLOSSUS":
        attacks = 2
        raw = 10.0 + atk_upg + ((5.0 + atk_upg) if is_light else 0.0)
    elif ut == "PHOENIX":
        attacks = 2
        raw = 5.0 + atk_upg + (5.0 if is_light else 0.0)
    elif ut == "SENTRY":
        raw = 6.0 + atk_upg
    elif ut == "HIGHTEMPLAR":
        raw = 4.0 + atk_upg
    elif ut == "MOTHERSHIP":
        attacks = 6
        raw = 6.0 + atk_upg
    elif ut in ("PROBE", "SCV", "DRONE"):
        raw = 5.0
    # Terran
    elif ut == "MARINE":
        raw = 6.0 + atk_upg
    elif ut == "MARAUDER":
        raw = 10.0 + atk_upg + ((10.0 + atk_upg) if is_armored else 0.0)
    elif ut == "REAPER":
        attacks = 2
        raw = 4.0 + atk_upg
    elif ut == "HELLION":
        raw = 8.0 + atk_upg + ((6.0 + atk_upg) if is_light else 0.0)
    elif ut == "SIEGETANK":
        raw = 15.0 + 2.0 * atk_upg + ((10.0 + atk_upg) if is_armored else 0.0)
    elif ut == "SIEGETANKSIEGED":
        raw = 40.0 + 4.0 * atk_upg + ((30.0 + atk_upg) if is_armored else 0.0)
    elif ut == "BANSHEE":
        attacks = 2
        raw = 12.0 + atk_upg
    elif ut == "VIKINGFIGHTER":
        attacks = 2
        raw = 10.0 + atk_upg + (4.0 if is_armored else 0.0)
    # Zerg
    elif ut == "ZERGLING":
        raw = 5.0 + atk_upg
    elif ut in ("ROACH", "RAVAGER"):
        raw = 16.0 + 2.0 * atk_upg
    elif ut == "HYDRALISK":
        raw = 12.0 + atk_upg
    elif ut == "QUEEN":
        if is_flying:
            raw = 9.0 + atk_upg
        else:
            attacks = 2
            raw = 4.0 + atk_upg
    elif ut == "MUTALISK":
        raw = 9.0 + atk_upg
    elif ut == "ULTRALISK":
        raw = 35.0 + 3.0 * atk_upg
    else:
        raw = 10.0 + atk_upg

    eff_armor = armor if enemy_shield <= 0.0 else armor
    if attacks == 1:
        return max(1.0, raw - eff_armor)
    return max(0.5 * attacks, attacks * max(0.5, raw - eff_armor))


def estimate_unit_damage(unit: Any, enemy: Any) -> float:
    """Estimate single-shot/volley damage from ``unit`` against ``enemy`` (P/T/Z safe)."""
    ut = type_name(unit)
    atk_upg = float(getattr(unit, "attack_upgrade_level", 0) or 0)
    is_flying = bool(getattr(enemy, "is_flying", False))
    is_armored = bool(getattr(enemy, "is_armored", False))
    is_light = bool(getattr(enemy, "is_light", False))
    is_bio = bool(getattr(enemy, "is_biological", False))
    is_massive = bool(getattr(enemy, "is_massive", False))
    aligned_vr = ut == "VOIDRAY" and has_buff_name(unit, "VOIDRAYSWARMDAMAGEBOOST")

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
        if aligned_vr and is_armored:
            dmg += 6.0
        return dmg

    enemy_shield = float(getattr(enemy, "shield", 0.0) or 0.0)
    if enemy_shield > 0.0:
        armor = float(getattr(enemy, "shield_upgrade_level", 0) or 0)
    else:
        armor = float(getattr(enemy, "armor", 0) or 0) + float(getattr(enemy, "armor_upgrade_level", 0) or 0)

    return _fallback_weapon_damage(
        ut,
        atk_upg,
        is_flying=is_flying,
        is_armored=is_armored,
        is_light=is_light,
        is_bio=is_bio,
        is_massive=is_massive,
        enemy_shield=enemy_shield,
        armor=armor,
        aligned_vr=aligned_vr,
    )


def get_tick_damage_ledger(bot: Any) -> dict[int, float]:
    """Return a shared per-``game_loop`` damage ledger on ``bot``."""
    loop = getattr(getattr(bot, "state", None), "game_loop", None)
    if isinstance(loop, int) and not isinstance(loop, bool):
        cached = getattr(bot, "_micro_tick_damage", None)
        if isinstance(cached, tuple) and len(cached) == 2 and cached[0] == loop:
            return cached[1]
        ledger: dict[int, float] = {}
        try:
            bot._micro_tick_damage = (loop, ledger)
        except Exception:
            pass
        return ledger
    return {}


def record_assigned_damage(
    ledger: dict[int, float],
    enemy_tag: int,
    dmg: float,
    *,
    splash_enemies: Iterable[Any] = (),
    splash_center: Any = None,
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
            if tag is not None and tag != enemy_tag and float(se.position.distance_to(center)) <= splash_radius:
                ledger[tag] = ledger.get(tag, 0.0) + float(dmg)


class DamageTracker:
    """Tracks per-unit EHP deltas and recent hit timestamps with TTL pruning."""

    def __init__(self) -> None:
        self._prev_ehp: dict[int, float] = {}
        self._last_hit_at: dict[int, float] = {}
        self._last_seen: dict[int, float] = {}

    def reset(self) -> None:
        self._prev_ehp.clear()
        self._last_hit_at.clear()
        self._last_seen.clear()

    def update(
        self,
        units: Iterable[Any],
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
            cur_ehp = float(getattr(u, "health", 0.0)) + float(getattr(u, "shield", 0.0))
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
    """Tracks enemy velocity vectors with TTL pruning and same-tick ``dt < 0.05`` protection."""

    def __init__(self) -> None:
        self._prev_pos: dict[int, tuple[Any, float]] = {}
        self._cached_vel: dict[int, tuple[float, float]] = {}
        self._last_seen: dict[int, float] = {}

    def reset(self) -> None:
        self._prev_pos.clear()
        self._cached_vel.clear()
        self._last_seen.clear()

    def update(
        self,
        enemies: Iterable[Any],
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
                    vel = self._cached_vel.get(tag, (0.0, 0.0))
                    self._last_seen[tag] = now
                    velocities[tag] = vel
                    continue
                if dt <= 1.0:
                    raw_vx = (float(e.position.x) - float(prev_pos.x)) / dt
                    raw_vy = (float(e.position.y) - float(prev_pos.y)) / dt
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
        unit: Any,
        enemy: Any,
        vel: dict[int, tuple[float, float]] | tuple[float, float],
    ) -> float:
        """Positive if ``enemy`` is moving away from ``unit``, negative if approaching."""
        vx, vy = vel.get(enemy.tag, (0.0, 0.0)) if isinstance(vel, dict) else vel
        dx = float(enemy.position.x) - float(unit.position.x)
        dy = float(enemy.position.y) - float(unit.position.y)
        d = math.hypot(dx, dy)
        return 0.0 if d < 0.05 else (vx * dx + vy * dy) / d

    def intercept_point(
        self,
        bot: Any,
        enemy: Any,
        vel: dict[int, tuple[float, float]] | tuple[float, float],
        lead_s: float = 0.55,
    ) -> Any:
        vx, vy = vel.get(enemy.tag, (0.0, 0.0)) if isinstance(vel, dict) else vel
        cand = make_point(
            float(enemy.position.x) + vx * lead_s,
            float(enemy.position.y) + vy * lead_s,
            enemy.position,
        )
        return cand if is_pathable_or_flyable(bot, enemy, cand) else enemy.position


def pick_best_target(
    unit: Any,
    enemies: Iterable[Any],
    priority_bonus: dict[str, float] | None = None,
    prefer_armored: bool = False,
    prefer_light: bool = False,
    max_extra_range: float = 2.0,
    assigned_damage: dict[int, float] | None = None,
    shot_dmg_fn: Any = None,
    threat_weight: float = 0.0,
    squad_center: Any = None,
    deprioritize_structures: bool = False,
) -> Any | None:
    """Select the highest-value reachable target with optional anti-overkill ledger."""
    enemy_list = list(enemies)
    has_combat = any(
        not bool(getattr(e, "is_structure", False)) and can_shoot_target(unit, e)
        for e in enemy_list
    )
    best: Any = None
    best_score = -1e9
    bonuses = priority_bonus or {}

    for e in enemy_list:
        if not can_shoot_target(unit, e):
            continue
        dist = float(unit.distance_to(e))
        rng = effective_range(unit, e)
        if dist > rng + max_extra_range:
            continue

        hp_max = max(1.0, float(getattr(e, "health_max", 1.0)) + float(getattr(e, "shield_max", 0.0)))
        cur_hp = float(getattr(e, "health", 0.0)) + float(getattr(e, "shield", 0.0))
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
        ename = type_name(e)
        type_bonus = bonuses.get(ename, 0.0)
        tag_bonus = 0.0
        if prefer_armored and getattr(e, "is_armored", False):
            tag_bonus += 22.0
        if prefer_light and getattr(e, "is_light", False):
            tag_bonus += 22.0

        struct_penalty = -40.0 if (deprioritize_structures and has_combat and getattr(e, "is_structure", False)) else 0.0

        threat_bonus = 0.0
        if threat_weight != 0.0 and getattr(e, "can_attack", False):
            e_rng = effective_range(e, unit)
            if dist <= e_rng + 2.5:
                threat_bonus = threat_weight * max(0.5, e_rng + 2.5 - dist)

        squad_penalty = -0.8 * float(squad_center.distance_to(e)) if squad_center is not None else 0.0

        score = (
            overkill_penalty
            + in_range_bonus
            + low_hp_bonus
            + finish_kill_bonus
            + type_bonus
            + tag_bonus
            + struct_penalty
            + threat_bonus
            + squad_penalty
            - 1.5 * dist
        )
        if score > best_score:
            best_score = score
            best = e

    return best


__all__ = [
    "BEAM_BOTH_RANGE",
    "BEAM_GROUND_RANGE",
    "DANGER_EFFECT_RADIUS",
    "DISRUPTOR_NOVA_RADIUS",
    "DamageTracker",
    "UnitSkill",
    "VelocityTracker",
    "can_shoot_target",
    "collect_danger_effects",
    "dodge_effect_point",
    "effective_range",
    "estimate_unit_damage",
    "get_tick_damage_ledger",
    "is_pathable_or_flyable",
    "pick_best_target",
    "record_assigned_damage",
    "safe_retreat_point",
    "step_away_point",
]
