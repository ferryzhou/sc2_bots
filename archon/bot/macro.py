"""Macro executor: strictly carries out Plan using ares-sc2 macro behaviors.

Never reads enemy combat state directly or invents ad-hoc lockdowns — all
strategic decisions come from bot/strategy.py (Plan).
"""

from ares.behaviors.macro import (
    AutoSupply,
    BuildStructure,
    BuildWorkers,
    ExpansionController,
    GasBuildingController,
    MacroPlan,
    Mining,
    ProductionController,
    SpawnController,
    UpgradeController,
)
from sc2.ids.ability_id import AbilityId
from sc2.ids.buff_id import BuffId
from sc2.ids.unit_typeid import UnitTypeId as UnitID

from bot.types import Plan, Posture


class MacroExecutor:
    """Executes economy, supply, production, tech, upgrades, and chrono from Plan."""

    async def step(self, bot, plan: Plan, *, opening_complete: bool) -> None:
        # L014: Throttle gas mining when vespene is heavily banked so Probes mine minerals for army
        workers_per_gas = 2 if bot.vespene >= 800 else 3
        bot.register_behavior(Mining(workers_per_gas=workers_per_gas))

        # Chrono Boost every idle Nexus energy pool
        self._apply_chrono(bot, plan)

        # Keep Warpgates morphing once researched, and merge High Templar pairs into Archons (L014)
        self._morph_warpgates(bot)
        self._morph_archons(bot)

        if not opening_complete and plan.posture == Posture.OPENING:
            # Let ares build runner drive the opening; only assist supply & worker safety
            return

        macro = MacroPlan()

        # 1. Supply — proactive buffer scaling with production count
        prod_count = (
            bot.structures({UnitID.GATEWAY, UnitID.WARPGATE, UnitID.ROBOTICSFACILITY, UnitID.STARGATE}).ready.amount
        )
        supply_buf = max(6, min(18, 4 + prod_count))
        if bot.supply_cap < 200 and bot.supply_left <= supply_buf:
            macro.add(
                AutoSupply(
                    base_location=bot.start_location,
                    return_true_if_supply_required=False,
                )
            )

        # 2. Workers — continuous Probe production up to Plan.target_workers
        macro.add(BuildWorkers(to_count=plan.target_workers))

        # 3. Expansions — reserve minerals when Plan calls for expanding,
        # but never take a 4th/5th Nexus while starved on Gateways (L018: Slenderina 5-Nexus/4-Gate).
        gates = (
            bot.structures({UnitID.GATEWAY, UnitID.WARPGATE}).amount
            + int(bot.already_pending(UnitID.GATEWAY))
        )
        cur_bases = bot.townhalls.amount + int(bot.already_pending(UnitID.NEXUS))
        gates_ready_for_expand = (
            cur_bases < 3
            or (cur_bases == 3 and (gates >= 6 or bot.minerals >= 700))
            or (cur_bases >= 4 and (gates >= 9 or bot.minerals >= 900))
        )
        if plan.allow_expand and cur_bases < plan.target_bases and gates_ready_for_expand:
            macro.add(ExpansionController(to_count=plan.target_bases, can_afford_check=False))

        # 4. Gas assimilators — cap at 6 and pause new Assimilators when vespene >= 700 (L014)
        if not plan.freeze_gas_and_tech and bot.workers.amount >= 20 and bot.vespene < 700:
            max_gas = min(bot.townhalls.amount * 2, 6)
            macro.add(GasBuildingController(to_count=max_gas, max_pending=2))

        # 5. Essential defense & core unlock (CyberCore + Shield Batteries)
        base_loc = bot.start_location
        if not bot.structures(UnitID.CYBERNETICSCORE) and not bot.already_pending(UnitID.CYBERNETICSCORE):
            if bot.structures({UnitID.GATEWAY, UnitID.WARPGATE}).ready:
                macro.add(BuildStructure(base_location=base_loc, structure_id=UnitID.CYBERNETICSCORE))

        battery_target = max(
            plan.shield_batteries_target,
            1 if (plan.want_shield_battery_at_nat and bot.townhalls.amount >= 2) else 0,
        )
        if battery_target > 0 and bot.structures(UnitID.CYBERNETICSCORE).ready:
            battery_loc = bot.mediator.get_own_nat if bot.townhalls.amount >= 2 else None
            if battery_loc is None:
                battery_loc = bot.main_base_ramp.top_center.towards(bot.start_location, 3.0)
            # L013/L017: Count ALL Shield Batteries globally (<=3) and use base_location=base_loc
            # with closest_to=battery_loc so ares finds a powered Pylon grid near the ramp/natural.
            existing_batteries = (
                bot.structures(UnitID.SHIELDBATTERY).amount
                + int(bot.already_pending(UnitID.SHIELDBATTERY))
            )
            if existing_batteries < min(3, battery_target):
                macro.add(
                    BuildStructure(
                        base_location=base_loc,
                        structure_id=UnitID.SHIELDBATTERY,
                        closest_to=battery_loc,
                    )
                )

        # 6. Direct observer + priority Colossus training BEFORE SpawnController so Warp Gates
        # never drain minerals below 300m when RoboticsBay is ready (L010 / L013 / L023).
        self._train_observers(bot, plan)
        saving_for_colossus = self._train_priority_colossi(bot, plan)

        saving_for_nat = plan.allow_expand and bot.townhalls.amount < 2 and bot.minerals < 420
        if not saving_for_nat and not saving_for_colossus and plan.composition:
            # L022: SpawnController breaks out of its loop on the first unaffordable unit!
            # Always use deterministic priority (HT last) and demote currently-unaffordable
            # units when we have >=150 minerals so idle Warp Gates never deadlock waiting on gas.
            base_order = (
                UnitID.COLOSSUS,
                UnitID.IMMORTAL,
                UnitID.TEMPEST,
                UnitID.CARRIER,
                UnitID.VOIDRAY,
                UnitID.STALKER,
                UnitID.ZEALOT,
                UnitID.HIGHTEMPLAR,
            )

            def _spawn_sort_key(u: UnitID) -> tuple[int, int]:
                idx = base_order.index(u) if u in base_order else len(base_order)
                can_aff = bot.can_afford(u)
                # Demote unaffordable units when we have minerals to spend on Warp Gates
                demote = 1 if (not can_aff and bot.minerals >= 150) else 0
                return (demote, idx)

            ordered_units = sorted(plan.composition.keys(), key=_spawn_sort_key)
            spawn_comp = {
                u: {"proportion": plan.composition[u], "priority": i}
                for i, u in enumerate(ordered_units)
            }
            macro.add(
                SpawnController(
                    army_composition_dict=spawn_comp,
                    freeflow_mode=bot.minerals >= 600,
                )
            )

        # 7. Production scaling (Robo, Stargate, Gateways) — L013, L015 & L018 fix:
        # Scale Gateways 5-8 at >=175m (never starve at 4 Gates on 4-5 bases); Gates 9+ at >=250m.
        if plan.target_robos > 0:
            robos = bot.structures(UnitID.ROBOTICSFACILITY).amount + int(bot.already_pending(UnitID.ROBOTICSFACILITY))
            if robos < plan.target_robos and bot.structures(UnitID.CYBERNETICSCORE).ready:
                macro.add(BuildStructure(base_location=base_loc, structure_id=UnitID.ROBOTICSFACILITY))

        if plan.target_stargates > 0:
            sgs = bot.structures(UnitID.STARGATE).amount + int(bot.already_pending(UnitID.STARGATE))
            if sgs < plan.target_stargates and bot.structures(UnitID.CYBERNETICSCORE).ready:
                macro.add(BuildStructure(base_location=base_loc, structure_id=UnitID.STARGATE))

        pending_gates = int(bot.already_pending(UnitID.GATEWAY))
        min_for_gate = 150 if (plan.freeze_gas_and_tech or gates < 4) else (175 if gates < 8 else 250)
        if gates < plan.target_gateways and not saving_for_nat and not saving_for_colossus and pending_gates < 2:
            if bot.minerals >= min_for_gate:
                macro.add(BuildStructure(base_location=base_loc, structure_id=UnitID.GATEWAY))

        # 8. Secondary tech & upgrades (only after army & core production are funded)
        if (
            plan.want_twilight
            and not plan.freeze_gas_and_tech
            and not bot.structures(UnitID.TWILIGHTCOUNCIL)
            and not bot.already_pending(UnitID.TWILIGHTCOUNCIL)
        ):
            if bot.structures(UnitID.CYBERNETICSCORE).ready:
                macro.add(BuildStructure(base_location=base_loc, structure_id=UnitID.TWILIGHTCOUNCIL))

        if (
            plan.want_templar_archive
            and not plan.freeze_gas_and_tech
            and not bot.structures(UnitID.TEMPLARARCHIVE)
            and not bot.already_pending(UnitID.TEMPLARARCHIVE)
        ):
            if bot.structures(UnitID.TWILIGHTCOUNCIL).ready:
                macro.add(BuildStructure(base_location=base_loc, structure_id=UnitID.TEMPLARARCHIVE))

        if (
            plan.want_robo_bay
            and not plan.freeze_gas_and_tech
            and not bot.structures(UnitID.ROBOTICSBAY)
            and not bot.already_pending(UnitID.ROBOTICSBAY)
        ):
            if bot.structures(UnitID.ROBOTICSFACILITY).ready:
                macro.add(BuildStructure(base_location=base_loc, structure_id=UnitID.ROBOTICSBAY))

        if (
            plan.want_fleet_beacon
            and not plan.freeze_gas_and_tech
            and not bot.structures(UnitID.FLEETBEACON)
            and not bot.already_pending(UnitID.FLEETBEACON)
        ):
            if bot.structures(UnitID.STARGATE).ready:
                macro.add(BuildStructure(base_location=base_loc, structure_id=UnitID.FLEETBEACON))

        if plan.target_forges > 0 and not plan.freeze_gas_and_tech:
            forges = bot.structures(UnitID.FORGE).amount + int(bot.already_pending(UnitID.FORGE))
            if forges < plan.target_forges:
                macro.add(BuildStructure(base_location=base_loc, structure_id=UnitID.FORGE))

        if plan.upgrades:
            macro.add(
                UpgradeController(
                    list(plan.upgrades),
                    base_location=base_loc,
                    auto_tech_up_enabled=False,
                )
            )

        bot.register_behavior(macro)

    def _morph_archons(self, bot) -> None:
        hts = [
            u
            for u in bot.units(UnitID.HIGHTEMPLAR).ready
            if not u.is_using_ability({AbilityId.MORPH_ARCHON, AbilityId.ARCHON_WARP_TARGET})
        ]
        if len(hts) < 2:
            return
        # MORPH_ARCHON is in python-sc2's COMBINEABLE_ABILITIES: issuing it with no
        # target on paired High Templars combines their tags into one multi-unit
        # ActionRawUnitCommand so SC2 merges them into Archons.
        pair_count = (len(hts) // 2) * 2
        for ht in hts[:pair_count]:
            ht(AbilityId.MORPH_ARCHON)

    def _train_observers(self, bot, plan: Plan) -> None:
        if plan.want_observers <= 0:
            return
        obs_count = bot.units(UnitID.OBSERVER).amount + int(bot.already_pending(UnitID.OBSERVER))
        if obs_count >= plan.want_observers:
            return
        # L007: When prioritizing heavy Immortals (e.g. Mass Roach) and 1 Observer is already out,
        # never queue a 2nd Observer ahead of Immortals unless want_observers >= 2 (cloak/lurker).
        if obs_count >= 1 and plan.want_observers <= 1:
            return
        for robo in bot.structures(UnitID.ROBOTICSFACILITY).ready.idle:
            if bot.can_afford(UnitID.OBSERVER) and bot.supply_left >= 1:
                robo.train(UnitID.OBSERVER)
                break

    def _train_priority_colossi(self, bot, plan: Plan) -> bool:
        """Train Colossi directly from idle Robos and briefly reserve minerals when close (L023).

        Returns True when we should hold Warp Gate / optional Gateway spending for ~2s
        so minerals can tick from 150 -> 300 to start a needed Colossus.
        """
        colossus_weight = plan.composition.get(UnitID.COLOSSUS, 0.0)
        if colossus_weight <= 0.0 or not bot.structures(UnitID.ROBOTICSBAY).ready:
            return False
        if bot.supply_left < 6:
            return False
        idle_robos = list(bot.structures(UnitID.ROBOTICSFACILITY).ready.idle)
        if not idle_robos:
            return False

        colossi = bot.units(UnitID.COLOSSUS).amount + int(bot.already_pending(UnitID.COLOSSUS))
        army_cnt = max(16, bot.units.not_structure.amount - bot.workers.amount)
        target_colossi = max(3, min(6, int(round(colossus_weight * army_cnt)) + 1))
        if colossi >= target_colossi:
            return False

        robo = idle_robos[0]
        if bot.can_afford(UnitID.COLOSSUS):
            robo.train(UnitID.COLOSSUS)
            return False
        # Only pause Warp Gates briefly when gas is already near 200 and minerals are mid-way to 300
        return bot.vespene >= 140 and 150 <= bot.minerals < 425

    def _morph_warpgates(self, bot) -> None:
        from sc2.ids.upgrade_id import UpgradeId

        if bot.already_pending_upgrade(UpgradeId.WARPGATERESEARCH) < 1.0:
            return
        for gate in bot.structures(UnitID.GATEWAY).ready.idle:
            gate(AbilityId.MORPH_WARPGATE)

    def _apply_chrono(self, bot, plan: Plan) -> None:
        nexuses = [n for n in bot.townhalls.ready if n.energy >= 50]
        if not nexuses:
            return
        # Priority: key tech upgrades -> Stargate/FleetBeacon (during SkyToss) or Robo -> Nexus probes
        if plan.want_fleet_beacon:
            chrono_order = (
                UnitID.CYBERNETICSCORE,
                UnitID.FLEETBEACON,
                UnitID.STARGATE,
                UnitID.TWILIGHTCOUNCIL,
                UnitID.FORGE,
                UnitID.ROBOTICSFACILITY,
            )
        else:
            chrono_order = (
                UnitID.CYBERNETICSCORE,
                UnitID.TWILIGHTCOUNCIL,
                UnitID.ROBOTICSBAY,
                UnitID.FLEETBEACON,
                UnitID.FORGE,
                UnitID.ROBOTICSFACILITY,
                UnitID.STARGATE,
            )
        targets = []
        for s_type in chrono_order:
            for s in bot.structures(s_type).ready:
                if not s.is_idle and not s.has_buff(BuffId.CHRONOBOOSTENERGYCOST):
                    targets.append(s)
        for n in bot.townhalls.ready:
            if not n.is_idle and not n.has_buff(BuffId.CHRONOBOOSTENERGYCOST):
                targets.append(n)
        for nexus, tgt in zip(nexuses, targets):
            nexus(AbilityId.EFFECT_CHRONOBOOSTENERGYCOST, tgt)
