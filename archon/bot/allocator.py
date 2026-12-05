"""Unified, facility-partitioned Production & Resource Budget Allocator.

Separates strategic intent (`Plan`) from execution (`MacroExecutor`) via a pure-Python
resource reservation pipeline so ALL unit types (Immortal, Colossus, VoidRay, Tempest,
Carrier, Stalker, Zealot, HighTemplar/Archon) and ALL plans share the same starvation-free,
deadlock-free allocation rules:

  Tier 0: Non-negotiable survival (Supply Pylon, essential Observer, CyberCore rebuild)
  Tier 1: High-tech facilities (RoboticsFacility & Stargate) — deficit-driven direct
          training + generic decoupled gas/mineral reservation (no unit-specific hacks)
  Tier 2: Expansion & production infrastructure scaling (Natural Nexus, planned
          Stargates/Robos/Gateways, 3rd+ Nexus)
  Tier 3: Gateway/WarpGate army allocation using the SAME unified deficit + short-horizon
          anti-starvation reservation engine (so cheaper 100m Zealots never starve 125m
          Stalkers or 150g High Templar on fine-grained SC2 income ticks)
  Tier 4: Secondary tech & upgrades strictly from remaining unreserved budget
"""

from dataclasses import dataclass

from sc2.ids.unit_typeid import UnitTypeId as UnitID

from bot.types import Plan, Posture

# (minerals, vespene, supply)
UNIT_COSTS: dict[UnitID, tuple[int, int, int]] = {
    UnitID.ZEALOT: (100, 0, 2),
    UnitID.STALKER: (125, 50, 2),
    UnitID.SENTRY: (50, 100, 2),
    UnitID.ADEPT: (100, 25, 2),
    UnitID.HIGHTEMPLAR: (50, 150, 2),
    UnitID.DARKTEMPLAR: (125, 125, 2),
    UnitID.OBSERVER: (25, 75, 1),
    UnitID.IMMORTAL: (275, 100, 4),
    UnitID.COLOSSUS: (300, 200, 6),
    UnitID.WARPPRISM: (250, 0, 2),
    UnitID.PHOENIX: (150, 100, 2),
    UnitID.VOIDRAY: (250, 150, 4),
    UnitID.ORACLE: (150, 150, 3),
    UnitID.TEMPEST: (250, 175, 5),
    UnitID.CARRIER: (350, 250, 6),
}

ROBO_UNITS: frozenset[UnitID] = frozenset({
    UnitID.IMMORTAL,
    UnitID.COLOSSUS,
    UnitID.WARPPRISM,
})

STARGATE_UNITS: frozenset[UnitID] = frozenset({
    UnitID.PHOENIX,
    UnitID.VOIDRAY,
    UnitID.ORACLE,
    UnitID.TEMPEST,
    UnitID.CARRIER,
})

GATEWAY_UNITS: frozenset[UnitID] = frozenset({
    UnitID.ZEALOT,
    UnitID.STALKER,
    UnitID.SENTRY,
    UnitID.ADEPT,
    UnitID.HIGHTEMPLAR,
    UnitID.DARKTEMPLAR,
})

UNIT_TECH_REQ: dict[UnitID, UnitID] = {
    UnitID.STALKER: UnitID.CYBERNETICSCORE,
    UnitID.SENTRY: UnitID.CYBERNETICSCORE,
    UnitID.ADEPT: UnitID.CYBERNETICSCORE,
    UnitID.HIGHTEMPLAR: UnitID.TEMPLARARCHIVE,
    UnitID.DARKTEMPLAR: UnitID.DARKSHRINE,
    UnitID.COLOSSUS: UnitID.ROBOTICSBAY,
    UnitID.TEMPEST: UnitID.FLEETBEACON,
    UnitID.CARRIER: UnitID.FLEETBEACON,
}


@dataclass(frozen=True)
class ProductionState:
    """Pure snapshot of resources, idle production capacity, infrastructure, and army counts."""

    minerals: int
    vespene: int
    supply_left: int
    idle_robos: int
    idle_stargates: int
    idle_gates: int
    total_gates: int
    pending_gates: int
    total_bases: int
    workers: int
    unit_counts: dict[UnitID, int]
    ready_tech: frozenset[UnitID]
    want_supply: bool = False
    want_observer_now: bool = False
    total_robos: int = 0
    total_stargates: int = 0
    has_cyber: bool = True
    has_ready_gate: bool = True
    existing_batteries: int = 0


@dataclass(frozen=True)
class AllocationDecision:
    """Deterministic execution directives produced by allocate_production()."""

    allow_workers: bool
    train_observer: bool
    train_robo: tuple[UnitID, ...]
    train_stargate: tuple[UnitID, ...]
    train_gateway: tuple[UnitID, ...]
    allow_gateway_spawn: bool
    gateway_composition: dict[UnitID, float]
    allow_expand: bool
    allow_cyber_rebuild: bool
    allow_robo_build: bool
    allow_stargate_build: bool
    allow_gateway_build: bool
    allow_secondary_tech: bool
    reserved_minerals: int
    reserved_vespene: int
    remaining_minerals: int
    remaining_vespene: int
    allow_shield_battery: bool = True
    prioritize_gateway_spawn: bool = False


def _effective_count(u: UnitID, counts: dict[UnitID, int]) -> int:
    """Effective count of unit u in our army (morphed Archons fulfill 2 High Templar)."""
    base = counts.get(u, 0)
    if u == UnitID.HIGHTEMPLAR:
        return base + 2 * counts.get(UnitID.ARCHON, 0)
    return base


def _tech_ready(u: UnitID, ready_tech: frozenset[UnitID]) -> bool:
    req = UNIT_TECH_REQ.get(u)
    return req is None or req in ready_tech


def _unit_deficit(u: UnitID, plan: Plan, counts: dict[UnitID, int]) -> float:
    """Supply-weighted global deficit = target_weight - current_supply_share."""
    target = plan.composition.get(u, 0.0)
    if target <= 0.0:
        return -1.0
    total_supply = sum(_effective_count(k, counts) * UNIT_COSTS.get(k, (0, 0, 2))[2] for k in plan.composition)
    if total_supply <= 0:
        return target
    current_supply_share = (_effective_count(u, counts) * UNIT_COSTS.get(u, (0, 0, 2))[2]) / float(total_supply)
    return target - current_supply_share


def _facility_deficit(u: UnitID, eligible: list[UnitID], plan: Plan, counts: dict[UnitID, int]) -> float:
    """Facility-local relative deficit so units sharing a Robo/Stargate/Gateway track their exact target ratio."""
    fac_target_sum = sum(plan.composition.get(k, 0.0) for k in eligible) or 1.0
    target_share = plan.composition.get(u, 0.0) / fac_target_sum
    fac_supply_sum = sum(_effective_count(k, counts) * UNIT_COSTS.get(k, (0, 0, 2))[2] for k in eligible)
    if fac_supply_sum <= 0:
        return target_share
    actual_share = (_effective_count(u, counts) * UNIT_COSTS.get(u, (0, 0, 2))[2]) / float(fac_supply_sum)
    return target_share - actual_share


def _is_near_affordable(cost_m: int, cost_g: int, avail_m: int, avail_g: int) -> bool:
    """Return True when saving briefly (~1-2s) will afford this unit without gas deadlock."""
    gas_gap = max(0, cost_g - avail_g)
    min_gap = max(0, cost_m - avail_m)
    max_gas_wait = max(60, int(0.30 * cost_g))
    max_min_wait = 125
    return gas_gap <= max_gas_wait and min_gap <= max_min_wait


def _allocate_facility(
    facility_units: frozenset[UnitID],
    idle_slots: int,
    plan: Plan,
    ready_tech: frozenset[UnitID],
    counts: dict[UnitID, int],
    avail_m: int,
    avail_g: int,
    avail_s: int,
    *,
    allow_reserve: bool,
    is_gateway: bool = False,
) -> tuple[list[UnitID], int, int, int, int, int]:
    """Allocate direct trains + decoupled gas/mineral reservations for ANY facility class.

    Works identically across RoboticsFacility, Stargate, and Gateway/WarpGate so no
    cheaper unit (e.g. 100m Zealot) can starve a higher-deficit unit (e.g. 125m Stalker,
    150g High Templar, 300m/200g Colossus, 350m/250g Carrier) on fine-grained income ticks.
    """
    trained: list[UnitID] = []
    res_m = 0
    res_g = 0
    if idle_slots <= 0:
        return trained, avail_m, avail_g, avail_s, res_m, res_g

    eligible = [
        u for u in plan.composition
        if u in facility_units and _tech_ready(u, ready_tech)
    ]
    if not eligible:
        return trained, avail_m, avail_g, avail_s, res_m, res_g

    sim_counts = dict(counts)
    for _ in range(idle_slots):
        def _rank_key(u: UnitID) -> tuple[float, float, int]:
            fd = _facility_deficit(u, eligible, plan, sim_counts)
            # Pair up an odd living High Templar promptly so it can morph into an Archon
            if is_gateway and u == UnitID.HIGHTEMPLAR and (sim_counts.get(UnitID.HIGHTEMPLAR, 0) % 2 == 1):
                fd += 0.35
            return (fd, plan.composition.get(u, 0.0), UNIT_COSTS[u][0] + UNIT_COSTS[u][1])

        ranked = sorted(eligible, key=_rank_key, reverse=True)
        chosen = ranked[0]
        cm, cg, cs = UNIT_COSTS[chosen]
        fac_def = _facility_deficit(chosen, eligible, plan, sim_counts)
        glob_def = _unit_deficit(chosen, plan, sim_counts)
        odd_ht = is_gateway and chosen == UnitID.HIGHTEMPLAR and (sim_counts.get(UnitID.HIGHTEMPLAR, 0) % 2 == 1)
        needed = fac_def > 0.0 or glob_def > 0.0 or odd_ht

        # 1. If top-deficit unit is affordable right now, allocate immediately.
        if avail_s >= cs and avail_m >= cm and avail_g >= cg:
            trained.append(chosen)
            avail_m -= cm
            avail_g -= cg
            avail_s -= cs
            sim_counts[chosen] = sim_counts.get(chosen, 0) + 1
            continue

        # 2. Decoupled anti-starvation reservation:
        if avail_s >= cs and needed:
            gas_gap = max(0, cg - avail_g)
            min_gap = max(0, cm - avail_m)

            if is_gateway:
                # Gateway short-horizon protection:
                # (a) If gas is ALREADY ready and we are within <=50m (~0.5s) AND a cheaper peer
                #     unit (e.g. 100m Zealot) would otherwise snipe our minerals, hold briefly.
                has_cheaper_peer = any(UNIT_COSTS[alt][0] < cm for alt in ranked[1:])
                if not trained and has_cheaper_peer and gas_gap == 0 and 0 < min_gap <= 50:
                    avail_m -= min(avail_m, cm)
                    avail_g -= min(avail_g, cg)
                    res_m += cm
                    res_g += cg
                    break
                # (b) If gas-limited but close (<=50g) and tech reserve is allowed, protect gas
                #     while letting 0-gas units spend surplus minerals beyond cm + 100.
                if allow_reserve and cg > 0 and 0 < gas_gap <= 50:
                    avail_g -= min(avail_g, cg)
                    res_g += cg
                    if avail_m < cm + 100:
                        break
            elif allow_reserve:
                # High-tech facility (Robo/Stargate) decoupled reservation:
                # protect gas when within 60% of gas cost; once gas is ready soon (<=60g),
                # reserve minerals as soon as avail_m >= 40 so 100m Zealots & 125m Stalkers
                # never trap minerals below 175-225m on fine-grained income ticks.
                gas_close = cg == 0 or gas_gap <= max(100, int(0.60 * cg))
                gas_ready_soon = cg == 0 or gas_gap <= 60
                min_close = min_gap <= max(150, int(0.85 * cm))

                reserved_any = False
                if cg > 0 and gas_close:
                    avail_g -= min(avail_g, cg)
                    res_g += cg
                    reserved_any = True
                if gas_ready_soon and min_close:
                    avail_m -= min(avail_m, cm)
                    res_m += cm
                    reserved_any = True
                if reserved_any:
                    break

        # 3. Otherwise try an affordable fallback unit on the same facility
        fallback_trained = False
        for alt in ranked[1:]:
            am, ag, as_ = UNIT_COSTS[alt]
            if avail_s >= as_ and avail_m >= am and avail_g >= ag:
                trained.append(alt)
                avail_m -= am
                avail_g -= ag
                avail_s -= as_
                sim_counts[alt] = sim_counts.get(alt, 0) + 1
                fallback_trained = True
                break
        if not fallback_trained:
            break

    return trained, avail_m, avail_g, avail_s, res_m, res_g


def _budget_building(
    needed: bool,
    cost_m: int,
    cost_g: int,
    avail_m: int,
    avail_g: int,
    *,
    allow_reserve: bool,
    max_min_gap: int = 60,
    max_gas_gap: int = 40,
) -> tuple[bool, int, int, int, int]:
    """Budget a planned production/tech structure with optional short-horizon anti-starvation reserve."""
    if not needed:
        return False, avail_m, avail_g, 0, 0
    if avail_m >= cost_m and avail_g >= cost_g:
        return True, avail_m - cost_m, avail_g - cost_g, 0, 0
    if allow_reserve:
        gas_gap = max(0, cost_g - avail_g)
        min_gap = max(0, cost_m - avail_m)
        if gas_gap <= max_gas_gap and min_gap <= max_min_gap:
            rm = cost_m if gas_gap <= 25 else 0
            rg = cost_g if cost_g > 0 else 0
            return False, max(0, avail_m - rm), max(0, avail_g - rg), rm, rg
    return False, avail_m, avail_g, 0, 0


def allocate_production(state: ProductionState, plan: Plan) -> AllocationDecision:
    """Compute a complete, starvation-free production & budget allocation for this step."""
    avail_m = state.minerals
    avail_g = state.vespene
    avail_s = state.supply_left
    res_m = 0
    res_g = 0

    # Tier 0a: Non-negotiable supply buffer
    if state.want_supply:
        take = min(avail_m, 100)
        avail_m -= take
        res_m += 100

    # Tier 0b: Essential Observer
    idle_robos = state.idle_robos
    train_observer = False
    if state.want_observer_now and idle_robos > 0 and avail_s >= 1:
        om, og, os_ = UNIT_COSTS[UnitID.OBSERVER]
        if avail_m >= om and avail_g >= og:
            train_observer = True
            idle_robos -= 1
            avail_m -= om
            avail_g -= og
            avail_s -= os_
        elif _is_near_affordable(om, og, avail_m, avail_g):
            avail_m -= min(avail_m, om)
            avail_g -= min(avail_g, og)
            res_m += om
            res_g += og
            idle_robos -= 1

    # Tier 0c: Urgent CyberneticsCore rebuild if sniped (unlocks Stalker/Robo/Stargate).
    # Exception: during an active early rush with 0 standing army and an idle Gateway,
    # start Zealot #1 (100m) first so the first wave never hits an empty base (L027).
    counts = dict(state.unit_counts)
    total_army = sum(_effective_count(k, counts) for k in plan.composition)
    need_cyber = (
        (not state.has_cyber)
        and state.has_ready_gate
        and not (plan.freeze_gas_and_tech and total_army == 0 and state.idle_gates > 0)
    )
    allow_cyber_rebuild, avail_m, avail_g, rm, rg = _budget_building(
        need_cyber,
        150,
        0,
        avail_m,
        avail_g,
        allow_reserve=True,
        max_min_gap=75,
        max_gas_gap=0,
    )
    res_m += rm
    res_g += rg

    # Tier 2a (early natural): Protect 2nd Nexus timing before spending on mid-tech
    allow_expand = False
    natural_reserved = False
    if plan.allow_expand and state.total_bases < 2:
        allow_expand = True
        if avail_m < 420:
            natural_reserved = True
            res_m += 400
            avail_m = max(0, avail_m - 400)

    # Tier 1: High-tech facility direct training + decoupled reservation
    # Guard: never hold mineral/gas reservations during low-eco recovery or critical army shortage
    # (prevents LoveBuzz-style recovery freeze when natural is lost).
    # L031 (VeTerran-revived): When floating >=300 gas with >=3 units and >=24 workers, unlock
    # Robo/Stargate reservations so Warp Gates cannot starve Immortals/Colossi/Phoenixes forever.
    allow_tech_reserve = (
        (not plan.freeze_gas_and_tech)
        and state.workers >= 24
        and (total_army >= 5 or (total_army >= 3 and state.vespene >= 300))
    )
    train_robo: list[UnitID] = []
    train_stargate: list[UnitID] = []
    tech_reserved_m = 0
    tech_reserved_g = 0

    if not natural_reserved:
        robo_elig = [u for u in plan.composition if u in ROBO_UNITS and _tech_ready(u, state.ready_tech)]
        sg_elig = [u for u in plan.composition if u in STARGATE_UNITS and _tech_ready(u, state.ready_tech)]
        robo_top = max((_unit_deficit(u, plan, counts) for u in robo_elig), default=-9.0) if idle_robos > 0 else -9.0
        sg_top = max((_unit_deficit(u, plan, counts) for u in sg_elig), default=-9.0) if state.idle_stargates > 0 else -9.0

        if sg_top > robo_top:
            train_stargate, avail_m, avail_g, avail_s, rm, rg = _allocate_facility(
                STARGATE_UNITS,
                state.idle_stargates,
                plan,
                state.ready_tech,
                counts,
                avail_m,
                avail_g,
                avail_s,
                allow_reserve=allow_tech_reserve,
            )
            res_m += rm
            res_g += rg
            tech_reserved_m += rm
            tech_reserved_g += rg
            for u in train_stargate:
                counts[u] = counts.get(u, 0) + 1
            train_robo, avail_m, avail_g, avail_s, rm, rg = _allocate_facility(
                ROBO_UNITS,
                idle_robos,
                plan,
                state.ready_tech,
                counts,
                avail_m,
                avail_g,
                avail_s,
                allow_reserve=allow_tech_reserve and tech_reserved_m == 0,
            )
            res_m += rm
            res_g += rg
            tech_reserved_m += rm
            tech_reserved_g += rg
            for u in train_robo:
                counts[u] = counts.get(u, 0) + 1
        else:
            train_robo, avail_m, avail_g, avail_s, rm, rg = _allocate_facility(
                ROBO_UNITS,
                idle_robos,
                plan,
                state.ready_tech,
                counts,
                avail_m,
                avail_g,
                avail_s,
                allow_reserve=allow_tech_reserve,
            )
            res_m += rm
            res_g += rg
            tech_reserved_m += rm
            tech_reserved_g += rg
            for u in train_robo:
                counts[u] = counts.get(u, 0) + 1
            train_stargate, avail_m, avail_g, avail_s, rm, rg = _allocate_facility(
                STARGATE_UNITS,
                state.idle_stargates,
                plan,
                state.ready_tech,
                counts,
                avail_m,
                avail_g,
                avail_s,
                allow_reserve=allow_tech_reserve and tech_reserved_m == 0,
            )
            res_m += rm
            res_g += rg
            tech_reserved_m += rm
            tech_reserved_g += rg
            for u in train_stargate:
                counts[u] = counts.get(u, 0) + 1

    # Generic survival law (L025 — 12PoolBot / who): when army is critically thin (<4 units,
    # or <10 units while actively defending home), allocate existing idle Gateways BEFORE
    # building extra Gateways, extra Shield Batteries (#2/#3), or replacement Probes.
    critical_army_shortage = (
        (not natural_reserved)
        and state.idle_gates > 0
        and (total_army < 4 or (plan.posture == Posture.DEFEND and total_army < 10))
    )
    train_gateway: list[UnitID] = []
    if critical_army_shortage:
        train_gateway, avail_m, avail_g, avail_s, rm, rg = _allocate_facility(
            GATEWAY_UNITS,
            state.idle_gates,
            plan,
            state.ready_tech,
            counts,
            avail_m,
            avail_g,
            avail_s,
            allow_reserve=allow_tech_reserve,
            is_gateway=True,
        )
        res_m += rm
        res_g += rg
        for u in train_gateway:
            counts[u] = counts.get(u, 0) + 1

    # Tier 2b: Planned production infrastructure scaling (Stargate, Robo, Gateway) BEFORE
    # normal Gateway unit spending so Zealots/Stalkers never starve Stargate #2, Robo #2, or Gateways #4-6.
    cyber_ready = UnitID.CYBERNETICSCORE in state.ready_tech
    infra_can_reserve = allow_tech_reserve and tech_reserved_m == 0 and not natural_reserved and not critical_army_shortage

    effective_sgs = max(state.total_stargates, state.idle_stargates)
    need_sg = (not natural_reserved) and cyber_ready and (effective_sgs < plan.target_stargates)
    allow_stargate_build, avail_m, avail_g, rm, rg = _budget_building(
        need_sg,
        150,
        150,
        avail_m,
        avail_g,
        allow_reserve=infra_can_reserve,
        max_min_gap=60,
        max_gas_gap=40,
    )
    res_m += rm
    res_g += rg

    effective_robos = max(state.total_robos, state.idle_robos)
    need_robo = (not natural_reserved) and cyber_ready and (effective_robos < plan.target_robos)
    allow_robo_build, avail_m, avail_g, rm, rg = _budget_building(
        need_robo,
        150,
        100,
        avail_m,
        avail_g,
        allow_reserve=infra_can_reserve and rm == 0,
        max_min_gap=60,
        max_gas_gap=30,
    )
    res_m += rm
    res_g += rg

    # Gateway capacity scaling: guarantee at least ~2*bases+1 Gateways (up to plan.target_gateways)
    # without letting 100m Zealot warps starve Gateway construction indefinitely.
    # L029: On 1 base with >=2 Gateways, never build Gate #3/#4 ahead of our first 4 combat units
    # unless banking >=250m (2 Gates already spend 100% of 1-base income).
    one_base_gate_cap = state.total_bases <= 1 and state.total_gates >= 2 and total_army < 4 and state.minerals < 250
    gate_under_cap = (
        state.total_gates < min(plan.target_gateways, max(3, state.total_bases * 2 + 1))
        and state.pending_gates == 0
        and not one_base_gate_cap
    )
    min_gate_buf = (
        150
        if (plan.freeze_gas_and_tech or state.total_gates < 4 or gate_under_cap)
        else (175 if state.total_gates < 8 else 250)
    )
    allow_gateway_build = False
    if (
        not natural_reserved
        and not one_base_gate_cap
        and state.total_gates < plan.target_gateways
        and state.pending_gates < 2
    ):
        if avail_m >= min_gate_buf:
            allow_gateway_build = True
            avail_m -= 150
        elif (
            gate_under_cap
            and infra_can_reserve
            and state.workers >= 24
            and (150 - avail_m) <= 60
        ):
            # Brief (<0.9s) reservation so Gateway #3-#6 actually gets placed
            res_m += 150
            avail_m = max(0, avail_m - 150)

    # Shield Battery gating: build Battery #1 immediately when planned; only build Battery #2/#3
    # once we have >=3 combat units alive (or >=225m surplus) so batteries never starve initial units.
    battery_target = max(
        plan.shield_batteries_target,
        1 if (plan.want_shield_battery_at_nat and state.total_bases >= 2) else 0,
    )
    allow_shield_battery = (
        cyber_ready
        and state.existing_batteries < min(3, battery_target)
        and (state.existing_batteries == 0 or total_army >= 3 or avail_m >= 225)
    )

    # Tier 2c: 3rd+ Expansion vs Gateway capacity balance (generic income-capacity law).
    # Once Strategy approves plan.allow_expand and capacity/army gates are met (total_gates >= required_gates,
    # total_army >= 8, no active Tier 1 tech reserve), reserve 400m so 100m/125m WarpGates
    # cannot starve 3rd/4th Nexus indefinitely (fixes mini-puck / MicroMachine / VeTerran 2-base stall).
    if plan.allow_expand and state.total_bases >= 2:
        required_gates = 3 if state.total_bases == 2 else (state.total_bases - 1) * 3
        if state.total_gates >= required_gates or state.minerals >= 700:
            allow_expand = True
            expand_reserve_ready = (
                tech_reserved_m == 0
                and total_army >= 8
                and (plan.posture != Posture.DEFEND or total_army >= 12)
            )
            if expand_reserve_ready:
                avail_m = max(0, avail_m - 400)
                res_m += 400

    # Unified Worker coordination: always build probes unless a brief Tier 1 tech reservation
    # needs the last few minerals, OR we are actively defending home with a tiny army (<10).
    defend_worker_pause = (
        plan.posture == Posture.DEFEND
        and total_army < 10
        and state.workers >= 14
        and avail_m < 150
    )
    allow_workers = (
        state.workers < plan.target_workers
        and not defend_worker_pause
        and (tech_reserved_m == 0 or state.workers < 26 or avail_m >= 50)
    )

    # Tier 3: Unified Gateway/WarpGate allocation (when not already run in critical_army_shortage)
    if not critical_army_shortage and not natural_reserved and state.idle_gates > 0:
        train_gateway, avail_m, avail_g, avail_s, rm, rg = _allocate_facility(
            GATEWAY_UNITS,
            state.idle_gates,
            plan,
            state.ready_tech,
            counts,
            avail_m,
            avail_g,
            avail_s,
            allow_reserve=allow_tech_reserve,
            is_gateway=True,
        )
        res_m += rm
        res_g += rg

    if train_gateway:
        gw_counts: dict[UnitID, int] = {}
        for u in train_gateway:
            gw_counts[u] = gw_counts.get(u, 0) + 1
        gw_total = float(len(train_gateway))
        gateway_composition = {u: c / gw_total for u, c in gw_counts.items()}
        allow_gateway_spawn = True
    else:
        gateway_composition = {}
        allow_gateway_spawn = False

    # Tier 4: Secondary tech & upgrades — never starved by supply/3rd-nexus bookkeeping;
    # only yield briefly when saving for natural Nexus or a Tier 1 tech unit's final resources.
    allow_secondary_tech = (
        not plan.freeze_gas_and_tech
        and not natural_reserved
        and tech_reserved_m == 0
        and (tech_reserved_g == 0 or state.vespene >= 300)
    )

    return AllocationDecision(
        allow_workers=allow_workers,
        train_observer=train_observer,
        train_robo=tuple(train_robo),
        train_stargate=tuple(train_stargate),
        train_gateway=tuple(train_gateway),
        allow_gateway_spawn=allow_gateway_spawn,
        gateway_composition=gateway_composition,
        allow_expand=allow_expand,
        allow_cyber_rebuild=allow_cyber_rebuild,
        allow_robo_build=allow_robo_build,
        allow_stargate_build=allow_stargate_build,
        allow_gateway_build=allow_gateway_build,
        allow_secondary_tech=allow_secondary_tech,
        reserved_minerals=res_m,
        reserved_vespene=res_g,
        remaining_minerals=avail_m,
        remaining_vespene=avail_g,
        allow_shield_battery=allow_shield_battery,
        prioritize_gateway_spawn=critical_army_shortage and bool(train_gateway),
    )


def compute_target_gas_buildings(workers: int, townhalls: int, vespene: int, freeze_gas: bool) -> int:
    """Mineral-first Assimilator pacing (L033): never pull 12 Probes onto 4 gases at 22 workers.

    Saturates mineral lines first so 2nd/3rd Nexus, Gateways, and Immortals are never starved
    while floating 550-850 gas at 06:00 (LoveBuzz / Mr.Moustache / taric).
    """
    if freeze_gas or workers < 18 or townhalls <= 0 or vespene >= 450:
        return 0
    if workers < 32:
        cap = 2
    elif workers < 46:
        cap = 4 if vespene < 300 else 3
    elif workers < 60:
        cap = 6 if vespene < 300 else 4
    else:
        cap = 8 if (townhalls >= 4 and vespene < 250) else 6
    return min(townhalls * 2, cap)
