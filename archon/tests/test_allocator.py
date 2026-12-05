"""Gate 1: Systematic Plan + Execution tests across ALL unit types and strategic plans.

Tests both single-step budget invariants and fine-grained closed-loop SC2-tick
simulations (+8..12m per tick, passing through 100m before 125m/150m on every cycle)
across PvT Bio, PvP Anti-Air/VoidRay, PvZ Mass Roach, SkyToss, PvP CIA, 1-Base All-In,
and Low-Eco Recovery to guarantee:
  - No unit type (Colossus, Immortal, Carrier, Tempest, VoidRay, Stalker, Zealot,
    HighTemplar/Archon) is ever starved by cheaper units or deadlocks production.
  - Planned production buildings (Stargates, Robos, Gateways, rebuilt CyberCore)
    scale cleanly under fine-grained income without being starved by 100m Zealots.
"""

import math
import sys
import unittest
from pathlib import Path

ARCHON_DIR = Path(__file__).resolve().parent.parent
if str(ARCHON_DIR) not in sys.path:
    sys.path.insert(0, str(ARCHON_DIR))

from sc2.ids.unit_typeid import UnitTypeId as UnitID

from bot.allocator import (
    GATEWAY_UNITS,
    ProductionState,
    UNIT_COSTS,
    allocate_production,
)
from bot.strategy import compute_plan
from bot.types import EnemyRead, MacroSnapshot, ThreatProfile


def _snap(**overrides) -> MacroSnapshot:
    defaults = dict(
        time=420.0,
        minerals=200,
        vespene=200,
        supply_used=80,
        supply_cap=120,
        supply_left=40,
        workers=50,
        bases=3,
        pending_bases=0,
        gateways=6,
        robos=2,
        stargates=0,
        forges=1,
        has_cyber=True,
        has_twilight=True,
        has_robo_bay=True,
        has_templar=True,
        army_value=2400.0,
        army_supply=30.0,
        opening_complete=True,
        unit_counts={UnitID.STALKER: 6, UnitID.ZEALOT: 6},
        fleet_beacons=0,
    )
    defaults.update(overrides)
    return MacroSnapshot(**defaults)


def _simulate_plan_execution(
    *,
    intel: EnemyRead,
    snap_overrides: dict,
    ready_tech: frozenset[UnitID],
    robos: int,
    stargates: int,
    gates: int,
    income_m_per_sec: int = 38,
    income_g_per_sec: int = 18,
    seconds: int = 120,
    subticks_per_sec: int = 4,
    start_minerals: int = 50,
    start_vespene: int = 150,
    allow_infra_build: bool = False,
) -> tuple[dict[UnitID, int], dict[str, int], int, int]:
    """Fine-grained closed-loop simulator of Strategy -> Allocator -> Facility queues.

    Runs at `subticks_per_sec=4` (~+9m / +4g per tick) so minerals ALWAYS step through
    100m before 125m/150m — catching any cheapest-unit (100m Zealot) starvation bug!
    Returns (final_unit_counts, final_buildings, max_banked_minerals, max_banked_vespene).
    """
    minerals = float(start_minerals)
    vespene = float(start_vespene)
    counts: dict[UnitID, int] = {UnitID.STALKER: 3, UnitID.ZEALOT: 4}
    # Facility cooldown timers (in subticks until slot becomes idle)
    robo_cd = [0] * robos
    sg_cd = [0] * stargates
    gate_cd = [0] * gates
    # Pending construction timers (subticks remaining until building completes)
    pending_robos: list[int] = []
    pending_sgs: list[int] = []
    pending_gates: list[int] = []

    build_secs = {
        UnitID.ZEALOT: 20,
        UnitID.STALKER: 23,
        UnitID.HIGHTEMPLAR: 32,
        UnitID.IMMORTAL: 39,
        UnitID.COLOSSUS: 54,
        UnitID.VOIDRAY: 43,
        UnitID.TEMPEST: 43,
        UnitID.CARRIER: 64,
    }

    dm = income_m_per_sec / float(subticks_per_sec)
    dg = income_g_per_sec / float(subticks_per_sec)
    max_m = int(minerals)
    max_g = int(vespene)

    for _ in range(seconds * subticks_per_sec):
        minerals += dm
        vespene += dg
        robo_cd = [max(0, c - 1) for c in robo_cd]
        sg_cd = [max(0, c - 1) for c in sg_cd]
        gate_cd = [max(0, c - 1) for c in gate_cd]

        # Advance building construction queues
        new_pr = []
        for rem in pending_robos:
            if rem <= 1:
                robo_cd.append(0)
            else:
                new_pr.append(rem - 1)
        pending_robos = new_pr

        new_ps = []
        for rem in pending_sgs:
            if rem <= 1:
                sg_cd.append(0)
            else:
                new_ps.append(rem - 1)
        pending_sgs = new_ps

        new_pg = []
        for rem in pending_gates:
            if rem <= 1:
                gate_cd.append(0)
            else:
                new_pg.append(rem - 1)
        pending_gates = new_pg

        # Auto-morph ready HT pairs into Archons (matching MacroExecutor._morph_archons)
        while counts.get(UnitID.HIGHTEMPLAR, 0) >= 2:
            counts[UnitID.HIGHTEMPLAR] -= 2
            counts[UnitID.ARCHON] = counts.get(UnitID.ARCHON, 0) + 1

        cur_m = int(minerals)
        cur_g = int(vespene)
        total_r = len(robo_cd) + len(pending_robos)
        total_s = len(sg_cd) + len(pending_sgs)
        total_g = len(gate_cd) + len(pending_gates)

        snap_kw = dict(snap_overrides)
        snap_kw.update(
            minerals=cur_m,
            vespene=cur_g,
            robos=total_r,
            stargates=total_s,
            gateways=total_g,
            unit_counts=dict(counts),
            army_supply=sum(counts.get(u, 0) * UNIT_COSTS.get(u, (0, 0, 4))[2] for u in counts),
        )
        plan = compute_plan(_snap(**snap_kw), intel)

        idle_r = sum(1 for c in robo_cd if c == 0)
        idle_s = sum(1 for c in sg_cd if c == 0)
        idle_g = sum(1 for c in gate_cd if c == 0)

        state = ProductionState(
            minerals=cur_m,
            vespene=cur_g,
            supply_left=40,
            idle_robos=idle_r,
            idle_stargates=idle_s,
            idle_gates=idle_g,
            total_gates=total_g,
            pending_gates=len(pending_gates),
            total_bases=snap_kw.get("bases", 3),
            workers=snap_kw.get("workers", 55),
            unit_counts=dict(counts),
            ready_tech=ready_tech,
            total_robos=total_r,
            total_stargates=total_s,
        )
        decision = allocate_production(state, plan)

        # Tier 1: Direct Robo & Stargate trains
        for u in decision.train_robo:
            cm, cg, _ = UNIT_COSTS[u]
            assert minerals >= cm and vespene >= cg, f"Overspent on {u}"
            minerals -= cm
            vespene -= cg
            counts[u] = counts.get(u, 0) + 1
            robo_cd[robo_cd.index(0)] = build_secs.get(u, 40) * subticks_per_sec

        for u in decision.train_stargate:
            cm, cg, _ = UNIT_COSTS[u]
            assert minerals >= cm and vespene >= cg, f"Overspent on {u}"
            minerals -= cm
            vespene -= cg
            counts[u] = counts.get(u, 0) + 1
            sg_cd[sg_cd.index(0)] = build_secs.get(u, 45) * subticks_per_sec

        # Tier 2b/2c: Planned production infrastructure & expansions (matching MacroExecutor)
        built_infra = False
        if allow_infra_build:
            if decision.allow_expand and snap_overrides.get("bases", 3) < plan.target_bases and minerals >= 400:
                minerals -= 400
                snap_overrides = dict(snap_overrides, bases=snap_overrides.get("bases", 3) + 1)
                built_infra = True
            elif decision.allow_stargate_build and minerals >= 150 and vespene >= 150:
                minerals -= 150
                vespene -= 150
                pending_sgs.append(43 * subticks_per_sec)
                built_infra = True
            elif decision.allow_robo_build and minerals >= 150 and vespene >= 100:
                minerals -= 150
                vespene -= 100
                pending_robos.append(46 * subticks_per_sec)
                built_infra = True
            elif decision.allow_gateway_build and minerals >= 150:
                minerals -= 150
                pending_gates.append(46 * subticks_per_sec)
                built_infra = True

        # Tier 3: Execute exact allocated Gateway units (one unit type per tick, matching MacroPlan)
        if not built_infra and decision.train_gateway:
            first_u = decision.train_gateway[0]
            batch = sum(1 for u in decision.train_gateway if u == first_u)
            cm, cg, _ = UNIT_COSTS[first_u]
            for _ in range(batch):
                if 0 in gate_cd and minerals >= cm and vespene >= cg:
                    minerals -= cm
                    vespene -= cg
                    counts[first_u] = counts.get(first_u, 0) + 1
                    gate_cd[gate_cd.index(0)] = build_secs.get(first_u, 22) * subticks_per_sec

        max_m = max(max_m, int(minerals))
        max_g = max(max_g, int(vespene))

    buildings = {
        "robos": len(robo_cd) + len(pending_robos),
        "stargates": len(sg_cd) + len(pending_sgs),
        "gates": len(gate_cd) + len(pending_gates),
    }
    return counts, buildings, max_m, max_g


class AllocatorMultiUnitPlanTests(unittest.TestCase):
    """Verify generic starvation-free execution across every Protoss unit class & strategic plan."""

    def test_pvt_bio_plan_produces_colossi_archons_and_gateway_units_without_starvation(self):
        """PvT Bio plan: Colossus (300/200), Immortal, Archon, Stalker, Zealot all produced cleanly."""
        counts, _, max_m, max_g = _simulate_plan_execution(
            intel=EnemyRead(
                race="Terran",
                seen_bases=3,
                seen_bio=True,
                threat=ThreatProfile(light_ground=0.65, armored_ground=0.35),
            ),
            snap_overrides=dict(bases=3, workers=55, has_robo_bay=True, has_templar=True),
            ready_tech=frozenset({UnitID.CYBERNETICSCORE, UnitID.ROBOTICSBAY, UnitID.TEMPLARARCHIVE}),
            robos=2,
            stargates=0,
            gates=8,
            seconds=150,
        )
        self.assertGreaterEqual(counts.get(UnitID.COLOSSUS, 0), 3, f"Colossus starved: {counts}")
        self.assertGreaterEqual(counts.get(UnitID.IMMORTAL, 0), 2, f"Immortal starved: {counts}")
        self.assertGreaterEqual(counts.get(UnitID.ARCHON, 0), 3, f"Archon starved: {counts}")
        self.assertGreaterEqual(counts.get(UnitID.STALKER, 0), 10, f"Stalker starved by Zealot: {counts}")
        self.assertGreaterEqual(counts.get(UnitID.ZEALOT, 0), 8, f"Zealot starved: {counts}")
        self.assertLess(max_m, 1200, f"Mineral float deadlock: {max_m}")
        self.assertLess(max_g, 900, f"Gas float deadlock: {max_g}")

    def test_pvp_antiair_voidray_plan_scales_stargates_gateways_stalkers_and_voidrays(self):
        """Regression (voidray sparring): fine-grained ticks must scale Stargates/Gateways AND warp Stalkers+VoidRays (not Zealot-loop)."""
        counts, bld, max_m, max_g = _simulate_plan_execution(
            intel=EnemyRead(
                race="Protoss",
                seen_bases=2,
                seen_air_combat=True,
                seen_mass_air=True,
                threat=ThreatProfile(armored_air=1.0),
            ),
            snap_overrides=dict(time=320.0, bases=2, workers=44, has_robo_bay=False, has_templar=False),
            ready_tech=frozenset({UnitID.CYBERNETICSCORE}),
            robos=1,
            stargates=0,
            gates=3,
            income_m_per_sec=32,
            income_g_per_sec=16,
            seconds=140,
            start_minerals=80,
            start_vespene=450,
            allow_infra_build=True,
        )
        self.assertGreaterEqual(bld["stargates"], 2, f"2nd Stargate starved: {bld}")
        self.assertGreaterEqual(bld["gates"], 5, f"Gateways #4-5 starved: {bld}")
        self.assertGreaterEqual(counts.get(UnitID.STALKER, 0), 14, f"Stalkers starved by 100m Zealots: {counts}")
        self.assertGreaterEqual(counts.get(UnitID.VOIDRAY, 0), 3, f"VoidRays starved: {counts}")
        self.assertLessEqual(counts.get(UnitID.ZEALOT, 0), 10, f"Too many useless Zealots vs VoidRays: {counts}")
        self.assertLess(max_m, 1000, f"Mineral float: {max_m}")
        self.assertLess(max_g, 900, f"Gas float: {max_g}")

    def test_pvz_mass_roach_plan_produces_continuous_immortals_on_two_robos(self):
        """PvZ Mass Roach plan: generic allocator protects Immortal (275/100) and scales to 2 Robos."""
        counts, bld, max_m, _ = _simulate_plan_execution(
            intel=EnemyRead(
                race="Zerg",
                seen_bases=3,
                seen_mass_roach=True,
                threat=ThreatProfile(armored_ground=0.85, light_ground=0.15),
            ),
            snap_overrides=dict(bases=3, workers=55, has_robo_bay=False, has_templar=False),
            ready_tech=frozenset({UnitID.CYBERNETICSCORE}),
            robos=1,
            stargates=0,
            gates=4,
            allow_infra_build=True,
        )
        self.assertGreaterEqual(bld["robos"], 2, f"2nd Robo starved: {bld}")
        self.assertGreaterEqual(bld["gates"], 6, f"Gateways starved: {bld}")
        self.assertGreaterEqual(counts.get(UnitID.IMMORTAL, 0), 4, f"Immortal starved: {counts}")
        self.assertGreaterEqual(counts.get(UnitID.STALKER, 0), 10, f"Stalker starved: {counts}")
        self.assertLess(max_m, 1200)

    def test_skytoss_plan_produces_carriers_tempests_and_voidrays_generically(self):
        """SkyToss plan (L006): generic Stargate allocator trains Carrier (350/250), Tempest (250/175), and VoidRay (250/150)."""
        counts, _, max_m, _ = _simulate_plan_execution(
            intel=EnemyRead(
                race="Zerg",
                seen_bases=4,
                seen_greater_spire_or_broodlord=True,
                seen_lurker=True,
                threat=ThreatProfile(armored_air=0.45, long_range_siege=0.40, armored_ground=0.15),
            ),
            snap_overrides=dict(bases=4, workers=66, has_robo_bay=False, has_templar=False, fleet_beacons=1),
            ready_tech=frozenset({UnitID.CYBERNETICSCORE, UnitID.FLEETBEACON}),
            robos=1,
            stargates=3,
            gates=6,
            income_m_per_sec=48,
            income_g_per_sec=26,
            seconds=140,
        )
        self.assertGreaterEqual(counts.get(UnitID.CARRIER, 0), 1, f"Carrier (350/250) starved: {counts}")
        self.assertGreaterEqual(counts.get(UnitID.TEMPEST, 0), 2, f"Tempest (250/175) starved: {counts}")
        self.assertGreaterEqual(counts.get(UnitID.VOIDRAY, 0), 1, f"VoidRay (250/150) starved: {counts}")
        self.assertLess(max_m, 1500)

    def test_pvp_cia_plan_balances_immortals_archons_stalkers_and_zealots(self):
        """PvP CIA plan (L019): morphed Archons count as 2x HT so Immortals, Archons, Stalkers, and Zealots all scale."""
        counts, _, _, max_g = _simulate_plan_execution(
            intel=EnemyRead(
                race="Protoss",
                seen_bases=3,
                threat=ThreatProfile(light_ground=0.45, armored_ground=0.55),
            ),
            snap_overrides=dict(bases=3, workers=55, has_robo_bay=False, has_templar=True),
            ready_tech=frozenset({UnitID.CYBERNETICSCORE, UnitID.TEMPLARARCHIVE}),
            robos=2,
            stargates=0,
            gates=8,
            seconds=140,
        )
        self.assertGreaterEqual(counts.get(UnitID.IMMORTAL, 0), 4, f"PvP Immortals starved: {counts}")
        self.assertGreaterEqual(counts.get(UnitID.ARCHON, 0), 3, f"PvP Archons starved: {counts}")
        self.assertGreaterEqual(counts.get(UnitID.STALKER, 0), 8, f"PvP Stalkers starved: {counts}")
        self.assertGreaterEqual(counts.get(UnitID.ZEALOT, 0), 10, f"PvP Charge Zealots starved: {counts}")
        self.assertLess(max_g, 900)

    def test_cheapest_unit_zealot_at_100m_never_starves_stalker_at_125m(self):
        """Micro-tick invariant: at 100m/500g when Stalker has highest Gateway deficit, wait 25m instead of warping Zealot."""
        plan = compute_plan(
            _snap(time=320.0, bases=2, workers=40, gateways=5, robos=1, minerals=100, vespene=500),
            EnemyRead(race="Protoss", seen_bases=2, seen_mass_air=True),
        )
        state = ProductionState(
            minerals=100,
            vespene=500,
            supply_left=20,
            idle_robos=0,
            idle_stargates=0,
            idle_gates=4,
            total_gates=5,
            pending_gates=0,
            total_bases=2,
            workers=40,
            unit_counts={UnitID.ZEALOT: 4, UnitID.STALKER: 1},
            ready_tech=frozenset({UnitID.CYBERNETICSCORE}),
            total_robos=1,
            total_stargates=2,
        )
        d_100 = allocate_production(state, plan)
        self.assertEqual(d_100.train_gateway, (), f"Zealot sniped 100m away from Stalker: {d_100}")
        self.assertGreaterEqual(d_100.reserved_minerals, 125)

        state_125 = ProductionState(**{**state.__dict__, "minerals": 125})
        d_125 = allocate_production(state_125, plan)
        self.assertEqual(d_125.train_gateway, (UnitID.STALKER,))

    def test_sniped_cybernetics_core_triggers_immediate_rebuild(self):
        """If CyberneticsCore is destroyed mid-game, Tier 0 immediately reserves and schedules rebuild."""
        plan = compute_plan(
            _snap(time=400.0, bases=2, workers=40, gateways=4, minerals=160, vespene=400, has_cyber=False),
            EnemyRead(race="Protoss", seen_bases=2, seen_mass_air=True),
        )
        state = ProductionState(
            minerals=160,
            vespene=400,
            supply_left=20,
            idle_robos=0,
            idle_stargates=0,
            idle_gates=3,
            total_gates=4,
            pending_gates=0,
            total_bases=2,
            workers=40,
            unit_counts={UnitID.ZEALOT: 3},
            ready_tech=frozenset(),
            has_cyber=False,
            has_ready_gate=True,
        )
        d = allocate_production(state, plan)
        self.assertTrue(d.allow_cyber_rebuild)
        self.assertEqual(d.train_gateway, (), "Zealot must not steal 150m needed to rebuild CyberCore")

    def test_one_base_allin_hold_never_starves_emergency_gate_units(self):
        """1-Base All-In / Ling Flood HOLD: freezes tech/expansion and spends 100% on emergency Zealots/Stalkers."""
        plan = compute_plan(
            _snap(time=170.0, bases=1, workers=20, gateways=3, robos=0, minerals=160, vespene=0, opening_complete=True),
            EnemyRead(race="Zerg", seen_bases=2, seen_ling_flood=True),
        )
        state = ProductionState(
            minerals=160,
            vespene=0,
            supply_left=12,
            idle_robos=0,
            idle_stargates=0,
            idle_gates=3,
            total_gates=3,
            pending_gates=0,
            total_bases=1,
            workers=20,
            unit_counts={UnitID.ZEALOT: 2},
            ready_tech=frozenset({UnitID.CYBERNETICSCORE}),
        )
        d = allocate_production(state, plan)
        self.assertFalse(d.allow_expand)
        self.assertFalse(d.allow_secondary_tech)
        self.assertTrue(d.allow_gateway_spawn)
        self.assertTrue(set(d.gateway_composition.keys()).issubset(GATEWAY_UNITS))
        self.assertIn(UnitID.ZEALOT, d.train_gateway)

    def test_gateway_composition_never_contains_unaffordable_or_non_gateway_units(self):
        """Structural contract: Gateway directives only contain affordable Gateway units summing to 1.0."""
        plan = compute_plan(
            _snap(time=480.0, bases=3, workers=40, minerals=200, vespene=20, has_robo_bay=True, has_templar=True),
            EnemyRead(race="Protoss", seen_bases=3),
        )
        state = ProductionState(
            minerals=140,
            vespene=20,
            supply_left=10,
            idle_robos=1,
            idle_stargates=0,
            idle_gates=5,
            total_gates=8,
            pending_gates=0,
            total_bases=3,
            workers=55,
            unit_counts={UnitID.ZEALOT: 5, UnitID.STALKER: 5, UnitID.IMMORTAL: 2},
            ready_tech=frozenset({UnitID.CYBERNETICSCORE, UnitID.ROBOTICSBAY, UnitID.TEMPLARARCHIVE}),
            total_robos=2,
        )
        d = allocate_production(state, plan)
        self.assertTrue(d.allow_gateway_spawn)
        self.assertTrue(math.isclose(sum(d.gateway_composition.values()), 1.0))
        self.assertEqual(set(d.gateway_composition.keys()), {UnitID.ZEALOT})

    def test_supply_and_third_nexus_do_not_block_secondary_tech_or_upgrades(self):
        """Regression: want_supply=True or 3rd-Nexus expansion must never block RoboticsBay/Twilight/UpgradeController."""
        plan = compute_plan(
            _snap(time=320.0, bases=2, workers=44, minerals=350, vespene=200, robos=1, has_robo_bay=False),
            EnemyRead(race="Terran", seen_bases=2, seen_bio=True),
        )
        state = ProductionState(
            minerals=350,
            vespene=200,
            supply_left=6,
            idle_robos=0,
            idle_stargates=0,
            idle_gates=4,
            total_gates=6,
            pending_gates=0,
            total_bases=2,
            workers=44,
            unit_counts={UnitID.STALKER: 6, UnitID.ZEALOT: 4, UnitID.IMMORTAL: 1},
            ready_tech=frozenset({UnitID.CYBERNETICSCORE}),
            want_supply=True,
            total_robos=1,
        )
        d = allocate_production(state, plan)
        self.assertGreater(d.reserved_minerals, 0)
        self.assertTrue(d.allow_secondary_tech)

    def test_defending_thin_army_prioritizes_gateway_units_over_workers_and_extra_batteries(self):
        """L025 (12PoolBot / who): defending with thin army prioritizes Gateway units over workers & Battery #2/#3."""
        plan = compute_plan(
            _snap(time=210.0, bases=1, workers=16, gateways=2, robos=0, minerals=135, vespene=100, opening_complete=True),
            EnemyRead(race="Zerg", seen_bases=2, seen_ling_flood=True, lethal_home_threat=True, home_threat_value=450.0),
        )
        state = ProductionState(
            minerals=135,
            vespene=100,
            supply_left=10,
            idle_robos=0,
            idle_stargates=0,
            idle_gates=2,
            total_gates=2,
            pending_gates=0,
            total_bases=1,
            workers=16,
            unit_counts={UnitID.ZEALOT: 1},
            ready_tech=frozenset({UnitID.CYBERNETICSCORE}),
            existing_batteries=1,
        )
        d = allocate_production(state, plan)
        self.assertTrue(d.prioritize_gateway_spawn)
        self.assertTrue(d.train_gateway, "Idle Gateway must train immediately before workers/extra batteries")
        self.assertFalse(d.allow_workers, "Must not drain last 50m on Probe while defending with 1 unit")
        self.assertFalse(d.allow_shield_battery, "Battery #2 must wait until >=3 combat units or surplus minerals")

    def test_third_nexus_reserves_cleanly_on_fine_grained_ticks_without_warp_starvation(self):
        """L025 (mini-puck): 3rd Nexus reserves at >=200m so 100m/125m WarpGates cannot trap us on 2 bases."""
        plan = compute_plan(
            _snap(time=320.0, bases=2, workers=38, gateways=5, robos=1, minerals=210, vespene=100),
            EnemyRead(race="Protoss", seen_bases=3),
        )
        self.assertTrue(plan.allow_expand)
        minerals = 195
        expanded = False
        for _ in range(40):  # 10s at +8m/subtick
            minerals += 8
            state = ProductionState(
                minerals=minerals,
                vespene=100,
                supply_left=20,
                idle_robos=0,
                idle_stargates=0,
                idle_gates=5,
                total_gates=5,
                pending_gates=0,
                total_bases=2,
                workers=38,
                unit_counts={UnitID.STALKER: 5, UnitID.ZEALOT: 4, UnitID.IMMORTAL: 1},
                ready_tech=frozenset({UnitID.CYBERNETICSCORE}),
                total_robos=1,
            )
            d = allocate_production(state, plan)
            if d.allow_expand and minerals >= 400:
                expanded = True
                break
            if d.train_gateway:
                cm, _, _ = UNIT_COSTS[d.train_gateway[0]]
                minerals -= cm
        self.assertTrue(expanded, f"3rd Nexus starved by WarpGates (ended at {minerals}m)")

    def test_starport_techlab_and_double_starport_trigger_detection_and_air_counter(self):
        """L025 (who): 2-Starport + TechLab unlocks defensive Robo+Observers+Stargate without breaking L004 bio."""
        from types import SimpleNamespace
        from sc2.position import Point2
        from bot.intel import IntelTracker

        tracker = IntelTracker()
        bot = SimpleNamespace(
            time=195.0,
            enemy_race=SimpleNamespace(name="Random"),
            townhalls=[],
            enemy_units=[],
            enemy_structures=[
                SimpleNamespace(type_id=UnitID.COMMANDCENTER, position=Point2((10, 10))),
                SimpleNamespace(type_id=UnitID.FACTORY, position=Point2((12, 12))),
                SimpleNamespace(type_id=UnitID.STARPORT, position=Point2((14, 12))),
                SimpleNamespace(type_id=UnitID.STARPORT, position=Point2((16, 12))),
                SimpleNamespace(type_id=UnitID.STARPORTTECHLAB, position=Point2((14, 10))),
            ],
        )
        intel = tracker.update(bot)
        self.assertTrue(intel.seen_cloak_or_burrow)
        self.assertTrue(intel.seen_mass_air)
        plan = compute_plan(
            _snap(time=210.0, bases=2, workers=26, gateways=3, robos=0, minerals=200, vespene=200),
            intel,
        )
        self.assertGreaterEqual(plan.target_robos, 1)
        self.assertGreaterEqual(plan.want_observers, 2)
        self.assertGreaterEqual(plan.target_stargates, 1)

    def test_probe_skill_pulls_healthy_probes_vs_early_rush_and_evacuates_injured(self):
        """L026 (12PoolBot): ProbeSkill pulls healthy Probes vs mineral-line rush, evacuates injured, and refuses splash."""
        from sc2.position import Point2
        from bot.skills.probe import ProbeSkill
        from bot.types import Posture, SkillContext

        class FakeUnit:
            def __init__(self, tag, uid, pos, shield=1.0, hp=1.0, can_ground=True):
                self.tag = tag
                self.type_id = uid
                self.position = Point2(pos)
                self.shield_percentage = shield
                self.health_percentage = hp
                self.health = 20.0 * hp
                self.shield = 20.0 * shield
                self.can_attack_ground = can_ground
                self.is_cloaked = False
                self.is_revealed = True
                self.orders_issued = []

            def distance_to(self, other):
                p = other.position if hasattr(other, "position") else other
                return self.position.distance_to(p)

            def attack(self, target):
                self.orders_issued.append(("attack", target.tag))

            def move(self, dest):
                self.orders_issued.append(("move", dest))

        home = Point2((20.0, 20.0))
        probes = [FakeUnit(i, UnitID.PROBE, (20.0 + (i % 5), 20.0 + (i // 5))) for i in range(1, 13)]
        probes[0].shield_percentage = 0.2  # injured probe must evacuate
        lings = [FakeUnit(100 + i, UnitID.ZERGLING, (22.0 + i * 0.5, 21.0)) for i in range(4)]
        zealot = FakeUnit(200, UnitID.ZEALOT, (21.0, 21.0))

        ctx = SkillContext(
            bot=None,
            units=probes,
            allies=[zealot],
            enemies=lings,
            target=home,
            retreat_point=home,
            posture=Posture.DEFEND,
            grid=None,
            air_grid=None,
        )
        ProbeSkill().execute(ctx)
        self.assertTrue(any(o[0] == "move" for o in probes[0].orders_issued), "Injured probe must evacuate")
        attackers = [p for p in probes[1:] if any(o[0] == "attack" for o in p.orders_issued)]
        self.assertGreaterEqual(len(attackers), 4, "Healthy probes must pull to defend mineral line")
        self.assertLessEqual(len(attackers), 7, "Must leave >=4 probes mining")

        # Must NEVER pull Probes against Banelings
        probes2 = [FakeUnit(i, UnitID.PROBE, (20.0 + i * 0.2, 20.0)) for i in range(1, 11)]
        banes = [FakeUnit(300 + i, UnitID.BANELING, (22.0, 21.0)) for i in range(3)]
        ctx2 = SkillContext(
            bot=None, units=probes2, allies=[zealot], enemies=banes,
            target=home, retreat_point=home, posture=Posture.DEFEND, grid=None, air_grid=None,
        )
        ProbeSkill().execute(ctx2)
        self.assertEqual(sum(1 for p in probes2 if any(o[0] == "attack" for o in p.orders_issued)), 0)

    def test_heavy_light_swarm_waits_for_splash_or_higher_supply_before_attacking(self):
        """L026 (12PoolBot / Crawler / Bio): don't throw 36-supply non-splash army into massive light swarm."""
        intel = EnemyRead(
            race="Zerg",
            seen_bases=3,
            threat=ThreatProfile(light_ground=0.90, armored_ground=0.10),
        )
        plan_no_splash = compute_plan(
            _snap(time=480.0, bases=2, army_supply=40.0, has_robo_bay=True, unit_counts={UnitID.ZEALOT: 16}),
            intel,
        )
        self.assertEqual(plan_no_splash.attack_supply, 52)
        plan_with_colossus = compute_plan(
            _snap(time=480.0, bases=2, army_supply=40.0, has_robo_bay=True, unit_counts={UnitID.ZEALOT: 14, UnitID.COLOSSUS: 1}),
            intel,
        )
        self.assertEqual(plan_with_colossus.attack_supply, 36)

    def test_proxy_cannon_or_natural_block_triggers_home_defense(self):
        """L026 (Apidae / Enyo): proxy Pylon+PhotonCannon within 28 range triggers lethal_home_threat -> DEFEND."""
        from types import SimpleNamespace
        from sc2.position import Point2
        from bot.intel import IntelTracker

        class FakeTownhalls(list):
            def closest_distance_to(self, u):
                return min(th.position.distance_to(u.position) for th in self)

        tracker = IntelTracker()
        bot = SimpleNamespace(
            time=135.0,
            enemy_race=SimpleNamespace(name="Protoss"),
            townhalls=FakeTownhalls([SimpleNamespace(position=Point2((20.0, 20.0)))]),
            enemy_units=[],
            enemy_structures=[
                SimpleNamespace(type_id=UnitID.PYLON, position=Point2((36.0, 20.0))),
                SimpleNamespace(type_id=UnitID.PHOTONCANNON, position=Point2((37.0, 20.0))),
            ],
        )
        intel = tracker.update(bot)
        self.assertTrue(intel.lethal_home_threat)
        self.assertGreaterEqual(intel.home_threat_value, 400.0)

    def test_standard_macro_zerg_pool_does_not_false_trigger_ling_flood_and_unlatches(self):
        """L028 (who): 16-Hatch/17-Pool at 95s must NOT trigger seen_ling_flood, and early_pool unlatches at 195s if 0 Lings arrive."""
        from types import SimpleNamespace
        from sc2.position import Point2
        from bot.intel import IntelTracker

        tracker = IntelTracker()
        # Standard 16-Hatch / 17-Pool at 95s (2 Hatcheries, Pool 80%)
        bot_macro = SimpleNamespace(
            time=95.0,
            enemy_race=SimpleNamespace(name="Zerg"),
            townhalls=[],
            enemy_units=[],
            enemy_structures=[
                SimpleNamespace(type_id=UnitID.HATCHERY, position=Point2((90.0, 90.0))),
                SimpleNamespace(type_id=UnitID.HATCHERY, position=Point2((110.0, 90.0))),
                SimpleNamespace(type_id=UnitID.SPAWNINGPOOL, position=Point2((92.0, 92.0)), build_progress=0.80),
            ],
        )
        read_macro = tracker.update(bot_macro)
        self.assertFalse(read_macro.seen_ling_flood, "Standard 16-Hatch/17-Pool must not trigger ling flood defense")

        # Even if early_pool latched at 80s, if 0 Lings arrive by 200s it must unlatch
        tracker2 = IntelTracker()
        tracker2.update(SimpleNamespace(
            time=80.0,
            enemy_race=SimpleNamespace(name="Zerg"),
            townhalls=[],
            enemy_units=[],
            enemy_structures=[
                SimpleNamespace(type_id=UnitID.HATCHERY, position=Point2((90.0, 90.0))),
                SimpleNamespace(type_id=UnitID.SPAWNINGPOOL, position=Point2((92.0, 92.0)), build_progress=0.95),
            ],
        ))
        read_unlatch = tracker2.update(SimpleNamespace(
            time=200.0,
            enemy_race=SimpleNamespace(name="Zerg"),
            townhalls=[],
            enemy_units=[],
            enemy_structures=[
                SimpleNamespace(type_id=UnitID.HATCHERY, position=Point2((90.0, 90.0))),
                SimpleNamespace(type_id=UnitID.HATCHERY, position=Point2((110.0, 90.0))),
            ],
        ))
        self.assertFalse(read_unlatch.seen_ling_flood, "False-positive early_pool must unlatch at 200s when 0 Lings arrived")

    def test_minor_midgame_harass_does_not_freeze_third_nexus_expansion(self):
        """L029 (MicroMachine / VeTerran): 2 Banshees (500 val) at 07:30 must not freeze 3rd Nexus when army_value=1800."""
        plan = compute_plan(
            _snap(time=450.0, bases=2, workers=44, gateways=6, army_value=1800.0, army_supply=36.0),
            EnemyRead(race="Terran", seen_bases=3, lethal_home_threat=True, home_threat_value=500.0),
        )
        self.assertTrue(plan.allow_expand, "Minor harass (500 vs 1800 army) must not freeze 3rd Nexus")
        # Genuine major attack (1500 vs 1800 army) MUST still pause expansion
        plan_major = compute_plan(
            _snap(time=450.0, bases=2, workers=44, gateways=6, army_value=1800.0, army_supply=36.0),
            EnemyRead(race="Terran", seen_bases=3, lethal_home_threat=True, home_threat_value=1500.0),
        )
        self.assertFalse(plan_major.allow_expand)

    def test_one_base_does_not_build_third_gateway_ahead_of_first_four_combat_units(self):
        """L029 (12PoolBot): on 1 base with 2 Gateways and 1 Zealot, don't spend 150m on Gate #3 before 4 units."""
        plan = compute_plan(
            _snap(time=160.0, bases=1, workers=20, gateways=2, minerals=160, vespene=60, opening_complete=True),
            EnemyRead(race="Zerg", seen_bases=2, seen_ling_flood=True),
        )
        state = ProductionState(
            minerals=160,
            vespene=60,
            supply_left=10,
            idle_robos=0,
            idle_stargates=0,
            idle_gates=1,
            total_gates=2,
            pending_gates=0,
            total_bases=1,
            workers=20,
            unit_counts={UnitID.ZEALOT: 1},
            ready_tech=frozenset({UnitID.CYBERNETICSCORE}),
        )
        d = allocate_production(state, plan)
        self.assertFalse(d.allow_gateway_build, "Gate #3 must wait until >=4 combat units or >=250m on 1 base")
        self.assertTrue(d.train_gateway, "Idle Gateway must train defender immediately")

    def test_l030_terran_bio_plus_banshees_triggers_stargates_and_phoenixes(self) -> None:
        """L030 (MicroMachine / who): Terran Bio + Banshees / multi-Starport must build Stargates + Phoenixes."""
        snap = MacroSnapshot(
            time=380.0,
            minerals=420,
            vespene=380,
            supply_used=96,
            supply_cap=116,
            supply_left=20,
            workers=42,
            bases=2,
            pending_bases=1,
            gateways=6,
            robos=1,
            stargates=2,
            forges=1,
            has_cyber=True,
            has_twilight=True,
            has_robo_bay=False,
            has_templar=False,
            opening_complete=True,
            army_supply=52.0,
            army_value=2400.0,
            unit_counts={UnitID.STALKER: 12, UnitID.ZEALOT: 8, UnitID.OBSERVER: 1},
        )
        intel = EnemyRead(
            race="Terran",
            seen_bases=2,
            seen_bio=True,
            seen_air_combat=True,
            seen_mass_air=True,
            seen_cloak_or_burrow=True,
            threat=ThreatProfile(light_ground=0.35, light_air=0.45, armored_ground=0.20),
        )
        from bot.strategy import compute_plan

        plan = compute_plan(snap, intel)
        self.assertGreaterEqual(plan.target_stargates, 2, "Must build 2+ Stargates vs Terran Bio+Banshee")
        self.assertGreaterEqual(plan.want_observers, 2, "Must maintain 2+ Observers vs Cloaked Banshees")
        self.assertIn(UnitID.PHOENIX, plan.composition, "Must include Phoenixes vs light_air Banshees")
        self.assertGreater(
            plan.composition[UnitID.PHOENIX],
            plan.composition.get(UnitID.VOIDRAY, 0.0),
            "Phoenix must outrank VoidRay against light_air Banshees",
        )

    def test_l030_l004_preserved_terran_bio_medivac_viking_zero_stargates(self) -> None:
        """L004 non-regression: standard Terran Bio + Medivac + Viking (no combat air) keeps target_stargates == 0."""
        snap = MacroSnapshot(
            time=400.0,
            minerals=350,
            vespene=220,
            supply_used=100,
            supply_cap=120,
            supply_left=20,
            workers=44,
            bases=3,
            pending_bases=0,
            gateways=7,
            robos=1,
            stargates=0,
            forges=1,
            has_cyber=True,
            has_twilight=True,
            has_robo_bay=True,
            has_templar=False,
            opening_complete=True,
            army_supply=56.0,
            army_value=2800.0,
            unit_counts={UnitID.STALKER: 12, UnitID.ZEALOT: 10, UnitID.COLOSSUS: 2},
        )
        intel = EnemyRead(
            race="Terran",
            seen_bases=2,
            seen_bio=True,
            seen_air_combat=True,
            seen_mass_air=False,
            threat=ThreatProfile(light_ground=0.70, armored_ground=0.30, light_air=0.0, armored_air=0.0),
        )
        from bot.strategy import compute_plan

        plan = compute_plan(snap, intel)
        self.assertEqual(plan.target_stargates, 0, "L004: standard Terran Bio+Medivac+Viking must NOT build Stargates")
        self.assertNotIn(UnitID.PHOENIX, plan.composition)

    def test_l030_phoenix_skill_registered(self) -> None:
        """PhoenixSkill must be registered in build_skill_registry for UnitID.PHOENIX."""
        from bot.skills.registry import build_skill_registry

        by_unit, by_name = build_skill_registry()
        self.assertIn(UnitID.PHOENIX, by_unit)
        self.assertIn("phoenix", by_name)

    def test_l031_gas_float_unlocks_robo_reservation_with_three_units(self) -> None:
        """L031 (VeTerran-revived): floating >=300 gas with >=3 units reserves for Immortal instead of starving Robo."""
        plan = compute_plan(
            _snap(
                time=420.0,
                bases=2,
                workers=31,
                minerals=140,
                vespene=520,
                gateways=4,
                robos=1,
                army_value=725.0,
                army_supply=10.0,
                opening_complete=True,
            ),
            EnemyRead(race="Terran", seen_bases=2, lethal_home_threat=True, home_threat_value=900.0),
        )
        state = ProductionState(
            minerals=140,
            vespene=520,
            supply_left=16,
            idle_robos=1,
            idle_stargates=0,
            idle_gates=3,
            total_gates=4,
            pending_gates=0,
            total_bases=2,
            workers=31,
            unit_counts={UnitID.STALKER: 3, UnitID.ZEALOT: 1},
            ready_tech=frozenset({UnitID.CYBERNETICSCORE, UnitID.ROBOTICSFACILITY}),
        )
        d = allocate_production(state, plan)
        self.assertGreaterEqual(d.reserved_minerals, 275, "Idle Robo must reserve 275m for Immortal when floating 520g")
        self.assertEqual(d.train_gateway, (), "WarpGates must not snipe 125m away from Immortal reservation")

    def test_l032_pure_zealot_rush_skips_robo_and_builds_adepts_stalkers(self) -> None:
        """L032 (saycheese): 5-Gate pure Zealot rush skips 150m/100g Robo and builds Adepts + Stalkers."""
        plan = compute_plan(
            _snap(
                time=230.0,
                bases=2,
                workers=24,
                minerals=150,
                vespene=210,
                gateways=3,
                robos=0,
                has_cyber=True,
                opening_complete=True,
            ),
            EnemyRead(
                race="Protoss",
                seen_bases=1,
                seen_one_base_allin=True,
                lethal_home_threat=True,
                home_threat_value=600.0,
                threat=ThreatProfile(light_ground=0.95, armored_ground=0.05),
            ),
        )
        self.assertEqual(plan.target_robos, 0, "Do not spend 150m/100g on Robo while holding pure Zealot rush")
        self.assertGreaterEqual(plan.composition.get(UnitID.ADEPT, 0.0), 0.40)
        self.assertGreaterEqual(plan.composition.get(UnitID.STALKER, 0.0), 0.30)

    def test_l033_mineral_first_gas_pacing(self) -> None:
        """L033 (LoveBuzz / Mr.Moustache / taric): cap at 2 gases below 32w and pause new gas at >=450g."""
        from bot.allocator import compute_target_gas_buildings

        self.assertEqual(compute_target_gas_buildings(22, 2, 120, False), 2, "Never take 3rd/4th gas at 22w")
        self.assertEqual(compute_target_gas_buildings(30, 2, 200, False), 2, "Keep 2 gases until 32w mineral saturation")
        self.assertEqual(compute_target_gas_buildings(36, 2, 180, False), 4, "Unlock 4 gases at >=32w when gas < 300")
        self.assertEqual(compute_target_gas_buildings(38, 3, 500, False), 0, "Pause new Assimilators at >=450g")
        self.assertEqual(compute_target_gas_buildings(64, 4, 150, False), 8, "Scale to 8 gases on 4 bases when gas-hungry")

    def test_l037_ling_flood_unlocks_tech_and_expand_at_14_supply_past_330s(self) -> None:
        """L037 (12PoolBot): past 05:30 with >=14 army supply, unfreeze Twilight/Archons and expand."""
        plan = compute_plan(
            _snap(
                time=350.0, bases=1, workers=21, minerals=120, vespene=360,
                gateways=4, has_cyber=True, army_supply=16.0, army_value=950.0, opening_complete=True,
            ),
            EnemyRead(race="Zerg", seen_bases=2, seen_ling_flood=True, home_threat_value=0.0),
        )
        self.assertFalse(plan.freeze_gas_and_tech, "Must unfreeze tech past 05:30 with 16 army supply")
        self.assertTrue(plan.want_twilight, "Must unlock Twilight -> Archons to spend 360g vs speedlings")
        self.assertTrue(plan.allow_expand, "Must counter-expand once initial ling flood is held")

    def test_l037_natural_shield_battery_triggers_on_early_lethal_threat(self) -> None:
        """L037 (MicroMachine): 02:41 Cyclone/Reaper pressure (lethal_home_threat) immediately demands Nat Battery."""
        plan = compute_plan(
            _snap(time=162.0, bases=2, workers=24, gateways=2, has_cyber=True, opening_complete=True),
            EnemyRead(race="Terran", seen_bases=1, lethal_home_threat=True, home_threat_value=250.0),
        )
        self.assertTrue(plan.want_shield_battery_at_nat)
        self.assertGreaterEqual(plan.shield_batteries_target, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
