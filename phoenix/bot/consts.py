"""Shared compositions, unit-type sets, and timing/supply constants for PhoenixBot."""

from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.ids.upgrade_id import UpgradeId

ARMY_COMP: dict[UnitID, dict] = {
    UnitID.STALKER: {"proportion": 1.0, "priority": 0},
}

LATE_COMP: dict[UnitID, dict] = {
    UnitID.IMMORTAL: {"proportion": 0.3, "priority": 0},
    UnitID.COLOSSUS: {"proportion": 0.2, "priority": 1},
    UnitID.STALKER: {"proportion": 0.5, "priority": 2},
}

IMMORTAL_COMP: dict[UnitID, dict] = {
    UnitID.STALKER: {"proportion": 0.65, "priority": 0},
    UnitID.IMMORTAL: {"proportion": 0.35, "priority": 1},
}

COLOSSUS_COMP: dict[UnitID, dict] = {
    UnitID.STALKER: {"proportion": 0.75, "priority": 0},
    UnitID.COLOSSUS: {"proportion": 0.25, "priority": 1},
}

MIXED_ROBO_COMP: dict[UnitID, dict] = {
    UnitID.STALKER: {"proportion": 0.55, "priority": 0},
    UnitID.IMMORTAL: {"proportion": 0.25, "priority": 1},
    UnitID.COLOSSUS: {"proportion": 0.20, "priority": 2},
}

CHARGELOT_IMMORTAL_COMP: dict[UnitID, dict] = {
    UnitID.STALKER: {"proportion": 0.45, "priority": 0},
    UnitID.ZEALOT: {"proportion": 0.25, "priority": 1},
    UnitID.IMMORTAL: {"proportion": 0.30, "priority": 2},
}

CHARGELOT_COLOSSUS_COMP: dict[UnitID, dict] = {
    UnitID.STALKER: {"proportion": 0.50, "priority": 0},
    UnitID.ZEALOT: {"proportion": 0.25, "priority": 1},
    UnitID.COLOSSUS: {"proportion": 0.25, "priority": 2},
}

CHARGELOT_MIXED_COMP: dict[UnitID, dict] = {
    UnitID.STALKER: {"proportion": 0.35, "priority": 0},
    UnitID.ZEALOT: {"proportion": 0.25, "priority": 1},
    UnitID.IMMORTAL: {"proportion": 0.20, "priority": 2},
    UnitID.COLOSSUS: {"proportion": 0.20, "priority": 3},
}

CHARGELOT_LATE_COMP: dict[UnitID, dict] = {
    UnitID.IMMORTAL: {"proportion": 0.25, "priority": 0},
    UnitID.COLOSSUS: {"proportion": 0.20, "priority": 1},
    UnitID.STALKER: {"proportion": 0.35, "priority": 2},
    UnitID.ZEALOT: {"proportion": 0.20, "priority": 3},
}

CHARGELOT_GROUND_IMMORTAL_COMP: dict[UnitID, dict] = {
    UnitID.ZEALOT: {"proportion": 0.45, "priority": 0},
    UnitID.IMMORTAL: {"proportion": 0.35, "priority": 1},
    UnitID.STALKER: {"proportion": 0.20, "priority": 2},
}

CHARGELOT_GROUND_COLOSSUS_COMP: dict[UnitID, dict] = {
    UnitID.ZEALOT: {"proportion": 0.45, "priority": 0},
    UnitID.COLOSSUS: {"proportion": 0.25, "priority": 1},
    UnitID.STALKER: {"proportion": 0.30, "priority": 2},
}

CHARGELOT_GROUND_MIXED_COMP: dict[UnitID, dict] = {
    UnitID.ZEALOT: {"proportion": 0.40, "priority": 0},
    UnitID.IMMORTAL: {"proportion": 0.22, "priority": 1},
    UnitID.COLOSSUS: {"proportion": 0.18, "priority": 2},
    UnitID.STALKER: {"proportion": 0.20, "priority": 3},
}

CAPITAL_AIR_COMP: dict[UnitID, dict] = {
    UnitID.STALKER: {"proportion": 0.55, "priority": 0},
    UnitID.VOIDRAY: {"proportion": 0.45, "priority": 1},
}

CHARGELOT_CAPITAL_AIR_COMP: dict[UnitID, dict] = {
    UnitID.STALKER: {"proportion": 0.35, "priority": 0},
    UnitID.VOIDRAY: {"proportion": 0.35, "priority": 1},
    UnitID.ZEALOT: {"proportion": 0.30, "priority": 2},
}

CHARGELOT_AA_COMP: dict[UnitID, dict] = {
    UnitID.STALKER: {"proportion": 0.75, "priority": 0},
    UnitID.ZEALOT: {"proportion": 0.25, "priority": 1},
}

EMERGENCY_COMP: dict[UnitID, dict] = {
    UnitID.STALKER: {"proportion": 0.5, "priority": 0},
    UnitID.ZEALOT: {"proportion": 0.5, "priority": 1},
}

ARMORED_TRIGGER: float = 8.0
LIGHT_TRIGGER: float = 10.0
AIR_TRIGGER: float = 8.0

SUPPORT_AIR_TYPES: set[UnitID] = {
    UnitID.MEDIVAC,
    UnitID.RAVEN,
    UnitID.WARPPRISM,
    UnitID.WARPPRISMPHASING,
    UnitID.OBSERVER,
    UnitID.OBSERVERSIEGEMODE,
    UnitID.OVERSEER,
    UnitID.OVERSEERSIEGEMODE,
    UnitID.OVERLORDTRANSPORT,
}

CAPITAL_AIR_TYPES: set[UnitID] = {
    UnitID.BATTLECRUISER,
    UnitID.CARRIER,
    UnitID.TEMPEST,
    UnitID.BROODLORD,
    UnitID.MOTHERSHIP,
}

CLOAK_BURROW_UNITS: set[UnitID] = {
    UnitID.BANSHEE,
    UnitID.DARKTEMPLAR,
    UnitID.LURKERMP,
    UnitID.LURKERMPBURROWED,
    UnitID.WIDOWMINE,
    UnitID.WIDOWMINEBURROWED,
    UnitID.GHOST,
    UnitID.ROACHBURROWED,
    UnitID.INFESTOR,
    UnitID.INFESTORBURROWED,
    UnitID.SWARMHOSTMP,
    UnitID.SWARMHOSTBURROWEDMP,
}

CLOAK_BURROW_STRUCTURES: set[UnitID] = {
    UnitID.DARKSHRINE,
    UnitID.LURKERDENMP,
    UnitID.GHOSTACADEMY,
    UnitID.STARPORTTECHLAB,
}

TOWNHALL_TYPES: set[UnitID] = {
    UnitID.COMMANDCENTER,
    UnitID.ORBITALCOMMAND,
    UnitID.PLANETARYFORTRESS,
    UnitID.NEXUS,
    UnitID.HATCHERY,
    UnitID.LAIR,
    UnitID.HIVE,
}

BUILD_ORDER_DEADLINE: float = 200.0
BUILD_ORDER_SUPPLY_CAP: float = 36.0
EARLY_THREAT_UNTIL: float = 300.0
DEFENSE_SWITCH_UNTIL: float = 210.0
ONE_BASE_MIN_GATES: int = 2
ONE_BASE_MIN_GAS: int = 2
UPGRADES_AFTER: float = 275.0

DESIRED_UPGRADES: list[UpgradeId] = [
    UpgradeId.WARPGATERESEARCH,
    UpgradeId.BLINKTECH,
    UpgradeId.PROTOSSGROUNDWEAPONSLEVEL1,
    UpgradeId.PROTOSSGROUNDARMORSLEVEL1,
    UpgradeId.PROTOSSGROUNDWEAPONSLEVEL2,
    UpgradeId.PROTOSSGROUNDARMORSLEVEL2,
    UpgradeId.PROTOSSGROUNDWEAPONSLEVEL3,
    UpgradeId.PROTOSSGROUNDARMORSLEVEL3,
]

COMMON_UNIT_IGNORE_TYPES: set[UnitID] = {
    UnitID.EGG,
    UnitID.LARVA,
    UnitID.CREEPTUMORBURROWED,
    UnitID.CREEPTUMORQUEEN,
    UnitID.CREEPTUMOR,
    UnitID.MULE,
}

SIEGE_BLINK_TARGETS: set[UnitID] = {
    UnitID.TEMPEST,
    UnitID.SIEGETANKSIEGED,
    UnitID.LIBERATORAG,
    UnitID.BROODLORD,
    UnitID.WARPPRISM,
}

ATTACK_AT_SUPPLY: float = 26.0
REGROUP_BELOW_SUPPLY: float = 10.0
DEFEND_RADIUS: float = 30.0
