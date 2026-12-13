"""Symbolic Zerg macro executor driven by OvermindBot's MacroAction.

Translates high-level Offline-RL decisions (DRONE_GREED, EXPAND_MACRO,
TECH_LAIR_ROACH, ARMY_ROACH_HYDRA, DEFEND_RUSH, etc.) into clean Zerg
production: injects, Overlords, Hatcheries, tech structures, upgrades,
gas saturation, and larva spending.
"""

from __future__ import annotations

from typing import Any

from .rl_schema import MacroAction


class ZergMacroExecutor:
    """Executes concrete Zerg macro orders for the currently active MacroAction."""

    async def execute(self, bot: Any, action: MacroAction) -> None:
        from sc2.ids.ability_id import AbilityId
        from sc2.ids.unit_typeid import UnitTypeId

        # 1. Always maintain injects and supply headroom first
        self._inject_hatcheries(bot, AbilityId, UnitTypeId)
        self._ensure_overlords(bot, UnitTypeId)
        await self._ensure_base_infrastructure(bot, action, UnitTypeId)
        await self._execute_tech_and_upgrades(bot, action, UnitTypeId)
        self._train_queens(bot, action, UnitTypeId)
        self._spend_larva(bot, action, UnitTypeId)
        await bot.distribute_workers()

    def _inject_hatcheries(self, bot: Any, AbilityId: Any, UnitTypeId: Any) -> None:
        queens = bot.units(UnitTypeId.QUEEN).idle
        if not queens:
            return
        for th in bot.townhalls.ready:
            if th.has_buff_id if hasattr(th, "has_buff_id") else False:
                continue
            for queen in queens:
                if queen.energy >= 25 and queen.distance_to(th) < 12.0:
                    queen(AbilityId.EFFECT_INJECTLARVA, th)
                    break

    def _ensure_overlords(self, bot: Any, UnitTypeId: Any) -> None:
        if bot.supply_cap >= 200:
            return
        pending_ov = bot.already_pending(UnitTypeId.OVERLORD)
        buffer = 3 if bot.supply_used < 40 else (6 if bot.supply_used < 100 else 10)
        if bot.supply_left + pending_ov * 8 <= buffer:
            if bot.larva.exists and bot.can_afford(UnitTypeId.OVERLORD):
                bot.larva.first.train(UnitTypeId.OVERLORD)

    async def _ensure_base_infrastructure(
        self, bot: Any, action: MacroAction, UnitTypeId: Any
    ) -> None:
        # Always get Spawning Pool by 17 supply
        if (
            bot.supply_used >= 16
            and not bot.structures(UnitTypeId.SPAWNINGPOOL).exists
            and not bot.already_pending(UnitTypeId.SPAWNINGPOOL)
            and bot.can_afford(UnitTypeId.SPAWNINGPOOL)
        ):
            pos = bot.start_location.towards(bot.game_info.map_center, 5.0)
            await bot.build(UnitTypeId.SPAWNINGPOOL, near=pos)
            return

        # Expansion policy
        desired_bases = min(5, max(2, bot.workers.amount // 16 + 1))
        if action in (MacroAction.EXPAND_MACRO, MacroAction.DRONE_GREED):
            desired_bases = min(6, bot.townhalls.amount + 1)
        elif action == MacroAction.DEFEND_RUSH:
            desired_bases = bot.townhalls.amount

        if (
            bot.townhalls.amount + bot.already_pending(UnitTypeId.HATCHERY) < desired_bases
            and bot.can_afford(UnitTypeId.HATCHERY)
        ):
            await bot.expand_now()
            return

        # Extractors: scale with bases & tech need
        desired_gas = 1 if bot.townhalls.amount <= 1 else min(bot.townhalls.amount * 2 - 1, 6)
        if action in (
            MacroAction.TECH_LAIR_ROACH,
            MacroAction.TECH_HYDRA_LURKER,
            MacroAction.TECH_SPIRE_ANTI_AIR,
            MacroAction.ARMY_ROACH_HYDRA,
        ):
            desired_gas = min(bot.townhalls.amount * 2, 6)

        if (
            bot.structures(UnitTypeId.SPAWNINGPOOL).exists
            and bot.gas_buildings.amount + bot.already_pending(UnitTypeId.EXTRACTOR) < desired_gas
            and bot.can_afford(UnitTypeId.EXTRACTOR)
        ):
            for th in bot.townhalls.ready:
                geysers = bot.vespene_geyser.closer_than(10.0, th)
                for geyser in geysers:
                    if not bot.gas_buildings.closer_than(1.0, geyser).exists:
                        drone = bot.workers.closest_to(geyser)
                        if drone:
                            drone.build_gas(geyser)
                            return

        # Static defense when defending rush
        if (
            action == MacroAction.DEFEND_RUSH
            and bot.structures(UnitTypeId.SPAWNINGPOOL).ready.exists
            and bot.structures(UnitTypeId.SPINECRAWLER).amount
            + bot.already_pending(UnitTypeId.SPINECRAWLER)
            < 2
            and bot.can_afford(UnitTypeId.SPINECRAWLER)
        ):
            anchor = bot.townhalls.closest_to(bot.game_info.map_center).position
            await bot.build(
                UnitTypeId.SPINECRAWLER,
                near=anchor.towards(bot.game_info.map_center, 4.0),
            )

    async def _execute_tech_and_upgrades(
        self, bot: Any, action: MacroAction, UnitTypeId: Any
    ) -> None:
        from sc2.ids.upgrade_id import UpgradeId

        pool_ready = bot.structures(UnitTypeId.SPAWNINGPOOL).ready.exists
        if not pool_ready:
            return

        # Lair
        has_lair = bot.structures({UnitTypeId.LAIR, UnitTypeId.HIVE}).exists
        if (
            action in (MacroAction.TECH_LAIR_ROACH, MacroAction.TECH_HYDRA_LURKER, MacroAction.TECH_SPIRE_ANTI_AIR)
            and not has_lair
            and not bot.already_pending(UnitTypeId.LAIR)
            and bot.can_afford(UnitTypeId.LAIR)
            and bot.townhalls(UnitTypeId.HATCHERY).ready.idle.exists
        ):
            bot.townhalls(UnitTypeId.HATCHERY).ready.idle.first.build(UnitTypeId.LAIR)

        # Roach Warren
        if (
            action in (MacroAction.TECH_LAIR_ROACH, MacroAction.ARMY_ROACH_RAVAGER)
            and not bot.structures(UnitTypeId.ROACHWARREN).exists
            and not bot.already_pending(UnitTypeId.ROACHWARREN)
            and bot.can_afford(UnitTypeId.ROACHWARREN)
        ):
            pos = bot.start_location.towards(bot.game_info.map_center, 6.0)
            await bot.build(UnitTypeId.ROACHWARREN, near=pos)

        # Baneling Nest
        if (
            action in (MacroAction.TECH_LING_BANE, MacroAction.ARMY_LING_BANE)
            and not bot.structures(UnitTypeId.BANELINGNEST).exists
            and not bot.already_pending(UnitTypeId.BANELINGNEST)
            and bot.can_afford(UnitTypeId.BANELINGNEST)
        ):
            pos = bot.start_location.towards(bot.game_info.map_center, 6.0)
            await bot.build(UnitTypeId.BANELINGNEST, near=pos)

        # Hydralisk Den
        lair_ready = bot.structures({UnitTypeId.LAIR, UnitTypeId.HIVE}).ready.exists
        if (
            lair_ready
            and action in (MacroAction.TECH_HYDRA_LURKER, MacroAction.ARMY_ROACH_HYDRA)
            and not bot.structures(UnitTypeId.HYDRALISKDEN).exists
            and not bot.already_pending(UnitTypeId.HYDRALISKDEN)
            and bot.can_afford(UnitTypeId.HYDRALISKDEN)
        ):
            pos = bot.start_location.towards(bot.game_info.map_center, 6.0)
            await bot.build(UnitTypeId.HYDRALISKDEN, near=pos)

        # Spire
        if (
            lair_ready
            and action == MacroAction.TECH_SPIRE_ANTI_AIR
            and not bot.structures({UnitTypeId.SPIRE, UnitTypeId.GREATERSPIRE}).exists
            and not bot.already_pending(UnitTypeId.SPIRE)
            and bot.can_afford(UnitTypeId.SPIRE)
        ):
            pos = bot.start_location.towards(bot.game_info.map_center, 6.0)
            await bot.build(UnitTypeId.SPIRE, near=pos)

        # Key unit upgrades
        pool = bot.structures(UnitTypeId.SPAWNINGPOOL).ready.idle
        if pool.exists and bot.already_pending_upgrade(UpgradeId.ZERGLINGMOVEMENTSPEED) == 0:
            if bot.can_afford(UpgradeId.ZERGLINGMOVEMENTSPEED):
                pool.first.research(UpgradeId.ZERGLINGMOVEMENTSPEED)

        rw = bot.structures(UnitTypeId.ROACHWARREN).ready.idle
        if lair_ready and rw.exists and bot.already_pending_upgrade(UpgradeId.GLIALRECONSTITUTION) == 0:
            if bot.can_afford(UpgradeId.GLIALRECONSTITUTION):
                rw.first.research(UpgradeId.GLIALRECONSTITUTION)

        hd = bot.structures(UnitTypeId.HYDRALISKDEN).ready.idle
        if hd.exists and bot.already_pending_upgrade(UpgradeId.EVOLVEGROOVEDSPINES) == 0:
            if bot.can_afford(UpgradeId.EVOLVEGROOVEDSPINES):
                hd.first.research(UpgradeId.EVOLVEGROOVEDSPINES)

    def _train_queens(self, bot: Any, action: MacroAction, UnitTypeId: Any) -> None:
        if not bot.structures(UnitTypeId.SPAWNINGPOOL).ready.exists:
            return
        target_queens = min(8, bot.townhalls.amount + (2 if action == MacroAction.DEFEND_RUSH else 1))
        total_queens = bot.units(UnitTypeId.QUEEN).amount + bot.already_pending(UnitTypeId.QUEEN)
        if total_queens >= target_queens:
            return
        for th in bot.townhalls.ready.idle:
            if bot.can_afford(UnitTypeId.QUEEN):
                th.train(UnitTypeId.QUEEN)
                break

    def _spend_larva(self, bot: Any, action: MacroAction, UnitTypeId: Any) -> None:
        if not bot.larva.exists:
            return

        pool_ready = bot.structures(UnitTypeId.SPAWNINGPOOL).ready.exists
        rw_ready = bot.structures(UnitTypeId.ROACHWARREN).ready.exists
        hd_ready = bot.structures(UnitTypeId.HYDRALISKDEN).ready.exists
        spire_ready = bot.structures({UnitTypeId.SPIRE, UnitTypeId.GREATERSPIRE}).ready.exists
        worker_cap = 75 if action == MacroAction.DRONE_GREED else 66

        for larva in bot.larva:
            if bot.supply_left < 2:
                break

            # Pure drone / macro modes
            if action in (MacroAction.DRONE_GREED, MacroAction.DRONE_SAFE, MacroAction.EXPAND_MACRO):
                if (
                    bot.workers.amount + bot.already_pending(UnitTypeId.DRONE) < worker_cap
                    and bot.can_afford(UnitTypeId.DRONE)
                ):
                    larva.train(UnitTypeId.DRONE)
                    continue

            # Anti-air Spire mode
            if action == MacroAction.TECH_SPIRE_ANTI_AIR and spire_ready:
                if bot.can_afford(UnitTypeId.CORRUPTOR):
                    larva.train(UnitTypeId.CORRUPTOR)
                    continue

            # Roach / Hydra mix
            if action in (MacroAction.ARMY_ROACH_HYDRA, MacroAction.TECH_HYDRA_LURKER, MacroAction.ATTACK_TIMING):
                hydras = bot.units(UnitTypeId.HYDRALISK).amount
                roaches = bot.units(UnitTypeId.ROACH).amount
                if hd_ready and hydras <= roaches and bot.can_afford(UnitTypeId.HYDRALISK):
                    larva.train(UnitTypeId.HYDRALISK)
                    continue
                if rw_ready and bot.can_afford(UnitTypeId.ROACH):
                    larva.train(UnitTypeId.ROACH)
                    continue

            # Roach / Ravager mode
            if action in (MacroAction.ARMY_ROACH_RAVAGER, MacroAction.TECH_LAIR_ROACH) and rw_ready:
                if bot.can_afford(UnitTypeId.ROACH):
                    larva.train(UnitTypeId.ROACH)
                    continue

            # Ling / Bane or Rush Defense fallback
            if pool_ready and bot.can_afford(UnitTypeId.ZERGLING):
                larva.train(UnitTypeId.ZERGLING)
                continue

            if bot.workers.amount < worker_cap and bot.can_afford(UnitTypeId.DRONE):
                larva.train(UnitTypeId.DRONE)
