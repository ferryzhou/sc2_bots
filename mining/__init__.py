"""Standalone reusable StarCraft II worker mining optimization library."""

from .assigner import ResourceAssigner, effective_workers_per_gas
from .config import (
    SPEED_MINING_CONFIG,
    SPLIT_ONLY_CONFIG,
    VANILLA_CONFIG,
    MiningConfig,
)
from .controller import MiningController, MiningMetrics
from .geometry import (
    MINERAL_HALF_EXTENTS,
    TOWNHALL_HALF_EXTENTS,
    WORKER_RADIUS,
    circle_intersections,
    closest_points_between_rects,
    compute_gas_target_point,
    compute_mineral_targets,
    compute_townhall_return_point,
    footprint_mining_leg,
    leg_blocked,
)

__all__ = [
    "MINERAL_HALF_EXTENTS",
    "MiningConfig",
    "MiningController",
    "MiningMetrics",
    "ResourceAssigner",
    "SPEED_MINING_CONFIG",
    "SPLIT_ONLY_CONFIG",
    "TOWNHALL_HALF_EXTENTS",
    "VANILLA_CONFIG",
    "WORKER_RADIUS",
    "circle_intersections",
    "closest_points_between_rects",
    "compute_gas_target_point",
    "compute_mineral_targets",
    "compute_townhall_return_point",
    "effective_workers_per_gas",
    "footprint_mining_leg",
    "leg_blocked",
]
