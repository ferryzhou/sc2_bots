"""Strict Pydantic v2 schema for config-driven SC2 sparring strategies.

Every model sets ``extra="forbid"`` so typos in YAML/JSON configs fail loudly
at load time. All unit, structure, and upgrade identifiers are normalized via
``catalog.py`` and validated for race consistency — including inside nested
``ConditionSpec`` trees and merged ``PhaseConfig`` overrides.
"""

from __future__ import annotations

import copy
import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .catalog import (
    STRUCTURES,
    UNITS,
    UPGRADES,
    normalize_structure_name,
    normalize_unit_name,
    normalize_upgrade_name,
)
from .enums import (
    AddonType,
    AttackPolicy,
    BuildOrderMode,
    BuildStepAction,
    ChronoTarget,
    MicroStyle,
    PlacementMode,
    RallyLocation,
    SparringRace,
    StrategyArchetype,
    SupplyPolicy,
    TargetPriority,
    UnitAbilityRule,
    WorkerPolicy,
)

_TIME_RE = re.compile(r"^(\d+):([0-5]?\d(?:\.\d+)?)$")


def parse_time_seconds(value: Any) -> float | None:
    """Parse ``int``/``float`` seconds or ``"mm:ss"`` time strings."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"Time value cannot be boolean: {value!r}")
    if isinstance(value, (int, float)):
        sec = float(value)
        if sec < 0:
            raise ValueError(f"Time value must be >= 0, got {sec}")
        return sec
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError("Time string cannot be empty")
        m = _TIME_RE.match(text)
        if m:
            return int(m.group(1)) * 60.0 + float(m.group(2))
        try:
            sec = float(text)
        except ValueError as exc:
            raise ValueError(
                f"Invalid time value {value!r}; use seconds (e.g. 285) or mm:ss (e.g. '4:45')."
            ) from exc
        if sec < 0:
            raise ValueError(f"Time value must be >= 0, got {sec}")
        return sec
    raise ValueError(f"Unsupported time value type {type(value).__name__}: {value!r}")


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = _deep_merge(merged[k], v)
        else:
            merged[k] = copy.deepcopy(v)
    return merged


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class ConditionSpec(_StrictModel):
    """Composable timing, economy, unit, structure, and upgrade condition."""

    min_time_s: float | None = None
    max_time_s: float | None = None
    min_supply: int | None = Field(default=None, ge=0)
    max_supply: int | None = Field(default=None, ge=0)
    min_workers: int | None = Field(default=None, ge=0)
    max_workers: int | None = Field(default=None, ge=0)
    min_army_supply: float | None = Field(default=None, ge=0.0)
    max_army_supply: float | None = Field(default=None, ge=0.0)
    min_bases: int | None = Field(default=None, ge=0)
    max_bases: int | None = Field(default=None, ge=0)
    min_ready_bases: int | None = Field(default=None, ge=0)
    min_minerals: int | None = Field(default=None, ge=0)
    min_vespene: int | None = Field(default=None, ge=0)
    min_units: dict[str, int] = Field(default_factory=dict)
    max_units: dict[str, int] = Field(default_factory=dict)
    has_structures: list[str] = Field(default_factory=list)
    has_structures_started: list[str] = Field(default_factory=list)
    min_structures: dict[str, int] = Field(default_factory=dict)
    has_upgrades: list[str] = Field(default_factory=list)
    has_upgrades_started: list[str] = Field(default_factory=list)
    opening_complete: bool | None = None
    all_of: list["ConditionSpec"] = Field(default_factory=list)
    any_of: list["ConditionSpec"] = Field(default_factory=list)
    not_condition: "ConditionSpec | None" = None

    @field_validator("min_time_s", "max_time_s", mode="before")
    @classmethod
    def _parse_times(cls, v: Any) -> float | None:
        return parse_time_seconds(v)

    @model_validator(mode="after")
    def _check_ranges(self) -> "ConditionSpec":
        if (
            self.min_time_s is not None
            and self.max_time_s is not None
            and self.max_time_s < self.min_time_s
        ):
            raise ValueError(
                f"max_time_s ({self.max_time_s}) cannot be < min_time_s ({self.min_time_s})"
            )
        if (
            self.min_supply is not None
            and self.max_supply is not None
            and self.max_supply < self.min_supply
        ):
            raise ValueError(
                f"max_supply ({self.max_supply}) cannot be < min_supply ({self.min_supply})"
            )
        for field_name in ("min_units", "max_units", "min_structures"):
            for k, count in getattr(self, field_name).items():
                if count < 0:
                    raise ValueError(f"{field_name}[{k!r}] must be >= 0, got {count}")
        return self


ConditionSpec.model_rebuild()


class StagedTarget(_StrictModel):
    """Count target activated when an optional condition is satisfied."""

    count: int = Field(ge=0)
    when: ConditionSpec | None = None


class BuildStepConfig(_StrictModel):
    """Single step in an opening build order."""

    action: BuildStepAction
    target: str = ""
    count: int = Field(default=1, ge=1)
    at_supply: int | None = Field(default=None, ge=0)
    at_time_s: float | None = None
    when: ConditionSpec | None = None
    placement: PlacementMode = PlacementMode.MAIN
    placement_offset: float | None = Field(default=None, gt=0.0)
    addon: AddonType = AddonType.NONE
    block_workers: bool = False
    block_army: bool = False
    timeout_s: float | None = None

    @field_validator("at_time_s", "timeout_s", mode="before")
    @classmethod
    def _parse_times(cls, v: Any) -> float | None:
        return parse_time_seconds(v)

    @model_validator(mode="after")
    def _check_target_required(self) -> "BuildStepConfig":
        if self.action in (
            BuildStepAction.BUILD,
            BuildStepAction.TRAIN,
            BuildStepAction.UPGRADE,
            BuildStepAction.MORPH,
        ) and not self.target.strip():
            raise ValueError(f"Build step action {self.action.value!r} requires a non-empty target")
        return self


class EconomyConfig(_StrictModel):
    """Worker, expansion, gas, supply, and proxy-placement economy settings."""

    worker_policy: WorkerPolicy = WorkerPolicy.CONSTANT
    target_workers: int = Field(default=44, ge=0, le=120)
    workers_per_base: int = Field(default=22, ge=1, le=30)
    pause_workers_until: ConditionSpec | None = None
    max_bases: int = Field(default=2, ge=1, le=12)
    max_pending_bases: int = Field(default=1, ge=1, le=4)
    expand_trigger: ConditionSpec | None = None
    expand_interval_s: float = Field(default=0.0, ge=0.0)
    gas_target: int | None = Field(default=None, ge=0)
    gas_per_base: int = Field(default=2, ge=0, le=2)
    gas_trigger: ConditionSpec | None = None
    gas_stages: list[StagedTarget] = Field(default_factory=list)
    supply_policy: SupplyPolicy = SupplyPolicy.FIXED_BUFFER
    supply_buffer: int = Field(default=4, ge=1, le=30)
    max_pending_supply: int = Field(default=2, ge=1, le=6)
    distribute_workers: bool = True
    distribute_interval_steps: int = Field(default=16, ge=1)
    speed_mining: bool = True
    initial_worker_split: bool = True
    workers_per_gas: int = Field(default=3, ge=0, le=3)
    vespene_cap: int | None = Field(default=None, ge=0)
    mining_game_step: int | None = Field(default=4, ge=1, le=16)
    reserve_resources: bool = False
    pre_dispatch_builders: bool = False
    proxy_fraction: float = Field(default=0.72, gt=0.0, lt=1.0)
    forward_fraction: float = Field(default=0.55, gt=0.0, lt=1.0)
    keep_proxy_builder: bool = False


class RaceMechanicsConfig(_StrictModel):
    """Race-specific macro mechanics (Protoss chrono/warpgate, Terran OC/depot, Zerg queens/tech)."""

    # Protoss
    chrono_target: ChronoTarget = ChronoTarget.PRODUCTION_FIRST
    chrono_structures: list[str] = Field(default_factory=list)
    chrono_reserve_for_priority: bool = False
    use_warpgate: bool = False
    warpgate_when: ConditionSpec | None = None
    forward_pylon_when: ConditionSpec | None = None
    # Terran
    upgrade_orbital: bool = True
    max_orbitals: int = Field(default=4, ge=0, le=12)
    calldown_mules: bool = True
    lower_depots: bool = True
    build_bunker_at_ramp: bool = False
    max_bunkers: int = Field(default=1, ge=0, le=6)
    # Zerg
    queens_per_hatch: int = Field(default=1, ge=0, le=3)
    max_queens: int = Field(default=5, ge=0, le=12)
    inject_larva: bool = True
    spread_creep: bool = False
    auto_overseer_count: int = Field(default=0, ge=0, le=6)
    lair_trigger: ConditionSpec | None = None
    hive_trigger: ConditionSpec | None = None


class StructureTarget(_StrictModel):
    """Desired steady-state structure count (fixed or scaling per base)."""

    structure: str
    count: int = Field(default=1, ge=0)
    per_base: float | None = Field(default=None, gt=0.0)
    max_count: int | None = Field(default=None, ge=0)
    placement: PlacementMode = PlacementMode.MAIN
    addon: AddonType = AddonType.NONE
    techlab_count: int | None = Field(default=None, ge=0)
    reactor_count: int | None = Field(default=None, ge=0)
    when: ConditionSpec | None = None


class UnitMixEntry(_StrictModel):
    """Target unit weight/bounds inside the production army composition."""

    unit: str
    weight: float = Field(default=1.0, gt=0.0)
    min_count: int = Field(default=0, ge=0)
    max_count: int | None = Field(default=None, ge=0)
    when: ConditionSpec | None = None
    priority: int = 0


class UpgradeItem(_StrictModel):
    """Upgrade to research automatically once prerequisites and condition are met."""

    upgrade: str
    when: ConditionSpec | None = None


class ProductionConfig(_StrictModel):
    """Structure scaling, army composition weights, and upgrade queue."""

    structures: list[StructureTarget] = Field(default_factory=list)
    unit_mix: list[UnitMixEntry] = Field(default_factory=list)
    upgrades: list[UpgradeItem] = Field(default_factory=list)
    pause_army_until: ConditionSpec | None = None


class HarassSquadConfig(_StrictModel):
    """Dedicated harass/poke unit group with independent trigger and micro rules."""

    name: str
    units: list[str] = Field(min_length=1)
    trigger: ConditionSpec = Field(default_factory=ConditionSpec)
    stop_when: ConditionSpec | None = None
    target_priority: TargetPriority = TargetPriority.WORKERS_FIRST
    micro_style: MicroStyle = MicroStyle.HARASS_WORKERS
    abilities: list[UnitAbilityRule] = Field(default_factory=list)
    wait_rally: RallyLocation = RallyLocation.MAIN_RAMP


class TacticsConfig(_StrictModel):
    """Army attack timing, micro style, ability rules, and harass squads."""

    attack_policy: AttackPolicy = AttackPolicy.WAVE_RETREAT
    micro_style: MicroStyle = MicroStyle.A_MOVE
    target_priority: TargetPriority = TargetPriority.CLOSEST_STRUCTURE
    rally_location: RallyLocation = RallyLocation.MAIN_RAMP
    attack_trigger: ConditionSpec = Field(default_factory=ConditionSpec)
    retreat_trigger: ConditionSpec | None = None
    defend_home_radius: float = Field(default=22.0, gt=0.0)
    defender_units: dict[str, int] = Field(default_factory=dict)
    abilities: list[UnitAbilityRule] = Field(default_factory=list)
    harass_squads: list[HarassSquadConfig] = Field(default_factory=list)
    siege_engage_radius: float = Field(default=12.0, gt=0.0)
    siege_release_radius: float = Field(default=14.5, gt=0.0)
    liberator_engage_radius: float = Field(default=10.0, gt=0.0)
    liberator_release_radius: float = Field(default=11.5, gt=0.0)
    kite_hp_threshold: float = Field(default=0.45, ge=0.0, le=1.0)
    all_in_pull_workers_when_no_townhall: bool = False
    pre_march_lead_s: float = Field(default=0.0, ge=0.0, le=60.0)
    pre_march_progress: float = Field(default=0.72, gt=0.0, lt=1.0)
    use_unit_skills: bool = False

    @model_validator(mode="after")
    def _check_hysteresis_radii(self) -> "TacticsConfig":
        if self.siege_release_radius < self.siege_engage_radius:
            raise ValueError(
                f"siege_release_radius ({self.siege_release_radius}) must be >= "
                f"siege_engage_radius ({self.siege_engage_radius})"
            )
        if self.liberator_release_radius < self.liberator_engage_radius:
            raise ValueError(
                f"liberator_release_radius ({self.liberator_release_radius}) must be >= "
                f"liberator_engage_radius ({self.liberator_engage_radius})"
            )
        for u, count in self.defender_units.items():
            if count < 0:
                raise ValueError(f"defender_units[{u!r}] must be >= 0, got {count}")
        return self


class PhaseConfig(_StrictModel):
    """Named strategy phase activated when ``enter_when`` evaluates to true."""

    name: str = Field(min_length=1)
    enter_when: ConditionSpec
    allow_backward: bool = False
    economy: dict[str, Any] | None = None
    race_mechanics: dict[str, Any] | None = None
    production: dict[str, Any] | None = None
    tactics: dict[str, Any] | None = None


class ResolvedPhase(_StrictModel):
    """Fully merged and validated view of the strategy for a specific phase."""

    phase_name: str | None = None
    economy: EconomyConfig
    race_mechanics: RaceMechanicsConfig
    production: ProductionConfig
    tactics: TacticsConfig


def _validate_unit(name: str, race: SparringRace, path: str) -> str:
    canon = normalize_unit_name(name)
    spec = UNITS.get(canon)
    if spec is None:
        raise ValueError(f"{path}: unknown unit {name!r} (normalized: {canon!r})")
    if spec.race != race:
        raise ValueError(
            f"{path}: unit {canon!r} belongs to {spec.race.value}, not {race.value}"
        )
    return canon


def _validate_structure(name: str, race: SparringRace, path: str) -> str:
    canon = normalize_structure_name(name)
    spec = STRUCTURES.get(canon)
    if spec is None:
        raise ValueError(f"{path}: unknown structure {name!r} (normalized: {canon!r})")
    if spec.race != race:
        raise ValueError(
            f"{path}: structure {canon!r} belongs to {spec.race.value}, not {race.value}"
        )
    return canon


def _validate_upgrade(name: str, race: SparringRace, path: str) -> str:
    canon = normalize_upgrade_name(name)
    spec = UPGRADES.get(canon)
    if spec is None:
        raise ValueError(f"{path}: unknown upgrade {name!r} (normalized: {canon!r})")
    if spec.race != race:
        raise ValueError(
            f"{path}: upgrade {canon!r} belongs to {spec.race.value}, not {race.value}"
        )
    return canon


def _normalize_condition(cond: ConditionSpec | None, race: SparringRace, path: str) -> None:
    if cond is None:
        return
    cond.min_units = {
        _validate_unit(k, race, f"{path}.min_units[{k}]"): v
        for k, v in cond.min_units.items()
    }
    cond.max_units = {
        _validate_unit(k, race, f"{path}.max_units[{k}]"): v
        for k, v in cond.max_units.items()
    }
    cond.has_structures = [
        _validate_structure(s, race, f"{path}.has_structures[{i}]")
        for i, s in enumerate(cond.has_structures)
    ]
    cond.has_structures_started = [
        _validate_structure(s, race, f"{path}.has_structures_started[{i}]")
        for i, s in enumerate(cond.has_structures_started)
    ]
    cond.min_structures = {
        _validate_structure(k, race, f"{path}.min_structures[{k}]"): v
        for k, v in cond.min_structures.items()
    }
    cond.has_upgrades = [
        _validate_upgrade(u, race, f"{path}.has_upgrades[{i}]")
        for i, u in enumerate(cond.has_upgrades)
    ]
    cond.has_upgrades_started = [
        _validate_upgrade(u, race, f"{path}.has_upgrades_started[{i}]")
        for i, u in enumerate(cond.has_upgrades_started)
    ]
    for i, sub in enumerate(cond.all_of):
        _normalize_condition(sub, race, f"{path}.all_of[{i}]")
    for i, sub in enumerate(cond.any_of):
        _normalize_condition(sub, race, f"{path}.any_of[{i}]")
    _normalize_condition(cond.not_condition, race, f"{path}.not_condition")


def _normalize_section_bundle(
    race: SparringRace,
    economy: EconomyConfig,
    race_mechanics: RaceMechanicsConfig,
    production: ProductionConfig,
    tactics: TacticsConfig,
    prefix: str,
) -> None:
    # Economy conditions
    _normalize_condition(economy.pause_workers_until, race, f"{prefix}economy.pause_workers_until")
    _normalize_condition(economy.expand_trigger, race, f"{prefix}economy.expand_trigger")
    _normalize_condition(economy.gas_trigger, race, f"{prefix}economy.gas_trigger")
    for i, stage in enumerate(economy.gas_stages):
        _normalize_condition(stage.when, race, f"{prefix}economy.gas_stages[{i}].when")

    # Race mechanics
    race_mechanics.chrono_structures = [
        _validate_structure(s, race, f"{prefix}race_mechanics.chrono_structures[{i}]")
        for i, s in enumerate(race_mechanics.chrono_structures)
    ]
    _normalize_condition(
        race_mechanics.forward_pylon_when, race, f"{prefix}race_mechanics.forward_pylon_when"
    )
    _normalize_condition(
        race_mechanics.warpgate_when, race, f"{prefix}race_mechanics.warpgate_when"
    )
    _normalize_condition(
        race_mechanics.lair_trigger, race, f"{prefix}race_mechanics.lair_trigger"
    )
    _normalize_condition(
        race_mechanics.hive_trigger, race, f"{prefix}race_mechanics.hive_trigger"
    )

    # Production
    for i, st in enumerate(production.structures):
        st.structure = _validate_structure(
            st.structure, race, f"{prefix}production.structures[{i}].structure"
        )
        _normalize_condition(st.when, race, f"{prefix}production.structures[{i}].when")
    for i, um in enumerate(production.unit_mix):
        um.unit = _validate_unit(um.unit, race, f"{prefix}production.unit_mix[{i}].unit")
        _normalize_condition(um.when, race, f"{prefix}production.unit_mix[{i}].when")
    for i, upg in enumerate(production.upgrades):
        upg.upgrade = _validate_upgrade(
            upg.upgrade, race, f"{prefix}production.upgrades[{i}].upgrade"
        )
        _normalize_condition(upg.when, race, f"{prefix}production.upgrades[{i}].when")
    _normalize_condition(
        production.pause_army_until, race, f"{prefix}production.pause_army_until"
    )

    # Tactics
    _normalize_condition(tactics.attack_trigger, race, f"{prefix}tactics.attack_trigger")
    _normalize_condition(tactics.retreat_trigger, race, f"{prefix}tactics.retreat_trigger")
    tactics.defender_units = {
        _validate_unit(k, race, f"{prefix}tactics.defender_units[{k}]"): v
        for k, v in tactics.defender_units.items()
    }
    for i, sq in enumerate(tactics.harass_squads):
        sq.units = [
            _validate_unit(u, race, f"{prefix}tactics.harass_squads[{i}].units[{j}]")
            for j, u in enumerate(sq.units)
        ]
        _normalize_condition(sq.trigger, race, f"{prefix}tactics.harass_squads[{i}].trigger")
        _normalize_condition(sq.stop_when, race, f"{prefix}tactics.harass_squads[{i}].stop_when")


class StrategyConfig(_StrictModel):
    """Top-level declarative configuration for a multi-race SC2 sparring bot."""

    name: str = Field(min_length=1)
    display_name: str = ""
    description: str = ""
    race: SparringRace
    archetype: StrategyArchetype = StrategyArchetype.TIMING_PUSH
    tags: list[str] = Field(default_factory=list)
    build_order_mode: BuildOrderMode = BuildOrderMode.STRICT_SEQUENTIAL
    opening_build: list[BuildStepConfig] = Field(default_factory=list)
    economy: EconomyConfig = Field(default_factory=EconomyConfig)
    race_mechanics: RaceMechanicsConfig = Field(default_factory=RaceMechanicsConfig)
    production: ProductionConfig = Field(default_factory=ProductionConfig)
    tactics: TacticsConfig = Field(default_factory=TacticsConfig)
    phases: list[PhaseConfig] = Field(default_factory=list)

    @field_validator("race", mode="before")
    @classmethod
    def _parse_race(cls, v: Any) -> SparringRace:
        return SparringRace.parse_race(v)

    @model_validator(mode="after")
    def _normalize_and_validate_all(self) -> "StrategyConfig":
        if not self.display_name:
            self.display_name = self.name

        # Opening build steps
        for i, step in enumerate(self.opening_build):
            step_path = f"opening_build[{i}]"
            if step.action == BuildStepAction.BUILD:
                step.target = _validate_structure(step.target, self.race, f"{step_path}.target")
            elif step.action in (BuildStepAction.TRAIN, BuildStepAction.MORPH):
                step.target = _validate_unit(step.target, self.race, f"{step_path}.target")
            elif step.action == BuildStepAction.UPGRADE:
                step.target = _validate_upgrade(step.target, self.race, f"{step_path}.target")
            _normalize_condition(step.when, self.race, f"{step_path}.when")

        # Base sections
        _normalize_section_bundle(
            self.race,
            self.economy,
            self.race_mechanics,
            self.production,
            self.tactics,
            prefix="",
        )

        # Validate every phase enter condition and merged overrides eagerly
        base_eco = self.economy.model_dump(mode="python")
        base_mech = self.race_mechanics.model_dump(mode="python")
        base_prod = self.production.model_dump(mode="python")
        base_tac = self.tactics.model_dump(mode="python")
        for i, phase in enumerate(self.phases):
            _normalize_condition(phase.enter_when, self.race, f"phases[{i}].enter_when")
            m_eco = EconomyConfig.model_validate(
                _deep_merge(base_eco, phase.economy) if phase.economy is not None else base_eco
            )
            m_mech = RaceMechanicsConfig.model_validate(
                _deep_merge(base_mech, phase.race_mechanics)
                if phase.race_mechanics is not None
                else base_mech
            )
            m_prod = ProductionConfig.model_validate(
                _deep_merge(base_prod, phase.production)
                if phase.production is not None
                else base_prod
            )
            m_tac = TacticsConfig.model_validate(
                _deep_merge(base_tac, phase.tactics) if phase.tactics is not None else base_tac
            )
            _normalize_section_bundle(
                self.race, m_eco, m_mech, m_prod, m_tac, prefix=f"phases[{i}]."
            )

        return self

    def resolve_phase(self, phase_idx: int | None) -> ResolvedPhase:
        """Return merged and normalized sections for ``phase_idx`` (or base if ``None``)."""
        if phase_idx is None:
            return ResolvedPhase(
                phase_name=None,
                economy=self.economy,
                race_mechanics=self.race_mechanics,
                production=self.production,
                tactics=self.tactics,
            )
        if phase_idx < 0 or phase_idx >= len(self.phases):
            raise IndexError(f"phase_idx {phase_idx} out of range for {len(self.phases)} phases")
        phase = self.phases[phase_idx]
        eco = EconomyConfig.model_validate(
            _deep_merge(self.economy.model_dump(mode="python"), phase.economy)
            if phase.economy is not None
            else self.economy.model_dump(mode="python")
        )
        mech = RaceMechanicsConfig.model_validate(
            _deep_merge(self.race_mechanics.model_dump(mode="python"), phase.race_mechanics)
            if phase.race_mechanics is not None
            else self.race_mechanics.model_dump(mode="python")
        )
        prod = ProductionConfig.model_validate(
            _deep_merge(self.production.model_dump(mode="python"), phase.production)
            if phase.production is not None
            else self.production.model_dump(mode="python")
        )
        tac = TacticsConfig.model_validate(
            _deep_merge(self.tactics.model_dump(mode="python"), phase.tactics)
            if phase.tactics is not None
            else self.tactics.model_dump(mode="python")
        )
        _normalize_section_bundle(self.race, eco, mech, prod, tac, prefix=f"phases[{phase_idx}].")
        return ResolvedPhase(
            phase_name=phase.name,
            economy=eco,
            race_mechanics=mech,
            production=prod,
            tactics=tac,
        )


__all__ = [
    "BuildStepConfig",
    "ConditionSpec",
    "EconomyConfig",
    "HarassSquadConfig",
    "PhaseConfig",
    "ProductionConfig",
    "RaceMechanicsConfig",
    "ResolvedPhase",
    "StagedTarget",
    "StrategyConfig",
    "StructureTarget",
    "TacticsConfig",
    "UnitMixEntry",
    "UpgradeItem",
    "parse_time_seconds",
]
