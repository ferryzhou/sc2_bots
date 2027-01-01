"""Pure-Python SC2 race tech-tree catalog and name normalization helpers.

Zero ``sc2`` imports so schema validation, config linting, and unit tests run
anywhere (including headless CI or dev containers without StarCraft II).
All canonical names match ``python-sc2`` ``UnitTypeId`` / ``UpgradeId`` /
``AbilityId`` enum member names exactly.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .enums import AddonType, SparringRace


@dataclass(frozen=True)
class RaceDefaults:
    """Core race-specific structure and unit identifiers."""

    townhall: str
    townhall_family: tuple[str, ...]
    worker: str
    gas_structure: str
    supply_id: str
    supply_is_unit: bool


@dataclass(frozen=True)
class UnitSpec:
    """Metadata describing how to produce or morph a unit."""

    name: str
    race: SparringRace
    producer: str
    tech_prereqs: tuple[str, ...] = ()
    required_addon: AddonType = AddonType.NONE
    is_morph: bool = False
    morph_ability: str | None = None
    warpgate_ability: str | None = None
    supply: float = 1.0
    minerals: int = 0
    vespene: int = 0
    batch_size: int = 1


@dataclass(frozen=True)
class StructureSpec:
    """Metadata describing how to construct or morph a structure."""

    name: str
    race: SparringRace
    tech_prereqs: tuple[str, ...] = ()
    is_morph_from: str | None = None
    morph_ability: str | None = None
    needs_pylon: bool = False
    needs_creep: bool = False
    is_addon: bool = False
    minerals: int = 0
    vespene: int = 0


@dataclass(frozen=True)
class UpgradeSpec:
    """Metadata describing where and how to research an upgrade."""

    name: str
    race: SparringRace
    research_building: str
    tech_prereqs: tuple[str, ...] = ()
    minerals: int = 0
    vespene: int = 0
    research_time_s: float = 90.0


RACE_DEFAULTS: dict[SparringRace, RaceDefaults] = {
    SparringRace.PROTOSS: RaceDefaults(
        townhall="NEXUS",
        townhall_family=("NEXUS",),
        worker="PROBE",
        gas_structure="ASSIMILATOR",
        supply_id="PYLON",
        supply_is_unit=False,
    ),
    SparringRace.TERRAN: RaceDefaults(
        townhall="COMMANDCENTER",
        townhall_family=("COMMANDCENTER", "ORBITALCOMMAND", "PLANETARYFORTRESS"),
        worker="SCV",
        gas_structure="REFINERY",
        supply_id="SUPPLYDEPOT",
        supply_is_unit=False,
    ),
    SparringRace.ZERG: RaceDefaults(
        townhall="HATCHERY",
        townhall_family=("HATCHERY", "LAIR", "HIVE"),
        worker="DRONE",
        gas_structure="EXTRACTOR",
        supply_id="OVERLORD",
        supply_is_unit=True,
    ),
}

EQUIVALENT_STRUCTURES: dict[str, tuple[str, ...]] = {
    "GATEWAY": ("GATEWAY", "WARPGATE"),
    "SUPPLYDEPOT": ("SUPPLYDEPOT", "SUPPLYDEPOTLOWERED"),
    "COMMANDCENTER": ("COMMANDCENTER", "ORBITALCOMMAND", "PLANETARYFORTRESS"),
    "HATCHERY": ("HATCHERY", "LAIR", "HIVE"),
    "LAIR": ("LAIR", "HIVE"),
    "SPIRE": ("SPIRE", "GREATERSPIRE"),
}

EQUIVALENT_UNITS: dict[str, tuple[str, ...]] = {
    "SIEGETANK": ("SIEGETANK", "SIEGETANKSIEGED"),
    "LIBERATOR": ("LIBERATOR", "LIBERATORAG"),
    "WIDOWMINE": ("WIDOWMINE", "WIDOWMINEBURROWED"),
    "HELLION": ("HELLION", "HELLIONTANK"),
    "VIKINGFIGHTER": ("VIKINGFIGHTER", "VIKINGASSAULT"),
    "BANELING": ("BANELING", "BANELINGCOCOON", "BANELINGBURROWED"),
    "RAVAGER": ("RAVAGER", "RAVAGERCOCOON"),
    "LURKERMP": ("LURKERMP", "LURKERMPBURROWED", "LURKERMPEGG"),
    "OVERSEER": ("OVERSEER", "OVERSEERSIEGEMODE", "OVERLORDCOCOON"),
    "ROACH": ("ROACH", "ROACHBURROWED"),
    "HYDRALISK": ("HYDRALISK", "HYDRALISKBURROWED"),
    "OBSERVER": ("OBSERVER", "OBSERVERSIEGEMODE"),
}

ADDON_FOR_STRUCTURE: dict[tuple[str, AddonType], str] = {
    ("BARRACKS", AddonType.TECHLAB): "BARRACKSTECHLAB",
    ("BARRACKS", AddonType.REACTOR): "BARRACKSREACTOR",
    ("FACTORY", AddonType.TECHLAB): "FACTORYTECHLAB",
    ("FACTORY", AddonType.REACTOR): "FACTORYREACTOR",
    ("STARPORT", AddonType.TECHLAB): "STARPORTTECHLAB",
    ("STARPORT", AddonType.REACTOR): "STARPORTREACTOR",
}

UNITS: dict[str, UnitSpec] = {
    # --- Protoss ---
    "PROBE": UnitSpec("PROBE", SparringRace.PROTOSS, "NEXUS", supply=1, minerals=50),
    "ZEALOT": UnitSpec(
        "ZEALOT", SparringRace.PROTOSS, "GATEWAY",
        warpgate_ability="WARPGATETRAIN_ZEALOT", supply=2, minerals=100,
    ),
    "STALKER": UnitSpec(
        "STALKER", SparringRace.PROTOSS, "GATEWAY",
        tech_prereqs=("CYBERNETICSCORE",),
        warpgate_ability="WARPGATETRAIN_STALKER", supply=2, minerals=125, vespene=50,
    ),
    "ADEPT": UnitSpec(
        "ADEPT", SparringRace.PROTOSS, "GATEWAY",
        tech_prereqs=("CYBERNETICSCORE",),
        warpgate_ability="TRAINWARP_ADEPT", supply=2, minerals=100, vespene=25,
    ),
    "SENTRY": UnitSpec(
        "SENTRY", SparringRace.PROTOSS, "GATEWAY",
        tech_prereqs=("CYBERNETICSCORE",),
        warpgate_ability="WARPGATETRAIN_SENTRY", supply=2, minerals=50, vespene=100,
    ),
    "IMMORTAL": UnitSpec(
        "IMMORTAL", SparringRace.PROTOSS, "ROBOTICSFACILITY",
        supply=4, minerals=275, vespene=100,
    ),
    "COLOSSUS": UnitSpec(
        "COLOSSUS", SparringRace.PROTOSS, "ROBOTICSFACILITY",
        tech_prereqs=("ROBOTICSBAY",), supply=6, minerals=300, vespene=200,
    ),
    "OBSERVER": UnitSpec(
        "OBSERVER", SparringRace.PROTOSS, "ROBOTICSFACILITY",
        supply=1, minerals=25, vespene=75,
    ),
    "WARPPRISM": UnitSpec(
        "WARPPRISM", SparringRace.PROTOSS, "ROBOTICSFACILITY",
        supply=2, minerals=250, vespene=0,
    ),
    "PHOENIX": UnitSpec(
        "PHOENIX", SparringRace.PROTOSS, "STARGATE",
        supply=2, minerals=150, vespene=100,
    ),
    "VOIDRAY": UnitSpec(
        "VOIDRAY", SparringRace.PROTOSS, "STARGATE",
        supply=4, minerals=250, vespene=150,
    ),
    "ORACLE": UnitSpec(
        "ORACLE", SparringRace.PROTOSS, "STARGATE",
        supply=3, minerals=150, vespene=150,
    ),
    "CARRIER": UnitSpec(
        "CARRIER", SparringRace.PROTOSS, "STARGATE",
        tech_prereqs=("FLEETBEACON",), supply=6, minerals=350, vespene=250,
    ),
    "HIGHTEMPLAR": UnitSpec(
        "HIGHTEMPLAR", SparringRace.PROTOSS, "GATEWAY",
        tech_prereqs=("TEMPLARARCHIVE",),
        warpgate_ability="WARPGATETRAIN_HIGHTEMPLAR", supply=2, minerals=50, vespene=150,
    ),
    "DARKTEMPLAR": UnitSpec(
        "DARKTEMPLAR", SparringRace.PROTOSS, "GATEWAY",
        tech_prereqs=("DARKSHRINE",),
        warpgate_ability="WARPGATETRAIN_DARKTEMPLAR", supply=2, minerals=125, vespene=125,
    ),
    "ARCHON": UnitSpec(
        "ARCHON", SparringRace.PROTOSS, "HIGHTEMPLAR",
        tech_prereqs=("TEMPLARARCHIVE",),
        is_morph=True, morph_ability="MORPH_ARCHON", supply=4, minerals=0, vespene=0,
    ),
    # --- Terran ---
    "SCV": UnitSpec("SCV", SparringRace.TERRAN, "COMMANDCENTER", supply=1, minerals=50),
    "MARINE": UnitSpec("MARINE", SparringRace.TERRAN, "BARRACKS", supply=1, minerals=50),
    "MARAUDER": UnitSpec(
        "MARAUDER", SparringRace.TERRAN, "BARRACKS",
        required_addon=AddonType.TECHLAB, supply=2, minerals=100, vespene=25,
    ),
    "REAPER": UnitSpec(
        "REAPER", SparringRace.TERRAN, "BARRACKS", supply=1, minerals=50, vespene=50,
    ),
    "GHOST": UnitSpec(
        "GHOST", SparringRace.TERRAN, "BARRACKS",
        tech_prereqs=("GHOSTACADEMY",), required_addon=AddonType.TECHLAB,
        supply=2, minerals=150, vespene=125,
    ),
    "HELLION": UnitSpec(
        "HELLION", SparringRace.TERRAN, "FACTORY", supply=2, minerals=100, vespene=0,
    ),
    "HELLIONTANK": UnitSpec(
        "HELLIONTANK", SparringRace.TERRAN, "FACTORY",
        tech_prereqs=("ARMORY",), supply=2, minerals=100, vespene=0,
    ),
    "WIDOWMINE": UnitSpec(
        "WIDOWMINE", SparringRace.TERRAN, "FACTORY", supply=2, minerals=75, vespene=25,
    ),
    "CYCLONE": UnitSpec(
        "CYCLONE", SparringRace.TERRAN, "FACTORY",
        required_addon=AddonType.TECHLAB, supply=3, minerals=150, vespene=100,
    ),
    "SIEGETANK": UnitSpec(
        "SIEGETANK", SparringRace.TERRAN, "FACTORY",
        required_addon=AddonType.TECHLAB, supply=3, minerals=150, vespene=125,
    ),
    "THOR": UnitSpec(
        "THOR", SparringRace.TERRAN, "FACTORY",
        tech_prereqs=("ARMORY",), required_addon=AddonType.TECHLAB,
        supply=6, minerals=300, vespene=200,
    ),
    "VIKINGFIGHTER": UnitSpec(
        "VIKINGFIGHTER", SparringRace.TERRAN, "STARPORT", supply=2, minerals=150, vespene=75,
    ),
    "MEDIVAC": UnitSpec(
        "MEDIVAC", SparringRace.TERRAN, "STARPORT", supply=2, minerals=100, vespene=100,
    ),
    "LIBERATOR": UnitSpec(
        "LIBERATOR", SparringRace.TERRAN, "STARPORT", supply=3, minerals=150, vespene=150,
    ),
    "BANSHEE": UnitSpec(
        "BANSHEE", SparringRace.TERRAN, "STARPORT",
        required_addon=AddonType.TECHLAB, supply=3, minerals=150, vespene=100,
    ),
    "RAVEN": UnitSpec(
        "RAVEN", SparringRace.TERRAN, "STARPORT",
        required_addon=AddonType.TECHLAB, supply=2, minerals=100, vespene=150,
    ),
    "BATTLECRUISER": UnitSpec(
        "BATTLECRUISER", SparringRace.TERRAN, "STARPORT",
        tech_prereqs=("FUSIONCORE",), required_addon=AddonType.TECHLAB,
        supply=6, minerals=400, vespene=300,
    ),
    # --- Zerg ---
    "DRONE": UnitSpec("DRONE", SparringRace.ZERG, "LARVA", supply=1, minerals=50),
    "OVERLORD": UnitSpec("OVERLORD", SparringRace.ZERG, "LARVA", supply=0, minerals=100),
    "OVERSEER": UnitSpec(
        "OVERSEER", SparringRace.ZERG, "OVERLORD",
        tech_prereqs=("LAIR",), is_morph=True, morph_ability="MORPH_OVERSEER",
        supply=0, minerals=50, vespene=50,
    ),
    "QUEEN": UnitSpec(
        "QUEEN", SparringRace.ZERG, "HATCHERY",
        tech_prereqs=("SPAWNINGPOOL",), supply=2, minerals=150,
    ),
    "ZERGLING": UnitSpec(
        "ZERGLING", SparringRace.ZERG, "LARVA",
        tech_prereqs=("SPAWNINGPOOL",), supply=1, minerals=50, batch_size=2,
    ),
    "BANELING": UnitSpec(
        "BANELING", SparringRace.ZERG, "ZERGLING",
        tech_prereqs=("BANELINGNEST",), is_morph=True,
        morph_ability="MORPHTOBANELING_BANELING", supply=0.5, minerals=25, vespene=25,
    ),
    "ROACH": UnitSpec(
        "ROACH", SparringRace.ZERG, "LARVA",
        tech_prereqs=("ROACHWARREN",), supply=2, minerals=75, vespene=25,
    ),
    "RAVAGER": UnitSpec(
        "RAVAGER", SparringRace.ZERG, "ROACH",
        tech_prereqs=("ROACHWARREN",), is_morph=True,
        morph_ability="MORPHTORAVAGER_RAVAGER", supply=1, minerals=25, vespene=75,
    ),
    "HYDRALISK": UnitSpec(
        "HYDRALISK", SparringRace.ZERG, "LARVA",
        tech_prereqs=("HYDRALISKDEN",), supply=2, minerals=100, vespene=50,
    ),
    "LURKERMP": UnitSpec(
        "LURKERMP", SparringRace.ZERG, "HYDRALISK",
        tech_prereqs=("LURKERDENMP",), is_morph=True,
        morph_ability="MORPH_LURKER", supply=1, minerals=50, vespene=100,
    ),
    "MUTALISK": UnitSpec(
        "MUTALISK", SparringRace.ZERG, "LARVA",
        tech_prereqs=("SPIRE",), supply=2, minerals=100, vespene=100,
    ),
    "CORRUPTOR": UnitSpec(
        "CORRUPTOR", SparringRace.ZERG, "LARVA",
        tech_prereqs=("SPIRE",), supply=2, minerals=150, vespene=100,
    ),
    "ULTRALISK": UnitSpec(
        "ULTRALISK", SparringRace.ZERG, "LARVA",
        tech_prereqs=("ULTRALISKCAVERN",), supply=6, minerals=275, vespene=200,
    ),
}

STRUCTURES: dict[str, StructureSpec] = {
    # --- Protoss ---
    "NEXUS": StructureSpec("NEXUS", SparringRace.PROTOSS, minerals=400),
    "PYLON": StructureSpec("PYLON", SparringRace.PROTOSS, minerals=100),
    "ASSIMILATOR": StructureSpec("ASSIMILATOR", SparringRace.PROTOSS, minerals=75),
    "GATEWAY": StructureSpec(
        "GATEWAY", SparringRace.PROTOSS, tech_prereqs=("PYLON",), needs_pylon=True, minerals=150,
    ),
    "WARPGATE": StructureSpec(
        "WARPGATE", SparringRace.PROTOSS, tech_prereqs=("PYLON", "CYBERNETICSCORE"),
        is_morph_from="GATEWAY", morph_ability="MORPH_WARPGATE", needs_pylon=True,
    ),
    "FORGE": StructureSpec(
        "FORGE", SparringRace.PROTOSS, tech_prereqs=("PYLON",), needs_pylon=True, minerals=150,
    ),
    "PHOTONCANNON": StructureSpec(
        "PHOTONCANNON", SparringRace.PROTOSS, tech_prereqs=("FORGE",), needs_pylon=True, minerals=150,
    ),
    "CYBERNETICSCORE": StructureSpec(
        "CYBERNETICSCORE", SparringRace.PROTOSS, tech_prereqs=("GATEWAY",), needs_pylon=True, minerals=150,
    ),
    "SHIELDBATTERY": StructureSpec(
        "SHIELDBATTERY", SparringRace.PROTOSS, tech_prereqs=("CYBERNETICSCORE",), needs_pylon=True, minerals=100,
    ),
    "TWILIGHTCOUNCIL": StructureSpec(
        "TWILIGHTCOUNCIL", SparringRace.PROTOSS, tech_prereqs=("CYBERNETICSCORE",),
        needs_pylon=True, minerals=150, vespene=100,
    ),
    "ROBOTICSFACILITY": StructureSpec(
        "ROBOTICSFACILITY", SparringRace.PROTOSS, tech_prereqs=("CYBERNETICSCORE",),
        needs_pylon=True, minerals=150, vespene=100,
    ),
    "STARGATE": StructureSpec(
        "STARGATE", SparringRace.PROTOSS, tech_prereqs=("CYBERNETICSCORE",),
        needs_pylon=True, minerals=150, vespene=150,
    ),
    "TEMPLARARCHIVE": StructureSpec(
        "TEMPLARARCHIVE", SparringRace.PROTOSS, tech_prereqs=("TWILIGHTCOUNCIL",),
        needs_pylon=True, minerals=150, vespene=200,
    ),
    "DARKSHRINE": StructureSpec(
        "DARKSHRINE", SparringRace.PROTOSS, tech_prereqs=("TWILIGHTCOUNCIL",),
        needs_pylon=True, minerals=150, vespene=150,
    ),
    "ROBOTICSBAY": StructureSpec(
        "ROBOTICSBAY", SparringRace.PROTOSS, tech_prereqs=("ROBOTICSFACILITY",),
        needs_pylon=True, minerals=150, vespene=150,
    ),
    "FLEETBEACON": StructureSpec(
        "FLEETBEACON", SparringRace.PROTOSS, tech_prereqs=("STARGATE",),
        needs_pylon=True, minerals=300, vespene=200,
    ),
    # --- Terran ---
    "COMMANDCENTER": StructureSpec("COMMANDCENTER", SparringRace.TERRAN, minerals=400),
    "ORBITALCOMMAND": StructureSpec(
        "ORBITALCOMMAND", SparringRace.TERRAN, tech_prereqs=("BARRACKS",),
        is_morph_from="COMMANDCENTER", morph_ability="UPGRADETOORBITAL_ORBITALCOMMAND", minerals=150,
    ),
    "PLANETARYFORTRESS": StructureSpec(
        "PLANETARYFORTRESS", SparringRace.TERRAN, tech_prereqs=("ENGINEERINGBAY",),
        is_morph_from="COMMANDCENTER", morph_ability="UPGRADETOPLANETARYFORTRESS_PLANETARYFORTRESS",
        minerals=150, vespene=150,
    ),
    "SUPPLYDEPOT": StructureSpec("SUPPLYDEPOT", SparringRace.TERRAN, minerals=100),
    "SUPPLYDEPOTLOWERED": StructureSpec(
        "SUPPLYDEPOTLOWERED", SparringRace.TERRAN, is_morph_from="SUPPLYDEPOT",
        morph_ability="MORPH_SUPPLYDEPOT_LOWER",
    ),
    "REFINERY": StructureSpec("REFINERY", SparringRace.TERRAN, minerals=75),
    "BARRACKS": StructureSpec(
        "BARRACKS", SparringRace.TERRAN, tech_prereqs=("SUPPLYDEPOT",), minerals=150,
    ),
    "BARRACKSTECHLAB": StructureSpec(
        "BARRACKSTECHLAB", SparringRace.TERRAN, tech_prereqs=("BARRACKS",),
        is_addon=True, minerals=50, vespene=25,
    ),
    "BARRACKSREACTOR": StructureSpec(
        "BARRACKSREACTOR", SparringRace.TERRAN, tech_prereqs=("BARRACKS",),
        is_addon=True, minerals=50, vespene=50,
    ),
    "BUNKER": StructureSpec(
        "BUNKER", SparringRace.TERRAN, tech_prereqs=("BARRACKS",), minerals=100,
    ),
    "ENGINEERINGBAY": StructureSpec("ENGINEERINGBAY", SparringRace.TERRAN, minerals=125),
    "MISSILETURRET": StructureSpec(
        "MISSILETURRET", SparringRace.TERRAN, tech_prereqs=("ENGINEERINGBAY",), minerals=100,
    ),
    "FACTORY": StructureSpec(
        "FACTORY", SparringRace.TERRAN, tech_prereqs=("BARRACKS",), minerals=150, vespene=100,
    ),
    "FACTORYTECHLAB": StructureSpec(
        "FACTORYTECHLAB", SparringRace.TERRAN, tech_prereqs=("FACTORY",),
        is_addon=True, minerals=50, vespene=25,
    ),
    "FACTORYREACTOR": StructureSpec(
        "FACTORYREACTOR", SparringRace.TERRAN, tech_prereqs=("FACTORY",),
        is_addon=True, minerals=50, vespene=50,
    ),
    "GHOSTACADEMY": StructureSpec(
        "GHOSTACADEMY", SparringRace.TERRAN, tech_prereqs=("BARRACKS",), minerals=150, vespene=50,
    ),
    "ARMORY": StructureSpec(
        "ARMORY", SparringRace.TERRAN, tech_prereqs=("FACTORY",), minerals=150, vespene=100,
    ),
    "STARPORT": StructureSpec(
        "STARPORT", SparringRace.TERRAN, tech_prereqs=("FACTORY",), minerals=150, vespene=100,
    ),
    "STARPORTTECHLAB": StructureSpec(
        "STARPORTTECHLAB", SparringRace.TERRAN, tech_prereqs=("STARPORT",),
        is_addon=True, minerals=50, vespene=25,
    ),
    "STARPORTREACTOR": StructureSpec(
        "STARPORTREACTOR", SparringRace.TERRAN, tech_prereqs=("STARPORT",),
        is_addon=True, minerals=50, vespene=50,
    ),
    "FUSIONCORE": StructureSpec(
        "FUSIONCORE", SparringRace.TERRAN, tech_prereqs=("STARPORT",), minerals=150, vespene=150,
    ),
    # --- Zerg ---
    "HATCHERY": StructureSpec("HATCHERY", SparringRace.ZERG, minerals=300),
    "LAIR": StructureSpec(
        "LAIR", SparringRace.ZERG, tech_prereqs=("SPAWNINGPOOL",),
        is_morph_from="HATCHERY", minerals=150, vespene=100,
    ),
    "HIVE": StructureSpec(
        "HIVE", SparringRace.ZERG, tech_prereqs=("LAIR", "INFESTATIONPIT"),
        is_morph_from="LAIR", minerals=200, vespene=150,
    ),
    "EXTRACTOR": StructureSpec("EXTRACTOR", SparringRace.ZERG, minerals=25),
    "SPAWNINGPOOL": StructureSpec(
        "SPAWNINGPOOL", SparringRace.ZERG, needs_creep=True, minerals=200,
    ),
    "SPINECRAWLER": StructureSpec(
        "SPINECRAWLER", SparringRace.ZERG, tech_prereqs=("SPAWNINGPOOL",), needs_creep=True, minerals=100,
    ),
    "SPORECRAWLER": StructureSpec(
        "SPORECRAWLER", SparringRace.ZERG, tech_prereqs=("SPAWNINGPOOL",), needs_creep=True, minerals=75,
    ),
    "EVOLUTIONCHAMBER": StructureSpec(
        "EVOLUTIONCHAMBER", SparringRace.ZERG, needs_creep=True, minerals=75,
    ),
    "ROACHWARREN": StructureSpec(
        "ROACHWARREN", SparringRace.ZERG, tech_prereqs=("SPAWNINGPOOL",), needs_creep=True, minerals=150,
    ),
    "BANELINGNEST": StructureSpec(
        "BANELINGNEST", SparringRace.ZERG, tech_prereqs=("SPAWNINGPOOL",),
        needs_creep=True, minerals=100, vespene=50,
    ),
    "HYDRALISKDEN": StructureSpec(
        "HYDRALISKDEN", SparringRace.ZERG, tech_prereqs=("LAIR",),
        needs_creep=True, minerals=100, vespene=100,
    ),
    "LURKERDENMP": StructureSpec(
        "LURKERDENMP", SparringRace.ZERG, tech_prereqs=("HYDRALISKDEN",),
        needs_creep=True, minerals=100, vespene=150,
    ),
    "INFESTATIONPIT": StructureSpec(
        "INFESTATIONPIT", SparringRace.ZERG, tech_prereqs=("LAIR",),
        needs_creep=True, minerals=100, vespene=100,
    ),
    "SPIRE": StructureSpec(
        "SPIRE", SparringRace.ZERG, tech_prereqs=("LAIR",),
        needs_creep=True, minerals=200, vespene=200,
    ),
    "GREATERSPIRE": StructureSpec(
        "GREATERSPIRE", SparringRace.ZERG, tech_prereqs=("HIVE", "SPIRE"),
        is_morph_from="SPIRE", needs_creep=True, minerals=100, vespene=150,
    ),
    "ULTRALISKCAVERN": StructureSpec(
        "ULTRALISKCAVERN", SparringRace.ZERG, tech_prereqs=("HIVE",),
        needs_creep=True, minerals=150, vespene=200,
    ),
}

UPGRADES: dict[str, UpgradeSpec] = {
    # --- Protoss ---
    "WARPGATERESEARCH": UpgradeSpec(
        "WARPGATERESEARCH", SparringRace.PROTOSS, "CYBERNETICSCORE", minerals=50, vespene=50, research_time_s=100.0,
    ),
    "BLINKTECH": UpgradeSpec(
        "BLINKTECH", SparringRace.PROTOSS, "TWILIGHTCOUNCIL", minerals=150, vespene=150, research_time_s=121.0,
    ),
    "CHARGE": UpgradeSpec(
        "CHARGE", SparringRace.PROTOSS, "TWILIGHTCOUNCIL", minerals=100, vespene=100, research_time_s=100.0,
    ),
    "EXTENDEDTHERMALLANCE": UpgradeSpec(
        "EXTENDEDTHERMALLANCE", SparringRace.PROTOSS, "ROBOTICSBAY", minerals=150, vespene=150, research_time_s=100.0,
    ),
    "PSISTORMTECH": UpgradeSpec(
        "PSISTORMTECH", SparringRace.PROTOSS, "TEMPLARARCHIVE", minerals=200, vespene=200, research_time_s=79.0,
    ),
    "PROTOSSGROUNDWEAPONSLEVEL1": UpgradeSpec(
        "PROTOSSGROUNDWEAPONSLEVEL1", SparringRace.PROTOSS, "FORGE", minerals=100, vespene=100,
    ),
    "PROTOSSGROUNDWEAPONSLEVEL2": UpgradeSpec(
        "PROTOSSGROUNDWEAPONSLEVEL2", SparringRace.PROTOSS, "FORGE",
        tech_prereqs=("TWILIGHTCOUNCIL",), minerals=150, vespene=150,
    ),
    "PROTOSSGROUNDWEAPONSLEVEL3": UpgradeSpec(
        "PROTOSSGROUNDWEAPONSLEVEL3", SparringRace.PROTOSS, "FORGE",
        tech_prereqs=("TWILIGHTCOUNCIL",), minerals=200, vespene=200,
    ),
    "PROTOSSGROUNDARMORSLEVEL1": UpgradeSpec(
        "PROTOSSGROUNDARMORSLEVEL1", SparringRace.PROTOSS, "FORGE", minerals=100, vespene=100,
    ),
    "PROTOSSGROUNDARMORSLEVEL2": UpgradeSpec(
        "PROTOSSGROUNDARMORSLEVEL2", SparringRace.PROTOSS, "FORGE",
        tech_prereqs=("TWILIGHTCOUNCIL",), minerals=150, vespene=150,
    ),
    "PROTOSSGROUNDARMORSLEVEL3": UpgradeSpec(
        "PROTOSSGROUNDARMORSLEVEL3", SparringRace.PROTOSS, "FORGE",
        tech_prereqs=("TWILIGHTCOUNCIL",), minerals=200, vespene=200,
    ),
    "PROTOSSSHIELDSLEVEL1": UpgradeSpec(
        "PROTOSSSHIELDSLEVEL1", SparringRace.PROTOSS, "FORGE", minerals=150, vespene=150,
    ),
    "PROTOSSSHIELDSLEVEL2": UpgradeSpec(
        "PROTOSSSHIELDSLEVEL2", SparringRace.PROTOSS, "FORGE",
        tech_prereqs=("TWILIGHTCOUNCIL",), minerals=225, vespene=225,
    ),
    "PROTOSSSHIELDSLEVEL3": UpgradeSpec(
        "PROTOSSSHIELDSLEVEL3", SparringRace.PROTOSS, "FORGE",
        tech_prereqs=("TWILIGHTCOUNCIL",), minerals=300, vespene=300,
    ),
    "PROTOSSAIRWEAPONSLEVEL1": UpgradeSpec(
        "PROTOSSAIRWEAPONSLEVEL1", SparringRace.PROTOSS, "CYBERNETICSCORE", minerals=100, vespene=100,
    ),
    "PROTOSSAIRWEAPONSLEVEL2": UpgradeSpec(
        "PROTOSSAIRWEAPONSLEVEL2", SparringRace.PROTOSS, "CYBERNETICSCORE",
        tech_prereqs=("FLEETBEACON",), minerals=175, vespene=175,
    ),
    "PROTOSSAIRWEAPONSLEVEL3": UpgradeSpec(
        "PROTOSSAIRWEAPONSLEVEL3", SparringRace.PROTOSS, "CYBERNETICSCORE",
        tech_prereqs=("FLEETBEACON",), minerals=250, vespene=250,
    ),
    # --- Terran ---
    "STIMPACK": UpgradeSpec(
        "STIMPACK", SparringRace.TERRAN, "BARRACKSTECHLAB", minerals=100, vespene=100, research_time_s=100.0,
    ),
    "SHIELDWALL": UpgradeSpec(
        "SHIELDWALL", SparringRace.TERRAN, "BARRACKSTECHLAB", minerals=100, vespene=100, research_time_s=79.0,
    ),
    "PUNISHERGRENADES": UpgradeSpec(
        "PUNISHERGRENADES", SparringRace.TERRAN, "BARRACKSTECHLAB", minerals=50, vespene=50, research_time_s=43.0,
    ),
    "BANSHEECLOAK": UpgradeSpec(
        "BANSHEECLOAK", SparringRace.TERRAN, "STARPORTTECHLAB", minerals=100, vespene=100, research_time_s=79.0,
    ),
    "TERRANINFANTRYWEAPONSLEVEL1": UpgradeSpec(
        "TERRANINFANTRYWEAPONSLEVEL1", SparringRace.TERRAN, "ENGINEERINGBAY", minerals=100, vespene=100,
    ),
    "TERRANINFANTRYWEAPONSLEVEL2": UpgradeSpec(
        "TERRANINFANTRYWEAPONSLEVEL2", SparringRace.TERRAN, "ENGINEERINGBAY",
        tech_prereqs=("ARMORY",), minerals=175, vespene=175,
    ),
    "TERRANINFANTRYWEAPONSLEVEL3": UpgradeSpec(
        "TERRANINFANTRYWEAPONSLEVEL3", SparringRace.TERRAN, "ENGINEERINGBAY",
        tech_prereqs=("ARMORY",), minerals=250, vespene=250,
    ),
    "TERRANINFANTRYARMORSLEVEL1": UpgradeSpec(
        "TERRANINFANTRYARMORSLEVEL1", SparringRace.TERRAN, "ENGINEERINGBAY", minerals=100, vespene=100,
    ),
    "TERRANINFANTRYARMORSLEVEL2": UpgradeSpec(
        "TERRANINFANTRYARMORSLEVEL2", SparringRace.TERRAN, "ENGINEERINGBAY",
        tech_prereqs=("ARMORY",), minerals=175, vespene=175,
    ),
    "TERRANINFANTRYARMORSLEVEL3": UpgradeSpec(
        "TERRANINFANTRYARMORSLEVEL3", SparringRace.TERRAN, "ENGINEERINGBAY",
        tech_prereqs=("ARMORY",), minerals=250, vespene=250,
    ),
    "TERRANVEHICLEWEAPONSLEVEL1": UpgradeSpec(
        "TERRANVEHICLEWEAPONSLEVEL1", SparringRace.TERRAN, "ARMORY", minerals=100, vespene=100,
    ),
    "TERRANVEHICLEWEAPONSLEVEL2": UpgradeSpec(
        "TERRANVEHICLEWEAPONSLEVEL2", SparringRace.TERRAN, "ARMORY", minerals=175, vespene=175,
    ),
    "TERRANVEHICLEWEAPONSLEVEL3": UpgradeSpec(
        "TERRANVEHICLEWEAPONSLEVEL3", SparringRace.TERRAN, "ARMORY", minerals=250, vespene=250,
    ),
    "TERRANVEHICLEANDSHIPARMORSLEVEL1": UpgradeSpec(
        "TERRANVEHICLEANDSHIPARMORSLEVEL1", SparringRace.TERRAN, "ARMORY", minerals=100, vespene=100,
    ),
    "TERRANVEHICLEANDSHIPARMORSLEVEL2": UpgradeSpec(
        "TERRANVEHICLEANDSHIPARMORSLEVEL2", SparringRace.TERRAN, "ARMORY", minerals=175, vespene=175,
    ),
    "TERRANVEHICLEANDSHIPARMORSLEVEL3": UpgradeSpec(
        "TERRANVEHICLEANDSHIPARMORSLEVEL3", SparringRace.TERRAN, "ARMORY", minerals=250, vespene=250,
    ),
    # --- Zerg ---
    "ZERGLINGMOVEMENTSPEED": UpgradeSpec(
        "ZERGLINGMOVEMENTSPEED", SparringRace.ZERG, "SPAWNINGPOOL", minerals=100, vespene=100, research_time_s=79.0,
    ),
    "GLIALRECONSTITUTION": UpgradeSpec(
        "GLIALRECONSTITUTION", SparringRace.ZERG, "ROACHWARREN",
        tech_prereqs=("LAIR",), minerals=100, vespene=100, research_time_s=79.0,
    ),
    "CENTRIFICALHOOKS": UpgradeSpec(
        "CENTRIFICALHOOKS", SparringRace.ZERG, "BANELINGNEST",
        tech_prereqs=("LAIR",), minerals=150, vespene=150, research_time_s=79.0,
    ),
    "EVOLVEGROOVEDSPINES": UpgradeSpec(
        "EVOLVEGROOVEDSPINES", SparringRace.ZERG, "HYDRALISKDEN",
        tech_prereqs=("LAIR",), minerals=100, vespene=100, research_time_s=71.0,
    ),
    "EVOLVEMUSCULARAUGMENTS": UpgradeSpec(
        "EVOLVEMUSCULARAUGMENTS", SparringRace.ZERG, "HYDRALISKDEN",
        tech_prereqs=("LAIR",), minerals=100, vespene=100, research_time_s=71.0,
    ),
    "ZERGMELEEWEAPONSLEVEL1": UpgradeSpec(
        "ZERGMELEEWEAPONSLEVEL1", SparringRace.ZERG, "EVOLUTIONCHAMBER", minerals=100, vespene=100,
    ),
    "ZERGMELEEWEAPONSLEVEL2": UpgradeSpec(
        "ZERGMELEEWEAPONSLEVEL2", SparringRace.ZERG, "EVOLUTIONCHAMBER",
        tech_prereqs=("LAIR",), minerals=150, vespene=150,
    ),
    "ZERGMELEEWEAPONSLEVEL3": UpgradeSpec(
        "ZERGMELEEWEAPONSLEVEL3", SparringRace.ZERG, "EVOLUTIONCHAMBER",
        tech_prereqs=("HIVE",), minerals=200, vespene=200,
    ),
    "ZERGMISSILEWEAPONSLEVEL1": UpgradeSpec(
        "ZERGMISSILEWEAPONSLEVEL1", SparringRace.ZERG, "EVOLUTIONCHAMBER", minerals=100, vespene=100,
    ),
    "ZERGMISSILEWEAPONSLEVEL2": UpgradeSpec(
        "ZERGMISSILEWEAPONSLEVEL2", SparringRace.ZERG, "EVOLUTIONCHAMBER",
        tech_prereqs=("LAIR",), minerals=150, vespene=150,
    ),
    "ZERGMISSILEWEAPONSLEVEL3": UpgradeSpec(
        "ZERGMISSILEWEAPONSLEVEL3", SparringRace.ZERG, "EVOLUTIONCHAMBER",
        tech_prereqs=("HIVE",), minerals=200, vespene=200,
    ),
    "ZERGGROUNDARMORSLEVEL1": UpgradeSpec(
        "ZERGGROUNDARMORSLEVEL1", SparringRace.ZERG, "EVOLUTIONCHAMBER", minerals=150, vespene=150,
    ),
    "ZERGGROUNDARMORSLEVEL2": UpgradeSpec(
        "ZERGGROUNDARMORSLEVEL2", SparringRace.ZERG, "EVOLUTIONCHAMBER",
        tech_prereqs=("LAIR",), minerals=225, vespene=225,
    ),
    "ZERGGROUNDARMORSLEVEL3": UpgradeSpec(
        "ZERGGROUNDARMORSLEVEL3", SparringRace.ZERG, "EVOLUTIONCHAMBER",
        tech_prereqs=("HIVE",), minerals=300, vespene=300,
    ),
    "ZERGFLYERWEAPONSLEVEL1": UpgradeSpec(
        "ZERGFLYERWEAPONSLEVEL1", SparringRace.ZERG, "SPIRE", minerals=100, vespene=100,
    ),
    "ZERGFLYERWEAPONSLEVEL2": UpgradeSpec(
        "ZERGFLYERWEAPONSLEVEL2", SparringRace.ZERG, "SPIRE",
        tech_prereqs=("LAIR",), minerals=175, vespene=175,
    ),
    "ZERGFLYERWEAPONSLEVEL3": UpgradeSpec(
        "ZERGFLYERWEAPONSLEVEL3", SparringRace.ZERG, "SPIRE",
        tech_prereqs=("HIVE",), minerals=250, vespene=250,
    ),
}


def _squash(name: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", name.upper())


_UNIT_ALIASES: dict[str, str] = {
    "TANK": "SIEGETANK",
    "SIEGETANKSIEGED": "SIEGETANK",
    "LIB": "LIBERATOR",
    "LIBERATORAG": "LIBERATOR",
    "LING": "ZERGLING",
    "BANE": "BANELING",
    "HYDRA": "HYDRALISK",
    "LURKER": "LURKERMP",
    "MUTA": "MUTALISK",
    "VIKING": "VIKINGFIGHTER",
    "HELLBAT": "HELLIONTANK",
    "HT": "HIGHTEMPLAR",
    "DT": "DARKTEMPLAR",
    "VOID": "VOIDRAY",
    "OBS": "OBSERVER",
    "BC": "BATTLECRUISER",
    "MINE": "WIDOWMINE",
}

_STRUCTURE_ALIASES: dict[str, str] = {
    "RAX": "BARRACKS",
    "FAC": "FACTORY",
    "PORT": "STARPORT",
    "CC": "COMMANDCENTER",
    "OC": "ORBITALCOMMAND",
    "PF": "PLANETARYFORTRESS",
    "DEPOT": "SUPPLYDEPOT",
    "SUPPLYDEPOTLOWERED": "SUPPLYDEPOT",
    "EBAY": "ENGINEERINGBAY",
    "POOL": "SPAWNINGPOOL",
    "HATCH": "HATCHERY",
    "WARREN": "ROACHWARREN",
    "BANENEST": "BANELINGNEST",
    "HYDRADEN": "HYDRALISKDEN",
    "LURKERDEN": "LURKERDENMP",
    "EVO": "EVOLUTIONCHAMBER",
    "CYBERCORE": "CYBERNETICSCORE",
    "CORE": "CYBERNETICSCORE",
    "GATE": "GATEWAY",
    "ROBO": "ROBOTICSFACILITY",
    "ROBOBAY": "ROBOTICSBAY",
    "TWILIGHT": "TWILIGHTCOUNCIL",
    "TEMPLAR": "TEMPLARARCHIVE",
    "CANNON": "PHOTONCANNON",
    "BATTERY": "SHIELDBATTERY",
    "SPINE": "SPINECRAWLER",
    "SPORE": "SPORECRAWLER",
}

_UPGRADE_ALIASES: dict[str, str] = {
    "LINGSPEED": "ZERGLINGMOVEMENTSPEED",
    "ROACHSPEED": "GLIALRECONSTITUTION",
    "BANESPEED": "CENTRIFICALHOOKS",
    "CENTRIFUGALHOOKS": "CENTRIFICALHOOKS",
    "HYDRARANGE": "EVOLVEGROOVEDSPINES",
    "HYDRASPEED": "EVOLVEMUSCULARAUGMENTS",
    "STIM": "STIMPACK",
    "COMBATSHIELD": "SHIELDWALL",
    "COMBATSHIELDS": "SHIELDWALL",
    "CONCUSSIVESHELLS": "PUNISHERGRENADES",
    "CLOAK": "BANSHEECLOAK",
    "BLINK": "BLINKTECH",
    "WARPGATE": "WARPGATERESEARCH",
    "STORM": "PSISTORMTECH",
    "RANGE": "EXTENDEDTHERMALLANCE",
    "THERMALLANCE": "EXTENDEDTHERMALLANCE",
}


def normalize_unit_name(name: str) -> str:
    """Normalize a unit identifier or common alias to canonical ``UnitTypeId`` name."""
    key = _squash(name)
    if key in UNITS:
        return key
    if key in _UNIT_ALIASES:
        return _UNIT_ALIASES[key]
    return key


def normalize_structure_name(name: str) -> str:
    """Normalize a structure identifier or common alias to canonical ``UnitTypeId`` name."""
    key = _squash(name)
    if key in STRUCTURES:
        return key
    if key in _STRUCTURE_ALIASES:
        return _STRUCTURE_ALIASES[key]
    return key


def normalize_upgrade_name(name: str) -> str:
    """Normalize an upgrade identifier or common alias to canonical ``UpgradeId`` name."""
    key = _squash(name)
    if key in UPGRADES:
        return key
    if key in _UPGRADE_ALIASES:
        return _UPGRADE_ALIASES[key]
    return key


def equivalent_structure_names(name: str) -> tuple[str, ...]:
    """Return canonical equivalent structure names (e.g. Gateway/WarpGate)."""
    canon = normalize_structure_name(name)
    return EQUIVALENT_STRUCTURES.get(canon, (canon,))


def equivalent_unit_names(name: str) -> tuple[str, ...]:
    """Return canonical equivalent unit names (e.g. SiegeTank/SiegeTankSieged)."""
    canon = normalize_unit_name(name)
    return EQUIVALENT_UNITS.get(canon, (canon,))


__all__ = [
    "ADDON_FOR_STRUCTURE",
    "EQUIVALENT_STRUCTURES",
    "EQUIVALENT_UNITS",
    "RACE_DEFAULTS",
    "RaceDefaults",
    "STRUCTURES",
    "StructureSpec",
    "UNITS",
    "UPGRADES",
    "UnitSpec",
    "UpgradeSpec",
    "equivalent_structure_names",
    "equivalent_unit_names",
    "normalize_structure_name",
    "normalize_unit_name",
    "normalize_upgrade_name",
]
