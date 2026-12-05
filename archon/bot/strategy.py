"""Pure, side-effect-free strategic planner: (MacroSnapshot, EnemyRead) -> Plan.

Because this module has zero SC2 runtime side effects, every strategic invariant
(expansion pacing, worker scaling, anti-air tech switches, gas-float spending)
is tested in <1s by archon/tests/test_invariants.py before touching a game.
"""

from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.ids.upgrade_id import UpgradeId

from bot.counters import blend_counter_weights
from bot.types import EnemyRead, MacroSnapshot, Plan, Posture


def compute_plan(snap: MacroSnapshot, intel: EnemyRead) -> Plan:
    """Compute a complete, self-consistent execution plan for the current step."""
    t = snap.time
    total_bases = snap.bases + snap.pending_bases

    # Strategic mode flags (L003, L006, L007, L008, L014, L016, L027)
    ling_flood_defense = intel.seen_ling_flood and (t < 330.0 or (total_bases <= 1 and snap.army_supply < 20.0))
    one_base_defense = (intel.seen_one_base_allin and t < 360.0 and total_bases <= 2) or ling_flood_defense
    skytoss_needed = intel.seen_greater_spire_or_broodlord
    mass_air = intel.seen_mass_air
    mass_roach = intel.seen_mass_roach and intel.race == "Zerg" and not skytoss_needed and not mass_air

    # 1. Posture selection
    if not snap.opening_complete and not intel.lethal_home_threat and not one_base_defense:
        posture = Posture.OPENING
    elif intel.lethal_home_threat:
        posture = Posture.DEFEND
    elif one_base_defense or (t < 240.0 and intel.seen_early_aggression):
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
        desired_bases = 4 if (snap.workers >= 44 or snap.minerals >= 700) else 3
    else:
        desired_bases = min(6, max(4, 3 + int((t - 480.0) // 180.0)))

    # Keep base count at least on par with scouted enemy bases when not under lethal attack
    if not intel.lethal_home_threat and t >= 240.0:
        desired_bases = max(desired_bases, min(6, intel.seen_bases))

    # L007 (Mass Roach): re-expand 3rd promptly when we have workers and minerals
    if mass_roach and snap.workers >= 32 and snap.minerals >= 400:
        desired_bases = max(desired_bases, 3)

    # L008 (1-base all-in): do not expand while actively holding a 1-base rush
    if one_base_defense:
        desired_bases = min(desired_bases, max(1, total_bases))

    # L029 (MicroMachine / VeTerran): in mid/late game (t >= 360s) with a standing army (>=1200),
    # small harass squads (e.g. 2 Banshees or a single Medivac drop) must NOT freeze 3rd/4th Nexus
    # expansion while the opponent scales to 70+ workers.
    major_home_threat = intel.lethal_home_threat and (
        t < 360.0
        or snap.army_value < 1200.0
        or intel.home_threat_value >= max(800.0, snap.army_value * 0.45)
    )
    allow_expand = (not major_home_threat) and (total_bases < desired_bases)
    # Scale workers cleanly to full saturation (~22/base, capped at 74)
    target_workers = min(74, max(22, total_bases * 22))
    if one_base_defense:
        target_workers = min(target_workers, 32 if total_bases >= 2 else 22)
    elif posture == Posture.HOLD and t < 240.0:
        target_workers = min(target_workers, 26)

    # 3. Tech & counter-composition (L003, L004, L006, L007, L008, L014)
    freeze_gas_and_tech = one_base_defense
    want_fleet_beacon = skytoss_needed and not one_base_defense
    want_twilight = (
        (not one_base_defense)
        and snap.has_cyber
        and (t >= 260.0 or (total_bases >= 2 and snap.gateways >= 4))
    )
    # L014 (Vesper / Slenderina): unlock Templar Archive -> Archons (100m/300g) as a high-value
    # gas sink once Twilight is ready and gas starts climbing or in mid-game PvP.
    want_templar_archive = (
        (not one_base_defense)
        and (not skytoss_needed)
        and snap.has_twilight
        and total_bases >= 2
        and (snap.vespene >= 400 or (intel.race == "Protoss" and t >= 330.0))
    )
    # Never waste RoboticsBay vs mass air (L003), Brood Lords (L006), pure Mass Roach (L007),
    # 1-base all-ins (L008), or Tempests (L020: 14-range Tempests snipe Colossi for free).
    # However, if enemy ThreatProfile has heavy light_ground (>=0.40, e.g. Enyo's 146 Lings + 17 Hydras
    # alongside Roaches), unlock RoboticsBay for Colossus splash regardless of earlier Roach sightings.
    heavy_light_swarm = intel.threat.light_ground >= 0.40 and intel.threat.armored_air < 0.25
    pvz_wants_robo_bay = intel.race == "Zerg" and (t >= 420.0 or intel.seen_splash or (heavy_light_swarm and t >= 300.0))
    non_zerg_wants_robo_bay = intel.race != "Zerg" and (t >= 340.0 or intel.seen_bio or intel.race == "Terran")
    want_robo_bay = (
        (not one_base_defense)
        and (not mass_air)
        and (not skytoss_needed)
        and (not (mass_roach and not heavy_light_swarm))
        and (not intel.seen_tempest)
        and intel.threat.armored_air < 0.30
        and snap.robos >= 1
        and total_bases >= 2
        and (pvz_wants_robo_bay or non_zerg_wants_robo_bay)
    )

    # L004 + L030: Suppress Stargate pivot vs standard Terran Bio+Medivac+Viking
    # (light_air == 0 and armored_air == 0), but ALWAYS build Stargates when Terran
    # commits to combat air (Banshees -> light_air, BCs -> armored_air).
    terran_pure_bio_support_air = (
        intel.race == "Terran"
        and intel.seen_bio
        and intel.threat.armored_air < 0.20
        and intel.threat.light_air < 0.15
    )
    air_threat_high = intel.threat.air_share >= 0.30 and not terran_pure_bio_support_air
    if one_base_defense:
        # L010 / L025 / L032: Allow 1 defensive Robo + Observer when cloak/lurker/air tech is scouted
        # or gas is banked against non-light-melee rushes (e.g. 1-base Stalkers). Against pure light-melee
        # floods (5-Gate Zealots / 12-Pool Lings), spend 100% on Gateways + Batteries + Adepts/Stalkers.
        pure_light_melee_rush = ling_flood_defense or (
            intel.threat.light_ground >= 0.70
            and intel.threat.armored_ground < 0.15
            and intel.home_threat_value >= 350.0
            and t < 300.0
        )
        want_defensive_robo = (
            intel.seen_cloak_or_burrow
            or intel.seen_lurker
            or intel.seen_air_combat
            or intel.seen_mass_air
            or snap.robos >= 1
            or (snap.vespene >= 200 and snap.gateways >= 3 and not pure_light_melee_rush)
            or (t >= 200.0 and snap.vespene >= 150 and snap.gateways >= 2 and not pure_light_melee_rush)
        )
        target_robos = 1 if want_defensive_robo else 0
        target_stargates = 1 if (mass_air or intel.seen_tempest or air_threat_high) else 0
    elif skytoss_needed:
        target_robos = 1 if (intel.seen_lurker or intel.seen_cloak_or_burrow or snap.robos >= 1) else 0
        target_stargates = 3 if total_bases >= 3 else 2
    elif mass_air or intel.seen_tempest or air_threat_high:
        target_robos = 1 if (intel.seen_cloak_or_burrow or snap.robos >= 1) else 0
        target_stargates = 2 if total_bases >= 2 else 1
        if total_bases >= 3 and snap.vespene >= 400:
            target_stargates = 3
    elif mass_roach and not heavy_light_swarm:
        # L007: keep 2 Robos even on 2 bases so losing 3rd does not halve Immortal output
        target_robos = 2 if total_bases >= 2 else 1
        target_stargates = 1 if (intel.seen_air_combat and total_bases >= 2) else 0
    else:
        # L011: In PvP start Robo by 2:55 (175s) so Observer is ready before 4:00 DT warp-ins.
        robo_time = 175.0 if intel.race == "Protoss" else 220.0
        target_robos = 1 if (total_bases >= 2 or t >= robo_time or intel.seen_cloak_or_burrow) else 0
        if total_bases >= 3 and (want_robo_bay or snap.vespene >= 400 or intel.race == "Protoss"):
            target_robos = 2
        # Never build Stargate/VoidRays into Terran bio+Medivac+Viking (L004),
        # but DO build Stargate when Terran builds combat air like Banshees or BCs (L030).
        target_stargates = (
            1 if (intel.seen_air_combat and total_bases >= 2 and not terran_pure_bio_support_air) else 0
        )

    target_forges = 0
    if not one_base_defense and total_bases >= 2 and t >= 280.0:
        target_forges = 2 if (total_bases >= 3 or t >= 420.0) else 1

    # Gateway scaling: ~3 gates per base + extra when floating minerals (or 4-Gate vs ling flood)
    if one_base_defense:
        base_gates = 4 if (total_bases >= 2 or ling_flood_defense) else 3
        if snap.minerals >= 350:
            base_gates += 1
        target_gateways = min(14, base_gates)
    else:
        base_gates = max(2, total_bases * 3)
        if snap.minerals >= 600 and total_bases >= 2:
            base_gates += 2
        target_gateways = min(14, base_gates)

    if one_base_defense:
        want_observers = 2 if (intel.seen_cloak_or_burrow or intel.seen_lurker) else (1 if target_robos > 0 else 0)
    elif intel.seen_lurker or intel.seen_cloak_or_burrow:
        want_observers = 2
    elif mass_roach:
        # L007: throttle to 1 Observer so Robo production stays focused on Immortals
        want_observers = 1
    else:
        # L023: Keep 1 Observer until 07:00 unless cloak/lurker is scouted so Robo trains Colossi
        want_observers = 2 if t >= 420.0 else 1
    if target_robos == 0:
        want_observers = 0

    if one_base_defense:
        shield_batteries_target = 2 if ling_flood_defense else 3
    elif total_bases >= 2 and (intel.seen_early_aggression or t >= 220.0):
        shield_batteries_target = 1
    else:
        shield_batteries_target = 0

    # 4. Army composition weights
    comp = _choose_composition(
        snap,
        intel,
        want_robo_bay=want_robo_bay,
        one_base_defense=one_base_defense,
        skytoss_needed=skytoss_needed,
        mass_roach=mass_roach,
    )

    # 5. Upgrade priority queue
    # Only emit Forge upgrades when target_forges > 0 (or a Forge already exists) so ares
    # UpgradeController never sneak-builds a premature Forge before our planned timing.
    allow_forge_upgrades = target_forges > 0 or snap.forges > 0
    upgrades: list[UpgradeId] = [UpgradeId.WARPGATERESEARCH]
    if one_base_defense:
        pass
    elif skytoss_needed or mass_air:
        upgrades.extend([
            UpgradeId.BLINKTECH,
            UpgradeId.PROTOSSAIRWEAPONSLEVEL1,
            UpgradeId.PROTOSSAIRARMORSLEVEL1,
            UpgradeId.PROTOSSAIRWEAPONSLEVEL2,
            UpgradeId.PROTOSSAIRWEAPONSLEVEL3,
        ])
        if allow_forge_upgrades:
            upgrades.extend([
                UpgradeId.PROTOSSGROUNDWEAPONSLEVEL1,
                UpgradeId.PROTOSSGROUNDARMORSLEVEL1,
                UpgradeId.PROTOSSGROUNDWEAPONSLEVEL2,
                UpgradeId.PROTOSSSHIELDSLEVEL1,
            ])
    elif mass_roach:
        upgrades.extend([
            UpgradeId.BLINKTECH,
            UpgradeId.CHARGE,
        ])
        if allow_forge_upgrades:
            upgrades.extend([
                UpgradeId.PROTOSSGROUNDWEAPONSLEVEL1,
                UpgradeId.PROTOSSGROUNDARMORSLEVEL1,
                UpgradeId.PROTOSSGROUNDWEAPONSLEVEL2,
                UpgradeId.PROTOSSGROUNDARMORSLEVEL2,
                UpgradeId.PROTOSSGROUNDWEAPONSLEVEL3,
                UpgradeId.PROTOSSGROUNDARMORSLEVEL3,
                UpgradeId.PROTOSSSHIELDSLEVEL1,
            ])
    elif intel.race == "Protoss" and not intel.seen_tempest:
        # L019 (Vesper): Charge Zealots + Immortals + Archons crush PvP ground fights;
        # prioritize Charge ahead of Blink in non-air/non-Tempest PvP.
        upgrades.append(UpgradeId.CHARGE)
        upgrades.append(UpgradeId.BLINKTECH)
        if want_robo_bay or snap.has_robo_bay:
            upgrades.append(UpgradeId.EXTENDEDTHERMALLANCE)
        if allow_forge_upgrades:
            upgrades.extend([
                UpgradeId.PROTOSSGROUNDWEAPONSLEVEL1,
                UpgradeId.PROTOSSGROUNDARMORSLEVEL1,
                UpgradeId.PROTOSSGROUNDWEAPONSLEVEL2,
                UpgradeId.PROTOSSGROUNDARMORSLEVEL2,
                UpgradeId.PROTOSSGROUNDWEAPONSLEVEL3,
                UpgradeId.PROTOSSGROUNDARMORSLEVEL3,
                UpgradeId.PROTOSSSHIELDSLEVEL1,
            ])
    else:
        upgrades.append(UpgradeId.BLINKTECH)
        if want_robo_bay or snap.has_robo_bay:
            upgrades.append(UpgradeId.EXTENDEDTHERMALLANCE)
        upgrades.append(UpgradeId.CHARGE)
        if allow_forge_upgrades:
            upgrades.extend([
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
        want_shield_battery_at_nat=total_bases >= 2 and (intel.seen_early_aggression or one_base_defense or t >= 220.0),
        want_fleet_beacon=want_fleet_beacon,
        want_templar_archive=want_templar_archive,
        shield_batteries_target=shield_batteries_target,
        freeze_gas_and_tech=freeze_gas_and_tech,
    )


def _attack_supply_threshold(snap: MacroSnapshot, intel: EnemyRead) -> int:
    if intel.seen_siege_tanks:
        return 56
    if intel.seen_mass_air or intel.seen_greater_spire_or_broodlord or intel.seen_tempest:
        return 46
    # Generic splash-timing discipline (L026): against heavy light-ground swarms (Ling/Marine)
    # wait for either 1+ splash unit (Colossus/Archon) or 52 supply before marching across the map.
    splash_count = snap.unit_counts.get(UnitID.COLOSSUS, 0) + snap.unit_counts.get(UnitID.ARCHON, 0)
    if intel.threat.light_ground >= 0.60 and splash_count == 0 and (
        snap.has_robo_bay or snap.has_templar or snap.time >= 360.0
    ):
        return 52
    if snap.bases >= 3:
        return 52
    return 36


def _choose_composition(
    snap: MacroSnapshot,
    intel: EnemyRead,
    *,
    want_robo_bay: bool,
    one_base_defense: bool = False,
    skytoss_needed: bool = False,
    mass_roach: bool = False,
) -> dict[UnitID, float]:
    """Return normalized unit weights driven by enemy read + bank feedback."""
    if one_base_defense:
        if intel.seen_ling_flood and intel.race == "Zerg":
            # L009/L016/L027 (Aeolus / AutoClicker): Zealots + ranged Adepts (22 dmg vs Light,
            # 2-shotting Zerglings at 25g each) shred Zergling floods cleanly behind Shield Batteries.
            if snap.has_cyber:
                weights: dict[UnitID, float] = {
                    UnitID.ZEALOT: 0.50,
                    UnitID.ADEPT: 0.40,
                    UnitID.STALKER: 0.10,
                }
            else:
                weights = {
                    UnitID.ZEALOT: 1.0,
                }
        elif (
            intel.race == "Protoss"
            and intel.threat.light_ground >= 0.70
            and intel.threat.armored_ground < 0.15
            and snap.has_cyber
        ):
            # L032 (saycheese): Ranged Adepts (22 dmg vs Light) + kiting Stalkers shred pure Zealot rushes.
            weights = {
                UnitID.ADEPT: 0.45,
                UnitID.STALKER: 0.35,
                UnitID.ZEALOT: 0.20,
            }
        elif snap.robos > 0:
            weights = {
                UnitID.STALKER: 0.52,
                UnitID.ZEALOT: 0.28,
                UnitID.IMMORTAL: 0.20,
            }
        else:
            weights = {
                UnitID.STALKER: 0.62,
                UnitID.ZEALOT: 0.38,
            }
    elif skytoss_needed:
        # L006: Brood Lord / Greater Spire SkyToss transition (drop Colossus/Immortal)
        weights = {
            UnitID.TEMPEST: 0.32,
            UnitID.CARRIER: 0.24,
            UnitID.VOIDRAY: 0.22,
            UnitID.STALKER: 0.14,
            UnitID.ZEALOT: 0.08,
        }
    elif intel.seen_mass_air or intel.seen_tempest:
        # L003 / L020 / L030: Phoenixes shred light air (Banshees/Mutas/Oracles/Ravens),
        # while Void Rays + Blink Stalkers crush armored air (Void Rays/BCs/Tempests/Carriers).
        if intel.threat.light_air >= 0.20 and intel.threat.light_air >= intel.threat.armored_air:
            weights = {
                UnitID.STALKER: 0.45,
                UnitID.PHOENIX: 0.40,
                UnitID.ZEALOT: 0.15,
            }
        else:
            weights = {
                UnitID.STALKER: 0.50,
                UnitID.VOIDRAY: 0.40,
                UnitID.ZEALOT: 0.10,
            }
    elif mass_roach:
        # L007: Heavy Immortal focus vs pure armored Roaches (no Colossi)
        weights = {
            UnitID.IMMORTAL: 0.48,
            UnitID.STALKER: 0.30,
            UnitID.ZEALOT: 0.22,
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
    else:  # Protoss / Random — L019: PvP CIA (Charge Zealot + Immortal + Archon) beats Stalker balls
        if snap.has_templar or snap.time >= 330.0:
            if want_robo_bay and snap.has_robo_bay:
                weights = {
                    UnitID.IMMORTAL: 0.30,
                    UnitID.ZEALOT: 0.28,
                    UnitID.STALKER: 0.24,
                    UnitID.COLOSSUS: 0.18,
                }
            else:
                weights = {
                    UnitID.IMMORTAL: 0.34,
                    UnitID.ZEALOT: 0.34,
                    UnitID.STALKER: 0.32,
                }
        elif want_robo_bay and snap.has_robo_bay:
            weights = {
                UnitID.STALKER: 0.40,
                UnitID.IMMORTAL: 0.24,
                UnitID.COLOSSUS: 0.18,
                UnitID.ZEALOT: 0.18,
            }
        else:
            weights = {
                UnitID.STALKER: 0.52,
                UnitID.IMMORTAL: 0.28,
                UnitID.ZEALOT: 0.20,
            }

    # L014 / L019 / L022: When Templar Archive is ready, warp High Templar -> auto-morph Archons.
    # Because morphed Archons reset living HIGHTEMPLAR count to 0, cap HT demand by live Archon count
    # and require vespene >= 150 (or an odd lone HT waiting for its partner) so SpawnController
    # never deadlocks waiting for 150g while Warp Gates and Robos sit idle.
    archon_count = snap.unit_counts.get(UnitID.ARCHON, 0)
    ht_count = snap.unit_counts.get(UnitID.HIGHTEMPLAR, 0)
    target_archons = max(2, int(snap.army_supply / 18.0))
    need_archons = archon_count < target_archons or snap.vespene >= 450
    can_warp_ht = snap.vespene >= 150 or (ht_count % 2 == 1)
    allow_ht = (
        snap.has_templar
        and not one_base_defense
        and not skytoss_needed
        and not intel.seen_tempest
        and need_archons
        and can_warp_ht
    )
    if allow_ht:
        ht_weight = 0.24 if (intel.race == "Protoss" or snap.vespene >= 450) else 0.14
        weights[UnitID.HIGHTEMPLAR] = weights.get(UnitID.HIGHTEMPLAR, 0.0) + ht_weight

    if intel.seen_air_combat and not intel.seen_mass_air and not skytoss_needed and not one_base_defense:
        weights[UnitID.STALKER] = weights.get(UnitID.STALKER, 0.0) + 0.14
        terran_pure_bio_support = (
            intel.race == "Terran"
            and intel.seen_bio
            and intel.threat.armored_air < 0.20
            and intel.threat.light_air < 0.15
        )
        if not terran_pure_bio_support:
            air_counter = (
                UnitID.PHOENIX
                if (intel.threat.light_air >= 0.15 and intel.threat.light_air >= intel.threat.armored_air)
                else UnitID.VOIDRAY
            )
            weights[air_counter] = weights.get(air_counter, 0.0) + 0.14
        weights[UnitID.ZEALOT] = max(0.08, weights.get(UnitID.ZEALOT, 0.0) - 0.10)

    # Generic ThreatProfile x COUNTER_MATRIX blend (adapts smoothly to mixed/unseen enemy comps)
    if not one_base_defense and not skytoss_needed:
        weights = blend_counter_weights(
            weights,
            intel.threat,
            snap,
            intel,
            want_robo_bay=want_robo_bay,
            allow_ht=allow_ht,
            blend_strength=0.45,
        )

    # Bank-driven feedback (Principle 3: never float gas while building mineral-only units)
    if snap.vespene >= 450 and snap.minerals < 450:
        weights[UnitID.ZEALOT] = min(weights.get(UnitID.ZEALOT, 0.0), 0.05)
        weights[UnitID.STALKER] = weights.get(UnitID.STALKER, 0.0) + 0.15
        if allow_ht:
            weights[UnitID.HIGHTEMPLAR] = weights.get(UnitID.HIGHTEMPLAR, 0.0) + 0.25
        elif skytoss_needed and snap.stargates > 0:
            air_unit = UnitID.TEMPEST if snap.fleet_beacons > 0 else UnitID.VOIDRAY
            weights[air_unit] = weights.get(air_unit, 0.0) + 0.15
        elif snap.stargates > 0:
            air_unit = (
                UnitID.PHOENIX
                if (intel.threat.light_air >= 0.20 and intel.threat.light_air >= intel.threat.armored_air)
                else UnitID.VOIDRAY
            )
            weights[air_unit] = weights.get(air_unit, 0.0) + 0.15
        elif want_robo_bay and snap.has_robo_bay:
            weights[UnitID.COLOSSUS] = weights.get(UnitID.COLOSSUS, 0.0) + 0.15
    elif snap.minerals >= 600 and snap.vespene < 100:
        weights[UnitID.ZEALOT] = weights.get(UnitID.ZEALOT, 0.0) + 0.25

    total = sum(weights.values()) or 1.0
    return {k: v / total for k, v in weights.items() if v > 0}
