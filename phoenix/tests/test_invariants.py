"""Unit & invariant tests for PhoenixBot macro, production, intel, and defense logic.

Run with:
    /home/antigravity/venv312/bin/python -m pytest phoenix/tests/test_invariants.py -v
"""

import ast
import pathlib
import sys
from collections import defaultdict
from types import SimpleNamespace
from unittest.mock import MagicMock

PHOENIX_DIR = pathlib.Path(__file__).resolve().parent.parent
if str(PHOENIX_DIR) not in sys.path:
    sys.path.insert(0, str(PHOENIX_DIR))

from ares.behaviors.macro import BuildStructure  # noqa: E402
from ares.behaviors.macro.macro_plan import MacroPlan  # noqa: E402
from sc2.data import Race  # noqa: E402
from sc2.ids.unit_typeid import UnitTypeId as UnitID  # noqa: E402
from sc2.ids.upgrade_id import UpgradeId  # noqa: E402
from sc2.position import Point2  # noqa: E402

from bot.consts import CAPITAL_AIR_COMP, MIXED_ROBO_COMP  # noqa: E402
from bot.main import PhoenixBot  # noqa: E402


class FakeUnits(list):
    """Minimal python-sc2 Units stub supporting .amount, .ready, .idle, .filter, .of_type."""

    @property
    def amount(self) -> int:
        return len(self)

    @property
    def ready(self) -> "FakeUnits":
        return FakeUnits([u for u in self if getattr(u, "is_ready", True)])

    @property
    def idle(self) -> "FakeUnits":
        return FakeUnits([u for u in self if getattr(u, "is_idle", True)])

    @property
    def first(self):
        return self[0]

    def filter(self, fn) -> "FakeUnits":
        return FakeUnits([u for u in self if fn(u)])

    def of_type(self, types) -> "FakeUnits":
        tset = {types} if isinstance(types, UnitID) else set(types)
        return FakeUnits([u for u in self if u.type_id in tset])

    __call__ = of_type

    def closest_to(self, pos):
        return min(self, key=lambda u: u.distance_to(pos))

    def closest_distance_to(self, pos) -> float:
        return min(u.distance_to(pos) for u in self)

    def closer_than(self, dist: float, pos) -> "FakeUnits":
        return FakeUnits([u for u in self if u.distance_to(pos) < dist])


def make_unit(
    type_id: UnitID,
    pos: tuple[float, float] = (50.0, 50.0),
    *,
    is_ready: bool = True,
    is_idle: bool = True,
    is_cloaked: bool = False,
    is_burrowed: bool = False,
    is_revealed: bool = False,
    is_flying: bool = False,
    is_memory: bool = False,
    is_hallucination: bool = False,
) -> MagicMock:
    u = MagicMock()
    u.type_id = type_id
    u.position = Point2(pos)
    u.is_ready = is_ready
    u.is_idle = is_idle
    u.is_cloaked = is_cloaked
    u.is_burrowed = is_burrowed
    u.is_revealed = is_revealed
    u.is_flying = is_flying
    u.is_memory = is_memory
    u.is_hallucination = is_hallucination
    u.distance_to.side_effect = lambda other: u.position.distance_to(
        other.position if hasattr(other, "position") else other
    )
    return u


def make_bot(
    *,
    time: float = 360.0,
    minerals: int = 200,
    vespene: int = 400,
    supply_used: int = 75,
    supply_cap: int = 86,
    supply_workers: int = 46,
    townhalls: list | None = None,
    structures: list | None = None,
    units: list | None = None,
    enemy_units: list | None = None,
    enemy_structures: list | None = None,
    enemy_army_dict: dict | None = None,
    upgrades: set | None = None,
    pending_units: dict | None = None,
    pending_upgrades: set | None = None,
    enemy_race: Race = Race.Terran,
) -> PhoenixBot:
    """Create a headless PhoenixBot with controllable mock game state."""
    bot = PhoenixBot()
    bot._all_in_read = False

    ths = FakeUnits(
        townhalls
        if townhalls is not None
        else [make_unit(UnitID.NEXUS, (20.0, 20.0)), make_unit(UnitID.NEXUS, (35.0, 25.0))]
    )
    all_structs = FakeUnits(structures if structures is not None else [])
    all_units = FakeUnits(units if units is not None else [])
    e_units = FakeUnits(enemy_units if enemy_units is not None else [])
    e_structs = FakeUnits(enemy_structures if enemy_structures is not None else [])
    p_units = pending_units or {}
    p_upgs = pending_upgrades or set()

    class TestBot(PhoenixBot):
        @property
        def time(self) -> float:
            return self._t_time

        @property
        def time_formatted(self) -> str:
            return f"{int(self._t_time // 60):02d}:{int(self._t_time % 60):02d}"

        @property
        def start_location(self) -> Point2:
            return Point2((20.0, 20.0))

        @property
        def main_base_ramp(self):
            return SimpleNamespace(top_center=Point2((28.0, 28.0)))

        @property
        def mediator(self):
            return self._t_mediator

    def _wrap_callable(flist: FakeUnits):
        class CallableUnits(FakeUnits):
            def __call__(self, uid):
                return self.of_type(uid)

        return CallableUnits(flist)

    tb = TestBot()
    tb._all_in_read = False
    tb._t_time = time
    tb.minerals = minerals
    tb.vespene = vespene
    tb.supply_used = supply_used
    tb.supply_cap = supply_cap
    tb.supply_left = supply_cap - supply_used
    tb.supply_workers = supply_workers
    tb.townhalls = ths
    tb.structures = _wrap_callable(all_structs)
    tb.units = _wrap_callable(all_units)
    tb.enemy_units = _wrap_callable(e_units)
    tb.enemy_structures = _wrap_callable(e_structs)
    tb.enemy_race = enemy_race

    tb.state = SimpleNamespace(upgrades=set(upgrades or set()))
    tb.already_pending = lambda uid: p_units.get(uid, 0)
    tb.already_pending_upgrade = lambda upg: 1.0 if upg in p_upgs else 0.0
    tb.structure_present_or_pending = (
        lambda uid: bool(tb.structures(uid)) or tb.already_pending(uid) > 0
    )
    tb.not_started_but_in_building_tracker = lambda uid: False
    tb.in_pathing_grid = lambda pos: True

    supply_costs = {
        UnitID.COLOSSUS: 6.0,
        UnitID.IMMORTAL: 4.0,
        UnitID.STALKER: 2.0,
        UnitID.ZEALOT: 2.0,
        UnitID.SIEGETANKSIEGED: 3.0,
        UnitID.MARINE: 1.0,
        UnitID.MARAUDER: 2.0,
    }
    tb.calculate_supply_cost = lambda uid: supply_costs.get(uid, 2.0)
    tb.get_total_supply = lambda us: sum(
        tb.calculate_supply_cost(u.type_id) for u in us
    )
    unit_costs = {
        UnitID.COLOSSUS: (300, 200),
        UnitID.IMMORTAL: (275, 100),
        UnitID.OBSERVER: (25, 75),
    }
    tb.can_afford = lambda item: (
        tb.minerals >= unit_costs[item][0] and tb.vespene >= unit_costs[item][1]
        if item in unit_costs
        else tb.minerals >= 150 and tb.vespene >= 150
    )

    ea_dict = defaultdict(list)
    for k, v in (enemy_army_dict or {}).items():
        ea_dict[k] = list(v)
    tb._t_mediator = SimpleNamespace(
        get_enemy_army_dict=ea_dict,
        get_building_tracker_dict={},
        request_building_placement=lambda **kw: Point2((20.0, 20.0)),
    )
    return tb


# ---------------------------------------------------------------------------
# 1. Gas / Mineral Economy Balance Invariants (Root Cause 1)
# ---------------------------------------------------------------------------
def test_gas_worker_throttling_prevents_mineral_starvation():
    bot = make_bot(vespene=200)
    assert bot._desired_workers_per_gas() == 3

    bot.vespene = 400
    assert bot._desired_workers_per_gas() == 2

    bot.vespene = 650
    assert bot._desired_workers_per_gas() == 1


def test_assimilator_cap_scales_with_worker_saturation():
    ths3 = [make_unit(UnitID.NEXUS) for _ in range(3)]
    ths4 = [make_unit(UnitID.NEXUS) for _ in range(4)]

    # 30 workers on 2 bases -> max 2 Assimilators (not 4)
    assert make_bot(supply_workers=30)._desired_gas_buildings() == 2
    # 48 workers on 3 bases -> max 4 Assimilators (not 6!)
    assert make_bot(supply_workers=48, townhalls=ths3)._desired_gas_buildings() == 4
    # 60 workers on 3 bases -> 6 Assimilators
    assert make_bot(supply_workers=60, townhalls=ths3)._desired_gas_buildings() == 6
    # 70 workers on 4 bases -> 8 Assimilators
    assert make_bot(supply_workers=70, townhalls=ths4)._desired_gas_buildings() == 8


# ---------------------------------------------------------------------------
# 2. Colossus Supply-Left & Save-Timeout Deadlock Invariants (Root Cause 2)
# ---------------------------------------------------------------------------
def test_colossus_reserves_even_when_supply_left_below_6_with_pending_pylon():
    robo = make_unit(UnitID.ROBOTICSFACILITY)
    bay = make_unit(UnitID.ROBOTICSBAY)
    stalkers = [make_unit(UnitID.STALKER) for _ in range(8)]
    bot = make_bot(
        time=400.0,
        minerals=220,
        vespene=450,
        supply_used=83,
        supply_cap=86,  # supply_left == 3 (< 6!)
        supply_workers=48,
        structures=[robo, bay],
        units=stalkers,
        pending_units={UnitID.PYLON: 1},
    )
    bot._enemy_armored_light_supply = lambda: (18.0, 20.0)

    res_m, res_g = bot._train_robo_units(MIXED_ROBO_COMP)
    assert (res_m, res_g) == (300, 200), (
        "Colossus must reserve (300, 200) while a Pylon is warping so "
        "SpawnController cannot steal the 6 supply on completion"
    )


def test_colossus_save_window_survives_10_seconds_without_aborting():
    robo = make_unit(UnitID.ROBOTICSFACILITY)
    bay = make_unit(UnitID.ROBOTICSBAY)
    stalkers = [make_unit(UnitID.STALKER) for _ in range(8)]
    bot = make_bot(
        time=400.0,
        minerals=240,
        vespene=450,
        supply_used=76,
        supply_cap=86,
        supply_workers=48,
        structures=[robo, bay],
        units=stalkers,
    )
    bot._enemy_armored_light_supply = lambda: (18.0, 20.0)

    assert bot._train_robo_units(MIXED_ROBO_COMP) == (300, 200)
    # 10s later (past the old 8s timeout), Colossus must STILL hold its reservation
    bot._t_time = 410.0
    assert bot._train_robo_units(MIXED_ROBO_COMP) == (300, 200)
    # Once minerals hit 300, Colossus trains immediately
    bot.minerals = 300
    assert bot._train_robo_units(MIXED_ROBO_COMP) == (0, 0)
    robo.train.assert_called_once_with(UnitID.COLOSSUS)


def test_ready_robotics_bay_trains_colossus_even_in_immortal_comp():
    from bot.consts import IMMORTAL_COMP

    robo = make_unit(UnitID.ROBOTICSFACILITY)
    bay = make_unit(UnitID.ROBOTICSBAY)
    units = [make_unit(UnitID.STALKER) for _ in range(8)] + [
        make_unit(UnitID.IMMORTAL) for _ in range(3)
    ]
    bot = make_bot(
        time=420.0,
        minerals=320,
        vespene=300,
        supply_used=80,
        supply_cap=94,
        structures=[robo, bay],
        units=units,
    )
    bot._enemy_armored_light_supply = lambda: (16.0, 4.0)
    bot._enemy_air_supply = lambda: 0.0
    assert bot._train_robo_units(IMMORTAL_COMP) == (0, 0)
    robo.train.assert_called_once_with(UnitID.COLOSSUS)


# ---------------------------------------------------------------------------
# 3. TwilightCouncil / Forge Unstarvation & Charge-First Invariants (Root Cause 3)
# ---------------------------------------------------------------------------
def test_charge_prioritized_before_blink_vs_terran_bio_and_pvp_ground():
    # Marauder Bio without Tanks prioritizes Charge first
    bio_bot = make_bot(
        enemy_race=Race.Terran,
        enemy_army_dict={
            UnitID.MARINE: [make_unit(UnitID.MARINE) for _ in range(8)],
            UnitID.MARAUDER: [make_unit(UnitID.MARAUDER) for _ in range(3)],
        },
    )
    bio_bot._enemy_air_supply = lambda: 0.0
    bio_bot._enemy_armored_light_supply = lambda: (6.0, 8.0)
    assert bio_bot._next_twilight_upgrade() == UpgradeId.CHARGE

    # Siege Tank Terran prioritizes Charge first so Chargelots break Tank lines
    tank_bot = make_bot(
        enemy_race=Race.Terran,
        enemy_army_dict={
            UnitID.MARINE: [make_unit(UnitID.MARINE) for _ in range(10)],
            UnitID.SIEGETANKSIEGED: [make_unit(UnitID.SIEGETANKSIEGED) for _ in range(2)],
        },
    )
    tank_bot._enemy_air_supply = lambda: 0.0
    tank_bot._enemy_armored_light_supply = lambda: (6.0, 10.0)
    assert tank_bot._next_twilight_upgrade() == UpgradeId.CHARGE

    pvp_bot = make_bot(
        enemy_race=Race.Protoss,
        enemy_army_dict={UnitID.IMMORTAL: [make_unit(UnitID.IMMORTAL)]},
    )
    pvp_bot._enemy_air_supply = lambda: 0.0
    pvp_bot._enemy_armored_light_supply = lambda: (4.0, 0.0)
    assert pvp_bot._next_twilight_upgrade() == UpgradeId.CHARGE

    air_bot = make_bot()
    air_bot._enemy_air_supply = lambda: 14.0
    air_bot._enemy_armored_light_supply = lambda: (0.0, 0.0)
    assert air_bot._next_twilight_upgrade() == UpgradeId.BLINKTECH


def test_idle_twilight_and_forge_reserve_even_when_other_reserve_active():
    twi = make_unit(UnitID.TWILIGHTCOUNCIL)
    forge = make_unit(UnitID.FORGE)
    core = make_unit(UnitID.CYBERNETICSCORE)
    robo = make_unit(UnitID.ROBOTICSFACILITY)
    bot = make_bot(
        time=310.0,
        minerals=110,
        vespene=300,
        structures=[core, robo, twi, forge],
        enemy_army_dict={UnitID.MARAUDER: [make_unit(UnitID.MARAUDER)] * 3},
    )
    bot._enemy_air_supply = lambda: 0.0
    bot._enemy_armored_light_supply = lambda: (6.0, 0.0)
    bot._serious_home_threat = lambda: False

    # Even with an existing 50m/50g reserve, idle Twilight/Forge must reserve >= 100m/100g
    res_m, res_g = bot._plan_tech_progression(
        MacroPlan(),
        MIXED_ROBO_COMP,
        Point2((20.0, 20.0)),
        True,
        False,
        24.0,
        50,
        50,
    )
    assert res_m >= 100 and res_g >= 100


# ---------------------------------------------------------------------------
# 4. Robo Scaling Invariants (No 3rd Robo on 2-3 Bases / No Extra Robo vs VoidRays)
# ---------------------------------------------------------------------------
def test_no_extra_robo_vs_voidray_comp_or_3rd_robo_on_3base_gas_float():
    ths3 = [make_unit(UnitID.NEXUS) for _ in range(3)]
    robos2 = [make_unit(UnitID.ROBOTICSFACILITY) for _ in range(2)]
    bot = make_bot(
        time=380.0,
        minerals=200,
        vespene=650,
        supply_workers=48,
        townhalls=ths3,
        structures=robos2,
    )
    bot._enemy_air_supply = lambda: 0.0
    bot._enemy_armored_light_supply = lambda: (12.0, 12.0)
    bot._serious_home_threat = lambda: False

    plan = MacroPlan()
    bot._plan_scaling_and_late_tech(
        plan, MIXED_ROBO_COMP, Point2((20.0, 20.0)), True, False, True, 30.0, 0, 0
    )
    queued_robos = [
        b
        for b in plan.macros
        if isinstance(b, BuildStructure) and b.structure_id == UnitID.ROBOTICSFACILITY
    ]
    assert not queued_robos, "Should not build 3rd Robo on 3 bases with only 48 workers"

    # Also never queue 2nd Robo when CAPITAL_AIR_COMP (VOIDRAY) is active
    bot_vr = make_bot(
        time=380.0,
        minerals=250,
        vespene=600,
        supply_workers=52,
        townhalls=ths3,
        structures=[make_unit(UnitID.ROBOTICSFACILITY)],
    )
    bot_vr._enemy_air_supply = lambda: 12.0
    bot_vr._enemy_armored_light_supply = lambda: (0.0, 0.0)
    bot_vr._serious_home_threat = lambda: False
    plan_vr = MacroPlan()
    bot_vr._plan_scaling_and_late_tech(
        plan_vr, CAPITAL_AIR_COMP, Point2((20.0, 20.0)), True, False, True, 30.0, 0, 0
    )
    assert not [
        b
        for b in plan_vr.macros
        if isinstance(b, BuildStructure) and b.structure_id == UnitID.ROBOTICSFACILITY
    ]


# ---------------------------------------------------------------------------
# 5. PvP Unarmed Observer Cloak-Latch Invariant (Iter 35 Fix)
# ---------------------------------------------------------------------------
def test_enemy_observer_does_not_latch_detection_but_banshee_does():
    obs = make_unit(UnitID.OBSERVER, is_cloaked=True)
    tumor = make_unit(UnitID.CREEPTUMORBURROWED, is_burrowed=True)
    bot = make_bot(enemy_units=[obs, tumor])
    bot._update_detection()
    assert bot._need_detection is False
    assert bot._unrevealed_non_mine([obs, tumor]) == []

    banshee = make_unit(UnitID.BANSHEE, is_cloaked=True)
    bot.enemy_units.append(banshee)
    bot._update_detection()
    assert bot._need_detection is True
    assert bot._unrevealed_non_mine([obs, banshee]) == [banshee]


# ---------------------------------------------------------------------------
# 6. Anti-Trickle Tank-Contain Leash Invariant (Root Cause 5)
# ---------------------------------------------------------------------------
def test_leash_prevents_trickle_into_sieged_tanks_shelling_outer_pylon():
    # Nexus at (20,20), outer Pylon at (36,20), 6 sieged Tanks (18 supply) at (42,20)
    # Distance to Nexus = 22 (> 13.5), distance to Pylon = 6 (< 14.5)
    nexus = make_unit(UnitID.NEXUS, (20.0, 20.0))
    pylon = make_unit(UnitID.PYLON, (36.0, 20.0))
    tanks = [make_unit(UnitID.SIEGETANKSIEGED, (42.0, 20.0)) for _ in range(6)]
    bot = make_bot(
        townhalls=[nexus],
        structures=[nexus, pylon],
        enemy_units=tanks,
    )
    bot._fortified_static_supply = lambda pos, r: 0.0

    # With only 4 supply (< 75% of 18), keep the defensive leash instead of trickling!
    leash = bot._compute_single_front_leash(tanks[0], bot.townhalls.ready, forces_supply=4.0)
    assert leash is not None

    # If the enemy is actually shelling our Nexus (< 13.5), break leash immediately!
    close_tanks = [make_unit(UnitID.SIEGETANKSIEGED, (30.0, 20.0)) for _ in range(6)]
    bot.enemy_units[:] = close_tanks
    leash_nexus = bot._compute_single_front_leash(
        close_tanks[0], bot.townhalls.ready, forces_supply=4.0
    )
    assert leash_nexus is None


# ---------------------------------------------------------------------------
# 7. Architecture & Symbol Integrity Invariant
# ---------------------------------------------------------------------------
def test_modular_architecture_symbols_and_method_size_budget():
    bot = PhoenixBot()
    known_attrs = set(dir(bot)) | {
        "_tuner",
        "_attack_at_supply",
        "_pressure_valve_supply",
        "_regroup_below_supply",
        "_emergency_exit_seconds",
        "_emergency_comp",
        "_all_in_read",
        "current_base_target",
        "expansions_generator",
    }
    missing = []
    oversized = []
    for py_file in sorted((PHOENIX_DIR / "bot").glob("*.py")):
        tree = ast.parse(py_file.read_text(), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                length = node.end_lineno - node.lineno + 1
                if length > 125:
                    oversized.append((py_file.name, node.name, length))
            if (
                py_file.name != "tuning.py"
                and isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == "self"
                and node.attr.startswith("_")
                and node.attr not in known_attrs
            ):
                missing.append((py_file.name, node.attr))
    assert missing == [], f"Undefined self._* references: {missing}"
    assert oversized == [], f"Methods exceeding 125 lines: {oversized}"


# ---------------------------------------------------------------------------
# 8. Early Victory Conversion & 1-Base Hold Invariants (Iteration 37)
# ---------------------------------------------------------------------------
def test_overwhelming_lead_pushes_immediately_and_does_not_regroup():
    from ares.consts import EngagementResult

    ths4 = [make_unit(UnitID.NEXUS) for _ in range(4)]
    forces = FakeUnits([make_unit(UnitID.STALKER) for _ in range(18)])  # 36 supply
    enemy = FakeUnits([make_unit(UnitID.STALKER) for _ in range(5)])  # 10 supply
    bot = make_bot(time=600.0, supply_used=110, townhalls=ths4)
    bot._enemy_has_expanded = True
    bot._attack_at_supply = 25.0
    bot._regroup_below_supply = 12.0
    bot._pressure_valve_supply = 72.0
    bot._t_mediator.get_all_enemy = enemy
    bot._t_mediator.can_win_fight = lambda **kw: EngagementResult.VICTORY_EMPHATIC
    bot._fortified_static_supply = lambda pos, r: 0.0

    # On 4 bases at 10:00, normal threshold is 68 supply, but 36 vs 10 (3.6:1) must push NOW!
    bot._commenced_attack = False
    bot._update_attack_decision(forces, 36.0, enemy, Point2((120.0, 120.0)))
    assert bot._commenced_attack is True

    # Even if forces dip to 24 supply (below 34 regroup floor) while still dominating 24 vs 6, keep pushing!
    small_enemy = FakeUnits([make_unit(UnitID.STALKER) for _ in range(3)])
    bot._t_mediator.get_all_enemy = small_enemy
    bot._update_attack_decision(forces, 24.0, small_enemy, Point2((120.0, 120.0)))
    assert bot._commenced_attack is True

    # Must NOT fire into fog-of-war (sim_enemy_sup == 0) before staging threshold
    bot._commenced_attack = False
    empty_enemy = FakeUnits([])
    bot._t_mediator.get_all_enemy = empty_enemy
    bot._update_attack_decision(forces, 36.0, empty_enemy, Point2((120.0, 120.0)))
    assert bot._commenced_attack is False

    # Must NOT fire against known Siege Tanks even with 36 vs 6 supply
    tanks = FakeUnits([make_unit(UnitID.SIEGETANKSIEGED) for _ in range(2)])
    bot._t_mediator.get_all_enemy = tanks
    bot._update_attack_decision(forces, 36.0, tanks, Point2((120.0, 120.0)))
    assert bot._commenced_attack is False


def test_two_base_hold_stages_worker_cap_by_army_supply():
    bot = make_bot(time=220.0)
    assert bot._desired_worker_target(army_supply=8.0, two_base_hold=True) == 28
    assert bot._desired_worker_target(army_supply=20.0, two_base_hold=True) == 34
    assert bot._desired_worker_target(army_supply=30.0, two_base_hold=True) == 38


def test_one_base_defense_builds_units_before_extra_gateways():
    builds_txt = (PHOENIX_DIR / "protoss_builds.yml").read_text()
    section = builds_txt.split("OneBaseDefense:", 1)[1]
    assert "- 19 zealot" in section
    assert "- 21 stalker" in section
    assert section.index("- 19 zealot") < section.index("- 22 gateway")


def test_one_base_defense_hands_off_to_macro_when_stalled_or_breached():
    class FakeRunner:
        def __init__(self):
            self.build_completed = False

        def set_build_completed(self):
            self.build_completed = True

    core = make_unit(UnitID.CYBERNETICSCORE)
    proxy_zealots = [make_unit(UnitID.ZEALOT, (25.0, 20.0)) for _ in range(2)]

    # Case 1: main breached during OneBaseDefense with CyberCore -> immediate handoff
    bot = make_bot(
        time=100.0,
        minerals=100,
        supply_used=16,
        structures=[core],
        enemy_units=proxy_zealots,
    )
    bot._defense_opening = True
    bot._emergency = True
    bot.build_order_runner = FakeRunner()
    bot._check_build_order_watchdog()
    assert bot.build_order_runner.build_completed is True

    # Case 2: supply dropped below 21 after proxy skirmish at t=118s -> hands off instead of deadlocking
    bot2 = make_bot(time=118.0, minerals=120, supply_used=15, structures=[core])
    bot2._defense_opening = True
    bot2._emergency = True
    bot2.build_order_runner = FakeRunner()
    bot2._check_build_order_watchdog()
    assert bot2.build_order_runner.build_completed is True


# ---------------------------------------------------------------------------
# 9. Pre-CyberCore Emergency Zealots, Lead Observer Escort & Banshee AA (Iter 39)
# ---------------------------------------------------------------------------
def test_emergency_trains_zealots_before_cybercore_ready():
    from bot.macro import ZEALOT_DUMP_COMP

    gw = make_unit(UnitID.GATEWAY, is_ready=True)
    core_pending = make_unit(UnitID.CYBERNETICSCORE, is_ready=False)
    bot = make_bot(time=85.0, structures=[gw, core_pending])
    bot._emergency = True
    bot._defense_opening = True
    bot._enemy_air_supply = lambda: 0.0
    bot._enemy_armored_light_supply = lambda: (0.0, 4.0)
    assert bot._select_macro_comp(enemy_cannons_near_home=False) is ZEALOT_DUMP_COMP


def test_lead_observer_stays_with_army_during_detection_regroup():
    obs0 = make_unit(UnitID.OBSERVER, (80.0, 80.0))
    obs1 = make_unit(UnitID.OBSERVER, (50.0, 50.0))
    moved = {}
    for idx, obs in enumerate((obs0, obs1)):
        obs.has_buff = lambda b: False
        obs.shield_percentage = 1.0
        obs.move = lambda p, i=idx: moved.__setitem__(i, p)

    th = make_unit(UnitID.NEXUS, (20.0, 20.0))
    forces = FakeUnits([make_unit(UnitID.STALKER, (100.0, 100.0))])
    lurker = make_unit(UnitID.LURKERMPBURROWED, (108.0, 100.0), is_burrowed=True)
    bot = make_bot(time=750.0, townhalls=[th], structures=[th])
    bot._need_detection = True
    bot._commenced_attack = False

    # Observer 0 must stay with the army near (100,100), NOT fly back to Nexus (20,20)
    bot._step_single_observer(
        idx=0,
        obs=obs0,
        observers=FakeUnits([obs0, obs1]),
        forces=forces,
        army_center=Point2((100.0, 100.0)),
        enemy_nat=Point2((140.0, 140.0)),
        base_obs_dest={},
        home_assign={},
        army_hidden=FakeUnits([]),
        ready_ths_exposed=[th],
        aa_threats=FakeUnits([]),
        mobile_detectors=FakeUnits([]),
        aa_structures=FakeUnits([]),
        widow_mines=FakeUnits([]),
        air_grid=None,
    )
    assert moved[0].distance_to(Point2((100.0, 100.0))) < 5.0

    # Observer 1 guards the exposed home Nexus
    bot._step_single_observer(
        idx=1,
        obs=obs1,
        observers=FakeUnits([obs0, obs1]),
        forces=forces,
        army_center=Point2((100.0, 100.0)),
        enemy_nat=Point2((140.0, 140.0)),
        base_obs_dest={},
        home_assign={},
        army_hidden=FakeUnits([]),
        ready_ths_exposed=[th],
        aa_threats=FakeUnits([]),
        mobile_detectors=FakeUnits([]),
        aa_structures=FakeUnits([]),
        widow_mines=FakeUnits([]),
        air_grid=None,
    )
    assert moved[1].distance_to(Point2((20.0, 20.0))) < 1.0


def test_late_game_banshee_raiders_trigger_aa_comp():
    from bot.consts import CHARGELOT_AA_COMP

    bot = make_bot(
        time=840.0,
        upgrades={UpgradeId.CHARGE},
        units=[make_unit(UnitID.STALKER) for _ in range(4)],
        enemy_army_dict={
            UnitID.BANSHEE: [make_unit(UnitID.BANSHEE) for _ in range(3)],
            UnitID.MARINE: [make_unit(UnitID.MARINE) for _ in range(10)],
        },
    )
    bot._enemy_air_supply = lambda: 15.0
    bot._enemy_armored_light_supply = lambda: (18.0, 10.0)
    assert bot._choose_army_comp() is CHARGELOT_AA_COMP


# ---------------------------------------------------------------------------
# 10. Early Marauder Counter, Proactive Colossus & Anti-Lurker Air (Iter 40)
# ---------------------------------------------------------------------------
def test_early_marauder_triggers_zealot_immortal_and_immediate_robo():
    from bot.consts import ZEALOT_IMMORTAL_COMP

    core = make_unit(UnitID.CYBERNETICSCORE, is_ready=True)
    gw = make_unit(UnitID.GATEWAY, is_ready=True)
    bot = make_bot(
        time=150.0,
        vespene=110,
        structures=[core, gw],
        enemy_army_dict={UnitID.MARAUDER: [make_unit(UnitID.MARAUDER)]},
    )
    bot._emergency = True
    bot._defense_opening = True
    bot._enemy_air_supply = lambda: 0.0
    bot._enemy_armored_light_supply = lambda: (2.0, 0.0)
    assert bot._select_macro_comp(enemy_cannons_near_home=False) is ZEALOT_IMMORTAL_COMP
    assert bot._need_emergency_robo(gates_total=1, emerg_army_supply=2.0, enemy_cannons_near_home=False) is True


def test_proactive_colossus_activates_early_in_pvt_and_pvz():
    from bot.consts import MIXED_ROBO_COMP

    robo = make_unit(UnitID.ROBOTICSFACILITY, is_ready=True)
    ths2 = [make_unit(UnitID.NEXUS) for _ in range(2)]
    bot_t = make_bot(
        time=280.0,
        enemy_race=Race.Terran,
        townhalls=ths2,
        structures=[robo],
    )
    bot_t._enemy_air_supply = lambda: 0.0
    bot_t._enemy_armored_light_supply = lambda: (2.0, 5.0)
    assert bot_t._choose_army_comp() is MIXED_ROBO_COMP

    ths3 = [make_unit(UnitID.NEXUS) for _ in range(3)]
    bot_z = make_bot(
        time=320.0,
        enemy_race=Race.Zerg,
        townhalls=ths3,
        structures=[robo],
    )
    bot_z._enemy_air_supply = lambda: 0.0
    bot_z._enemy_armored_light_supply = lambda: (10.0, 4.0)
    assert bot_z._choose_army_comp() is MIXED_ROBO_COMP


def test_mass_lurkers_trigger_air_breaker_and_siege_classification():
    from bot.consts import CHARGELOT_CAPITAL_AIR_COMP, HEAVY_SIEGE_TYPES

    assert UnitID.LURKERMP in HEAVY_SIEGE_TYPES
    assert UnitID.LURKERMPBURROWED in HEAVY_SIEGE_TYPES

    ths3 = [make_unit(UnitID.NEXUS) for _ in range(3)]
    bot = make_bot(
        time=600.0,
        enemy_race=Race.Zerg,
        townhalls=ths3,
        upgrades={UpgradeId.CHARGE},
        enemy_army_dict={
            UnitID.LURKERMPBURROWED: [make_unit(UnitID.LURKERMPBURROWED) for _ in range(3)]
        },
    )
    bot._enemy_air_supply = lambda: 0.0
    bot._enemy_armored_light_supply = lambda: (12.0, 4.0)
    assert bot._choose_army_comp() is CHARGELOT_CAPITAL_AIR_COMP
    assert bot._seen_capital_air is True


def test_zealot_meatshield_warps_in_while_saving_gas_for_robo():
    from ares.behaviors.macro import SpawnController
    from bot.consts import CHARGELOT_MIXED_COMP

    ths4 = [make_unit(UnitID.NEXUS) for _ in range(4)]
    units = [make_unit(UnitID.COLOSSUS) for _ in range(3)] + [
        make_unit(UnitID.IMMORTAL) for _ in range(4)
    ]
    bot = make_bot(time=600.0, minerals=450, vespene=180, townhalls=ths4, units=units)
    plan = MacroPlan()
    # Reserving (300, 200) for Colossus leaves free_m=150, free_g=-20 -> must still warp Zealots!
    bot._plan_gateway_spawns_and_scaling(
        plan,
        CHARGELOT_MIXED_COMP,
        Point2((20.0, 20.0)),
        True,
        52.0,
        False,
        0,
        300,
        300,
        200,
        150,
        -20,
    )
    spawns = [b for b in plan.macros if isinstance(b, SpawnController)]
    assert len(spawns) == 1, "Expected 0-gas Zealot SpawnController when free_m=150 and free_g=-20"


def test_robo_keeps_training_immortals_below_four_and_colossus_in_air_comp():
    from bot.consts import CHARGELOT_CAPITAL_AIR_COMP, MIXED_ROBO_COMP

    robo = make_unit(UnitID.ROBOTICSFACILITY, is_ready=True, is_idle=True)
    bay = make_unit(UnitID.ROBOTICSBAY, is_ready=True)
    trained = []
    robo.train = lambda uid: trained.append(uid)

    # Case 1: 2 Immortals + 6 Stalkers (25% ratio) with no Bay yet -> must train 3rd Immortal!
    bot = make_bot(
        time=420.0,
        minerals=350,
        vespene=200,
        supply_cap=100,
        supply_used=90,
        structures=[robo],
        units=[make_unit(UnitID.IMMORTAL) for _ in range(2)]
        + [make_unit(UnitID.STALKER) for _ in range(6)],
    )
    bot._enemy_armored_light_supply = lambda: (8.0, 4.0)
    bot._enemy_air_supply = lambda: 0.0
    bot._train_robo_units(MIXED_ROBO_COMP)
    assert trained == [UnitID.IMMORTAL]

    # Case 2: CHARGELOT_CAPITAL_AIR_COMP with ready Bay vs 14 Hydralisk light ground -> train Colossus!
    trained.clear()
    bot2 = make_bot(
        time=840.0,
        minerals=400,
        vespene=250,
        supply_cap=100,
        supply_used=90,
        structures=[robo, bay],
        units=[make_unit(UnitID.STALKER) for _ in range(8)],
    )
    bot2._enemy_armored_light_supply = lambda: (10.0, 28.0)
    bot2._enemy_air_supply = lambda: 6.0
    bot2._train_robo_units(CHARGELOT_CAPITAL_AIR_COMP)
    assert trained == [UnitID.COLOSSUS]


# ---------------------------------------------------------------------------
# 11. Anti-SwarmHost Air Transition & Priority Anti-Harass Cannons (Iter 43)
# ---------------------------------------------------------------------------
def test_swarmhost_triggers_immediate_air_counter_and_siege_priority():
    from bot.consts import CAPITAL_AIR_COMP, SIEGE_PRIORITY_TYPES

    assert UnitID.SWARMHOSTMP in SIEGE_PRIORITY_TYPES
    assert UnitID.SWARMHOSTBURROWEDMP in SIEGE_PRIORITY_TYPES
    ths2 = [make_unit(UnitID.NEXUS) for _ in range(2)]
    bot = make_bot(
        time=310.0,
        enemy_race=Race.Zerg,
        townhalls=ths2,
        enemy_army_dict={UnitID.SWARMHOSTMP: [make_unit(UnitID.SWARMHOSTMP)]},
    )
    bot._enemy_air_supply = lambda: 0.0
    bot._enemy_armored_light_supply = lambda: (4.0, 0.0)
    assert bot._choose_army_comp() is CAPITAL_AIR_COMP
    assert bot._seen_capital_air is True


def test_anti_harass_cannon_reserves_150m_before_gateway_spawns():
    ths2 = [make_unit(UnitID.NEXUS, (20.0, 20.0)), make_unit(UnitID.NEXUS, (50.0, 20.0))]
    forge = make_unit(UnitID.FORGE, is_ready=True)
    bot = make_bot(
        time=330.0,
        minerals=200,
        townhalls=ths2,
        structures=[forge],
        enemy_army_dict={UnitID.BANSHEE: [make_unit(UnitID.BANSHEE)]},
    )
    plan = MacroPlan()
    res_m, free_m = bot._plan_anti_harass_cannons(plan, Point2((20.0, 20.0)), 16.0, 0, 200)
    assert res_m >= 150
    assert free_m == 50
    cannons = [
        b
        for b in plan.macros
        if isinstance(b, BuildStructure) and b.structure_id == UnitID.PHOTONCANNON
    ]
    assert len(cannons) == 1


def test_cannon_global_cap_and_tank_banshee_air_transition():
    from bot.consts import CHARGELOT_CAPITAL_AIR_COMP

    ths2 = [make_unit(UnitID.NEXUS, (20.0, 20.0)), make_unit(UnitID.NEXUS, (50.0, 20.0))]
    forge = make_unit(UnitID.FORGE, is_ready=True)
    # 2 existing Cannons on 2 bases -> global cap reached, must not queue a 3rd Cannon
    existing_cannons = [
        make_unit(UnitID.PHOTONCANNON, (33.0, 20.0)),
        make_unit(UnitID.PHOTONCANNON, (63.0, 20.0)),
    ]
    bot = make_bot(
        time=400.0,
        minerals=300,
        townhalls=ths2,
        structures=[forge] + existing_cannons,
        enemy_army_dict={UnitID.BANSHEE: [make_unit(UnitID.BANSHEE)]},
    )
    plan = MacroPlan()
    res_m, _ = bot._plan_anti_harass_cannons(plan, Point2((20.0, 20.0)), 20.0, 0, 300)
    assert res_m == 0 and not plan.macros

    # >=3 Banshees + >=3 Tanks must NOT lock into capital air (keep Colossi+Immortals!)
    ths3 = [make_unit(UnitID.NEXUS) for _ in range(3)]
    bot2 = make_bot(
        time=480.0,
        enemy_race=Race.Terran,
        townhalls=ths3,
        upgrades={UpgradeId.CHARGE},
        enemy_army_dict={
            UnitID.BANSHEE: [make_unit(UnitID.BANSHEE) for _ in range(3)],
            UnitID.SIEGETANKSIEGED: [make_unit(UnitID.SIEGETANKSIEGED) for _ in range(3)],
        },
    )
    bot2._enemy_air_supply = lambda: 9.0
    bot2._enemy_armored_light_supply = lambda: (9.0, 4.0)
    assert bot2._choose_army_comp() is not CHARGELOT_CAPITAL_AIR_COMP
    assert bot2._seen_capital_air is False


def test_stargate_reserves_tempest_while_pylon_warps():
    from bot.consts import CHARGELOT_CAPITAL_AIR_COMP

    sg = make_unit(UnitID.STARGATE, is_ready=True, is_idle=True)
    fb = make_unit(UnitID.FLEETBEACON, is_ready=True)
    bot = make_bot(
        time=660.0,
        minerals=200,
        vespene=140,
        supply_cap=140,
        supply_used=137,  # supply_left = 3 (< 5 for Tempest)
        structures=[sg, fb],
        units=[make_unit(UnitID.STALKER) for _ in range(6)],
    )
    bot.already_pending = lambda uid: 1 if uid == UnitID.PYLON else 0
    bot._seen_capital_air = True
    res_m, res_g = bot._train_stargate_units(CHARGELOT_CAPITAL_AIR_COMP)
    assert (res_m, res_g) == (250, 175)


# ---------------------------------------------------------------------------
# 12. Scaled Serious Home Threat & Harass Split (Iter 45)
# ---------------------------------------------------------------------------
def test_minor_banshee_or_muta_harass_does_not_freeze_macro_on_large_army():
    th = make_unit(UnitID.NEXUS, (20.0, 20.0))
    mutas = [make_unit(UnitID.MUTALISK, (25.0, 20.0), is_flying=True) for _ in range(5)]  # 10 sup
    stalkers = [make_unit(UnitID.STALKER) for _ in range(30)]  # 60 sup
    bot = make_bot(time=500.0, townhalls=[th], structures=[th], units=stalkers, enemy_units=mutas)
    bot._is_engageable_home_raider = lambda u: True
    bot._army_supply = lambda: 60.0
    # 10 supply of Mutas vs 60 supply army (16.7%) must NOT freeze Probes/Nexuses!
    assert bot._serious_home_threat() is False

    # Same 10 supply early when we only have 10 supply (100% of army) IS a serious threat
    bot_early = make_bot(
        time=240.0,
        townhalls=[th],
        structures=[th],
        units=[make_unit(UnitID.STALKER) for _ in range(5)],
        enemy_units=mutas,
    )
    bot_early._is_engageable_home_raider = lambda u: True
    bot_early._army_supply = lambda: 10.0
    assert bot_early._serious_home_threat() is True


# ---------------------------------------------------------------------------
# 13. Balanced Air/Robo Priority & Proactive Colossus Cap (Iter 46)
# ---------------------------------------------------------------------------
def test_balanced_air_robo_priority_and_proactive_colossus_cap():
    from bot.consts import CHARGELOT_CAPITAL_AIR_COMP, CHARGELOT_IMMORTAL_COMP

    th = make_unit(UnitID.NEXUS, (20.0, 20.0))
    robo = make_unit(UnitID.ROBOTICSFACILITY, is_ready=True, is_idle=True)
    bay = make_unit(UnitID.ROBOTICSBAY, is_ready=True)
    sg = make_unit(UnitID.STARGATE, is_ready=True, is_idle=True)
    fb = make_unit(UnitID.FLEETBEACON, is_ready=True)
    stalkers = [make_unit(UnitID.STALKER) for _ in range(8)]
    tempests4 = [make_unit(UnitID.TEMPEST, is_flying=True) for _ in range(4)]

    # With 4 Tempests + heavy Bio-Tank ground, Robo reserves (300, 200) for Colossus before Stargate
    bot = make_bot(
        time=650.0,
        minerals=200,
        vespene=140,
        supply_cap=120,
        supply_used=112,
        townhalls=[th, th, th],
        structures=[th, robo, bay, sg, fb],
        units=stalkers + tempests4,
    )
    bot._seen_capital_air = True
    bot._non_det_observers_made = 2
    bot._enemy_armored_light_supply = lambda: (16.0, 14.0)
    bot._enemy_air_supply = lambda: 6.0
    _, _, robo_m, robo_g, sg_m, sg_g = bot._train_priority_units(
        CHARGELOT_CAPITAL_AIR_COMP
    )
    assert (robo_m, robo_g) == (300, 200)
    assert (sg_m, sg_g) == (0, 0)

    # With only 2 Tempests, Stargate STILL has #1 priority (250, 175)
    bot2 = make_bot(
        time=650.0,
        minerals=200,
        vespene=140,
        supply_cap=120,
        supply_used=112,
        townhalls=[th, th, th],
        structures=[th, robo, bay, sg, fb],
        units=stalkers + tempests4[:2],
    )
    bot2._seen_capital_air = True
    bot2._non_det_observers_made = 2
    bot2._enemy_armored_light_supply = lambda: (16.0, 14.0)
    bot2._enemy_air_supply = lambda: 6.0
    _, _, robo_m2, _, sg_m2, sg_g2 = bot2._train_priority_units(
        CHARGELOT_CAPITAL_AIR_COMP
    )
    assert (sg_m2, sg_g2) == (250, 175)
    assert robo_m2 == 0

    # With 2 Colossi already out vs pure armored Marauder+Tank+Thor (light < 10), switch to Immortal comp
    bot3 = make_bot(
        time=600.0,
        enemy_race=Race.Terran,
        townhalls=[th, th, th],
        structures=[th, robo, bay],
        units=stalkers + [make_unit(UnitID.COLOSSUS) for _ in range(2)],
        upgrades={UpgradeId.CHARGE},
    )
    bot3._enemy_armored_light_supply = lambda: (28.0, 4.0)
    bot3._enemy_air_supply = lambda: 6.0
    assert bot3._proactive_colossus_timing(28.0, 4.0) is False
    assert bot3._choose_army_comp() is CHARGELOT_IMMORTAL_COMP


def test_ground_units_push_forward_under_siege_tank_fire():
    from ares.behaviors.combat.individual import StutterUnitBack, StutterUnitForward

    class _Rec:
        def __init__(self):
            self.items = []

        def add(self, b):
            self.items.append(b)

    immortal = make_unit(UnitID.IMMORTAL, (20.0, 20.0))
    immortal.ground_range = 6.0
    immortal.air_range = 0.0
    marine = make_unit(UnitID.MARINE, (24.0, 20.0))
    marine.ground_range = 5.0
    marine.air_range = 5.0
    bot = make_bot(time=540.0)

    # Normal fight (no Sieged Tank nearby) -> Immortal stutters back vs Marine
    m_normal = _Rec()
    bot._maneuver_ranged_combat(
        immortal, marine, True, Point2((30.0, 20.0)), None, None, None, m_normal,
        under_siege_tank=False,
    )
    assert any(isinstance(b, StutterUnitBack) for b in m_normal.items)

    # Inside Sieged Tank fire zone -> Immortal pushes forward to break the tank line
    m_tank = _Rec()
    bot._maneuver_ranged_combat(
        immortal, marine, True, Point2((30.0, 20.0)), None, None, None, m_tank,
        under_siege_tank=True,
    )
    assert any(isinstance(b, StutterUnitForward) for b in m_tank.items)
    assert not any(isinstance(b, StutterUnitBack) for b in m_tank.items)


# ---------------------------------------------------------------------------
# 14. Large-Army Harass Split & Anti-Mutalisk/Ultralisk Response (Iter 47)
# ---------------------------------------------------------------------------
def test_large_army_splits_minor_harass_even_before_attack_commenced():
    th = make_unit(UnitID.NEXUS, (20.0, 20.0))
    ravens = [
        make_unit(UnitID.RAVEN, (30.0, 20.0), is_flying=True) for _ in range(2)
    ]
    stalkers = [make_unit(UnitID.STALKER, (40.0, 20.0)) for _ in range(30)]
    bot = make_bot(
        time=1200.0,
        supply_used=180,
        supply_cap=200,
        townhalls=[th],
        structures=[th],
        units=stalkers,
        enemy_units=ravens,
    )
    bot._commenced_attack = False
    bot._micro = lambda *a, **kw: None
    bot._ground_engage_pos = lambda p, *a, **kw: p
    res = bot._try_split_minor_harass(
        ravens[0], bot.enemy_units, 4.0, bot.units, 60.0
    )
    assert res is not None
    attackers, atk_sup = res
    assert len(attackers) >= 20 and atk_sup >= 40.0


def test_mutalisk_and_ultralisk_unlock_archons_and_immortals():
    from bot.consts import CHARGELOT_IMMORTAL_COMP

    th1 = make_unit(UnitID.NEXUS, (20.0, 20.0))
    th2 = make_unit(UnitID.NEXUS, (50.0, 20.0))
    tc = make_unit(UnitID.TWILIGHTCOUNCIL, is_ready=True)
    robo = make_unit(UnitID.ROBOTICSFACILITY, is_ready=True)
    enemy_dict = {
        UnitID.MUTALISK: [
            make_unit(UnitID.MUTALISK, is_flying=True) for _ in range(10)
        ],
        UnitID.ULTRALISK: [make_unit(UnitID.ULTRALISK) for _ in range(2)],
    }
    bot = make_bot(
        time=420.0,
        minerals=400,
        vespene=200,
        townhalls=[th1, th2],
        structures=[th1, th2, tc, robo],
        units=[make_unit(UnitID.STALKER) for _ in range(12)],
        enemy_army_dict=enemy_dict,
        upgrades={UpgradeId.CHARGE},
    )
    bot._enemy_armored_light_supply = lambda: (12.0, 0.0)
    bot._enemy_air_supply = lambda: 20.0
    # Mutalisks + Ultralisks must keep Immortals active (CHARGELOT_IMMORTAL_COMP)
    assert bot._choose_army_comp() is CHARGELOT_IMMORTAL_COMP

    # >=5 Mutalisks on 2 bases with ready TwilightCouncil must queue TemplarArchive immediately
    plan = MacroPlan()
    bot._plan_scaling_and_late_tech(
        plan, CHARGELOT_IMMORTAL_COMP, Point2((20.0, 20.0)), True, False, True, 24.0, 0, 0
    )
    queued = [
        m.structure_id
        for m in plan.macros
        if isinstance(m, BuildStructure)
    ]
    assert UnitID.TEMPLARARCHIVE in queued


# ---------------------------------------------------------------------------
# 15. Cyclone Focus Priority & Non-Blink Lock-On Fight-Back (Iter 48)
# ---------------------------------------------------------------------------
def test_cyclone_focus_priority_and_close_lockon_fights_back():
    from ares.behaviors.combat.individual import PathUnitToTarget, StutterUnitBack
    from bot.consts import SIEGE_PRIORITY_TYPES
    from sc2.ids.buff_id import BuffId

    assert UnitID.CYCLONE in SIEGE_PRIORITY_TYPES

    class _Rec:
        def __init__(self):
            self.items = []

        def add(self, b):
            self.items.append(b)

    stalker = make_unit(UnitID.STALKER, (20.0, 20.0))
    stalker.ground_range = 6.0
    stalker.air_range = 6.0
    stalker.shield_percentage = 0.8
    stalker.health_percentage = 1.0
    stalker.has_buff = lambda b: b == BuffId.LOCKON
    allies = FakeUnits([stalker] + [make_unit(UnitID.STALKER, (21.0, 20.0)) for _ in range(4)])

    # Close Cyclone (6 tiles away, <10.5) with 5 allies and no Blink -> fight back, do NOT flee!
    cyc_close = make_unit(UnitID.CYCLONE, (26.0, 20.0))
    cyc_close.ground_range = 7.0
    cyc_close.air_range = 7.0
    bot = make_bot(time=330.0)
    bot._can_blink = lambda u: False
    bot.in_pathing_grid = lambda p: True
    rec_close = _Rec()
    bot._maneuver_engaged_unit(
        stalker, cyc_close, True, FakeUnits([cyc_close]), FakeUnits([]),
        FakeUnits([]), allies, Point2((30.0, 20.0)), None, None, None, None, rec_close,
    )
    assert not any(isinstance(b, PathUnitToTarget) for b in rec_close.items)

    # Far Cyclone (12 tiles away, >=10.5) -> pull back to break Lock-On
    cyc_far = make_unit(UnitID.CYCLONE, (32.0, 20.0))
    rec_far = _Rec()
    bot._maneuver_engaged_unit(
        stalker, cyc_far, False, FakeUnits([cyc_far]), FakeUnits([]),
        FakeUnits([]), allies, Point2((30.0, 20.0)), None, None, None, None, rec_far,
    )
    assert any(isinstance(b, PathUnitToTarget) for b in rec_far.items)


# ---------------------------------------------------------------------------
# 16. Expansion Priority Over Robo Drain & Mass Banshee Cannons (Iter 49)
# ---------------------------------------------------------------------------
def test_saving_for_expand_pauses_robo_drain_and_3_banshees_unlock_2_cannons():
    th1 = make_unit(UnitID.NEXUS, (20.0, 20.0))
    th2 = make_unit(UnitID.NEXUS, (50.0, 20.0))
    robo = make_unit(UnitID.ROBOTICSFACILITY, is_ready=True, is_idle=True)
    bot = make_bot(
        time=420.0,
        minerals=320,
        vespene=200,
        supply_cap=100,
        supply_used=80,
        townhalls=[th1, th2],
        structures=[th1, th2, robo],
        units=[make_unit(UnitID.STALKER) for _ in range(10)],
    )
    bot._non_det_observers_made = 2
    # When saving_for_expand=True, Robo must NOT spend 275m on an Immortal!
    obs_m, obs_g, robo_m, robo_g, sg_m, sg_g = bot._train_priority_units(
        MIXED_ROBO_COMP, saving_for_expand=True
    )
    assert (robo_m, robo_g, sg_m, sg_g) == (0, 0, 0, 0)
    assert not robo.train.called

    # 3+ Banshees after 07:00 on 2 bases with 1 Cannon each -> queues a 2nd Cannon!
    forge = make_unit(UnitID.FORGE, is_ready=True)
    c1 = make_unit(UnitID.PHOTONCANNON, (25.0, 20.0))
    c2 = make_unit(UnitID.PHOTONCANNON, (55.0, 20.0))
    bot2 = make_bot(
        time=450.0,
        minerals=250,
        townhalls=[th1, th2],
        structures=[th1, th2, forge, c1, c2],
        enemy_army_dict={
            UnitID.BANSHEE: [make_unit(UnitID.BANSHEE) for _ in range(3)]
        },
    )
    plan = MacroPlan()
    res_m, _ = bot2._plan_anti_harass_cannons(plan, Point2((20.0, 20.0)), 20.0, 0, 250)
    assert res_m == 150
    assert any(
        isinstance(m, BuildStructure) and m.structure_id == UnitID.PHOTONCANNON
        for m in plan.macros
    )


# ---------------------------------------------------------------------------
# 17. Fast Tempest Ramp (No VoidRay FleetBeacon Starvation + Parallel SGs)
# ---------------------------------------------------------------------------
def test_fast_tempest_ramp_pauses_voidray_for_fleetbeacon_and_parallel_stargates():
    from bot.consts import CHARGELOT_CAPITAL_AIR_COMP

    ths = [make_unit(UnitID.NEXUS, (20.0 * i, 20.0)) for i in range(1, 5)]
    sg1 = make_unit(UnitID.STARGATE, is_ready=True, is_idle=True)
    # 1. With _seen_capital_air=True on 4 bases and no FleetBeacon yet, do NOT spend 250/150 on a VoidRay!
    bot = make_bot(
        time=680.0,
        minerals=320,
        vespene=220,
        supply_cap=160,
        supply_used=130,
        townhalls=ths,
        structures=ths + [sg1],
        units=[make_unit(UnitID.STALKER) for _ in range(10)],
    )
    bot._seen_capital_air = True
    res = bot._train_stargate_units(CHARGELOT_CAPITAL_AIR_COMP)
    assert res == (0, 0)
    assert not sg1.train.called

    # 2. With 1 Stargate building (pend_sgs=1) and 350m/300g, queue 2nd Stargate in parallel!
    bot2 = make_bot(
        time=680.0,
        minerals=350,
        vespene=300,
        townhalls=ths,
        structures=ths + [make_unit(UnitID.ROBOTICSFACILITY, is_ready=True)],
    )
    bot2._seen_capital_air = True
    bot2.already_pending = lambda uid: 1 if uid == UnitID.STARGATE else 0
    plan = MacroPlan()
    bot2._plan_primary_tech_branch(
        plan, CHARGELOT_CAPITAL_AIR_COMP, Point2((20.0, 20.0)), True, False, True, 0, 0
    )
    assert any(
        isinstance(m, BuildStructure) and m.structure_id == UnitID.STARGATE
        for m in plan.macros
    )


# ---------------------------------------------------------------------------
# 18. Immortal-First vs Armored Rush & RoboticsBay vs Bio+BC (Iter 51)
# ---------------------------------------------------------------------------
def test_immortal_first_vs_armored_rush_and_robotics_bay_vs_bio_bc():
    from bot.consts import CHARGELOT_CAPITAL_AIR_COMP

    th1 = make_unit(UnitID.NEXUS, (20.0, 20.0))
    robo = make_unit(UnitID.ROBOTICSFACILITY, is_ready=True, is_idle=True)
    # 1. Early Marauder emergency (armored >= 4, 0 Immortals, no cloak): do NOT train Observer #1 first!
    bot = make_bot(
        time=240.0,
        minerals=300,
        vespene=150,
        supply_cap=60,
        supply_used=45,
        townhalls=[th1],
        structures=[th1, robo],
        units=[make_unit(UnitID.STALKER) for _ in range(4)],
    )
    bot._emergency = True
    bot._need_detection = False
    bot._non_det_observers_made = 0
    bot._enemy_armored_light_supply = lambda: (8.0, 2.0)
    assert bot._train_observers(urgent_only=True) == (0, 0)
    assert not robo.train.called

    # 2. In CHARGELOT_CAPITAL_AIR_COMP on 3+ bases with Stargate & >=10 light ground, still queue RoboticsBay!
    ths = [make_unit(UnitID.NEXUS, (20.0 * i, 20.0)) for i in range(1, 4)]
    sg1 = make_unit(UnitID.STARGATE, is_ready=True)
    sg2 = make_unit(UnitID.STARGATE, is_ready=True)
    fb = make_unit(UnitID.FLEETBEACON, is_ready=True)
    bot2 = make_bot(
        time=640.0,
        minerals=400,
        vespene=250,
        townhalls=ths,
        structures=ths + [robo, sg1, sg2, fb],
    )
    bot2._seen_capital_air = True
    bot2._enemy_armored_light_supply = lambda: (12.0, 16.0)
    plan = MacroPlan()
    bot2._plan_primary_tech_branch(
        plan, CHARGELOT_CAPITAL_AIR_COMP, Point2((20.0, 20.0)), True, False, True, 0, 0
    )
    assert any(
        isinstance(m, BuildStructure) and m.structure_id == UnitID.ROBOTICSBAY
        for m in plan.macros
    )


# ---------------------------------------------------------------------------
# 19. No Attack Oscillation at Max/Valve & No VoidRays vs Terran Bio (Iter 52)
# ---------------------------------------------------------------------------
def test_no_pressure_valve_attack_oscillation_and_no_voidray_vs_terran_bio():
    from ares.consts import EngagementResult
    from bot.consts import CHARGELOT_CAPITAL_AIR_COMP

    th = make_unit(UnitID.NEXUS, (20.0, 20.0))
    stalkers = [make_unit(UnitID.STALKER, (30.0, 20.0)) for _ in range(40)]
    enemies = [make_unit(UnitID.MARINE, (80.0, 80.0)) for _ in range(15)]
    bot = make_bot(
        time=720.0,
        supply_used=185,
        supply_cap=200,
        townhalls=[th, th, th],
        structures=[th, th, th],
        units=stalkers,
        enemy_units=enemies,
    )
    bot._attack_at_supply = 26.0
    bot._regroup_below_supply = 12.0
    bot._pressure_valve_supply = 72.0
    bot.mediator.get_all_enemy = FakeUnits(enemies)
    bot.mediator.can_win_fight = lambda **kw: EngagementResult.LOSS_CLOSE
    bot._commenced_attack = False

    # Step 1: starts attack at 80 army supply / 185 total supply
    bot._update_attack_decision(bot.units, 80.0, bot.enemy_units, Point2((80.0, 80.0)))
    assert bot._commenced_attack is True
    # Step 2: MUST stay True on next frame (no 1-frame oscillation deadlock!)
    bot._update_attack_decision(bot.units, 80.0, bot.enemy_units, Point2((80.0, 80.0)))
    assert bot._commenced_attack is True

    # 2. Against Terran Marines while FleetBeacon is still building, do NOT train VoidRays!
    sg = make_unit(UnitID.STARGATE, is_ready=True, is_idle=True)
    fb_pending = make_unit(UnitID.FLEETBEACON, is_ready=False)
    bot2 = make_bot(
        time=680.0,
        enemy_race=Race.Terran,
        minerals=400,
        vespene=300,
        supply_cap=160,
        supply_used=120,
        townhalls=[th, th, th],
        structures=[th, sg, fb_pending],
        units=stalkers[:10],
    )
    bot2._seen_capital_air = True
    bot2._enemy_armored_light_supply = lambda: (12.0, 14.0)
    assert bot2._train_stargate_units(CHARGELOT_CAPITAL_AIR_COMP) == (0, 0)
    assert not sg.train.called


# ---------------------------------------------------------------------------
# 20. Tech Building Production-Slot Placement Fallback (Iter 53)
# ---------------------------------------------------------------------------
def test_tech_building_falls_back_to_production_slot():
    from ares.behaviors.macro import BuildStructure, MacroPlan
    from bot.consts import CHARGELOT_CAPITAL_AIR_COMP

    ths = [make_unit(UnitID.NEXUS, (20.0, 20.0)) for _ in range(3)]
    robo = make_unit(UnitID.ROBOTICSFACILITY, is_ready=True)
    sg = make_unit(UnitID.STARGATE, is_ready=True)
    bot = make_bot(
        time=540.0,
        minerals=400,
        vespene=300,
        townhalls=ths,
        structures=ths + [robo, sg],
    )
    bot._seen_capital_air = True
    # Non-production 3x3 slots are full, production 3x3 slot is open
    bot._has_psionic_3x3_slot = lambda base, production=True: bool(production)
    assert bot._tech_slot_is_prod(Point2((20.0, 20.0)), True) is True

    plan = MacroPlan()
    bot._plan_primary_tech_branch(
        plan, CHARGELOT_CAPITAL_AIR_COMP, Point2((20.0, 20.0)), True, False, True, 0, 0
    )
    fb_builds = [
        m
        for m in plan.macros
        if isinstance(m, BuildStructure) and m.structure_id == UnitID.FLEETBEACON
    ]
    assert len(fb_builds) == 1 and fb_builds[0].production is True

    # When non-production 3x3 slot IS open, keep production=False
    bot._has_psionic_3x3_slot = lambda base, production=True: True
    assert bot._tech_slot_is_prod(Point2((20.0, 20.0)), True) is False


def test_swarmhost_colossus_and_fleetbeacon_reserve():
    from ares.behaviors.macro import MacroPlan
    from bot.consts import CHARGELOT_CAPITAL_AIR_COMP

    ths = [make_unit(UnitID.NEXUS, (20.0, 20.0)) for _ in range(3)]
    robo = make_unit(UnitID.ROBOTICSFACILITY, is_ready=True, is_idle=True)
    bay = make_unit(UnitID.ROBOTICSBAY, is_ready=True)
    sg = make_unit(UnitID.STARGATE, is_ready=True, is_idle=True)
    fb_pend = make_unit(UnitID.FLEETBEACON, is_ready=False)

    # 1. FleetBeacon reserves at 90 gas so Stalker warpins cannot starve it
    bot = make_bot(
        time=520.0,
        minerals=250,
        vespene=90,
        townhalls=ths,
        structures=ths + [robo, sg],
    )
    bot._seen_capital_air = True
    rm, rg = bot._plan_primary_tech_branch(
        MacroPlan(), CHARGELOT_CAPITAL_AIR_COMP, Point2((20.0, 20.0)), True, True, True, 0, 0
    )
    assert (rm, rg) == (300, 200)

    # 2. Ready RoboticsBay trains Colossus vs light/Locusts even with 1 Immortal in air comp
    imm = make_unit(UnitID.IMMORTAL)
    bot2 = make_bot(
        time=560.0,
        enemy_race=Race.Zerg,
        minerals=350,
        vespene=250,
        supply_used=110,
        supply_cap=140,
        townhalls=ths,
        structures=ths + [robo, bay, sg, fb_pend],
        units=[imm],
        enemy_army_dict={UnitID.SWARMHOSTMP: [make_unit(UnitID.SWARMHOSTMP)]},
    )
    bot2._seen_capital_air = True
    bot2._enemy_armored_light_supply = lambda: (6.0, 14.0)
    bot2._train_robo_units(CHARGELOT_CAPITAL_AIR_COMP)
    robo.train.assert_called_with(UnitID.COLOSSUS)

    # 3. Stargate skips VoidRays vs Zerg SwarmHost while FleetBeacon is pending
    assert bot2._train_stargate_units(CHARGELOT_CAPITAL_AIR_COMP) == (0, 0)
    assert not sg.train.called


def test_two_gate_zealot_and_worker_rush_defense():
    # 1. 2 Gateways with 0 gas before 02:30 triggers committed one-base defense switch
    e_gates = [make_unit(UnitID.GATEWAY, (110.0, 20.0)) for _ in range(2)]
    bot = make_bot(
        time=85.0,
        enemy_race=Race.Protoss,
        enemy_structures=e_gates,
    )
    assert bot._enemy_committed_one_base() is True

    # 2. Early Probe + Zealot rush inside main pulls healthy Probes to attack
    th = make_unit(UnitID.NEXUS, (20.0, 20.0))
    probes = [make_unit(UnitID.PROBE, (22.0, 20.0)) for _ in range(18)]
    for p in probes:
        p.shield_percentage = 1.0
        p.health_percentage = 1.0
    invaders = [make_unit(UnitID.PROBE, (24.0, 21.0)) for _ in range(5)] + [
        make_unit(UnitID.ZEALOT, (25.0, 21.0)) for _ in range(2)
    ]
    bot2 = make_bot(
        time=200.0,
        enemy_race=Race.Protoss,
        townhalls=[th],
        units=probes,
        enemy_units=invaders,
    )
    bot2.workers = FakeUnits(probes)
    bot2.worker_type = UnitID.PROBE
    assigned: list = []
    bot2.mediator.get_units_from_role = lambda **kw: FakeUnits([])
    bot2.mediator.assign_role = lambda tag, role: assigned.append((tag, role))
    assert bot2._defend_early_worker_rush() is True
    assert sum(1 for p in probes if p.attack.called) >= 10
    assert len(assigned) >= 10

    # 3. _enemy_all_in must expire by 07:30 (450s) so tech/expansions are never frozen until 11:00
    bot3 = make_bot(time=460.0, enemy_race=Race.Terran, townhalls=[th], supply_workers=22)
    bot3._enemy_has_expanded = False
    assert bot3._enemy_all_in is False

    # 4. Never expand into an active early emergency / proxy Bunker
    from ares.behaviors.macro import ExpansionController, MacroPlan

    bot4 = make_bot(time=165.0, enemy_race=Race.Terran, townhalls=[th], supply_workers=20, minerals=450)
    bot4._emergency = True
    plan = MacroPlan()
    _, need_exp = bot4._plan_workers_and_expansions(plan, 4.0, False)
    assert need_exp is False
    assert not any(isinstance(m, ExpansionController) for m in plan.macros)


def test_tempest_holds_range_against_ground_only_targets():
    from ares.behaviors.combat.individual import StutterUnitBack, StutterUnitForward

    bot = make_bot(time=900.0, enemy_race=Race.Zerg)
    tempest = make_unit(UnitID.TEMPEST, (50.0, 50.0), is_flying=True)
    tempest.ground_range = 10.0
    tempest.air_range = 14.0
    locust = make_unit(UnitID.LOCUSTMP, (56.0, 50.0), is_flying=False)
    locust.air_range = 0.0
    locust.ground_range = 3.0

    added = []
    maneuver = SimpleNamespace(add=added.append)
    bot._maneuver_ranged_combat(
        unit=tempest,
        enemy_target=locust,
        in_range_unit=True,
        target=Point2((100.0, 100.0)),
        grid=None,
        clean_grid=None,
        air_grid=None,
        maneuver=maneuver,
    )
    assert not any(isinstance(b, StutterUnitBack) for b in added)
    assert not any(isinstance(b, StutterUnitForward) for b in added)


def test_tempest_vs_zerg_swarmhost_and_push_gate():
    from bot.consts import CHARGELOT_CAPITAL_AIR_COMP

    ths = [make_unit(UnitID.NEXUS, (20.0, 20.0)) for _ in range(3)]
    sg = make_unit(UnitID.STARGATE, is_ready=True, is_idle=True)
    fb = make_unit(UnitID.FLEETBEACON, is_ready=True)
    bot = make_bot(
        time=650.0,
        enemy_race=Race.Zerg,
        minerals=400,
        vespene=300,
        supply_used=120,
        supply_cap=160,
        townhalls=ths,
        structures=ths + [sg, fb],
        enemy_army_dict={UnitID.SWARMHOSTMP: [make_unit(UnitID.SWARMHOSTMP)]},
    )
    bot._seen_capital_air = True
    bot._train_stargate_units(CHARGELOT_CAPITAL_AIR_COMP)
    sg.train.assert_called_with(UnitID.TEMPEST)

    # Against 2+ SwarmHosts, hold ground push until >= 2 Tempests/Carriers are out
    bot._pressure_valve_supply = 72.0
    bot.mediator.get_enemy_army_dict[UnitID.SWARMHOSTMP] = [
        make_unit(UnitID.SWARMHOSTMP),
        make_unit(UnitID.SWARMHOSTMP),
    ]
    stalkers = FakeUnits([make_unit(UnitID.STALKER) for _ in range(20)])
    _, _, siege_hold, _, _ = bot._evaluate_push_hazards(
        stalkers, 40.0, FakeUnits([]), FakeUnits([]), Point2((100.0, 100.0))
    )
    assert siege_hold is True
    with_tempests = FakeUnits(
        list(stalkers) + [make_unit(UnitID.TEMPEST), make_unit(UnitID.TEMPEST)]
    )
    _, _, siege_hold2, _, _ = bot._evaluate_push_hazards(
        with_tempests, 50.0, FakeUnits([]), FakeUnits([]), Point2((100.0, 100.0))
    )
    assert siege_hold2 is False


def test_iter54_pvt_macro_and_zealot_colossus_sync():
    from ares.behaviors.combat.individual import AMove, PathUnitToTarget
    from bot.consts import CHARGELOT_AA_COMP

    # 1. In-base Terran Barracks do NOT trap us in OneBaseDefense (only forward proxies do)
    rax2 = [make_unit(UnitID.BARRACKS, (110.0, 20.0)) for _ in range(2)]
    bot = make_bot(time=95.0, enemy_race=Race.Terran, enemy_structures=rax2)
    assert bot._enemy_committed_one_base() is False
    bot2 = make_bot(
        time=95.0,
        enemy_race=Race.Terran,
        enemy_structures=rax2 + [make_unit(UnitID.BARRACKS, (112.0, 20.0))],
    )
    assert bot2._enemy_committed_one_base() is False
    bot2._t_time = 280.0
    bot2._t_units = FakeUnits([make_unit(UnitID.STALKER) for _ in range(8)])
    bot2._home_threat = lambda: False
    bot2._fortified_static_supply = lambda *a: 0.0
    assert bot2._enemy_all_in is False

    # 2. 2 harassing Banshees do NOT trigger _serious_home_threat when army >= 24
    th = make_unit(UnitID.NEXUS, (20.0, 20.0))
    stalkers = [make_unit(UnitID.STALKER, (30.0, 20.0)) for _ in range(14)]
    banshees = [
        make_unit(UnitID.BANSHEE, (22.0, 20.0), is_flying=True) for _ in range(2)
    ]
    bot3 = make_bot(
        time=420.0,
        enemy_race=Race.Terran,
        townhalls=[th, th],
        units=stalkers,
        enemy_units=banshees,
    )
    bot3._home_threat_units = lambda include_workers=False: banshees
    assert bot3._serious_home_threat() is False

    # 3. Ready RoboticsBay trains Colossus vs Marines even with 6 Banshees (18 air supply)
    robo = make_unit(UnitID.ROBOTICSFACILITY, is_ready=True, is_idle=True)
    bay = make_unit(UnitID.ROBOTICSBAY, is_ready=True)
    bot4 = make_bot(
        time=540.0,
        enemy_race=Race.Terran,
        minerals=350,
        vespene=250,
        supply_used=110,
        supply_cap=140,
        townhalls=[th, th, th],
        structures=[th, robo, bay],
        units=stalkers,
    )
    bot4._enemy_air_supply = lambda: 18.0
    bot4._enemy_armored_light_supply = lambda: (12.0, 14.0)
    bot4._train_robo_units(CHARGELOT_AA_COMP)
    robo.train.assert_called_with(UnitID.COLOSSUS)

    # 4. Zealot waits for trailing Colossus instead of trickling into 2+ Sieged Tanks
    zealot = make_unit(UnitID.ZEALOT, (82.0, 60.0))
    colossus = make_unit(UnitID.COLOSSUS, (100.0, 60.0))
    tanks = FakeUnits(
        [
            make_unit(UnitID.SIEGETANKSIEGED, (70.0, 60.0)),
            make_unit(UnitID.SIEGETANKSIEGED, (68.0, 62.0)),
        ]
    )
    added = []
    bot4._maneuver_engaged_unit(
        unit=zealot,
        enemy_target=tanks[0],
        in_range_unit=False,
        only_enemy_units=tanks,
        unrevealed_threats=FakeUnits([]),
        observers=FakeUnits([]),
        forces=FakeUnits([zealot, colossus]),
        target=Point2((70.0, 60.0)),
        hold_pos=None,
        grid=None,
        clean_grid=None,
        air_grid=None,
        maneuver=SimpleNamespace(add=added.append),
    )
    assert any(isinstance(b, PathUnitToTarget) for b in added)
    assert not any(isinstance(b, AMove) for b in added)


def test_iter55_macro_acceleration_and_fog_colossus():
    th = make_unit(UnitID.NEXUS, (20.0, 20.0))
    robo = make_unit(UnitID.ROBOTICSFACILITY, is_ready=True)
    # 1. Proactive Colossus unlocks at 05:45 vs Terran even with 0 scouted units
    bot = make_bot(time=350.0, enemy_race=Race.Terran, townhalls=[th, th], structures=[th, th, robo])
    assert bot._proactive_colossus_timing(0.0, 0.0) is True
    # 2. Proactive Colossus unlocks at 05:30 on 3 bases vs Random/Zerg turtle
    bot2 = make_bot(time=340.0, enemy_race=Race.Random, townhalls=[th, th, th], structures=[th, th, th, robo])
    assert bot2._proactive_colossus_timing(0.0, 0.0) is True
    # 3. 3rd Nexus unlocks at 04:30 with 32 workers and 12 army supply once enemy expanded
    bot3 = make_bot(
        time=275.0,
        enemy_race=Race.Terran,
        supply_workers=32,
        townhalls=[th, th],
        structures=[th, th] + [make_unit(UnitID.GATEWAY) for _ in range(3)],
    )
    bot3._enemy_has_expanded = True
    assert bot3._desired_bases(12.0) == 3

    # 4. 3+ Banshees on 3 bases queues 1 Stargate and trains anti-Banshee Phoenixes without leaving ground comp
    from ares.behaviors.macro import BuildStructure, MacroPlan
    from bot.consts import CHARGELOT_MIXED_COMP

    banshees = [make_unit(UnitID.BANSHEE, is_flying=True) for _ in range(4)]
    bot4 = make_bot(
        time=600.0,
        enemy_race=Race.Terran,
        minerals=300,
        vespene=200,
        townhalls=[th, th, th],
        structures=[th, th, th, robo],
        enemy_army_dict={UnitID.BANSHEE: banshees},
    )
    plan = MacroPlan()
    bot4._plan_primary_tech_branch(
        plan, CHARGELOT_MIXED_COMP, Point2((20.0, 20.0)), True, True, True, 0, 0
    )
    assert any(
        isinstance(m, BuildStructure) and m.structure_id == UnitID.STARGATE
        for m in plan.macros
    )
    sg = make_unit(UnitID.STARGATE, is_ready=True, is_idle=True)
    bot5 = make_bot(
        time=600.0,
        enemy_race=Race.Terran,
        minerals=300,
        vespene=200,
        townhalls=[th, th, th],
        structures=[th, th, th, robo, sg],
        enemy_army_dict={UnitID.BANSHEE: banshees},
    )
    bot5._train_stargate_units(CHARGELOT_MIXED_COMP)
    sg.train.assert_called_with(UnitID.PHOENIX)


def test_iter56_phoenix_dispatch_robo_fallback_and_third_nexus() -> None:
    """Iter 56: Phoenix trains via _train_priority_units (not dead code), Robo trains
    fallback Immortals under 2-3 Banshees, and 3rd Nexus triggers at 285s even if
    Terran built their natural CC in-base."""
    from bot.consts import ARMY_COMP, CHARGELOT_MIXED_COMP

    th = make_unit(UnitID.NEXUS, is_ready=True)
    robo = make_unit(UnitID.ROBOTICSFACILITY, is_ready=True, is_idle=True)
    sg = make_unit(UnitID.STARGATE, is_ready=True, is_idle=True)
    banshees = [make_unit(UnitID.BANSHEE, is_flying=True) for _ in range(4)]

    # 1. _train_priority_units must actually dispatch Phoenixes even when VOIDRAY not in comp
    bot1 = make_bot(
        time=320.0,
        enemy_race=Race.Terran,
        minerals=250,
        vespene=150,
        townhalls=[th, th],
        structures=[th, th, robo, sg],
        enemy_army_dict={UnitID.BANSHEE: banshees},
    )
    bot1._train_observers = lambda urgent_only=True: (0, 0)
    bot1._train_priority_units(CHARGELOT_MIXED_COMP)
    sg.train.assert_called_with(UnitID.PHOENIX)

    # 2. Fallback Immortal must train under 2-3 Banshees (air_sup=9.0, armored_ground=3.0)
    robo2 = make_unit(UnitID.ROBOTICSFACILITY, is_ready=True, is_idle=True)
    stalkers = [make_unit(UnitID.STALKER) for _ in range(6)]
    bot2 = make_bot(
        time=320.0,
        enemy_race=Race.Terran,
        minerals=350,
        vespene=150,
        townhalls=[th, th],
        structures=[th, th, robo2],
        units=stalkers,
    )
    bot2._enemy_air_supply = lambda: 9.0
    bot2._enemy_armored_light_supply = lambda: (3.0, 4.0)
    bot2._train_robo_units(ARMY_COMP)
    robo2.train.assert_called_with(UnitID.IMMORTAL)

    # 3. 3rd Nexus triggers at 285s even if _enemy_has_expanded is False (in-base CC)
    gates = [make_unit(UnitID.WARPGATE, is_ready=True) for _ in range(4)]
    bot3 = make_bot(
        time=290.0,
        enemy_race=Race.Terran,
        supply_workers=34,
        townhalls=[th, th],
        structures=[th, th, *gates],
    )
    bot3._enemy_has_expanded = False
    assert bot3._desired_bases(army_supply=14.0) == 3


def test_iter57_pvt_charge_default_phoenix_colossus_balance() -> None:
    """Iter 57/58: PvT keeps Blink first vs Banshee/Cyclone openings,
    and after 2 anti-Banshee Phoenixes, Robo (Colossus/Immortal) trains ahead of Phoenix #3+."""
    from bot.consts import CHARGELOT_MIXED_COMP

    th = make_unit(UnitID.NEXUS, is_ready=True)
    # 1. PvT with Siege Tank prioritizes Charge even with a Banshee; pure Banshee+Cyclone keeps Blink first
    bot1 = make_bot(
        time=300.0,
        enemy_race=Race.Terran,
        townhalls=[th, th],
        enemy_army_dict={
            UnitID.BANSHEE: [make_unit(UnitID.BANSHEE, is_flying=True)],
            UnitID.SIEGETANKSIEGED: [make_unit(UnitID.SIEGETANKSIEGED)],
        },
    )
    bot1._enemy_air_supply = lambda: 3.0
    bot1._enemy_armored_light_supply = lambda: (3.0, 0.0)
    assert bot1._next_twilight_upgrade() == UpgradeId.CHARGE

    bot1b = make_bot(
        time=300.0,
        enemy_race=Race.Terran,
        townhalls=[th, th],
        enemy_army_dict={
            UnitID.BANSHEE: [make_unit(UnitID.BANSHEE, is_flying=True)],
            UnitID.CYCLONE: [make_unit(UnitID.CYCLONE), make_unit(UnitID.CYCLONE)],
        },
    )
    bot1b._enemy_air_supply = lambda: 3.0
    bot1b._enemy_armored_light_supply = lambda: (3.0, 0.0)
    assert bot1b._next_twilight_upgrade() == UpgradeId.BLINKTECH

    # 2. Once 2 Phoenixes exist, Robo trains Colossus ahead of Phoenix #3
    robo = make_unit(UnitID.ROBOTICSFACILITY, is_ready=True, is_idle=True)
    bay = make_unit(UnitID.ROBOTICSBAY, is_ready=True)
    sg = make_unit(UnitID.STARGATE, is_ready=True, is_idle=True)
    phxs = [make_unit(UnitID.PHOENIX, is_flying=True) for _ in range(2)]
    stalkers = [make_unit(UnitID.STALKER) for _ in range(8)]
    banshees = [make_unit(UnitID.BANSHEE, is_flying=True) for _ in range(3)]
    bot2 = make_bot(
        time=420.0,
        enemy_race=Race.Terran,
        minerals=350,
        vespene=225,
        townhalls=[th, th, th],
        structures=[th, th, th, robo, bay, sg],
        units=phxs + stalkers,
        enemy_army_dict={UnitID.BANSHEE: banshees},
    )
    bot2._train_observers = lambda urgent_only=True: (0, 0)
    bot2._enemy_air_supply = lambda: 9.0
    bot2._enemy_armored_light_supply = lambda: (6.0, 12.0)
    bot2._train_priority_units(CHARGELOT_MIXED_COMP)
    robo.train.assert_called_with(UnitID.COLOSSUS)

    # 3. Proxy Barracks/Bunker stays latched through fog-of-war until army >= 16
    proxy_rax = make_unit(UnitID.BARRACKS, (30.0, 20.0))
    bot3 = make_bot(
        time=90.0,
        enemy_race=Race.Terran,
        townhalls=[th],
        enemy_structures=[proxy_rax],
    )
    bot3._army_supply = lambda: 4.0
    bot3.mediator.get_is_proxy_zealot = False
    assert bot3._enemy_proxy_aggression() is True
    # Scout dies / leaves vision -> enemy_structures empty, must remain latched
    bot3.enemy_structures = FakeUnits([])
    assert bot3._enemy_proxy_aggression() is True

    # 4. 0-supply Locusts must count as 1.5 effective supply each in home defense
    locusts = [make_unit(UnitID.LOCUSTMP) for _ in range(12)]
    assert bot3._effective_threat_supply(locusts) == 18.0


def test_iter58_heavy_armored_immortal_priority() -> None:
    """Iter 58: Against heavy armored mech (Thor+Marauder+Tank, armored >= 1.8x light),
    Robo prioritizes Immortals ahead of Colossus #1 and skips the Archon gas-sink."""
    from bot.consts import CHARGELOT_MIXED_COMP

    th = make_unit(UnitID.NEXUS, is_ready=True)
    robo = make_unit(UnitID.ROBOTICSFACILITY, is_ready=True, is_idle=True)
    bay = make_unit(UnitID.ROBOTICSBAY, is_ready=True)
    stalkers = [make_unit(UnitID.STALKER) for _ in range(8)]
    bot = make_bot(
        time=420.0,
        enemy_race=Race.Terran,
        minerals=350,
        vespene=225,
        townhalls=[th, th, th],
        structures=[th, th, th, robo, bay],
        units=stalkers,
    )
    bot._enemy_air_supply = lambda: 4.0
    bot._enemy_armored_light_supply = lambda: (36.0, 6.0)
    bot._train_robo_units(CHARGELOT_MIXED_COMP)
    robo.train.assert_called_with(UnitID.IMMORTAL)


def test_iter59_fallback_colossus_and_bc_sg_trigger() -> None:
    """Iter 59: Fallback Colossus reserves at 50g (not 120g) and 1st Battlecruiser
    triggers capital-air transition immediately when a Stargate is already ready."""
    from bot.consts import ARMY_COMP

    th = make_unit(UnitID.NEXUS, is_ready=True)
    robo = make_unit(UnitID.ROBOTICSFACILITY, is_ready=True, is_idle=True)
    bay = make_unit(UnitID.ROBOTICSBAY, is_ready=True)
    stalkers = [make_unit(UnitID.STALKER) for _ in range(8)]
    bot1 = make_bot(
        time=450.0,
        enemy_race=Race.Terran,
        minerals=250,
        vespene=60,
        townhalls=[th, th, th],
        structures=[th, th, th, robo, bay],
        units=stalkers,
    )
    bot1._enemy_air_supply = lambda: 9.0
    bot1._enemy_armored_light_supply = lambda: (6.0, 10.0)
    res_m, res_g = bot1._train_robo_units(ARMY_COMP)
    assert (res_m, res_g) == (300, 200)

    sg = make_unit(UnitID.STARGATE, is_ready=True)
    bot2 = make_bot(
        time=600.0,
        enemy_race=Race.Terran,
        townhalls=[th, th, th],
        structures=[th, th, th, sg],
    )
    assert bot2._needs_capital_air_transition(bot2.mediator.get_enemy_army_dict, 6.0, 30.0) is True


def test_iter61_bay_colossus_priority_for_bio_and_swarmhost():
    """Ready RoboticsBay builds Colossi in Immortal/AA comp vs Bio (>=8 light) or SwarmHost/Locusts."""
    from bot.consts import CHARGELOT_IMMORTAL_COMP

    th = make_unit(UnitID.NEXUS, is_ready=True)
    robo = make_unit(UnitID.ROBOTICSFACILITY, is_ready=True, is_idle=True)
    bay = make_unit(UnitID.ROBOTICSBAY, is_ready=True)
    stalkers = [make_unit(UnitID.STALKER) for _ in range(8)]
    bot1 = make_bot(
        time=420.0,
        enemy_race=Race.Terran,
        minerals=200,
        vespene=200,
        townhalls=[th, th, th],
        structures=[th, th, th, robo, bay],
        units=stalkers,
    )
    bot1._enemy_air_supply = lambda: 12.0
    bot1._enemy_armored_light_supply = lambda: (12.0, 8.0)
    assert bot1._train_robo_units(CHARGELOT_IMMORTAL_COMP) == (300, 200)

    bot2 = make_bot(
        time=420.0,
        enemy_race=Race.Zerg,
        minerals=200,
        vespene=200,
        townhalls=[th, th, th],
        structures=[th, th, th, robo, bay],
        units=stalkers,
        enemy_army_dict={UnitID.SWARMHOSTMP: [make_unit(UnitID.SWARMHOSTMP)]},
    )
    bot2._enemy_air_supply = lambda: 0.0
    bot2._enemy_armored_light_supply = lambda: (0.0, 0.0)
    assert bot2._bay_wants_colossus(0.0, 0.0, 0) is True


def test_iter62_sentry_storm_feedback_and_colossus_after_2_immortals():
    """Iter 62: Ready RoboticsBay trains Colossus after 2 Immortals vs light>=4; Sentry injected when CyberCore ready."""
    from bot.consts import ARMY_COMP

    th = make_unit(UnitID.NEXUS, is_ready=True)
    cyber = make_unit(UnitID.CYBERNETICSCORE, is_ready=True)
    robo = make_unit(UnitID.ROBOTICSFACILITY, is_ready=True, is_idle=True)
    bay = make_unit(UnitID.ROBOTICSBAY, is_ready=True)
    imms = [make_unit(UnitID.IMMORTAL) for _ in range(2)]
    stalkers = [make_unit(UnitID.STALKER) for _ in range(6)]
    bot1 = make_bot(
        time=400.0,
        enemy_race=Race.Terran,
        minerals=200,
        vespene=200,
        townhalls=[th, th, th],
        structures=[th, th, th, cyber, robo, bay],
        units=stalkers + imms,
    )
    bot1._enemy_air_supply = lambda: 0.0
    bot1._enemy_armored_light_supply = lambda: (12.0, 5.0)
    assert bot1._bay_wants_colossus(12.0, 5.0, 0) is True
    spawn_comp = bot1._build_gateway_spawn_comp(ARMY_COMP, 0, 0, 150)
    assert UnitID.SENTRY in spawn_comp


def test_iter63_anti_siege_tempests_and_gas_float_colossus():
    """Iter 63: Mass Siege Tanks on 3 bases train Tempests (zero VoidRays) without switching comp."""
    from bot.consts import CHARGELOT_MIXED_COMP

    th = make_unit(UnitID.NEXUS, is_ready=True)
    sg = make_unit(UnitID.STARGATE, is_ready=True, is_idle=True)
    fb = make_unit(UnitID.FLEETBEACON, is_ready=True)
    stalkers = [make_unit(UnitID.STALKER) for _ in range(6)]
    tanks = [make_unit(UnitID.SIEGETANKSIEGED) for _ in range(4)]

    # With FleetBeacon ready + 4 Siege Tanks on 3 bases @ 07:00+: trains Tempest (not VoidRay)
    bot = make_bot(
        time=450.0,
        enemy_race=Race.Terran,
        minerals=300,
        vespene=250,
        supply_used=90,
        supply_cap=110,
        townhalls=[th, th, th],
        structures=[th, th, th, sg, fb],
        units=stalkers,
        enemy_army_dict={UnitID.SIEGETANKSIEGED: tanks},
    )
    assert bot._want_anti_siege_tempests() is True
    assert bot._train_stargate_units(CHARGELOT_MIXED_COMP) == (0, 0)
    sg.train.assert_called_once_with(UnitID.TEMPEST)

    # Without FleetBeacon ready: does NOT train VoidRays from idle Stargate
    sg2 = make_unit(UnitID.STARGATE, is_ready=True, is_idle=True)
    bot2 = make_bot(
        time=450.0,
        enemy_race=Race.Terran,
        minerals=300,
        vespene=250,
        supply_used=90,
        supply_cap=110,
        townhalls=[th, th, th],
        structures=[th, th, th, sg2],
        units=stalkers,
        enemy_army_dict={UnitID.SIEGETANKSIEGED: tanks},
    )
    assert bot2._train_stargate_units(CHARGELOT_MIXED_COMP) == (0, 0)
    sg2.train.assert_not_called()


def test_iter64_onebase_emergency_release_after_worker_rush_hold():
    """Iter 64: Release 1-base emergency lockdown after holding a worker rush when home is clear."""
    th = make_unit(UnitID.NEXUS, is_ready=True)
    bot = make_bot(
        time=210.0,
        townhalls=[th],
        structures=[th],
        units=[make_unit(UnitID.STALKER), make_unit(UnitID.ZEALOT)],
    )
    bot._emergency = True
    bot._serious_home_threat = lambda: False
    bot._enemy_proxy_aggression = lambda: False
    assert bot._should_release_emergency(4.0, 0.0) is True
    # Still stays locked if enemy has >8 combat supply scouted
    assert bot._should_release_emergency(4.0, 10.0) is False


def test_iter65_two_base_robobay_vs_swarmhost_and_spine_guard():
    """Iter 65: Unlock 2-base RoboticsBay vs SwarmHosts and keep <8-range ground out of >=3 Spines."""
    from bot.consts import CAPITAL_AIR_COMP

    th = make_unit(UnitID.NEXUS, is_ready=True)
    robo = make_unit(UnitID.ROBOTICSFACILITY, is_ready=True)
    sg = make_unit(UnitID.STARGATE, is_ready=True)
    fb = make_unit(UnitID.FLEETBEACON, is_ready=True)
    bot = make_bot(
        time=420.0,
        enemy_race=Race.Zerg,
        minerals=200,
        vespene=200,
        townhalls=[th, th],
        structures=[th, th, robo, sg, fb],
        units=[make_unit(UnitID.STALKER) for _ in range(8)],
        enemy_army_dict={UnitID.SWARMHOSTMP: [make_unit(UnitID.SWARMHOSTMP)]},
    )
    bot._seen_capital_air = True
    mp = MagicMock()
    queued = []
    bot._queue_structure = lambda _mp, _base, uid, **kw: queued.append(uid)
    bot._plan_primary_tech_branch(
        mp, CAPITAL_AIR_COMP, Point2((40, 40)), True, True, True, 0, 0
    )
    assert UnitID.ROBOTICSBAY in queued


def test_iter66_pylon_cap_robo_save_and_oracle_defense():
    """Iter 66: Cap pylon overbuild, preserve Robo save window, and Oracle shreds Marauders."""
    from sc2.ids.ability_id import AbilityId

    th = make_unit(UnitID.NEXUS, is_ready=True, pos=Point2((30, 30)))
    # 1. Oracle activates Pulsar Beam and attacks Marauders at home
    oracle = make_unit(UnitID.ORACLE, pos=Point2((33, 30)))
    oracle.energy = 60
    oracle.shield_percentage = 1.0
    oracle.has_buff = MagicMock(return_value=False)
    marauder = make_unit(UnitID.MARAUDER, pos=Point2((36, 30)), is_flying=False)
    marauder.can_attack_air = False
    marauder.has_buff = MagicMock(return_value=False)
    bot = make_bot(
        time=230.0,
        enemy_race=Race.Terran,
        townhalls=[th],
        structures=[th],
        units=[oracle],
        enemy_units=[marauder],
    )
    bot.mediator.get_air_grid = MagicMock()
    # Frame 1: activates Pulsar Beam without overwriting it with attack() on same frame
    bot._micro_oracles(bot.units)
    oracle.assert_called_with(AbilityId.BEHAVIOR_PULSARBEAMON)
    oracle.attack.assert_not_called()
    # Frame 2: with ORACLEWEAPON buff active, attacks the Marauder
    oracle.has_buff = MagicMock(return_value=True)
    bot._micro_oracles(bot.units)
    oracle.attack.assert_called_with(marauder)

    # 2. Pylon 3x3 matrix fallback does not fire when supply_left >= 16
    bot2 = make_bot(
        time=240.0,
        minerals=400,
        supply_used=30,
        supply_cap=54,
        townhalls=[th, th],
        structures=[th, th],
    )
    mp = MagicMock()
    queued = []
    bot2._queue_structure = lambda _mp, _base, uid, **kw: queued.append(uid)
    bot2._plan_supply_and_pylons(mp, Point2((30, 30)), False, False, True)
    assert UnitID.PYLON not in queued

    # 3. Ready Stargate in early PvT trains an opening Oracle via _train_priority_units
    from bot.consts import ARMY_COMP

    sg = make_unit(UnitID.STARGATE, is_ready=True, is_idle=True)
    bot3 = make_bot(
        time=220.0,
        enemy_race=Race.Terran,
        minerals=200,
        vespene=175,
        supply_used=27,
        supply_cap=38,
        townhalls=[th, th],
        structures=[th, th, sg],
    )
    bot3._train_priority_units(ARMY_COMP)
    sg.train.assert_called_once_with(UnitID.ORACLE)


def test_warp_prism_picks_up_locked_on_immortal():
    """Warp Prism immediately loads a Cyclone-locked Immortal to cancel Lock-On."""
    from sc2.ids.ability_id import AbilityId
    from sc2.ids.buff_id import BuffId

    prism = make_unit(UnitID.WARPPRISM, pos=Point2((50, 50)), is_flying=True)
    prism.cargo_left = 8
    prism.cargo_used = 0
    prism.passengers = set()
    prism.has_buff = MagicMock(return_value=False)
    imm = make_unit(UnitID.IMMORTAL, pos=Point2((54, 50)), is_flying=False)
    imm.cargo_size = 4
    imm.has_buff = MagicMock(side_effect=lambda b: b == BuffId.LOCKON)
    imm.weapon_cooldown = 0
    cyc = make_unit(UnitID.CYCLONE, pos=Point2((64, 50)), is_flying=False)
    cyc.can_attack_air = True
    cyc.air_range = 7.0
    bot = make_bot(
        time=400.0,
        enemy_race=Race.Terran,
        units=[prism, imm],
        enemy_units=[cyc],
    )
    bot.mediator.get_air_grid = None
    bot._micro_warp_prisms(FakeUnits([imm]))
    prism.assert_called_once_with(AbilityId.LOAD_WARPPRISM, imm)


def test_phoenix_flees_viking_instead_of_engaging():
    """Phoenix must kite away from nearby Vikings instead of flying into Viking range."""
    from ares.behaviors.combat import CombatManeuver
    from ares.behaviors.combat.individual import PathUnitToTarget

    phx = make_unit(UnitID.PHOENIX, pos=Point2((50, 50)), is_flying=True)
    phx.energy = 20
    vik = make_unit(UnitID.VIKINGFIGHTER, pos=Point2((58, 50)), is_flying=True)
    vik.can_attack_air = True
    vik.air_range = 9.0
    bot = make_bot(
        time=500.0,
        enemy_race=Race.Terran,
        units=[phx],
        enemy_units=[vik],
    )
    added = []
    maneuver = MagicMock()
    maneuver.add = added.append
    bot._maneuver_phoenix(phx, vik, FakeUnits([vik]), False, None, maneuver)
    assert len(added) == 1
    assert isinstance(added[0], PathUnitToTarget)
    assert added[0].target.x < phx.position.x


def test_midgame_probes_not_paused_for_tech_unit_reserve():
    """Midgame Probe production must not pause when saving <400m for Robo/Stargate units."""
    from ares.behaviors.macro import BuildWorkers

    probes = [make_unit(UnitID.PROBE, pos=Point2((30, 30))) for _ in range(26)]
    nexuses = [
        make_unit(UnitID.NEXUS, pos=Point2((30, 30))),
        make_unit(UnitID.NEXUS, pos=Point2((45, 30))),
    ]
    bot = make_bot(
        time=380.0,
        minerals=100,
        vespene=200,
        enemy_race=Race.Terran,
        units=probes,
        structures=nexuses,
    )
    bot.townhalls = FakeUnits(nexuses)
    bot.workers = FakeUnits(probes)
    bot._serious_home_threat = MagicMock(return_value=False)
    bot._desired_bases = MagicMock(return_value=2)
    plan = MagicMock()
    added = []
    plan.add = added.append
    bot._plan_workers_and_expansions(plan, army_supply=18.0, two_base_hold=False, reserve_m=275)
    assert any(isinstance(b, BuildWorkers) for b in added)


def test_warp_prism_phases_at_undefended_expansion_for_harass():
    """Healthy Warp Prism with Charge and 4+ WarpGates phases at undefended enemy CC."""
    from sc2.ids.ability_id import AbilityId
    from sc2.ids.upgrade_id import UpgradeId

    prism = make_unit(UnitID.WARPPRISM, pos=Point2((120, 120)), is_flying=True)
    prism.cargo_left = 8
    prism.cargo_used = 0
    prism.passengers = set()
    prism.shield_percentage = 1.0
    prism.has_buff = MagicMock(return_value=False)
    cc = make_unit(UnitID.ORBITALCOMMAND, pos=Point2((118, 118)), is_flying=False)
    cc.can_attack_air = False
    cc.build_progress = 1.0
    imm = make_unit(UnitID.IMMORTAL, pos=Point2((40, 40)), is_flying=False)
    imm.cargo_size = 4
    wgs = [make_unit(UnitID.WARPGATE, pos=Point2((30, 30))) for _ in range(4)]
    nexuses = [make_unit(UnitID.NEXUS, pos=Point2((30, 30))) for _ in range(3)]
    bot = make_bot(
        time=500.0,
        enemy_race=Race.Terran,
        units=[prism, imm],
        structures=wgs + nexuses,
        enemy_structures=[cc],
    )
    bot.townhalls = FakeUnits(nexuses)
    bot.state.upgrades = {UpgradeId.CHARGE}
    bot.game_info = SimpleNamespace(
        start_locations=[Point2((140, 140))],
        map_center=Point2((80, 80)),
        map_size=SimpleNamespace(width=160, height=160),
    )
    bot._serious_home_threat = MagicMock(return_value=False)
    bot.in_pathing_grid = MagicMock(return_value=True)
    bot.mediator.get_air_grid = None
    bot._micro_warp_prisms(FakeUnits([imm]))
    prism.assert_called_once_with(AbilityId.MORPH_WARPPRISMPHASINGMODE)


def test_value_lead_push_does_not_oscillate_off_next_frame():
    """Once value_lead_push sets _commenced_attack=True at 18 supply, next frame must keep it True."""
    from ares.consts import EngagementResult

    stalkers = [make_unit(UnitID.STALKER, pos=Point2((50, 50))) for _ in range(5)]
    imms = [make_unit(UnitID.IMMORTAL, pos=Point2((50, 50))) for _ in range(2)]
    enemy = [make_unit(UnitID.MARAUDER, pos=Point2((80, 80))) for _ in range(2)]
    bot = make_bot(
        time=320.0,
        enemy_race=Race.Terran,
        units=stalkers + imms,
        enemy_units=enemy,
    )
    bot.mediator.get_all_enemy = FakeUnits(enemy)
    bot.mediator.can_win_fight = MagicMock(return_value=EngagementResult.VICTORY_OVERWHELMING)
    bot._evaluate_push_hazards = MagicMock(return_value=(False, False, False, False, False))
    bot._effective_attack_thresholds = MagicMock(return_value=(30.0, 24.0))
    bot._army_resource_value = MagicMock(side_effect=[1425.0, 250.0, 1425.0, 250.0])
    bot._pressure_valve_supply = 70.0
    forces = FakeUnits(stalkers + imms)
    bot._commenced_attack = False
    bot._update_attack_decision(forces, 18.0, FakeUnits(enemy), Point2((120, 120)))
    assert bot._commenced_attack is True
    # Next frame: must NOT oscillate back to False when 18.0 < eff_reg_sup (24.0)
    bot._update_attack_decision(forces, 18.0, FakeUnits(enemy), Point2((120, 120)))
    assert bot._commenced_attack is True


def test_ground_army_screens_under_tempests_vs_mass_siege_tanks():
    """Ground units hold at 14.8 range under 2+ Tempests instead of charging 3+ Sieged Tanks."""
    from ares.behaviors.combat.individual import PathUnitToTarget

    stalker = make_unit(UnitID.STALKER, pos=Point2((50, 50)), is_flying=False)
    tps = [
        make_unit(UnitID.TEMPEST, pos=Point2((48, 50)), is_flying=True),
        make_unit(UnitID.TEMPEST, pos=Point2((48, 52)), is_flying=True),
    ]
    tanks = [
        make_unit(UnitID.SIEGETANKSIEGED, pos=Point2((62, 50)), is_flying=False),
        make_unit(UnitID.SIEGETANKSIEGED, pos=Point2((63, 52)), is_flying=False),
        make_unit(UnitID.SIEGETANKSIEGED, pos=Point2((64, 48)), is_flying=False),
    ]
    bot = make_bot(
        time=800.0,
        enemy_race=Race.Terran,
        units=[stalker] + tps,
        enemy_units=tanks,
    )
    added = []
    maneuver = MagicMock()
    maneuver.add = added.append
    handled = bot._screen_tempests_vs_siege(
        stalker, FakeUnits(tanks), FakeUnits([stalker] + tps), None, maneuver
    )
    assert handled is True
    paths = [a for a in added if isinstance(a, PathUnitToTarget)]
    assert len(paths) == 1
    assert paths[0].target.x < stalker.position.x


def test_phoenix_attacks_banshee_instead_of_stuttering_back():
    """Phoenix must AttackTarget a revealed Banshee (even near 1 Marine) using moving shot."""
    from ares.behaviors.combat.individual import AttackTarget

    phx = make_unit(UnitID.PHOENIX, pos=Point2((50, 50)), is_flying=True)
    phx.energy = 20
    phx.shield_percentage = 1.0
    ban = make_unit(UnitID.BANSHEE, pos=Point2((54, 50)), is_flying=True)
    ban.is_cloaked = False
    ban.is_revealed = True
    mar = make_unit(UnitID.MARINE, pos=Point2((56, 50)), is_flying=False)
    bot = make_bot(
        time=600.0,
        enemy_race=Race.Terran,
        units=[phx],
        enemy_units=[ban, mar],
    )
    added = []
    maneuver = MagicMock()
    maneuver.add = added.append
    bot._maneuver_phoenix(phx, ban, FakeUnits([ban, mar]), False, None, maneuver)
    assert len(added) == 1
    assert isinstance(added[0], AttackTarget)
    assert added[0].target == ban


def test_saving_for_expand_releases_robo_above_450m():
    """Once minerals >= 450, _expand_save_flags must not freeze Robo if expand is blocked."""
    nexuses = [
        make_unit(UnitID.NEXUS, pos=Point2((30, 30))),
        make_unit(UnitID.NEXUS, pos=Point2((45, 30))),
    ]
    bot = make_bot(
        time=400.0,
        minerals=460,
        vespene=200,
        enemy_race=Race.Protoss,
        structures=nexuses,
    )
    bot.townhalls = FakeUnits(nexuses)
    bot._serious_home_threat = MagicMock(return_value=False)
    bot._desired_bases = MagicMock(return_value=3)
    saving, _ = bot._expand_save_flags(army_supply=20.0)
    assert saving is False


if __name__ == "__main__":
    tests = [
        (name, fn)
        for name, fn in sorted(globals().items())
        if name.startswith("test_") and callable(fn)
    ]
    for name, fn in tests:
        fn()
        print(f"PASS  {name}")
    print(f"\n{len(tests)}/{len(tests)} invariant tests passed.")
