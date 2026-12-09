"""Isolated Observer micro skill.

Core behaviors:
- Provide tight, continuous detection over all cloaked/burrowed threats (Banshees, DTs,
  Widow Mines, Lurkers, Ghosts, burrowed Zerg) prioritizing unrevealed threats near allies.
- Actively stay outside enemy detector + anti-air kill zones (Missile Turrets, Spore
  Crawlers, Photon Cannons, mobile detectors + AA hunters, or active revelation/damage)
  using safe boundary projection and tangent avoidance rather than fleeing off-screen.
- Coordinate multiple Observers to cover spread-out threats without stacking.
- Otherwise lead/shadow the friendly army safely for early detection and high-ground vision.
"""

import math

from sc2.ids.ability_id import AbilityId
from sc2.ids.buff_id import BuffId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.position import Point2

from bot.skills.base import UnitSkill, collect_danger_effects, dodge_effect_point
from bot.types import SkillContext

STATIC_DETECTORS = {
    UnitID.MISSILETURRET,
    UnitID.SPORECRAWLER,
    UnitID.PHOTONCANNON,
}
MOBILE_DETECTORS = {
    UnitID.RAVEN,
    UnitID.OVERSEER,
    UnitID.OVERSEERSIEGEMODE,
    UnitID.OBSERVER,
    UnitID.OBSERVERSIEGEMODE,
}
CLOAK_THREATS = {
    UnitID.BANSHEE,
    UnitID.DARKTEMPLAR,
    UnitID.GHOST,
    UnitID.WIDOWMINE,
    UnitID.WIDOWMINEBURROWED,
    UnitID.LURKERMP,
    UnitID.LURKERMPBURROWED,
    UnitID.ROACHBURROWED,
    UnitID.INFESTORBURROWED,
    UnitID.SWARMHOSTBURROWEDMP,
    UnitID.BANELINGBURROWED,
    UnitID.ZERGLINGBURROWED,
    UnitID.HYDRALISKBURROWED,
    UnitID.ULTRALISKBURROWED,
}
SPLASH_OR_AA_CLOAK = {
    UnitID.GHOST,
    UnitID.WIDOWMINE,
    UnitID.WIDOWMINEBURROWED,
}
BEAM_AA_RANGES = {
    UnitID.VOIDRAY: 6.0,
    UnitID.CARRIER: 8.0,
    UnitID.BUNKER: 6.0,
    UnitID.WIDOWMINE: 5.0,
    UnitID.WIDOWMINEBURROWED: 5.0,
}

OBSERVER_DETECT_RADIUS = 11.0


def _clamp_to_map(pos: Point2, bot) -> Point2:
    game_info = getattr(bot, "game_info", None)
    area = getattr(game_info, "playable_area", None) if game_info is not None else None
    if area is None or (area.right - area.x) <= 3.0 or (area.top - area.y) <= 3.0:
        return pos
    pad = 1.5
    x = min(max(pos.x, area.x + pad), area.right - pad)
    y = min(max(pos.y, area.y + pad), area.top - pad)
    return Point2((x, y))


def _project_outside_dangers(
    pos: Point2,
    dangers: list[tuple[Point2, float]],
    fallback: Point2,
    bot,
) -> Point2:
    """Project desired point onto the safe exterior of all danger circles."""
    if not dangers:
        return _clamp_to_map(pos, bot)

    cur = pos
    for _ in range(6):
        moved = False
        for center, radius in dangers:
            dx = cur.x - center.x
            dy = cur.y - center.y
            dist = math.hypot(dx, dy)
            if dist < radius:
                if dist < 1e-3:
                    fx = fallback.x - center.x
                    fy = fallback.y - center.y
                    fdist = math.hypot(fx, fy)
                    if fdist < 1e-3:
                        dx, dy, dist = 1.0, 0.0, 1.0
                    else:
                        dx, dy, dist = fx, fy, fdist
                scale = (radius + 0.35) / dist
                cur = Point2((center.x + dx * scale, center.y + dy * scale))
                moved = True
        if not moved:
            break
    return _clamp_to_map(cur, bot)


def _escape_from_dangers(
    obs_pos: Point2,
    violated: list[tuple[Point2, float]],
    all_dangers: list[tuple[Point2, float]],
    fallback: Point2,
    bot,
) -> Point2:
    """Compute an immediate escape step directly out of violated danger circles."""
    vx = 0.0
    vy = 0.0
    for center, radius in violated:
        dx = obs_pos.x - center.x
        dy = obs_pos.y - center.y
        dist = math.hypot(dx, dy)
        weight = max(0.5, (radius - dist) + 1.0)
        if dist < 1e-3:
            fx = fallback.x - center.x
            fy = fallback.y - center.y
            fdist = max(1e-3, math.hypot(fx, fy))
            vx += (fx / fdist) * weight
            vy += (fy / fdist) * weight
        else:
            vx += (dx / dist) * weight
            vy += (dy / dist) * weight

    mag = math.hypot(vx, vy)
    if mag < 1e-3:
        raw = obs_pos.towards(fallback, 4.0)
    else:
        raw = Point2((obs_pos.x + (vx / mag) * 4.5, obs_pos.y + (vy / mag) * 4.5))
    return _project_outside_dangers(raw, all_dangers, fallback, bot)


def _steer_around_dangers(
    obs_pos: Point2,
    target_pos: Point2,
    dangers: list[tuple[Point2, float]],
    fallback: Point2,
    bot,
) -> Point2:
    """If the straight segment obs_pos -> target_pos cuts through a danger circle, steer tangentially."""
    if not dangers:
        return target_pos
    sx = target_pos.x - obs_pos.x
    sy = target_pos.y - obs_pos.y
    seg_len_sq = sx * sx + sy * sy
    if seg_len_sq < 0.25:
        return target_pos

    blocking: tuple[Point2, float] | None = None
    best_t = 2.0
    for center, radius in dangers:
        t = ((center.x - obs_pos.x) * sx + (center.y - obs_pos.y) * sy) / seg_len_sq
        if t <= 0.0 or t >= 1.0:
            continue
        proj_x = obs_pos.x + t * sx
        proj_y = obs_pos.y + t * sy
        if math.hypot(center.x - proj_x, center.y - proj_y) < radius - 0.15:
            if t < best_t:
                best_t = t
                blocking = (center, radius)

    if blocking is None:
        return target_pos

    center, radius = blocking
    dx = center.x - obs_pos.x
    dy = center.y - obs_pos.y
    dist = max(1e-3, math.hypot(dx, dy))
    # Perpendicular unit vectors to go around the danger circle cleanly
    px, py = -dy / dist, dx / dist
    bypass_r = radius + 1.2
    cand_a = _project_outside_dangers(
        Point2((center.x + px * bypass_r, center.y + py * bypass_r)),
        dangers,
        fallback,
        bot,
    )
    cand_b = _project_outside_dangers(
        Point2((center.x - px * bypass_r, center.y - py * bypass_r)),
        dangers,
        fallback,
        bot,
    )
    return cand_a if cand_a.distance_to(target_pos) <= cand_b.distance_to(target_pos) else cand_b


class ObserverSkill(UnitSkill):
    name = "observer"
    unit_types = (UnitID.OBSERVER, UnitID.OBSERVERSIEGEMODE)

    def __init__(self) -> None:
        self._last_hp: dict[int, float] = {}
        self._damaged_until: dict[int, float] = {}

    def _build_danger_circles(
        self,
        obs,
        static_det: list,
        mobile_det: list,
        aa_hunters: list,
        now: float,
    ) -> list[tuple[Point2, float]]:
        dangers: list[tuple[Point2, float]] = []
        obs_r = getattr(obs, "radius", 0.5)

        # Static anti-air detectors (account for Hi-Sec Auto Tracking on Missile Turrets)
        for d in static_det:
            if not getattr(d, "is_ready", True) and getattr(d, "build_progress", 1.0) < 0.85:
                continue
            base_rng = max(
                getattr(d, "air_range", 7.0),
                8.0 if d.type_id == UnitID.MISSILETURRET else 7.0,
            )
            safe_r = base_rng + getattr(d, "radius", 1.125) + obs_r + 0.8
            dangers.append((d.position, safe_r))

        # Check if Observer is currently exposed to mobile detection, revelation, or active damage
        def _det_range(d) -> float:
            return 14.5 if d.type_id in (UnitID.OBSERVERSIEGEMODE, UnitID.OVERSEERSIEGEMODE) else 12.0

        near_mobile_det = any(obs.distance_to(d) < _det_range(d) for d in mobile_det)
        revealed_buff = (
            obs.has_buff(BuffId.ORACLEREVELATION)
            or obs.has_buff(BuffId.FUNGALGROWTH)
        )
        recently_damaged = now < self._damaged_until.get(obs.tag, 0.0)

        for a in aa_hunters:
            if a.type_id in BEAM_AA_RANGES:
                base_rng = max(getattr(a, "air_range", 0.0), BEAM_AA_RANGES[a.type_id])
            else:
                base_rng = getattr(a, "air_range", 0.0)
            if base_rng <= 0.0:
                continue
            safe_r = base_rng + getattr(a, "radius", 0.6) + obs_r + 1.8
            escorted_by_det = any(a.distance_to(d) < _det_range(d) + 3.5 for d in mobile_det)
            if near_mobile_det or revealed_buff or recently_damaged or escorted_by_det:
                dangers.append((a.position, safe_r))

        return dangers

    def _pick_cloak_cover_point(
        self,
        obs,
        cloaked: list,
        combat_allies: list,
        army_center: Point2,
        covered_positions: list[Point2],
    ) -> Point2:
        """Choose the optimal position to keep cloaked/burrowed threats revealed for friendly shooters."""

        ctx_bot = getattr(self, "_bot", None)
        th_positions = [
            th.position for th in ((getattr(ctx_bot, "townhalls", None) or ()) if ctx_bot is not None else ())
        ]

        def threat_priority(e) -> tuple[int, int, int, float, float]:
            already_covered = 1 if any(p.distance_to(e.position) <= 8.5 for p in covered_positions) else 0
            near_own_base = 0 if (th_positions and min(e.position.distance_to(th) for th in th_positions) <= 24.0) else 1
            actively_hidden = 0 if ((e.is_cloaked or e.is_burrowed) and not e.is_revealed) else (
                1 if (e.is_cloaked or e.is_burrowed) else 2
            )
            ally_dist = (
                min(a.distance_to(e) for a in combat_allies)
                if combat_allies
                else army_center.distance_to(e.position)
            )
            return (already_covered, near_own_base, actively_hidden, ally_dist, obs.distance_to(e))

        anchor = min(cloaked, key=threat_priority)

        # Cover all cloaked threats within detection diameter of anchor simultaneously
        cluster = [
            e for e in cloaked
            if e.position.distance_to(anchor.position) <= 15.0
            and not any(p.distance_to(e.position) <= 8.5 for p in covered_positions)
        ]
        if not cluster:
            cluster = [anchor]

        min_x = min(e.position.x for e in cluster)
        max_x = max(e.position.x for e in cluster)
        min_y = min(e.position.y for e in cluster)
        max_y = max(e.position.y for e in cluster)
        cover_center = Point2(((min_x + max_x) * 0.5, (min_y + max_y) * 0.5))

        # Guarantee anchor itself stays comfortably inside detection radius (<= 8.5)
        if cover_center.distance_to(anchor.position) > 8.0:
            cover_center = anchor.position.towards(cover_center, 8.0)

        # Keep modest buffer only if cluster contains AA/splash cloak units (Ghosts / Widow Mines);
        # otherwise track tightly so fast Banshees / DTs cannot outrun detection radius.
        has_splash_or_aa = any(e.type_id in SPLASH_OR_AA_CLOAK for e in cluster)
        standoff = 3.5 if has_splash_or_aa else 1.5
        if cover_center.distance_to(army_center) > standoff:
            desired = cover_center.towards(army_center, standoff)
        else:
            desired = cover_center

        # Re-verify anchor remains well within detection range after offset
        if desired.distance_to(anchor.position) > 8.5:
            desired = anchor.position.towards(desired, 8.5)
        return desired

    def execute(self, ctx: SkillContext) -> None:
        observers = ctx.units
        if not observers:
            return
        self._bot = ctx.bot

        now = float(getattr(ctx.bot, "time", 0.0))
        enemy_structs = list(getattr(ctx.bot, "enemy_structures", None) or ())
        all_enemies = list(ctx.enemies) + enemy_structs

        static_det = [e for e in all_enemies if e.type_id in STATIC_DETECTORS]
        mobile_det = [e for e in ctx.enemies if e.type_id in MOBILE_DETECTORS]
        aa_hunters = [
            e for e in all_enemies
            if e.type_id not in STATIC_DETECTORS
            and (getattr(e, "can_attack_air", False) or e.type_id in BEAM_AA_RANGES)
        ]
        cloaked = [
            e for e in ctx.enemies
            if e.is_cloaked or e.is_burrowed or e.type_id in CLOAK_THREATS
        ]

        # Friendly combat centroid for positioning
        combat_allies = [
            a for a in ctx.allies
            if a.type_id not in (UnitID.OBSERVER, UnitID.OBSERVERSIEGEMODE) and a.can_attack
        ]
        if combat_allies:
            ax = sum(a.position.x for a in combat_allies) / len(combat_allies)
            ay = sum(a.position.y for a in combat_allies) / len(combat_allies)
            army_center = Point2((ax, ay))
        else:
            army_center = ctx.retreat_point

        covered_positions: list[Point2] = []
        aoe_dangers = collect_danger_effects(ctx.bot)

        for obs in observers:
            # Track damage so Scanner Sweep / EMP / hidden AA triggers evasion immediately
            cur_hp = obs.health + obs.shield
            prev_hp = self._last_hp.get(obs.tag, cur_hp)
            if cur_hp < prev_hp - 0.5:
                self._damaged_until[obs.tag] = now + 4.5
            self._last_hp[obs.tag] = cur_hp

            # Unmorph from Surveillance Mode if immobilized so Observer can dodge or follow
            if obs.type_id == UnitID.OBSERVERSIEGEMODE:
                obs(AbilityId.MORPH_OBSERVERMODE)
                continue

            dangers = self._build_danger_circles(obs, static_det, mobile_det, aa_hunters, now)

            # 1. Immediate survival: if currently inside any danger circle, escape straight out
            violated = [
                (center, radius)
                for center, radius in dangers
                if obs.position.distance_to(center) < radius
            ]
            if violated:
                escape_pos = _escape_from_dangers(obs.position, violated, dangers, ctx.retreat_point, ctx.bot)
                obs.move(escape_pos)
                continue

            # 1b. Sidestep active AoE effects (Corrosive Bile / Psi Storm / Nuke)
            if aoe_dangers:
                dodge_pt = dodge_effect_point(ctx.bot, obs, aoe_dangers, ctx.retreat_point)
                if dodge_pt is not None:
                    obs.move(_project_outside_dangers(dodge_pt, dangers, ctx.retreat_point, ctx.bot))
                    continue

            # 2. Reveal cloaked/burrowed threats tightly while staying outside all danger zones
            if cloaked:
                desired_pos = self._pick_cloak_cover_point(
                    obs, cloaked, combat_allies, army_center, covered_positions
                )
                safe_pos = _project_outside_dangers(desired_pos, dangers, army_center, ctx.bot)
                move_pos = _steer_around_dangers(obs.position, safe_pos, dangers, army_center, ctx.bot)
                covered_positions.append(safe_pos)
                if obs.position.distance_to(move_pos) > 0.4:
                    obs.move(move_pos)
                continue

            # 3. Otherwise shadow/lead friendly army safely outside any static/AA danger zones
            if dangers or mobile_det:
                shadow_raw = army_center.towards(ctx.retreat_point, 2.5)
            else:
                shadow_raw = army_center.towards(ctx.target, 2.0) if army_center.distance_to(ctx.target) > 2.5 else army_center
            safe_shadow = _project_outside_dangers(shadow_raw, dangers, ctx.retreat_point, ctx.bot)
            move_shadow = _steer_around_dangers(obs.position, safe_shadow, dangers, ctx.retreat_point, ctx.bot)
            if obs.position.distance_to(move_shadow) > 1.5:
                obs.move(move_shadow)

