"""Gate 1 unit tests for Pillar 2 (OpponentAssessment) and Pillar 5 (BattleOutcomeEstimator)."""

import sys
import unittest
from pathlib import Path

ARCHON_DIR = Path(__file__).resolve().parents[1]
if str(ARCHON_DIR) not in sys.path:
    sys.path.insert(0, str(ARCHON_DIR))

from bot.assessment import assess_opponent  # noqa: E402
from bot.battle_eval import estimate_battle  # noqa: E402
from bot.types import BattleAction, EnemyRead, ThreatProfile  # noqa: E402


class FivePillarTests(unittest.TestCase):
    def test_pillar2_ling_flood_assessment(self) -> None:
        intel = EnemyRead(
            race="Zerg",
            seen_bases=2,
            seen_ling_flood=True,
            threat=ThreatProfile(light_ground=0.90),
        )
        a = assess_opponent(intel, 160.0)
        self.assertEqual(a.archetype, "ling_flood")
        self.assertGreaterEqual(a.cheese_prob, 0.85)
        self.assertIn("vulnerable_to_splash", a.weaknesses)

    def test_pillar2_air_commit_assessment(self) -> None:
        intel = EnemyRead(
            race="Terran",
            seen_bases=2,
            seen_mass_air=True,
            seen_cloak_or_burrow=True,
            threat=ThreatProfile(light_ground=0.35, light_air=0.45, armored_ground=0.20),
        )
        a = assess_opponent(intel, 380.0)
        self.assertEqual(a.archetype, "air_commit")
        self.assertIn("vulnerable_to_phoenix", a.weaknesses)
        self.assertIn("cloaked_or_burrowed_harass", a.predicted_next_actions)

    def test_pillar5_battle_eval_favorable_vs_unfavorable(self) -> None:
        # 2 Colossi + 10 Stalkers vs 25 Marines -> decisive favorable ENGAGE
        win = estimate_battle({"Colossus": 2, "Stalker": 10}, {"Marine": 25})
        self.assertGreaterEqual(win.win_prob, 0.65)
        self.assertEqual(win.action, BattleAction.ENGAGE)

        # 6 Zealots vs 8 Banshees (0 anti-air!) -> severe RETREAT
        loss = estimate_battle({"Zealot": 6}, {"Banshee": 8})
        self.assertLessEqual(loss.win_prob, 0.30)
        self.assertEqual(loss.action, BattleAction.RETREAT)

    def test_pillar5_battle_eval_siege_and_battery_modifiers(self) -> None:
        open_fight = estimate_battle({"Stalker": 8, "Zealot": 6}, {"Marine": 14, "SiegeTankSieged": 2})
        siege_fight = estimate_battle(
            {"Stalker": 8, "Zealot": 6},
            {"Marine": 14, "SiegeTankSieged": 2},
            in_siege_zone=True,
        )
        battery_fight = estimate_battle(
            {"Stalker": 8, "Zealot": 6},
            {"Marine": 14, "SiegeTankSieged": 2},
            near_shield_batteries=2,
        )
        self.assertLess(siege_fight.win_prob, open_fight.win_prob)
        self.assertGreater(battery_fight.win_prob, open_fight.win_prob)

    def test_pillar1_fog_of_war_memory_persistence_pruning_and_ttl(self) -> None:
        from types import SimpleNamespace
        from sc2.ids.unit_typeid import UnitTypeId as UnitID
        from sc2.position import Point2
        from bot.intel import IntelTracker

        class _FakeUnits(list):
            def closest_distance_to(self, u):
                return 50.0

        def _bot(t, enemies, dead=()):
            return SimpleNamespace(
                enemy_race=SimpleNamespace(name="Terran"),
                time=t,
                enemy_units=enemies,
                enemy_structures=[],
                townhalls=_FakeUnits([SimpleNamespace(position=Point2((10.0, 10.0)))]),
                state=SimpleNamespace(dead_units=dead),
                calculate_unit_value=lambda ut: SimpleNamespace(minerals=150, vespene=100),
            )

        tr = IntelTracker()
        u1 = SimpleNamespace(tag=101, type_id=UnitID.BANSHEE, position=Point2((50.0, 50.0)), is_cloaked=False, is_burrowed=False)
        u2 = SimpleNamespace(tag=102, type_id=UnitID.BANSHEE, position=Point2((52.0, 50.0)), is_cloaked=False, is_burrowed=False)

        r1 = tr.update(_bot(300.0, [u1, u2]))
        self.assertEqual(r1.remembered_army_value, 500.0)

        # Units step into fog of war: visible drops to 0, remembered stays 500
        r2 = tr.update(_bot(330.0, []))
        self.assertEqual(r2.enemy_army_value, 0.0)
        self.assertEqual(r2.remembered_army_value, 500.0)

        # u1 dies -> pruned from memory, u2 remains
        r3 = tr.update(_bot(340.0, [], dead=(101,)))
        self.assertEqual(r3.remembered_army_value, 250.0)

        # Past 90s TTL -> u2 expires
        r4 = tr.update(_bot(395.0, []))
        self.assertEqual(r4.remembered_army_value, 0.0)

    def test_pillar1_swarmhost_locust_queen_viper_threat_coverage(self) -> None:
        from types import SimpleNamespace
        from sc2.ids.unit_typeid import UnitTypeId as UnitID
        from sc2.position import Point2
        from bot.intel import IntelTracker

        class _FakeUnits(list):
            def closest_distance_to(self, u):
                return 50.0

        enemies = [
            SimpleNamespace(tag=1, type_id=UnitID.SWARMHOSTMP, position=Point2((60.0, 60.0)), is_cloaked=False, is_burrowed=False),
            SimpleNamespace(tag=2, type_id=UnitID.LOCUSTMP, position=Point2((58.0, 60.0)), is_cloaked=False, is_burrowed=False),
            SimpleNamespace(tag=3, type_id=UnitID.QUEEN, position=Point2((62.0, 60.0)), is_cloaked=False, is_burrowed=False),
            SimpleNamespace(tag=4, type_id=UnitID.VIPER, position=Point2((64.0, 60.0)), is_cloaked=False, is_burrowed=False),
        ]
        bot = SimpleNamespace(
            enemy_race=SimpleNamespace(name="Zerg"),
            time=500.0,
            enemy_units=enemies,
            enemy_structures=[],
            townhalls=_FakeUnits([SimpleNamespace(position=Point2((10.0, 10.0)))]),
            state=SimpleNamespace(dead_units=()),
            calculate_unit_value=lambda ut: SimpleNamespace(minerals=100, vespene=50),
        )
        r = IntelTracker().update(bot)
        self.assertGreater(r.threat.light_ground, 0.0)
        self.assertGreater(r.threat.armored_ground, 0.0)
        self.assertGreater(r.threat.armored_air, 0.0)
        self.assertGreater(r.threat.long_range_siege, 0.0)

    def test_pillar3_concrete_plan_milestones_and_win_prob(self) -> None:
        from bot.strategy import compute_plan
        from bot.types import MacroSnapshot

        snap = MacroSnapshot(
            time=360.0, minerals=200, vespene=180, supply_used=88, supply_cap=108, supply_left=20,
            workers=46, bases=3, pending_bases=0, gateways=6, robos=1, stargates=0, forges=1,
            has_cyber=True, has_twilight=True, has_robo_bay=False, has_templar=False,
            army_value=2400.0, army_supply=42.0, opening_complete=True,
        )
        intel = EnemyRead(
            race="Terran", seen_bases=2, seen_bio=True, seen_mass_air=True,
            threat=ThreatProfile(light_ground=0.30, light_air=0.50, armored_ground=0.20),
        )
        plan = compute_plan(snap, intel)
        self.assertEqual(plan.plan_id, "ANTI_AIR_PHOENIX")
        self.assertGreaterEqual(len(plan.milestones), 2)
        self.assertGreater(plan.win_prob_estimate, 0.50)

    def test_pillar1_budgeted_observer_scouting_respects_detector_floor(self) -> None:
        from bot.scout import should_dispatch_observer_scout

        # Never strip sole Observer (observer_count == 1)
        self.assertFalse(
            should_dispatch_observer_scout(
                observer_count=1, confidence=0.30, time_since_last_scout=90.0, seen_cloak_or_burrow=True, game_time=300.0
            )
        )
        # With 2+ Observers and low confidence, dispatch spare Observer #2
        self.assertTrue(
            should_dispatch_observer_scout(
                observer_count=2, confidence=0.45, time_since_last_scout=20.0, seen_cloak_or_burrow=True, game_time=300.0
            )
        )
        # With high confidence and fresh scout (<45s), conserve Observer
        self.assertFalse(
            should_dispatch_observer_scout(
                observer_count=2, confidence=0.85, time_since_last_scout=20.0, seen_cloak_or_burrow=False, game_time=300.0
            )
        )

    def test_l038_defensive_regroup_prevents_trickle_into_home_siege(self) -> None:
        from bot.combat import should_regroup_home_defense
        from bot.types import Posture

        # 2 Stalkers (4 supply) facing a Sieged Tank outside ramp -> must regroup on high ground
        self.assertTrue(
            should_regroup_home_defense(
                posture=Posture.DEFEND, combat_supply=4.0, home_threat_value=650.0,
                has_home_siege=True, enemies_inside_main=False, near_shield_batteries=1,
            )
        )
        # Once we group 6 Stalkers (12 supply) -> break the contain together!
        self.assertFalse(
            should_regroup_home_defense(
                posture=Posture.DEFEND, combat_supply=12.0, home_threat_value=650.0,
                has_home_siege=True, enemies_inside_main=False, near_shield_batteries=1,
            )
        )
        # If enemies breach our main mineral line -> fight immediately regardless of supply
        self.assertFalse(
            should_regroup_home_defense(
                posture=Posture.DEFEND, combat_supply=4.0, home_threat_value=650.0,
                has_home_siege=True, enemies_inside_main=True, near_shield_batteries=1,
            )
        )

    def test_v2_capital_air_triggers_fleet_beacon_and_tempest_plan(self) -> None:
        from sc2.ids.unit_typeid import UnitTypeId as UnitID
        from bot.strategy import compute_plan
        from bot.types import EnemyRead, MacroSnapshot, ThreatProfile

        snap = MacroSnapshot(
            time=540.0, minerals=400, vespene=350, supply_used=110, supply_cap=140, supply_left=30,
            workers=62, bases=3, pending_bases=0, gateways=8, robos=1, stargates=2, forges=2,
            has_cyber=True, has_twilight=True, has_robo_bay=False, has_templar=False,
            army_value=2400.0, army_supply=48.0, opening_complete=True,
        )
        intel = EnemyRead(
            race="Terran", seen_bases=3, seen_air_combat=True, seen_capital_air=True,
            seen_siege_tanks=True, enemy_army_value=2800.0,
            threat=ThreatProfile(light_ground=0.20, armored_ground=0.35, armored_air=0.30, long_range_siege=0.15),
        )
        plan = compute_plan(snap, intel)
        self.assertEqual(plan.plan_id, "CAPITAL_AIR_TEMPEST")
        self.assertTrue(plan.want_fleet_beacon)
        self.assertFalse(plan.want_robo_bay)
        self.assertFalse(plan.want_templar_archive)
        self.assertGreaterEqual(plan.target_stargates, 2)
        self.assertGreaterEqual(plan.composition.get(UnitID.TEMPEST, 0.0), 0.30)

    def test_v2_strategy_planner_hysteresis_prevents_oscillation(self) -> None:
        from bot.strategy import StrategyPlanner
        from bot.types import EnemyRead, MacroSnapshot, ThreatProfile

        planner = StrategyPlanner(min_hold_s=45.0)
        base_snap = dict(
            minerals=200, vespene=200, supply_used=90, supply_cap=120, supply_left=30,
            workers=52, bases=3, pending_bases=0, gateways=6, robos=1, stargates=2, forges=1,
            has_cyber=True, has_twilight=True, has_robo_bay=False, has_templar=False,
            army_value=1800.0, army_supply=36.0, opening_complete=True,
        )
        # t=360: light air dominant -> ANTI_AIR_PHOENIX
        p1 = planner.step(
            MacroSnapshot(time=360.0, **base_snap),
            EnemyRead(race="Terran", seen_bases=2, seen_air_combat=True, threat=ThreatProfile(light_air=0.35)),
        )
        self.assertEqual(p1.plan_id, "ANTI_AIR_PHOENIX")

        # t=375 (15s later): brief flicker to armored air -> hysteresis holds ANTI_AIR_PHOENIX
        p2 = planner.step(
            MacroSnapshot(time=375.0, **base_snap),
            EnemyRead(race="Terran", seen_bases=2, seen_air_combat=True, threat=ThreatProfile(armored_air=0.35)),
        )
        self.assertEqual(p2.plan_id, "ANTI_AIR_PHOENIX")

        # t=410 (50s later >= 45s): now cleanly switches to ANTI_AIR_VOIDRAY
        p3 = planner.step(
            MacroSnapshot(time=410.0, **base_snap),
            EnemyRead(race="Terran", seen_bases=2, seen_air_combat=True, threat=ThreatProfile(armored_air=0.35)),
        )
        self.assertEqual(p3.plan_id, "ANTI_AIR_VOIDRAY")

        # t=415 (5s later): emergency Battlecruiser scouted -> switches IMMEDIATELY to CAPITAL_AIR_TEMPEST
        p4 = planner.step(
            MacroSnapshot(time=415.0, **base_snap),
            EnemyRead(race="Terran", seen_bases=2, seen_air_combat=True, seen_capital_air=True, threat=ThreatProfile(armored_air=0.40)),
        )
        self.assertEqual(p4.plan_id, "CAPITAL_AIR_TEMPEST")

    def test_v2_tech_branch_discipline_prevents_pvp_triple_split(self) -> None:
        from bot.strategy import compute_plan
        from bot.types import EnemyRead, MacroSnapshot, ThreatProfile

        snap = MacroSnapshot(
            time=420.0, minerals=250, vespene=300, supply_used=100, supply_cap=120, supply_left=20,
            workers=50, bases=3, pending_bases=0, gateways=7, robos=2, stargates=0, forges=1,
            has_cyber=True, has_twilight=True, has_robo_bay=False, has_templar=True,
            army_value=2000.0, army_supply=40.0, opening_complete=True,
        )
        # PvP with TemplarArchive already built + 3 Phoenix harass (low air_share=0.10):
        # must NOT open both RoboticsBay AND Stargate into a 3-way tech split.
        intel = EnemyRead(
            race="Protoss", seen_bases=3, seen_air_combat=True, enemy_army_value=2000.0,
            threat=ThreatProfile(light_ground=0.25, armored_ground=0.65, light_air=0.10),
        )
        plan = compute_plan(snap, intel)
        self.assertFalse(plan.want_robo_bay)
        self.assertEqual(plan.target_stargates, 0)

    def test_v2_siege_penalty_sharper_without_siege_breakers(self) -> None:
        from bot.battle_eval import estimate_battle

        enemy = {"SiegeTankSieged": 4, "Marine": 16}
        no_breakers = estimate_battle({"Stalker": 10, "Zealot": 6}, enemy, in_siege_zone=True)
        with_breakers = estimate_battle({"Stalker": 4, "Immortal": 4, "Tempest": 2}, enemy, in_siege_zone=True)
        self.assertLess(no_breakers.win_prob, with_breakers.win_prob)

    def test_v23_execution_reserves_fleet_beacon_and_third_nexus(self) -> None:
        from sc2.ids.unit_typeid import UnitTypeId as UnitID
        from bot.allocator import ProductionState, allocate_production
        from bot.strategy import compute_plan
        from bot.types import EnemyRead, MacroSnapshot, ThreatProfile

        # 1. Expanding 2->3 bases must not plateau target_workers at 44
        snap = MacroSnapshot(
            time=270.0, minerals=260, vespene=140, supply_used=64, supply_cap=78, supply_left=14,
            workers=42, bases=2, pending_bases=0, gateways=4, robos=1, stargates=0, forges=0,
            has_cyber=True, has_twilight=True, has_robo_bay=False, has_templar=False,
            army_value=1400.0, army_supply=18.0, opening_complete=True,
        )
        plan = compute_plan(snap, EnemyRead(race="Terran", seen_bases=2))
        self.assertTrue(plan.allow_expand)
        self.assertGreaterEqual(plan.target_workers, 48)

        # 2. L042/L064: Allocator reserves 400m for 3rd Nexus once >=10 standing combat units exist
        state_exp = ProductionState(
            minerals=90, vespene=140, supply_left=14,
            idle_robos=0, idle_stargates=0, idle_gates=4, total_gates=4, pending_gates=0,
            total_bases=2, workers=42, unit_counts={UnitID.STALKER: 10},
            ready_tech=frozenset({UnitID.CYBERNETICSCORE, UnitID.TWILIGHTCOUNCIL}),
            total_robos=1, total_stargates=0,
        )
        dec_exp = allocate_production(state_exp, plan)
        self.assertTrue(dec_exp.allow_expand)
        self.assertGreaterEqual(dec_exp.reserved_minerals, 400)
        self.assertEqual(dec_exp.train_gateway, ())

        # 3. FleetBeacon reserves ahead of WarpGates when CAPITAL_AIR_TEMPEST is active
        snap_bc = MacroSnapshot(
            time=540.0, minerals=220, vespene=160, supply_used=110, supply_cap=140, supply_left=30,
            workers=62, bases=3, pending_bases=0, gateways=8, robos=1, stargates=2, forges=2,
            has_cyber=True, has_twilight=True, has_robo_bay=False, has_templar=False,
            army_value=2400.0, army_supply=48.0, opening_complete=True,
        )
        plan_bc = compute_plan(
            snap_bc,
            EnemyRead(race="Terran", seen_bases=3, seen_air_combat=True, seen_capital_air=True,
                      threat=ThreatProfile(armored_air=0.35, armored_ground=0.40)),
        )
        state_bc = ProductionState(
            minerals=220, vespene=160, supply_left=30,
            idle_robos=0, idle_stargates=0, idle_gates=8, total_gates=8, pending_gates=0,
            total_bases=3, workers=62, unit_counts={UnitID.STALKER: 12},
            ready_tech=frozenset({UnitID.CYBERNETICSCORE, UnitID.TWILIGHTCOUNCIL}),
            total_robos=1, total_stargates=2,
        )
        dec_bc = allocate_production(state_bc, plan_bc)
        self.assertGreaterEqual(dec_bc.reserved_minerals, 300)
        self.assertGreaterEqual(dec_bc.reserved_vespene, 200)
        self.assertEqual(dec_bc.train_gateway, ())

    def test_l040_macro_hold_leash_prevents_siege_suicide(self) -> None:
        from types import SimpleNamespace
        from sc2.ids.unit_typeid import UnitTypeId as UnitID
        from sc2.position import Point2
        from bot.combat import SiegeZone, filter_macro_hold_enemies

        th = Point2((20.0, 20.0))
        rally = Point2((23.5, 20.0))
        distant_marine = SimpleNamespace(position=Point2((60.0, 20.0)))
        outside_tank_escort = SimpleNamespace(position=Point2((40.0, 20.0)))  # 20 tiles from TH, inside siege zone
        base_raider = SimpleNamespace(position=Point2((30.0, 20.0)))          # 10 tiles from TH (must engage!)
        outside_siege = SiegeZone(position=Point2((45.0, 20.0)), radius=14.5, unit_type=UnitID.SIEGETANKSIEGED)

        res = filter_macro_hold_enemies(
            [distant_marine, outside_tank_escort, base_raider],
            rally=rally,
            townhall_positions=[th],
            siege_zones=[outside_siege],
        )
        self.assertNotIn(distant_marine, res)
        self.assertNotIn(outside_tank_escort, res)
        self.assertIn(base_raider, res)

    def test_v25_dynamic_workers_per_gas_rebalances_when_mineral_starved(self) -> None:
        from bot.allocator import compute_workers_per_gas

        self.assertEqual(compute_workers_per_gas(300, 120, False), 3)
        self.assertEqual(compute_workers_per_gas(80, 320, False), 2)
        self.assertEqual(compute_workers_per_gas(120, 520, False), 1)
        self.assertEqual(compute_workers_per_gas(90, 220, True), 0)

    def test_l041_scout_loss_cooldown_prevents_observer_feed(self) -> None:
        from bot.scout import should_dispatch_observer_scout

        self.assertFalse(
            should_dispatch_observer_scout(
                observer_count=2,
                confidence=0.40,
                time_since_last_scout=90.0,
                seen_cloak_or_burrow=True,
                game_time=400.0,
                scout_loss_cooldown_active=True,
            )
        )

    def test_l043_minor_late_game_harass_does_not_abort_large_attack(self) -> None:
        from bot.strategy import compute_plan
        from bot.types import EnemyRead, MacroSnapshot, Posture

        snap = MacroSnapshot(
            time=860.0, minerals=200, vespene=100, supply_used=160, supply_cap=196, supply_left=36,
            workers=70, bases=4, pending_bases=0, gateways=10, robos=2, stargates=3, forges=2,
            has_cyber=True, has_twilight=True, has_robo_bay=True, has_templar=False,
            army_value=6000.0, army_supply=80.0, opening_complete=True,
        )
        # 2 Banshees (500 home_threat) vs 6000 standing army -> must stay ATTACK, not full-army DEFEND
        minor = EnemyRead(race="Terran", seen_bases=4, home_threat_value=500.0, lethal_home_threat=True)
        self.assertEqual(compute_plan(snap, minor).posture, Posture.ATTACK)
        # Real 2500-value army push at home -> MUST switch to DEFEND
        major = EnemyRead(race="Terran", seen_bases=4, home_threat_value=2500.0, lethal_home_threat=True)
        self.assertEqual(compute_plan(snap, major).posture, Posture.DEFEND)

    def test_l044_terran_pure_marine_rush_uses_adepts(self) -> None:
        from sc2.ids.unit_typeid import UnitTypeId as UnitID
        from bot.strategy import compute_plan
        from bot.types import EnemyRead, MacroSnapshot, ThreatProfile

        snap = MacroSnapshot(
            time=210.0, minerals=150, vespene=100, supply_used=34, supply_cap=46, supply_left=12,
            workers=26, bases=2, pending_bases=0, gateways=3, robos=0, stargates=0, forges=0,
            has_cyber=True, has_twilight=False, has_robo_bay=False, has_templar=False,
            army_value=450.0, army_supply=6.0, opening_complete=True,
        )
        intel = EnemyRead(
            race="Terran", seen_bases=1, seen_one_base_allin=True, seen_bio=True,
            home_threat_value=600.0, lethal_home_threat=True,
            threat=ThreatProfile(light_ground=1.0),
        )
        plan = compute_plan(snap, intel)
        self.assertGreaterEqual(plan.composition.get(UnitID.ADEPT, 0.0), 0.35)

    def test_l045_no_zealot_mineral_dump_vs_air_and_heavy_rush_regroup(self) -> None:
        from sc2.ids.unit_typeid import UnitTypeId as UnitID
        from bot.combat import should_regroup_home_defense
        from bot.strategy import compute_plan
        from bot.types import EnemyRead, MacroSnapshot, Posture, ThreatProfile

        # 1. Floating 800m / 40g vs Capital Air -> must NOT dump minerals into Zealots (must favor Stalker/Tempest)
        snap = MacroSnapshot(
            time=660.0, minerals=800, vespene=40, supply_used=140, supply_cap=160, supply_left=20,
            workers=66, bases=4, pending_bases=0, gateways=10, robos=1, stargates=3, forges=2,
            has_cyber=True, has_twilight=True, has_robo_bay=False, has_templar=False,
            army_value=3200.0, army_supply=60.0, opening_complete=True, fleet_beacons=1,
        )
        intel = EnemyRead(
            race="Protoss", seen_bases=4, seen_air_combat=True, seen_capital_air=True, seen_tempest=True,
            threat=ThreatProfile(armored_air=0.70, armored_ground=0.30),
        )
        plan = compute_plan(snap, intel)
        self.assertLessEqual(plan.composition.get(UnitID.ZEALOT, 0.0), 0.10)
        self.assertGreaterEqual(plan.composition.get(UnitID.STALKER, 0.0), 0.35)

        # 2. Heavy 600+ Marine rush with only 6 supply of defenders -> regroup on ramp even with Batteries
        self.assertTrue(
            should_regroup_home_defense(
                posture=Posture.DEFEND, combat_supply=6.0, home_threat_value=750.0,
                has_home_siege=False, enemies_inside_main=False, near_shield_batteries=2,
            )
        )

    def test_l046_three_base_tempest_unlocks_fleet_beacon_and_early_gas_zeroing(self) -> None:
        from sc2.ids.unit_typeid import UnitTypeId as UnitID
        from bot.allocator import compute_workers_per_gas
        from bot.strategy import compute_plan
        from bot.types import EnemyRead, MacroSnapshot, ThreatProfile

        snap = MacroSnapshot(
            time=480.0, minerals=300, vespene=250, supply_used=110, supply_cap=140, supply_left=30,
            workers=58, bases=3, pending_bases=0, gateways=7, robos=1, stargates=2, forges=1,
            has_cyber=True, has_twilight=True, has_robo_bay=False, has_templar=False,
            army_value=2200.0, army_supply=44.0, opening_complete=True, fleet_beacons=1,
        )
        intel = EnemyRead(
            race="Protoss", seen_bases=3, seen_air_combat=True, seen_tempest=True,
            threat=ThreatProfile(armored_air=0.60, armored_ground=0.40),
        )
        plan = compute_plan(snap, intel)
        self.assertTrue(plan.want_fleet_beacon)
        self.assertGreaterEqual(plan.composition.get(UnitID.TEMPEST, 0.0), 0.25)
        self.assertEqual(compute_workers_per_gas(80, 120, True), 0)

    def test_l047_one_base_marine_rush_suppresses_robo_and_targets_4_gates(self) -> None:
        from sc2.ids.unit_typeid import UnitTypeId as UnitID
        from bot.strategy import compute_plan
        from bot.types import EnemyRead, MacroSnapshot, ThreatProfile

        # Scouted 1-base pure Marine all-in at 03:30 BEFORE Marines reach our base (home_threat == 0)
        snap = MacroSnapshot(
            time=210.0, minerals=200, vespene=180, supply_used=32, supply_cap=38, supply_left=6,
            workers=22, bases=1, pending_bases=0, gateways=2, robos=0, stargates=0, forges=0,
            has_cyber=True, has_twilight=False, has_robo_bay=False, has_templar=False,
            army_value=400.0, army_supply=8.0, opening_complete=True,
        )
        intel = EnemyRead(
            race="Terran", seen_bases=1, seen_one_base_allin=True, seen_bio=True,
            home_threat_value=0.0,
            threat=ThreatProfile(light_ground=1.0),
        )
        plan = compute_plan(snap, intel)
        self.assertEqual(plan.target_robos, 0)
        self.assertGreaterEqual(plan.target_gateways, 4)
        self.assertGreaterEqual(plan.composition.get(UnitID.ADEPT, 0.0), 0.40)

    def test_l048_observer_detector_avoidance_and_stale_dispatch(self) -> None:
        from sc2.position import Point2
        from bot.scout import compute_detector_avoidance_target, should_dispatch_observer_scout

        # Stale intel (>=60s) dispatches Observer #1 even when confidence is 0.68
        self.assertTrue(
            should_dispatch_observer_scout(
                observer_count=1, confidence=0.68, time_since_last_scout=65.0,
                seen_cloak_or_burrow=False, game_time=300.0,
            )
        )
        # Detector within 11.5 tiles steers Observer away instead of flying into Cannon/Turret
        obs = Point2((50.0, 50.0))
        det = Point2((56.0, 50.0))
        wp = Point2((70.0, 50.0))
        steered = compute_detector_avoidance_target(obs, wp, [det])
        self.assertGreater(steered.distance_to(det), obs.distance_to(det))

    def test_l049_urgent_first_stargate_reserves_in_defend_with_gas_bank(self) -> None:
        from sc2.ids.unit_typeid import UnitTypeId as UnitID
        from bot.allocator import ProductionState, allocate_production
        from bot.types import Plan, Posture

        state = ProductionState(
            minerals=130, vespene=280, supply_left=14,
            idle_robos=0, idle_stargates=0, idle_gates=3,
            total_gates=4, pending_gates=0, total_bases=3, workers=45,
            unit_counts={UnitID.STALKER: 8, UnitID.IMMORTAL: 1},
            ready_tech=frozenset({UnitID.CYBERNETICSCORE, UnitID.ROBOTICSFACILITY}),
            total_robos=1, total_stargates=0, existing_batteries=2,
        )
        plan = Plan(
            posture=Posture.DEFEND, target_workers=66, target_bases=3, allow_expand=False,
            composition={UnitID.PHOENIX: 0.40, UnitID.STALKER: 0.60},
            target_gateways=4, target_robos=1, target_stargates=2, target_forges=0,
            want_twilight=False, want_robo_bay=False, want_observers=2, upgrades=(),
            attack_supply=52, want_shield_battery_at_nat=True, shield_batteries_target=2,
            plan_id="ANTI_AIR_PHOENIX",
        )
        dec = allocate_production(state, plan)
        # Must reserve minerals for Stargate #1 instead of spending them on a 125m Stalker
        self.assertEqual(dec.train_gateway, ())
        self.assertGreaterEqual(dec.reserved_minerals, 150)

    def test_l051_one_base_defense_exits_early_once_rush_cleared(self) -> None:
        from bot.strategy import compute_plan
        from bot.types import EnemyRead, MacroSnapshot

        # t=260s, Cannon Rush cleared (home_threat=0), 16 supply standing army -> must unlock Natural!
        snap = MacroSnapshot(
            time=260.0, minerals=350, vespene=80, supply_used=38, supply_cap=46, supply_left=8,
            workers=22, bases=1, pending_bases=0, gateways=3, robos=0, stargates=0, forges=0,
            has_cyber=True, has_twilight=False, has_robo_bay=False, has_templar=False,
            army_value=900.0, army_supply=16.0, opening_complete=True,
        )
        intel = EnemyRead(race="Protoss", seen_bases=1, seen_one_base_allin=True, home_threat_value=0.0)
        plan = compute_plan(snap, intel)
        self.assertTrue(plan.allow_expand)
        self.assertGreaterEqual(plan.target_bases, 2)

    def test_l053_scout_skips_main_edge_late_and_intel_prunes_empty_bases(self) -> None:
        from types import SimpleNamespace
        from sc2.position import Point2
        from bot.scout import ScoutController

        exps = [Point2((10, 10)), Point2((20, 20)), Point2((30, 30)), Point2((40, 40)), Point2((50, 50))]
        bot_early = SimpleNamespace(
            enemy_start_locations=[Point2((10, 10))],
            expansion_locations_list=exps,
            game_info=SimpleNamespace(map_center=Point2((50, 50))),
            time=300.0,
        )
        bot_late = SimpleNamespace(
            enemy_start_locations=[Point2((10, 10))],
            expansion_locations_list=exps,
            game_info=SimpleNamespace(map_center=Point2((50, 50))),
            time=500.0,
        )
        early_wps = ScoutController._enemy_waypoints(bot_early)
        late_wps = ScoutController._enemy_waypoints(bot_late)
        self.assertEqual(len(early_wps), 5)
        self.assertEqual(len(late_wps), 4)

    def test_l054_one_base_proxy_air_zero_zealots_and_stargate(self) -> None:
        from sc2.ids.unit_typeid import UnitTypeId as UnitID
        from bot.strategy import compute_plan
        from bot.types import EnemyRead, MacroSnapshot, ThreatProfile

        snap = MacroSnapshot(
            time=230.0, minerals=200, vespene=180, supply_used=34, supply_cap=42, supply_left=8,
            workers=22, bases=1, pending_bases=0, gateways=3, robos=0, stargates=0, forges=0,
            has_cyber=True, has_twilight=False, has_robo_bay=False, has_templar=False,
            army_value=600.0, army_supply=10.0, opening_complete=True,
        )
        intel = EnemyRead(
            race="Protoss", seen_bases=1, seen_one_base_allin=True, seen_air_combat=True,
            home_threat_value=600.0,
            threat=ThreatProfile(armored_air=0.80),
        )
        plan = compute_plan(snap, intel)
        self.assertEqual(plan.composition.get(UnitID.ZEALOT, 0.0), 0.0)
        self.assertGreaterEqual(plan.target_stargates, 1)
        self.assertEqual(plan.target_robos, 0)

    def test_l056_pvt_mass_siege_tank_charge_first_and_two_branch_cap(self) -> None:
        from sc2.ids.unit_typeid import UnitTypeId as UnitID
        from sc2.ids.upgrade_id import UpgradeId
        from bot.strategy import compute_plan
        from bot.types import EnemyRead, MacroSnapshot, ThreatProfile

        snap = MacroSnapshot(
            time=480.0, minerals=300, vespene=450, supply_used=120, supply_cap=140, supply_left=20,
            workers=58, bases=3, pending_bases=0, gateways=8, robos=2, stargates=1, forges=2,
            has_cyber=True, has_twilight=True, has_robo_bay=True, has_templar=False,
            army_value=2600.0, army_supply=52.0, opening_complete=True,
        )
        intel = EnemyRead(
            race="Terran", seen_bases=3, seen_siege_tanks=True, seen_air_combat=True,
            threat=ThreatProfile(long_range_siege=0.35, armored_ground=0.45, light_ground=0.20),
        )
        plan = compute_plan(snap, intel)
        self.assertFalse(plan.want_templar_archive)
        self.assertTrue(plan.want_fleet_beacon)
        self.assertEqual(plan.upgrades[1], UpgradeId.BLINKTECH)
        self.assertGreaterEqual(plan.composition.get(UnitID.STALKER, 0.0), 0.30)

    def test_l057_l058_l059_cloaked_banshee_cannons_two_sg_phoenix_and_gas_throttle(self) -> None:
        from sc2.ids.unit_typeid import UnitTypeId as UnitID
        from bot.allocator import compute_workers_per_gas
        from bot.strategy import compute_plan
        from bot.types import EnemyRead, MacroSnapshot, ThreatProfile

        snap = MacroSnapshot(
            time=310.0, minerals=120, vespene=210, supply_used=68, supply_cap=80, supply_left=12,
            workers=42, bases=2, pending_bases=0, gateways=5, robos=1, stargates=1, forges=0,
            has_cyber=True, has_twilight=False, has_robo_bay=False, has_templar=False,
            army_value=1100.0, army_supply=22.0, opening_complete=True,
        )
        intel = EnemyRead(
            race="Terran", seen_bases=2, seen_bio=True, seen_cloak_or_burrow=True, seen_air_combat=True,
            threat=ThreatProfile(light_ground=0.55, light_air=0.30, armored_ground=0.15),
        )
        plan = compute_plan(snap, intel)
        self.assertTrue(plan.want_mineral_line_cannons)
        self.assertGreaterEqual(plan.target_forges, 1)
        self.assertEqual(plan.target_stargates, 2)
        self.assertFalse(plan.want_robo_bay)
        self.assertGreaterEqual(plan.composition.get(UnitID.PHOENIX, 0.0), 0.25)
        self.assertEqual(compute_workers_per_gas(100, 190, False), 2)
        self.assertEqual(compute_workers_per_gas(150, 380, False), 1)

    def test_l061_strategy_planner_unlocks_first_stargate_immediately(self) -> None:
        from bot.strategy import StrategyPlanner
        from bot.types import EnemyRead, MacroSnapshot, ThreatProfile

        planner = StrategyPlanner(min_hold_s=90.0)
        snap1 = MacroSnapshot(
            time=300.0, minerals=200, vespene=180, supply_used=66, supply_cap=80, supply_left=14,
            workers=40, bases=2, pending_bases=0, gateways=5, robos=1, stargates=0, forges=1,
            has_cyber=True, has_twilight=True, has_robo_bay=False, has_templar=False,
            army_value=1100.0, army_supply=22.0, opening_complete=True,
        )
        p1 = planner.step(snap1, EnemyRead(race="Terran", seen_bases=2, seen_bio=True, threat=ThreatProfile(light_ground=1.0)))
        self.assertEqual(p1.target_stargates, 0)
        # 10s later Banshees arrive -> must NOT be frozen for 90s!
        snap2 = MacroSnapshot(
            time=310.0, minerals=200, vespene=180, supply_used=68, supply_cap=80, supply_left=12,
            workers=42, bases=2, pending_bases=0, gateways=5, robos=1, stargates=0, forges=1,
            has_cyber=True, has_twilight=True, has_robo_bay=False, has_templar=False,
            army_value=1100.0, army_supply=22.0, opening_complete=True,
        )
        p2 = planner.step(
            snap2,
            EnemyRead(
                race="Terran", seen_bases=2, seen_bio=True, seen_cloak_or_burrow=True, seen_air_combat=True,
                threat=ThreatProfile(light_ground=0.55, light_air=0.35, armored_ground=0.10),
            ),
        )
        self.assertGreaterEqual(p2.target_stargates, 2)

    def test_l064_army_first_midgame_timing_discipline(self) -> None:
        from bot.strategy import compute_plan
        from bot.types import EnemyRead, MacroSnapshot, ThreatProfile

        # At 05:30 with only 14 army supply, must NOT greed Double Forge + RoboBay + 50 Probes!
        snap = MacroSnapshot(
            time=330.0, minerals=200, vespene=180, supply_used=58, supply_cap=70, supply_left=12,
            workers=42, bases=2, pending_bases=0, gateways=4, robos=1, stargates=0, forges=0,
            has_cyber=True, has_twilight=True, has_robo_bay=False, has_templar=False,
            army_value=800.0, army_supply=14.0, opening_complete=True,
        )
        intel = EnemyRead(race="Terran", seen_bases=2, seen_bio=True, threat=ThreatProfile(light_ground=0.7, armored_ground=0.3))
        plan = compute_plan(snap, intel)
        self.assertEqual(plan.target_forges, 0)
        self.assertFalse(plan.want_robo_bay)
        self.assertLessEqual(plan.target_workers, 44)

    def test_l065_l066_l067_pvt_colossus_phoenix_two_branch_and_proxy_air_unfreeze(self) -> None:
        from sc2.ids.unit_typeid import UnitTypeId as UnitID
        from bot.strategy import compute_plan
        from bot.types import EnemyRead, MacroSnapshot, ThreatProfile

        # 1. L065: With RoboBay already built vs Banshees+Marines, Colossus weight stays >=0.18 and TemplarArchive blocked
        snap_pvt = MacroSnapshot(
            time=450.0, minerals=200, vespene=450, supply_used=96, supply_cap=110, supply_left=14,
            workers=52, bases=3, pending_bases=0, gateways=6, robos=1, stargates=1, forges=1,
            has_cyber=True, has_twilight=True, has_robo_bay=True, has_templar=False,
            army_value=1800.0, army_supply=36.0, opening_complete=True,
        )
        intel_pvt = EnemyRead(
            race="Terran", seen_bases=3, seen_bio=True, seen_cloak_or_burrow=True, seen_air_combat=True,
            seen_siege_tanks=True,
            threat=ThreatProfile(light_ground=0.45, light_air=0.20, long_range_siege=0.20, armored_ground=0.15),
        )
        p_pvt = compute_plan(snap_pvt, intel_pvt)
        self.assertFalse(p_pvt.want_templar_archive)
        self.assertGreaterEqual(p_pvt.composition.get(UnitID.COLOSSUS, 0.0), 0.15)

        # 2. L066: 1-base proxy VoidRay+Battery unfreezes gas/tech so Stargate #1 builds immediately
        snap_proxy = MacroSnapshot(
            time=220.0, minerals=160, vespene=160, supply_used=34, supply_cap=42, supply_left=8,
            workers=22, bases=1, pending_bases=0, gateways=3, robos=0, stargates=0, forges=0,
            has_cyber=True, has_twilight=False, has_robo_bay=False, has_templar=False,
            army_value=600.0, army_supply=10.0, opening_complete=True,
        )
        p_proxy = compute_plan(
            snap_proxy,
            EnemyRead(race="Protoss", seen_bases=1, seen_one_base_allin=True, seen_air_combat=True, home_threat_value=500.0),
        )
        self.assertFalse(p_proxy.freeze_gas_and_tech)
        self.assertEqual(p_proxy.target_stargates, 1)

    def test_l068_base_defense_prioritizes_main_ground_assault_over_lone_air_harass(self) -> None:
        from types import SimpleNamespace
        from sc2.position import Point2
        from bot.combat import select_base_defense_target

        main_th = Point2((20.0, 20.0))
        nat_th = Point2((40.0, 40.0))
        lone_banshee = SimpleNamespace(position=Point2((22.0, 20.0)), is_flying=True, supply_cost=3)
        tanks_and_marines = [
            SimpleNamespace(position=Point2((48.0, 48.0)), is_flying=False, supply_cost=3),
            SimpleNamespace(position=Point2((49.0, 48.0)), is_flying=False, supply_cost=3),
            SimpleNamespace(position=Point2((50.0, 47.0)), is_flying=False, supply_cost=1),
            SimpleNamespace(position=Point2((50.0, 49.0)), is_flying=False, supply_cost=1),
            SimpleNamespace(position=Point2((48.0, 50.0)), is_flying=False, supply_cost=1),
        ]
        chosen = select_base_defense_target([lone_banshee, *tanks_and_marines], [main_th, nat_th])
        self.assertLess(chosen.distance_to(Point2((49.0, 48.0))), 5.0)

    def test_l070_mass_air_strips_zealot_completely(self) -> None:
        from sc2.ids.unit_typeid import UnitTypeId as UnitID
        from bot.strategy import compute_plan
        from bot.types import EnemyRead, MacroSnapshot, ThreatProfile

        snap = MacroSnapshot(
            time=400.0, minerals=700, vespene=30, supply_used=50, supply_cap=64, supply_left=14,
            workers=22, bases=1, pending_bases=0, gateways=4, robos=0, stargates=1, forges=0,
            has_cyber=True, has_twilight=False, has_robo_bay=False, has_templar=False,
            army_value=1000.0, army_supply=20.0, opening_complete=True,
        )
        intel = EnemyRead(
            race="Protoss", seen_bases=1, seen_mass_air=True, seen_air_combat=True,
            threat=ThreatProfile(armored_air=0.90),
        )
        plan = compute_plan(snap, intel)
        self.assertNotIn(UnitID.ZEALOT, plan.composition)

    def test_l072_l073_l074_sprint9_cloak_pvt_zealot_cap_and_3rd_battery(self) -> None:
        from sc2.ids.unit_typeid import UnitTypeId as UnitID
        from bot.allocator import ProductionState, allocate_production
        from bot.strategy import compute_plan
        from bot.types import EnemyRead, MacroSnapshot, Plan, Posture, ThreatProfile

        # L073 + L074: Early/mid PvT on 3 bases before RoboBay caps slow Zealot <=0.13 and targets 2 Batteries
        snap_pvt = MacroSnapshot(
            time=312.0, minerals=120, vespene=220, supply_used=68, supply_cap=80, supply_left=12,
            workers=45, bases=3, pending_bases=0, gateways=5, robos=1, stargates=0, forges=0,
            has_cyber=True, has_twilight=True, has_robo_bay=False, has_templar=False,
            army_value=1400.0, army_supply=22.0, opening_complete=True,
        )
        intel_pvt = EnemyRead(
            race="Terran", seen_bases=2, seen_bio=True,
            threat=ThreatProfile(light_ground=0.75, armored_ground=0.25),
        )
        plan_pvt = compute_plan(snap_pvt, intel_pvt)
        self.assertEqual(plan_pvt.shield_batteries_target, 2)

        # L072: Urgent Stargate #1 reserves at 110g in DEFEND so 50g Stalker warp-ins cannot starve it
        state = ProductionState(
            minerals=130, vespene=110, supply_left=14,
            idle_robos=0, idle_stargates=0, idle_gates=3,
            total_gates=4, pending_gates=0, total_bases=2, workers=36,
            unit_counts={UnitID.STALKER: 8},
            ready_tech=frozenset({UnitID.CYBERNETICSCORE, UnitID.ROBOTICSFACILITY}),
            total_robos=1, total_stargates=0, existing_batteries=1,
        )
        plan_sg = Plan(
            posture=Posture.DEFEND, target_workers=44, target_bases=2, allow_expand=False,
            composition={UnitID.PHOENIX: 0.50, UnitID.STALKER: 0.50},
            target_gateways=4, target_robos=1, target_stargates=2, target_forges=0,
            want_twilight=False, want_robo_bay=False, want_observers=2, upgrades=(),
            attack_supply=48, want_shield_battery_at_nat=True, shield_batteries_target=1,
            plan_id="ANTI_AIR_PHOENIX",
        )
        dec = allocate_production(state, plan_sg)
        self.assertEqual(dec.train_gateway, ())
        self.assertGreaterEqual(dec.reserved_vespene, 150)

    def test_l076_l077_l078_sprint10_stargate_reserve_colossus_range_and_probe_recovery(self) -> None:
        from sc2.ids.unit_typeid import UnitTypeId as UnitID
        from sc2.ids.upgrade_id import UpgradeId
        from bot.allocator import ProductionState, allocate_production
        from bot.strategy import compute_plan
        from bot.types import EnemyRead, MacroSnapshot, Plan, Posture, ThreatProfile

        # 1. L077: PvT vs Siege Tanks on 3 bases with RoboBay queues EXTENDEDTHERMALLANCE ahead of CHARGE and attacks at 48
        snap = MacroSnapshot(
            time=450.0, minerals=250, vespene=200, supply_used=100, supply_cap=120, supply_left=20,
            workers=56, bases=3, pending_bases=0, gateways=7, robos=2, stargates=0, forges=1,
            has_cyber=True, has_twilight=True, has_robo_bay=True, has_templar=False,
            army_value=2400.0, army_supply=44.0, opening_complete=True,
        )
        intel = EnemyRead(
            race="Terran", seen_bases=3, seen_bio=True, seen_siege_tanks=True,
            threat=ThreatProfile(light_ground=0.45, armored_ground=0.35, long_range_siege=0.20),
        )
        plan = compute_plan(snap, intel)
        self.assertEqual(plan.attack_supply, 48)
        self.assertLess(
            plan.upgrades.index(UpgradeId.EXTENDEDTHERMALLANCE),
            plan.upgrades.index(UpgradeId.CHARGE),
        )

        # 2. L076 + L078: At 18 workers with 200g banked and idle Stargate, reserve for Phoenix AND allow Probe recovery (>=6 units)
        state = ProductionState(
            minerals=100, vespene=200, supply_left=12,
            idle_robos=0, idle_stargates=1, idle_gates=3,
            total_gates=4, pending_gates=0, total_bases=2, workers=18,
            unit_counts={UnitID.STALKER: 7},
            ready_tech=frozenset({UnitID.CYBERNETICSCORE, UnitID.STARGATE}),
            total_robos=1, total_stargates=1, existing_batteries=1,
        )
        plan_sg = Plan(
            posture=Posture.DEFEND, target_workers=44, target_bases=2, allow_expand=False,
            composition={UnitID.PHOENIX: 0.50, UnitID.STALKER: 0.50},
            target_gateways=4, target_robos=1, target_stargates=2, target_forges=0,
            want_twilight=False, want_robo_bay=False, want_observers=2, upgrades=(),
            attack_supply=48, want_shield_battery_at_nat=True, shield_batteries_target=1,
            plan_id="ANTI_AIR_PHOENIX",
        )
        dec = allocate_production(state, plan_sg)
        self.assertGreaterEqual(dec.reserved_minerals, 150)
        self.assertTrue(dec.allow_workers)

    def test_l079_l080_l081_sprint11_fleetbeacon_priority_1base_sg_and_late_scout(self) -> None:
        from types import SimpleNamespace
        from sc2.ids.unit_typeid import UnitTypeId as UnitID
        from sc2.position import Point2
        from bot.allocator import ProductionState, allocate_production
        from bot.scout import ScoutController
        from bot.types import Plan, Posture

        # 1. L079: FleetBeacon reserves 300m/200g BEFORE Tier-1 VoidRay training
        state_fb = ProductionState(
            minerals=260, vespene=160, supply_left=20,
            idle_robos=1, idle_stargates=2, idle_gates=4,
            total_gates=8, pending_gates=0, total_bases=4, workers=68,
            unit_counts={UnitID.STALKER: 10, UnitID.IMMORTAL: 3, UnitID.VOIDRAY: 4},
            ready_tech=frozenset({UnitID.CYBERNETICSCORE, UnitID.ROBOTICSFACILITY, UnitID.STARGATE}),
            total_robos=2, total_stargates=2, existing_batteries=2,
        )
        plan_fb = Plan(
            posture=Posture.MACRO, target_workers=70, target_bases=4, allow_expand=False,
            composition={UnitID.TEMPEST: 0.35, UnitID.VOIDRAY: 0.25, UnitID.STALKER: 0.40},
            target_gateways=8, target_robos=2, target_stargates=2, target_forges=2,
            want_twilight=True, want_robo_bay=False, want_fleet_beacon=True, want_observers=1,
            upgrades=(), attack_supply=48,
        )
        dec_fb = allocate_production(state_fb, plan_fb)
        self.assertEqual(dec_fb.train_stargate, ())
        self.assertGreaterEqual(dec_fb.reserved_minerals, 300)
        self.assertGreaterEqual(dec_fb.reserved_vespene, 200)

        # 2. L080: 1-base proxy air reserves gas for Stargate #1 at 65g instead of spending 50g on Stalker
        state_1b = ProductionState(
            minerals=140, vespene=65, supply_left=10,
            idle_robos=0, idle_stargates=0, idle_gates=3,
            total_gates=3, pending_gates=0, total_bases=1, workers=22,
            unit_counts={UnitID.STALKER: 5},
            ready_tech=frozenset({UnitID.CYBERNETICSCORE}),
            total_robos=0, total_stargates=0, existing_batteries=3,
        )
        plan_1b = Plan(
            posture=Posture.HOLD, target_workers=22, target_bases=1, allow_expand=False,
            composition={UnitID.STALKER: 0.55, UnitID.VOIDRAY: 0.45},
            target_gateways=3, target_robos=0, target_stargates=1, target_forges=0,
            want_twilight=False, want_robo_bay=False, want_observers=0, upgrades=(),
            attack_supply=46, freeze_gas_and_tech=False,
        )
        dec_1b = allocate_production(state_1b, plan_1b)
        self.assertEqual(dec_1b.train_gateway, ())
        self.assertGreaterEqual(dec_1b.reserved_vespene, 150)

        # 3. L081: Late-game Observer waypoints include 5th & 6th expansions (6 total waypoints)
        exps = [Point2((10 * i, 10 * i)) for i in range(1, 9)]
        bot_late = SimpleNamespace(
            enemy_start_locations=[exps[0]],
            expansion_locations_list=exps,
            game_info=SimpleNamespace(map_center=Point2((50, 50))),
            time=500.0,
        )
        self.assertEqual(len(ScoutController._enemy_waypoints(bot_late)), 6)

    def test_l082_l083_l084_l085_sprint12_systematic_online_fixes(self) -> None:
        from sc2.ids.unit_typeid import UnitTypeId as UnitID
        from sc2.ids.upgrade_id import UpgradeId
        from bot.allocator import ProductionState, allocate_production
        from bot.battle_eval import estimate_battle
        from bot.strategy import compute_plan
        from bot.types import EnemyRead, MacroSnapshot, Plan, Posture, ThreatProfile

        # 1. L082: 15 Photon Cannons + 5 Shield Batteries + 5 Colossi must NOT look winnable to BattleEval
        est = estimate_battle(
            {"Zealot": 10, "Stalker": 10, "Immortal": 4},
            {"PhotonCannon": 15, "ShieldBattery": 5, "Colossus": 5, "Immortal": 4},
        )
        self.assertLess(est.win_prob, 0.35)

        # 2. L083: Unconditional CyberCore reserve even at 40m (prevents 7m zero-CyberCore deadlock)
        state_cyb = ProductionState(
            minerals=40, vespene=200, supply_left=10,
            idle_robos=0, idle_stargates=0, idle_gates=2,
            total_gates=2, pending_gates=0, total_bases=2, workers=24,
            unit_counts={UnitID.ZEALOT: 2},
            ready_tech=frozenset(),
            has_cyber=False, has_ready_gate=True,
        )
        plan_cyb = Plan(
            posture=Posture.MACRO, target_workers=44, target_bases=2, allow_expand=False,
            composition={UnitID.STALKER: 0.6, UnitID.ZEALOT: 0.4},
            target_gateways=4, target_robos=1, target_stargates=0, target_forges=0,
            want_twilight=False, want_robo_bay=False, want_observers=1, upgrades=(),
            attack_supply=48,
        )
        dec_cyb = allocate_production(state_cyb, plan_cyb)
        self.assertGreaterEqual(dec_cyb.reserved_minerals, 150)

        # 3. L084: PvP 3-base unlocks RoboBay alongside TemplarArchive; PvZ 14 Mutas unlocks 2 Stargates; PSISTORMTECH queued
        snap_pvp = MacroSnapshot(
            time=450.0, minerals=200, vespene=250, supply_used=100, supply_cap=120, supply_left=20,
            workers=56, bases=3, pending_bases=0, gateways=7, robos=2, stargates=0, forges=1,
            has_cyber=True, has_twilight=True, has_robo_bay=False, has_templar=True,
            army_value=2400.0, army_supply=44.0, opening_complete=True,
        )
        plan_pvp = compute_plan(snap_pvp, EnemyRead(race="Protoss", seen_bases=3, seen_splash=True))
        self.assertTrue(plan_pvp.want_robo_bay)

        snap_pvz = MacroSnapshot(
            time=480.0, minerals=200, vespene=250, supply_used=100, supply_cap=120, supply_left=20,
            workers=56, bases=3, pending_bases=0, gateways=7, robos=2, stargates=0, forges=1,
            has_cyber=True, has_twilight=True, has_robo_bay=True, has_templar=True,
            army_value=2400.0, army_supply=44.0, opening_complete=True,
        )
        plan_pvz = compute_plan(
            snap_pvz,
            EnemyRead(
                race="Zerg", seen_bases=4, seen_air_combat=True,
                threat=ThreatProfile(light_ground=0.50, light_air=0.30, armored_ground=0.20),
            ),
        )
        self.assertEqual(plan_pvz.target_stargates, 2)
        self.assertIn(UpgradeId.PSISTORMTECH, plan_pvz.upgrades)

    def test_l087_l088_l089_l090_sprint13b_systematic_five_pillars(self) -> None:
        """L087-L090: 2-base Zerg no false early_pool, Hallucination Phoenix scout, tighter gas balance."""
        from types import SimpleNamespace
        from sc2.ids.ability_id import AbilityId
        from sc2.ids.unit_typeid import UnitTypeId as UnitID
        from sc2.position import Point2
        from bot.allocator import compute_workers_per_gas, compute_target_gas_buildings
        from bot.intel import IntelTracker
        from bot.scout import ScoutController

        # 1. L087: 2-base Hatch-First Zerg with Pool at t=82s must NOT trigger seen_ling_flood
        intel = IntelTracker()
        pool = SimpleNamespace(type_id=UnitID.SPAWNINGPOOL, build_progress=0.95, position=Point2((100, 100)))
        bot_2b = SimpleNamespace(time=82.0)
        intel._update_latches(
            bot_2b, enemy_structs=[pool], enemy_gates=0, enemy_factories=0,
            enemy_starports=0, enemy_barracks=0, enemy_army_val=0.0,
            enemy_air_val=0.0, enemy_ground_val=0.0,
            home_threat_val=0.0, mass_air_now=0, roach_now=0, ling_now=0, seen_bases=2,
        )
        self.assertFalse(intel._seen_ling_flood)
        # While true 1-base 12-Pool (seen_bases=1) MUST still trigger seen_ling_flood
        intel_1b = IntelTracker()
        intel_1b._update_latches(
            bot_2b, enemy_structs=[pool], enemy_gates=0, enemy_factories=0,
            enemy_starports=0, enemy_barracks=0, enemy_army_val=0.0,
            enemy_air_val=0.0, enemy_ground_val=0.0,
            home_threat_val=0.0, mass_air_now=0, roach_now=0, ling_now=0, seen_bases=1,
        )
        self.assertTrue(intel_1b._seen_ling_flood)

        # 2. L089: ScoutController casts HALLUCINATION_PHOENIX when Sentry has >=75 energy
        calls = []
        class _FakeUnits(list):
            @property
            def ready(self):
                return self
        class _FakeSentry:
            energy = 80
            def __call__(self, ab):
                calls.append(ab)
        fake_bot = SimpleNamespace(
            time=200.0,
            units=lambda uid: _FakeUnits([_FakeSentry()] if uid == UnitID.SENTRY else []),
            enemy_start_locations=[Point2((120, 120))],
            expansion_locations_list=[Point2((120, 120)), Point2((100, 100))],
            game_info=SimpleNamespace(map_center=Point2((80, 80))),
        )
        sc = ScoutController()
        sc._step_hallucination_scout(fake_bot)
        self.assertEqual(calls, [AbilityId.HALLUCINATION_PHOENIX])

        # 3. L090: Tighter gas probe rebalancing pulls probes to minerals at 150g/<200m and 340g/<250m
        self.assertEqual(compute_workers_per_gas(minerals=160, vespene=160, freeze_gas=False), 2)
        self.assertEqual(compute_workers_per_gas(minerals=200, vespene=350, freeze_gas=False), 1)
        self.assertEqual(compute_target_gas_buildings(workers=44, townhalls=2, vespene=350, freeze_gas=False), 0)

    def test_l091_l092_l093_sprint14_comp_l1_and_late_hold_guard(self) -> None:
        """L091-L093: No late HOLD_LING_FLOOD, Tier-1 over-allocation cap, buildable FleetBeacon & anti-Viking weights."""
        from sc2.ids.unit_typeid import UnitTypeId as UnitID
        from bot.allocator import ProductionState, allocate_production
        from bot.strategy import compute_plan
        from bot.types import EnemyRead, MacroSnapshot, Plan, Posture, ThreatProfile

        # 1. L091: Late-game (t=900s) with seen_ling_flood and 1 base must NOT re-enter HOLD_LING_FLOOD
        snap_late = MacroSnapshot(
            time=900.0, minerals=400, vespene=200, supply_used=40, supply_cap=80, supply_left=40,
            workers=20, bases=1, pending_bases=0, gateways=4, robos=1, stargates=0, forges=1,
            has_cyber=True, has_twilight=True, has_robo_bay=True, has_templar=False,
            army_value=800.0, army_supply=10.0, opening_complete=True,
        )
        plan_late = compute_plan(snap_late, EnemyRead(race="Zerg", seen_bases=4, seen_ling_flood=True))
        self.assertNotEqual(plan_late.plan_id, "HOLD_LING_FLOOD")

        # 2. L092: Idle Stargate must NOT keep training VoidRays when VoidRays are already >14% over target
        state_over = ProductionState(
            minerals=350, vespene=250, supply_left=16,
            idle_robos=0, idle_stargates=1, idle_gates=2,
            total_gates=4, pending_gates=0, total_bases=3, workers=50,
            unit_counts={UnitID.VOIDRAY: 5, UnitID.STALKER: 2},  # 2000v VoidRay = 85% vs 10% target!
            ready_tech=frozenset({UnitID.CYBERNETICSCORE, UnitID.STARGATE}),
            has_cyber=True, has_ready_gate=True,
        )
        plan_over = Plan(
            posture=Posture.MACRO, target_workers=60, target_bases=3, allow_expand=False,
            composition={UnitID.STALKER: 0.70, UnitID.ZEALOT: 0.20, UnitID.VOIDRAY: 0.10},
            target_gateways=6, target_robos=1, target_stargates=1, target_forges=1,
            want_twilight=False, want_robo_bay=False, want_observers=0, upgrades=(),
            attack_supply=48,
        )
        dec_over = allocate_production(state_over, plan_over)
        self.assertEqual(dec_over.train_stargate, ())

        # 3. L093: Against capital air + mass Vikings (armored_air>=0.20), keep Stalker >= 0.38 alongside Tempest >= 0.30.
        snap_fb = MacroSnapshot(
            time=600.0, minerals=300, vespene=250, supply_used=110, supply_cap=130, supply_left=20,
            workers=58, bases=3, pending_bases=0, gateways=7, robos=1, stargates=2, forges=1,
            has_cyber=True, has_twilight=True, has_robo_bay=True, has_templar=False,
            army_value=2600.0, army_supply=48.0, opening_complete=True, fleet_beacons=1,
        )
        plan_fb = compute_plan(
            snap_fb,
            EnemyRead(race="Terran", seen_bases=4, seen_capital_air=True,
                      threat=ThreatProfile(armored_air=0.35, light_ground=0.35, armored_ground=0.30)),
        )
        self.assertGreaterEqual(plan_fb.composition.get(UnitID.STALKER, 0.0), 0.38)
        self.assertGreaterEqual(plan_fb.composition.get(UnitID.TEMPEST, 0.0), 0.30)

    def test_l094_l095_sprint15_early_rush_and_proxy_defense(self) -> None:
        """L094-L095: Immediate 2-base Zerg ling_flood unlatch & early Probe pull vs warping-in proxy Cannons."""
        from types import SimpleNamespace
        from sc2.ids.unit_typeid import UnitTypeId as UnitID
        from sc2.position import Point2
        from bot.combat import select_proxy_defense_assignments
        from bot.intel import IntelTracker

        # 1. L094: Main-first scout latches seen_ling_flood at t=67s (seen_bases=1), then immediately unlatches
        # at t=87s when Natural Hatchery (seen_bases=2) is seen with 0 lings & 0 home threat.
        intel = IntelTracker()
        pool = SimpleNamespace(type_id=UnitID.SPAWNINGPOOL, build_progress=0.95, position=Point2((100, 100)))
        intel._update_latches(
            SimpleNamespace(time=67.0), enemy_structs=[pool], enemy_gates=0, enemy_factories=0,
            enemy_starports=0, enemy_barracks=0, enemy_army_val=0.0, enemy_air_val=0.0, enemy_ground_val=0.0,
            home_threat_val=0.0, mass_air_now=0, roach_now=0, ling_now=0, seen_bases=1,
        )
        self.assertTrue(intel._seen_ling_flood)
        intel._update_latches(
            SimpleNamespace(time=87.0), enemy_structs=[pool], enemy_gates=0, enemy_factories=0,
            enemy_starports=0, enemy_barracks=0, enemy_army_val=0.0, enemy_air_val=0.0, enemy_ground_val=0.0,
            home_threat_val=0.0, mass_air_now=0, roach_now=0, ling_now=0, seen_bases=2,
        )
        self.assertFalse(intel._seen_ling_flood)

        # 2. L095: Pull 4 Probes onto a warping-in proxy Photon Cannon within 24 tiles, but 0 if a ready Cannon guards it
        workers = [
            SimpleNamespace(tag=i, position=Point2((20.0 + i * 0.5, 20.0)), health_percentage=1.0)
            for i in range(16)
        ]
        th_pos = [Point2((20.0, 20.0))]
        warping_cannon = SimpleNamespace(type_id=UnitID.PHOTONCANNON, is_ready=False, position=Point2((32.0, 20.0)))
        assigns = select_proxy_defense_assignments(workers, [warping_cannon], th_pos, game_time=95.0)
        self.assertEqual(len(assigns), 4)
        ready_cannon = SimpleNamespace(type_id=UnitID.PHOTONCANNON, is_ready=True, position=Point2((33.0, 20.0)))
        assigns_guarded = select_proxy_defense_assignments(workers, [warping_cannon, ready_cannon], th_pos, game_time=120.0)
        self.assertEqual(len(assigns_guarded), 0)

    def test_l096_l097_sprint16a_tier_order_and_pvp_storm(self) -> None:
        # 1. L097: PvP queues PSISTORMTECH when TemplarArchive is built or planned (without touching Terran/Zerg)
        from pathlib import Path
        from sc2.ids.upgrade_id import UpgradeId
        from bot.strategy import StrategyPlanner
        from bot.types import MacroSnapshot

        planner = StrategyPlanner()
        snap_pvp = MacroSnapshot(
            time=360.0,
            minerals=400,
            vespene=300,
            supply_used=92,
            supply_cap=110,
            supply_left=18,
            workers=48,
            bases=3,
            pending_bases=0,
            gateways=6,
            robos=1,
            stargates=0,
            forges=1,
            has_cyber=True,
            has_twilight=True,
            has_robo_bay=False,
            has_templar=True,
            army_value=2400.0,
            army_supply=44.0,
            opening_complete=True,
        )
        intel_pvp = EnemyRead(race="Protoss", seen_bases=2, enemy_army_value=1800.0)
        plan_pvp = planner.step(snap_pvp, intel_pvp, assess_opponent(intel_pvp, 360.0))
        self.assertIn(UpgradeId.PSISTORMTECH, plan_pvp.upgrades)

        # 2. L096: MacroExecutor enforces strict Tier 0->4 order — general UpgradeController
        #    MUST appear strictly AFTER _add_gateway_spawns() and Step 10 secondary tech.
        macro_src = (Path(__file__).resolve().parents[1] / "bot" / "macro.py").read_text(encoding="utf-8")
        idx_gw = macro_src.index("if decision.train_gateway and not decision.prioritize_gateway_spawn:")
        idx_sec = macro_src.index("if decision.allow_secondary_tech:\n            if not high_gas_tech_priority:")
        idx_upg = macro_src.index("if plan.upgrades and (decision.allow_secondary_tech or late_upgrade_continuity):")
        self.assertLess(idx_gw, idx_sec)
        self.assertLess(idx_sec, idx_upg)

    def test_l098_sprint16b_late_game_expand_cadence(self) -> None:
        from sc2.ids.unit_typeid import UnitTypeId as UnitID
        from bot.allocator import ProductionState, allocate_production
        from bot.strategy import StrategyPlanner
        from bot.types import MacroSnapshot

        planner = StrategyPlanner()
        # 1. At 11:00 (660s) on 4 bases with 6 Gateways + 2 Stargates, >=40 army supply, >=550m:
        #    should request 5th Nexus AND allocator should allow_expand without 9-gate lockout.
        snap_5th = MacroSnapshot(
            time=660.0,
            minerals=620,
            vespene=220,
            supply_used=128,
            supply_cap=150,
            supply_left=22,
            workers=64,
            bases=4,
            pending_bases=0,
            gateways=6,
            robos=1,
            stargates=2,
            forges=1,
            has_cyber=True,
            has_twilight=True,
            has_robo_bay=False,
            has_templar=False,
            army_value=4200.0,
            army_supply=56.0,
            opening_complete=True,
        )
        intel_t = EnemyRead(race="Terran", seen_bases=4, enemy_army_value=3600.0)
        plan_5th = planner.step(snap_5th, intel_t, assess_opponent(intel_t, 660.0))
        self.assertGreaterEqual(plan_5th.target_bases, 5)
        self.assertTrue(plan_5th.allow_expand)

        pstate = ProductionState(
            minerals=620,
            vespene=220,
            supply_left=22,
            idle_robos=0,
            idle_stargates=0,
            idle_gates=2,
            total_gates=6,
            pending_gates=0,
            total_bases=4,
            workers=64,
            unit_counts={UnitID.STALKER: 14, UnitID.ZEALOT: 10},
            ready_tech=frozenset({UnitID.CYBERNETICSCORE, UnitID.TWILIGHTCOUNCIL}),
            total_robos=1,
            total_stargates=2,
        )
        dec = allocate_production(pstate, plan_5th)
        self.assertTrue(dec.allow_expand)

        # 2. Early/mid-game (<480s) must NOT trigger L098 acceleration
        snap_early = MacroSnapshot(
            time=390.0,
            minerals=620,
            vespene=180,
            supply_used=76,
            supply_cap=90,
            supply_left=14,
            workers=42,
            bases=3,
            pending_bases=0,
            gateways=6,
            robos=1,
            stargates=0,
            forges=1,
            has_cyber=True,
            has_twilight=True,
            has_robo_bay=False,
            has_templar=False,
            army_value=2400.0,
            army_supply=44.0,
            opening_complete=True,
        )
        plan_early = StrategyPlanner().step(snap_early, EnemyRead(race="Terran", seen_bases=2), assess_opponent(EnemyRead(race="Terran", seen_bases=2), 390.0))
        self.assertLessEqual(plan_early.target_bases, 3)

    def test_l099_sprint16c_defend_posture_hysteresis(self) -> None:
        from bot.strategy import StrategyPlanner
        from bot.types import MacroSnapshot, Posture

        # L099: Entering DEFEND holds DEFEND for 5.0s before returning to MACRO
        planner = StrategyPlanner(defend_hold_s=5.0)
        base_snap = dict(
            minerals=300, vespene=150, supply_used=90, supply_cap=110, supply_left=20,
            workers=50, bases=3, pending_bases=0, gateways=6, robos=1, stargates=0,
            forges=1, has_cyber=True, has_twilight=True, has_robo_bay=False, has_templar=False,
            army_value=2400.0, army_supply=40.0, opening_complete=True,
        )
        intel_threat = EnemyRead(race="Terran", seen_bases=2, home_threat_value=600.0, lethal_home_threat=True)
        intel_calm = EnemyRead(race="Terran", seen_bases=2, home_threat_value=0.0, lethal_home_threat=False)

        p1 = planner.step(MacroSnapshot(time=500.0, **base_snap), intel_threat, assess_opponent(intel_threat, 500.0))
        self.assertEqual(p1.posture, Posture.DEFEND)
        # 1.5s later threat flickers away -> must still hold DEFEND
        p2 = planner.step(MacroSnapshot(time=501.5, **base_snap), intel_calm, assess_opponent(intel_calm, 501.5))
        self.assertEqual(p2.posture, Posture.DEFEND)
        # 5.5s later -> cleanly exits DEFEND back to MACRO
        p3 = planner.step(MacroSnapshot(time=505.5, **base_snap), intel_calm, assess_opponent(intel_calm, 505.5))
        self.assertNotEqual(p3.posture, Posture.DEFEND)

    def test_l103e_fow_air_memory_no_hallucination(self) -> None:
        """L103e: A lone visible flyer while ground army is in FoW must not hallucinate mass-air."""
        from types import SimpleNamespace
        from sc2.ids.unit_typeid import UnitTypeId as UnitID
        from sc2.position import Point2
        from bot.intel import IntelTracker
        from bot.strategy import compute_plan
        from bot.types import MacroSnapshot

        costs = {
            UnitID.STALKER: (125, 50),
            UnitID.ZEALOT: (100, 0),
            UnitID.PHOENIX: (150, 100),
            UnitID.MARINE: (50, 0),
            UnitID.BANSHEE: (150, 100),
            UnitID.ROACH: (75, 25),
            UnitID.MUTALISK: (100, 100),
            UnitID.VOIDRAY: (250, 150),
        }

        def _u(ut: UnitID, tag: int):
            return SimpleNamespace(
                type_id=ut, tag=tag, position=Point2((80.0, 80.0)),
                is_hallucination=False, is_cloaked=False, is_burrowed=False,
            )

        def _bot(race: str, t: float, enemies: list):
            return SimpleNamespace(
                time=t,
                enemy_race=SimpleNamespace(name=race),
                townhalls=[],
                enemy_units=enemies,
                enemy_structures=[],
                state=SimpleNamespace(dead_units=set()),
                calculate_unit_value=lambda ut: SimpleNamespace(
                    minerals=costs.get(ut, (100, 0))[0], vespene=costs.get(ut, (100, 0))[1]
                ),
            )

        # (a) PvP: 10 Stalkers (1750) remembered + 1 lone Phoenix (250) visible -> NO ANTI_AIR_PHOENIX panic
        tr_pvp = IntelTracker()
        tr_pvp.update(_bot("Protoss", 280.0, [_u(UnitID.STALKER, i) for i in range(1, 11)]))
        r_pvp = None
        for step in range(15):
            r_pvp = tr_pvp.update(_bot("Protoss", 300.0 + step * 2.0, [_u(UnitID.PHOENIX, 99)]))
        self.assertEqual(r_pvp.remembered_air_value, 250.0)
        self.assertLess(r_pvp.threat.light_air, 0.25)
        snap_pvp = MacroSnapshot(
            time=330.0, minerals=300, vespene=250, supply_used=68, supply_cap=86, supply_left=18,
            workers=42, bases=2, pending_bases=0, gateways=5, robos=1, stargates=0, forges=0,
            has_cyber=True, has_twilight=True, has_robo_bay=False, has_templar=False,
            army_value=1400.0, army_supply=22.0, opening_complete=True,
        )
        p_pvp = compute_plan(snap_pvp, r_pvp)
        self.assertNotIn(p_pvp.plan_id, ("ANTI_AIR_PHOENIX", "ANTI_AIR_VOIDRAY"))

        # (b) PvT: 10 Marines (500) remembered + 1 lone Banshee (250) visible -> no mass-air panic
        tr_pvt = IntelTracker()
        tr_pvt.update(_bot("Terran", 280.0, [_u(UnitID.MARINE, i) for i in range(1, 11)]))
        r_pvt = None
        for step in range(15):
            r_pvt = tr_pvt.update(_bot("Terran", 300.0 + step * 2.0, [_u(UnitID.BANSHEE, 99)]))
        self.assertEqual(r_pvt.remembered_air_value, 250.0)
        self.assertLess(r_pvt.threat.air_share, 0.35)
        self.assertFalse(r_pvt.seen_mass_air)
        p_pvt = compute_plan(snap_pvp, r_pvt)
        self.assertNotIn(p_pvt.plan_id, ("ANTI_AIR_PHOENIX", "ANTI_AIR_VOIDRAY"))

        # (c) Real mass Mutalisks (6 Mutas = 1200) + 10 Roaches (1000) -> MUST trigger ANTI_AIR_PHOENIX
        tr_pvz = IntelTracker()
        tr_pvz.update(_bot("Zerg", 360.0, [_u(UnitID.ROACH, i) for i in range(1, 11)]))
        r_pvz = None
        for step in range(15):
            r_pvz = tr_pvz.update(_bot("Zerg", 380.0 + step * 2.0, [_u(UnitID.MUTALISK, 200 + i) for i in range(6)]))
        self.assertEqual(r_pvz.remembered_air_value, 1200.0)
        self.assertGreaterEqual(r_pvz.threat.light_air, 0.35)
        p_pvz = compute_plan(snap_pvp, r_pvz)
        self.assertEqual(p_pvz.plan_id, "ANTI_AIR_PHOENIX")
        self.assertGreaterEqual(p_pvz.target_stargates, 2)

    def test_l104h_supply_hygiene_no_pylon_bursts(self) -> None:
        """L104h: 20 pylon before 21 gas in opening + pending-Pylon-aware rolling supply buffer."""
        from pathlib import Path
        from types import SimpleNamespace
        from sc2.ids.unit_typeid import UnitTypeId as UnitID
        from bot.macro import MacroExecutor
        from bot.strategy import compute_plan
        from bot.types import EnemyRead, MacroSnapshot

        builds_text = (Path(__file__).resolve().parents[1] / "protoss_builds.yml").read_text(encoding="utf-8")
        self.assertIn("- 20 pylon", builds_text)
        self.assertLess(builds_text.index("- 20 pylon"), builds_text.index("- 21 gas"))

        class _FakeUnits(list):
            def __call__(self, uid=None):
                return self
            @property
            def ready(self):
                return self
            @property
            def idle(self):
                return self
            @property
            def amount(self):
                return len(self)

        def _make_fake_bot(supply_left: int, pending_pylons: int, prod_gates: int):
            gates = _FakeUnits([SimpleNamespace(is_powered=True, abilities=set()) for _ in range(prod_gates)])
            return SimpleNamespace(
                time=300.0, minerals=250, vespene=150,
                supply_cap=78, supply_left=supply_left,
                workers=_FakeUnits([object()] * 44),
                townhalls=_FakeUnits([object(), object()]),
                units=_FakeUnits([]),
                structures=lambda uid: gates if (uid == {UnitID.GATEWAY, UnitID.WARPGATE, UnitID.ROBOTICSFACILITY, UnitID.STARGATE} or uid == {UnitID.GATEWAY, UnitID.WARPGATE}) else _FakeUnits([]),
                structure_pending=lambda uid: pending_pylons if uid == UnitID.PYLON else 0,
                already_pending=lambda uid: pending_pylons if uid == UnitID.PYLON else 0,
            )

        snap = MacroSnapshot(
            time=300.0, minerals=250, vespene=150, supply_used=68, supply_cap=78, supply_left=10,
            workers=44, bases=2, pending_bases=0, gateways=6, robos=1, stargates=0, forges=0,
            has_cyber=True, has_twilight=True, has_robo_bay=False, has_templar=False,
            army_value=1400.0, army_supply=20.0, opening_complete=True,
        )
        plan = compute_plan(snap, EnemyRead(race="Protoss", seen_bases=2))
        me = MacroExecutor()
        st0 = me._build_production_state(_make_fake_bot(supply_left=10, pending_pylons=0, prod_gates=6), plan)
        st1 = me._build_production_state(_make_fake_bot(supply_left=10, pending_pylons=1, prod_gates=6), plan)
        st_roll = me._build_production_state(_make_fake_bot(supply_left=6, pending_pylons=1, prod_gates=6), plan)
        self.assertTrue(st0.want_supply, "Start Pylon #1 when supply_left=10 with 0 pending")
        self.assertFalse(st1.want_supply, "Must not burst Pylon #2/#3 once 1 Pylon is pending (10+6=16 > 12)")
        self.assertTrue(st_roll.want_supply, "Roll Pylon #2 cleanly once supply_left drops to 6 (6+6=12 <= 12)")

    def test_l100_battle_eval_calibration(self) -> None:
        """L100: Sieged tanks, Medivac+Bio synergy, Shield Batteries, and upgrades all shift BattleEval cleanly."""
        from bot.battle_eval import estimate_battle

        ours = {"stalker": 8, "zealot": 6}
        e_unsieged = estimate_battle(ours, {"siegetank": 3, "marine": 10})
        e_sieged = estimate_battle(ours, {"siegetanksieged": 3, "marine": 10})
        self.assertLess(e_sieged.win_prob, e_unsieged.win_prob)

        e_no_med = estimate_battle(ours, {"marine": 16, "marauder": 4})
        e_med = estimate_battle(ours, {"marine": 16, "marauder": 4, "medivac": 2})
        self.assertLess(e_med.win_prob, e_no_med.win_prob)

        e_base = estimate_battle(ours, {"marine": 16, "marauder": 4})
        e_bat = estimate_battle(ours, {"marine": 16, "marauder": 4}, near_shield_batteries=2, our_upgrade_adv=2)
        self.assertGreater(e_bat.win_prob, e_base.win_prob)

    def test_l105_vanguard_cohesion_and_safe_stutter_retreat(self) -> None:
        """L105: Fast vanguard paces to slow backbone; safe retreat avoids contested natural; caught ranged units shoot back."""
        from types import SimpleNamespace
        from sc2.ids.unit_typeid import UnitTypeId as UnitID
        from sc2.position import Point2
        from bot.combat import (
            choose_safe_retreat_point,
            find_overextended_vanguard,
            select_retreat_volley_target,
        )

        def _u(tag, uid, x, y, *, rng=6.0, cd=0.0, hp=100.0, sh=50.0, air=False):
            return SimpleNamespace(
                tag=tag,
                type_id=uid,
                position=Point2((x, y)),
                ground_range=rng,
                air_range=0.0 if uid in (UnitID.IMMORTAL, UnitID.ZEALOT, UnitID.MARAUDER) else rng,
                can_attack=True,
                can_attack_ground=True,
                can_attack_air=uid not in (UnitID.IMMORTAL, UnitID.ZEALOT, UnitID.MARAUDER),
                is_flying=air,
                is_cloaked=False,
                is_revealed=True,
                is_hallucination=False,
                radius=0.75,
                weapon_cooldown=cd,
                health=hp,
                shield=sh,
                distance_to=lambda o: Point2((x, y)).distance_to(o.position if hasattr(o, "position") else o),
            )

        # 1. Fast Zealots 14 tiles ahead of slow Colossi/Immortals toward enemy at (100, 100) get paced
        col1 = _u(1, UnitID.COLOSSUS, 60.0, 100.0, rng=9.0)
        imm1 = _u(2, UnitID.IMMORTAL, 61.0, 100.0, rng=6.0)
        z_ahead1 = _u(3, UnitID.ZEALOT, 75.0, 100.0, rng=0.5)
        z_ahead2 = _u(4, UnitID.ZEALOT, 74.0, 101.0, rng=0.5)
        z_melee = _u(5, UnitID.ZEALOT, 82.0, 100.0, rng=0.5)
        enemy_far = _u(10, UnitID.MARINE, 84.0, 100.0, rng=5.0)
        res = find_overextended_vanguard([col1, imm1, z_ahead1, z_ahead2, z_melee], Point2((90.0, 100.0)), [enemy_far])
        self.assertIsNotNone(res)
        bb_c, screen_pt, ov_tags = res
        self.assertIn(3, ov_tags)
        self.assertIn(4, ov_tags)
        self.assertNotIn(5, ov_tags, "Zealot already locked in melee (dist=2) must never be pulled back")
        self.assertAlmostEqual(screen_pt.distance_to(bb_c), 5.0, places=1)

        # 2. Safe retreat point falls back from contested natural to high-ground ramp
        nat_rally = Point2((98.0, 170.0))
        ramp = Point2((78.0, 172.0))
        enemy_at_nat = _u(20, UnitID.STALKER, 103.0, 168.0)
        enemy_far_away = _u(21, UnitID.STALKER, 150.0, 90.0)
        self.assertEqual(choose_safe_retreat_point(nat_rally, ramp, [enemy_at_nat]), ramp)
        self.assertEqual(choose_safe_retreat_point(nat_rally, ramp, [enemy_far_away]), nat_rally)

        # 3. Caught ranged Immortal with ready weapon fires back during battle_retreat; on-cooldown moves
        imm_ready = _u(30, UnitID.IMMORTAL, 100.0, 160.0, rng=6.0, cd=0.0)
        imm_cd = _u(31, UnitID.IMMORTAL, 100.0, 160.0, rng=6.0, cd=18.0)
        marauder = _u(32, UnitID.MARAUDER, 105.0, 160.0, rng=6.0, hp=125.0, sh=0.0)
        self.assertIs(select_retreat_volley_target(imm_ready, [marauder], ready_cd=5.5), marauder)
        self.assertIsNone(select_retreat_volley_target(imm_cd, [marauder], ready_cd=5.5))

    def test_l106_proactive_mineral_line_evacuation_no_midgame_pull(self) -> None:
        """L106: Mid/late Probes proactively evacuate raids to a safe Nexus and NEVER suicide-attack large armies."""
        from types import SimpleNamespace
        from sc2.ids.unit_typeid import UnitTypeId as UnitID
        from sc2.position import Point2
        from bot.skills.probe import ProbeSkill
        from bot.types import Posture, SkillContext

        class _MockP:
            def __init__(self, tag, uid, pos):
                self.tag = tag
                self.type_id = uid
                self.position = Point2(pos)
                self.shield_percentage = 1.0
                self.health_percentage = 1.0
                self.health = 20.0
                self.shield = 20.0
                self.can_attack_ground = True
                self.is_cloaked = False
                self.is_revealed = True
                self.orders = []

            def distance_to(self, o):
                return self.position.distance_to(o.position if hasattr(o, "position") else o)

            def move(self, pt):
                self.orders.append(("move", pt))

            def attack(self, tgt):
                self.orders.append(("attack", tgt))

        main_nx = SimpleNamespace(position=Point2((37.0, 145.0)))
        nat_nx = SimpleNamespace(position=Point2((58.0, 118.0)))
        townhalls = SimpleNamespace(ready=[main_nx, nat_nx])
        fake_bot = SimpleNamespace(time=320.0, townhalls=townhalls, state=SimpleNamespace(effects=[]))

        # 16 full-HP probes at Natural raided by 12 Zerglings at 5:20 with 0 local defenders
        probes = [_MockP(i, UnitID.PROBE, (57.0 + (i % 4) * 0.5, 117.0 + (i // 4) * 0.5)) for i in range(1, 17)]
        lings = [_MockP(100 + i, UnitID.ZERGLING, (59.0 + (i % 3) * 0.4, 118.0)) for i in range(12)]
        ctx = SkillContext(
            bot=fake_bot,
            units=probes,
            allies=[],
            enemies=lings,
            target=nat_nx.position,
            retreat_point=main_nx.position,
            posture=Posture.DEFEND,
            grid=None,
            air_grid=None,
        )
        ProbeSkill().execute(ctx)
        attackers = [p for p in probes if any(o[0] == "attack" for o in p.orders)]
        evacuated_to_main = [
            p for p in probes if any(o[0] == "move" and o[1] == main_nx.position for o in p.orders)
        ]
        self.assertEqual(len(attackers), 0, "Mid-game Probes must NEVER suicide-attack into 12 Zerglings")
        self.assertEqual(len(evacuated_to_main), len(probes), "All raided full-HP Natural Probes must evacuate to clear Main Nexus")

    def test_l107_upgrade_continuity_and_priority_discipline(self) -> None:
        """L107: Strict per-building upgrade priority (Blink before Charge) + zero-greed Tier 2d upgrade budgeting."""
        from types import SimpleNamespace
        from sc2.ids.ability_id import AbilityId
        from sc2.ids.unit_typeid import UnitTypeId as UnitID
        from sc2.ids.upgrade_id import UpgradeId
        from bot.allocator import ProductionState, allocate_production
        from bot.macro import find_next_priority_upgrades
        from bot.strategy import compute_plan
        from bot.types import EnemyRead, MacroSnapshot, Posture

        class _FakeStructList(list):
            @property
            def ready(self):
                return self

            @property
            def idle(self):
                return self

        twilight = SimpleNamespace(is_powered=True, abilities={AbilityId.RESEARCH_BLINK, AbilityId.RESEARCH_CHARGE})
        forge1 = SimpleNamespace(
            is_powered=True,
            abilities={
                AbilityId.FORGERESEARCH_PROTOSSGROUNDWEAPONSLEVEL1,
                AbilityId.FORGERESEARCH_PROTOSSGROUNDARMORLEVEL1,
            },
        )
        forge2 = SimpleNamespace(
            is_powered=True,
            abilities={
                AbilityId.FORGERESEARCH_PROTOSSGROUNDWEAPONSLEVEL1,
                AbilityId.FORGERESEARCH_PROTOSSGROUNDARMORLEVEL1,
            },
        )
        rb = SimpleNamespace(is_powered=True, abilities={AbilityId.RESEARCH_EXTENDEDTHERMALLANCE})
        fake_bot = SimpleNamespace(
            already_pending_upgrade=lambda u: 1.0 if u == UpgradeId.WARPGATERESEARCH else 0.0,
            structures=lambda uid: _FakeStructList(
                [twilight]
                if uid == UnitID.TWILIGHTCOUNCIL
                else [forge1, forge2]
                if uid == UnitID.FORGE
                else [rb]
                if uid == UnitID.ROBOTICSBAY
                else []
            ),
        )
        plan_ups = (
            UpgradeId.WARPGATERESEARCH,
            UpgradeId.BLINKTECH,
            UpgradeId.EXTENDEDTHERMALLANCE,
            UpgradeId.CHARGE,
            UpgradeId.PROTOSSGROUNDWEAPONSLEVEL1,
            UpgradeId.PROTOSSGROUNDARMORSLEVEL1,
        )
        selected = find_next_priority_upgrades(fake_bot, plan_ups)
        selected_ids = [u for u, _, _ in selected]
        self.assertEqual(
            selected_ids,
            [
                UpgradeId.BLINKTECH,
                UpgradeId.EXTENDEDTHERMALLANCE,
                UpgradeId.PROTOSSGROUNDWEAPONSLEVEL1,
                UpgradeId.PROTOSSGROUNDARMORSLEVEL1,
            ],
            "Charge must NEVER hijack idle Twilight ahead of Blink, while 2 Forges + RoboBay queue in parallel",
        )
        self.assertIsNot(selected[2][1], selected[3][1], "Two Forges must be assigned distinct structures")

        # 2. Allocator zero-greed guards: prioritize upgrades on established 3-base macro,
        #    never steal from 3rd Nexus reservation, <10 army, or active DEFEND.
        snap_macro = MacroSnapshot(
            time=360.0, minerals=160, vespene=160, supply_used=76, supply_cap=90, supply_left=14,
            workers=42, bases=3, pending_bases=0, gateways=7, robos=2, stargates=0, forges=1,
            has_cyber=True, has_twilight=True, has_robo_bay=True, has_templar=False,
            army_value=2400.0, army_supply=28.0, opening_complete=True,
        )
        plan_macro = compute_plan(snap_macro, EnemyRead(race="Terran", seen_bases=2, seen_siege_tanks=True))
        base_kw = dict(
            minerals=160, vespene=160, supply_left=14, idle_robos=0, idle_stargates=0, idle_gates=4,
            total_gates=7, pending_gates=0, total_bases=3, workers=42,
            ready_tech=frozenset({UnitID.CYBERNETICSCORE, UnitID.ROBOTICSBAY}),
            total_robos=2, total_stargates=0, next_upgrade_cost=(150, 150),
        )
        dec_ok = allocate_production(
            ProductionState(unit_counts={UnitID.STALKER: 8, UnitID.ZEALOT: 4}, **base_kw), plan_macro
        )
        self.assertTrue(dec_ok.allow_upgrade_priority, "Must budget Blink/ETL (150/150) ahead of WarpGate warps once army>=10")

        dec_small_army = allocate_production(
            ProductionState(unit_counts={UnitID.STALKER: 4, UnitID.ZEALOT: 2}, **base_kw), plan_macro
        )
        self.assertFalse(dec_small_army.allow_upgrade_priority, "Zero-greed: never steal budget from WarpGates when total_army < 10")

        from dataclasses import replace

        dec_defend = allocate_production(
            ProductionState(unit_counts={UnitID.STALKER: 8, UnitID.ZEALOT: 4}, **base_kw),
            replace(plan_macro, posture=Posture.DEFEND),
        )
        self.assertFalse(dec_defend.allow_upgrade_priority, "Zero-greed: never steal budget during active DEFEND")

        # 3. Decoupled short-horizon reservation protects gas (0 Stalkers at 120m/120g) and full M+G at 120m/135g
        dec_res = allocate_production(
            ProductionState(
                unit_counts={UnitID.STALKER: 8, UnitID.ZEALOT: 4},
                **{**base_kw, "minerals": 120, "vespene": 120},
            ),
            plan_macro,
        )
        self.assertFalse(dec_res.allow_upgrade_priority)
        self.assertGreaterEqual(dec_res.reserved_vespene, 150, "Must reserve 150g briefly so Stalkers don't starve Blink/ETL")
        self.assertNotIn(UnitID.STALKER, dec_res.train_gateway, "Must not warp gas-spending Stalker while saving for Blink/ETL")

        dec_res2 = allocate_production(
            ProductionState(
                unit_counts={UnitID.STALKER: 8, UnitID.ZEALOT: 4},
                **{**base_kw, "minerals": 120, "vespene": 135},
            ),
            plan_macro,
        )
        self.assertEqual(len(dec_res2.train_gateway), 0, "Once gas is <=25 away, hold minerals briefly so Blink/ETL starts immediately")
        self.assertGreaterEqual(dec_res2.reserved_minerals, 150)

    def test_l106b_cloaked_banshee_probe_evacuation(self) -> None:
        """L106b: Probes must proactively evacuate to a clear Nexus from unrevealed cloaked Banshees/DTs."""
        from types import SimpleNamespace
        from sc2.ids.unit_typeid import UnitTypeId as UnitID
        from sc2.position import Point2
        from bot.skills.probe import ProbeSkill
        from bot.types import Posture, SkillContext

        class _MockU:
            def __init__(self, tag, uid, pos, *, cloaked=False, revealed=True):
                self.tag = tag
                self.type_id = uid
                self.position = Point2(pos)
                self.shield_percentage = 1.0
                self.health_percentage = 1.0
                self.health = 20.0
                self.shield = 20.0
                self.can_attack_ground = True
                self.is_cloaked = cloaked
                self.is_revealed = revealed
                self.orders = []

            def distance_to(self, o):
                return self.position.distance_to(o.position if hasattr(o, "position") else o)

            def move(self, pt):
                self.orders.append(("move", pt))

            def attack(self, tgt):
                self.orders.append(("attack", tgt))

        main_nx = SimpleNamespace(position=Point2((37.0, 145.0)))
        nat_nx = SimpleNamespace(position=Point2((58.0, 118.0)))
        fake_bot = SimpleNamespace(time=420.0, townhalls=SimpleNamespace(ready=[main_nx, nat_nx]), state=SimpleNamespace(effects=[]))
        probes = [_MockU(i, UnitID.PROBE, (57.0 + i * 0.3, 118.0)) for i in range(1, 9)]
        cloaked_banshee = _MockU(99, UnitID.BANSHEE, (59.0, 118.0), cloaked=True, revealed=False)
        ProbeSkill().execute(
            SkillContext(
                bot=fake_bot, units=probes, allies=[], enemies=[cloaked_banshee],
                target=nat_nx.position, retreat_point=main_nx.position,
                posture=Posture.DEFEND, grid=None, air_grid=None,
            )
        )
        evacuated = [p for p in probes if any(o[0] == "move" and o[1] == main_nx.position for o in p.orders)]
        self.assertEqual(len(evacuated), len(probes), "Full-HP Probes must evacuate to clear Main Nexus vs unrevealed cloaked Banshee")

    def test_l108_charge_zealot_outer_base_runby(self) -> None:
        """L108: Charge-Zealot runby picks non-PF outer expansion, respects strict safety gates, and focuses workers."""
        from types import SimpleNamespace
        from sc2.ids.unit_typeid import UnitTypeId as UnitID
        from sc2.position import Point2
        from bot.combat import pick_runby_target, select_zealot_runby_squad, step_zealot_runby
        from bot.types import Posture

        class _MockZ:
            def __init__(self, tag, uid, pos, *, hp=100.0):
                self.tag = tag
                self.type_id = uid
                self.position = Point2(pos)
                self.health = hp
                self.health_percentage = 1.0
                self.is_flying = False
                self.is_cloaked = False
                self.is_revealed = True
                self.orders = []

            def move(self, pt):
                self.orders.append(("move", pt))

            def attack(self, tgt):
                self.orders.append(("attack", tgt))

        enemy_main = Point2((140.0, 140.0))
        enemy_pf = _MockZ(100, UnitID.PLANETARYFORTRESS, (110.0, 140.0))
        enemy_cc = _MockZ(101, UnitID.ORBITALCOMMAND, (140.0, 95.0))
        main_obj = Point2((100.0, 120.0))
        tgt = pick_runby_target(
            enemy_main, [enemy_main, Point2((140.0, 115.0)), enemy_cc.position],
            [enemy_pf, enemy_cc], main_obj, [Point2((30.0, 30.0))],
        )
        self.assertEqual(tgt, enemy_cc.position, "Must target outer non-PF OrbitalCommand and skip PlanetaryFortress")

        zealots = [_MockZ(i, UnitID.ZEALOT, (80.0 + i, 80.0)) for i in range(1, 10)]
        # Gate checks: no Charge / DEFEND / low supply -> empty
        self.assertEqual(
            select_zealot_runby_squad(
                zealots=zealots, combat_supply=60.0, has_charge=False, posture=Posture.ATTACK,
                home_threat_value=0.0, air_share=0.0, now=500.0, next_runby_t=0.0, raid_target=tgt,
            ),
            [],
        )
        self.assertEqual(
            select_zealot_runby_squad(
                zealots=zealots, combat_supply=60.0, has_charge=True, posture=Posture.DEFEND,
                home_threat_value=0.0, air_share=0.0, now=500.0, next_runby_t=0.0, raid_target=tgt,
            ),
            [],
        )
        chosen = select_zealot_runby_squad(
            zealots=zealots, combat_supply=60.0, has_charge=True, posture=Posture.ATTACK,
            home_threat_value=0.0, air_share=0.0, now=500.0, next_runby_t=0.0, raid_target=tgt,
        )
        self.assertEqual(len(chosen), 4, "Must peel exactly 4 Charge Zealots when main army is strong & safe")

        # Runby micro: en-route moves past distant enemies; on arrival attacks workers before CC
        z_far = _MockZ(1, UnitID.ZEALOT, (90.0, 95.0))
        z_arrived = _MockZ(2, UnitID.ZEALOT, (136.0, 95.0))
        scv = _MockZ(200, UnitID.SCV, (142.0, 96.0), hp=45.0)
        mid_marine = _MockZ(201, UnitID.MARINE, (98.0, 95.0))
        step_zealot_runby([z_far, z_arrived], enemy_cc.position, [scv, mid_marine], [enemy_cc])
        self.assertEqual(z_far.orders[-1], ("move", enemy_cc.position), "En-route Zealot must bypass mid-map Marine")
        self.assertEqual(z_arrived.orders[-1], ("attack", scv), "Arrived Zealot must prioritize SCV over CC")


if __name__ == "__main__":
    unittest.main(verbosity=2)




