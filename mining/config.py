"""Configuration dataclass and preset profiles for the reusable mining library."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass
class MiningConfig:
    """Tunable parameters controlling worker splitting, assignment, and speed-mining."""

    enabled: bool = True
    initial_split: bool = True
    speed_mining: bool = True
    vespene_boost: bool = True
    close_patch_priority: bool = True
    max_workers_per_patch: int = 2
    workers_per_gas: int = 3
    keep_min_mineral_workers: int = 6
    use_footprint_leg: bool = True
    mineral_radius: float = 1.35
    mineral_target_offset: float = 0.05
    townhall_radius: float = 2.75
    townhall_return_factor: float = 1.08
    mineral_boost_min_dist: float = 0.75
    mineral_boost_max_dist: float = 2.00
    return_boost_min_dist: float = 0.75
    return_boost_max_dist: float = 2.00
    gas_boost_min_dist: float = 0.10
    gas_boost_max_dist: float = 0.50
    adapt_window_to_step: bool = True
    rebalance_interval_steps: int = 8
    townhall_mineral_radius: float = 10.0
    long_distance_mine: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MiningConfig":
        return cls(**data)


VANILLA_CONFIG = MiningConfig(
    enabled=False,
    initial_split=False,
    speed_mining=False,
    vespene_boost=False,
)

SPLIT_ONLY_CONFIG = MiningConfig(
    enabled=True,
    initial_split=True,
    speed_mining=False,
    vespene_boost=False,
)

SPEED_MINING_CONFIG = MiningConfig(
    enabled=True,
    initial_split=True,
    speed_mining=True,
    vespene_boost=True,
)


__all__ = [
    "MiningConfig",
    "SPEED_MINING_CONFIG",
    "SPLIT_ONLY_CONFIG",
    "VANILLA_CONFIG",
]
