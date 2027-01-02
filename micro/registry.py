"""Skill registry mapping canonical unit names (and optional ``UnitTypeId``) to skills."""

from __future__ import annotations

from typing import Any

from .base import UnitSkill
from .skills.marine import MarineSkill
from .skills.stalker import StalkerSkill
from .skills.zealot import ZealotSkill
from .skills.zergling import ZerglingSkill
from .types import MicroConfig

ALL_SKILL_CLASSES: tuple[type[UnitSkill], ...] = (
    StalkerSkill,
    ZealotSkill,
    MarineSkill,
    ZerglingSkill,
)


def build_skill_registry(config: MicroConfig | None = None) -> tuple[dict[str, UnitSkill], dict[str, UnitSkill]]:
    """Return ``(by_unit_name, by_skill_name)`` with zero ``sc2`` imports."""
    cfg = config or MicroConfig()
    by_unit: dict[str, UnitSkill] = {}
    by_name: dict[str, UnitSkill] = {}
    for cls in ALL_SKILL_CLASSES:
        inst = cls(config=cfg)  # type: ignore[call-arg]
        by_name[inst.name] = inst
        for ut in inst.unit_types:
            by_unit[ut.upper()] = inst
    return by_unit, by_name


def build_sc2_skill_registry(config: MicroConfig | None = None) -> tuple[dict[Any, UnitSkill], dict[str, UnitSkill]]:
    """Return registry keyed by both ``sc2.ids.unit_typeid.UnitTypeId`` and uppercase name."""
    by_unit_name, by_name = build_skill_registry(config=config)
    by_unit: dict[Any, UnitSkill] = dict(by_unit_name)
    try:
        from sc2.ids.unit_typeid import UnitTypeId

        for nm, skill in by_unit_name.items():
            uid = getattr(UnitTypeId, nm, None)
            if uid is not None:
                by_unit[uid] = skill
    except Exception:
        pass
    return by_unit, by_name


__all__ = ["ALL_SKILL_CLASSES", "build_sc2_skill_registry", "build_skill_registry"]
