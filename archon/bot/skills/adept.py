"""Isolated Adept micro skill.

Core behaviors:
- Focus-fires Light ground targets (Zerglings, Marines, Zealots, Workers, Hydralisks)
  where Adepts deal bonus Light damage (2-shotting Zerglings), with overkill-aware
  damage allocation so squads delete targets sequentially without wasting volleys.
- Stutter-steps cleanly on weapon cooldown (`weapon_cooldown > ready_cd`) away from
  close melee threats using pathing-grid-safe retreat points—never refusing to shoot
  when the weapon is ready unless critically wounded with healthy allies remaining.
- Advances during weapon cooldown against longer-range targets (e.g. Marines) so
  Adepts maintain high DPS uptime.
"""

import math

from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.position import Point2
from sc2.unit import Unit

from bot.skills.base import UnitSkill, effective_range
from bot.types import SkillContext

LIGHT_PRIORITY_TARGETS = {
    UnitID.ZERGLING,
    UnitID.BANELING,
    UnitID.MARINE,
    UnitID.HYDRALISK,
    UnitID.ZEALOT,
    UnitID.ADEPT,
    UnitID.REAPER,
    UnitID.PROBE,
    UnitID.DRONE,
    UnitID.SCV,
}

_RETREAT_ANGLES_RAD: tuple[float, ...] = tuple(
    math.radians(deg) for deg in (0, 30, -30, 60, -60, 90, -90, 120, -120)
)


def _safe_kite_point(bot, unit: Unit, threats: list[Unit], distance: float, fallback: Point2) -> Point2:
    if not threats:
        return fallback
    vx, vy = 0.0, 0.0
    for t in threats:
        dx = unit.position.x - t.position.x
        dy = unit.position.y - t.position.y
        d = math.hypot(dx, dy)
        if d < 0.05:
            continue
        w = 1.0 / (d * d)
        vx += (dx / d) * w
        vy += (dy / d) * w
    mag = math.hypot(vx, vy)
    if mag < 1e-4:
        return fallback
    base_angle = math.atan2(vy / mag, vx / mag)
    for dist_try in (distance, distance * 0.65):
        for offset in _RETREAT_ANGLES_RAD:
            ang = base_angle + offset
            cand = Point2(
                (unit.position.x + dist_try * math.cos(ang), unit.position.y + dist_try * math.sin(ang))
            )
            if bot.in_pathing_grid(cand):
                return cand
    return fallback


class AdeptSkill(UnitSkill):
    name = "adept"
    unit_types = (UnitID.ADEPT,)

    def execute(self, ctx: SkillContext) -> None:
        adepts = list(ctx.units)
        if not adepts:
            return

        ground_enemies = [
            e
            for e in ctx.enemies
            if not e.is_flying and (not e.is_cloaked or e.is_revealed)
        ]

        if not ground_enemies:
            for adept in adepts:
                if adept.distance_to(ctx.target) > 3.5:
                    adept.attack(ctx.target)
            return

        bot = ctx.bot
        game_step = float(getattr(getattr(bot, "client", None), "game_step", 4))
        ready_cd = game_step + 2.0

        # Track assigned lethal damage this tick so we don't waste 4 volleys on a 10 HP Zergling/Marine
        assigned_dmg: dict[int, float] = {}
        healthy_allies = sum(1 for a in adepts if a.shield_percentage >= 0.25 or a.health_percentage >= 0.70)

        for adept in adepts:
            close_melee = [
                e
                for e in ground_enemies
                if e.can_attack_ground and e.ground_range <= 2.0 and adept.distance_to(e) <= 3.6
            ]

            # 1. Critically wounded pull-back ONLY vs melee threats when healthy allies remain
            if (
                close_melee
                and healthy_allies >= 2
                and adept.shield_percentage < 0.10
                and adept.health_percentage < 0.55
                and adept.weapon_cooldown > ready_cd
            ):
                adept.move(_safe_kite_point(bot, adept, close_melee, distance=4.0, fallback=ctx.retreat_point))
                continue

            # 2. Stutter-step away from close melee threats ONLY while weapon is on cooldown
            if close_melee and adept.weapon_cooldown > ready_cd:
                safe = _safe_kite_point(bot, adept, close_melee, distance=3.2, fallback=ctx.retreat_point)
                adept.move(safe)
                continue

            # 3. Pick best target in range (Light bonus + overkill-aware for fragile <=40 HP, strict focus-fire otherwise)
            in_range = [e for e in ground_enemies if adept.target_in_range(e, bonus_distance=0.5)]
            if in_range:
                light_in_range = [e for e in in_range if e.is_light or e.type_id in LIGHT_PRIORITY_TARGETS]
                pool = light_in_range or in_range
                if any(e.health_max <= 40.0 for e in pool):
                    best: Unit | None = None
                    best_score = -1e9
                    for e in pool:
                        eff_hp = (e.health + e.shield) - assigned_dmg.get(e.tag, 0.0)
                        overkill_pen = -55.0 if (eff_hp <= 0.0 and e.health_max <= 40.0) else 0.0
                        hp_max = max(1.0, float(e.health_max + e.shield_max))
                        low_hp = 55.0 * (1.0 - max(0.0, eff_hp) / hp_max)
                        kill_bonus = 20.0 if (0.0 < eff_hp <= 22.0) else 0.0
                        score = low_hp + kill_bonus + overkill_pen - 2.0 * adept.distance_to(e)
                        if score > best_score:
                            best_score = score
                            best = e
                    if best is not None:
                        assigned_dmg[best.tag] = assigned_dmg.get(best.tag, 0.0) + 22.0
                        adept.attack(best)
                        continue
                else:
                    target = min(pool, key=lambda e: (e.health + e.shield, adept.distance_to(e)))
                    adept.attack(target)
                    continue

            # 4. Out of range: attack closest light/low-hp target so Adept fires the instant it enters range
            nearby = [e for e in ground_enemies if adept.distance_to(e) <= 14.0]
            if nearby:
                target = min(
                    nearby,
                    key=lambda e: (
                        0 if (e.is_light or e.type_id in LIGHT_PRIORITY_TARGETS) else 1,
                        adept.distance_to(e),
                        e.health + e.shield,
                    ),
                )
                adept.attack(target)
                continue

            if adept.distance_to(ctx.target) > 3.5:
                adept.attack(ctx.target)
