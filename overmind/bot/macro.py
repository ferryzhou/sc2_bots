"""Symbolic Zerg macro executor driven by OvermindBot's MacroAction.

Translates high-level Offline-RL decisions (DRONE_GREED, EXPAND_MACRO,
TECH_LAIR_ROACH, ARMY_ROACH_HYDRA, DEFEND_RUSH, etc.) into clean Zerg
production: injects, Overlords, Hatcheries, tech structures, upgrades,
gas saturation, macro hatches, and larva spending.
"""

from __future__ import annotations

from typing import Any

from .policy import MacroDecision
from .rl_schema import MacroAction, Posture, TechTarget, legacy_action_to_factorized


class ZergMacroExecutor:
    """Executes concrete Zerg macro orders for the currently active MacroDecision."""

    def __init__(self) -> None:
        self._last_distribute_iter: int = -100
        self._drone_budget: float = 0.0
        self._last_expand_time: float = -999.0

    async def execute(
        self,
        bot: Any,
        decision: MacroDecision | MacroAction,
        iteration: int = 0,
        drone_ratio: float | None = None,
    ) -> None:
        from sc2.ids.ability_id import AbilityId
        from sc2.ids.buff_id import BuffId
        from sc2.ids.unit_typeid import UnitTypeId

        if isinstance(decision, MacroAction):
            posture, tech_target = legacy_action_to_factorized(decision)
            dr = 0.5 if drone_ratio is None else float(drone_ratio)
            target_bases = min(6, max(2, bot.workers.amount // 16 + 1))
            target_gas = min(5, max(0, (bot.workers.amount - 14) // 12))
            unit_mix = (0.35, 0.45, 0.15, 0.05)
        else:
            posture = decision.posture
            tech_target = decision.tech_target
            dr = float(decision.drone_ratio if drone_ratio is None else drone_ratio)
            target_bases = decision.target_bases
            target_gas = decision.target_gas
            unit_mix = decision.unit_mix

        # 1. Mechanical invariants: mining, injects, supply headroom
        await self._manage_workers(bot, iteration)
        self._inject_and_creep(bot, AbilityId, BuffId, UnitTypeId)
        self._ensure_overlords(bot, UnitTypeId)
        # 2. Model-directed strategy execution (Overlords -> Bases -> Queens -> Larva[reserved] -> Tech)
        await self._ensure_base_infrastructure(bot, posture, target_bases, target_gas, UnitTypeId)
        res_m, res_g = self._compute_reservation(bot, posture, tech_target, unit_mix, UnitTypeId, target_bases=target_bases)
        self._train_queens(
            bot, posture, UnitTypeId, reserved_minerals=res_m, reserved_vespene=res_g
        )
        self._spend_larva(
            bot,
            posture,
            unit_mix,
            UnitTypeId,
            drone_ratio=dr,
            reserved_minerals=res_m,
            reserved_vespene=res_g,
        )
        await self._execute_tech_and_upgrades(bot, posture, tech_target, unit_mix, UnitTypeId)
        self._morph_ravagers_and_banes(bot, AbilityId, UnitTypeId)

    async def _manage_workers(self, bot: Any, iteration: int) -> None:
        """Eliminate idle-drone bleed and rebalance mineral/gas saturation."""
        if bot.workers.idle.exists and bot.mineral_field.exists:
            for drone in bot.workers.idle:
                target_mf = None
                if bot.townhalls.ready.exists:
                    th = bot.townhalls.ready.closest_to(drone)
                    near_mfs = bot.mineral_field.closer_than(10.0, th)
                    if near_mfs.exists:
                        target_mf = near_mfs.closest_to(drone)
                if target_mf is None:
                    target_mf = bot.mineral_field.closest_to(drone)
                drone.gather(target_mf)

        if iteration - self._last_distribute_iter >= 16:
            self._last_distribute_iter = iteration
            await bot.distribute_workers()

    def _inject_and_creep(
        self, bot: Any, AbilityId: Any, BuffId: Any, UnitTypeId: Any
    ) -> None:
        queens = [q for q in bot.units(UnitTypeId.QUEEN) if q.energy >= 25 and q.is_idle]
        if not queens:
            return
        used: set[int] = set()
        for th in bot.townhalls.ready:
            if th.has_buff(BuffId.QUEENSPAWNLARVATIMER):
                continue
            avail = [q for q in queens if q.tag not in used]
            if not avail:
                break
            queen = min(avail, key=lambda q: q.distance_to(th))
            if queen.distance_to(th) < 25.0:
                queen(AbilityId.EFFECT_INJECTLARVA, th)
                used.add(queen.tag)

        # Extra idle Queens with >= 50 energy drop a creep tumor toward map center
        for q in queens:
            if q.tag in used or q.energy < 50:
                continue
            target = q.position.towards(bot.game_info.map_center, 5.0)
            q(AbilityId.BUILD_CREEPTUMOR_QUEEN, target)
            used.add(q.tag)

    def _morph_ravagers_and_banes(
        self, bot: Any, AbilityId: Any, UnitTypeId: Any
    ) -> None:
        """Convert surplus vespene into Overseers, Ravagers, and Banelings."""
        # Always maintain 2 Overseers once Lair is ready (detects Banshees, DTs, Mines, Lurkers)
        lair_ready = bot.structures({UnitTypeId.LAIR, UnitTypeId.HIVE}).ready.exists
        if lair_ready and bot.minerals >= 50 and bot.vespene >= 50:
            overseers = (
                bot.units(UnitTypeId.OVERSEER).amount
                + bot.units(UnitTypeId.OVERLORDCOCOON).amount
                + bot.already_pending(UnitTypeId.OVERSEER)
            )
            if overseers < 2 and bot.units(UnitTypeId.OVERLORD).exists:
                bot.units(UnitTypeId.OVERLORD).first(AbilityId.MORPH_OVERSEER)

        if bot.minerals >= 25 and bot.vespene >= 75:
            roaches = list(bot.units(UnitTypeId.ROACH))
            ravagers = (
                bot.units(UnitTypeId.RAVAGER).amount
                + bot.units(UnitTypeId.RAVAGERCOCOON).amount
            )
            cap = max(3, len(roaches) // 2)
            max_morph = 2 if bot.vespene >= 200 else 1
            morphed = 0
            for r in roaches:
                if morphed >= max_morph or ravagers + morphed >= cap:
                    break
                if bot.minerals < 25 * (morphed + 1) or bot.vespene < 75 * (morphed + 1):
                    break
                r(AbilityId.MORPHTORAVAGER_RAVAGER)
                morphed += 1

        if (
            bot.structures(UnitTypeId.LURKERDENMP).ready.exists
            and bot.minerals >= 50
            and bot.vespene >= 100
        ):
            hydras = list(bot.units(UnitTypeId.HYDRALISK))
            lurkers = (
                bot.units({UnitTypeId.LURKERMP, UnitTypeId.LURKERMPBURROWED}).amount
                + bot.units(UnitTypeId.LURKERMPEGG).amount
            )
            cap = max(3, len(hydras) // 3)
            max_morph = 2 if bot.vespene >= 250 else 1
            morphed = 0
            for h in hydras:
                if len(hydras) < 4 or morphed >= max_morph or lurkers + morphed >= cap:
                    break
                if bot.minerals < 50 * (morphed + 1) or bot.vespene < 100 * (morphed + 1):
                    break
                h(AbilityId.MORPH_LURKER)
                morphed += 1

        if (
            bot.structures(UnitTypeId.BANELINGNEST).ready.exists
            and bot.minerals >= 25
            and bot.vespene >= 25
        ):
            lings = list(bot.units(UnitTypeId.ZERGLING))
            banes = (
                bot.units(UnitTypeId.BANELING).amount
                + bot.units(UnitTypeId.BANELINGCOCOON).amount
            )
            cap = max(14, len(lings) // 2) if bot.vespene >= 250 else max(6, len(lings) // 3)
            max_morph = 4 if bot.vespene >= 200 else 2
            morphed = 0
            for lg in lings:
                if len(lings) < 6 or morphed >= max_morph or banes + morphed >= cap:
                    break
                if bot.minerals < 25 * (morphed + 1) or bot.vespene < 25 * (morphed + 1):
                    break
                lg(AbilityId.MORPHTOBANELING_BANELING)
                morphed += 1

    def _overlord_buffer(self, bot: Any) -> int:
        if bot.supply_used < 36:
            return 4
        if bot.supply_used < 90:
            return 10
        return 16

    def _overlord_needed(self, bot: Any, UnitTypeId: Any) -> bool:
        if bot.supply_cap >= 200:
            return False
        pending_ov = bot.already_pending(UnitTypeId.OVERLORD)
        return (bot.supply_left + pending_ov * 8) <= self._overlord_buffer(bot)

    def _ensure_overlords(self, bot: Any, UnitTypeId: Any) -> None:
        if bot.supply_cap >= 200:
            return
        max_per_tick = 2 if bot.supply_used >= 80 else 1
        pending_ov = bot.already_pending(UnitTypeId.OVERLORD)
        buf = self._overlord_buffer(bot)
        larva_list = list(bot.larva)
        built = 0
        for larva in larva_list:
            if built >= max_per_tick:
                break
            if bot.supply_left + (pending_ov + built) * 8 > buf:
                break
            if not bot.can_afford(UnitTypeId.OVERLORD):
                break
            larva.train(UnitTypeId.OVERLORD)
            built += 1

    async def _ensure_base_infrastructure(
        self, bot: Any, posture: Posture, target_bases: int, target_gas: int, UnitTypeId: Any
    ) -> None:
        # Always ensure Spawning Pool by 16 supply (0:49 Pool keeps ZvZ & rush defense safe)
        if (
            bot.supply_used >= 16
            and not bot.structures(UnitTypeId.SPAWNINGPOOL).exists
            and not bot.already_pending(UnitTypeId.SPAWNINGPOOL)
            and bot.can_afford(UnitTypeId.SPAWNINGPOOL)
        ):
            pos = bot.start_location.towards(bot.game_info.map_center, 5.0)
            await bot.build(UnitTypeId.SPAWNINGPOOL, near=pos)
            return

        # Model-directed expansion count (zero hardcoded worker-count formula)
        desired_bases = bot.townhalls.amount if posture == Posture.DEFEND else max(1, min(6, int(target_bases)))
        total_hatches = bot.townhalls.ready.amount + bot.already_pending(UnitTypeId.HATCHERY)
        if (
            total_hatches < desired_bases
            and bot.supply_used >= 16
            and (float(bot.time) - self._last_expand_time) >= 12.0
            and bot.can_afford(UnitTypeId.HATCHERY)
        ):
            self._last_expand_time = float(bot.time)
            await bot.expand_now()
            return

        # Macro hatch if floating > 900 minerals and low on larva
        if (
            bot.minerals >= 900
            and bot.larva.amount <= 4
            and bot.already_pending(UnitTypeId.HATCHERY) == 0
            and bot.townhalls.amount >= 2
            and bot.can_afford(UnitTypeId.HATCHERY)
        ):
            pos = bot.start_location.towards(bot.game_info.map_center, 7.0)
            await bot.build(UnitTypeId.HATCHERY, near=pos)
            return

        # Model-directed extractor count (throttle 3rd+ gas when already banking >= 150 vespene)
        cur_gas = bot.gas_buildings.amount + bot.already_pending(UnitTypeId.EXTRACTOR)
        desired_gas = min(bot.townhalls.amount * 2, max(0, min(6, int(target_gas))))
        if cur_gas >= 2 and bot.vespene >= 150:
            desired_gas = min(desired_gas, cur_gas)
        if (
            bot.supply_used >= 16
            and bot.workers.exists
            and cur_gas < desired_gas
            and bot.can_afford(UnitTypeId.EXTRACTOR)
        ):
            for th in bot.townhalls.ready:
                geysers = bot.vespene_geyser.closer_than(10.0, th)
                for geyser in geysers:
                    if not bot.gas_buildings.closer_than(1.0, geyser).exists:
                        drone = bot.workers.closest_to(geyser)
                        drone.build_gas(geyser)
                        return

        # Static defense when defending rush
        if (
            posture == Posture.DEFEND
            and bot.townhalls.exists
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
        self,
        bot: Any,
        posture: Posture,
        tech_target: TechTarget,
        unit_mix: tuple[float, float, float, float],
        UnitTypeId: Any,
    ) -> None:
        from sc2.ids.upgrade_id import UpgradeId

        if not bot.structures(UnitTypeId.SPAWNINGPOOL).ready.exists:
            return
        # Strictly obey the model: skip tech buildings during DEFEND or ECONOMY_QUEEN
        if posture == Posture.DEFEND or tech_target == TechTarget.ECONOMY_QUEEN:
            return

        ling_f, roach_f, hydra_f, air_f = unit_mix
        total_hatches = bot.townhalls.amount + bot.already_pending(UnitTypeId.HATCHERY)
        has_lair = bot.structures({UnitTypeId.LAIR, UnitTypeId.HIVE}).exists
        lair_ready = bot.structures({UnitTypeId.LAIR, UnitTypeId.HIVE}).ready.exists
        want_rw = roach_f >= 0.18 or tech_target == TechTarget.ROACH_RAVAGER
        want_bn = ling_f >= 0.38 or tech_target == TechTarget.LING_BANE
        want_hydra = hydra_f >= 0.12 or tech_target == TechTarget.ROACH_HYDRA
        want_spire = air_f >= 0.15 or tech_target == TechTarget.SPIRE

        # 1. Tier-2 tech structures once Lair is ready (matches reservation priority!)
        if (
            lair_ready
            and want_hydra
            and not bot.structures(UnitTypeId.HYDRALISKDEN).exists
            and not bot.already_pending(UnitTypeId.HYDRALISKDEN)
            and bot.can_afford(UnitTypeId.HYDRALISKDEN)
        ):
            await bot.build(UnitTypeId.HYDRALISKDEN, near=bot.start_location)

        if (
            bot.structures(UnitTypeId.HYDRALISKDEN).ready.exists
            and want_hydra
            and not bot.structures(UnitTypeId.LURKERDENMP).exists
            and not bot.already_pending(UnitTypeId.LURKERDENMP)
            and bot.can_afford(UnitTypeId.LURKERDENMP)
        ):
            await bot.build(UnitTypeId.LURKERDENMP, near=bot.start_location)

        if (
            lair_ready
            and want_spire
            and not bot.structures({UnitTypeId.SPIRE, UnitTypeId.GREATERSPIRE}).exists
            and not bot.already_pending(UnitTypeId.SPIRE)
            and bot.can_afford(UnitTypeId.SPIRE)
        ):
            pos = bot.start_location.towards(bot.game_info.map_center, 6.0)
            await bot.build(UnitTypeId.SPIRE, near=pos)

        # 2. Prerequisite Tier-1.5 tech structures (unified TechTarget OR unit_mix contract)
        if (
            want_rw
            and total_hatches >= 2
            and not bot.structures(UnitTypeId.ROACHWARREN).exists
            and not bot.already_pending(UnitTypeId.ROACHWARREN)
            and bot.can_afford(UnitTypeId.ROACHWARREN)
        ):
            pos = bot.start_location.towards(bot.game_info.map_center, 6.0)
            await bot.build(UnitTypeId.ROACHWARREN, near=pos)

        if (
            want_bn
            and total_hatches >= 2
            and not bot.structures(UnitTypeId.BANELINGNEST).exists
            and not bot.already_pending(UnitTypeId.BANELINGNEST)
            and bot.can_afford(UnitTypeId.BANELINGNEST)
        ):
            pos = bot.start_location.towards(bot.game_info.map_center, 4.0)
            await bot.build(UnitTypeId.BANELINGNEST, near=pos)

        # 3. Lair (required for Overseers, Roach speed, Hydra Den, Spire)
        if (
            total_hatches >= 2
            and not has_lair
            and not bot.already_pending(UnitTypeId.LAIR)
            and bot.can_afford(UnitTypeId.LAIR)
            and bot.townhalls(UnitTypeId.HATCHERY).ready.idle.exists
        ):
            bot.townhalls(UnitTypeId.HATCHERY).ready.idle.first.build(UnitTypeId.LAIR)

        # 4. Evolution Chamber on 2+ bases
        if (
            bot.townhalls.amount >= 2
            and bot.structures(UnitTypeId.EVOLUTIONCHAMBER).amount
            + bot.already_pending(UnitTypeId.EVOLUTIONCHAMBER)
            < 1
            and bot.can_afford(UnitTypeId.EVOLUTIONCHAMBER)
        ):
            pos = bot.start_location.towards(bot.game_info.map_center, 5.0)
            await bot.build(UnitTypeId.EVOLUTIONCHAMBER, near=pos)

        # 5. Key upgrades
        pool = bot.structures(UnitTypeId.SPAWNINGPOOL).ready.idle
        if pool.exists and bot.already_pending_upgrade(UpgradeId.ZERGLINGMOVEMENTSPEED) == 0:
            if bot.can_afford(UpgradeId.ZERGLINGMOVEMENTSPEED):
                pool.first.research(UpgradeId.ZERGLINGMOVEMENTSPEED)

        rw = bot.structures(UnitTypeId.ROACHWARREN).ready.idle
        if lair_ready and rw.exists and bot.already_pending_upgrade(UpgradeId.GLIALRECONSTITUTION) == 0:
            if bot.can_afford(UpgradeId.GLIALRECONSTITUTION):
                rw.first.research(UpgradeId.GLIALRECONSTITUTION)

        hd = bot.structures(UnitTypeId.HYDRALISKDEN).ready.idle
        if hd.exists:
            for upg in (UpgradeId.EVOLVEGROOVEDSPINES, UpgradeId.EVOLVEMUSCULARAUGMENTS):
                if bot.already_pending_upgrade(upg) == 0 and bot.can_afford(upg):
                    hd.first.research(upg)
                    break

        evo = bot.structures(UnitTypeId.EVOLUTIONCHAMBER).ready.idle
        if evo.exists:
            upgs = (
                (
                    UpgradeId.ZERGMELEEWEAPONSLEVEL1,
                    UpgradeId.ZERGGROUNDARMORSLEVEL1,
                    UpgradeId.ZERGMELEEWEAPONSLEVEL2,
                    UpgradeId.ZERGGROUNDARMORSLEVEL2,
                )
                if tech_target == TechTarget.LING_BANE
                else (
                    UpgradeId.ZERGMISSILEWEAPONSLEVEL1,
                    UpgradeId.ZERGGROUNDARMORSLEVEL1,
                    UpgradeId.ZERGMISSILEWEAPONSLEVEL2,
                    UpgradeId.ZERGGROUNDARMORSLEVEL2,
                )
            )
            for upg in upgs:
                if bot.already_pending_upgrade(upg) == 0 and bot.can_afford(upg):
                    evo.first.research(upg)
                    break

    def _train_queens(
        self,
        bot: Any,
        posture: Posture,
        UnitTypeId: Any,
        reserved_minerals: int = 0,
        reserved_vespene: int = 0,
    ) -> None:
        if not bot.structures(UnitTypeId.SPAWNINGPOOL).ready.exists:
            return
        target_queens = min(8, bot.townhalls.amount + (2 if posture == Posture.DEFEND else 1))
        total_queens = bot.units(UnitTypeId.QUEEN).amount + bot.already_pending(UnitTypeId.QUEEN)
        if total_queens >= target_queens:
            return
        if (
            0 < reserved_minerals < 300
            and bot.minerals >= reserved_minerals
            and bot.vespene >= reserved_vespene
            and (int(bot.minerals) - int(reserved_minerals)) < 150
        ):
            return
        if total_queens >= bot.townhalls.amount and (int(bot.minerals) - int(reserved_minerals)) < 150:
            return
        for th in bot.townhalls.ready.idle:
            if bot.can_afford(UnitTypeId.QUEEN):
                th.train(UnitTypeId.QUEEN)
                break

    def _compute_reservation(
        self,
        bot: Any,
        posture: Posture,
        tech_target: TechTarget,
        unit_mix: tuple[float, float, float, float],
        UnitTypeId: Any,
        target_bases: int = 2,
    ) -> tuple[int, int]:
        """Surgical reservation: Overlords (100m), 2nd/3rd Hatch (300m), and active tech prerequisites."""
        # 1. Supply headroom (Overlord: 100m)
        if self._overlord_needed(bot, UnitTypeId) and bot.larva.exists:
            return (100, 0)

        if posture == Posture.DEFEND:
            return (0, 0)

        # 2. Hatchery reservation (2nd Hatch at 16+ supply; 3rd+ Hatch once 2 bases ready & 24+ workers)
        desired_bases = max(1, min(6, int(target_bases)))
        total_hatches = bot.townhalls.ready.amount + bot.already_pending(UnitTypeId.HATCHERY)
        if (
            bot.supply_used >= 16
            and total_hatches < min(2, desired_bases)
            and (float(bot.time) - self._last_expand_time) >= 12.0
        ):
            return (300, 0)
        if (
            bot.townhalls.ready.amount >= 2
            and bot.workers.amount >= 24
            and total_hatches < desired_bases
            and (float(bot.time) - self._last_expand_time) >= 15.0
        ):
            return (300, 0)

        if tech_target == TechTarget.ECONOMY_QUEEN:
            return (0, 0)

        ling_f, roach_f, hydra_f, air_f = unit_mix
        pool_ready = bot.structures(UnitTypeId.SPAWNINGPOOL).ready.exists
        lair_ready = bot.structures({UnitTypeId.LAIR, UnitTypeId.HIVE}).ready.exists
        want_rw = roach_f >= 0.18 or tech_target == TechTarget.ROACH_RAVAGER
        want_bn = ling_f >= 0.38 or tech_target == TechTarget.LING_BANE
        want_hydra = hydra_f >= 0.12 or tech_target == TechTarget.ROACH_HYDRA
        want_spire = air_f >= 0.15 or tech_target == TechTarget.SPIRE

        # 3. Tier-2 tech structures once Lair is ready (zero impact on early ZvZ)
        if (
            lair_ready
            and want_hydra
            and not bot.structures(UnitTypeId.HYDRALISKDEN).exists
            and not bot.already_pending(UnitTypeId.HYDRALISKDEN)
        ):
            return (100, 100)

        if (
            lair_ready
            and want_spire
            and not bot.structures({UnitTypeId.SPIRE, UnitTypeId.GREATERSPIRE}).exists
            and not bot.already_pending(UnitTypeId.SPIRE)
        ):
            return (200, 200)

        # 4. Tier-1.5 tech reservation on 2+ ready bases (eliminates 145s RW / 30s BN starvation)
        if pool_ready and bot.townhalls.ready.amount >= 2:
            if (
                want_rw
                and not bot.structures(UnitTypeId.ROACHWARREN).exists
                and not bot.already_pending(UnitTypeId.ROACHWARREN)
            ):
                return (150, 0)
            if (
                want_bn
                and not bot.structures(UnitTypeId.BANELINGNEST).exists
                and not bot.already_pending(UnitTypeId.BANELINGNEST)
            ):
                return (100, 50)

        # 5. Lair reservation when policy explicitly requests Hydra/Air
        has_lair = (
            bot.structures({UnitTypeId.LAIR, UnitTypeId.HIVE}).exists
            or bot.already_pending(UnitTypeId.LAIR) > 0
        )
        if (
            not has_lair
            and (want_hydra or want_spire)
            and bot.gas_buildings.exists
            and bot.townhalls.ready.amount >= 2
        ):
            return (150, 100)

        return (0, 0)

    def _spend_larva(
        self,
        bot: Any,
        posture: Posture,
        unit_mix: tuple[float, float, float, float],
        UnitTypeId: Any,
        drone_ratio: float = 0.5,
        reserved_minerals: int = 0,
        reserved_vespene: int = 0,
    ) -> None:
        if not bot.larva.exists:
            return

        pool_ready = bot.structures(UnitTypeId.SPAWNINGPOOL).ready.exists
        rw_ready = bot.structures(UnitTypeId.ROACHWARREN).ready.exists
        hd_ready = bot.structures(UnitTypeId.HYDRALISKDEN).ready.exists
        spire_ready = bot.structures({UnitTypeId.SPIRE, UnitTypeId.GREATERSPIRE}).ready.exists
        worker_cap = 75
        effective_dr = 0.0 if posture == Posture.DEFEND else max(0.0, min(1.0, float(drone_ratio)))
        if posture == Posture.DEFEND:
            self._drone_budget = 0.0

        # Live army counts for continuous unit_mix deficit-matching [ling, roach, hydra, air]
        cnt_ling = (
            bot.units(UnitTypeId.ZERGLING).amount * 0.5
            + bot.units(UnitTypeId.BANELING).amount
        )
        cnt_roach = bot.units(UnitTypeId.ROACH).amount + bot.units(UnitTypeId.RAVAGER).amount
        cnt_hydra = bot.units(UnitTypeId.HYDRALISK).amount + bot.units(UnitTypeId.LURKERMP).amount
        cnt_air = bot.units(UnitTypeId.CORRUPTOR).amount + bot.units(UnitTypeId.MUTALISK).amount
        counts = [float(cnt_ling), float(cnt_roach), float(cnt_hydra), float(cnt_air)]
        # (UnitTypeId, tech_ready, min_cost, gas_cost)
        unit_specs = (
            (UnitTypeId.ZERGLING, pool_ready, 50, 0),
            (UnitTypeId.ROACH, rw_ready, 75, 25),
            (UnitTypeId.HYDRALISK, hd_ready, 100, 50),
            (UnitTypeId.MUTALISK, spire_ready, 100, 100),
        )

        avail_m = max(0, int(bot.minerals) - int(reserved_minerals))
        avail_g = max(0, int(bot.vespene) - int(reserved_vespene))
        larva_list = list(bot.larva)
        for larva in larva_list:
            if bot.supply_left < 2:
                break

            # 4 safety Zerglings on Pool completion (opening survival invariant)
            if (
                pool_ready
                and bot.time < 220.0
                and bot.units(UnitTypeId.ZERGLING).amount
                + bot.already_pending(UnitTypeId.ZERGLING) * 2
                < 4
                and bot.can_afford(UnitTypeId.ZERGLING)
            ):
                larva.train(UnitTypeId.ZERGLING)
                avail_m = max(0, avail_m - 50)
                continue

            # Model-driven continuous drone vs. army split via zero-drift Bresenham accumulator
            can_drone = bot.workers.amount + bot.already_pending(UnitTypeId.DRONE) < worker_cap
            if can_drone and effective_dr > 0.0 and self._drone_budget >= 0.0:
                if avail_m >= 50 and bot.can_afford(UnitTypeId.DRONE):
                    larva.train(UnitTypeId.DRONE)
                    avail_m -= 50
                    self._drone_budget = max(-1.0, self._drone_budget - (1.0 - effective_dr))
                    continue
                break

            # Model-driven continuous unit_mix deficit-matching (zero TechTarget if/elif trees)
            total_army = max(1.0, sum(counts))
            candidates = [
                (unit_mix[i] - counts[i] / total_army, i, utype, m_cost, g_cost)
                for i, (utype, ready, m_cost, g_cost) in enumerate(unit_specs)
                if ready and avail_g >= g_cost
            ]
            candidates.sort(reverse=True)

            trained_army = False
            for deficit, idx_u, utype, m_cost, g_cost in candidates:
                if avail_m >= m_cost and avail_g >= g_cost and bot.can_afford(utype):
                    larva.train(utype)
                    avail_m -= m_cost
                    avail_g -= g_cost
                    counts[idx_u] += 1.0
                    trained_army = True
                    break
                # Save minerals for a ready gas unit with positive deficit when we have gas for it
                if idx_u > 0 and deficit > 0.05 and not (posture == Posture.DEFEND and total_army < 6.0):
                    break

            if trained_army:
                self._drone_budget = min(1.0, self._drone_budget + effective_dr)
                continue

            if not pool_ready and can_drone and avail_m >= 50 and bot.can_afford(UnitTypeId.DRONE):
                larva.train(UnitTypeId.DRONE)
                avail_m -= 50
