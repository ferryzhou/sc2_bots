"""Reusable single-writer contact micro controller dispatching to ``UnitSkill`` modules."""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Iterable

from .registry import build_skill_registry
from .types import MicroConfig, Posture, SkillContext, type_name


class MicroController:
    """Dispatches supported combat units to isolated ``UnitSkill`` instances.

    Any units whose type is not registered (or excluded via ``excluded_tags``)
    are left untouched; unhandled non-excluded units are returned so callers can
    fall back cleanly to legacy micro logic.
    """

    def __init__(self, config: MicroConfig | None = None) -> None:
        self.config = config or MicroConfig()
        self._by_unit, self._by_name = build_skill_registry(self.config)

    def reset(self) -> None:
        for skill in self._by_name.values():
            rst = getattr(skill, "reset", None)
            if callable(rst):
                rst()

    def step(
        self,
        bot: Any,
        units: Iterable[Any],
        enemies: Iterable[Any],
        target: Any,
        retreat_point: Any,
        *,
        allies: Iterable[Any] | None = None,
        posture: Posture = Posture.ATTACK,
        excluded_tags: set[int] | None = None,
        in_arena: bool = False,
    ) -> list[Any]:
        """Execute unit skills on supported units and return unhandled units."""
        unit_list = list(units)
        if not unit_list:
            return []
        enemy_list = list(enemies)
        ally_list = list(allies) if allies is not None else unit_list

        grouped: dict[str, list[Any]] = defaultdict(list)
        unhandled: list[Any] = []
        for u in unit_list:
            tag = getattr(u, "tag", None)
            if excluded_tags and tag is not None and tag in excluded_tags:
                continue
            uname = type_name(u)
            if uname in self._by_unit:
                grouped[uname].append(u)
            else:
                unhandled.append(u)

        for uname, group in grouped.items():
            skill = self._by_unit[uname]
            ctx = SkillContext(
                bot=bot,
                units=group,
                allies=ally_list,
                enemies=enemy_list,
                target=target,
                retreat_point=retreat_point,
                posture=posture,
                grid=None,
                air_grid=None,
                in_arena=in_arena,
            )
            skill.execute(ctx)

        return unhandled


__all__ = ["MicroController"]
