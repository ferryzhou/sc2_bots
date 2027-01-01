"""``python-sc2`` ``BotAI`` wrapper and factory functions for config-driven sparring bots."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

from .executor import SparringController
from .loader import load_strategy
from .micro import SC2Ids
from .schema import StrategyConfig

try:
    from sc2.bot_ai import BotAI as _BaseBotAI
except ImportError:  # pragma: no cover - exercised in SC2-less environments
    class _BaseBotAI:  # type: ignore[no-redef]
        """Fallback base class allowing import/inspection without python-sc2 installed."""

        def __init__(self) -> None:
            pass


def build_sc2_ids() -> SC2Ids:
    """Lazily import real ``python-sc2`` ID enums."""
    from sc2.ids.ability_id import AbilityId
    from sc2.ids.buff_id import BuffId
    from sc2.ids.unit_typeid import UnitTypeId
    from sc2.ids.upgrade_id import UpgradeId

    return SC2Ids(
        UnitTypeId=UnitTypeId,
        AbilityId=AbilityId,
        BuffId=BuffId,
        UpgradeId=UpgradeId,
    )


class ConfigDrivenSparringBot(_BaseBotAI):
    """``BotAI`` subclass that delegates lifecycle hooks to ``SparringController``."""

    def __init__(
        self,
        strategy: StrategyConfig,
        ids: SC2Ids | None = None,
    ) -> None:
        super().__init__()
        self.strategy = strategy
        self.controller = SparringController(strategy, ids=ids)

    async def on_start(self) -> None:
        if (
            self.strategy.economy.mining_game_step is not None
            and getattr(self, "client", None) is not None
            and hasattr(self.client, "game_step")
        ):
            self.client.game_step = int(self.strategy.economy.mining_game_step)
        self.controller.on_start(self)

    async def on_step(self, iteration: int) -> None:
        await self.controller.on_step(self, iteration)

    async def on_end(self, result: Any) -> None:
        self.controller.on_end(self, result)
        summary = self.controller.end_summary()
        print(
            f"ConfigDrivenSparringBot[{summary['name']}] ({summary['race']}) "
            f"ended: {result} | phase={summary['current_phase']} "
            f"| attacks={summary['attack_count']}"
        )


def create_bot_instance(
    strategy: StrategyConfig,
    ids: SC2Ids | None = None,
) -> ConfigDrivenSparringBot:
    """Create a ``ConfigDrivenSparringBot`` for an already-validated ``StrategyConfig``."""
    return ConfigDrivenSparringBot(strategy, ids=ids)


def create_sparring_bot(
    source: str | Path | dict[str, Any] | StrategyConfig,
    overrides: Sequence[str] | None = None,
) -> tuple[ConfigDrivenSparringBot, Any]:
    """Load a strategy (preset/path/dict/config) and return ``(bot, sc2.data.Race)``."""
    strategy = load_strategy(source, overrides=overrides)
    bot = create_bot_instance(strategy)
    return bot, strategy.race.to_sc2_race()


__all__ = [
    "ConfigDrivenSparringBot",
    "build_sc2_ids",
    "create_bot_instance",
    "create_sparring_bot",
]
