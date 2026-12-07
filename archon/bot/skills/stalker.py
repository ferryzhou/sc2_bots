"""Isolated Stalker micro skill.

Core behaviors:
- Damage-reactive defensive Blink when under fire or beamed by Prismatic Alignment.
- Coordinated squad focus-fire with per-volley anti-overkill tracking.
- Range- and speed-aware stutter-step / kiting using pathable weighted repulsion.
- High-value target sniping (Medivac, Raven, Banshee, Void Ray, Siege Tank, Baneling).
"""

import math

from sc2.ids.ability_id import AbilityId
from sc2.ids.buff_id import BuffId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.ids.upgrade_id import UpgradeId
from sc2.position import Point2
from sc2.unit import Unit

from bot.skills.base import (
    UnitSkill,
    can_shoot_target,
    collect_danger_effects,
    dodge_effect_point,
    effective_range,
)
from bot.types import SkillContext

STALKER_PRIORITY: dict[UnitID, float] = {
    UnitID.MEDIVAC: 42.0,
    UnitID.RAVEN: 34.0,
    UnitID.BANSHEE: 32.0,
    UnitID.VOIDRAY: 28.0,
    UnitID.SIEGETANKSIEGED: 28.0,
    UnitID.SIEGETANK: 22.0,
    UnitID.WARPPRISM: 30.0,
    UnitID.COLOSSUS: 26.0,
    UnitID.IMMORTAL: 20.0,
    UnitID.VIKINGFIGHTER: 34.0,
    UnitID.LIBERATORAG: 36.0,
    UnitID.LIBERATOR: 30.0,
    UnitID.BATTLECRUISER: 30.0,
    UnitID.CARRIER: 30.0,
    UnitID.ORACLE: 26.0,
    UnitID.MUTALISK: 24.0,
    UnitID.BANELING: 36.0,
}

SPECIAL_COMBAT_TYPES: set[UnitID] = {
    UnitID.VOIDRAY,
    UnitID.CARRIER,
    UnitID.ORACLE,
    UnitID.BANSHEE,
    UnitID.DISRUPTOR,
    UnitID.WIDOWMINE,
    UnitID.WIDOWMINEBURROWED,
    UnitID.LURKERMP,
    UnitID.LURKERMPBURROWED,
    UnitID.BANELING,
}

_SEARCH_ANGLES_RAD: tuple[float, ...] = tuple(
    math.radians(deg) for deg in (0, 30, -30, 60, -60, 90, -90, 120, -120)
)


def _is_threat(enemy: Unit) -> bool:
    return enemy.can_attack or enemy.type_id in SPECIAL_COMBAT_TYPES


def _weighted_retreat_point(
    bot,
    unit: Unit,
    threats: list[Unit],
    distance: float,
    fallback: Point2,
    check_midpoint: bool = True,
) -> Point2:
    """Compute a pathable retreat/blink point weighted away from the closest threats."""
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
    distances = (distance,) if check_midpoint else (distance, distance * 0.72)

    for dist_try in distances:
        best_pt: Point2 | None = None
        best_fb_dist = 1e9

        for idx, offset in enumerate(_SEARCH_ANGLES_RAD):
            ang = base_angle + offset
            cand = Point2(
                (unit.position.x + dist_try * math.cos(ang), unit.position.y + dist_try * math.sin(ang))
            )
            if not bot.in_pathing_grid(cand):
                continue
            if check_midpoint:
                mid = Point2(
                    (
                        unit.position.x + 0.5 * dist_try * math.cos(ang),
                        unit.position.y + 0.5 * dist_try * math.sin(ang),
                    )
                )
                if not bot.in_pathing_grid(mid):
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

    return Point2((unit.position.x + distance * ux, unit.position.y + distance * uy))


def _estimate_shot_damage(stalker: Unit, enemy: Unit) -> float:
    """Estimate single-shot Stalker damage against an enemy (including upgrades & armor)."""
    try:
        dmg = stalker.calculate_damage_vs_target(enemy, include_overkill_damage=True)[0]
        if dmg > 0:
            return float(dmg)
    except Exception:
        pass
    base = 13.0 + stalker.attack_upgrade_level
    if enemy.is_armored:
        base += 5.0 + stalker.attack_upgrade_level
    armor = enemy.shield_upgrade_level if enemy.shield > 0 else (enemy.armor + enemy.armor_upgrade_level)
    return max(1.0, base - armor)


class StalkerSkill(UnitSkill):
    name = "stalker"
    unit_types = (UnitID.STALKER,)

    def __init__(self) -> None:
        self._blink_ready_at: dict[int, float] = {}
        self._prev_ehp: dict[int, float] = {}
        self._last_hit_at: dict[int, float] = {}
        self._prev_enemy_pos: dict[int, tuple[Point2, float]] = {}

    def _update_tracking(
        self, units: list[Unit], enemies: list[Unit], now: float
    ) -> tuple[dict[int, float], dict[int, tuple[float, float]]]:
        """Prune dead-unit state, track per-step damage taken, and estimate enemy velocities."""
        live_tags = {u.tag for u in units}
        for store in (self._blink_ready_at, self._prev_ehp, self._last_hit_at):
            for tag in list(store.keys()):
                if tag not in live_tags:
                    del store[tag]

        ehp_lost_map: dict[int, float] = {}
        for u in units:
            cur_ehp = float(u.health + u.shield)
            lost = max(0.0, self._prev_ehp.get(u.tag, cur_ehp) - cur_ehp)
            ehp_lost_map[u.tag] = lost
            self._prev_ehp[u.tag] = cur_ehp
            if lost >= 2.0:
                self._last_hit_at[u.tag] = now

        live_enemy_tags = {e.tag for e in enemies}
        for tag in list(self._prev_enemy_pos.keys()):
            if tag not in live_enemy_tags:
                del self._prev_enemy_pos[tag]

        enemy_vel: dict[int, tuple[float, float]] = {}
        for e in enemies:
            prev = self._prev_enemy_pos.get(e.tag)
            vx, vy = 0.0, 0.0
            if prev is not None:
                prev_pos, prev_t = prev
                dt = now - prev_t
                if 0.05 <= dt <= 1.0:
                    raw_vx = (e.position.x - prev_pos.x) / dt
                    raw_vy = (e.position.y - prev_pos.y) / dt
                    if math.hypot(raw_vx, raw_vy) <= max(1.0, float(e.real_speed) + 1.5):
                        vx, vy = raw_vx, raw_vy
            enemy_vel[e.tag] = (vx, vy)
            self._prev_enemy_pos[e.tag] = (e.position, now)

        return ehp_lost_map, enemy_vel

    @staticmethod
    def _radial_speed(unit: Unit, enemy: Unit, enemy_vel: dict[int, tuple[float, float]]) -> float:
        """Positive if enemy is moving away from unit, negative if approaching."""
        vx, vy = enemy_vel.get(enemy.tag, (0.0, 0.0))
        dx = enemy.position.x - unit.position.x
        dy = enemy.position.y - unit.position.y
        d = math.hypot(dx, dy)
        return 0.0 if d < 0.05 else (vx * dx + vy * dy) / d

    @staticmethod
    def _intercept_point(bot, enemy: Unit, enemy_vel: dict[int, tuple[float, float]], lead_s: float = 0.55) -> Point2:
        vx, vy = enemy_vel.get(enemy.tag, (0.0, 0.0))
        cand = Point2((enemy.position.x + vx * lead_s, enemy.position.y + vy * lead_s))
        return cand if bot.in_pathing_grid(cand) else enemy.position

    def _try_cleanup_blink(self, bot, u: Unit, lead_pt: Point2, preferred_hop: float, now: float) -> bool:
        """Fan-search a pathable Blink landing toward a lone cleanup target."""
        base_ang = math.atan2(lead_pt.y - u.position.y, lead_pt.x - u.position.x)
        for hop in (preferred_hop, 7.5, 5.5):
            for d_ang in (0.0, 0.45, -0.45):
                cand = Point2(
                    (u.position.x + hop * math.cos(base_ang + d_ang), u.position.y + hop * math.sin(base_ang + d_ang))
                )
                if bot.in_pathing_grid(cand):
                    u(AbilityId.EFFECT_BLINK_STALKER, cand)
                    self._blink_ready_at[u.tag] = now + 7.1
                    return True
        return False

    def _try_defensive_blink(
        self,
        bot,
        ctx: SkillContext,
        u: Unit,
        threats: list[Unit],
        charged_vr: list[Unit],
        near_vr: list[Unit],
        *,
        shield_frac: float,
        hp_frac: float,
        ehp_lost: float,
        recently_hit: bool,
        now: float,
    ) -> bool:
        """Damage-reactive defensive Blink away from lethal threats."""
        blink_threats: list[Unit] | None = None
        blink_dist = 4.5
        if charged_vr and ((ehp_lost >= 8.0 and shield_frac < 0.80) or shield_frac < 0.58):
            blink_threats, blink_dist = charged_vr, 7.5
        elif near_vr and ((ehp_lost >= 10.0 and shield_frac < 0.50) or (shield_frac < 0.28 and hp_frac < 0.92)):
            blink_threats, blink_dist = near_vr, 7.0
        elif threats and (
            (ehp_lost >= 20.0 and shield_frac < 0.45)
            or (recently_hit and shield_frac < 0.28)
            or (shield_frac < 0.18 and hp_frac < 0.90)
        ):
            close_threats = [e for e in threats if u.distance_to(e) <= effective_range(e, u) + 2.2]
            blink_threats, blink_dist = (close_threats or threats), 4.5

        if blink_threats is None:
            return False
        blink_pos = _weighted_retreat_point(
            bot, u, blink_threats, distance=blink_dist, fallback=ctx.retreat_point, check_midpoint=False
        )
        u(AbilityId.EFFECT_BLINK_STALKER, blink_pos)
        self._blink_ready_at[u.tag] = now + 7.1
        self._last_hit_at[u.tag] = -10.0
        return True

    @staticmethod
    def _try_survival_retreat(
        bot,
        ctx: SkillContext,
        u: Unit,
        danger_threats: list[Unit],
        charged_vr: list[Unit],
        *,
        shield_frac: float,
        hp_frac: float,
        recently_hit: bool,
        vr_ready_cd: float,
        base_ready_cd: float,
    ) -> bool:
        """Walk wounded Stalker back when Blink is unavailable and survival is threatened."""
        if charged_vr and shield_frac < 0.15 and hp_frac < 0.70 and recently_hit:
            u.move(_weighted_retreat_point(bot, u, charged_vr, distance=5.0, fallback=ctx.retreat_point))
            return True
        if shield_frac < 0.05 and hp_frac < 0.50 and recently_hit:
            u.move(_weighted_retreat_point(bot, u, danger_threats, distance=4.0, fallback=ctx.retreat_point))
            return True
        if shield_frac < 0.15 and hp_frac < 0.85 and u.weapon_cooldown > (vr_ready_cd if charged_vr else base_ready_cd):
            u.move(_weighted_retreat_point(bot, u, danger_threats, distance=3.8, fallback=ctx.retreat_point))
            return True
        return False

    def _try_offensive_blink(
        self,
        bot,
        u: Unit,
        target: Unit,
        threats: list[Unit],
        enemies: list[Unit],
        charged_vr: list[Unit],
        near_vr: list[Unit],
        enemy_vel: dict[int, tuple[float, float]],
        *,
        shield_frac: float,
        hp_frac: float,
        recently_hit: bool,
        is_lone_cleanup: bool,
        target_rad: float,
        dist: float,
        rng: float,
        target_e_rng: float,
        now: float,
    ) -> bool:
        """Safe offensive chase Blink onto retreating out-ranged targets or lone cleanup enemies."""
        if (
            not charged_vr
            and not near_vr
            and not recently_hit
            and target.type_id != UnitID.VOIDRAY
            and target_e_rng < rng - 1.2
            and shield_frac >= 0.88
            and hp_frac >= 0.95
            and target_rad > 1.6
            and dist > rng + 1.2
        ):
            lead_pt = self._intercept_point(bot, target, enemy_vel, 0.6)
            hop = min(6.5, max(2.5, dist - max(target_e_rng + 1.15, rng - 0.85)))
            chase_blink = u.position.towards(lead_pt, hop)
            if bot.in_pathing_grid(chase_blink) and all(
                chase_blink.distance_to(e.position) > effective_range(e, u) + 1.0 for e in threats
            ):
                u(AbilityId.EFFECT_BLINK_STALKER, chase_blink)
                self._blink_ready_at[u.tag] = now + 7.1
                return True
        elif is_lone_cleanup and shield_frac >= 0.30 and dist > rng + 0.4:
            lead_pt = self._intercept_point(bot, target, enemy_vel, 0.65)
            return self._try_cleanup_blink(bot, u, lead_pt, min(7.5, max(2.5, dist - (rng - 2.0))), now)
        elif (
            target_rad > 1.1
            and not charged_vr
            and len(enemies) <= 2
            and shield_frac > 0.82
            and hp_frac > 0.90
            and dist > rng + 1.6
        ):
            lead_pt = self._intercept_point(bot, target, enemy_vel, 0.65)
            chase_blink = u.position.towards(lead_pt, min(7.0, dist - rng + 2.5))
            if bot.in_pathing_grid(chase_blink):
                u(AbilityId.EFFECT_BLINK_STALKER, chase_blink)
                self._blink_ready_at[u.tag] = now + 7.1
                return True
        return False

    def _execute_cooldown_kite(
        self,
        bot,
        ctx: SkillContext,
        u: Unit,
        target: Unit,
        threats: list[Unit],
        danger_threats: list[Unit],
        charged_vr_kite: list[Unit],
        enemy_vel: dict[int, tuple[float, float]],
        *,
        shield_frac: float,
        recently_hit: bool,
        is_lone_cleanup: bool,
        dist: float,
        rng: float,
        target_e_rng: float,
        target_fleeing: bool,
        target_sprinting_away: bool,
    ) -> None:
        """Standoff kiting & forward stutter-step chase while weapon is on cooldown."""
        if charged_vr_kite and not (is_lone_cleanup and shield_frac >= 0.40):
            u.move(_weighted_retreat_point(bot, u, charged_vr_kite, distance=4.5, fallback=ctx.retreat_point))
            return

        shorter_too_close: list[Unit] = []
        for e in threats:
            e_rng = effective_range(e, u)
            e_rad = self._radial_speed(u, e, enemy_vel)
            if (e_rng < 2.5 and e_rad > 1.0) or (e.type_id != UnitID.VOIDRAY and e_rad > 2.2 and not recently_hit):
                continue
            u_rng = effective_range(u, e)
            if e_rng < u_rng - 0.4:
                desired = (
                    min(u_rng - 0.9, e_rng + (3.9 if e.real_speed > 3.8 else 3.5))
                    if e_rng < 2.5
                    else min(u_rng - 0.65, e_rng + 0.95)
                )
                if u.distance_to(e) < desired:
                    shorter_too_close.append(e)
            elif e.type_id == UnitID.VOIDRAY and u.distance_to(e) < u_rng - 0.35:
                if not (is_lone_cleanup and shield_frac >= 0.40):
                    shorter_too_close.append(e)

        if shorter_too_close:
            u.move(_weighted_retreat_point(bot, u, shorter_too_close, distance=2.5, fallback=ctx.retreat_point))
        elif target_fleeing and (
            (target_e_rng < 2.5 and dist > 4.0)
            or (is_lone_cleanup and dist > 4.5)
            or (
                target.type_id != UnitID.VOIDRAY
                and target_sprinting_away
                and not recently_hit
                and dist > max(target_e_rng + 0.8, rng - 1.2)
            )
            or dist > rng - 0.2
        ):
            u.move(self._intercept_point(bot, target, enemy_vel, 0.6))
        elif dist > rng - 0.25:
            u.move(target.position)
        elif shield_frac < 0.40 and danger_threats:
            u.move(_weighted_retreat_point(bot, u, danger_threats, distance=2.2, fallback=ctx.retreat_point))
        else:
            u.attack(target)

    def execute(self, ctx: SkillContext) -> None:
        units = list(ctx.units)
        if not units:
            return
        enemies = [e for e in ctx.enemies if can_shoot_target(units[0], e)]
        if not enemies:
            for u in units:
                if u.distance_to(ctx.target) > 4.0:
                    u.attack(ctx.target)
            return

        bot = ctx.bot
        now = bot.time
        has_blink = bot.already_pending_upgrade(UpgradeId.BLINKTECH) >= 1.0
        game_step = float(getattr(getattr(bot, "client", None), "game_step", 4))
        melee_ready_cd, ranged_ready_cd, vr_ready_cd = game_step + 2.5, game_step + 1.5, max(2.0, game_step - 0.5)

        ehp_lost_map, enemy_vel = self._update_tracking(units, enemies, now)
        squad_center = Point2(
            (sum(u.position.x for u in units) / len(units), sum(u.position.y for u in units) / len(units))
        )
        dmg_cache = {e.tag: _estimate_shot_damage(units[0], e) for e in enemies}
        assigned_damage: dict[int, float] = {}
        is_lone_cleanup = len(enemies) == 1 and len(units) >= 3
        has_friendly_colossus = any(a.type_id == UnitID.COLOSSUS for a in ctx.allies)
        danger_zones = collect_danger_effects(bot)

        for u in sorted(units, key=lambda s: (s.weapon_cooldown > melee_ready_cd, s.weapon_cooldown, s.tag)):
            nearby = [e for e in enemies if u.distance_to(e) <= 15.0]
            blink_off_cd = has_blink and now >= self._blink_ready_at.get(u.tag, 0.0)
            shield_frac = u.shield / max(1.0, u.shield_max)
            hp_frac = u.health / max(1.0, u.health_max)
            ehp_lost = ehp_lost_map.get(u.tag, 0.0)
            recently_hit = (now - self._last_hit_at.get(u.tag, -10.0)) <= 0.65

            if not nearby:
                closest_e = min(enemies, key=lambda e: u.distance_to(e))
                fleeing = self._radial_speed(u, closest_e, enemy_vel) > 1.0
                lead_pt = self._intercept_point(bot, closest_e, enemy_vel, 0.7) if fleeing else closest_e.position
                if blink_off_cd and is_lone_cleanup and shield_frac >= 0.45 and not recently_hit:
                    if self._try_cleanup_blink(bot, u, lead_pt, min(7.5, max(2.5, u.distance_to(closest_e) - 5.0)), now):
                        continue
                u.move(lead_pt) if fleeing else u.attack(closest_e.position)
                continue

            threats = [e for e in nearby if _is_threat(e)]
            has_ranged_threat = any(effective_range(e, u) >= 2.5 for e in threats)
            charged_vr = [
                e for e in threats
                if e.type_id == UnitID.VOIDRAY and e.has_buff(BuffId.VOIDRAYSWARMDAMAGEBOOST) and u.distance_to(e) <= 8.5
            ]
            charged_vr_kite = [e for e in charged_vr if u.distance_to(e) <= 8.2]
            near_vr = [e for e in threats if e.type_id == UnitID.VOIDRAY and u.distance_to(e) <= 8.5]

            # 1. Damage-reactive defensive Blink
            if blink_off_cd and self._try_defensive_blink(
                bot, ctx, u, threats, charged_vr, near_vr,
                shield_frac=shield_frac, hp_frac=hp_frac, ehp_lost=ehp_lost, recently_hit=recently_hit, now=now,
            ):
                continue

            # 1b. Step out of incoming Corrosive Bile / Psi Storm / Nuke zones (saves Blink for focus-fire)
            if danger_zones:
                dodge_pt = dodge_effect_point(bot, u, danger_zones, ctx.retreat_point)
                if dodge_pt is not None:
                    u.move(dodge_pt)
                    continue

            # 2. Critical survival retreat when Blink is unavailable
            base_ready_cd = ranged_ready_cd if has_ranged_threat else melee_ready_cd
            danger_threats = [e for e in threats if u.distance_to(e) <= effective_range(e, u) + 1.4]
            if len(units) > 1 and danger_threats and self._try_survival_retreat(
                bot, ctx, u, danger_threats, charged_vr,
                shield_frac=shield_frac, hp_frac=hp_frac, recently_hit=recently_hit,
                vr_ready_cd=vr_ready_cd, base_ready_cd=base_ready_cd,
            ):
                continue

            # 3. Coordinated squad focus-fire with anti-overkill tracking
            target = self._pick_squad_target(
                u, nearby, squad_center, dmg_cache, assigned_damage, len(threats), has_friendly_colossus
            )
            if target is None:
                closest_e = min(nearby, key=lambda e: u.distance_to(e))
                fleeing = self._radial_speed(u, closest_e, enemy_vel) > 1.0
                lead_pt = self._intercept_point(bot, closest_e, enemy_vel, 0.7) if fleeing else closest_e.position
                if blink_off_cd and is_lone_cleanup and shield_frac >= 0.30 and u.distance_to(closest_e) > 8.0:
                    if self._try_cleanup_blink(bot, u, lead_pt, min(7.5, max(2.5, u.distance_to(closest_e) - 5.0)), now):
                        continue
                u.move(lead_pt) if fleeing else u.attack(closest_e)
                continue

            dist = u.distance_to(target)
            rng = effective_range(u, target)
            target_e_rng = effective_range(target, u)
            target_rad = self._radial_speed(u, target, enemy_vel)
            target_fleeing = target_rad > 1.1
            target_sprinting_away = target_rad > 2.2

            if blink_off_cd and self._try_offensive_blink(
                bot, u, target, threats, enemies, charged_vr, near_vr, enemy_vel,
                shield_frac=shield_frac, hp_frac=hp_frac, recently_hit=recently_hit,
                is_lone_cleanup=is_lone_cleanup, target_rad=target_rad, dist=dist, rng=rng,
                target_e_rng=target_e_rng, now=now,
            ):
                continue

            # 4. Fire window
            melee_danger = shield_frac < 0.50 and any(
                effective_range(e, u) < 2.5 and self._radial_speed(u, e, enemy_vel) <= 0.8 and u.distance_to(e) < effective_range(e, u) + 0.65
                for e in threats
            )
            vr_kite_active = bool(charged_vr) and not (is_lone_cleanup and shield_frac >= 0.40)
            unit_ready_cd = vr_ready_cd if vr_kite_active else (2.5 if melee_danger else base_ready_cd)
            approach_loops = max(0.0, dist - (rng - 0.15)) / max(0.05, u.real_speed / 22.4)
            can_fire_now = u.weapon_cooldown <= unit_ready_cd
            should_step_in = (
                not vr_kite_active and not melee_danger and dist > rng
                and u.weapon_cooldown <= base_ready_cd + min(approach_loops, 10.0)
            )
            if can_fire_now or should_step_in:
                if target_fleeing and dist > rng + (0.0 if target_e_rng >= 2.5 else -0.15):
                    u.move(self._intercept_point(bot, target, enemy_vel, 0.6))
                else:
                    u.attack(target)
                    if can_fire_now and dist <= rng + 0.35:
                        assigned_damage[target.tag] = assigned_damage.get(target.tag, 0.0) + dmg_cache[target.tag]
                continue

            # 5. Weapon on cooldown: standoff kiting & forward chase
            self._execute_cooldown_kite(
                bot, ctx, u, target, threats, danger_threats, charged_vr_kite, enemy_vel,
                shield_frac=shield_frac, recently_hit=recently_hit, is_lone_cleanup=is_lone_cleanup,
                dist=dist, rng=rng, target_e_rng=target_e_rng,
                target_fleeing=target_fleeing, target_sprinting_away=target_sprinting_away,
            )

    @staticmethod
    def _pick_squad_target(
        unit: Unit,
        nearby: list[Unit],
        squad_center: Point2,
        dmg_cache: dict[int, float],
        assigned_damage: dict[int, float],
        combat_nearby_count: int,
        has_friendly_colossus: bool = False,
    ) -> Unit | None:
        best: Unit | None = None
        best_score = -1e9

        for e in nearby:
            dist = unit.distance_to(e)
            rng = effective_range(unit, e)
            is_medivac_cleanup = e.type_id == UnitID.MEDIVAC and combat_nearby_count <= 5
            is_colossus_hunter = has_friendly_colossus and e.type_id in (
                UnitID.VIKINGFIGHTER,
                UnitID.CORRUPTOR,
                UnitID.TEMPEST,
            )
            max_extra = 8.0 if (is_medivac_cleanup or is_colossus_hunter) else 4.5
            if dist > rng + max_extra:
                continue

            hp_max = max(1.0, float(e.health_max + e.shield_max))
            cur_hp = float(e.health + e.shield)
            rem_hp = cur_hp - assigned_damage.get(e.tag, 0.0)

            overkill_penalty = -300.0 if rem_hp <= 0.0 else 0.0

            if is_medivac_cleanup:
                range_score = 78.0 - 2.0 * max(0.0, dist - rng)
            elif dist <= rng + 0.15:
                range_score = 60.0
            elif is_colossus_hunter:
                range_score = 42.0 - 4.5 * (dist - rng)
            else:
                range_score = -12.0 * (dist - rng)

            hp_frac = max(0.0, rem_hp) / hp_max
            low_hp_score = 55.0 * (1.0 - hp_frac)
            focus_lock_bonus = 18.0 if (0.0 < rem_hp < hp_max - 1.0) else 0.0
            finish_kill_bonus = 14.0 if (0.0 < rem_hp <= dmg_cache[e.tag]) else 0.0

            type_bonus = STALKER_PRIORITY.get(e.type_id, 0.0)
            if is_colossus_hunter:
                type_bonus += 65.0
            elif e.type_id == UnitID.MEDIVAC and dist <= rng + 0.9:
                type_bonus += 34.0
            elif e.type_id == UnitID.VOIDRAY and e.has_buff(BuffId.VOIDRAYSWARMDAMAGEBOOST):
                type_bonus += 10.0

            tag_bonus = 18.0 if e.is_armored else 0.0
            dist_penalty = -1.2 * squad_center.distance_to(e) - 0.35 * dist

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

