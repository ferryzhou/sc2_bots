"""Scouting and persistent enemy intelligence -> immutable EnemyRead."""

from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.unit import Unit

from bot.types import EnemyRead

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
        self._peak_air_units = 0
        self._seen_air_tech_count = 0

    def update(self, bot) -> EnemyRead:
        enemies = bot.enemy_units
        enemy_structs = bot.enemy_structures

        # Track distinct enemy base positions seen
        for s in enemy_structs:
            if s.type_id in TOWN_HALLS:
                pos = (round(s.position.x, 0), round(s.position.y, 0))
                if all(abs(pos[0] - px) + abs(pos[1] - py) > 6 for px, py in self._seen_base_positions):
                    self._seen_base_positions.append(pos)
            if s.type_id in CLOAK_ENABLERS:
                self._seen_cloak_or_burrow = True

        stargate_or_spire = sum(
            1 for s in enemy_structs if s.type_id in {UnitID.STARGATE, UnitID.SPIRE, UnitID.GREATERSPIRE}
        )
        self._seen_air_tech_count = max(self._seen_air_tech_count, stargate_or_spire)

        enemy_army_val = 0.0
        enemy_air_val = 0.0
        enemy_ground_val = 0.0
        home_threat_val = 0.0
        mass_air_units_now = 0

        townhalls = bot.townhalls
        for e in enemies:
            if e.type_id in CLOAK_ENABLERS or e.is_cloaked or e.is_burrowed:
                self._seen_cloak_or_burrow = True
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

            val = unit_value(bot, e)
            enemy_army_val += val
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

        self._peak_air_units = max(self._peak_air_units, mass_air_units_now)
        # Never classify Terran bio+Medivac+Viking as mass-air (Lesson L004)
        if (
            self._peak_air_units >= 4
            or self._seen_air_tech_count >= 2
            or (enemy_air_val >= 800 and enemy_air_val > enemy_ground_val * 0.8)
        ):
            self._seen_mass_air = True

        # Early aggression: meaningful enemy combat force near our side before 4:30
        if bot.time < 270.0 and home_threat_val >= 350.0:
            self._seen_early_aggression = True

        # Lethal home threat: enemy force actively threatening bases right now
        lethal = home_threat_val >= 450.0 or (bot.time < 300.0 and home_threat_val >= 250.0)

        return EnemyRead(
            race=bot.enemy_race.name,
            seen_bases=max(1, len(self._seen_base_positions)),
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
        )
