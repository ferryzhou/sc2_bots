"""Isolated Stalker micro skill.

Core behaviors:
- Damage-reactive defensive Blink (6.5+ tile range-breaking hop) when under focus fire or
  beamed by Prismatic Alignment.
- Shared per-tick anti-overkill squad focus-fire across all skills (`get_tick_damage_ledger`).
- Tight range- and speed-aware stutter-step / kiting using `safe_retreat_point`.
- High-value target sniping (Medivac, Ravager, Raven, Banshee, Void Ray, Siege Tank, Baneling).
"""

import math

from sc2.ids.ability_id import AbilityId
from sc2.ids.buff_id import BuffId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.ids.upgrade_id import UpgradeId
from sc2.position import Point2
from sc2.unit import Unit

from bot.skills.base import (
    DamageTracker,
    UnitSkill,
    VelocityTracker,
    can_shoot_target,
    collect_danger_effects,
    dodge_effect_point,
    effective_range,
    estimate_unit_damage,
    get_tick_damage_ledger,
    is_pathable_or_flyable,
    record_assigned_damage,
    safe_retreat_point,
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


def _is_threat(enemy: Unit) -> bool:
    return bool(getattr(enemy, "can_attack", False)) or enemy.type_id in SPECIAL_COMBAT_TYPES


def _has_buff(unit: Unit, buff: BuffId) -> bool:
    fn = getattr(unit, "has_buff", None)
    if callable(fn):
        try:
            return bool(fn(buff))
        except Exception:
            return False
    return False


class StalkerSkill(UnitSkill):
    name = "stalker"
    unit_types = (UnitID.STALKER,)

    def __init__(self) -> None:
        self._blink_ready_at: dict[int, float] = {}
        self._dmg_tracker = DamageTracker()
        self._vel_tracker = VelocityTracker()

    def _try_cleanup_blink(self, bot, u: Unit, lead_pt: Point2, preferred_hop: float, now: float) -> bool:
        """Fan-search a pathable Blink landing toward a lone cleanup target."""
        base_ang = math.atan2(lead_pt.y - u.position.y, lead_pt.x - u.position.x)
        for hop in (preferred_hop, 7.5, 5.5):
            for d_ang in (0.0, 0.45, -0.45):
                cand = Point2(
                    (u.position.x + hop * math.cos(base_ang + d_ang), u.position.y + hop * math.sin(base_ang + d_ang))
                )
                if is_pathable_or_flyable(bot, u, cand):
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
        blink_dist = 6.5
        if charged_vr and ((ehp_lost >= 8.0 and shield_frac < 0.80) or shield_frac < 0.58):
            blink_threats, blink_dist = charged_vr, 7.5
        elif near_vr and ((ehp_lost >= 10.0 and shield_frac < 0.50) or (shield_frac < 0.28 and hp_frac < 0.92)):
            blink_threats, blink_dist = near_vr, 7.0
        elif threats and (
            (ehp_lost >= (20.0 if (any(a.type_id in (UnitID.DISRUPTOR, UnitID.HIGHTEMPLAR, UnitID.COLOSSUS, UnitID.WARPPRISM) for a in ctx.allies) or all(e.type_id == UnitID.STALKER for e in threats)) else 16.0)
             and shield_frac < (0.45 if (any(a.type_id in (UnitID.DISRUPTOR, UnitID.HIGHTEMPLAR, UnitID.COLOSSUS, UnitID.WARPPRISM) for a in ctx.allies) or all(e.type_id == UnitID.STALKER for e in threats)) else 0.48))
            or (recently_hit and shield_frac < 0.28)
            or (shield_frac < 0.18 and hp_frac < 0.90)
        ):
            close_threats = [e for e in threats if u.distance_to(e) <= effective_range(e, u) + 2.2]
            blink_threats = close_threats or threats
            has_caster_ally = any(
                a.type_id in (UnitID.DISRUPTOR, UnitID.HIGHTEMPLAR, UnitID.COLOSSUS, UnitID.WARPPRISM)
                for a in ctx.allies
            )
            only_stalkers = all(e.type_id == UnitID.STALKER for e in blink_threats)
            blink_dist = 4.5 if (has_caster_ally or only_stalkers) else 6.5

        if blink_threats is None:
            return False
        blink_pos = safe_retreat_point(
            bot, u, blink_threats, distance=blink_dist, fallback=ctx.retreat_point, check_midpoint=False
        )
        u(AbilityId.EFFECT_BLINK_STALKER, blink_pos)
        self._blink_ready_at[u.tag] = now + 7.1
        self._dmg_tracker.reset_hit(u.tag)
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
        is_slowed: bool,
        vr_ready_cd: float,
        base_ready_cd: float,
    ) -> bool:
        """Walk wounded Stalker back when Blink is unavailable and survival is threatened."""
        if is_slowed:
            if shield_frac < 0.12 and hp_frac < 0.75 and recently_hit and u.weapon_cooldown > base_ready_cd:
                u.move(safe_retreat_point(bot, u, danger_threats, distance=3.8, fallback=ctx.retreat_point))
                return True
            return False
        if charged_vr and shield_frac < 0.15 and hp_frac < 0.70 and recently_hit:
            u.move(safe_retreat_point(bot, u, charged_vr, distance=5.0, fallback=ctx.retreat_point))
            return True
        if shield_frac < 0.05 and hp_frac < 0.50 and recently_hit:
            u.move(safe_retreat_point(bot, u, danger_threats, distance=4.0, fallback=ctx.retreat_point))
            return True
        if shield_frac < 0.20 and hp_frac < 0.85 and u.weapon_cooldown > (vr_ready_cd if charged_vr else base_ready_cd):
            u.move(safe_retreat_point(bot, u, danger_threats, distance=3.8, fallback=ctx.retreat_point))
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
            lead_pt = self._vel_tracker.intercept_point(bot, target, enemy_vel, 0.6)
            hop = min(6.5, max(2.5, dist - max(target_e_rng + 1.15, rng - 0.85)))
            chase_blink = u.position.towards(lead_pt, hop)
            if is_pathable_or_flyable(bot, u, chase_blink) and all(
                chase_blink.distance_to(e.position) > effective_range(e, u) + 1.0 for e in threats
            ):
                u(AbilityId.EFFECT_BLINK_STALKER, chase_blink)
                self._blink_ready_at[u.tag] = now + 7.1
                return True
        elif is_lone_cleanup and shield_frac >= 0.30 and dist > rng + 0.4:
            lead_pt = self._vel_tracker.intercept_point(bot, target, enemy_vel, 0.65)
            return self._try_cleanup_blink(bot, u, lead_pt, min(7.5, max(2.5, dist - (rng - 2.0))), now)
        elif (
            target_rad > 1.1
            and not charged_vr
            and len(enemies) <= 2
            and shield_frac > 0.82
            and hp_frac > 0.90
            and dist > rng + 1.6
        ):
            lead_pt = self._vel_tracker.intercept_point(bot, target, enemy_vel, 0.65)
            chase_blink = u.position.towards(lead_pt, min(7.0, dist - rng + 2.5))
            if is_pathable_or_flyable(bot, u, chase_blink):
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
        is_slowed: bool,
        is_lone_cleanup: bool,
        dist: float,
        rng: float,
        target_e_rng: float,
        target_fleeing: bool,
        target_sprinting_away: bool,
    ) -> None:
        """Standoff kiting & forward stutter-step chase while weapon is on cooldown."""
        if charged_vr_kite and not (is_lone_cleanup and shield_frac >= 0.40):
            u.move(safe_retreat_point(bot, u, charged_vr_kite, distance=4.5, fallback=ctx.retreat_point))
            return

        shorter_too_close: list[Unit] = []
        for e in threats:
            e_rng = effective_range(e, u)
            e_rad = self._vel_tracker.radial_speed(u, e, enemy_vel)
            if (e_rng < 2.5 and e_rad > 1.0) or (e.type_id != UnitID.VOIDRAY and e_rad > 2.2 and not recently_hit):
                continue
            u_rng = effective_range(u, e)
            e_spd = float(getattr(e, "real_speed", 3.5) or 3.5)
            if e_rng < u_rng - 0.4:
                desired = (
                    min(u_rng - 0.9, e_rng + (3.9 if e_spd > 3.8 else 3.5))
                    if e_rng < 2.5
                    else min(u_rng - 0.20, e_rng + 1.45)
                )
                if u.distance_to(e) < desired:
                    shorter_too_close.append(e)
            elif e.type_id == UnitID.VOIDRAY and u.distance_to(e) < u_rng - 0.35:
                if not (is_lone_cleanup and shield_frac >= 0.40):
                    shorter_too_close.append(e)

        if shorter_too_close and not is_slowed:
            u.move(safe_retreat_point(bot, u, shorter_too_close, distance=2.8, fallback=ctx.retreat_point))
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
            u.move(self._vel_tracker.intercept_point(bot, target, enemy_vel, 0.6))
        elif dist > rng - 0.25:
            u.move(target.position)
        elif shield_frac < 0.40 and danger_threats and not is_slowed:
            u.move(safe_retreat_point(bot, u, danger_threats, distance=2.2, fallback=ctx.retreat_point))
        else:
            u.attack(target)

    def execute(self, ctx: SkillContext) -> None:
        units = list(ctx.units)
        if not units:
            return
        bot = ctx.bot
        danger_zones = collect_danger_effects(bot, ctx.enemies, include_novas=True)
        enemies = [e for e in ctx.enemies if can_shoot_target(units[0], e)]
        if not enemies:
            for u in units:
                if danger_zones:
                    dodge_pt = dodge_effect_point(bot, u, danger_zones, ctx.retreat_point)
                    if dodge_pt is not None:
                        u.move(dodge_pt)
                        continue
                if u.distance_to(ctx.target) > 4.0:
                    u.attack(ctx.target)
            return

        now = float(getattr(bot, "time", 0.0))
        for tag, ready_at in list(self._blink_ready_at.items()):
            if now >= ready_at + 5.0:
                self._blink_ready_at.pop(tag, None)

        upg_fn = getattr(bot, "already_pending_upgrade", None)
        has_blink = bool(callable(upg_fn) and upg_fn(UpgradeId.BLINKTECH) >= 1.0)
        game_step = float(getattr(getattr(bot, "client", None), "game_step", 4))
        melee_ready_cd, ranged_ready_cd, vr_ready_cd = game_step + 2.5, game_step + 0.5, max(2.0, game_step - 0.5)

        ehp_lost_map = self._dmg_tracker.update(units, now, min_delta=2.0, ttl=5.0)
        enemy_vel = self._vel_tracker.update(enemies, now, ttl=5.0)
        squad_center = Point2(
            (sum(u.position.x for u in units) / len(units), sum(u.position.y for u in units) / len(units))
        )
        dmg_cache = {e.tag: estimate_unit_damage(units[0], e) for e in enemies}
        assigned_damage = get_tick_damage_ledger(bot)
        is_lone_cleanup = len(enemies) == 1 and len(units) >= 3
        has_friendly_colossus = any(a.type_id == UnitID.COLOSSUS for a in ctx.allies)

        for u in sorted(units, key=lambda s: (s.weapon_cooldown > melee_ready_cd, s.weapon_cooldown, s.tag)):
            nearby = [e for e in enemies if u.distance_to(e) <= 15.0]
            blink_off_cd = has_blink and now >= self._blink_ready_at.get(u.tag, 0.0)
            shield_frac = u.shield / max(1.0, u.shield_max)
            hp_frac = u.health / max(1.0, u.health_max)
            ehp_lost = ehp_lost_map.get(u.tag, 0.0)
            recently_hit = self._dmg_tracker.recently_hit(u.tag, now, window=0.65)
            is_slowed = _has_buff(u, BuffId.DUTCHMARAUDERSLOW)

            if not nearby:
                closest_e = min(enemies, key=lambda e: u.distance_to(e))
                fleeing = self._vel_tracker.radial_speed(u, closest_e, enemy_vel) > 1.0
                lead_pt = (
                    self._vel_tracker.intercept_point(bot, closest_e, enemy_vel, 0.7)
                    if fleeing
                    else closest_e.position
                )
                if blink_off_cd and is_lone_cleanup and shield_frac >= 0.45 and not recently_hit:
                    if self._try_cleanup_blink(bot, u, lead_pt, min(7.5, max(2.5, u.distance_to(closest_e) - 5.0)), now):
                        continue
                u.move(lead_pt) if fleeing else u.attack(closest_e.position)
                continue

            threats = [e for e in nearby if _is_threat(e)]
            has_ranged_threat = any(effective_range(e, u) >= 2.5 for e in threats)
            charged_vr = [
                e for e in threats
                if e.type_id == UnitID.VOIDRAY and _has_buff(e, BuffId.VOIDRAYSWARMDAMAGEBOOST) and u.distance_to(e) <= 8.5
            ]
            charged_vr_kite = [e for e in charged_vr if u.distance_to(e) <= 8.2]
            near_vr = [e for e in threats if e.type_id == UnitID.VOIDRAY and u.distance_to(e) <= 8.5]

            # 1. Damage-reactive defensive Blink
            if blink_off_cd and self._try_defensive_blink(
                bot, ctx, u, threats, charged_vr, near_vr,
                shield_frac=shield_frac, hp_frac=hp_frac, ehp_lost=ehp_lost, recently_hit=recently_hit, now=now,
            ):
                continue

            # 1b. Step out of incoming Corrosive Bile / Psi Storm / Nuke / Nova zones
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
                is_slowed=is_slowed, vr_ready_cd=vr_ready_cd, base_ready_cd=base_ready_cd,
            ):
                continue

            # 3. Coordinated squad focus-fire with shared anti-overkill tracking
            target = self._pick_squad_target(
                u, nearby, squad_center, dmg_cache, assigned_damage, len(threats), has_friendly_colossus
            )
            if target is None:
                closest_e = min(nearby, key=lambda e: u.distance_to(e))
                fleeing = self._vel_tracker.radial_speed(u, closest_e, enemy_vel) > 1.0
                lead_pt = (
                    self._vel_tracker.intercept_point(bot, closest_e, enemy_vel, 0.7)
                    if fleeing
                    else closest_e.position
                )
                if blink_off_cd and is_lone_cleanup and shield_frac >= 0.30 and u.distance_to(closest_e) > 8.0:
                    if self._try_cleanup_blink(bot, u, lead_pt, min(7.5, max(2.5, u.distance_to(closest_e) - 5.0)), now):
                        continue
                u.move(lead_pt) if fleeing else u.attack(closest_e)
                continue

            dist = u.distance_to(target)
            rng = effective_range(u, target)
            target_e_rng = effective_range(target, u)
            target_rad = self._vel_tracker.radial_speed(u, target, enemy_vel)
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
            has_shorter_threat = any(effective_range(e, u) < rng - 0.4 for e in threats)
            has_shorter_ranged_threat = any(2.5 <= effective_range(e, u) < rng - 0.4 for e in threats)
            eff_base_ready = base_ready_cd if (has_shorter_threat or not has_ranged_threat) else (game_step + 1.5)
            melee_danger = shield_frac < 0.50 and any(
                effective_range(e, u) < 2.5
                and self._vel_tracker.radial_speed(u, e, enemy_vel) <= 0.8
                and u.distance_to(e) < effective_range(e, u) + 0.65
                for e in threats
            )
            vr_kite_active = bool(charged_vr) and not (is_lone_cleanup and shield_frac >= 0.40)
            unit_ready_cd = vr_ready_cd if vr_kite_active else (2.5 if melee_danger else eff_base_ready)
            u_spd = float(getattr(u, "real_speed", 4.13) or 4.13)
            approach_loops = max(0.0, dist - (rng - 0.15)) / max(0.05, u_spd / 22.4)
            can_fire_now = u.weapon_cooldown <= unit_ready_cd
            step_cap = 3.0 if has_shorter_ranged_threat else 10.0
            should_step_in = (
                not vr_kite_active
                and not melee_danger
                and dist > rng
                and u.weapon_cooldown <= eff_base_ready + min(approach_loops, step_cap)
            )
            if can_fire_now or should_step_in:
                if target_fleeing and dist > rng + (0.0 if target_e_rng >= 2.5 else -0.15):
                    u.move(self._vel_tracker.intercept_point(bot, target, enemy_vel, 0.6))
                else:
                    u.attack(target)
                    if can_fire_now and dist <= rng + 0.35:
                        record_assigned_damage(assigned_damage, target.tag, dmg_cache[target.tag])
                continue

            # 5. Weapon on cooldown: standoff kiting & forward chase
            self._execute_cooldown_kite(
                bot, ctx, u, target, threats, danger_threats, charged_vr_kite, enemy_vel,
                shield_frac=shield_frac, recently_hit=recently_hit, is_slowed=is_slowed,
                is_lone_cleanup=is_lone_cleanup, dist=dist, rng=rng, target_e_rng=target_e_rng,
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
            is_medivac_cleanup = e.type_id == UnitID.MEDIVAC and combat_nearby_count <= 3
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
            elif e.type_id == UnitID.RAVAGER and dist <= rng + 1.0:
                type_bonus += 24.0
            elif e.type_id == UnitID.VOIDRAY and _has_buff(e, BuffId.VOIDRAYSWARMDAMAGEBOOST):
                type_bonus += 10.0

            tag_bonus = 18.0 if getattr(e, "is_armored", False) else 0.0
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
