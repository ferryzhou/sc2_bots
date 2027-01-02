"""Pure-Python data contracts and lazy SC2 helpers for the standalone ``micro/`` library.

Zero ``ares-sc2`` dependencies and zero top-level ``sc2`` imports so unit tests
and config tools run in bare Python without StarCraft II installed.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import Enum
import math
from typing import Any

_ABILITY_CACHE: dict[str, Any] = {}
_UPGRADE_CACHE: dict[str, Any] = {}


class Posture(str, Enum):
    """High-level combat posture passed from strategy/tactics into unit skills."""

    OPENING = "opening"
    HOLD = "hold"
    MACRO = "macro"
    DEFEND = "defend"
    PRESSURE = "pressure"
    ATTACK = "attack"


class Vec2:
    """Minimal ``Point2``-compatible 2D vector used when ``sc2`` is absent."""

    __slots__ = ("x", "y")

    def __init__(self, coords: tuple[float, float] | list[float] | "Vec2", y: float | None = None) -> None:
        if y is not None:
            self.x = float(coords)  # type: ignore[arg-type]
            self.y = float(y)
        elif isinstance(coords, (tuple, list)):
            self.x = float(coords[0])
            self.y = float(coords[1])
        else:
            self.x = float(coords.x)
            self.y = float(coords.y)

    def distance_to(self, other: Any) -> float:
        pos = getattr(other, "position", other)
        return math.hypot(self.x - float(pos.x), self.y - float(pos.y))

    def towards(self, other: Any, distance: float) -> "Vec2":
        pos = getattr(other, "position", other)
        dx = float(pos.x) - self.x
        dy = float(pos.y) - self.y
        d = math.hypot(dx, dy)
        if d < 1e-6:
            return Vec2((self.x, self.y))
        scale = float(distance) / d
        return Vec2((self.x + dx * scale, self.y + dy * scale))

    def __repr__(self) -> str:
        return f"Vec2(({self.x:.2f}, {self.y:.2f}))"

    def __eq__(self, other: object) -> bool:
        if not hasattr(other, "x") or not hasattr(other, "y"):
            return NotImplemented
        return abs(self.x - float(other.x)) < 1e-6 and abs(self.y - float(other.y)) < 1e-6


def make_point(x: float, y: float, ref: Any = None) -> Any:
    """Construct a point matching ``ref``'s class (e.g. ``sc2.position.Point2``) or ``Vec2``."""
    if ref is not None:
        pos = getattr(ref, "position", ref)
        cls = type(pos)
        if cls is not Vec2 and cls not in (tuple, list):
            try:
                return cls((float(x), float(y)))
            except TypeError:
                pass
    return Vec2((float(x), float(y)))


@dataclass(frozen=True)
class SkillContext:
    """Read-only context passed to each isolated ``UnitSkill.execute(ctx)``."""

    bot: Any
    units: Any
    allies: Any
    enemies: Any
    target: Any
    retreat_point: Any
    posture: Posture
    grid: Any = None
    air_grid: Any = None
    in_arena: bool = False


@dataclass
class MicroConfig:
    """Tunable parameters for ``micro/`` unit skills (sweepable via ``micro.benchmark``)."""

    marine_stim_range: float = 8.2
    marine_stim_min_hp: float = 20.0
    marine_stim_cooldown_s: float = 10.5
    marine_kite_melee_buffer: float = 3.0
    marine_kite_ranged_buffer: float = 1.8
    marine_wounded_hp_frac: float = 0.35
    ling_flank_offset: float = 1.1
    ling_surround_past_dist: float = 0.9
    ling_wounded_hp: float = 12.0
    ling_flank_max_dist: float = 4.8

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "MicroConfig":
        if not data:
            return cls()
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**known)


def type_name(obj: Any) -> str:
    """Return canonical uppercase name for a unit/effect/buff/upgrade or enum/string."""
    if isinstance(obj, str):
        return obj.upper()
    tid = getattr(obj, "type_id", None)
    if tid is not None:
        return getattr(tid, "name", str(tid)).upper()
    eid = getattr(obj, "id", None)
    if eid is not None and not isinstance(obj, Enum):
        return getattr(eid, "name", str(eid)).upper()
    return getattr(obj, "name", str(obj)).upper()


def has_buff_name(unit: Any, buff_name: str) -> bool:
    """Return True if ``unit`` has ``buff_name`` (works with real ``BuffId`` and string mocks)."""
    target = buff_name.upper()
    buffs = getattr(unit, "buffs", None)
    if buffs:
        try:
            for b in buffs:
                if type_name(b) == target:
                    return True
        except Exception:
            pass
    has_buff = getattr(unit, "has_buff", None)
    if callable(has_buff):
        # Try lazy SC2 BuffId resolution first, then bare string fallback for mocks.
        try:
            from sc2.ids.buff_id import BuffId

            bid = getattr(BuffId, target, None)
            if bid is not None and has_buff(bid):
                return True
        except Exception:
            pass
        try:
            return bool(has_buff(target))
        except Exception:
            return False
    return False


def resolve_ability(ability_name: str) -> Any:
    """Lazily resolve ``sc2.ids.ability_id.AbilityId.<name>``, falling back to uppercase string."""
    key = ability_name.upper()
    if key in _ABILITY_CACHE:
        return _ABILITY_CACHE[key]
    val: Any = key
    try:
        from sc2.ids.ability_id import AbilityId

        resolved = getattr(AbilityId, key, None)
        if resolved is not None:
            val = resolved
    except Exception:
        val = key
    _ABILITY_CACHE[key] = val
    return val


def resolve_upgrade(upgrade_name: str) -> Any:
    """Lazily resolve ``sc2.ids.upgrade_id.UpgradeId.<name>``, falling back to uppercase string."""
    key = upgrade_name.upper()
    if key in _UPGRADE_CACHE:
        return _UPGRADE_CACHE[key]
    val: Any = key
    try:
        from sc2.ids.upgrade_id import UpgradeId

        resolved = getattr(UpgradeId, key, None)
        if resolved is not None:
            val = resolved
    except Exception:
        val = key
    _UPGRADE_CACHE[key] = val
    return val


def has_upgrade_name(bot: Any, upgrade_name: str) -> bool:
    """Return True if ``upgrade_name`` is completed on ``bot`` (safe for live SC2 and mocks)."""
    target = upgrade_name.upper()
    state = getattr(bot, "state", None)
    upgrades = getattr(state, "upgrades", None)
    if upgrades:
        try:
            for upg in upgrades:
                if type_name(upg) == target:
                    return True
        except Exception:
            pass
    upg_fn = getattr(bot, "already_pending_upgrade", None)
    if callable(upg_fn):
        upg_obj = resolve_upgrade(target)
        try:
            if float(upg_fn(upg_obj)) >= 1.0:
                return True
        except Exception:
            try:
                if float(upg_fn(target)) >= 1.0:
                    return True
            except Exception:
                pass
    return False


__all__ = [
    "MicroConfig",
    "Posture",
    "SkillContext",
    "Vec2",
    "has_buff_name",
    "has_upgrade_name",
    "make_point",
    "resolve_ability",
    "resolve_upgrade",
    "type_name",
]
