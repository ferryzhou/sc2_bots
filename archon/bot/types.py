"""Frozen data contracts separating Intel, Strategy, Macro, Combat, and UnitSkills.

Keeping every boundary immutable and explicit makes Strategy 100% unit-testable
without launching SC2, prevents Combat from mutating Macro state, and lets
per-unit micro skills be developed and benchmarked in complete isolation.
"""

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.ids.upgrade_id import UpgradeId
from sc2.position import Point2


class Posture(str, Enum):
    OPENING = "opening"
    HOLD = "hold"
    MACRO = "macro"
    DEFEND = "defend"
    PRESSURE = "pressure"
    ATTACK = "attack"


@dataclass(frozen=True)
class ThreatProfile:
    """Normalized continuous enemy threat distribution across orthogonal combat tags."""

    light_ground: float = 0.0
    armored_ground: float = 0.0
    light_air: float = 0.0
    armored_air: float = 0.0
    long_range_siege: float = 0.0

    @property
    def air_share(self) -> float:
        return self.light_air + self.armored_air


@dataclass(frozen=True)
class EnemyRead:
    """Read-only summary of everything Intel has observed about the opponent."""

    race: str = "Unknown"
    seen_bases: int = 1
    seen_early_aggression: bool = False
    seen_air_combat: bool = False
    seen_mass_air: bool = False
    seen_cloak_or_burrow: bool = False
    seen_siege_tanks: bool = False
    seen_bio: bool = False
    seen_mech: bool = False
    seen_splash: bool = False
    enemy_army_value: float = 0.0
    enemy_air_value: float = 0.0
    enemy_ground_value: float = 0.0
    home_threat_value: float = 0.0
    lethal_home_threat: bool = False
    seen_greater_spire_or_broodlord: bool = False
    seen_lurker: bool = False
    seen_mass_roach: bool = False
    seen_one_base_allin: bool = False
    seen_ling_flood: bool = False
    seen_tempest: bool = False
    seen_capital_air: bool = False
    threat: ThreatProfile = field(default_factory=ThreatProfile)
    remembered_army_value: float = 0.0
    remembered_air_value: float = 0.0


@dataclass(frozen=True)
class MacroSnapshot:
    """Pure snapshot of our own economy, tech, and production state."""

    time: float
    minerals: int
    vespene: int
    supply_used: int
    supply_cap: int
    supply_left: int
    workers: int
    bases: int
    pending_bases: int
    gateways: int
    robos: int
    stargates: int
    forges: int
    has_cyber: bool
    has_twilight: bool
    has_robo_bay: bool
    has_templar: bool
    army_value: float
    army_supply: float
    opening_complete: bool
    unit_counts: dict[UnitID, int] = field(default_factory=dict)
    fleet_beacons: int = 0


class BattleAction(str, Enum):
    ENGAGE = "engage"
    STAGE = "stage"
    KITE = "kite"
    RETREAT = "retreat"


@dataclass(frozen=True)
class PlanMilestone:
    """Concrete timed checkpoint attached to a Plan for Pillar 4 execution tracking."""

    name: str
    target_time: float
    target_value: float = 1.0


@dataclass(frozen=True)
class OpponentAssessment:
    """Pillar 2: probabilistic inference of hidden opponent state, intent, and weaknesses."""

    est_bases: int
    est_workers: int
    est_army_value: float
    confidence: float
    archetype: str
    cheese_prob: float
    weaknesses: tuple[str, ...] = ()
    predicted_next_actions: tuple[str, ...] = ()


@dataclass(frozen=True)
class BattleEstimate:
    """Pillar 5: tactical engagement outcome prediction."""

    win_prob: float
    expected_trade_ratio: float
    action: BattleAction
    our_power: float
    enemy_power: float
    reason: str = ""


@dataclass(frozen=True)
class Plan:
    """Declarative execution plan computed by Strategy and consumed by Macro & Combat."""

    posture: Posture
    target_workers: int
    target_bases: int
    allow_expand: bool
    composition: dict[UnitID, float]
    target_gateways: int
    target_robos: int
    target_stargates: int
    target_forges: int
    want_twilight: bool
    want_robo_bay: bool
    want_observers: int
    upgrades: tuple[UpgradeId, ...]
    attack_supply: int
    want_shield_battery_at_nat: bool = False
    want_fleet_beacon: bool = False
    want_templar_archive: bool = False
    shield_batteries_target: int = 0
    freeze_gas_and_tech: bool = False
    plan_id: str = "standard"
    milestones: tuple[PlanMilestone, ...] = ()
    win_prob_estimate: float = 0.5
    want_mineral_line_cannons: bool = False


@dataclass(frozen=True)
class SkillContext:
    """Read-only context passed to each isolated UnitSkill.execute(ctx)."""

    bot: Any
    units: Any
    allies: Any
    enemies: Any
    target: Point2
    retreat_point: Point2
    posture: Posture
    grid: Any
    air_grid: Any
    in_arena: bool = False
