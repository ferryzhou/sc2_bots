"""Isolated Adept micro skill.

Core behaviors:
- Focus-fires Light ground targets (Zerglings, Banelings, Marines, Zealots, Workers, Hydralisks)
  where Adepts deal bonus Light damage, with shared per-tick anti-overkill tracking
  (`get_tick_damage_ledger`, strictly write-gated when firing).
- Psionic Transfer (Shade) kiting (`AbilityId.ADEPTPHASESHIFT_ADEPTPHASESHIFT`) strictly
  gated on `weapon_cooldown > ready_cd` to escape Ling/Bane surrounds, plus `ADEPTPHASESHIFT`
  unit routing for real-game `CombatCoordinator` compatibility.
- Stutter-steps cleanly on weapon cooldown (`weapon_cooldown > ready_cd`) away from
  close melee threats using `safe_retreat_point` and dodges AoE danger zones (including Novas).
"""

from sc2.ids.ability_id import AbilityId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.unit import Unit

from bot.skills.base import (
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

SHADE_COOLDOWN_S = 11.0


def _in_adept_range(adept: Unit, enemy: Unit) -> bool:
    fn = getattr(adept, "target_in_range", None)
    if callable(fn):
        try:
            return bool(fn(enemy, bonus_distance=0.5))
        except Exception:
            pass
    return adept.distance_to(enemy) <= effective_range(adept, enemy) + 0.5


class AdeptSkill(UnitSkill):
    name = "adept"
    unit_types = (UnitID.ADEPT, UnitID.ADEPTPHASESHIFT)

    def __init__(self) -> None:
        self._shade_ready_at: dict[int, float] = {}
        self._dmg_tracker = DamageTracker()

    def execute(self, ctx: SkillContext) -> None:
        adepts = [u for u in ctx.units if u.type_id == UnitID.ADEPT]
        shades = [u for u in ctx.units if u.type_id == UnitID.ADEPTPHASESHIFT]
        if not adepts and not shades:
            return

        bot = ctx.bot
        now = float(getattr(bot, "time", 0.0))
        for tag, ready_at in list(self._shade_ready_at.items()):
            if now >= ready_at + 5.0:
                self._shade_ready_at.pop(tag, None)

        ground_enemies = [
            e
            for e in ctx.enemies
            if not e.is_flying
            and getattr(e, "type_id", None) != UnitID.DISRUPTORPHASED
            and (not getattr(e, "is_cloaked", False) or getattr(e, "is_revealed", True))
        ]

        # Handle real-game ADEPTPHASESHIFT shades if present in ctx.units (never assumed in Arena)
        if shades:
            for shade in shades:
                near_threats = [
                    e
                    for e in ground_enemies
                    if getattr(e, "can_attack_ground", True) and shade.distance_to(e) <= 6.0
                ]
                if near_threats:
                    shade.move(safe_retreat_point(bot, shade, near_threats, distance=4.5, fallback=ctx.retreat_point))
                else:
                    shade.move(ctx.retreat_point)

        if not adepts:
            return

        if not ground_enemies:
            for adept in adepts:
                if adept.distance_to(ctx.target) > 3.5:
                    adept.attack(ctx.target)
            return

        game_step = float(getattr(getattr(bot, "client", None), "game_step", 4))
        ready_cd = game_step + 2.0

        self._dmg_tracker.update(adepts, now, min_delta=2.0, ttl=5.0)
        danger_zones = collect_danger_effects(bot, ctx.enemies, include_novas=True)
        ledger = get_tick_damage_ledger(bot)

        healthy_allies = sum(
            1
            for a in adepts
            if getattr(a, "shield_percentage", a.shield / max(1.0, a.shield_max)) >= 0.25
            or getattr(a, "health_percentage", a.health / max(1.0, a.health_max)) >= 0.70
        )

        # Process ready-to-fire Adepts first for exact shared overkill tracking
        adepts_sorted = sorted(
            adepts,
            key=lambda a: (float(getattr(a, "weapon_cooldown", 0.0)) > ready_cd, float(getattr(a, "weapon_cooldown", 0.0)), a.tag),
        )

        for adept in adepts_sorted:
            # 0. Dodge active AoE danger zones (Corrosive Bile / Psi Storm / Nuke / Nova)
            if danger_zones:
                dodge_pt = dodge_effect_point(bot, adept, danger_zones, ctx.retreat_point)
                if dodge_pt is not None:
                    adept.move(dodge_pt)
                    continue

            w_cd = float(getattr(adept, "weapon_cooldown", 0.0))
            shield_frac = float(getattr(adept, "shield_percentage", adept.shield / max(1.0, adept.shield_max)))
            hp_frac = float(getattr(adept, "health_percentage", adept.health / max(1.0, adept.health_max)))

            close_melee = [
                e
                for e in ground_enemies
                if getattr(e, "can_attack_ground", True)
                and float(getattr(e, "ground_range", 0.1)) <= 2.0
                and adept.distance_to(e) <= 3.6
            ]
            close_banes = [
                e
                for e in ground_enemies
                if e.type_id == UnitID.BANELING and adept.distance_to(e) <= 2.4
            ]
            close_threats = close_melee or close_banes

            # 1. Critically wounded pull-back ONLY vs melee threats on cooldown when healthy allies remain
            if (
                close_threats
                and healthy_allies >= 2
                and shield_frac < 0.10
                and hp_frac < 0.55
                and w_cd > ready_cd
            ):
                adept.move(safe_retreat_point(bot, adept, close_threats, distance=4.0, fallback=ctx.retreat_point))
                continue

            # 2. Psionic Transfer (Shade) kiting strictly gated on weapon_cooldown > ready_cd
            #    when trapped in melee surround (3+ close melee threats and <25% shields)
            shade_ready = callable(adept) and now >= self._shade_ready_at.get(adept.tag, 0.0)
            if (
                w_cd > ready_cd
                and shade_ready
                and len(close_melee) >= 3
                and shield_frac < 0.25
            ):
                shade_pt = safe_retreat_point(bot, adept, close_melee, distance=10.0, fallback=ctx.retreat_point)
                adept(AbilityId.ADEPTPHASESHIFT_ADEPTPHASESHIFT, shade_pt)
                self._shade_ready_at[adept.tag] = now + SHADE_COOLDOWN_S
                continue

            # 3. Stutter-step away from close melee/Baneling threats ONLY while weapon is on cooldown
            if close_threats and w_cd > ready_cd:
                adept.move(safe_retreat_point(bot, adept, close_threats, distance=3.2, fallback=ctx.retreat_point))
                continue

            # 4. Pick best target in range (Light bonus + shared overkill awareness)
            in_range = [e for e in ground_enemies if _in_adept_range(adept, e) and can_shoot_target(adept, e)]
            if in_range:
                light_in_range = [e for e in in_range if getattr(e, "is_light", False) or e.type_id in LIGHT_PRIORITY_TARGETS]
                pool = light_in_range or in_range

                best: Unit | None = None
                best_score = -1e9
                for e in pool:
                    dist = adept.distance_to(e)
                    est_dmg = estimate_unit_damage(adept, e)
                    cur_hp = float(e.health + e.shield)
                    hp_max = max(1.0, float(e.health_max + e.shield_max))
                    rem_hp = cur_hp - ledger.get(e.tag, 0.0)

                    overkill_pen = -300.0 if rem_hp <= 0.0 else 0.0
                    low_hp = 55.0 * (1.0 - max(0.0, rem_hp) / hp_max)
                    kill_bonus = 20.0 if (0.0 < rem_hp <= est_dmg) else 0.0
                    score = low_hp + kill_bonus + overkill_pen - 2.0 * dist
                    if score > best_score:
                        best_score = score
                        best = e

                if best is not None:
                    adept.attack(best)
                    rng = effective_range(adept, best)
                    if w_cd <= ready_cd and adept.distance_to(best) <= rng + 0.35:
                        record_assigned_damage(ledger, best.tag, estimate_unit_damage(adept, best))
                    continue

            # 5. Out of range: attack closest light/low-hp target so Adept fires the instant it enters range
            nearby = [e for e in ground_enemies if adept.distance_to(e) <= 14.0]
            if nearby:
                target = min(
                    nearby,
                    key=lambda e: (
                        0 if (getattr(e, "is_light", False) or e.type_id in LIGHT_PRIORITY_TARGETS) else 1,
                        adept.distance_to(e),
                        e.health + e.shield,
                    ),
                )
                adept.attack(target)
                continue

            if adept.distance_to(ctx.target) > 3.5:
                adept.attack(ctx.target)
