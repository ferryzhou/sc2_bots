"""Pure, side-effect-free strategic planner: (MacroSnapshot, EnemyRead) -> Plan.

Because this module has zero SC2 runtime side effects, every strategic invariant
(expansion pacing, worker scaling, anti-air tech switches, gas-float spending)
is tested in <1s by archon/tests/test_invariants.py before touching a game.
"""

from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.ids.upgrade_id import UpgradeId

from bot.types import EnemyRead, MacroSnapshot, Plan, Posture


def compute_plan(snap: MacroSnapshot, intel: EnemyRead) -> Plan:
    """Compute a complete, self-consistent execution plan for the current step."""
    t = snap.time
    total_bases = snap.bases + snap.pending_bases

    # 1. Posture selection
    if not snap.opening_complete and not intel.lethal_home_threat:
        posture = Posture.OPENING
    elif intel.lethal_home_threat:
        posture = Posture.DEFEND
    elif t < 240.0 and intel.seen_early_aggression:
        posture = Posture.HOLD
    else:
        attack_supply = _attack_supply_threshold(snap, intel)
        if snap.army_supply >= attack_supply or snap.supply_used >= 186:
            posture = Posture.ATTACK
        else:
            posture = Posture.MACRO

    # 2. Economic targets (fixes BioBotGod 43-probe cap & Slenderina 07:15 1-base stall)
    # Never freeze natural expansion past 04:00 unless facing an active lethal threat.
    if total_bases < 2:
        desired_bases = 2 if (snap.opening_complete or t >= 210.0) else 1
    elif t < 420.0:
        desired_bases = 3 if (snap.workers >= 34 or snap.minerals >= 600) else 2
    elif t < 660.0:
        desired_bases = 4 if (snap.workers >= 50 or snap.minerals >= 700) else 3
    else:
        desired_bases = min(6, max(4, 3 + int((t - 480.0) // 180.0)))

    # Keep base count at least on par with scouted enemy bases when not under lethal attack
    if not intel.lethal_home_threat and t >= 240.0:
        desired_bases = max(desired_bases, min(6, intel.seen_bases))

    allow_expand = (not intel.lethal_home_threat) and (total_bases < desired_bases)
    # Scale workers cleanly to full saturation (~22/base, capped at 74)
    target_workers = min(74, max(22, total_bases * 22))
    if posture == Posture.HOLD and t < 240.0:
        target_workers = min(target_workers, 26)

    # 3. Tech & counter-composition (fixes VoidrayBot mass-air RoboBay waste)
    mass_air = intel.seen_mass_air
    want_twilight = snap.has_cyber and (t >= 260.0 or total_bases >= 2)
    # Never waste RoboticsBay vs pure/mass air — invest in Stargates + Blink Stalkers instead.
    want_robo_bay = (
        (not mass_air)
        and snap.robos >= 1
        and total_bases >= 2
        and (t >= 340.0 or intel.seen_bio or intel.race in ("Terran", "Zerg"))
    )

    if mass_air:
        target_robos = 1 if (intel.seen_cloak_or_burrow or snap.robos >= 1) else 0
        target_stargates = 2 if total_bases >= 2 else 1
        if total_bases >= 3 and snap.vespene >= 400:
            target_stargates = 3
    else:
        target_robos = 1 if (total_bases >= 2 or t >= 220.0 or intel.seen_cloak_or_burrow) else 0
        if total_bases >= 3 and (want_robo_bay or snap.vespene >= 400):
            target_robos = 2
        # Never build Stargate/VoidRays into Terran bio+Medivac+Viking (Lesson L004)
        target_stargates = (
            1 if (intel.seen_air_combat and total_bases >= 2 and not (intel.race == "Terran" and intel.seen_bio)) else 0
        )

    target_forges = 0
    if total_bases >= 2 and t >= 280.0:
        target_forges = 2 if (total_bases >= 3 or t >= 420.0) else 1

    # Gateway scaling: ~3 gates per base + extra when floating minerals
    base_gates = max(2, total_bases * 3)
    if snap.minerals >= 600 and total_bases >= 2:
        base_gates += 2
    target_gateways = min(14, base_gates)

    want_observers = 2 if (intel.seen_cloak_or_burrow or t >= 300.0) else 1
    if target_robos == 0:
        want_observers = 0

    # 4. Army composition weights
    comp = _choose_composition(snap, intel, want_robo_bay=want_robo_bay)

    # 5. Upgrade priority queue
    upgrades: list[UpgradeId] = [UpgradeId.WARPGATERESEARCH]
    if mass_air:
        upgrades.extend([
            UpgradeId.BLINKTECH,
            UpgradeId.PROTOSSAIRWEAPONSLEVEL1,
            UpgradeId.PROTOSSGROUNDWEAPONSLEVEL1,
            UpgradeId.PROTOSSAIRARMORSLEVEL1,
            UpgradeId.PROTOSSGROUNDARMORSLEVEL1,
            UpgradeId.PROTOSSAIRWEAPONSLEVEL2,
            UpgradeId.PROTOSSGROUNDWEAPONSLEVEL2,
            UpgradeId.PROTOSSSHIELDSLEVEL1,
            UpgradeId.PROTOSSAIRWEAPONSLEVEL3,
        ])
    else:
        upgrades.extend([
            UpgradeId.BLINKTECH,
            UpgradeId.EXTENDEDTHERMALLANCE,
            UpgradeId.CHARGE,
            UpgradeId.PROTOSSGROUNDWEAPONSLEVEL1,
            UpgradeId.PROTOSSGROUNDARMORSLEVEL1,
            UpgradeId.PROTOSSGROUNDWEAPONSLEVEL2,
            UpgradeId.PROTOSSGROUNDARMORSLEVEL2,
            UpgradeId.PROTOSSGROUNDWEAPONSLEVEL3,
            UpgradeId.PROTOSSGROUNDARMORSLEVEL3,
            UpgradeId.PROTOSSSHIELDSLEVEL1,
        ])

    return Plan(
        posture=posture,
        target_workers=target_workers,
        target_bases=desired_bases,
        allow_expand=allow_expand,
        composition=comp,
        target_gateways=target_gateways,
        target_robos=target_robos,
        target_stargates=target_stargates,
        target_forges=target_forges,
        want_twilight=want_twilight,
        want_robo_bay=want_robo_bay,
        want_observers=want_observers,
        upgrades=tuple(upgrades),
        attack_supply=_attack_supply_threshold(snap, intel),
        want_shield_battery_at_nat=total_bases >= 2 and (intel.seen_early_aggression or t >= 220.0),
    )


def _attack_supply_threshold(snap: MacroSnapshot, intel: EnemyRead) -> int:
    if intel.seen_siege_tanks:
        return 56
    if intel.seen_mass_air:
        return 46
    if snap.bases >= 3:
        return 52
    return 36


def _choose_composition(
    snap: MacroSnapshot, intel: EnemyRead, *, want_robo_bay: bool
) -> dict[UnitID, float]:
    """Return normalized unit weights driven by enemy read + bank feedback."""
    if intel.seen_mass_air:
        weights: dict[UnitID, float] = {
            UnitID.STALKER: 0.50,
            UnitID.VOIDRAY: 0.42,
            UnitID.ZEALOT: 0.08,
        }
    elif intel.race == "Terran":
        if want_robo_bay and snap.has_robo_bay:
            weights = {
                UnitID.STALKER: 0.36,
                UnitID.ZEALOT: 0.28,
                UnitID.COLOSSUS: 0.22,
                UnitID.IMMORTAL: 0.14,
            }
        else:
            weights = {
                UnitID.STALKER: 0.52,
                UnitID.ZEALOT: 0.26,
                UnitID.IMMORTAL: 0.22,
            }
    elif intel.race == "Zerg":
        if want_robo_bay and snap.has_robo_bay:
            weights = {
                UnitID.STALKER: 0.30,
                UnitID.ZEALOT: 0.24,
                UnitID.IMMORTAL: 0.24,
                UnitID.COLOSSUS: 0.22,
            }
        else:
            weights = {
                UnitID.STALKER: 0.40,
                UnitID.ZEALOT: 0.28,
                UnitID.IMMORTAL: 0.32,
            }
    else:  # Protoss / Random
        if want_robo_bay and snap.has_robo_bay:
            weights = {
                UnitID.STALKER: 0.42,
                UnitID.IMMORTAL: 0.24,
                UnitID.COLOSSUS: 0.18,
                UnitID.ZEALOT: 0.16,
            }
        else:
            weights = {
                UnitID.STALKER: 0.52,
                UnitID.IMMORTAL: 0.28,
                UnitID.ZEALOT: 0.20,
            }

    if intel.seen_air_combat and not intel.seen_mass_air:
        weights[UnitID.STALKER] = weights.get(UnitID.STALKER, 0.0) + 0.14
        if not (intel.race == "Terran" and intel.seen_bio):
            weights[UnitID.VOIDRAY] = weights.get(UnitID.VOIDRAY, 0.0) + 0.14
        weights[UnitID.ZEALOT] = max(0.08, weights.get(UnitID.ZEALOT, 0.0) - 0.10)

    # Bank-driven feedback (Principle 3: never float gas while building mineral-only units)
    if snap.vespene >= 450 and snap.minerals < 450:
        weights[UnitID.ZEALOT] = min(weights.get(UnitID.ZEALOT, 0.0), 0.05)
        weights[UnitID.STALKER] = weights.get(UnitID.STALKER, 0.0) + 0.15
        if snap.stargates > 0:
            weights[UnitID.VOIDRAY] = weights.get(UnitID.VOIDRAY, 0.0) + 0.15
        elif snap.has_robo_bay:
            weights[UnitID.COLOSSUS] = weights.get(UnitID.COLOSSUS, 0.0) + 0.15
    elif snap.minerals >= 600 and snap.vespene < 100:
        weights[UnitID.ZEALOT] = weights.get(UnitID.ZEALOT, 0.0) + 0.25

    total = sum(weights.values()) or 1.0
    return {k: v / total for k, v in weights.items() if v > 0}
