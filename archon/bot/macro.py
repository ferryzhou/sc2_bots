"""Macro executor: strictly carries out Plan via unified ProductionAllocator.

Never reads enemy combat state directly or invents ad-hoc lockdowns — all
strategic decisions come from bot/strategy.py (Plan), and all resource
arbitration comes from bot/allocator.py (ProductionAllocator).
"""

from ares.behaviors.macro import (
    AutoSupply,
    BuildStructure,
    BuildWorkers,
    ExpansionController,
    GasBuildingController,
    MacroPlan,
    Mining,
    SpawnController,
    UpgradeController,
)
from sc2.dicts.unit_research_abilities import RESEARCH_INFO
from sc2.dicts.upgrade_researched_from import UPGRADE_RESEARCHED_FROM
from sc2.ids.ability_id import AbilityId
from sc2.ids.buff_id import BuffId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.ids.upgrade_id import UpgradeId

from bot.allocator import ProductionState, UNIT_TECH_REQ, allocate_production
from bot.types import Plan, Posture

# Exact LotV (minerals, vespene) upgrade costs for unified ProductionAllocator budgeting (L107)
UPGRADE_COSTS: dict[UpgradeId, tuple[int, int]] = {
    UpgradeId.WARPGATERESEARCH: (50, 50),
    UpgradeId.BLINKTECH: (150, 150),
    UpgradeId.CHARGE: (100, 100),
    UpgradeId.EXTENDEDTHERMALLANCE: (150, 150),
    UpgradeId.PSISTORMTECH: (200, 200),
    UpgradeId.PROTOSSGROUNDWEAPONSLEVEL1: (100, 100),
    UpgradeId.PROTOSSGROUNDWEAPONSLEVEL2: (150, 150),
    UpgradeId.PROTOSSGROUNDWEAPONSLEVEL3: (200, 200),
    UpgradeId.PROTOSSGROUNDARMORSLEVEL1: (100, 100),
    UpgradeId.PROTOSSGROUNDARMORSLEVEL2: (150, 150),
    UpgradeId.PROTOSSGROUNDARMORSLEVEL3: (200, 200),
    UpgradeId.PROTOSSSHIELDSLEVEL1: (150, 150),
    UpgradeId.PROTOSSSHIELDSLEVEL2: (225, 225),
    UpgradeId.PROTOSSSHIELDSLEVEL3: (300, 300),
    UpgradeId.PROTOSSAIRWEAPONSLEVEL1: (100, 100),
    UpgradeId.PROTOSSAIRWEAPONSLEVEL2: (175, 175),
    UpgradeId.PROTOSSAIRWEAPONSLEVEL3: (250, 250),
    UpgradeId.PROTOSSAIRARMORSLEVEL1: (150, 150),
    UpgradeId.PROTOSSAIRARMORSLEVEL2: (225, 225),
    UpgradeId.PROTOSSAIRARMORSLEVEL3: (300, 300),
}


def find_next_priority_upgrades(
    bot, upgrades: tuple[UpgradeId, ...]
) -> list[tuple[UpgradeId, object, tuple[int, int]]]:
    """L107: Return at most 1 highest-priority researchable upgrade per idle powered upgrade building.

    Strictly preserves Plan.upgrades priority per building so a cheaper lower-priority upgrade
    (e.g. Charge 100/100) can NEVER hijack an idle TwilightCouncil ahead of Blink (150/150),
    while distinct idle buildings (e.g. Twilight + Forge, or 2 Forges) can research in parallel.
    """
    idle_by_type: dict[UnitID, list] = {}
    selected: list[tuple[UpgradeId, object, tuple[int, int]]] = []
    for u in upgrades:
        if u == UpgradeId.WARPGATERESEARCH:
            continue
        if bot.already_pending_upgrade(u) > 0:
            continue
        b_type = UPGRADE_RESEARCHED_FROM.get(u)
        if b_type is None:
            continue
        info = RESEARCH_INFO.get(b_type, {}).get(u)
        if not info:
            continue
        if b_type not in idle_by_type:
            idle_by_type[b_type] = [s for s in bot.structures(b_type).ready.idle if getattr(s, "is_powered", True)]
        pool = idle_by_type[b_type]
        if not pool:
            continue
        ability = info["ability"]
        match_idx = next((idx for idx, b in enumerate(pool) if ability in getattr(b, "abilities", ())), None)
        if match_idx is None:
            continue
        building = pool.pop(match_idx)
        cost = UPGRADE_COSTS.get(u)
        if cost is None and hasattr(bot, "calculate_cost"):
            c = bot.calculate_cost(u)
            cost = (int(c.minerals), int(c.vespene))
        selected.append((u, building, cost or (150, 150)))
    return selected


class MacroExecutor:
    """Executes economy, supply, production, tech, upgrades, and chrono from Plan."""

    async def step(self, bot, plan: Plan, *, opening_complete: bool) -> None:
        # v2.5: Dynamically rebalance gas probes onto minerals when floating gas & starving minerals
        from bot.allocator import compute_workers_per_gas

        workers_per_gas = compute_workers_per_gas(bot.minerals, bot.vespene, plan.freeze_gas_and_tech)
        bot.register_behavior(Mining(workers_per_gas=workers_per_gas))

        # Chrono Boost every idle Nexus energy pool
        self._apply_chrono(bot, plan)

        # Keep Warpgates morphing once researched, and merge High Templar pairs into Archons (L014)
        self._morph_warpgates(bot)
        self._morph_archons(bot)

        if not opening_complete and plan.posture == Posture.OPENING:
            # Let ares build runner drive the opening; only assist supply & worker safety
            return

        priority_upgrades = find_next_priority_upgrades(bot, plan.upgrades) if plan.upgrades else []
        next_up_cost = priority_upgrades[0][2] if priority_upgrades else None
        state = self._build_production_state(bot, plan, next_upgrade_cost=next_up_cost)
        decision = allocate_production(state, plan)

        # Execute Tier 0/1 direct tech-facility training (Observer, Robo, Stargate) on powered structures
        idle_robos = [r for r in bot.structures(UnitID.ROBOTICSFACILITY).ready.idle if r.is_powered]
        if decision.train_observer and idle_robos:
            idle_robos.pop(0).train(UnitID.OBSERVER)
        for unit_id, robo in zip(decision.train_robo, idle_robos):
            robo.train(unit_id)

        idle_sgs = [s for s in bot.structures(UnitID.STARGATE).ready.idle if s.is_powered]
        for unit_id, sg in zip(decision.train_stargate, idle_sgs):
            sg.train(unit_id)

        # Tier 2d (L107): Directly start the top-priority upgrade budgeted by ProductionAllocator
        # BEFORE WarpGate/Gateway spawning so Stalker/Zealot warps cannot starve Blink/ETL/+1/+2.
        if decision.allow_upgrade_priority and priority_upgrades:
            top_up, top_b, _ = priority_upgrades[0]
            if bot.can_afford(top_up):
                top_b.research(top_up)
                priority_upgrades = priority_upgrades[1:]

        # L089: Ensure 1 Sentry once CyberCore is ready (t>=150s, not gas-frozen, >=2 bases or t>=200s)
        # for Guardian Shield + unlimited free Hallucination Phoenix active scouting (P1 base_mae/army_vis).
        sentries_total = bot.units(UnitID.SENTRY).amount + int(bot.already_pending(UnitID.SENTRY))
        want_scout_sentry = (
            bot.time >= 150.0
            and not plan.freeze_gas_and_tech
            and sentries_total == 0
            and bool(bot.structures(UnitID.CYBERNETICSCORE).ready)
            and (bot.townhalls.amount >= 2 or bot.time >= 200.0)
            and bot.minerals >= 50
            and bot.vespene >= 100
            and bot.supply_left >= 2
        )
        # L086: Directly train on idle powered non-Warpgate Gateways (just like Robo/Stargate) so
        # early-game rush defense (12-Pool, proxy Zealot/Rax) can never stall behind SpawnController.
        remaining_gw_trains = list(decision.train_gateway)
        if want_scout_sentry and remaining_gw_trains and UnitID.SENTRY not in remaining_gw_trains:
            remaining_gw_trains[0] = UnitID.SENTRY
        idle_plain_gates = [g for g in bot.structures(UnitID.GATEWAY).ready.idle if g.is_powered]
        while remaining_gw_trains and idle_plain_gates:
            u = remaining_gw_trains[0]
            if bot.can_afford(u):
                idle_plain_gates.pop(0).train(u)
                remaining_gw_trains.pop(0)
            else:
                break

        macro = MacroPlan()
        base_loc = bot.start_location

        # 1. Supply — proactive buffer scaling with production count (Tier 0)
        if state.want_supply:
            macro.add(
                AutoSupply(
                    base_location=base_loc,
                    return_true_if_supply_required=False,
                )
            )

        def _add_gateway_spawns() -> None:
            ordered_counts: dict[UnitID, int] = {}
            for u in remaining_gw_trains:
                ordered_counts[u] = ordered_counts.get(u, 0) + 1
            for u, cnt in ordered_counts.items():
                macro.add(
                    SpawnController(
                        army_composition_dict={u: {"proportion": 1.0, "priority": 0}},
                        freeflow_mode=True,
                        maximum=cnt,
                    )
                )

        # 2. Urgent CyberneticsCore rebuild if sniped (Tier 0)
        if decision.allow_cyber_rebuild:
            macro.add(BuildStructure(base_location=base_loc, structure_id=UnitID.CYBERNETICSCORE))

        # 2b. Survival-priority combat units BEFORE workers/extra buildings during critical shortage
        if decision.prioritize_gateway_spawn and decision.train_gateway:
            _add_gateway_spawns()

        # 3. Workers — coordinated with unified budget so probes never steal reserved tech/defense minerals
        if decision.allow_workers:
            macro.add(BuildWorkers(to_count=plan.target_workers))

        # 4. Expansions — gated by unified income-capacity allocator (L018)
        if decision.allow_expand and state.total_bases < plan.target_bases:
            macro.add(ExpansionController(to_count=plan.target_bases, can_afford_check=False))

        # 5. Planned production infrastructure & Tier-3 FleetBeacon BEFORE normal Gateway spawning
        if (
            plan.want_fleet_beacon
            and not bot.structures(UnitID.FLEETBEACON)
            and not bot.already_pending(UnitID.FLEETBEACON)
            and bot.structures(UnitID.STARGATE).ready
        ):
            macro.add(BuildStructure(base_location=base_loc, structure_id=UnitID.FLEETBEACON))

        if decision.allow_stargate_build:
            macro.add(BuildStructure(base_location=base_loc, structure_id=UnitID.STARGATE))

        if decision.allow_robo_build:
            macro.add(BuildStructure(base_location=base_loc, structure_id=UnitID.ROBOTICSFACILITY))

        if decision.allow_gateway_build:
            macro.add(BuildStructure(base_location=base_loc, structure_id=UnitID.GATEWAY))

        # 6. Gas assimilators — mineral-first pacing (L033) so early 3rd/4th gas never starves minerals
        from bot.allocator import compute_target_gas_buildings

        max_gas = compute_target_gas_buildings(
            workers=bot.workers.amount,
            townhalls=bot.townhalls.amount,
            vespene=bot.vespene,
            freeze_gas=plan.freeze_gas_and_tech,
        )
        if max_gas > 0:
            macro.add(GasBuildingController(to_count=max_gas, max_pending=1 if bot.workers.amount < 36 else 2))

        # 7. Shield Batteries at natural / 3rd / choke (gated by unified allocator so #2/#3 never starve initial units)
        if decision.allow_shield_battery:
            existing_bats = list(bot.structures(UnitID.SHIELDBATTERY))
            nat = bot.mediator.get_own_nat if bot.townhalls.amount >= 2 else None
            battery_loc = nat
            # L074: On 3+ bases, once Natural has a Battery, place Battery #2 at our 3rd Nexus for Overcharge
            if nat is not None and any(b.distance_to(nat) <= 12.0 for b in existing_bats) and bot.townhalls.amount >= 3:
                other_ths = sorted(
                    [th.position for th in bot.townhalls if th.position.distance_to(bot.start_location) > 6.0 and th.position.distance_to(nat) > 6.0],
                    key=lambda p: p.distance_to(bot.start_location),
                )
                uncovered = next((p for p in other_ths if not any(b.distance_to(p) <= 12.0 for b in existing_bats)), None)
                if uncovered is not None:
                    battery_loc = uncovered
            if battery_loc is None:
                battery_loc = bot.main_base_ramp.top_center.towards(bot.start_location, 3.0)
            macro.add(
                BuildStructure(
                    base_location=battery_loc if (battery_loc != nat and bot.townhalls.amount >= 3) else base_loc,
                    structure_id=UnitID.SHIELDBATTERY,
                    closest_to=battery_loc,
                )
            )

        # 7b. Mineral-line Photon Cannons vs Cloak/Banshee/DT (L057): 1 Cannon per Nexus (up to 3)
        # gives permanent 11-tile anti-air detection across all mineral lines at 0 gas & 0 Robo time.
        if (
            plan.want_mineral_line_cannons
            and bot.structures(UnitID.FORGE).ready
            and bot.already_pending(UnitID.PHOTONCANNON) == 0
            and bot.minerals >= 250
        ):
            existing_cannons = bot.structures(UnitID.PHOTONCANNON)
            if existing_cannons.amount < min(3, bot.townhalls.ready.amount):
                for th in list(bot.townhalls.ready)[:3]:
                    if not any(c.distance_to(th.position) <= 11.0 for c in existing_cannons):
                        macro.add(
                            BuildStructure(
                                base_location=th.position,
                                structure_id=UnitID.PHOTONCANNON,
                                closest_to=th.position,
                            )
                        )
                        break

        # 8. Warpgate Research (Tier-0 tech unlock: always start at 02:07 regardless of reservations)
        if (
            plan.upgrades
            and bot.already_pending_upgrade(plan.upgrades[0]) == 0
            and bot.minerals >= 50
            and bot.vespene >= 50
        ):
            macro.add(
                UpgradeController(
                    [plan.upgrades[0]],
                    base_location=base_loc,
                    auto_tech_up_enabled=False,
                )
            )

        def _add_secondary_tech() -> None:
            has_rb = bool(bot.structures(UnitID.ROBOTICSBAY)) or bool(bot.already_pending(UnitID.ROBOTICSBAY))
            has_ta = bool(bot.structures(UnitID.TEMPLARARCHIVE)) or bool(bot.already_pending(UnitID.TEMPLARARCHIVE))
            has_sg = bool(bot.structures(UnitID.STARGATE)) or bool(bot.already_pending(UnitID.STARGATE))
            active_branches = int(has_rb) + int(has_ta) + int(has_sg)

            if (
                plan.want_twilight
                and not bot.structures(UnitID.TWILIGHTCOUNCIL)
                and not bot.already_pending(UnitID.TWILIGHTCOUNCIL)
                and bot.structures(UnitID.CYBERNETICSCORE).ready
            ):
                macro.add(BuildStructure(base_location=base_loc, structure_id=UnitID.TWILIGHTCOUNCIL))

            if (
                plan.want_templar_archive
                and not has_ta
                and active_branches < 2
                and bot.structures(UnitID.TWILIGHTCOUNCIL).ready
            ):
                macro.add(BuildStructure(base_location=base_loc, structure_id=UnitID.TEMPLARARCHIVE))
                active_branches += 1

            if (
                plan.want_robo_bay
                and not has_rb
                and active_branches < 2
                and bot.structures(UnitID.ROBOTICSFACILITY).ready
            ):
                macro.add(BuildStructure(base_location=base_loc, structure_id=UnitID.ROBOTICSBAY))
                active_branches += 1

        # L031 (VeTerran-revived): When floating >=350 gas and not in critical army shortage,
        # place TwilightCouncil/TemplarArchive/RoboticsBay (150m) BEFORE normal WarpGate warps
        # so 100-125m warps cannot starve gas-sink tech structures for 4+ minutes.
        high_gas_tech_priority = (
            decision.allow_secondary_tech
            and bot.vespene >= 350
            and not decision.prioritize_gateway_spawn
        )
        if high_gas_tech_priority:
            _add_secondary_tech()

        # 9. Tier 3: Normal Gateway/WarpGate execution — strictly warps the exact units allocated by
        #    ProductionAllocator so SpawnController NEVER overrides deficits or starves gas units.
        if decision.train_gateway and not decision.prioritize_gateway_spawn:
            _add_gateway_spawns()

        # 10. Tier 4: Secondary tech structures strictly AFTER Tier 0-3 production
        if decision.allow_secondary_tech:
            if not high_gas_tech_priority:
                _add_secondary_tech()

        # L107: Forge costs 0 gas (150m/0g), so allow Forge placement whenever tech_reserved_m == 0
        if (decision.allow_secondary_tech or decision.allow_forge_build) and plan.target_forges > 0:
            forges = bot.structures(UnitID.FORGE).amount + int(bot.already_pending(UnitID.FORGE))
            if forges < plan.target_forges:
                macro.add(BuildStructure(base_location=base_loc, structure_id=UnitID.FORGE))

        # 10b. Tier 4 Upgrades (L096/L107): pass ONLY per-building-priority filtered upgrades so a cheaper
        #      lower-priority upgrade (e.g. Charge 100/100) can NEVER hijack Twilight ahead of Blink (150/150).
        late_upgrade_continuity = (
            bot.time >= 480.0
            and not plan.freeze_gas_and_tech
            and not decision.prioritize_gateway_spawn
            and decision.remaining_minerals >= 250
            and decision.remaining_vespene >= 200
        )
        remaining_priority_ups = [u for u, _, _ in priority_upgrades]
        if plan.upgrades and (decision.allow_secondary_tech or late_upgrade_continuity):
            if remaining_priority_ups:
                macro.add(
                    UpgradeController(
                        remaining_priority_ups,
                        base_location=base_loc,
                        auto_tech_up_enabled=False,
                    )
                )

        bot.register_behavior(macro)

    def _build_production_state(
        self, bot, plan: Plan, *, next_upgrade_cost: tuple[int, int] | None = None
    ) -> ProductionState:
        prod_count = (
            bot.structures({UnitID.GATEWAY, UnitID.WARPGATE, UnitID.ROBOTICSFACILITY, UnitID.STARGATE}).ready.amount
        )
        # L104h: Count pending Pylons (+6 effective supply) with rolling buffer aligned to ares AutoSupply's
        # max(5, 2*prod) trigger so we smoothly build 1-2 rolling Pylons instead of bursting 3-4 simultaneously.
        pending_pylons = (
            bot.structure_pending(UnitID.PYLON)
            if hasattr(bot, "structure_pending")
            else int(bot.already_pending(UnitID.PYLON))
        )
        supply_buf = min(max(6, 2 * prod_count), 26)
        effective_supply_left = bot.supply_left + pending_pylons * 6
        want_supply = (bot.supply_cap + pending_pylons * 8) < 200 and effective_supply_left <= supply_buf

        obs_ready = bot.units(UnitID.OBSERVER).ready.amount
        obs_count = obs_ready + int(bot.already_pending(UnitID.OBSERVER))
        prev_obs = getattr(self, "_last_obs_ready", 0)
        if obs_ready < prev_obs:
            self._obs2_cooldown_until = bot.time + 30.0
        self._last_obs_ready = obs_ready
        combat_cnt = sum(1 for u in bot.units if u.type_id not in {UnitID.PROBE, UnitID.OBSERVER, UnitID.INTERCEPTOR})
        # L041/L075: Observer #1 is always Tier-0 urgent; Observer #2 requires >=6 combat units,
        # no recent Observer loss (30s cooldown), and either >=2 Robos or <2 ready Cannons so
        # MicroMachine Ravens/Vikings cannot drain 8-9 Observers and starve Colossus/Immortal output.
        can_build_obs2 = (
            combat_cnt >= 6
            and bot.time >= getattr(self, "_obs2_cooldown_until", 0.0)
            and (
                bot.structures(UnitID.ROBOTICSFACILITY).ready.amount >= 2
                or bot.structures(UnitID.PHOTONCANNON).ready.amount < 2
            )
        )
        want_observer_now = (
            plan.want_observers > 0
            and obs_count < plan.want_observers
            and (obs_count == 0 or can_build_obs2)
        )

        unit_counts: dict[UnitID, int] = {}
        tracked = set(plan.composition.keys()) | {UnitID.ARCHON, UnitID.HIGHTEMPLAR}
        for u in tracked:
            unit_counts[u] = bot.units(u).ready.amount + int(bot.already_pending(u))

        ready_tech = frozenset(
            t for t in set(UNIT_TECH_REQ.values()) if bot.structures(t).ready
        )
        pending_gates = int(bot.already_pending(UnitID.GATEWAY))
        total_gates = bot.structures({UnitID.GATEWAY, UnitID.WARPGATE}).amount + pending_gates

        idle_robos = sum(1 for r in bot.structures(UnitID.ROBOTICSFACILITY).ready.idle if r.is_powered)
        idle_stargates = sum(1 for s in bot.structures(UnitID.STARGATE).ready.idle if s.is_powered)
        ready_wgs = sum(
            1
            for g in bot.structures(UnitID.WARPGATE).ready
            if g.is_powered and AbilityId.WARPGATETRAIN_ZEALOT in g.abilities
        )
        ready_gws = sum(1 for g in bot.structures(UnitID.GATEWAY).ready.idle if g.is_powered)

        total_robos = bot.structures(UnitID.ROBOTICSFACILITY).amount + int(bot.already_pending(UnitID.ROBOTICSFACILITY))
        total_stargates = bot.structures(UnitID.STARGATE).amount + int(bot.already_pending(UnitID.STARGATE))
        has_cyber = bool(bot.structures(UnitID.CYBERNETICSCORE)) or bool(bot.already_pending(UnitID.CYBERNETICSCORE))
        has_ready_gate = bool(bot.structures({UnitID.GATEWAY, UnitID.WARPGATE}).ready)
        existing_batteries = bot.structures(UnitID.SHIELDBATTERY).amount + int(bot.already_pending(UnitID.SHIELDBATTERY))

        return ProductionState(
            minerals=bot.minerals,
            vespene=bot.vespene,
            supply_left=bot.supply_left,
            idle_robos=idle_robos,
            idle_stargates=idle_stargates,
            idle_gates=ready_wgs + ready_gws,
            total_gates=total_gates,
            pending_gates=pending_gates,
            total_bases=bot.townhalls.amount + int(bot.already_pending(UnitID.NEXUS)),
            workers=bot.workers.amount,
            unit_counts=unit_counts,
            ready_tech=ready_tech,
            want_supply=want_supply,
            want_observer_now=want_observer_now,
            total_robos=total_robos,
            total_stargates=total_stargates,
            has_cyber=has_cyber,
            has_ready_gate=has_ready_gate,
            existing_batteries=existing_batteries,
            next_upgrade_cost=next_upgrade_cost,
        )

    def _morph_archons(self, bot) -> None:
        from sc2.ids.upgrade_id import UpgradeId

        hts = [
            u
            for u in bot.units(UnitID.HIGHTEMPLAR).ready
            if not u.is_using_ability({AbilityId.MORPH_ARCHON, AbilityId.ARCHON_WARP_TARGET})
        ]
        # L084: When Psionic Storm is researched, keep up to 2 charged HTs (energy>=50) for Storm
        # and merge drained/excess HTs into Archons.
        if bot.already_pending_upgrade(UpgradeId.PSISTORMTECH) >= 1.0:
            hts.sort(key=lambda u: getattr(u, "energy", 0.0))
            charged = [u for u in hts if getattr(u, "energy", 0.0) >= 50.0]
            keep_tags = {u.tag for u in charged[-2:]}
            hts = [u for u in hts if u.tag not in keep_tags]
        if len(hts) < 2:
            return
        pair_count = (len(hts) // 2) * 2
        for ht in hts[:pair_count]:
            ht(AbilityId.MORPH_ARCHON)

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

        # L071: Cast Battery Overcharge on an active Shield Battery under fire (massive defensive boost
        # vs MicroMachine/VeTerran timing pushes & who proxy VoidRay/Ling all-ins).
        ready_batteries = list(bot.structures(UnitID.SHIELDBATTERY).ready)
        if ready_batteries and bot.enemy_units:
            for bat in ready_batteries:
                if not any(e.distance_to(bat) <= 14.0 for e in bot.enemy_units):
                    continue
                hurt_ally = any(
                    u.distance_to(bat) <= 8.0 and u.shield_percentage < 0.85
                    for u in bot.units
                )
                if not hurt_ally:
                    continue
                caster = next((n for n in nexuses if n.distance_to(bat) <= 14.0), None)
                if caster is not None:
                    caster(AbilityId.BATTERYOVERCHARGE_BATTERYOVERCHARGE, bat)
                    nexuses = [n for n in nexuses if n.tag != caster.tag]
                    break

        # Keep 1 Nexus at >=50 energy during active defense when we have Shield Batteries
        if plan.posture == Posture.DEFEND and ready_batteries and len(nexuses) == 1 and nexuses[0].energy < 100:
            return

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
