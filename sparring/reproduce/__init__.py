"""Headless SC2 per-frame replay extraction and 5-pillar reproduction scoring."""

from .metrics import (
    PILLAR_WEIGHTS,
    FrameRecord,
    ReplayTrace,
    ReproductionReport,
    compute_trace_milestones,
    score_reproduction,
)

__all__ = [
    "FrameRecord",
    "PILLAR_WEIGHTS",
    "ReplayTrace",
    "ReproductionReport",
    "compute_trace_milestones",
    "score_reproduction",
]
