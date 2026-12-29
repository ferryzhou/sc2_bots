"""Unified, facility-partitioned Production & Resource Budget Allocator.

Separates strategic intent (`Plan`) from execution (`MacroExecutor`) via a pure-Python
resource reservation pipeline so ALL unit types (Immortal, Colossus, VoidRay, Tempest,
Carrier, Phoenix, Stalker, Zealot, Adept, HighTemplar/Archon) and ALL plans share the
same starvation-free, deadlock-free allocation rules:

  Tier 0: Non-negotiable survival (Supply Pylon, essential Observer, CyberCore rebuild, Natural)
  Tier 1: High-tech facilities (RoboticsFacility & Stargate) — deficit-driven direct
          training + generic decoupled gas/mineral reservation (no unit-specific hacks)
  Tier 2: Production infrastructure scaling (Stargate, Robo, Gateway, Battery, 3rd+ Nexus)
  Tier 3: Gateway/WarpGate army allocation using the same unified deficit + short-horizon
          anti-starvation reservation engine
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


@dataclass
class _Budget:
    """Mutable resource ledger threaded cleanly through allocation tiers."""

    avail_m: int
    avail_g: int
    avail_s: int
    res_m: int = 0
    res_g: int = 0

    def can_afford(self, m: int, g: int, s: int = 0) -> bool:
        return self.avail_m >= m and self.avail_g >= g and self.avail_s >= s

    def spend(self, m: int, g: int, s: int = 0) -> None:
        self.avail_m -= m
        self.avail_g -= g
        self.avail_s -= s

    def reserve(self, m: int = 0, g: int = 0) -> None:
        if m > 0:
            self.avail_m = max(0, self.avail_m - m)
            self.res_m += m
        if g > 0:
            self.avail_g = max(0, self.avail_g - g)
            self.res_g += g


def _effective_count(u: UnitID, counts: dict[UnitID, int]) -> int:
    """Effective count of unit u in our army (morphed Archons fulfill 2 High Templar)."""
    base = counts.get(u, 0)
    return base + 2 * counts.get(UnitID.ARCHON, 0) if u == UnitID.HIGHTEMPLAR else base


def _tech_ready(u: UnitID, ready_tech: frozenset[UnitID]) -> bool:
    req = UNIT_TECH_REQ.get(u)
    return req is None or req in ready_tech


def _unit_val_weight(u: UnitID) -> float:
    cm, cg, _ = UNIT_COSTS.get(u, (100, 0, 2))
    return float(cm + cg)


def _unit_deficit(u: UnitID, plan: Plan, counts: dict[UnitID, int]) -> float:
    """Resource-value-weighted global deficit = target_weight - current_value_share (L092)."""
    target = plan.composition.get(u, 0.0)
    if target <= 0.0:
        return -1.0
    total_val = sum(_effective_count(k, counts) * _unit_val_weight(k) for k in plan.composition)
    if total_val <= 0.0:
        return target
    current_val_share = (_effective_count(u, counts) * _unit_val_weight(u)) / total_val
    return target - current_val_share


def _facility_deficit(u: UnitID, eligible: list[UnitID], plan: Plan, counts: dict[UnitID, int]) -> float:
    """Facility-local value-weighted deficit so units sharing a Robo/Stargate/Gateway track target ratios (L092)."""
    fac_target_sum = sum(plan.composition.get(k, 0.0) for k in eligible) or 1.0
    target_share = plan.composition.get(u, 0.0) / fac_target_sum
    fac_val_sum = sum(_effective_count(k, counts) * _unit_val_weight(k) for k in eligible)
    if fac_val_sum <= 0.0:
        return target_share
    actual_share = (_effective_count(u, counts) * _unit_val_weight(u)) / fac_val_sum
    return target_share - actual_share


def _is_near_affordable(cost_m: int, cost_g: int, budget: _Budget) -> bool:
    """Return True when saving briefly (~1-2s) will afford this unit without gas deadlock."""
    gas_gap = max(0, cost_g - budget.avail_g)
    min_gap = max(0, cost_m - budget.avail_m)
    return gas_gap <= max(60, int(0.30 * cost_g)) and min_gap <= 125


def _try_reserve_unit(
    chosen: UnitID,
    ranked: list[UnitID],
    budget: _Budget,
    *,
    allow_reserve: bool,
    is_gateway: bool,
    already_trained: bool,
) -> tuple[bool, int, int]:
    """Attempt decoupled anti-starvation reservation for a top-deficit unaffordable unit.

    Returns (should_stop_facility_loop, reserved_m, reserved_g).
    """
    cm, cg, _ = UNIT_COSTS[chosen]
    gas_gap = max(0, cg - budget.avail_g)
    min_gap = max(0, cm - budget.avail_m)

    if is_gateway:
        # (a) If gas is ready and within <=50m (~0.5s) with a cheaper peer (e.g. Zealot vs Stalker), hold briefly.
        has_cheaper_peer = any(UNIT_COSTS[alt][0] < cm for alt in ranked[1:])
        if not already_trained and has_cheaper_peer and gas_gap == 0 and 0 < min_gap <= 50:
            budget.reserve(cm, cg)
            return True, cm, cg
        # (b) If gas-limited but close (<=50g), protect gas while letting 0-gas units spend surplus minerals.
        if allow_reserve and cg > 0 and 0 < gas_gap <= 50:
            budget.reserve(0, cg)
            return budget.avail_m < cm + 100, 0, cg
        return False, 0, 0

    if not allow_reserve:
        return False, 0, 0

    # High-tech facility (Robo/Stargate) decoupled reservation:
    # protect gas when within 60% of gas cost; once gas is close (<=60g), protect minerals too.
    gas_close = cg == 0 or gas_gap <= max(100, int(0.60 * cg))
    gas_ready_soon = cg == 0 or gas_gap <= 60
    min_close = min_gap <= max(150, int(0.85 * cm))
    rm = cm if (gas_ready_soon and min_close) else 0
    rg = cg if (cg > 0 and gas_close) else 0
    if rm or rg:
        budget.reserve(rm, rg)
        return True, rm, rg
    return False, 0, 0


def _allocate_facility(
    facility_units: frozenset[UnitID],
    idle_slots: int,
    plan: Plan,
    ready_tech: frozenset[UnitID],
    counts: dict[UnitID, int],
    budget: _Budget,
    *,
    allow_reserve: bool,
    is_gateway: bool = False,
) -> tuple[list[UnitID], int, int]:
    """Allocate direct trains + decoupled reservations for ANY facility class.

    Mutates `counts` and `budget` in place; returns (trained_units, reserved_m, reserved_g).
    """
    trained: list[UnitID] = []
    fac_res_m = 0
    fac_res_g = 0
    if idle_slots <= 0:
        return trained, fac_res_m, fac_res_g

    eligible = [u for u in plan.composition if u in facility_units and _tech_ready(u, ready_tech)]
    if not eligible:
        return trained, fac_res_m, fac_res_g

    for _ in range(idle_slots):
        active_eligible = eligible
        if not is_gateway and budget.avail_m < 800:
            total_val = sum(_effective_count(k, counts) * _unit_val_weight(k) for k in plan.composition)
            if total_val >= 1200.0:
                # L092: Stop idle Stargates/Robos from over-building units already >14% above global target share
                capped = [u for u in eligible if _unit_deficit(u, plan, counts) >= -0.14]
                if not capped:
                    break
                active_eligible = capped

        def _rank_key(u: UnitID) -> tuple[float, float, int]:
            fd = _facility_deficit(u, active_eligible, plan, counts)
            if is_gateway and u == UnitID.HIGHTEMPLAR and (counts.get(UnitID.HIGHTEMPLAR, 0) % 2 == 1):
                fd += 0.35
            return (fd, plan.composition.get(u, 0.0), UNIT_COSTS[u][0] + UNIT_COSTS[u][1])

        ranked = sorted(active_eligible, key=_rank_key, reverse=True)
        chosen = ranked[0]
        cm, cg, cs = UNIT_COSTS[chosen]

        if budget.can_afford(cm, cg, cs):
            trained.append(chosen)
            budget.spend(cm, cg, cs)
            counts[chosen] = counts.get(chosen, 0) + 1
            continue

        odd_ht = is_gateway and chosen == UnitID.HIGHTEMPLAR and (counts.get(UnitID.HIGHTEMPLAR, 0) % 2 == 1)
        needed = _facility_deficit(chosen, eligible, plan, counts) > 0.0 or _unit_deficit(chosen, plan, counts) > 0.0 or odd_ht
        if budget.avail_s >= cs and needed:
            stop, rm, rg = _try_reserve_unit(
                chosen,
                ranked,
                budget,
                allow_reserve=allow_reserve,
                is_gateway=is_gateway,
                already_trained=bool(trained),
            )
            fac_res_m += rm
            fac_res_g += rg
            if stop:
                break

        # Try an affordable fallback unit on the same facility
        fallback_trained = False
        for alt in ranked[1:]:
            am, ag, as_ = UNIT_COSTS[alt]
            if budget.can_afford(am, ag, as_):
                trained.append(alt)
                budget.spend(am, ag, as_)
                counts[alt] = counts.get(alt, 0) + 1
                fallback_trained = True
                break
        if not fallback_trained:
            break

    return trained, fac_res_m, fac_res_g


def _budget_building(
    needed: bool,
    cost_m: int,
    cost_g: int,
    budget: _Budget,
    *,
    allow_reserve: bool,
    max_min_gap: int = 60,
    max_gas_gap: int = 40,
) -> tuple[bool, bool]:
    """Budget a planned structure with optional short-horizon reserve. Returns (allowed, reserved)."""
    if not needed:
        return False, False
    if budget.can_afford(cost_m, cost_g):
        budget.spend(cost_m, cost_g)
        return True, False
    if allow_reserve:
        gas_gap = max(0, cost_g - budget.avail_g)
        min_gap = max(0, cost_m - budget.avail_m)
        if gas_gap <= max_gas_gap and min_gap <= max_min_gap:
            rm = cost_m if gas_gap <= 25 else 0
            rg = cost_g if cost_g > 0 else 0
            budget.reserve(rm, rg)
            return False, (rm > 0 or rg > 0)
    return False, False


def _allocate_tier0_essentials(
    state: ProductionState, plan: Plan, total_army: int, budget: _Budget
) -> tuple[int, bool, bool, bool, bool]:
    """Tier 0: Supply buffer, essential Observer, CyberCore rebuild, and 2nd Nexus protection.

    Returns (remaining_idle_robos, train_observer, allow_cyber_rebuild, allow_expand, natural_reserved).
    """
    if state.want_supply:
        budget.reserve(100, 0)

    idle_robos = state.idle_robos
    train_observer = False
    if state.want_observer_now and idle_robos > 0 and budget.avail_s >= 1:
        om, og, os_ = UNIT_COSTS[UnitID.OBSERVER]
        if budget.can_afford(om, og, os_):
            train_observer = True
            idle_robos -= 1
            budget.spend(om, og, os_)
        elif _is_near_affordable(om, og, budget):
            budget.reserve(om, og)
            idle_robos -= 1

    # Urgent CyberCore rebuild (L027/L083: reserve unconditionally once Gate is ready so Probes/Zealots
    # can never starve CyberCore for minutes after early disruption)
    need_cyber = (
        (not state.has_cyber)
        and state.has_ready_gate
        and not (plan.freeze_gas_and_tech and total_army == 0 and state.idle_gates > 0)
    )
    allow_cyber_rebuild, _ = _budget_building(
        need_cyber, 150, 0, budget, allow_reserve=True, max_min_gap=150, max_gas_gap=0
    )

    allow_expand = False
    natural_reserved = False
    if plan.allow_expand and state.total_bases < 2:
        allow_expand = True
        if budget.avail_m < 420:
            natural_reserved = True
            budget.reserve(400, 0)

    return idle_robos, train_observer, allow_cyber_rebuild, allow_expand, natural_reserved


def _allocate_tier1_tech(
    state: ProductionState,
    plan: Plan,
    counts: dict[UnitID, int],
    budget: _Budget,
    idle_robos: int,
    allow_tech_reserve: bool,
) -> tuple[list[UnitID], list[UnitID], int, int]:
    """Tier 1: Allocate Robo & Stargate units in order of highest global supply deficit."""
    robo_elig = [u for u in plan.composition if u in ROBO_UNITS and _tech_ready(u, state.ready_tech)]
    sg_elig = [u for u in plan.composition if u in STARGATE_UNITS and _tech_ready(u, state.ready_tech)]
    robo_top = max((_unit_deficit(u, plan, counts) for u in robo_elig), default=-9.0) if idle_robos > 0 else -9.0
    sg_top = max((_unit_deficit(u, plan, counts) for u in sg_elig), default=-9.0) if state.idle_stargates > 0 else -9.0

    if sg_top > robo_top:
        train_sg, rm1, rg1 = _allocate_facility(
            STARGATE_UNITS, state.idle_stargates, plan, state.ready_tech, counts, budget, allow_reserve=allow_tech_reserve
        )
        train_robo, rm2, rg2 = _allocate_facility(
            ROBO_UNITS, idle_robos, plan, state.ready_tech, counts, budget, allow_reserve=allow_tech_reserve and rm1 == 0
        )
    else:
        train_robo, rm1, rg1 = _allocate_facility(
            ROBO_UNITS, idle_robos, plan, state.ready_tech, counts, budget, allow_reserve=allow_tech_reserve
        )
        train_sg, rm2, rg2 = _allocate_facility(
            STARGATE_UNITS, state.idle_stargates, plan, state.ready_tech, counts, budget, allow_reserve=allow_tech_reserve and rm1 == 0
        )
    return train_robo, train_sg, rm1 + rm2, rg1 + rg2


def _allocate_tier2_infra(
    state: ProductionState,
    plan: Plan,
    total_army: int,
    budget: _Budget,
    *,
    natural_reserved: bool,
    allow_tech_reserve: bool,
    tech_reserved_m: int,
    critical_army_shortage: bool,
    allow_expand: bool,
) -> tuple[bool, bool, bool, bool, bool]:
    """Tier 2: Stargate, Robo, Gateway, Shield Battery, and 3rd+ Nexus budgeting.

    Returns (allow_stargate_build, allow_robo_build, allow_gateway_build, allow_shield_battery, allow_expand).
    """
    cyber_ready = UnitID.CYBERNETICSCORE in state.ready_tech
    infra_can_reserve = allow_tech_reserve and tech_reserved_m == 0 and not natural_reserved and not critical_army_shortage

    # Tier 2a: Reserve FleetBeacon ahead of Stargate #3 and WarpGates once >=1 Stargate exists
    need_fleet_beacon = (
        plan.want_fleet_beacon
        and UnitID.FLEETBEACON not in state.ready_tech
        and state.total_stargates >= 1
        and not natural_reserved
    )
    fb_reserved = False
    if need_fleet_beacon:
        if budget.can_afford(300, 200):
            budget.spend(300, 200)
        elif infra_can_reserve and (300 - budget.avail_m) <= 180 and (200 - budget.avail_g) <= 100:
            budget.reserve(300, 200)
            fb_reserved = True

    need_sg = (not natural_reserved) and (not fb_reserved) and cyber_ready and (max(state.total_stargates, state.idle_stargates) < plan.target_stargates)
    # L049/L072/L080: Reserve Stargate #1 even in DEFEND once we bank >=100g (or >=50g on 1 base vs
    # proxy air) and have >=4 combat units, so 50g Stalker warp-ins cannot starve anti-air Stargate #1.
    urgent_sg_gas = 50 if state.total_bases <= 1 else 100
    urgent_first_sg = need_sg and state.total_stargates == 0 and state.vespene >= urgent_sg_gas and total_army >= 4
    allow_sg_build, sg_reserved = _budget_building(
        need_sg,
        150,
        150,
        budget,
        allow_reserve=infra_can_reserve or urgent_first_sg,
        max_min_gap=90 if urgent_first_sg else 60,
        max_gas_gap=(100 if state.total_bases <= 1 else 50) if urgent_first_sg else 40,
    )

    need_robo = (not natural_reserved) and (not fb_reserved) and cyber_ready and (max(state.total_robos, state.idle_robos) < plan.target_robos)
    allow_robo_build, _ = _budget_building(
        need_robo, 150, 100, budget, allow_reserve=infra_can_reserve and not sg_reserved, max_min_gap=60, max_gas_gap=30
    )

    # Tier 2c: 3rd+ Nexus reservation BEFORE extra Gateways & WarpGates (L042/L098/L104).
    # Measure army_supply (Immortals=4, Colossi=6, Archons=4) rather than raw unit count so
    # tech-heavy Protoss armies never wait until 25+ supply for 3rd Nexus or deadlock behind Robo reserves.
    army_supply = sum(
        _effective_count(k, state.unit_counts) * UNIT_COSTS.get(k, (100, 0, 2))[2]
        for k in plan.composition
    )
    if plan.allow_expand and state.total_bases >= 2:
        # L098: Cap required_gates at 6 for 4th-6th Nexus so Stargate/Robo-heavy late-game
        # builds (6-8 Gateways) are never locked out of 5th/6th Nexus until floating 700m.
        required_gates = 3 if state.total_bases == 2 else 6
        min_bypass = 700 if state.total_bases == 2 else 550
        if state.total_gates >= required_gates or state.minerals >= min_bypass:
            allow_expand = True
            if (
                state.total_bases == 2
                and plan.posture != Posture.DEFEND
                and (
                    (state.workers >= 36 and (army_supply >= 16 or total_army >= 8))
                    or total_army >= 10
                    or state.minerals >= 600
                )
            ):
                budget.reserve(400, 0)
            elif (
                tech_reserved_m == 0
                and (army_supply >= 16 or total_army >= 8)
                and (plan.posture != Posture.DEFEND or total_army >= 12)
            ):
                budget.reserve(400, 0)
            elif (
                state.total_bases >= 3
                and plan.posture != Posture.DEFEND
                and (army_supply >= 32 or total_army >= 14)
                and (state.workers >= 52 or state.minerals >= 350 or budget.avail_m >= 200)
            ):
                budget.reserve(400, 0)

    # L029: On 1 base with >=2 Gates, wait for >=4 combat units or >=250m before Gate #3/#4
    one_base_gate_cap = state.total_bases <= 1 and state.total_gates >= 2 and total_army < 4 and state.minerals < 250
    # L104: On 2 bases while saving for 3rd Nexus, cap urgent Gate reservations at 4 Gates
    # (4 Gates + 1 Robo already saturates 2-base income; Gate #5/#6 wait for surplus or 3rd Nexus).
    urgent_gate_cap = 4 if (state.total_bases == 2 and plan.allow_expand) else max(3, state.total_bases * 2 + 1)
    gate_under_cap = (
        state.total_gates < min(plan.target_gateways, urgent_gate_cap)
        and state.pending_gates == 0
        and not one_base_gate_cap
    )
    min_gate_buf = (
        150
        if (plan.freeze_gas_and_tech or state.total_gates < 4 or gate_under_cap)
        else (175 if state.total_gates < 8 else 250)
    )
    allow_gateway_build = False
    if (not natural_reserved) and (not one_base_gate_cap) and state.total_gates < plan.target_gateways and state.pending_gates < 2:
        if budget.avail_m >= min_gate_buf:
            allow_gateway_build = True
            budget.spend(150, 0)
        elif gate_under_cap and infra_can_reserve and state.workers >= 24 and (150 - budget.avail_m) <= 60:
            budget.reserve(150, 0)

    battery_target = max(plan.shield_batteries_target, 1 if (plan.want_shield_battery_at_nat and state.total_bases >= 2) else 0)
    allow_shield_battery = (
        cyber_ready
        and state.existing_batteries < min(3, battery_target)
        and (state.existing_batteries == 0 or total_army >= 3 or budget.avail_m >= 225)
    )

    return allow_sg_build, allow_robo_build, allow_gateway_build, allow_shield_battery, allow_expand


def allocate_production(state: ProductionState, plan: Plan) -> AllocationDecision:
    """Compute a complete, starvation-free production & budget allocation for this step."""
    budget = _Budget(avail_m=state.minerals, avail_g=state.vespene, avail_s=state.supply_left)
    counts = dict(state.unit_counts)
    total_army = sum(_effective_count(k, counts) for k in plan.composition)

    # Tier 0: Non-negotiable survival + natural protection
    idle_robos, train_observer, allow_cyber_rebuild, allow_expand, natural_reserved = _allocate_tier0_essentials(
        state, plan, total_army, budget
    )

    # L079/L083: Reserve FleetBeacon (300m/200g) BEFORE Tier-1 VoidRay/Immortal spending once we have
    # >=1 Stargate, are not actively under DEFEND siege, and have >=14 standing units (or >=450m banked),
    # so mid-game defense never starves while late-game Tempests unlock promptly once stabilized.
    need_fb_priority = (
        (not natural_reserved)
        and plan.want_fleet_beacon
        and UnitID.FLEETBEACON not in state.ready_tech
        and state.total_stargates >= 1
        and plan.posture != Posture.DEFEND
        and (total_army >= 14 or state.minerals >= 450)
    )
    if need_fb_priority:
        if budget.can_afford(300, 200):
            budget.spend(300, 200)
        elif budget.avail_m >= 120 or budget.avail_g >= 100:
            budget.reserve(300, 200)

    # Tier 1: High-tech facility direct training + decoupled reservation (L031/L076 gas-float unlock)
    # L076: Keep tech reservation alive down to 14 workers when >=100g is banked and Stargate/Robo is idle
    # so Banshee/VoidRay worker harass cannot starve Phoenix/Immortal training for minutes.
    allow_tech_reserve = (not plan.freeze_gas_and_tech) and (
        (state.workers >= 24 and (total_army >= 5 or (total_army >= 3 and state.vespene >= 300)))
        or (
            state.workers >= 14
            and state.vespene >= 100
            and total_army >= 4
            and (state.idle_stargates > 0 or state.idle_robos > 0)
        )
    )
    train_robo: list[UnitID] = []
    train_stargate: list[UnitID] = []
    tech_reserved_m = 0
    tech_reserved_g = 0
    if not natural_reserved:
        train_robo, train_stargate, tech_reserved_m, tech_reserved_g = _allocate_tier1_tech(
            state, plan, counts, budget, idle_robos, allow_tech_reserve
        )

    # L025/L049/L080: Critical army survival — allocate idle Gateways BEFORE extra infra/batteries/probes,
    # unless we urgently need Stargate #1 (0 Stargates, >=100g or >=50g on 1 base, >=4 units) to answer air.
    urgent_sg_gas = 50 if state.total_bases <= 1 else 100
    urgent_first_sg = (
        (not natural_reserved)
        and plan.target_stargates >= 1
        and state.total_stargates == 0
        and UnitID.CYBERNETICSCORE in state.ready_tech
        and state.vespene >= urgent_sg_gas
        and total_army >= 4
    )
    critical_army_shortage = (
        (not natural_reserved)
        and (not urgent_first_sg)
        and state.idle_gates > 0
        and (total_army < 4 or (plan.posture == Posture.DEFEND and total_army < 10))
    )
    train_gateway: list[UnitID] = []
    if critical_army_shortage:
        train_gateway, _, _ = _allocate_facility(
            GATEWAY_UNITS, state.idle_gates, plan, state.ready_tech, counts, budget, allow_reserve=allow_tech_reserve, is_gateway=True
        )

    # Tier 2: Planned production infrastructure & 3rd+ expansion
    allow_stargate_build, allow_robo_build, allow_gateway_build, allow_shield_battery, allow_expand = _allocate_tier2_infra(
        state,
        plan,
        total_army,
        budget,
        natural_reserved=natural_reserved,
        allow_tech_reserve=allow_tech_reserve,
        tech_reserved_m=tech_reserved_m,
        critical_army_shortage=critical_army_shortage,
        allow_expand=allow_expand,
    )

    # Unified Worker coordination (L025/L078: only pause Probes in DEFEND when <6 units and >=14 workers)
    defend_worker_pause = plan.posture == Posture.DEFEND and total_army < 6 and state.workers >= 14 and budget.avail_m < 150
    allow_workers = (
        state.workers < plan.target_workers
        and not defend_worker_pause
        and (tech_reserved_m == 0 or state.workers < 26 or budget.avail_m >= 50)
    )

    # Tier 3: Normal Gateway/WarpGate allocation
    if not critical_army_shortage and not natural_reserved and state.idle_gates > 0:
        train_gateway, _, _ = _allocate_facility(
            GATEWAY_UNITS, state.idle_gates, plan, state.ready_tech, counts, budget, allow_reserve=allow_tech_reserve, is_gateway=True
        )

    gw_counts: dict[UnitID, int] = {}
    for u in train_gateway:
        gw_counts[u] = gw_counts.get(u, 0) + 1
    gw_total = float(len(train_gateway))
    gateway_composition = {u: c / gw_total for u, c in gw_counts.items()} if train_gateway else {}

    # Tier 4: Secondary tech & upgrades strictly from remaining unreserved budget
    allow_secondary_tech = (
        (not plan.freeze_gas_and_tech)
        and (not natural_reserved)
        and tech_reserved_m == 0
        and (tech_reserved_g == 0 or state.vespene >= 300)
    )

    return AllocationDecision(
        allow_workers=allow_workers,
        train_observer=train_observer,
        train_robo=tuple(train_robo),
        train_stargate=tuple(train_stargate),
        train_gateway=tuple(train_gateway),
        allow_gateway_spawn=bool(train_gateway),
        gateway_composition=gateway_composition,
        allow_expand=allow_expand,
        allow_cyber_rebuild=allow_cyber_rebuild,
        allow_robo_build=allow_robo_build,
        allow_stargate_build=allow_stargate_build,
        allow_gateway_build=allow_gateway_build,
        allow_secondary_tech=allow_secondary_tech,
        reserved_minerals=budget.res_m,
        reserved_vespene=budget.res_g,
        remaining_minerals=budget.avail_m,
        remaining_vespene=budget.avail_g,
        allow_shield_battery=allow_shield_battery,
        prioritize_gateway_spawn=critical_army_shortage and bool(train_gateway),
    )


def compute_target_gas_buildings(workers: int, townhalls: int, vespene: int, freeze_gas: bool) -> int:
    """Mineral-first Assimilator pacing (L033/L104): saturate minerals first without starving mid-game tech gas."""
    if freeze_gas or workers < 18 or townhalls <= 0 or vespene >= 450:
        return 0
    if workers < 32:
        cap = 2
    elif workers < 36:
        cap = 3 if vespene < 220 else 2
    elif workers < 48:
        cap = 4 if vespene < 280 else 3
    elif workers < 60:
        cap = 6 if vespene < 280 else 4
    else:
        cap = 8 if (townhalls >= 4 and vespene < 300) else 6
    return min(townhalls * 2, cap)


def compute_workers_per_gas(
    minerals: int, vespene: int, freeze_gas: bool, prev: int = 3, workers: int = 40
) -> int:
    """Dynamic gas-probe rebalancing with hysteresis (L059/L090/L104).

    - Early game (workers < 34, 1-2 unsaturated bases before splash tech): keep mineral-first
      rebalancing (150g/<200m -> 2, 340g/<250m -> 1) so early rush defense (Reaper/Cyclone/all-ins)
      never floats 200g while mineral-starved for Stalkers/Gates/Robo.
    - Mid/late game (workers >= 34): preserve 3/gas while saving for 150-250g Protoss tech/units
      (RoboBay, Colossus, Storm, Thermal Lance) and step down only on genuine gas float
      (280g/<180m -> 2, 450g/<220m -> 1) with deadband hysteresis to prevent probe thrashing.
    """
    if freeze_gas:
        if vespene >= 100 and minerals < 250:
            return 0
        if prev == 0 and vespene >= 75 and minerals < 300:
            return 0
    if workers < 34:
        if (vespene >= 340 and minerals < 250) or (prev == 1 and vespene >= 280 and minerals < 290):
            return 1
        if (
            (vespene >= 150 and minerals < 200)
            or vespene >= 700
            or (prev == 2 and ((vespene >= 120 and minerals < 240) or vespene >= 600))
        ):
            return 2
        return 3
    if (vespene >= 450 and minerals < 220) or (prev == 1 and vespene >= 380 and minerals < 280):
        return 1
    if (
        (vespene >= 280 and minerals < 180)
        or vespene >= 750
        or (prev == 2 and ((vespene >= 220 and minerals < 240) or vespene >= 650))
    ):
        return 2
    return 3
