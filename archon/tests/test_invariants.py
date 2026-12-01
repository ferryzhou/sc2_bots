"""Gate 1: Fast (<1s) pure-Python invariant tests for ArchonBot.

Every diagnosed macro/strategy ladder loss adds a permanent invariant here so
future edits cannot re-introduce the bug.
"""

import ast
import sys
import unittest
from pathlib import Path

ARCHON_DIR = Path(__file__).resolve().parent.parent
if str(ARCHON_DIR) not in sys.path:
    sys.path.insert(0, str(ARCHON_DIR))

from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.ids.upgrade_id import UpgradeId

from bot.skills.registry import build_skill_registry
from bot.strategy import compute_plan
from bot.types import EnemyRead, MacroSnapshot, Posture, ThreatProfile


def _snap(**overrides) -> MacroSnapshot:
    defaults = dict(
        time=300.0,
        minerals=300,
        vespene=150,
        supply_used=48,
        supply_cap=62,
        supply_left=14,
        workers=30,
        bases=2,
        pending_bases=0,
        gateways=4,
        robos=1,
        stargates=0,
        forges=0,
        has_cyber=True,
        has_twilight=False,
        has_robo_bay=False,
        has_templar=False,
        army_value=900.0,
        army_supply=18.0,
        opening_complete=True,
        unit_counts={},
    )
    defaults.update(overrides)
    return MacroSnapshot(**defaults)


class StrategyInvariantTests(unittest.TestCase):
    def test_never_trapped_on_one_base_without_lethal_threat(self):
        """Lesson L001/L002 (BioBotGod & Slenderina): never stall natural past 04:00."""
        snap = _snap(time=250.0, bases=1, pending_bases=0, workers=22, opening_complete=True)
        intel = EnemyRead(race="Protoss", seen_bases=2, lethal_home_threat=False)
        plan = compute_plan(snap, intel)
        self.assertTrue(plan.allow_expand)
        self.assertGreaterEqual(plan.target_bases, 2)

    def test_workers_scale_past_44_on_three_bases(self):
        """Lesson L001 (BioBotGod): never plateau at 43 probes in mid-game macro."""
        snap = _snap(time=600.0, bases=3, workers=44)
        intel = EnemyRead(race="Terran", seen_bases=3, seen_bio=True)
        plan = compute_plan(snap, intel)
        self.assertGreaterEqual(plan.target_workers, 64)

    def test_mass_air_skips_robo_bay_and_builds_stargates(self):
        """Lesson L003 (VoidrayBot): skip RoboticsBay vs mass air and build 2+ Stargates + anti-air."""
        snap = _snap(time=480.0, bases=2, robos=1, stargates=0, vespene=500, minerals=300)
        intel = EnemyRead(race="Protoss", seen_air_combat=True, seen_mass_air=True, enemy_air_value=1400.0)
        plan = compute_plan(snap, intel)
        self.assertFalse(plan.want_robo_bay)
        self.assertGreaterEqual(plan.target_stargates, 2)
        self.assertGreater(plan.composition.get(UnitID.VOIDRAY, 0.0), 0.30)
        self.assertGreater(plan.composition.get(UnitID.STALKER, 0.0), 0.35)
        self.assertNotIn(UnitID.COLOSSUS, plan.composition)

    def test_gas_float_shifts_away_from_zealots(self):
        """Principle 3: floating gas must reduce 0-gas Zealot weight and spend gas."""
        snap = _snap(time=540.0, bases=3, minerals=200, vespene=700, has_robo_bay=True)
        intel = EnemyRead(race="Terran", seen_bio=True)
        plan = compute_plan(snap, intel)
        self.assertLessEqual(plan.composition.get(UnitID.ZEALOT, 0.0), 0.10)

    def test_cloak_triggers_observers(self):
        """Rule 10: scouted cloak/burrow must demand at least 2 Observers + Robo."""
        snap = _snap(time=260.0, bases=2, robos=0)
        intel = EnemyRead(race="Terran", seen_cloak_or_burrow=True)
        plan = compute_plan(snap, intel)
        self.assertGreaterEqual(plan.target_robos, 1)
        self.assertGreaterEqual(plan.want_observers, 2)

    def test_lethal_home_threat_pauses_expansion_and_defends(self):
        snap = _snap(time=260.0, bases=1, pending_bases=0)
        intel = EnemyRead(race="Protoss", lethal_home_threat=True, home_threat_value=800.0)
        plan = compute_plan(snap, intel)
        self.assertEqual(plan.posture, Posture.DEFEND)
        self.assertFalse(plan.allow_expand)

    def test_terran_bio_unlocks_colossus_and_thermal_lance(self):
        snap = _snap(time=420.0, bases=2, robos=1, has_robo_bay=True)
        intel = EnemyRead(race="Terran", seen_bio=True, seen_mass_air=False)
        plan = compute_plan(snap, intel)
        self.assertTrue(plan.want_robo_bay)
        self.assertIn(UnitID.COLOSSUS, plan.composition)
        self.assertIn(UpgradeId.EXTENDEDTHERMALLANCE, plan.upgrades)

    def test_terran_bio_with_medivacs_vikings_does_not_build_voidrays(self):
        """Lesson L004 (Huginn & ANI_dev): never pivot to Stargate/VoidRays into Terran bio+Medivac+Viking."""
        snap = _snap(time=600.0, bases=4, robos=2, has_robo_bay=True, stargates=0, vespene=800, minerals=200)
        intel = EnemyRead(race="Terran", seen_bio=True, seen_air_combat=True, seen_mass_air=False)
        plan = compute_plan(snap, intel)
        self.assertTrue(plan.want_robo_bay)
        self.assertEqual(plan.target_stargates, 0)
        self.assertNotIn(UnitID.VOIDRAY, plan.composition)
        self.assertIn(UnitID.COLOSSUS, plan.composition)

    def test_greater_spire_or_broodlord_triggers_fleet_beacon_and_skytoss(self):
        """Lesson L006 (Snow): Greater Spire / Brood Lord immediately triggers Fleet Beacon + SkyToss; Lurkers keep 2 Observers."""
        snap = _snap(time=660.0, bases=3, robos=1, stargates=1, has_robo_bay=True, minerals=400, vespene=500, fleet_beacons=1)
        intel = EnemyRead(
            race="Zerg",
            seen_bases=4,
            seen_greater_spire_or_broodlord=True,
            seen_lurker=True,
            seen_mass_air=False,
            enemy_ground_value=2400.0,
            enemy_air_value=600.0,
        )
        plan = compute_plan(snap, intel)
        self.assertTrue(plan.want_fleet_beacon)
        self.assertFalse(plan.want_robo_bay)
        self.assertGreaterEqual(plan.target_stargates, 3)
        self.assertGreaterEqual(plan.want_observers, 2)
        self.assertIn(UnitID.TEMPEST, plan.composition)
        self.assertIn(UnitID.VOIDRAY, plan.composition)
        self.assertIn(UnitID.CARRIER, plan.composition)
        self.assertNotIn(UnitID.COLOSSUS, plan.composition)
        self.assertNotIn(UnitID.IMMORTAL, plan.composition)

        # Also verify 2-base case ramps >= 2 Stargates
        snap_2b = _snap(time=540.0, bases=2, robos=1, stargates=0, minerals=400, vespene=400)
        plan_2b = compute_plan(snap_2b, intel)
        self.assertTrue(plan_2b.want_fleet_beacon)
        self.assertGreaterEqual(plan_2b.target_stargates, 2)

    def test_mass_roach_builds_two_robos_on_two_bases_skips_robo_bay_and_throttles_observers(self):
        """Lesson L007 (JimmyBotZ): Mass Roach -> 2 Robos even on 2 bases, no RoboBay, Immortal >= 0.45, 1 Observer, fast 3rd."""
        snap = _snap(
            time=420.0,
            bases=2,
            pending_bases=0,
            workers=36,
            robos=1,
            minerals=450,
            vespene=250,
            has_robo_bay=False,
        )
        intel = EnemyRead(
            race="Zerg",
            seen_bases=3,
            seen_mass_roach=True,
            seen_cloak_or_burrow=False,
            seen_lurker=False,
            lethal_home_threat=False,
        )
        plan = compute_plan(snap, intel)
        self.assertFalse(plan.want_robo_bay)
        self.assertGreaterEqual(plan.target_robos, 2)
        self.assertGreaterEqual(plan.composition.get(UnitID.IMMORTAL, 0.0), 0.45)
        self.assertNotIn(UnitID.COLOSSUS, plan.composition)
        self.assertEqual(plan.want_observers, 1)
        self.assertGreaterEqual(plan.target_bases, 3)
        self.assertTrue(plan.allow_expand)

        # Edge case: Mass Roach + Lurkers must still keep >= 2 Observers
        intel_lurker = EnemyRead(race="Zerg", seen_bases=3, seen_mass_roach=True, seen_lurker=True)
        plan_lurker = compute_plan(snap, intel_lurker)
        self.assertGreaterEqual(plan_lurker.want_observers, 2)

    def test_one_base_allin_freezes_gas_and_tech_and_builds_gates_and_batteries(self):
        """Lesson L008 (ZeratulsRevenge / zig-spudde): 1-base all-in freezes gas/tech, builds >= 4 Gates & >= 2 Batteries."""
        snap = _snap(
            time=210.0,
            bases=2,
            pending_bases=0,
            workers=26,
            gateways=2,
            robos=0,
            stargates=0,
            minerals=300,
            vespene=100,
            opening_complete=True,
        )
        intel = EnemyRead(
            race="Protoss",
            seen_bases=1,
            seen_one_base_allin=True,
            seen_cloak_or_burrow=False,
            seen_mass_air=False,
        )
        plan = compute_plan(snap, intel)
        self.assertTrue(plan.freeze_gas_and_tech)
        self.assertFalse(plan.want_twilight)
        self.assertFalse(plan.want_robo_bay)
        self.assertEqual(plan.target_forges, 0)
        self.assertEqual(plan.target_stargates, 0)
        self.assertGreaterEqual(plan.target_gateways, 4)
        self.assertGreaterEqual(plan.shield_batteries_target, 2)
        self.assertEqual(plan.want_observers, 0)
        self.assertEqual(plan.posture, Posture.HOLD)

        # 1-base variant still demands >= 3 Gates and >= 2 Shield Batteries
        snap_1b = _snap(time=170.0, bases=1, pending_bases=0, workers=20, gateways=1, robos=0, opening_complete=False)
        plan_1b = compute_plan(snap_1b, intel)
        self.assertTrue(plan_1b.freeze_gas_and_tech)
        self.assertGreaterEqual(plan_1b.target_gateways, 3)
        self.assertGreaterEqual(plan_1b.shield_batteries_target, 2)

    def test_intel_detects_l006_l007_l008_triggers(self):
        """Verify IntelTracker triggers L006 (Greater Spire/Brood Lord/Lurker), L007 (Mass Roach), L008 (1-base all-in)."""
        from types import SimpleNamespace
        from sc2.position import Point2
        from bot.intel import IntelTracker

        class _FakeUnits(list):
            def closest_distance_to(self, u):
                return min((x.position.distance_to(u.position) for x in self), default=999.0)

        def _u(utype, pos=(50.0, 50.0), cloaked=False, burrowed=False):
            return SimpleNamespace(type_id=utype, position=Point2(pos), is_cloaked=cloaked, is_burrowed=burrowed)

        def _bot(race, t, enemies, structs):
            return SimpleNamespace(
                enemy_race=SimpleNamespace(name=race),
                time=t,
                enemy_units=enemies,
                enemy_structures=structs,
                townhalls=_FakeUnits([_u(UnitID.NEXUS, (10.0, 10.0))]),
                calculate_unit_value=lambda _t: SimpleNamespace(minerals=100, vespene=50),
            )

        # L006: Single Greater Spire + Lurkers triggers immediately despite high ground value
        tr6 = IntelTracker()
        r6 = tr6.update(
            _bot(
                "Zerg",
                600.0,
                [_u(UnitID.LURKERMP, (80.0, 80.0)) for _ in range(10)],
                [_u(UnitID.HATCHERY, (90.0, 90.0)), _u(UnitID.GREATERSPIRE, (92.0, 92.0))],
            )
        )
        self.assertTrue(r6.seen_greater_spire_or_broodlord)
        self.assertTrue(r6.seen_lurker)

        # L007: 9 Roaches with 2 Zerglings triggers seen_mass_roach
        tr7 = IntelTracker()
        r7 = tr7.update(
            _bot(
                "Zerg",
                360.0,
                [_u(UnitID.ROACH, (80.0, 80.0)) for _ in range(9)] + [_u(UnitID.ZERGLING, (80.0, 80.0)) for _ in range(2)],
                [_u(UnitID.HATCHERY, (90.0, 90.0)), _u(UnitID.HATCHERY, (75.0, 75.0))],
            )
        )
        self.assertTrue(r7.seen_mass_roach)

        # L008a: 1-base 3+ Gateways before 5:30 triggers seen_one_base_allin
        tr8a = IntelTracker()
        r8a = tr8a.update(
            _bot(
                "Protoss",
                180.0,
                [],
                [_u(UnitID.NEXUS, (90.0, 90.0))] + [_u(UnitID.GATEWAY, (88.0, 88.0)) for _ in range(3)],
            )
        )
        self.assertTrue(r8a.seen_one_base_allin)

        # L008b: 1-base Factory + Starport before 5:30 triggers seen_one_base_allin
        tr8b = IntelTracker()
        r8b = tr8b.update(
            _bot(
                "Terran",
                240.0,
                [],
                [
                    _u(UnitID.COMMANDCENTER, (90.0, 90.0)),
                    _u(UnitID.FACTORY, (88.0, 88.0)),
                    _u(UnitID.STARPORT, (86.0, 86.0)),
                ],
            )
        )
        self.assertTrue(r8b.seen_one_base_allin)

    def test_composition_always_sums_to_one(self):
        """ares SpawnController asserts math.isclose(sum(proportions), 1.0)."""
        import math

        for race in ("Terran", "Protoss", "Zerg", "Random"):
            for mass_air in (False, True):
                for gas in (50, 700):
                    plan = compute_plan(
                        _snap(time=480.0, bases=3, vespene=gas, minerals=200, has_robo_bay=not mass_air, stargates=2 if mass_air else 0),
                        EnemyRead(race=race, seen_air_combat=True, seen_mass_air=mass_air),
                    )
                    self.assertTrue(math.isclose(sum(plan.composition.values()), 1.0))

        # Verify L006, L007, L008 compositions also sum to 1.0 across bank regimes
        for intel in (
            EnemyRead(race="Zerg", seen_greater_spire_or_broodlord=True, seen_lurker=True),
            EnemyRead(race="Zerg", seen_mass_roach=True),
            EnemyRead(race="Protoss", seen_one_base_allin=True),
        ):
            for minerals, gas in ((200, 100), (200, 600), (700, 50)):
                plan = compute_plan(
                    _snap(time=250.0, bases=2, minerals=minerals, vespene=gas, stargates=2, fleet_beacons=1),
                    intel,
                )
                self.assertTrue(math.isclose(sum(plan.composition.values()), 1.0))

    def test_mass_roach_does_not_false_trigger_on_fog_of_war_and_triggers_on_roach_warren(self):
        """Regression (Wave 1 Challenge 2 & Finding 2): Roach+Hydra -> fog keeps seen_mass_roach False; RoachWarren + 3 Roaches triggers True."""
        from types import SimpleNamespace
        from sc2.position import Point2
        from bot.intel import IntelTracker

        class _FakeUnits(list):
            def closest_distance_to(self, u):
                return min((x.position.distance_to(u.position) for x in self), default=999.0)

        def _u(utype, pos=(80.0, 80.0)):
            return SimpleNamespace(type_id=utype, position=Point2(pos), is_cloaked=False, is_burrowed=False)

        def _bot(t, enemies, structs):
            return SimpleNamespace(
                enemy_race=SimpleNamespace(name="Zerg"),
                time=t,
                enemy_units=enemies,
                enemy_structures=structs,
                townhalls=_FakeUnits([_u(UnitID.NEXUS, (10.0, 10.0))]),
                calculate_unit_value=lambda _t: SimpleNamespace(minerals=75, vespene=25),
            )

        tr = IntelTracker()
        r1 = tr.update(
            _bot(
                420.0,
                [_u(UnitID.ROACH) for _ in range(10)] + [_u(UnitID.HYDRALISK) for _ in range(50)],
                [_u(UnitID.HATCHERY, (90.0, 90.0))],
            )
        )
        self.assertFalse(r1.seen_mass_roach)
        # Empty-vision fog tick MUST NOT latch seen_mass_roach
        r2 = tr.update(_bot(425.0, [], []))
        self.assertFalse(r2.seen_mass_roach)

        # Roach Warren + 3 Roaches (no light swarm) triggers early mass-Roach response
        tr_rw = IntelTracker()
        r_rw = tr_rw.update(
            _bot(
                240.0,
                [_u(UnitID.ROACH) for _ in range(3)],
                [_u(UnitID.HATCHERY, (90.0, 90.0)), _u(UnitID.ROACHWARREN, (88.0, 88.0))],
            )
        )
        self.assertTrue(r_rw.seen_mass_roach)

    def test_one_base_allin_does_not_false_trigger_on_six_zerglings_or_five_marines(self):
        """Regression (Wave 1 Finding 2 / Challenge 4): 6 Zerglings or 5 Marines before 3:30 with unscouted natural must NOT trigger seen_one_base_allin."""
        from types import SimpleNamespace
        from sc2.position import Point2
        from bot.intel import IntelTracker

        costs = {
            UnitID.ZERGLING: (25, 0),
            UnitID.MARINE: (50, 0),
            UnitID.ZEALOT: (100, 0),
        }

        class _FakeUnits(list):
            def closest_distance_to(self, u):
                return min((x.position.distance_to(u.position) for x in self), default=999.0)

        def _u(utype, pos=(60.0, 60.0)):
            return SimpleNamespace(type_id=utype, position=Point2(pos), is_cloaked=False, is_burrowed=False)

        def _bot(race, t, enemies):
            return SimpleNamespace(
                enemy_race=SimpleNamespace(name=race),
                time=t,
                enemy_units=enemies,
                enemy_structures=[],
                townhalls=_FakeUnits([_u(UnitID.NEXUS, (10.0, 10.0))]),
                calculate_unit_value=lambda ut: SimpleNamespace(minerals=costs[ut][0], vespene=costs[ut][1]),
            )

        r_z = IntelTracker().update(_bot("Zerg", 180.0, [_u(UnitID.ZERGLING) for _ in range(6)]))
        self.assertFalse(r_z.seen_one_base_allin)

        r_t = IntelTracker().update(_bot("Terran", 190.0, [_u(UnitID.MARINE) for _ in range(5)]))
        self.assertFalse(r_t.seen_one_base_allin)

        # 5 Zealots = 500 army value >= 450 DOES trigger 1-base all-in defense
        r_p = IntelTracker().update(_bot("Protoss", 180.0, [_u(UnitID.ZEALOT) for _ in range(5)]))
        self.assertTrue(r_p.seen_one_base_allin)

    def test_no_forge_upgrades_emitted_when_target_forges_is_zero(self):
        """Regression (Wave 1 Finding 2): prevent ares UpgradeController from building a 02:16 Forge when target_forges == 0."""
        forge_upgrades = {
            UpgradeId.PROTOSSGROUNDWEAPONSLEVEL1,
            UpgradeId.PROTOSSGROUNDWEAPONSLEVEL2,
            UpgradeId.PROTOSSGROUNDWEAPONSLEVEL3,
            UpgradeId.PROTOSSGROUNDARMORSLEVEL1,
            UpgradeId.PROTOSSGROUNDARMORSLEVEL2,
            UpgradeId.PROTOSSGROUNDARMORSLEVEL3,
            UpgradeId.PROTOSSSHIELDSLEVEL1,
        }
        for intel in (
            EnemyRead(race="Zerg"),
            EnemyRead(race="Zerg", seen_mass_roach=True),
            EnemyRead(race="Protoss", seen_mass_air=True),
        ):
            snap = _snap(time=140.0, bases=2, forges=0, robos=1)
            plan = compute_plan(snap, intel)
            self.assertEqual(plan.target_forges, 0)
            self.assertTrue(forge_upgrades.isdisjoint(plan.upgrades), f"Unexpected forge upgrades: {plan.upgrades}")

    def test_early_pvz_two_base_does_not_prematurely_rush_robo_bay(self):
        """Regression (Wave 1 Finding 2): early 2-base PvZ without light swarm/splash must not rush RoboticsBay or ExtendedThermalLance."""
        early_snap = _snap(time=260.0, bases=2, robos=1, has_robo_bay=False)
        early_intel = EnemyRead(race="Zerg", seen_bases=2, seen_mass_roach=False, seen_splash=False)
        early_plan = compute_plan(early_snap, early_intel)
        self.assertFalse(early_plan.want_robo_bay)
        self.assertNotIn(UpgradeId.EXTENDEDTHERMALLANCE, early_plan.upgrades)

        # Late game PvZ (>= 420s) without mass_roach unlocks RoboticsBay + ExtendedThermalLance
        late_snap = _snap(time=430.0, bases=2, robos=1, has_robo_bay=False)
        late_plan = compute_plan(late_snap, early_intel)
        self.assertTrue(late_plan.want_robo_bay)
        self.assertIn(UpgradeId.EXTENDEDTHERMALLANCE, late_plan.upgrades)

    def test_l009_early_spawning_pool_triggers_one_base_defense(self):
        """Lesson L009 (twelvepool / 12PoolBot / Crawler): early Spawning Pool triggers HOLD + 1-base defense."""
        from types import SimpleNamespace
        from sc2.position import Point2
        from bot.intel import IntelTracker

        pool = SimpleNamespace(type_id=UnitID.SPAWNINGPOOL, position=Point2((120.0, 120.0)), build_progress=0.9)
        bot = SimpleNamespace(
            time=85.0,
            enemy_race=SimpleNamespace(name="Zerg"),
            enemy_units=[],
            enemy_structures=[pool],
            townhalls=[],
            calculate_unit_value=lambda _ut: SimpleNamespace(minerals=200, vespene=0),
        )
        read = IntelTracker().update(bot)
        self.assertTrue(read.seen_early_aggression)
        self.assertTrue(read.seen_one_base_allin)
        plan = compute_plan(_snap(time=85.0, bases=1, pending_bases=0, opening_complete=False), read)
        self.assertEqual(plan.posture, Posture.HOLD)
        self.assertFalse(plan.allow_expand)

    def test_l010_pvp_one_base_stalker_defense_builds_robo_when_gas_banked(self):
        """Lesson L010 (OneBaseStalkerBot / DannySnickers): spend >=200 gas on 1 Robo Immortal vs 1-base Stalkers."""
        plan = compute_plan(
            _snap(time=280.0, bases=1, pending_bases=0, gateways=3, vespene=260, robos=0),
            EnemyRead(race="Protoss", seen_one_base_allin=True),
        )
        self.assertEqual(plan.target_robos, 1)

    def test_l011_pvp_starts_robo_before_three_minutes_for_dt_safety(self):
        """Lesson L011 (who): PvP starts RoboticsFacility by 02:55 (175s) for pre-04:00 DT detection."""
        plan = compute_plan(
            _snap(time=180.0, bases=1, pending_bases=1, robos=0, opening_complete=True),
            EnemyRead(race="Protoss", seen_bases=1),
        )
        self.assertGreaterEqual(plan.target_robos, 1)
        self.assertGreaterEqual(plan.want_observers, 1)

    def test_l014_floating_gas_unlocks_templar_archive_and_archon_production(self):
        """Lesson L014 (Vesper / Slenderina): Twilight + >=400 gas unlocks TemplarArchive + HighTemplar (for Archons)."""
        snap = _snap(
            time=450.0,
            bases=3,
            minerals=250,
            vespene=700,
            has_twilight=True,
            has_templar=True,
            has_robo_bay=True,
        )
        intel = EnemyRead(race="Protoss", seen_bases=3)
        plan = compute_plan(snap, intel)
        self.assertTrue(plan.want_templar_archive)
        self.assertGreater(plan.composition.get(UnitID.HIGHTEMPLAR, 0.0), 0.15)
        self.assertLessEqual(plan.composition.get(UnitID.ZEALOT, 0.0), 0.10)

    def test_l016_three_hatch_early_ling_flood_triggers_zealot_hold(self):
        """Lesson L016 (Crawler): early SpawningPool or >=12 Lings triggers seen_ling_flood even with 3 Hatcheries."""
        from types import SimpleNamespace
        from sc2.position import Point2
        from bot.intel import IntelTracker

        class _FakeUnits(list):
            def closest_distance_to(self, u):
                return min((x.position.distance_to(u.position) for x in self), default=999.0)

        def _u(utype, pos=(80.0, 80.0), progress=1.0):
            return SimpleNamespace(
                type_id=utype,
                position=Point2(pos),
                is_cloaked=False,
                is_burrowed=False,
                build_progress=progress,
            )

        bot = SimpleNamespace(
            time=105.0,
            enemy_race=SimpleNamespace(name="Zerg"),
            enemy_units=[],
            enemy_structures=[
                _u(UnitID.HATCHERY, (90.0, 90.0)),
                _u(UnitID.HATCHERY, (85.0, 85.0)),
                _u(UnitID.HATCHERY, (80.0, 80.0)),
                _u(UnitID.SPAWNINGPOOL, (92.0, 92.0), progress=0.85),
            ],
            townhalls=_FakeUnits([_u(UnitID.NEXUS, (10.0, 10.0))]),
            calculate_unit_value=lambda _ut: SimpleNamespace(minerals=25, vespene=0),
        )
        read = IntelTracker().update(bot)
        self.assertTrue(read.seen_ling_flood)
        self.assertEqual(read.seen_bases, 3)

        plan = compute_plan(_snap(time=180.0, bases=2, gateways=2, opening_complete=True), read)
        self.assertEqual(plan.posture, Posture.HOLD)
        self.assertTrue(plan.freeze_gas_and_tech)
        self.assertGreaterEqual(plan.composition.get(UnitID.ZEALOT, 0.0), 0.60)
        self.assertGreaterEqual(plan.target_gateways, 4)
        self.assertGreaterEqual(plan.shield_batteries_target, 2)

    def test_l019_pvp_midgame_uses_cia_and_charge_first(self):
        """Lesson L019 (Vesper): PvP mid-game ground shifts to CIA (Immortal/Zealot/Archon) with Charge before Blink + 2 Robos on 3 bases."""
        snap = _snap(
            time=400.0,
            bases=3,
            minerals=350,
            vespene=300,
            robos=1,
            has_twilight=True,
            has_templar=True,
            has_robo_bay=True,
        )
        intel = EnemyRead(race="Protoss", seen_bases=3, seen_mass_air=False, seen_tempest=False)
        plan = compute_plan(snap, intel)
        self.assertGreaterEqual(plan.target_robos, 2)
        self.assertGreater(plan.composition.get(UnitID.IMMORTAL, 0.0), plan.composition.get(UnitID.STALKER, 0.0))
        self.assertGreater(plan.composition.get(UnitID.HIGHTEMPLAR, 0.0), 0.18)
        self.assertLess(plan.upgrades.index(UpgradeId.CHARGE), plan.upgrades.index(UpgradeId.BLINKTECH))

    def test_l020_tempest_drops_colossus_and_builds_stargates(self):
        """Lesson L020 (Slenderina): scouted Tempest / FleetBeacon drops RoboticsBay/Colossus and builds Blink Stalker + VoidRay + 2+ Stargates."""
        snap = _snap(time=480.0, bases=3, robos=1, stargates=0, has_robo_bay=True, minerals=300, vespene=450)
        intel = EnemyRead(race="Protoss", seen_bases=3, seen_air_combat=True, seen_tempest=True)
        plan = compute_plan(snap, intel)
        self.assertFalse(plan.want_robo_bay)
        self.assertGreaterEqual(plan.target_stargates, 2)
        self.assertNotIn(UnitID.COLOSSUS, plan.composition)
        self.assertGreater(plan.composition.get(UnitID.STALKER, 0.0), 0.35)
        self.assertGreater(plan.composition.get(UnitID.VOIDRAY, 0.0), 0.30)


class SkillIsolationTests(unittest.TestCase):
    def test_all_core_skills_registered_and_isolated(self):
        by_unit, by_name = build_skill_registry()
        for req in ("stalker", "zealot", "colossus", "immortal", "void_ray", "observer", "probe", "archon"):
            self.assertIn(req, by_name)
        self.assertIn(UnitID.STALKER, by_unit)
        self.assertIn(UnitID.OBSERVER, by_unit)
        self.assertIn(UnitID.ARCHON, by_unit)

    def test_skills_do_not_import_macro_or_strategy_or_other_skills(self):
        """Architectural contract: each skill file can be optimized in parallel without cross-coupling."""
        skills_dir = ARCHON_DIR / "bot" / "skills"
        forbidden = {"bot.macro", "bot.strategy", "bot.intel", "bot.combat", "bot.main"}
        for py in sorted(skills_dir.glob("*.py")):
            if py.name in ("__init__.py", "base.py", "registry.py"):
                continue
            tree = ast.parse(py.read_text(), filename=str(py))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module:
                    self.assertNotIn(node.module, forbidden, f"{py.name} must not import {node.module}")
                    if node.module.startswith("bot.skills.") and node.module != "bot.skills.base":
                        self.fail(f"{py.name} must not import sibling skill {node.module}")


class PropertyMatrixTests(unittest.TestCase):
    """Generic anti-regression property sweeps across (race x time x bases x bank x ThreatProfile)."""

    def test_universal_strategy_properties_across_216_state_matrix(self):
        """Sweep 216 state combinations asserting universal non-regression laws."""
        import math

        threats = [
            ThreatProfile(),
            ThreatProfile(light_ground=0.80, armored_ground=0.20),
            ThreatProfile(armored_ground=0.85, light_ground=0.15),
            ThreatProfile(light_air=0.60, armored_ground=0.40),
            ThreatProfile(armored_air=0.55, long_range_siege=0.35, armored_ground=0.10),
            ThreatProfile(light_ground=0.45, armored_ground=0.45, long_range_siege=0.10),
        ]
        banks = [(200, 100), (200, 650), (750, 50)]
        anti_air_units = {UnitID.STALKER, UnitID.VOIDRAY, UnitID.HIGHTEMPLAR, UnitID.TEMPEST, UnitID.CARRIER}

        checked = 0
        for race in ("Protoss", "Terran", "Zerg"):
            for t in (240.0, 480.0):
                for bases in (2, 3):
                    for minerals, vespene in banks:
                        for threat in threats:
                            checked += 1
                            snap = _snap(
                                time=t,
                                bases=bases,
                                minerals=minerals,
                                vespene=vespene,
                                robos=1,
                                stargates=1 if threat.air_share >= 0.30 else 0,
                                has_twilight=t >= 300.0,
                                has_robo_bay=t >= 400.0,
                                has_templar=t >= 400.0,
                            )
                            intel = EnemyRead(
                                race=race,
                                seen_bases=bases,
                                seen_air_combat=threat.air_share >= 0.25,
                                threat=threat,
                            )
                            plan = compute_plan(snap, intel)

                            # Law 1: composition always normalized and positive
                            self.assertTrue(math.isclose(sum(plan.composition.values()), 1.0))
                            self.assertTrue(all(w > 0.0 for w in plan.composition.values()))

                            # Law 2: high enemy air share guarantees strong anti-air share (>= 0.50)
                            if threat.air_share >= 0.35:
                                aa_weight = sum(plan.composition.get(u, 0.0) for u in anti_air_units)
                                self.assertGreaterEqual(
                                    aa_weight,
                                    0.50,
                                    f"Low anti-air ({aa_weight:.2f}) vs {threat} ({race} t={t})",
                                )

                            # Law 3: gas float with low minerals always suppresses 0-gas Zealots
                            if vespene >= 500 and minerals < 400:
                                self.assertLessEqual(plan.composition.get(UnitID.ZEALOT, 0.0), 0.10)

                            # Law 4: heavy armored air suppresses RoboticsBay/Colossus
                            if threat.armored_air >= 0.35:
                                self.assertFalse(plan.want_robo_bay)

        self.assertEqual(checked, 216)

    def test_monotonic_gateway_scaling_with_bases(self):
        """Universal law: target_gateways never decreases as base count increases (1 -> 2 -> 3 -> 4)."""
        for race in ("Protoss", "Terran", "Zerg"):
            prev = 0
            for bases in (1, 2, 3, 4):
                plan = compute_plan(
                    _snap(time=480.0, bases=bases, minerals=300, vespene=200),
                    EnemyRead(race=race, seen_bases=bases),
                )
                self.assertGreaterEqual(plan.target_gateways, prev)
                prev = plan.target_gateways

    def test_l021_enyo_roach_to_ling_hydra_pivot_unlocks_colossus(self):
        """Lesson L021 (Enyo): Roach->Ling/Hydra pivot unlatches mass_roach and unlocks RoboticsBay/Colossi via ThreatProfile."""
        from types import SimpleNamespace
        from sc2.position import Point2
        from bot.intel import IntelTracker

        class _FakeUnits(list):
            def closest_distance_to(self, u):
                return min((x.position.distance_to(u.position) for x in self), default=999.0)

        def _u(utype, pos=(80.0, 80.0)):
            return SimpleNamespace(type_id=utype, position=Point2(pos), is_cloaked=False, is_burrowed=False)

        def _bot(t, enemies):
            return SimpleNamespace(
                enemy_race=SimpleNamespace(name="Zerg"),
                time=t,
                enemy_units=enemies,
                enemy_structures=[_u(UnitID.HATCHERY, (90.0, 90.0)), _u(UnitID.HATCHERY, (85.0, 85.0))],
                townhalls=_FakeUnits([_u(UnitID.NEXUS, (10.0, 10.0))]),
                calculate_unit_value=lambda ut: SimpleNamespace(
                    minerals=75 if ut == UnitID.ROACH else (100 if ut == UnitID.HYDRALISK else 25),
                    vespene=25 if ut == UnitID.ROACH else (50 if ut == UnitID.HYDRALISK else 0),
                ),
            )

        tr = IntelTracker()
        # Early Roach wave latches seen_mass_roach
        r1 = tr.update(_bot(260.0, [_u(UnitID.ROACH) for _ in range(8)]))
        self.assertTrue(r1.seen_mass_roach)

        # Later Enyo pivots to heavy Zergling + Hydralisk swarm: EMA shifts & seen_mass_roach unlatches
        for step in range(8):
            r2 = tr.update(
                _bot(
                    360.0 + step * 5.0,
                    [_u(UnitID.ZERGLING) for _ in range(30)] + [_u(UnitID.HYDRALISK) for _ in range(8)],
                )
            )
        self.assertFalse(r2.seen_mass_roach)
        self.assertGreaterEqual(r2.threat.light_ground, 0.50)

        plan = compute_plan(_snap(time=400.0, bases=3, robos=2, has_robo_bay=True), r2)
        self.assertTrue(plan.want_robo_bay)
        self.assertIn(UnitID.COLOSSUS, plan.composition)

    def test_unseen_mixed_phoenix_immortal_handled_generically_by_threat_profile(self):
        """Generic adaptability (L012 mini-puck): Phoenix+Immortal threat vector auto-builds Stargates + Stalker/Archon/VoidRay."""
        threat = ThreatProfile(light_air=0.45, armored_ground=0.55)
        intel = EnemyRead(race="Protoss", seen_bases=3, seen_air_combat=True, threat=threat)
        plan = compute_plan(
            _snap(time=450.0, bases=3, robos=1, stargates=1, has_templar=True, vespene=400),
            intel,
        )
        self.assertGreaterEqual(plan.target_stargates, 2)
        self.assertGreater(plan.composition.get(UnitID.STALKER, 0.0) + plan.composition.get(UnitID.VOIDRAY, 0.0) + plan.composition.get(UnitID.HIGHTEMPLAR, 0.0), 0.65)

    def test_l022_hightemplar_omitted_when_gas_low_or_archons_capped(self):
        """Lesson L022 (LoveBuzz / yenniku / LFUX): omit HighTemplar when vespene < 150 or Archons capped so SpawnController never deadlocks."""
        # Low gas (<150) with even HTs: must NOT ask SpawnController for HighTemplar
        plan_low_gas = compute_plan(
            _snap(time=480.0, bases=3, minerals=300, vespene=90, has_templar=True, has_robo_bay=True, unit_counts={UnitID.ARCHON: 1}),
            EnemyRead(race="Terran", seen_bio=True, threat=ThreatProfile(light_ground=0.70, armored_ground=0.30)),
        )
        self.assertNotIn(UnitID.HIGHTEMPLAR, plan_low_gas.composition)

        # Already at Archon cap with moderate gas (<450): omit HighTemplar so Robo/Gate units get gas
        plan_capped = compute_plan(
            _snap(time=480.0, bases=3, minerals=300, vespene=250, army_supply=40.0, has_templar=True, has_robo_bay=True, unit_counts={UnitID.ARCHON: 3}),
            EnemyRead(race="Terran", seen_bio=True, threat=ThreatProfile(light_ground=0.70, armored_ground=0.30)),
        )
        self.assertNotIn(UnitID.HIGHTEMPLAR, plan_capped.composition)

        # Floating gas (>=450): HighTemplar re-enabled even above Archon cap as gas sink
        plan_float = compute_plan(
            _snap(time=480.0, bases=3, minerals=200, vespene=600, army_supply=40.0, has_templar=True, has_robo_bay=True, unit_counts={UnitID.ARCHON: 3}),
            EnemyRead(race="Terran", seen_bio=True, threat=ThreatProfile(light_ground=0.70, armored_ground=0.30)),
        )
        self.assertIn(UnitID.HIGHTEMPLAR, plan_float.composition)

    def test_l023_priority_colossus_trains_and_reserves_without_gas_deadlock(self):
        """Lesson L023 (LFUX / LoveBuzz / Enyo): RoboBay ready trains/reserves Colossus when gas>=140 and never deadlocks when gas<140."""
        from types import SimpleNamespace
        from bot.macro import MacroExecutor

        class _FakeGroup(list):
            @property
            def amount(self):
                return len(self)

            @property
            def ready(self):
                return self

            @property
            def idle(self):
                return self

            @property
            def not_structure(self):
                return self

        class _FakeRobo:
            def __init__(self):
                self.trained = []

            def train(self, ut):
                self.trained.append(ut)

        def _fake_bot(minerals, vespene, colossi=0, supply_left=10):
            robo = _FakeRobo()
            bay = _FakeGroup([SimpleNamespace()])
            robos = _FakeGroup([robo])
            col_group = _FakeGroup([SimpleNamespace() for _ in range(colossi)])
            workers = _FakeGroup([SimpleNamespace() for _ in range(44)])
            all_units = _FakeGroup([SimpleNamespace() for _ in range(60)])

            def _structures(ut):
                if ut == UnitID.ROBOTICSBAY:
                    return bay
                if ut == UnitID.ROBOTICSFACILITY:
                    return robos
                return _FakeGroup()

            class _UnitsCallable(_FakeGroup):
                def __call__(self, ut):
                    return col_group if ut == UnitID.COLOSSUS else _FakeGroup()

            units_obj = _UnitsCallable(all_units)
            bot = SimpleNamespace(
                minerals=minerals,
                vespene=vespene,
                supply_left=supply_left,
                structures=_structures,
                units=units_obj,
                workers=workers,
                already_pending=lambda _ut: 0,
                can_afford=lambda ut: minerals >= 300 and vespene >= 200,
            )
            return bot, robo

        plan = compute_plan(
            _snap(time=330.0, bases=2, robos=1, has_robo_bay=True, minerals=240, vespene=180),
            EnemyRead(race="Terran", seen_bio=True, threat=ThreatProfile(light_ground=0.75, armored_ground=0.25)),
        )
        # Before 420s with no cloak, keep 1 Observer so Robo prioritizes Colossi
        self.assertEqual(plan.want_observers, 1)
        self.assertIn(UnitID.COLOSSUS, plan.composition)

        exe = MacroExecutor()
        # Case 1: Affordable -> trains Colossus directly from idle Robo
        b1, r1 = _fake_bot(minerals=320, vespene=210)
        self.assertFalse(exe._train_priority_colossi(b1, plan))
        self.assertEqual(r1.trained, [UnitID.COLOSSUS])

        # Case 2: Close to affordable (240m/180g) -> reserves minerals briefly (~2s)
        b2, r2 = _fake_bot(minerals=240, vespene=180)
        self.assertTrue(exe._train_priority_colossi(b2, plan))
        self.assertEqual(r2.trained, [])

        # Case 3: Gas-starved (240m/80g) -> must NOT block Warp Gates
        b3, r3 = _fake_bot(minerals=240, vespene=80)
        self.assertFalse(exe._train_priority_colossi(b3, plan))


if __name__ == "__main__":
    unittest.main(verbosity=2)
