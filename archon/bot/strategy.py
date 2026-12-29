"""Pure, side-effect-free strategic planner: (MacroSnapshot, EnemyRead) -> Plan.

Structured as a clean pipeline of small, single-responsibility pure functions:
  _classify_situation -> _plan_posture -> _plan_economy -> _plan_tech_and_production
  -> _choose_composition -> _plan_upgrades

Because this module has zero SC2 runtime side effects, every strategic invariant
(expansion pacing, worker scaling, anti-air tech switches, gas-float spending)
is tested in <1s by archon/tests/test_invariants.py before touching a game.
"""

import math
from dataclasses import dataclass

from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.ids.upgrade_id import UpgradeId

from bot.assessment import assess_opponent
from bot.counters import blend_counter_weights
from bot.types import EnemyRead, MacroSnapshot, OpponentAssessment, Plan, PlanMilestone, Posture

_GROUND_FORGE_UPGRADES: tuple[UpgradeId, ...] = (
    UpgradeId.PROTOSSGROUNDWEAPONSLEVEL1,
    UpgradeId.PROTOSSGROUNDARMORSLEVEL1,
    UpgradeId.PROTOSSGROUNDWEAPONSLEVEL2,
    UpgradeId.PROTOSSGROUNDARMORSLEVEL2,
    UpgradeId.PROTOSSGROUNDWEAPONSLEVEL3,
    UpgradeId.PROTOSSGROUNDARMORSLEVEL3,
    UpgradeId.PROTOSSSHIELDSLEVEL1,
)


@dataclass(frozen=True)
class _Situation:
    """Consolidated strategic regime flags derived once from (MacroSnapshot, EnemyRead)."""

    total_bases: int
    ling_flood_defense: bool
    one_base_defense: bool
    pure_light_melee_rush: bool
    skytoss_needed: bool
    mass_air: bool
    mass_roach: bool
    heavy_light_swarm: bool
    terran_pure_bio_support_air: bool
    air_threat_high: bool
    light_air_dominant: bool


@dataclass(frozen=True)
class _TechTargets:
    """Planned production facilities, tech unlocks, and defensive structures."""

    want_fleet_beacon: bool
    want_twilight: bool
    want_templar_archive: bool
    want_robo_bay: bool
    target_robos: int
    target_stargates: int
    target_forges: int
    target_gateways: int
    want_observers: int
    shield_batteries_target: int


def _classify_situation(snap: MacroSnapshot, intel: EnemyRead) -> _Situation:
    """Derive all orthogonal strategic regime flags in one place (no duplicated checks)."""
    t = snap.time
    total_bases = snap.bases + snap.pending_bases

    # L037 (12PoolBot) + L051 (who Cannon Rush) + L091: Exit 1-base defense once threat is cleared and
    # we have >=14 army supply, and never re-enter HOLD_LING_FLOOD past 07:00 (t>=420s).
    ling_flood_defense = intel.seen_ling_flood and (
        t < 330.0 or (t < 420.0 and total_bases <= 1 and snap.army_supply < 14.0)
    )
    rush_cleared = t >= 240.0 and intel.home_threat_value == 0.0 and snap.army_supply >= 14.0
    one_base_defense = (
        (intel.seen_one_base_allin and t < 360.0 and total_bases <= 2 and not rush_cleared)
        or ling_flood_defense
    )
    pure_light_melee_rush = ling_flood_defense or (
        intel.threat.light_ground >= 0.70
        and intel.threat.armored_ground < 0.15
        and (intel.home_threat_value >= 350.0 or intel.seen_one_base_allin)
        and t < 300.0
    )

    skytoss_needed = intel.seen_greater_spire_or_broodlord or intel.seen_capital_air
    mass_air = intel.seen_mass_air
    mass_roach = intel.seen_mass_roach and intel.race == "Zerg" and not skytoss_needed and not mass_air
    heavy_light_swarm = intel.threat.light_ground >= 0.40 and intel.threat.armored_air < 0.25

    # L004 + L030: Suppress Stargate pivot vs pure Terran Bio+Medivac+Viking (light_air == 0,
    # armored_air == 0), and require meaningful air investment (>=450 value or seen_mass_air)
    # so 1 lone Banshee doesn't thrash the entire macro plan.
    terran_pure_bio_support_air = (
        intel.race == "Terran"
        and intel.seen_bio
        and not intel.seen_cloak_or_burrow
        and intel.threat.armored_air < 0.20
        and intel.threat.light_air < 0.15
    )
    est_air_val = max(intel.enemy_air_value, intel.remembered_air_value)
    min_air_val = 900.0 if (intel.race == "Protoss" and intel.threat.armored_air < 0.25) else 450.0
    air_threat_high = (
        intel.threat.air_share >= 0.30
        and (
            est_air_val >= min_air_val
            or intel.seen_mass_air
            or (intel.enemy_army_value == 0.0 and intel.remembered_army_value == 0.0 and est_air_val == 0.0)
        )
        and not terran_pure_bio_support_air
    )
    light_air_dominant = intel.threat.light_air >= 0.20 and intel.threat.light_air >= intel.threat.armored_air

    return _Situation(
        total_bases=total_bases,
        ling_flood_defense=ling_flood_defense,
        one_base_defense=one_base_defense,
        pure_light_melee_rush=pure_light_melee_rush,
        skytoss_needed=skytoss_needed,
        mass_air=mass_air,
        mass_roach=mass_roach,
        heavy_light_swarm=heavy_light_swarm,
        terran_pure_bio_support_air=terran_pure_bio_support_air,
        air_threat_high=air_threat_high,
        light_air_dominant=light_air_dominant,
    )


def _plan_posture(snap: MacroSnapshot, intel: EnemyRead, sit: _Situation, attack_supply: int) -> Posture:
    if not snap.opening_complete and not intel.lethal_home_threat and not sit.one_base_defense:
        return Posture.OPENING
    # L043 (MicroMachine): In mid/late game with a large standing army (>=2500 value), minor harass
    # (e.g. 2 Banshees = 500 value) must NOT trigger full-army Posture.DEFEND and abort our attack.
    minor_harass_only = (
        snap.time >= 360.0
        and snap.army_value >= 2500.0
        and intel.home_threat_value < max(900.0, snap.army_value * 0.25)
    )
    if intel.lethal_home_threat and not minor_harass_only:
        return Posture.DEFEND
    if sit.one_base_defense or (snap.time < 240.0 and intel.seen_early_aggression):
        return Posture.HOLD
    if snap.army_supply >= attack_supply or snap.supply_used >= 186:
        return Posture.ATTACK
    return Posture.MACRO


def _plan_economy(snap: MacroSnapshot, intel: EnemyRead, sit: _Situation, posture: Posture) -> tuple[int, bool, int]:
    """Return (desired_bases, allow_expand, target_workers)."""
    t = snap.time
    total_bases = sit.total_bases

    # Base count target (L001/L002/L026/L104: never stall natural past 04:00; unlock 4th at 06:00+ once 3 bases saturate)
    if total_bases < 2:
        desired_bases = 2 if (snap.opening_complete or t >= 210.0) else 1
    elif t < 360.0:
        desired_bases = 3 if (snap.workers >= 34 or snap.minerals >= 600) else 2
    elif t < 660.0:
        if t < 420.0:
            desired_bases = 4 if (snap.workers >= 54 and snap.army_supply >= 28.0) else 3
        else:
            desired_bases = 4 if (snap.workers >= 44 or snap.minerals >= 700) else 3
    else:
        desired_bases = min(6, max(4, 3 + int((t - 480.0) // 180.0)))

    if not intel.lethal_home_threat and t >= 240.0:
        desired_bases = max(desired_bases, min(6, intel.seen_bases))
    # L098: Late-game macro expand cadence (10:30+): when holding a strong economy (>=56 workers)
    # and standing army (>=45 supply) with no Nexus pending, request 5th (10:30+) and 6th (13:30+)
    # Nexus WITHOUT a minerals>=550 chicken-and-egg gate so allocator.py reserves 400m before
    # WarpGate spending pins minerals below 400m.
    if (
        t >= 630.0
        and not sit.one_base_defense
        and snap.pending_bases == 0
        and snap.workers >= 56
        and snap.army_supply >= 45.0
    ):
        late_cap = min(6, 5 + int((t - 630.0) // 180.0))
        if total_bases < late_cap:
            desired_bases = max(desired_bases, total_bases + 1)
    if sit.mass_roach and snap.workers >= 32 and snap.minerals >= 400:
        desired_bases = max(desired_bases, 3)
    if sit.one_base_defense:
        desired_bases = min(desired_bases, max(1, total_bases))

    # L029: In mid/late game with a standing army, minor harass must not freeze 3rd/4th Nexus.
    major_home_threat = intel.lethal_home_threat and (
        t < 360.0
        or snap.army_value < 1200.0
        or intel.home_threat_value >= max(800.0, snap.army_value * 0.45)
    )
    allow_expand = (not major_home_threat) and (total_bases < desired_bases)

    # Keep Nexuses producing Probes while saving for 3rd/4th Nexus once standing army is safe (L064/L104)
    expand_probe_headroom = (
        6
        if (
            not sit.one_base_defense
            and (
                (total_bases == 2 and desired_bases >= 3 and snap.army_supply >= 16.0)
                or (total_bases == 3 and desired_bases >= 4 and snap.army_supply >= 28.0)
            )
        )
        else 0
    )
    target_workers = min(78, max(22, total_bases * 22 + expand_probe_headroom))
    if sit.one_base_defense:
        target_workers = min(target_workers, 32 if total_bases >= 2 else 22)
    elif posture == Posture.HOLD and t < 240.0:
        target_workers = min(target_workers, 26)

    return desired_bases, allow_expand, target_workers


def _plan_production_facilities(
    snap: MacroSnapshot, intel: EnemyRead, sit: _Situation, want_robo_bay: bool
) -> tuple[int, int]:
    """Return (target_robos, target_stargates) for the active strategic regime."""
    t = snap.time
    total_bases = sit.total_bases

    if sit.one_base_defense:
        # L010 / L025 / L032 / L054: Against 1-base proxy air (e.g. VoidRay+Battery), skip defensive Robo
        # unless cloak/lurker is scouted, and build 1 Stargate + Stalkers instead.
        one_base_air = intel.seen_air_combat or sit.mass_air or intel.seen_tempest or sit.air_threat_high
        want_defensive_robo = (
            intel.seen_cloak_or_burrow
            or intel.seen_lurker
            or snap.robos >= 1
            or (
                not one_base_air
                and not sit.pure_light_melee_rush
                and (
                    (snap.vespene >= 200 and snap.gateways >= 3)
                    or (t >= 200.0 and snap.vespene >= 150 and snap.gateways >= 2)
                )
            )
        )
        return (
            1 if want_defensive_robo else 0,
            1 if one_base_air else 0,
        )

    if sit.skytoss_needed:
        robos = 1 if (intel.seen_lurker or intel.seen_cloak_or_burrow or snap.robos >= 1) else 0
        return robos, (3 if total_bases >= 3 else 2)

    if sit.mass_air or intel.seen_tempest or sit.air_threat_high:
        robos = 1 if (intel.seen_cloak_or_burrow or snap.robos >= 1) else 0
        stargates = 3 if (total_bases >= 3 and snap.vespene >= 400) else (2 if total_bases >= 2 else 1)
        return robos, stargates

    if sit.mass_roach and not sit.heavy_light_swarm:
        return (2 if total_bases >= 2 else 1), (1 if (intel.seen_air_combat and total_bases >= 2) else 0)

    # Standard macro (L011: PvP starts Robo by 02:55 for DT safety; L004/L030/L056 Stargate rule)
    robo_time = 175.0 if intel.race == "Protoss" else 220.0
    robos = 1 if (total_bases >= 2 or t >= robo_time or intel.seen_cloak_or_burrow) else 0
    if total_bases >= 3 and (want_robo_bay or snap.vespene >= 400 or intel.race == "Protoss" or intel.seen_siege_tanks):
        robos = 2
    # L103d: While a PvP Robo is already up (waiting on t>=245s / army_supply>=14 for RoboBay),
    # a single Phoenix/Oracle (or hallucination) must not trigger a panic Stargate before RoboBay.
    pvp_already_has_tech = intel.race == "Protoss" and (
        snap.has_templar or snap.has_robo_bay or want_robo_bay or snap.robos >= 1
    )
    mass_siege_mech = (
        intel.race == "Terran"
        and intel.seen_siege_tanks
        and total_bases >= 3
        and t >= 450.0
        and not snap.has_templar
    )
    cloaked_air_threat = intel.race == "Terran" and intel.seen_cloak_or_burrow and intel.seen_air_combat
    heavy_light_air = (
        intel.seen_air_combat
        and total_bases >= 2
        and (
            (intel.race != "Protoss" and intel.threat.light_air >= 0.25)
            or (
                intel.race == "Protoss"
                and intel.threat.light_air >= 0.40
                and max(intel.enemy_air_value, intel.remembered_air_value) >= 900.0
            )
        )
    )
    if mass_siege_mech or (cloaked_air_threat and total_bases >= 2) or heavy_light_air:
        stargates = 2
    else:
        stargates = (
            1
            if (
                intel.seen_air_combat
                and total_bases >= 2
                and not sit.terran_pure_bio_support_air
                and not pvp_already_has_tech
            )
            else 0
        )
    return robos, stargates


def _plan_tech_and_production(snap: MacroSnapshot, intel: EnemyRead, sit: _Situation) -> _TechTargets:
    """Plan tech unlocks, facility counts, Forges, Observers, and Shield Batteries."""
    t = snap.time
    total_bases = sit.total_bases

    mass_siege_mech = (
        intel.race == "Terran"
        and intel.seen_siege_tanks
        and total_bases >= 3
        and t >= 450.0
        and not snap.has_templar
    )
    want_fleet_beacon = (
        sit.skytoss_needed or (intel.seen_tempest and total_bases >= 3) or mass_siege_mech
    ) and not sit.one_base_defense
    want_twilight = (
        (not sit.one_base_defense)
        and snap.has_cyber
        and (t >= 260.0 or (total_bases >= 2 and snap.gateways >= 4))
    )
    active_branches = int(snap.has_robo_bay) + int(snap.has_templar) + int(snap.stargates >= 1)
    # L056/L065: In PvT, commit to RoboticsBay + Stargate (Colossus/Immortal + Phoenix/Tempest) so
    # TemplarArchive never sneaks in ahead of RoboticsBay and triggers 3 tech branches.
    pvt_block_templar = intel.race == "Terran"
    # L103: In PvP, unlock RoboticsBay (Colossus) first on 2 bases and defer TemplarArchive
    # until RoboticsBay is built/pending on 3+ bases (t>=380s) or >=400g. Never let TemplarArchive
    # disable an already-built RoboticsBay (fixes Osiris #2 0-Colossus lockout).
    pvp_ready_for_templar = (
        intel.race == "Protoss"
        and (
            snap.has_templar
            or (snap.has_robo_bay and ((total_bases >= 3 and t >= 380.0) or snap.vespene >= 400))
            or (snap.robos == 0 and t >= 330.0)
        )
    )
    want_templar_archive = (
        (not sit.one_base_defense)
        and (not sit.skytoss_needed)
        and (not sit.air_threat_high)
        and (not pvt_block_templar)
        and (snap.has_templar or active_branches < 2)
        and snap.has_twilight
        and total_bases >= 2
        and (pvp_ready_for_templar if intel.race == "Protoss" else snap.vespene >= 400)
    )

    pvz_wants_robo_bay = intel.race == "Zerg" and (
        t >= 420.0 or intel.seen_splash or (sit.heavy_light_swarm and t >= 300.0)
    )
    # L084/L103: In PvP with TemplarArchive active and no RoboticsBay yet, unlock RoboticsBay on
    # 3+ bases with splash or 4+ bases & >=400g; never lock out an already-built RoboticsBay.
    pvp_templar_committed = (
        intel.race == "Protoss"
        and snap.has_templar
        and not snap.has_robo_bay
        and not (intel.seen_splash and total_bases >= 3)
        and not (total_bases >= 4 and snap.vespene >= 400)
    )
    non_zerg_wants_robo_bay = (
        intel.race != "Zerg"
        and not pvp_templar_committed
        and (
            (intel.race == "Protoss" and t >= 245.0)
            or (intel.race != "Protoss" and (t >= 340.0 or intel.seen_bio or intel.race == "Terran"))
        )
    )
    cloaked_air_needs_sg = intel.race == "Terran" and intel.seen_cloak_or_burrow and intel.seen_air_combat and snap.stargates < 2
    bio_with_sg_ready = (
        intel.race == "Terran"
        and intel.seen_bio
        and intel.threat.light_ground >= 0.25
        and snap.stargates >= 2
        and total_bases >= 3
        and t >= 480.0
    )
    want_robo_bay = (
        (not sit.one_base_defense)
        and (not sit.mass_air or bio_with_sg_ready)
        and (not sit.skytoss_needed)
        and (not sit.air_threat_high or bio_with_sg_ready)
        and (not cloaked_air_needs_sg)
        and (snap.has_robo_bay or active_branches < 2)
        and (
            snap.has_robo_bay
            or snap.army_supply >= (14.0 if intel.race == "Protoss" else 22.0)
            or snap.vespene >= 400
            or t >= (285.0 if intel.race == "Protoss" else 420.0)
        )
        and (not (sit.mass_roach and not sit.heavy_light_swarm))
        and (not intel.seen_tempest)
        and intel.threat.armored_air < 0.30
        and snap.robos >= 1
        and total_bases >= 2
        and (pvz_wants_robo_bay or non_zerg_wants_robo_bay)
    )

    target_robos, target_stargates = _plan_production_facilities(snap, intel, sit, want_robo_bay)

    target_forges = 0
    if not sit.one_base_defense and total_bases >= 2 and t >= 280.0:
        if snap.army_supply >= 42.0 or snap.minerals >= 800 or snap.forges >= 2:
            target_forges = 2 if (total_bases >= 3 or t >= 420.0) else 1
        elif snap.army_supply >= 22.0 or snap.minerals >= 600 or snap.forges >= 1:
            target_forges = 1

    if sit.one_base_defense:
        base_gates = (4 if (total_bases >= 2 or sit.pure_light_melee_rush) else 3) + (1 if snap.minerals >= 350 else 0)
    else:
        base_gates = max(2, total_bases * 3) + (2 if (snap.minerals >= 600 and total_bases >= 2) else 0)
    target_gateways = min(14, base_gates)

    if target_robos == 0:
        want_observers = 0
    elif intel.seen_lurker or intel.seen_cloak_or_burrow:
        want_observers = 2
    else:
        want_observers = 1

    if sit.one_base_defense:
        shield_batteries_target = 2 if sit.ling_flood_defense else 3
    elif total_bases >= 3 and t >= 175.0:
        shield_batteries_target = 2
    elif total_bases >= 2 and (intel.seen_early_aggression or intel.lethal_home_threat or t >= 175.0):
        shield_batteries_target = 1
    else:
        shield_batteries_target = 0

    return _TechTargets(
        want_fleet_beacon=want_fleet_beacon,
        want_twilight=want_twilight,
        want_templar_archive=want_templar_archive,
        want_robo_bay=want_robo_bay,
        target_robos=target_robos,
        target_stargates=target_stargates,
        target_forges=target_forges,
        target_gateways=target_gateways,
        want_observers=want_observers,
        shield_batteries_target=shield_batteries_target,
    )


def _plan_upgrades(
    snap: MacroSnapshot, intel: EnemyRead, sit: _Situation, tech: _TechTargets
) -> tuple[UpgradeId, ...]:
    """Build ordered upgrade priority queue (only emit Forge upgrades when Forges are planned/present)."""
    upgrades: list[UpgradeId] = [UpgradeId.WARPGATERESEARCH]
    if sit.one_base_defense:
        return tuple(upgrades)

    allow_forge = tech.target_forges > 0 or snap.forges > 0
    if sit.skytoss_needed or sit.mass_air:
        upgrades.extend([
            UpgradeId.BLINKTECH,
            UpgradeId.PROTOSSAIRWEAPONSLEVEL1,
            UpgradeId.PROTOSSAIRARMORSLEVEL1,
            UpgradeId.PROTOSSAIRWEAPONSLEVEL2,
            UpgradeId.PROTOSSAIRWEAPONSLEVEL3,
        ])
        if allow_forge:
            upgrades.extend(_GROUND_FORGE_UPGRADES[:4])
    elif sit.mass_roach:
        upgrades.extend([UpgradeId.BLINKTECH, UpgradeId.CHARGE])
        if allow_forge:
            upgrades.extend(_GROUND_FORGE_UPGRADES)
    elif intel.race == "Protoss" and not intel.seen_tempest:
        upgrades.append(UpgradeId.CHARGE)
        if tech.want_robo_bay or snap.has_robo_bay:
            upgrades.append(UpgradeId.EXTENDEDTHERMALLANCE)
        upgrades.append(UpgradeId.BLINKTECH)
        if tech.want_templar_archive or snap.has_templar:
            upgrades.append(UpgradeId.PSISTORMTECH)
        if allow_forge:
            upgrades.extend(_GROUND_FORGE_UPGRADES)
    elif intel.race == "Terran" and intel.seen_siege_tanks:
        upgrades.append(UpgradeId.BLINKTECH)
        if tech.want_robo_bay or snap.has_robo_bay:
            upgrades.append(UpgradeId.EXTENDEDTHERMALLANCE)
        upgrades.append(UpgradeId.CHARGE)
        if allow_forge:
            upgrades.extend(_GROUND_FORGE_UPGRADES)
    else:
        upgrades.append(UpgradeId.BLINKTECH)
        if tech.want_robo_bay or snap.has_robo_bay:
            upgrades.append(UpgradeId.EXTENDEDTHERMALLANCE)
        upgrades.append(UpgradeId.CHARGE)
        if snap.has_templar:
            upgrades.append(UpgradeId.PSISTORMTECH)
        if allow_forge:
            upgrades.extend(_GROUND_FORGE_UPGRADES)
    return tuple(upgrades)


def _attack_supply_threshold(snap: MacroSnapshot, intel: EnemyRead) -> int:
    if intel.seen_siege_tanks:
        # L077: Hit Terran at 48 supply once 3+ bases + Colossus/Stargate tech is online instead of
        # waiting for 56 supply while Terran expands to 8-9 Command Centers + 12 Tanks + Battlecruisers.
        if (snap.bases + snap.pending_bases) >= 3 and (snap.has_robo_bay or snap.stargates >= 1):
            return 48
        return 56
    if intel.seen_mass_air or intel.seen_greater_spire_or_broodlord or intel.seen_tempest:
        return 46
    # L026: Wait for 1+ splash unit or 52 supply before marching into heavy light-ground swarms.
    splash_count = snap.unit_counts.get(UnitID.COLOSSUS, 0) + snap.unit_counts.get(UnitID.ARCHON, 0)
    if intel.threat.light_ground >= 0.60 and splash_count == 0 and (
        snap.has_robo_bay or snap.has_templar or snap.time >= 360.0
    ):
        return 52
    return 52 if snap.bases >= 3 else 36


def _base_composition(
    snap: MacroSnapshot, intel: EnemyRead, sit: _Situation, want_robo_bay: bool
) -> dict[UnitID, float]:
    """Select base unit weights for the active regime before ThreatProfile & bank blending."""
    if sit.one_base_defense:
        if intel.seen_air_combat or sit.mass_air or intel.seen_tempest or sit.air_threat_high:
            # L054 (who proxy VoidRay+Battery): 0% Zealots vs 1-base air; mass Stalker + Stargate counter
            air_u = UnitID.PHOENIX if sit.light_air_dominant else UnitID.VOIDRAY
            return {UnitID.STALKER: 0.72, air_u: 0.28}
        if intel.seen_ling_flood and intel.race == "Zerg":
            return (
                {UnitID.ZEALOT: 0.50, UnitID.ADEPT: 0.40, UnitID.STALKER: 0.10}
                if snap.has_cyber
                else {UnitID.ZEALOT: 1.0}
            )
        if (
            intel.race != "Zerg"
            and intel.threat.light_ground >= 0.70
            and intel.threat.armored_ground < 0.15
            and snap.has_cyber
        ):
            # L032/L044: Adepts (+12 vs Light, 2-shot Marines & Zealots) crush 1-base Marine/Zealot rushes
            return {UnitID.ADEPT: 0.45, UnitID.STALKER: 0.35, UnitID.ZEALOT: 0.20}
        if snap.robos > 0:
            return {UnitID.STALKER: 0.52, UnitID.ZEALOT: 0.28, UnitID.IMMORTAL: 0.20}
        return {UnitID.STALKER: 0.62, UnitID.ZEALOT: 0.38}

    if sit.skytoss_needed:
        if intel.seen_capital_air and not intel.seen_greater_spire_or_broodlord:
            # L039/L093: Against Battlecruiser/Carrier + mass Vikings (armored_air>=0.20), keep Blink Stalker
            # heavy so Vikings cannot shred naked Tempests.
            if intel.threat.armored_air >= 0.20:
                return {
                    UnitID.STALKER: 0.40,
                    UnitID.TEMPEST: 0.32,
                    UnitID.VOIDRAY: 0.14,
                    UnitID.IMMORTAL: 0.08,
                    UnitID.ZEALOT: 0.06,
                }
            return {
                UnitID.TEMPEST: 0.38,
                UnitID.STALKER: 0.30,
                UnitID.VOIDRAY: 0.16,
                UnitID.CARRIER: 0.08,
                UnitID.ZEALOT: 0.08,
            }
        return {
            UnitID.TEMPEST: 0.32,
            UnitID.CARRIER: 0.24,
            UnitID.VOIDRAY: 0.22,
            UnitID.STALKER: 0.14,
            UnitID.ZEALOT: 0.08,
        }

    if intel.seen_mass_air or intel.seen_tempest:
        if intel.seen_tempest and snap.fleet_beacons > 0:
            # L046 (DannyMars): Match enemy Tempests with Tempest + Blink Stalker + VoidRay
            return {UnitID.TEMPEST: 0.34, UnitID.STALKER: 0.38, UnitID.VOIDRAY: 0.24, UnitID.ZEALOT: 0.04}
        if sit.light_air_dominant:
            return {UnitID.STALKER: 0.45, UnitID.PHOENIX: 0.40, UnitID.ZEALOT: 0.15}
        return {UnitID.STALKER: 0.50, UnitID.VOIDRAY: 0.40, UnitID.ZEALOT: 0.10}

    if sit.mass_roach:
        return {UnitID.IMMORTAL: 0.48, UnitID.STALKER: 0.30, UnitID.ZEALOT: 0.22}

    has_colossus = want_robo_bay and snap.has_robo_bay
    if intel.race == "Terran":
        if intel.seen_cloak_or_burrow and intel.seen_air_combat and intel.threat.light_air >= 0.15 and snap.fleet_beacons == 0:
            # L058/L065: Pump Phoenix + Blink Stalker (+ Colossus if RoboBay already built vs Marines!)
            if snap.has_robo_bay:
                return {UnitID.STALKER: 0.34, UnitID.PHOENIX: 0.26, UnitID.COLOSSUS: 0.24, UnitID.IMMORTAL: 0.08, UnitID.ZEALOT: 0.08}
            return {UnitID.STALKER: 0.45, UnitID.PHOENIX: 0.35, UnitID.IMMORTAL: 0.10, UnitID.ZEALOT: 0.10}
        if intel.seen_siege_tanks and snap.fleet_beacons > 0:
            # L056/L062: On 3+ bases with FleetBeacon, Tempest + Blink Stalker breaks Tank lines
            return {UnitID.TEMPEST: 0.32, UnitID.STALKER: 0.34, UnitID.ZEALOT: 0.20, UnitID.IMMORTAL: 0.14}
        return (
            {UnitID.STALKER: 0.38, UnitID.ZEALOT: 0.24, UnitID.COLOSSUS: 0.20, UnitID.IMMORTAL: 0.18}
            if has_colossus
            else {UnitID.STALKER: 0.48, UnitID.ZEALOT: 0.24, UnitID.IMMORTAL: 0.28}
        )
    if intel.race == "Zerg":
        return (
            {UnitID.STALKER: 0.30, UnitID.ZEALOT: 0.24, UnitID.IMMORTAL: 0.24, UnitID.COLOSSUS: 0.22}
            if has_colossus
            else {UnitID.STALKER: 0.40, UnitID.ZEALOT: 0.28, UnitID.IMMORTAL: 0.32}
        )
    # Protoss / Random — L019/L103: PvP fast Colossus + CIA (Charge Zealot + Immortal + Archon)
    if snap.has_templar or snap.time >= 330.0:
        return (
            {UnitID.IMMORTAL: 0.28, UnitID.ZEALOT: 0.26, UnitID.STALKER: 0.24, UnitID.COLOSSUS: 0.22}
            if has_colossus
            else {UnitID.IMMORTAL: 0.34, UnitID.ZEALOT: 0.34, UnitID.STALKER: 0.32}
        )
    return (
        {UnitID.STALKER: 0.36, UnitID.IMMORTAL: 0.24, UnitID.COLOSSUS: 0.22, UnitID.ZEALOT: 0.18}
        if has_colossus
        else {UnitID.STALKER: 0.52, UnitID.IMMORTAL: 0.28, UnitID.ZEALOT: 0.20}
    )


def _apply_bank_feedback(
    weights: dict[UnitID, float],
    snap: MacroSnapshot,
    intel: EnemyRead,
    sit: _Situation,
    *,
    want_robo_bay: bool,
    allow_ht: bool,
) -> None:
    """Adjust weights for mineral/gas imbalance (Principle 3: never float gas on 0-gas units)."""
    if snap.vespene >= 450 and snap.minerals < 450:
        weights[UnitID.ZEALOT] = min(weights.get(UnitID.ZEALOT, 0.0), 0.05)
        weights[UnitID.STALKER] = weights.get(UnitID.STALKER, 0.0) + 0.15
        if allow_ht:
            weights[UnitID.HIGHTEMPLAR] = weights.get(UnitID.HIGHTEMPLAR, 0.0) + 0.25
        elif sit.skytoss_needed and snap.stargates > 0:
            air_unit = UnitID.TEMPEST if snap.fleet_beacons > 0 else UnitID.VOIDRAY
            weights[air_unit] = weights.get(air_unit, 0.0) + 0.15
        elif snap.stargates > 0:
            air_unit = UnitID.PHOENIX if sit.light_air_dominant else UnitID.VOIDRAY
            weights[air_unit] = weights.get(air_unit, 0.0) + 0.15
        elif want_robo_bay and snap.has_robo_bay:
            weights[UnitID.COLOSSUS] = weights.get(UnitID.COLOSSUS, 0.0) + 0.15
    elif snap.minerals >= 600 and snap.vespene < 100:
        if sit.skytoss_needed or sit.mass_air or intel.seen_tempest:
            # L045 (DannyMars / MicroMachine): Never dump 4000+ minerals into 0-AA Zealots vs air armies
            weights[UnitID.STALKER] = weights.get(UnitID.STALKER, 0.0) + 0.25
        else:
            weights[UnitID.ZEALOT] = weights.get(UnitID.ZEALOT, 0.0) + 0.25


def _choose_composition(
    snap: MacroSnapshot,
    intel: EnemyRead,
    sit: _Situation,
    *,
    want_robo_bay: bool,
) -> dict[UnitID, float]:
    """Return normalized unit weights driven by enemy read, ThreatProfile, and bank feedback."""
    weights = _base_composition(snap, intel, sit, want_robo_bay)

    # L014 / L019 / L022: Warp High Templar -> Archons only when gas >= 150 (or odd HT partner)
    archon_count = snap.unit_counts.get(UnitID.ARCHON, 0)
    ht_count = snap.unit_counts.get(UnitID.HIGHTEMPLAR, 0)
    target_archons = max(2, int(snap.army_supply / 18.0))
    allow_ht = (
        snap.has_templar
        and not sit.one_base_defense
        and not sit.skytoss_needed
        and not intel.seen_tempest
        and (archon_count < target_archons or snap.vespene >= 450)
        and (snap.vespene >= 150 or (ht_count % 2 == 1))
    )
    if allow_ht:
        ht_weight = 0.24 if (intel.race == "Protoss" or snap.vespene >= 450) else 0.14
        weights[UnitID.HIGHTEMPLAR] = weights.get(UnitID.HIGHTEMPLAR, 0.0) + ht_weight

    if intel.seen_air_combat and not intel.seen_mass_air and not sit.skytoss_needed and not sit.one_base_defense:
        weights[UnitID.STALKER] = weights.get(UnitID.STALKER, 0.0) + 0.14
        if not sit.terran_pure_bio_support_air:
            air_counter = (
                UnitID.PHOENIX
                if (intel.threat.light_air >= 0.15 and intel.threat.light_air >= intel.threat.armored_air)
                else UnitID.VOIDRAY
            )
            weights[air_counter] = weights.get(air_counter, 0.0) + 0.14
        weights[UnitID.ZEALOT] = max(0.08, weights.get(UnitID.ZEALOT, 0.0) - 0.10)

    if not sit.one_base_defense and not sit.skytoss_needed and not (intel.seen_tempest and snap.fleet_beacons > 0):
        weights = blend_counter_weights(
            weights,
            intel.threat,
            snap,
            intel,
            want_robo_bay=want_robo_bay,
            allow_ht=allow_ht,
            blend_strength=0.45,
        )

    _apply_bank_feedback(weights, snap, intel, sit, want_robo_bay=want_robo_bay, allow_ht=allow_ht)
    # L070 (who 10 VoidRays / 17 Banshees / 46 Tempests): Strip Zealot completely against pure/dominant
    # air (>=55% air_share) so allocator never warps 15 zero-AA Zealots whenever gas dips <50g.
    if intel.threat.air_share >= 0.55 and len(weights) > 1:
        weights.pop(UnitID.ZEALOT, None)
    total = sum(weights.values()) or 1.0
    return {k: v / total for k, v in weights.items() if v > 0}


def _plan_identity_and_milestones(
    snap: MacroSnapshot, intel: EnemyRead, sit: _Situation, assessment: OpponentAssessment
) -> tuple[str, tuple[PlanMilestone, ...], float]:
    """Assign concrete plan_id, timed PlanMilestone checkpoints, and win-probability estimate (Phase 4)."""
    if sit.ling_flood_defense:
        plan_id = "HOLD_LING_FLOOD"
        milestones = (
            PlanMilestone("first_defenders", 150.0, 2.0),
            PlanMilestone("four_gates", 240.0, 4.0),
            PlanMilestone("counter_expand", 330.0, 2.0),
        )
    elif sit.one_base_defense:
        plan_id = "HOLD_ONE_BASE_ALLIN"
        milestones = (
            PlanMilestone("batteries_2", 210.0, 2.0),
            PlanMilestone("four_gates", 240.0, 4.0),
            PlanMilestone("stabilize", 360.0, 2.0),
        )
    elif sit.skytoss_needed:
        plan_id = (
            "CAPITAL_AIR_TEMPEST"
            if (intel.seen_capital_air and not intel.seen_greater_spire_or_broodlord)
            else "SKYTOSS_TRANSITION"
        )
        milestones = (
            PlanMilestone("fleet_beacon", 480.0, 1.0),
            PlanMilestone("stargates_3", 540.0, 3.0),
        )
    elif sit.mass_air or intel.seen_tempest or sit.air_threat_high:
        plan_id = "ANTI_AIR_PHOENIX" if sit.light_air_dominant else "ANTI_AIR_VOIDRAY"
        milestones = (
            PlanMilestone("stargates_2", 360.0, 2.0),
            PlanMilestone("third_nexus", 390.0, 3.0),
        )
    elif sit.mass_roach and not sit.heavy_light_swarm:
        plan_id = "DOUBLE_ROBO_IMMORTAL"
        milestones = (
            PlanMilestone("robos_2", 330.0, 2.0),
            PlanMilestone("third_nexus", 360.0, 3.0),
        )
    elif intel.race == "Protoss":
        plan_id = "PVP_CIA_MACRO"
        milestones = (
            PlanMilestone("natural_nexus", 115.0, 2.0),
            PlanMilestone("robo", 175.0, 1.0),
            PlanMilestone("third_nexus", 330.0, 3.0),
            PlanMilestone("templar_archive", 360.0, 1.0),
            PlanMilestone("fourth_nexus", 480.0, 4.0),
        )
    else:
        plan_id = "MACRO_BLINK_COLOSSUS"
        milestones = (
            PlanMilestone("natural_nexus", 115.0, 2.0),
            PlanMilestone("twilight", 270.0, 1.0),
            PlanMilestone("third_nexus", 330.0, 3.0),
            PlanMilestone("robo_bay", 360.0, 1.0),
            PlanMilestone("fourth_nexus", 480.0, 4.0),
        )

    # Smooth win-probability estimate combining economy, army, and base ratios vs OpponentAssessment
    worker_adv = math.log(max(0.25, snap.workers / max(12.0, float(assessment.est_workers))))
    army_adv = math.log(max(0.25, (snap.army_value + 250.0) / max(250.0, assessment.est_army_value + 250.0)))
    base_adv = math.log(max(0.33, sit.total_bases / max(1.0, float(assessment.est_bases))))
    logit = 1.4 * army_adv + 1.1 * worker_adv + 0.6 * base_adv
    win_prob = round(max(0.10, min(0.90, 1.0 / (1.0 + math.exp(-logit)))), 3)
    return plan_id, milestones, win_prob


_EMERGENCY_PLANS: frozenset[str] = frozenset({
    "HOLD_LING_FLOOD",
    "HOLD_ONE_BASE_ALLIN",
    "CAPITAL_AIR_TEMPEST",
    "SKYTOSS_TRANSITION",
})


def compute_plan(
    snap: MacroSnapshot,
    intel: EnemyRead,
    assessment: OpponentAssessment | None = None,
) -> Plan:
    """Compute a complete, self-consistent execution plan for the current step."""
    if assessment is None:
        assessment = assess_opponent(intel, snap.time)
    sit = _classify_situation(snap, intel)
    attack_supply = _attack_supply_threshold(snap, intel)
    posture = _plan_posture(snap, intel, sit, attack_supply)
    desired_bases, allow_expand, target_workers = _plan_economy(snap, intel, sit, posture)
    tech = _plan_tech_and_production(snap, intel, sit)
    comp = _choose_composition(snap, intel, sit, want_robo_bay=tech.want_robo_bay)
    upgrades = _plan_upgrades(snap, intel, sit, tech)
    plan_id, milestones, win_prob = _plan_identity_and_milestones(snap, intel, sit, assessment)

    return Plan(
        posture=posture,
        target_workers=target_workers,
        target_bases=desired_bases,
        allow_expand=allow_expand,
        composition=comp,
        target_gateways=tech.target_gateways,
        target_robos=tech.target_robos,
        target_stargates=tech.target_stargates,
        target_forges=tech.target_forges,
        want_twilight=tech.want_twilight,
        want_robo_bay=tech.want_robo_bay,
        want_observers=tech.want_observers,
        upgrades=upgrades,
        attack_supply=attack_supply,
        want_shield_battery_at_nat=sit.total_bases >= 2 and (
            intel.seen_early_aggression or intel.lethal_home_threat or sit.one_base_defense or snap.time >= 175.0
        ),
        want_fleet_beacon=tech.want_fleet_beacon,
        want_templar_archive=tech.want_templar_archive,
        shield_batteries_target=tech.shield_batteries_target,
        freeze_gas_and_tech=sit.one_base_defense and not (intel.seen_air_combat or sit.mass_air or sit.air_threat_high),
        plan_id=plan_id,
        milestones=milestones,
        win_prob_estimate=win_prob,
        want_mineral_line_cannons=(
            intel.seen_cloak_or_burrow
            and (sit.total_bases >= 3 or snap.stargates >= 1)
            and not sit.one_base_defense
        ),
    )


class StrategyPlanner:
    """Pillar 3 v2 stateful planner wrapper with hysteresis to prevent mid-game plan thrashing.

    Emergency plans (HOLD_*, CAPITAL_AIR_TEMPEST, SKYTOSS_TRANSITION) activate immediately.
    Non-emergency plan switches (e.g. ANTI_AIR_PHOENIX <-> ANTI_AIR_VOIDRAY <-> MACRO_BLINK_COLOSSUS)
    require `min_hold_s` seconds of persistence before switching, keeping tech/composition stable.
    """

    def __init__(self, min_hold_s: float = 90.0, defend_hold_s: float = 5.0) -> None:
        self._min_hold_s = min_hold_s
        self._defend_hold_s = defend_hold_s
        self._active_plan_id: str = ""
        self._committed_at: float = -999.0
        self._committed_plan: Plan | None = None
        self._defend_hold_until: float = -999.0

    def _apply_posture_hysteresis(self, plan: Plan, now: float) -> Plan:
        """L099: Hold DEFEND for >=5s once triggered to prevent 0.9s DEFEND<->MACRO army ping-pong."""
        if plan.posture == Posture.DEFEND:
            self._defend_hold_until = max(self._defend_hold_until, now + self._defend_hold_s)
            return plan
        if plan.posture in (Posture.MACRO, Posture.PRESSURE, Posture.ATTACK) and now < self._defend_hold_until:
            from dataclasses import replace

            return replace(plan, posture=Posture.DEFEND)
        return plan

    def step(
        self,
        snap: MacroSnapshot,
        intel: EnemyRead,
        assessment: OpponentAssessment | None = None,
    ) -> Plan:
        candidate = compute_plan(snap, intel, assessment)
        if not self._active_plan_id or self._committed_plan is None:
            out = self._apply_posture_hysteresis(candidate, snap.time)
            self._commit(out, snap.time)
            return out

        if candidate.plan_id == self._active_plan_id:
            out = self._apply_posture_hysteresis(candidate, snap.time)
            self._committed_plan = out
            return out

        # Always allow immediate entry into emergency/capital-air plans, OR immediate first-time
        # anti-air Stargate unlock (L061: never freeze target_stargates=0 for 90s vs Banshees/VoidRays).
        held_s = snap.time - self._committed_at
        prev = self._committed_plan
        first_air_unlock = candidate.target_stargates > 0 and prev.target_stargates == 0
        is_urgent = (
            candidate.plan_id in _EMERGENCY_PLANS
            or first_air_unlock
            or (self._active_plan_id in ("HOLD_LING_FLOOD", "HOLD_ONE_BASE_ALLIN") and held_s >= 20.0)
        )
        if is_urgent or (held_s >= self._min_hold_s):
            out = self._apply_posture_hysteresis(candidate, snap.time)
            self._commit(out, snap.time)
            return out

        # Suppress non-emergency oscillation: keep live posture/economy/win_prob, preserve committed tech/comp
        merged = Plan(
            posture=candidate.posture,
            target_workers=candidate.target_workers,
            target_bases=candidate.target_bases,
            allow_expand=candidate.allow_expand,
            composition=prev.composition,
            target_gateways=candidate.target_gateways,
            target_robos=prev.target_robos,
            target_stargates=max(prev.target_stargates, candidate.target_stargates),
            target_forges=candidate.target_forges,
            want_twilight=prev.want_twilight,
            want_robo_bay=prev.want_robo_bay,
            want_observers=candidate.want_observers,
            upgrades=prev.upgrades,
            attack_supply=candidate.attack_supply,
            want_shield_battery_at_nat=candidate.want_shield_battery_at_nat,
            want_fleet_beacon=prev.want_fleet_beacon or candidate.want_fleet_beacon,
            want_templar_archive=prev.want_templar_archive,
            shield_batteries_target=candidate.shield_batteries_target,
            freeze_gas_and_tech=candidate.freeze_gas_and_tech,
            plan_id=self._active_plan_id,
            milestones=prev.milestones,
            win_prob_estimate=candidate.win_prob_estimate,
            want_mineral_line_cannons=candidate.want_mineral_line_cannons,
        )
        return self._apply_posture_hysteresis(merged, snap.time)

    def _commit(self, plan: Plan, now: float) -> None:
        self._active_plan_id = plan.plan_id
        self._committed_at = now
        self._committed_plan = plan
