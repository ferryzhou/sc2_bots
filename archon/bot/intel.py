"""Scouting and persistent enemy intelligence -> immutable EnemyRead."""

from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.unit import Unit

from bot.types import EnemyRead, ThreatProfile

LIGHT_GROUND_TYPES = {
    UnitID.ZERGLING,
    UnitID.ZERGLINGBURROWED,
    UnitID.BANELING,
    UnitID.BANELINGBURROWED,
    UnitID.HYDRALISK,
    UnitID.HYDRALISKBURROWED,
    UnitID.MARINE,
    UnitID.REAPER,
    UnitID.HELLION,
    UnitID.GHOST,
    UnitID.ZEALOT,
    UnitID.ADEPT,
    UnitID.HIGHTEMPLAR,
    UnitID.DARKTEMPLAR,
    UnitID.SENTRY,
}
ARMORED_GROUND_TYPES = {
    UnitID.ROACH,
    UnitID.ROACHBURROWED,
    UnitID.RAVAGER,
    UnitID.ULTRALISK,
    UnitID.MARAUDER,
    UnitID.SIEGETANK,
    UnitID.SIEGETANKSIEGED,
    UnitID.THOR,
    UnitID.THORAP,
    UnitID.CYCLONE,
    UnitID.HELLIONTANK,
    UnitID.STALKER,
    UnitID.IMMORTAL,
    UnitID.COLOSSUS,
    UnitID.DISRUPTOR,
    UnitID.ARCHON,
}
LIGHT_AIR_TYPES = {
    UnitID.MUTALISK,
    UnitID.PHOENIX,
    UnitID.ORACLE,
    UnitID.BANSHEE,
}
ARMORED_AIR_TYPES = {
    UnitID.VOIDRAY,
    UnitID.CARRIER,
    UnitID.TEMPEST,
    UnitID.BATTLECRUISER,
    UnitID.BROODLORD,
    UnitID.CORRUPTOR,
    UnitID.MOTHERSHIP,
}
LONG_RANGE_SIEGE_TYPES = {
    UnitID.TEMPEST,
    UnitID.BROODLORD,
    UnitID.SIEGETANKSIEGED,
    UnitID.LIBERATORAG,
    UnitID.LURKERMP,
    UnitID.LURKERMPBURROWED,
}

AIR_COMBAT_TYPES = {
    UnitID.VOIDRAY,
    UnitID.PHOENIX,
    UnitID.ORACLE,
    UnitID.CARRIER,
    UnitID.TEMPEST,
    UnitID.MUTALISK,
    UnitID.CORRUPTOR,
    UnitID.BROODLORD,
    UnitID.BANSHEE,
    UnitID.VIKINGFIGHTER,
    UnitID.LIBERATOR,
    UnitID.LIBERATORAG,
    UnitID.BATTLECRUISER,
}

AIR_TECH_STRUCTURES = {
    UnitID.STARGATE,
    UnitID.FLEETBEACON,
    UnitID.STARPORT,
    UnitID.SPIRE,
    UnitID.GREATERSPIRE,
}

CLOAK_ENABLERS = {
    UnitID.DARKSHRINE,
    UnitID.DARKTEMPLAR,
    UnitID.BANSHEE,
    UnitID.STARPORTTECHLAB,
    UnitID.GHOST,
    UnitID.GHOSTACADEMY,
    UnitID.WIDOWMINE,
    UnitID.WIDOWMINEBURROWED,
    UnitID.LURKERMP,
    UnitID.LURKERMPBURROWED,
    UnitID.LURKERDENMP,
    UnitID.ROACHBURROWED,
    UnitID.MOTHERSHIP,
}

BIO_TYPES = {UnitID.MARINE, UnitID.MARAUDER, UnitID.MEDIVAC, UnitID.GHOST}
MECH_TYPES = {
    UnitID.SIEGETANK,
    UnitID.SIEGETANKSIEGED,
    UnitID.THOR,
    UnitID.THORAP,
    UnitID.HELLION,
    UnitID.HELLIONTANK,
    UnitID.CYCLONE,
    UnitID.BATTLECRUISER,
}
SPLASH_TYPES = {
    UnitID.COLOSSUS,
    UnitID.HIGHTEMPLAR,
    UnitID.DISRUPTOR,
    UnitID.SIEGETANK,
    UnitID.SIEGETANKSIEGED,
    UnitID.BANELING,
    UnitID.LURKERMP,
    UnitID.LURKERMPBURROWED,
}
TOWN_HALLS = {
    UnitID.NEXUS,
    UnitID.COMMANDCENTER,
    UnitID.ORBITALCOMMAND,
    UnitID.PLANETARYFORTRESS,
    UnitID.HATCHERY,
    UnitID.LAIR,
    UnitID.HIVE,
}
NON_COMBAT = {
    UnitID.PROBE,
    UnitID.SCV,
    UnitID.DRONE,
    UnitID.MULE,
    UnitID.OVERLORD,
    UnitID.OVERSEER,
    UnitID.OBSERVER,
    UnitID.LARVA,
    UnitID.EGG,
    UnitID.INTERCEPTOR,
}


def unit_value(bot, u: Unit) -> float:
    try:
        cost = bot.calculate_unit_value(u.type_id)
        return float(cost.minerals + cost.vespene)
    except Exception:
        return 100.0


# Air units that threaten ground armies and warrant a dedicated Stargate/anti-air switch
# (explicitly excludes support/anti-colossus air like Medivac, Raven, Viking, WarpPrism).
MASS_AIR_THREAT_TYPES = {
    UnitID.VOIDRAY,
    UnitID.CARRIER,
    UnitID.TEMPEST,
    UnitID.MUTALISK,
    UnitID.BROODLORD,
    UnitID.BATTLECRUISER,
    UnitID.BANSHEE,
    UnitID.ORACLE,
    UnitID.PHOENIX,
}

LURKER_TYPES = {
    UnitID.LURKERMP,
    UnitID.LURKERMPBURROWED,
    UnitID.LURKERDENMP,
}

ROACH_RAVAGER_TYPES = {
    UnitID.ROACH,
    UnitID.ROACHBURROWED,
    UnitID.RAVAGER,
}

LING_HYDRA_TYPES = {
    UnitID.ZERGLING,
    UnitID.ZERGLINGBURROWED,
    UnitID.HYDRALISK,
    UnitID.HYDRALISKBURROWED,
    UnitID.BANELING,
    UnitID.BANELINGBURROWED,
}


class IntelTracker:
    """Tracks persistent observations about the enemy without touching macro/combat."""

    def __init__(self) -> None:
        self._seen_base_positions: list[tuple[float, float]] = []
        self._seen_air_combat = False
        self._seen_mass_air = False
        self._seen_cloak_or_burrow = False
        self._seen_siege_tanks = False
        self._seen_bio = False
        self._seen_mech = False
        self._seen_splash = False
        self._seen_early_aggression = False
        self._seen_greater_spire_or_broodlord = False
        self._seen_lurker = False
        self._seen_roach_warren = False
        self._seen_mass_roach = False
        self._seen_one_base_allin = False
        self._seen_ling_flood = False
        self._seen_tempest = False
        self._peak_air_units = 0
        self._seen_air_tech_count = 0
        self._peak_roach_ravager = 0
        self._peak_lings = 0
        self._threat_ema: dict[str, float] = {
            "light_ground": 0.0,
            "armored_ground": 0.0,
            "light_air": 0.0,
            "armored_air": 0.0,
            "long_range_siege": 0.0,
        }

    def update(self, bot) -> EnemyRead:
        enemies = bot.enemy_units
        enemy_structs = bot.enemy_structures

        enemy_gates = 0
        enemy_factories = 0
        enemy_starports = 0
        enemy_barracks = 0

        # Track distinct enemy base positions and key tech structures seen
        for s in enemy_structs:
            if s.type_id in TOWN_HALLS:
                pos = (round(s.position.x, 0), round(s.position.y, 0))
                if all(abs(pos[0] - px) + abs(pos[1] - py) > 6 for px, py in self._seen_base_positions):
                    self._seen_base_positions.append(pos)
            if s.type_id in CLOAK_ENABLERS:
                self._seen_cloak_or_burrow = True
            if s.type_id == UnitID.GREATERSPIRE:
                self._seen_greater_spire_or_broodlord = True
            if s.type_id == UnitID.FLEETBEACON:
                self._seen_tempest = True
            if s.type_id in LURKER_TYPES:
                self._seen_lurker = True
            if s.type_id == UnitID.ROACHWARREN:
                self._seen_roach_warren = True
            if s.type_id in {UnitID.GATEWAY, UnitID.WARPGATE}:
                enemy_gates += 1
            elif s.type_id in {UnitID.FACTORY, UnitID.FACTORYFLYING}:
                enemy_factories += 1
            elif s.type_id in {UnitID.STARPORT, UnitID.STARPORTFLYING}:
                enemy_starports += 1
            elif s.type_id in {UnitID.BARRACKS, UnitID.BARRACKSFLYING}:
                enemy_barracks += 1

        stargate_or_spire = sum(
            1 for s in enemy_structs if s.type_id in {UnitID.STARGATE, UnitID.SPIRE, UnitID.GREATERSPIRE}
        )
        # L030 (MicroMachine / who): Standard Terran Bio uses 1 Starport (Medivac/Viking).
        # 2+ Starports ALWAYS signals air-tech commitment (Mass Banshee / BC / SkyTerran)
        # even when Marines are also present.
        multi_starports = enemy_starports if enemy_starports >= 2 else 0
        self._seen_air_tech_count = max(self._seen_air_tech_count, stargate_or_spire, multi_starports)

        enemy_army_val = 0.0
        enemy_air_val = 0.0
        enemy_ground_val = 0.0
        home_threat_val = 0.0
        mass_air_units_now = 0
        roach_ravager_now = 0
        ling_hydra_now = 0
        tick_threat: dict[str, float] = {k: 0.0 for k in self._threat_ema}

        townhalls = bot.townhalls
        # L026 (Apidae / Enyo): detect proxy / cannon-rush / natural-block structures near our base
        if bot.time < 270.0 and townhalls:
            proxy_types = {
                UnitID.PHOTONCANNON,
                UnitID.PYLON,
                UnitID.BUNKER,
                UnitID.SPINECRAWLER,
                UnitID.BARRACKS,
                UnitID.GATEWAY,
                UnitID.HATCHERY,
            }
            for s in enemy_structs:
                if s.type_id in proxy_types and townhalls.closest_distance_to(s) < 28.0:
                    home_threat_val += 250.0 if s.type_id in {UnitID.PHOTONCANNON, UnitID.BUNKER, UnitID.SPINECRAWLER} else 150.0
        for e in enemies:
            if e.type_id in CLOAK_ENABLERS or e.is_cloaked or e.is_burrowed:
                self._seen_cloak_or_burrow = True
            if e.type_id == UnitID.BROODLORD:
                self._seen_greater_spire_or_broodlord = True
            if e.type_id == UnitID.TEMPEST:
                self._seen_tempest = True
            if e.type_id in LURKER_TYPES:
                self._seen_lurker = True
            if e.type_id in {UnitID.SIEGETANK, UnitID.SIEGETANKSIEGED}:
                self._seen_siege_tanks = True
            if e.type_id in BIO_TYPES:
                self._seen_bio = True
            if e.type_id in MECH_TYPES:
                self._seen_mech = True
            if e.type_id in SPLASH_TYPES:
                self._seen_splash = True
            if e.type_id in NON_COMBAT:
                continue

            if e.type_id in ROACH_RAVAGER_TYPES:
                roach_ravager_now += 1
            elif e.type_id in LING_HYDRA_TYPES:
                ling_hydra_now += 1

            val = unit_value(bot, e)
            enemy_army_val += val
            if e.type_id in LIGHT_GROUND_TYPES:
                tick_threat["light_ground"] += val
            elif e.type_id in ARMORED_GROUND_TYPES:
                tick_threat["armored_ground"] += val
            if e.type_id in LIGHT_AIR_TYPES:
                tick_threat["light_air"] += val
            elif e.type_id in ARMORED_AIR_TYPES:
                tick_threat["armored_air"] += val
            if e.type_id in LONG_RANGE_SIEGE_TYPES:
                tick_threat["long_range_siege"] += val

            if e.type_id in MASS_AIR_THREAT_TYPES:
                self._seen_air_combat = True
                enemy_air_val += val
                mass_air_units_now += 1
            elif e.type_id in AIR_COMBAT_TYPES:
                self._seen_air_combat = True
            else:
                enemy_ground_val += val

            if townhalls and townhalls.closest_distance_to(e) < 28.0:
                home_threat_val += val

        # Update rolling EMA threat profile whenever combat units are observed
        tick_total = sum(tick_threat.values())
        if tick_total > 0.0:
            alpha = 0.20 if sum(self._threat_ema.values()) > 0.0 else 1.0
            for k, v in tick_threat.items():
                self._threat_ema[k] = (1.0 - alpha) * self._threat_ema[k] + alpha * v
        ema_total = sum(self._threat_ema.values())
        if ema_total > 0.0:
            threat_profile = ThreatProfile(
                light_ground=self._threat_ema["light_ground"] / ema_total,
                armored_ground=self._threat_ema["armored_ground"] / ema_total,
                light_air=self._threat_ema["light_air"] / ema_total,
                armored_air=self._threat_ema["armored_air"] / ema_total,
                long_range_siege=self._threat_ema["long_range_siege"] / ema_total,
            )
        else:
            threat_profile = ThreatProfile()

        self._peak_air_units = max(self._peak_air_units, mass_air_units_now)
        # Never classify Terran bio+Medivac+Viking as mass-air (Lesson L004)
        if (
            self._peak_air_units >= 4
            or self._seen_air_tech_count >= 2
            or (enemy_air_val >= 800 and enemy_air_val > enemy_ground_val * 0.8)
        ):
            self._seen_mass_air = True

        # Mass Roach detection (Lesson L007): only latch on ticks where Roaches are actively
        # observed and Roach-heavy ratio holds; unlatch if Zerg pivots to heavy Ling/Hydra (Enyo).
        self._peak_roach_ravager = max(self._peak_roach_ravager, roach_ravager_now)
        roach_heavy = roach_ravager_now > 0 and ling_hydra_now <= roach_ravager_now * 1.5
        if roach_heavy and (
            roach_ravager_now >= 5
            or (self._seen_roach_warren and roach_ravager_now >= 3)
        ):
            self._seen_mass_roach = True
        elif ling_hydra_now >= 12 and ling_hydra_now > roach_ravager_now * 2.0:
            self._seen_mass_roach = False

        seen_bases = max(1, len(self._seen_base_positions))
        self._peak_lings = max(self._peak_lings, ling_hydra_now)

        # Early Spawning Pool detection (12-Pool / 13-12 / 3-Hatch Ling Flood, L009/L016/L028).
        # Standard 16-Hatch/17-Pool hits 75% around 90s and finishes ~100s; require >=90% before
        # 90s (or 3-Hatch fast pool before 115s) so normal macro Zerg never traps us on 1 base.
        early_pool = any(
            s.type_id == UnitID.SPAWNINGPOOL
            and (
                (getattr(s, "build_progress", 1.0) >= 0.90 and bot.time < 90.0)
                or (seen_bases >= 3 and getattr(s, "build_progress", 1.0) >= 0.85 and bot.time < 115.0)
            )
            for s in enemy_structs
        )

        if early_pool or (bot.time < 270.0 and ling_hydra_now >= 12) or (
            bot.time < 180.0 and home_threat_val >= 150.0 and ling_hydra_now >= 4
        ):
            self._seen_ling_flood = True
        elif self._seen_ling_flood and bot.time >= 195.0 and self._peak_lings < 6 and home_threat_val <= 0.0:
            # L028 (who): unlatch false-positive early_pool if no ling wave actually arrived by 03:15
            self._seen_ling_flood = False
            self._seen_one_base_allin = False

        # Early aggression: meaningful enemy combat force near our side before 4:30
        # (or early Zergling wave arriving at our base before 3:00 — L009)
        if (bot.time < 270.0 and home_threat_val >= 350.0) or (
            bot.time < 180.0 and home_threat_val >= 150.0 and ling_hydra_now >= 4
        ) or early_pool:
            self._seen_early_aggression = True

        # Proactive 1-base all-in detection (Lesson L008 / L009)
        if bot.time < 330.0 and seen_bases <= 1:
            if (
                self._seen_early_aggression
                or early_pool
                or enemy_gates >= 3
                or (enemy_factories >= 1 and enemy_starports >= 1)
                or enemy_barracks >= 3
                or (bot.time < 210.0 and enemy_army_val >= 450.0)
            ):
                self._seen_one_base_allin = True

        # Lethal home threat: enemy force actively threatening bases right now
        lethal = home_threat_val >= 450.0 or (bot.time < 300.0 and home_threat_val >= 250.0) or (
            bot.time < 180.0 and home_threat_val >= 150.0 and ling_hydra_now >= 4
        )

        return EnemyRead(
            race=bot.enemy_race.name,
            seen_bases=seen_bases,
            seen_early_aggression=self._seen_early_aggression,
            seen_air_combat=self._seen_air_combat,
            seen_mass_air=self._seen_mass_air,
            seen_cloak_or_burrow=self._seen_cloak_or_burrow,
            seen_siege_tanks=self._seen_siege_tanks,
            seen_bio=self._seen_bio,
            seen_mech=self._seen_mech,
            seen_splash=self._seen_splash,
            enemy_army_value=enemy_army_val,
            enemy_air_value=enemy_air_val,
            enemy_ground_value=enemy_ground_val,
            home_threat_value=home_threat_val,
            lethal_home_threat=lethal,
            seen_greater_spire_or_broodlord=self._seen_greater_spire_or_broodlord,
            seen_lurker=self._seen_lurker,
            seen_mass_roach=self._seen_mass_roach,
            seen_one_base_allin=self._seen_one_base_allin and seen_bases <= 1,
            seen_ling_flood=self._seen_ling_flood,
            seen_tempest=self._seen_tempest,
            threat=threat_profile,
        )
