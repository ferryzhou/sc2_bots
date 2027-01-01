"""Typed enums for the config-driven multi-race SC2 sparring bot engine."""

from __future__ import annotations

from enum import Enum
from typing import Any


class SparringRace(str, Enum):
    """Supported StarCraft II races for config-driven sparring bots."""

    PROTOSS = "protoss"
    TERRAN = "terran"
    ZERG = "zerg"

    def to_sc2_race(self) -> Any:
        """Return the corresponding ``sc2.data.Race`` enum value (lazy import)."""
        from sc2.data import Race

        mapping = {
            SparringRace.PROTOSS: Race.Protoss,
            SparringRace.TERRAN: Race.Terran,
            SparringRace.ZERG: Race.Zerg,
        }
        return mapping[self]

    @property
    def display_name(self) -> str:
        return self.value.capitalize()

    @classmethod
    def parse_race(cls, value: Any) -> "SparringRace":
        if isinstance(value, cls):
            return value
        if not isinstance(value, str):
            raise ValueError(f"Expected race string, got {type(value).__name__}: {value!r}")
        token = value.strip().lower()
        aliases = {
            "p": cls.PROTOSS,
            "protoss": cls.PROTOSS,
            "t": cls.TERRAN,
            "terran": cls.TERRAN,
            "z": cls.ZERG,
            "zerg": cls.ZERG,
        }
        if token not in aliases:
            raise ValueError(
                f"Unsupported race {value!r}. Expected one of: protoss, terran, zerg (or p/t/z)."
            )
        return aliases[token]


class StrategyArchetype(str, Enum):
    """High-level strategic style metadata for categorizing sparring presets."""

    RUSH = "rush"
    ALL_IN = "all_in"
    TIMING_PUSH = "timing_push"
    HARASS = "harass"
    TECH_RUSH = "tech_rush"
    SIEGE_CONTAIN = "siege_contain"
    MACRO = "macro"
    GREEDY = "greedy"


class PlacementMode(str, Enum):
    """Where a structure should be placed relative to base / map landmarks."""

    MAIN = "main"
    RAMP = "ramp"
    NATURAL = "natural"
    PROXY = "proxy"
    FORWARD = "forward"
    MINERAL_LINE = "mineral_line"


class AddonType(str, Enum):
    """Terran production building add-on choice."""

    NONE = "none"
    TECHLAB = "techlab"
    REACTOR = "reactor"


class BuildStepAction(str, Enum):
    """Action performed by an opening build-order step."""

    BUILD = "build"
    TRAIN = "train"
    EXPAND = "expand"
    GAS = "gas"
    UPGRADE = "upgrade"
    MORPH = "morph"
    WAIT = "wait"


class BuildOrderMode(str, Enum):
    """Execution semantics for the opening build-order list."""

    STRICT_SEQUENTIAL = "strict_sequential"
    PRIORITY_CHECKLIST = "priority_checklist"


class AttackPolicy(str, Enum):
    """Macro attack commitment and wave-management policy."""

    NEVER = "never"
    CONTINUOUS_FLOOD = "continuous_flood"
    WAVE_RETREAT = "wave_retreat"
    SINGLE_TIMING = "single_timing"
    POKE_THEN_PUSH = "poke_then_push"
    HARASS_ONLY = "harass_only"


class MicroStyle(str, Enum):
    """Unit-level combat micro style."""

    A_MOVE = "a_move"
    FOCUS_FIRE = "focus_fire"
    KITE = "kite"
    HARASS_WORKERS = "harass_workers"
    SIEGE_LEAPFROG = "siege_leapfrog"
    SMART_ABILITIES = "smart_abilities"


class TargetPriority(str, Enum):
    """Strategic destination priority when attacking or harassing."""

    CLOSEST_STRUCTURE = "closest_structure"
    RANDOM_STRUCTURE = "random_structure"
    ENEMY_MAIN = "enemy_main"
    ENEMY_NATURAL = "enemy_natural"
    WORKERS_FIRST = "workers_first"
    ARMY_FIRST = "army_first"


class RallyLocation(str, Enum):
    """Staging point for army units when not actively attacking."""

    MAIN_RAMP = "main_ramp"
    MAIN = "main"
    NATURAL = "natural"
    PROXY = "proxy"
    FORWARD = "forward"


class ChronoTarget(str, Enum):
    """Protoss Nexus Chrono Boost prioritization mode."""

    PRODUCTION_FIRST = "production_first"
    WORKERS_FIRST = "workers_first"
    UPGRADES_FIRST = "upgrades_first"
    STARGATE_FIRST = "stargate_first"
    ROBO_FIRST = "robo_first"
    GATES_FIRST = "gates_first"
    NONE = "none"


class WorkerPolicy(str, Enum):
    """Economy worker-production pacing policy."""

    CONSTANT = "constant"
    PAUSE_FOR_OPENING = "pause_for_opening"
    ECONOMY_FIRST = "economy_first"


class SupplyPolicy(str, Enum):
    """Supply headroom calculation policy."""

    FIXED_BUFFER = "fixed_buffer"
    SCALING_BUFFER = "scaling_buffer"
    DYNAMIC_LOOKAHEAD = "dynamic_lookahead"


class UnitAbilityRule(str, Enum):
    """Discrete active unit-ability rules enabled for tactical control."""

    STIM_ON_ENGAGE = "stim_on_engage"
    BANSHEE_CLOAK = "banshee_cloak"
    TANK_SIEGE = "tank_siege"
    LIBERATOR_ZONE = "liberator_zone"
    VOIDRAY_ALIGN = "voidray_align"
    STALKER_BLINK = "stalker_blink"
    RAVAGER_BILE = "ravager_bile"
    MEDIVAC_FOLLOW = "medivac_follow"
    BUNKER_LOAD = "bunker_load"


__all__ = [
    "AddonType",
    "AttackPolicy",
    "BuildOrderMode",
    "BuildStepAction",
    "ChronoTarget",
    "MicroStyle",
    "PlacementMode",
    "RallyLocation",
    "SparringRace",
    "StrategyArchetype",
    "SupplyPolicy",
    "TargetPriority",
    "UnitAbilityRule",
    "WorkerPolicy",
]
