"""Pure-Python 2D geometry for StarCraft II mineral, gas, and townhall speed-mining.

Zero ``sc2`` or ``ares`` imports: works on real ``sc2.position.Point2`` objects and
lightweight mock points via duck typing.
"""

from __future__ import annotations

import math
from typing import Any, Sequence

from .config import MiningConfig

Vec2 = tuple[float, float]

MINERAL_HALF_EXTENTS: tuple[float, float] = (1.0, 0.5)
WORKER_RADIUS: float = 0.375
# Townhall 5x5 footprint minus corner cells: union of a 5x3 and a 3x5 rectangle.
TOWNHALL_HALF_EXTENTS: tuple[tuple[float, float], tuple[float, float]] = (
    (2.5, 1.5),
    (1.5, 2.5),
)


def xy(pos: Any) -> Vec2:
    """Extract ``(x, y)`` floats from a Point2, unit-like object, or 2-tuple."""
    p = getattr(pos, "position", pos)
    if hasattr(p, "x") and hasattr(p, "y"):
        return (float(p.x), float(p.y))
    return (float(p[0]), float(p[1]))


def dist_sq(a: Vec2, b: Vec2) -> float:
    dx = a[0] - b[0]
    dy = a[1] - b[1]
    return dx * dx + dy * dy


def dist(a: Vec2, b: Vec2) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def towards(a: Vec2, b: Vec2, distance: float) -> Vec2:
    """Step ``distance`` units from ``a`` toward ``b`` (or return ``a`` if coincident)."""
    dx = b[0] - a[0]
    dy = b[1] - a[1]
    d = math.hypot(dx, dy)
    if d <= 1e-9:
        return a
    s = distance / d
    return (a[0] + dx * s, a[1] + dy * s)


def to_point_like(ref_pos: Any, coords: Vec2) -> Any:
    """Construct a point matching ``ref_pos``'s class (e.g. ``Point2`` or mock)."""
    p = getattr(ref_pos, "position", ref_pos)
    cls = type(p)
    if cls is tuple:
        return coords
    return cls((coords[0], coords[1]))


def closest_points_between_rects(
    a: Vec2,
    a_half: tuple[float, float],
    b: Vec2,
    b_half: tuple[float, float],
) -> tuple[Vec2, Vec2]:
    """Return closest pair of points between two axis-aligned rectangles."""
    pa = [0.0, 0.0]
    pb = [0.0, 0.0]
    for i in (0, 1):
        a_lo, a_hi = a[i] - a_half[i], a[i] + a_half[i]
        b_lo, b_hi = b[i] - b_half[i], b[i] + b_half[i]
        if a_hi < b_lo:
            pa[i], pb[i] = a_hi, b_lo
        elif b_hi < a_lo:
            pa[i], pb[i] = a_lo, b_hi
        else:
            pa[i] = pb[i] = min(max(a[i], a_lo, b_lo), a_hi, b_hi)
    return ((pa[0], pa[1]), (pb[0], pb[1]))


def footprint_mining_leg(
    mineral_xy: Vec2,
    townhall_xy: Vec2,
    worker_radius: float = WORKER_RADIUS,
    offset: float = 0.10,
) -> tuple[Vec2, Vec2]:
    """Return ``(mineral_end, townhall_end)`` along the shortest rect-to-rect leg."""
    pa, pb = min(
        (
            closest_points_between_rects(mineral_xy, MINERAL_HALF_EXTENTS, townhall_xy, half)
            for half in TOWNHALL_HALF_EXTENTS
        ),
        key=lambda pair: dist_sq(pair[0], pair[1]),
    )
    mineral_end = towards(pa, pb, worker_radius + offset)
    townhall_end = towards(pb, pa, worker_radius)
    return (mineral_end, townhall_end)


def leg_blocked(
    start: Vec2,
    end: Vec2,
    other_mineral_xys: Sequence[Vec2],
    worker_radius: float = WORKER_RADIUS,
) -> bool:
    """Return True if a straight-line walk from ``start`` to ``end`` clips another patch."""
    half_x = MINERAL_HALF_EXTENTS[0] + worker_radius
    half_y = MINERAL_HALF_EXTENTS[1] + worker_radius
    nearby = [p for p in other_mineral_xys if dist_sq(p, start) <= 25.0 or dist_sq(p, end) <= 25.0]
    if not nearby:
        return False
    for i in range(1, 20):
        t = i / 20.0
        px = start[0] + (end[0] - start[0]) * t
        py = start[1] + (end[1] - start[1]) * t
        for ox, oy in nearby:
            if abs(px - ox) < half_x and abs(py - oy) < half_y:
                return True
    return False


def circle_intersections(
    x0: float,
    y0: float,
    r0: float,
    x1: float,
    y1: float,
    r1: float,
) -> list[Vec2]:
    """Return 0 or 2 intersection points of two circles."""
    dx = x1 - x0
    dy = y1 - y0
    d = math.hypot(dx, dy)
    if d <= 1e-9 or d > r0 + r1 or d < abs(r0 - r1):
        return []
    a = (r0 * r0 - r1 * r1 + d * d) / (2.0 * d)
    h_sq = max(0.0, r0 * r0 - a * a)
    h = math.sqrt(h_sq)
    xm = x0 + a * dx / d
    ym = y0 + a * dy / d
    rx = -dy * h / d
    ry = dx * h / d
    return [(xm + rx, ym + ry), (xm - rx, ym - ry)]


def compute_mineral_targets(
    mineral_fields: Sequence[Any],
    base_positions: Sequence[Any],
    config: MiningConfig | None = None,
) -> dict[int, Vec2]:
    """Compute optimal pre-contact move points keyed by ``mineral.tag``."""
    cfg = config or MiningConfig()
    if not mineral_fields or not base_positions:
        return {}

    bases = [xy(b) for b in base_positions]
    m_coords = [(int(m.tag), xy(m)) for m in mineral_fields]
    radius = cfg.mineral_radius
    rad_sq = radius * radius
    local_rad_sq = cfg.townhall_mineral_radius * cfg.townhall_mineral_radius

    targets: dict[int, Vec2] = {}
    for m_tag, m_xy in m_coords:
        center = min(bases, key=lambda b: dist_sq(m_xy, b))
        target = towards(m_xy, center, radius)

        # Shift off adjacent overlapping mineral circles toward the townhall side.
        for o_tag, o_xy in m_coords:
            if o_tag == m_tag:
                continue
            if dist_sq(o_xy, target) < rad_sq:
                pts = circle_intersections(m_xy[0], m_xy[1], radius, o_xy[0], o_xy[1], radius)
                if len(pts) == 2:
                    target = min(pts, key=lambda p: dist_sq(p, center))

        # Upgrade to the shortest unblocked footprint-to-footprint leg when available.
        if cfg.use_footprint_leg and dist_sq(m_xy, center) < local_rad_sq:
            mineral_end, townhall_end = footprint_mining_leg(
                m_xy,
                center,
                worker_radius=WORKER_RADIUS,
                offset=cfg.mineral_target_offset,
            )
            others = [o_xy for o_tag, o_xy in m_coords if o_tag != m_tag and dist_sq(o_xy, m_xy) <= 25.0]
            if not leg_blocked(mineral_end, townhall_end, others, worker_radius=WORKER_RADIUS):
                target = mineral_end

        targets[m_tag] = target
    return targets


def compute_townhall_return_point(
    worker_xy: Vec2,
    townhall_xy: Vec2,
    config: MiningConfig | None = None,
) -> Vec2:
    """Compute the drop-off approach point near a townhall for speed-mining return."""
    cfg = config or MiningConfig()
    return towards(townhall_xy, worker_xy, cfg.townhall_radius * cfg.townhall_return_factor)


def compute_gas_target_point(
    gas_xy: Vec2,
    townhall_xy: Vec2,
    radius: float = 1.9,
) -> Vec2:
    """Compute the approach point in front of a gas structure facing its townhall."""
    return towards(gas_xy, townhall_xy, radius)


__all__ = [
    "MINERAL_HALF_EXTENTS",
    "TOWNHALL_HALF_EXTENTS",
    "Vec2",
    "WORKER_RADIUS",
    "circle_intersections",
    "closest_points_between_rects",
    "compute_gas_target_point",
    "compute_mineral_targets",
    "compute_townhall_return_point",
    "dist",
    "dist_sq",
    "footprint_mining_leg",
    "leg_blocked",
    "to_point_like",
    "towards",
    "xy",
]
