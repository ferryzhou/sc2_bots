"""Isolated Stalker micro skill.

Core behaviors:
- Blink away defensively when shields drop low under fire.
- Range-aware stutter-step / kiting while weapon is on cooldown.
- Focus-fire high-value / low-HP targets (Medivac, Raven, Siege Tank, Void Ray, Banshee).
- Prismatic Alignment awareness: disengage/blink out of charged Void Ray beams.
"""

from sc2.ids.ability_id import AbilityId
from sc2.ids.buff_id import BuffId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.ids.upgrade_id import UpgradeId

from bot.skills.base import UnitSkill, can_shoot_target, effective_range, pick_best_target, step_away_point
from bot.types import SkillContext

STALKER_PRIORITY: dict[UnitID, float] = {
    UnitID.MEDIVAC: 28.0,
    UnitID.RAVEN: 32.0,
    UnitID.BANSHEE: 30.0,
    UnitID.VOIDRAY: 26.0,
    UnitID.SIEGETANKSIEGED: 28.0,
    UnitID.SIEGETANK: 22.0,
    UnitID.WARPPRISM: 28.0,
    UnitID.COLOSSUS: 26.0,
    UnitID.IMMORTAL: 20.0,
    UnitID.VIKINGFIGHTER: 22.0,
    UnitID.LIBERATORAG: 24.0,
    UnitID.BATTLECRUISER: 30.0,
    UnitID.CARRIER: 30.0,
    UnitID.ORACLE: 26.0,
    UnitID.MUTALISK: 24.0,
    UnitID.BANELING: 32.0,
}


class StalkerSkill(UnitSkill):
    name = "stalker"
    unit_types = (UnitID.STALKER,)

    def __init__(self) -> None:
        self._blink_ready_at: dict[int, float] = {}

    def execute(self, ctx: SkillContext) -> None:
        units = ctx.units
        if not units:
            return
        enemies = [e for e in ctx.enemies if can_shoot_target(units[0], e)]
        if not enemies:
            for u in units:
                if u.distance_to(ctx.target) > 4.0:
                    u.attack(ctx.target)
            return

        has_blink = ctx.bot.already_pending_upgrade(UpgradeId.BLINKTECH) >= 1.0
        now = ctx.bot.time

        for u in units:
            nearby = [e for e in enemies if u.distance_to(e) <= 13.0]
            if not nearby:
                u.attack(ctx.target)
                continue

            # 1. Defensive Blink when low shields or caught in Prismatic Alignment beam
            charged_vr = [
                e for e in nearby
                if e.type_id == UnitID.VOIDRAY
                and e.has_buff(BuffId.VOIDRAYSWARMDAMAGEBOOST)
                and u.distance_to(e) <= 8.5
            ]
            blink_off_cd = has_blink and now >= self._blink_ready_at.get(u.tag, 0.0)
            shield_frac = u.shield / max(1.0, u.shield_max)
            hp_frac = u.health / max(1.0, u.health_max)

            if blink_off_cd and (
                (shield_frac < 0.22 and hp_frac < 0.90)
                or (charged_vr and shield_frac < 0.55)
            ):
                blink_pos = step_away_point(u, charged_vr or nearby, distance=7.5, fallback=ctx.retreat_point)
                u(AbilityId.EFFECT_BLINK_STALKER, blink_pos)
                self._blink_ready_at[u.tag] = now + 7.2
                continue

            # 2. If charged Void Ray is beaming us and weapon on cooldown, pull back out of beam range
            if charged_vr and u.weapon_cooldown > 0:
                u.move(step_away_point(u, charged_vr, distance=4.5, fallback=ctx.retreat_point))
                continue

            # 3. Low-shield step-back (preserve Stalkers so shields regenerate)
            if shield_frac < 0.15 and hp_frac < 0.85 and u.weapon_cooldown > 0:
                u.move(step_away_point(u, nearby, distance=4.0, fallback=ctx.retreat_point))
                continue

            # 4. Target selection
            target = pick_best_target(
                u,
                nearby,
                priority_bonus=STALKER_PRIORITY,
                prefer_armored=True,
                max_extra_range=4.5,
            )
            if target is None:
                u.attack(ctx.target)
                continue

            dist = u.distance_to(target)
            rng = effective_range(u, target)

            # 5. Shoot when weapon is ready and in range (or step in)
            if u.weapon_cooldown <= 2.0:
                u.attack(target)
                continue

            # 6. While weapon on cooldown: kite back against shorter-range threats,
            #    or close distance against longer-range threats (e.g. Siege Tanks)
            enemy_rng = max(target.ground_range, 1.0) + u.radius + target.radius
            if enemy_rng < rng - 0.5 and dist < rng - 0.6:
                u.move(step_away_point(u, [target], distance=2.5, fallback=ctx.retreat_point))
            elif dist > rng:
                u.move(target.position)
            elif shield_frac < 0.40:
                u.move(step_away_point(u, nearby, distance=2.5, fallback=ctx.retreat_point))
            else:
                u.attack(target)
