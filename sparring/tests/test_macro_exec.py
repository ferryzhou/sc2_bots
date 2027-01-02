"""Pure-Python unit tests for Phase B macro execution primitives."""

from __future__ import annotations

import asyncio
import sys
import unittest
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from sparring.engine import SparringController, load_strategy
from sparring.engine.conditions import GameSnapshot
from sparring.engine.enums import AddonType, SparringRace, SupplyPolicy
from sparring.engine.macro_exec import (
    compute_addon_slot_reservations,
    compute_dynamic_supply_buffer,
    extract_trigger_upgrades,
    should_pre_dispatch,
    should_pre_march,
)
from sparring.engine.micro import SC2Ids, TacticalController
from sparring.engine.schema import ConditionSpec, EconomyConfig, ProductionConfig, StructureTarget, TacticsConfig


class _Id:
    def __init__(self, name: str) -> None:
        self.name = name

    def __hash__(self) -> int:
        return hash(self.name)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _Id) and self.name == other.name


class _EnumNS:
    def __getattr__(self, name: str) -> _Id:
        return _Id(name)


class _Pt:
    def __init__(self, xy: tuple[float, float]) -> None:
        self.x = float(xy[0])
        self.y = float(xy[1])

    def distance_to(self, other: Any) -> float:
        p = getattr(other, "position", other)
        return ((self.x - p.x) ** 2 + (self.y - p.y) ** 2) ** 0.5

    def towards(self, other: Any, dist: float) -> "_Pt":
        p = getattr(other, "position", other)
        dx, dy = p.x - self.x, p.y - self.y
        d = (dx * dx + dy * dy) ** 0.5 or 1.0
        return _Pt((self.x + dx / d * dist, self.y + dy / d * dist))


@dataclass
class _Unit:
    tag: int
    type_id: _Id
    position: _Pt
    is_ready: bool = True
    is_idle: bool = True
    is_moving: bool = False
    is_gathering: bool = True
    is_carrying_minerals: bool = False
    is_carrying_vespene: bool = False
    is_constructing_scv: bool = False
    build_progress: float = 1.0
    add_on_tag: int = 0
    has_techlab: bool = False
    has_reactor: bool = False
    orders: list[Any] = field(default_factory=list)
    actions: list[tuple[Any, ...]] = field(default_factory=list)

    def distance_to(self, other: Any) -> float:
        return self.position.distance_to(other)

    def move(self, target: Any) -> None:
        self.actions.append(("move", target))

    def attack(self, target: Any) -> None:
        self.actions.append(("attack", target))

    def smart(self, target: Any, queue: bool = False) -> None:
        self.actions.append(("smart", target))

    def gather(self, target: Any) -> None:
        self.actions.append(("gather", target))

    def train(self, uid: Any) -> None:
        self.actions.append(("train", uid))
        self.is_idle = False

    def build(self, sid: Any, pos: Any = None) -> None:
        self.actions.append(("build", sid, pos))

    def __call__(self, ability: Any, target: Any = None) -> None:
        self.actions.append(("ability", ability, target))


class _Bot:
    def __init__(self, worker_name: str, th_name: str) -> None:
        self.start_location = _Pt((0.0, 0.0))
        self.enemy_start_locations = [_Pt((100.0, 0.0))]
        self.game_info = SimpleNamespace(map_center=_Pt((50.0, 0.0)))
        self.main_base_ramp = SimpleNamespace(top_center=_Pt((10.0, 0.0)))
        self.time = 60.0
        self.minerals = 100
        self.vespene = 0
        self.supply_used = 20
        self.supply_cap = 30
        self.supply_left = 10
        self.supply_workers = 12
        self.supply_army = 0.0
        self.state = SimpleNamespace(upgrades=set(), score=SimpleNamespace(collection_rate_minerals=720.0))
        self.units: list[_Unit] = [_Unit(10 + i, _Id(worker_name), _Pt((2.0, 0.0))) for i in range(12)]
        self.structures: list[_Unit] = [_Unit(1, _Id(th_name), _Pt((0.0, 0.0)))]
        self.mineral_field: list[_Unit] = [_Unit(90, _Id("MINERALFIELD"), _Pt((-3.0, 0.0)))]
        self.vespene_geyser: list[_Unit] = []
        self.gas_buildings: list[_Unit] = []
        self.larva: list[_Unit] = []
        self.enemy_units: list[_Unit] = []
        self.enemy_structures: list[_Unit] = []
        self.built_calls: list[tuple[Any, Any]] = []
        self._worker_name = worker_name
        self._th_names = {th_name, "ORBITALCOMMAND", "PLANETARYFORTRESS", "LAIR", "HIVE"}
        self.pending: dict[str, int] = {}
        self.upg_prog: dict[str, float] = {}

    @property
    def workers(self) -> list[_Unit]:
        return [u for u in self.units if u.type_id.name == self._worker_name]

    @property
    def townhalls(self) -> list[_Unit]:
        return [s for s in self.structures if s.type_id.name in self._th_names]

    def already_pending(self, uid: Any) -> int:
        return self.pending.get(uid.name, 0)

    def already_pending_upgrade(self, uid: Any) -> float:
        return self.upg_prog.get(uid.name, 0.0)

    def can_afford(self, uid: Any) -> bool:
        from sparring.engine.catalog import STRUCTURES, UNITS, UPGRADES

        spec = STRUCTURES.get(uid.name) or UNITS.get(uid.name) or UPGRADES.get(uid.name)
        if spec is None:
            return self.minerals >= 50
        return self.minerals >= spec.minerals and self.vespene >= spec.vespene

    async def build(self, sid: Any, near: Any = None, **_kw: Any) -> None:
        self.built_calls.append((sid, near))

    async def get_next_expansion(self) -> _Pt:
        return _Pt((25.0, 0.0))


IDS = SC2Ids(_EnumNS(), _EnumNS(), _EnumNS(), _EnumNS())


class TestMacroExec(unittest.TestCase):
    def test_dynamic_supply_lookahead_scales_and_stays_conservative_early(self) -> None:
        eco = EconomyConfig(supply_policy=SupplyPolicy.DYNAMIC_LOOKAHEAD, supply_buffer=2, max_pending_supply=1, target_workers=40)
        early_snap = GameSnapshot(time_s=10.0, supply_used=12, supply_cap=14, supply_left=2, workers=12, bases_ready=1)
        self.assertEqual(compute_dynamic_supply_buffer(SparringRace.PROTOSS, eco, early_snap, []), (2, 1))

        mid_snap = GameSnapshot(time_s=240.0, supply_used=50, supply_cap=62, supply_left=12, workers=32, bases_ready=2)
        rax = [_Unit(i, _Id("BARRACKS"), _Pt((0, 0)), has_reactor=(i < 4)) for i in range(6)]
        buf, max_pend = compute_dynamic_supply_buffer(SparringRace.TERRAN, eco, mid_snap, rax)
        self.assertGreaterEqual(buf, 18)
        self.assertGreaterEqual(max_pend, 3)

    def test_soft_reservation_and_pre_dispatch_exclusion(self) -> None:
        cfg = load_strategy(REPO_ROOT / "milestones" / "procedures" / "zerg_12pool_rush_opt.yml")
        ctrl = SparringController(cfg, ids=IDS)
        bot = _Bot("DRONE", "HATCHERY")
        bot.minerals = 186
        bot.larva = [_Unit(200, _Id("LARVA"), _Pt((1.0, 0.0)))]
        ctrl.on_start(bot)
        asyncio.run(ctrl.on_step(bot, 1))
        # Minerals (186) < SpawningPool (200): Drone must NOT steal minerals from Pool reservation.
        self.assertEqual([a for a in bot.larva[0].actions if a[0] == "train"], [])
        # Pre-dispatch should lease 1 worker (186 >= 200 - 12 * (1.0/3.8 + 1.0) = 184.84).
        self.assertIsNotNone(ctrl.pre_dispatch_worker_tag)
        asyncio.run(ctrl.on_step(bot, 2))
        self.assertNotIn(ctrl.pre_dispatch_worker_tag, ctrl.miner.assigner.worker_to_mineral)

    def test_terran_addon_slot_reservation_keeps_barracks_free(self) -> None:
        prod = ProductionConfig(structures=[StructureTarget(structure="BARRACKS", count=2, techlab_count=1, reactor_count=0)])
        snap = GameSnapshot(time_s=90.0, bases_total=2, bases_ready=2)
        slots = compute_addon_slot_reservations(
            SparringRace.TERRAN,
            prod,
            snap,
            lambda _nm: 0,
            {("BARRACKS", AddonType.TECHLAB): "BARRACKSTECHLAB", ("BARRACKS", AddonType.REACTOR): "BARRACKSREACTOR"},
            AddonType.TECHLAB,
            AddonType.REACTOR,
        )
        self.assertEqual(slots, {"BARRACKS": 1})

        cfg = load_strategy(REPO_ROOT / "milestones" / "procedures" / "terran_2base_bio_stim_opt.yml")
        ctrl = SparringController(cfg, ids=IDS)
        bot = _Bot("SCV", "COMMANDCENTER")
        bot.structures.append(_Unit(2, _Id("COMMANDCENTER"), _Pt((25.0, 0.0))))
        rax = _Unit(3, _Id("BARRACKS"), _Pt((5.0, 0.0)), add_on_tag=0)
        bot.structures.append(rax)
        ctrl.on_start(bot)
        ctrl.completed_steps = set(range(len(cfg.opening_build)))
        ctrl.opening_done = True
        bot.minerals = 50
        bot.vespene = 0  # TechLab needs 25g -> reserved, and Barracks stays free!
        asyncio.run(ctrl.on_step(bot, 1))
        self.assertEqual([a for a in rax.actions if a[0] == "train"], [])

    def test_pre_march_lead_time_rallies_to_staging(self) -> None:
        cond = ConditionSpec(all_of=[ConditionSpec(has_upgrades=["BLINKTECH"]), ConditionSpec(min_units={"STALKER": 8})])
        self.assertEqual(extract_trigger_upgrades(cond), ["BLINKTECH"])
        # BLINKTECH = 121s; 0.85 -> 18.15s left <= 24.0s lead -> True!
        self.assertTrue(should_pre_march(["BLINKTECH"], set(), {"BLINKTECH": 0.85}, 24.0, army_count=8))
        self.assertFalse(should_pre_march(["BLINKTECH"], set(), {"BLINKTECH": 0.50}, 24.0, army_count=8))
        self.assertTrue(should_pre_march(["BLINKTECH"], {"BLINKTECH"}, {"BLINKTECH": 1.0}, 24.0, army_count=8))
        self.assertFalse(should_pre_march(["BLINKTECH"], {"BLINKTECH"}, {"BLINKTECH": 1.0}, 24.0, army_count=2))
        self.assertFalse(should_pre_march([], set(), {}, 24.0, army_count=8))

        tac = TacticalController(SparringRace.PROTOSS, IDS)
        t_cfg = TacticsConfig(attack_trigger=cond, pre_march_lead_s=24.0, pre_march_progress=0.72)
        bot = _Bot("PROBE", "NEXUS")
        stalkers = [_Unit(30 + i, _Id("STALKER"), _Pt((5.0, 0.0))) for i in range(6)]
        bot.units.extend(stalkers)
        snap = GameSnapshot(time_s=300.0, unit_counts={"STALKER": 6})
        tac.step(bot, t_cfg, snap, proxy_pos=None, forward_pos=None, upgrade_progress={"BLINKTECH": 0.85})
        # Stalkers should be ordered toward x=72.0 (0.72 * 100.0).
        moves = [a[1].x for s in stalkers for a in s.actions if a[0] in ("move", "attack")]
        self.assertTrue(moves and all(abs(x - 72.0) < 1.0 for x in moves))

    def test_should_pre_dispatch_math(self) -> None:
        # 10m/s * (5s walk + 1s margin) = 60m lead -> dispatch at 400 - 60 = 340m.
        self.assertTrue(should_pre_dispatch(350.0, 0.0, 400.0, 0.0, 10.0, 19.0, worker_speed=3.8, lead_margin_s=1.0))
        self.assertFalse(should_pre_dispatch(300.0, 0.0, 400.0, 0.0, 10.0, 19.0, worker_speed=3.8, lead_margin_s=1.0))

    def test_manage_upgrades_blocks_cheaper_later_upgrade_on_same_building(self) -> None:
        cfg = load_strategy("terran_2base_bio_stim")
        ctrl = SparringController(cfg, ids=IDS)
        bot = _Bot("SCV", "COMMANDCENTER")
        tl = _Unit(5, _Id("BARRACKSTECHLAB"), _Pt((4.0, 0.0)), is_ready=True, is_idle=True)
        tl.research = lambda uid: tl.actions.append(("research", uid))  # type: ignore[attr-defined]
        bot.structures.append(tl)
        ctrl.on_start(bot)
        # Can afford PUNISHERGRENADES (50/50) but NOT STIMPACK/SHIELDWALL (100/100)
        bot.minerals = 60
        bot.vespene = 60
        snap = ctrl.build_snapshot(bot)
        ctrl._manage_upgrades(bot, cfg.production, snap)
        self.assertEqual([a for a in tl.actions if a[0] == "research"], [])

    def test_first_of_kind_reservation_and_addon_block_after_retries(self) -> None:
        # compute_addon_slot_reservations caps at 1 even when 4 reactors are needed.
        prod = ProductionConfig(structures=[StructureTarget(structure="BARRACKS", count=5, techlab_count=1, reactor_count=4)])
        snap = GameSnapshot(time_s=120.0, bases_total=2, bases_ready=2)
        slots = compute_addon_slot_reservations(
            SparringRace.TERRAN,
            prod,
            snap,
            lambda _nm: 0,
            {("BARRACKS", AddonType.TECHLAB): "BARRACKSTECHLAB", ("BARRACKS", AddonType.REACTOR): "BARRACKSREACTOR"},
            AddonType.TECHLAB,
            AddonType.REACTOR,
        )
        self.assertEqual(slots, {"BARRACKS": 1})

        # _select_pending_reservation skips scaling copy when have >= 1.
        cfg = load_strategy(REPO_ROOT / "milestones" / "procedures" / "protoss_blink_timing_opt.yml")
        ctrl = SparringController(cfg, ids=IDS)
        pbot = _Bot("PROBE", "NEXUS")
        pbot.structures.append(_Unit(2, _Id("NEXUS"), _Pt((25.0, 0.0))))
        pbot.structures.append(_Unit(3, _Id("PYLON"), _Pt((3.0, 0.0))))
        pbot.structures.append(_Unit(4, _Id("CYBERNETICSCORE"), _Pt((4.0, 0.0))))
        pbot.structures.append(_Unit(5, _Id("TWILIGHTCOUNCIL"), _Pt((5.0, 0.0))))
        pbot.structures.append(_Unit(6, _Id("GATEWAY"), _Pt((6.0, 0.0))))
        ctrl.on_start(pbot)
        ctrl.completed_steps = set(range(len(cfg.opening_build)))
        ctrl.opening_done = True
        pbot.minerals = 100
        pbot.vespene = 0
        from sparring.engine.executor import _StepBudget

        res = ctrl._select_pending_reservation(
            pbot, cfg.economy, cfg.race_mechanics, cfg.production, ctrl.build_snapshot(pbot), _StepBudget(100, 0, 10)
        )
        self.assertFalse(res is not None and res.key == "struct:GATEWAY")

        # _try_build_addon blocks a Barracks after 4 failed attempts.
        t_cfg = load_strategy(REPO_ROOT / "milestones" / "procedures" / "terran_2base_bio_stim_opt.yml")
        tctrl = SparringController(t_cfg, ids=IDS)
        tbot = _Bot("SCV", "COMMANDCENTER")
        rax = _Unit(7, _Id("BARRACKS"), _Pt((5.0, 0.0)), is_ready=True, is_idle=True, add_on_tag=0)
        tbot.structures.append(rax)
        tbot.minerals = 100
        tbot.vespene = 100
        tctrl.on_start(tbot)
        for _ in range(5):
            tctrl._try_build_addon(tbot, "BARRACKS", AddonType.TECHLAB)
        self.assertIn(rax.tag, tctrl._addon_blocked_tags)

    def test_mule_excluded_from_tactical_and_idle_mule_recovers(self) -> None:
        tac = TacticalController(SparringRace.TERRAN, IDS)
        bot = _Bot("SCV", "COMMANDCENTER")
        mule = _Unit(50, _Id("MULE"), _Pt((3.0, 0.0)), is_idle=True)
        marine = _Unit(51, _Id("MARINE"), _Pt((3.0, 0.0)), is_idle=True)
        interceptor = _Unit(52, _Id("INTERCEPTOR"), _Pt((3.0, 0.0)), is_idle=True)
        bot.units.extend([mule, marine, interceptor])
        combat = tac._collect_combat_units(bot, exclude_worker=True)
        self.assertEqual([u.tag for u in combat], [marine.tag])

        # Richer nearby patch selected for calldown; idle MULE gets gather order.
        t_cfg = load_strategy(REPO_ROOT / "milestones" / "procedures" / "terran_2base_bio_stim_opt.yml")
        ctrl = SparringController(t_cfg, ids=IDS)
        oc = _Unit(2, _Id("ORBITALCOMMAND"), _Pt((0.0, 0.0)))
        oc.energy = 50.0  # type: ignore[attr-defined]
        bot.structures = [oc, _Unit(3, _Id("BARRACKS"), _Pt((4.0, 0.0)))]
        poor_mf = _Unit(91, _Id("MINERALFIELD"), _Pt((-2.0, 0.0)))
        poor_mf.mineral_contents = 100  # type: ignore[attr-defined]
        rich_mf = _Unit(92, _Id("MINERALFIELD"), _Pt((-6.0, 0.0)))
        rich_mf.mineral_contents = 900  # type: ignore[attr-defined]
        bot.mineral_field = [poor_mf, rich_mf]
        ctrl.on_start(bot)
        snap = ctrl.build_snapshot(bot)
        asyncio.run(ctrl._terran_mechanics(bot, t_cfg.race_mechanics, snap))
        calldowns = [a for a in oc.actions if a[0] == "ability" and a[1].name == "CALLDOWNMULE_CALLDOWNMULE"]
        self.assertEqual(len(calldowns), 1)
        self.assertEqual(calldowns[0][2], rich_mf)
        gathers = [a for a in mule.actions if a[0] == "gather"]
        self.assertEqual(len(gathers), 1)
        self.assertEqual(gathers[0][1], poor_mf)

    def test_proxy_builder_released_after_proxy_structures_done(self) -> None:
        cfg = load_strategy(REPO_ROOT / "milestones" / "procedures" / "protoss_proxy_4gate_opt.yml")
        ctrl = SparringController(cfg, ids=IDS)
        bot = _Bot("PROBE", "NEXUS")
        ctrl.on_start(bot)
        proxy_probe = bot.workers[0]
        ctrl.proxy_builder_tag = proxy_probe.tag

        # Still incomplete proxy step -> keep proxy builder.
        snap = ctrl.build_snapshot(bot)
        self.assertTrue(ctrl._needs_proxy_builder(bot, cfg.production, snap))

        # Mark opening complete and place all 4 Gateways -> release proxy builder.
        ctrl.completed_steps = set(range(len(cfg.opening_build)))
        ctrl.opening_done = True
        for i in range(4):
            bot.structures.append(_Unit(20 + i, _Id("GATEWAY"), ctrl.proxy_pos))
        bot.minerals = 50
        bot.supply_used = 14
        bot.supply_cap = 23
        bot.supply_left = 9
        asyncio.run(ctrl.on_step(bot, 10))
        self.assertIsNone(ctrl.proxy_builder_tag)
        self.assertIn(proxy_probe.tag, ctrl.miner.assigner.worker_to_mineral)

    def test_opening_train_yields_to_urgent_supply_and_tracks_larva_budget(self) -> None:
        cfg = load_strategy(REPO_ROOT / "milestones" / "procedures" / "zerg_12pool_rush_opt.yml")
        ctrl = SparringController(cfg, ids=IDS)
        bot = _Bot("DRONE", "HATCHERY")
        bot.structures.append(_Unit(2, _Id("SPAWNINGPOOL"), _Pt((3.0, 0.0))))
        lv0 = _Unit(200, _Id("LARVA"), _Pt((1.0, 0.0)))
        lv1 = _Unit(201, _Id("LARVA"), _Pt((1.5, 0.0)))
        bot.larva = [lv0, lv1]
        bot.supply_used = 13
        bot.supply_cap = 14
        bot.supply_left = 1  # == supply_buffer -> urgent Overlord needed!
        bot.supply_workers = 13
        bot.minerals = 100
        ctrl.on_start(bot)
        ctrl.completed_steps = {0}  # Pool already started; step 1 is train DRONE count=14
        asyncio.run(ctrl.on_step(bot, 1))
        # Overlord should consume lv0 and minerals, NOT Drone!
        trained_lv0 = [a[1].name for a in lv0.actions if a[0] == "train"]
        trained_lv1 = [a[1].name for a in lv1.actions if a[0] == "train"]
        self.assertEqual(trained_lv0, ["OVERLORD"])
        self.assertEqual(trained_lv1, [])

        # When supply is NOT urgent, opening TRAIN marks larva used in budget.
        from sparring.engine.executor import _StepBudget

        lv2 = _Unit(202, _Id("LARVA"), _Pt((2.0, 0.0)))
        bot.larva = [lv2]
        bot.supply_left = 6
        bot.minerals = 100
        budget = _StepBudget(minerals=100, vespene=0, supply_left=6.0)
        snap = ctrl.build_snapshot(bot)
        asyncio.run(ctrl._run_opening(bot, snap, eco=cfg.economy, budget=budget))
        self.assertIn(lv2.tag, budget.used_larva_tags)
        self.assertEqual(budget.minerals, 50)

    def test_pre_dispatch_timeout_does_not_loop_same_key(self) -> None:
        from sparring.engine.macro_exec import PendingReservation

        cfg = load_strategy(REPO_ROOT / "milestones" / "procedures" / "zerg_12pool_rush_opt.yml")
        ctrl = SparringController(cfg, ids=IDS)
        bot = _Bot("DRONE", "HATCHERY")
        bot.minerals = 185
        bot.time = 10.0
        ctrl.on_start(bot)
        res = PendingReservation(
            key="open:0:SPAWNINGPOOL",
            minerals=200,
            vespene=0,
            blocks_workers=True,
            blocks_army=True,
            structure="SPAWNINGPOOL",
        )
        snap = ctrl.build_snapshot(bot)
        asyncio.run(ctrl._update_pre_dispatch(bot, cfg.economy, snap, res, 1))
        self.assertIsNotNone(ctrl.pre_dispatch_worker_tag)

        # Past 8.0s timeout -> lease cleared and key recorded as timed out.
        bot.time = 19.0
        snap = ctrl.build_snapshot(bot)
        asyncio.run(ctrl._update_pre_dispatch(bot, cfg.economy, snap, res, 2))
        self.assertIsNone(ctrl.pre_dispatch_worker_tag)
        self.assertEqual(ctrl._pre_dispatch_timed_out_key, "open:0:SPAWNINGPOOL")

        # Same key on the next step must NOT re-dispatch a worker.
        bot.time = 20.0
        snap = ctrl.build_snapshot(bot)
        asyncio.run(ctrl._update_pre_dispatch(bot, cfg.economy, snap, res, 3))
        self.assertIsNone(ctrl.pre_dispatch_worker_tag)

        # New key resets timeout and allows pre-dispatch again.
        res2 = PendingReservation(
            key="open:1:SPAWNINGPOOL",
            minerals=200,
            vespene=0,
            blocks_workers=True,
            blocks_army=True,
            structure="SPAWNINGPOOL",
        )
        asyncio.run(ctrl._update_pre_dispatch(bot, cfg.economy, snap, res2, 4))
        self.assertIsNotNone(ctrl.pre_dispatch_worker_tag)
        self.assertIsNone(ctrl._pre_dispatch_timed_out_key)

    def test_chrono_reserve_and_multi_nexus_casting(self) -> None:
        from sparring.engine.enums import ChronoTarget
        from sparring.engine.schema import RaceMechanicsConfig

        cfg = load_strategy(REPO_ROOT / "milestones" / "procedures" / "protoss_blink_timing_opt.yml")
        ctrl = SparringController(cfg, ids=IDS)
        bot = _Bot("PROBE", "NEXUS")
        nx1 = bot.structures[0]
        nx1.energy = 60.0  # type: ignore[attr-defined]
        nx1.is_idle = False
        nx2 = _Unit(2, _Id("NEXUS"), _Pt((25.0, 0.0)), is_ready=True, is_idle=False)
        nx2.energy = 60.0  # type: ignore[attr-defined]
        tc = _Unit(3, _Id("TWILIGHTCOUNCIL"), _Pt((6.0, 0.0)), is_ready=False, is_idle=True, build_progress=0.50)
        gw = _Unit(4, _Id("GATEWAY"), _Pt((8.0, 0.0)), is_ready=True, is_idle=False)
        bot.structures = [nx1, nx2, tc, gw]
        ctrl.on_start(bot)
        snap = ctrl.build_snapshot(bot)
        mech = RaceMechanicsConfig(
            chrono_target=ChronoTarget.UPGRADES_FIRST,
            chrono_structures=["TWILIGHTCOUNCIL", "NEXUS", "GATEWAY"],
            chrono_reserve_for_priority=True,
            use_warpgate=False,
        )
        # Twilight is at 0.50 progress -> energy < 100 must be held!
        asyncio.run(ctrl._protoss_mechanics(bot, mech, cfg.economy, snap))
        self.assertEqual([a for a in nx1.actions if a[0] == "ability"], [])
        self.assertEqual([a for a in nx2.actions if a[0] == "ability"], [])

        # Once energy >= 100, casts even while Twilight builds.
        nx1.energy = 100.0  # type: ignore[attr-defined]
        asyncio.run(ctrl._protoss_mechanics(bot, mech, cfg.economy, snap))
        self.assertEqual(len([a for a in nx1.actions if a[0] == "ability"]), 1)

        # Once Twilight is ready and busy, Nexus #1 Chronos Twilight while Nexus #2 (<100) holds energy for back-to-back re-Chrono.
        nx1.actions.clear(); nx2.actions.clear()
        nx1.energy = 60.0  # type: ignore[attr-defined]
        nx2.energy = 60.0  # type: ignore[attr-defined]
        tc.is_ready = True
        tc.is_idle = False
        tc.build_progress = 1.0
        asyncio.run(ctrl._protoss_mechanics(bot, mech, cfg.economy, snap))
        t1 = [a[2].tag for a in nx1.actions if a[0] == "ability"]
        t2 = [a[2].tag for a in nx2.actions if a[0] == "ability"]
        self.assertEqual(t1, [tc.tag])
        self.assertEqual(t2, [])

        # When Twilight already has Chrono buff, Nexus #2 holds at 60 energy and spends surplus at 100.
        nx1.actions.clear(); nx2.actions.clear()
        tc.has_buff = lambda _b: True  # type: ignore[attr-defined]
        nx1.energy = 60.0  # type: ignore[attr-defined]
        nx2.energy = 60.0  # type: ignore[attr-defined]
        asyncio.run(ctrl._protoss_mechanics(bot, mech, cfg.economy, snap))
        self.assertEqual([a for a in nx2.actions if a[0] == "ability"], [])
        nx2.energy = 100.0  # type: ignore[attr-defined]
        asyncio.run(ctrl._protoss_mechanics(bot, mech, cfg.economy, snap))
        self.assertEqual([a[2].tag for a in nx2.actions if a[0] == "ability"], [nx2.tag])

    def test_warpgate_when_gates_research(self) -> None:
        from sparring.engine.schema import RaceMechanicsConfig

        cfg = load_strategy(REPO_ROOT / "milestones" / "procedures" / "protoss_blink_timing_opt.yml")
        ctrl = SparringController(cfg, ids=IDS)
        bot = _Bot("PROBE", "NEXUS")
        cyber = _Unit(3, _Id("CYBERNETICSCORE"), _Pt((6.0, 0.0)), is_ready=True, is_idle=True)
        cyber.research = lambda uid: cyber.actions.append(("research", uid))  # type: ignore[attr-defined]
        bot.structures.append(cyber)
        bot.minerals = 100
        bot.vespene = 100
        ctrl.on_start(bot)
        mech = RaceMechanicsConfig(
            chrono_target="none",
            use_warpgate=True,
            warpgate_when=ConditionSpec(has_structures_started=["TWILIGHTCOUNCIL"]),
        )
        snap = ctrl.build_snapshot(bot)
        asyncio.run(ctrl._protoss_mechanics(bot, mech, cfg.economy, snap))
        self.assertEqual(cyber.actions, [])

        bot.structures.append(_Unit(4, _Id("TWILIGHTCOUNCIL"), _Pt((8.0, 0.0)), is_ready=False, build_progress=0.1))
        snap = ctrl.build_snapshot(bot)
        asyncio.run(ctrl._protoss_mechanics(bot, mech, cfg.economy, snap))
        self.assertEqual([a[1].name for a in cyber.actions if a[0] == "research"], ["WARPGATERESEARCH"])

    def test_warpgate_warpin_falls_back_to_home_pylon(self) -> None:
        from sparring.engine.executor import _StepBudget

        cfg = load_strategy(REPO_ROOT / "milestones" / "procedures" / "protoss_blink_timing_opt.yml")
        ctrl = SparringController(cfg, ids=IDS)
        bot = _Bot("PROBE", "NEXUS")
        bot.minerals = 200
        bot.vespene = 100
        bot.supply_left = 10
        home_pylon = _Unit(5, _Id("PYLON"), _Pt((4.0, 0.0)), is_ready=True)
        fwd_pylon = _Unit(6, _Id("PYLON"), _Pt((66.0, 0.0)), is_ready=True)
        cyber = _Unit(7, _Id("CYBERNETICSCORE"), _Pt((6.0, 0.0)), is_ready=True)
        wg = _Unit(8, _Id("WARPGATE"), _Pt((8.0, 0.0)), is_ready=True)
        wg.is_powered = True  # type: ignore[attr-defined]
        wg.abilities = {IDS.ability("WARPGATETRAIN_STALKER")}  # type: ignore[attr-defined]
        wg.warp_in = lambda uid, pos: wg.actions.append(("warp_in", uid, pos))  # type: ignore[attr-defined]
        bot.structures.extend([home_pylon, fwd_pylon, cyber, wg])

        async def _find_placement(_ab: Any, anchor: Any, **_kw: Any) -> Any:
            if anchor.x > 40.0:
                return None  # Forward pylon blocked/unplaceable
            return _Pt((anchor.x + 1.0, anchor.y))

        bot.find_placement = _find_placement  # type: ignore[method-assign]
        ctrl.on_start(bot)
        budget = _StepBudget(minerals=200, vespene=100, supply_left=10.0)
        ok = asyncio.run(ctrl._try_train_unit(bot, "STALKER", budget=budget))
        self.assertTrue(ok)
        warps = [a for a in wg.actions if a[0] == "warp_in"]
        self.assertEqual(len(warps), 1)
        self.assertLess(warps[0][2].x, 20.0)

    def test_resolve_build_anchor_aligns_pre_dispatch_with_pylon(self) -> None:
        from sparring.engine.enums import PlacementMode

        cfg = load_strategy(REPO_ROOT / "milestones" / "procedures" / "protoss_blink_timing_opt.yml")
        ctrl = SparringController(cfg, ids=IDS)
        bot = _Bot("PROBE", "NEXUS")
        pylon = _Unit(5, _Id("PYLON"), _Pt((12.0, 6.0)), is_ready=True)
        bot.structures.append(pylon)
        ctrl.on_start(bot)
        a_cyber = ctrl._resolve_build_anchor(bot, "CYBERNETICSCORE", PlacementMode.RAMP, None)
        a_pylon = ctrl._resolve_build_anchor(bot, "PYLON", PlacementMode.RAMP, None)
        # CYBERNETICSCORE needs_pylon -> anchored near pylon, NOT raw ramp placement.
        self.assertNotAlmostEqual(a_cyber.y, a_pylon.y, places=2)
        self.assertLess(a_cyber.distance_to(pylon.position), 4.0)

    def test_tactical_use_unit_skills_opt_in_and_fallback(self) -> None:
        from sparring.engine.micro import TacticalController
        from sparring.engine.schema import TacticsConfig

        # Default-off preserves legacy a_move behavior.
        t_off = TacticsConfig(micro_style="a_move")
        self.assertFalse(t_off.use_unit_skills)
        tc_off = TacticalController(SparringRace.TERRAN, IDS)
        bot = _Bot("SCV", "COMMANDCENTER")
        marine = _Unit(1, _Id("MARINE"), _Pt((20.0, 0.0)))
        marine.weapon_cooldown = 0.0  # type: ignore[attr-defined]
        marine.ground_range = 5.0  # type: ignore[attr-defined]
        marine.can_attack = True  # type: ignore[attr-defined]
        marine.can_attack_ground = True  # type: ignore[attr-defined]
        marine.can_attack_air = True  # type: ignore[attr-defined]
        marine.radius = 0.375  # type: ignore[attr-defined]
        marine.health = 45.0  # type: ignore[attr-defined]
        marine.health_max = 45.0  # type: ignore[attr-defined]
        marine.shield = 0.0  # type: ignore[attr-defined]
        marine.shield_max = 0.0  # type: ignore[attr-defined]
        marine.has_buff = lambda _b: False  # type: ignore[attr-defined]
        roach = _Unit(2, _Id("ROACH"), _Pt((20.0, 1.0)))
        enemy = _Unit(10, _Id("ZERGLING"), _Pt((23.0, 0.0)))
        enemy.ground_range = 0.1  # type: ignore[attr-defined]
        enemy.radius = 0.375  # type: ignore[attr-defined]
        enemy.can_attack = True  # type: ignore[attr-defined]
        enemy.can_attack_ground = True  # type: ignore[attr-defined]
        enemy.can_attack_air = False  # type: ignore[attr-defined]
        enemy.is_flying = False  # type: ignore[attr-defined]
        enemy.is_structure = False  # type: ignore[attr-defined]
        enemy.health = 35.0  # type: ignore[attr-defined]
        enemy.health_max = 35.0  # type: ignore[attr-defined]
        enemy.shield = 0.0  # type: ignore[attr-defined]
        enemy.shield_max = 0.0  # type: ignore[attr-defined]
        bot.enemy_units = [enemy]
        bot.enemy_structures = []
        tc_off._command_army(bot, [marine, roach], t_off, enemy.position, marine.position)
        self.assertIsNone(tc_off._micro_controller)
        self.assertEqual(marine.actions[0][0], "attack")
        self.assertEqual(marine.actions[0][1], enemy.position)

        # Opt-in dispatches MARINE to MicroController and falls back ROACH to legacy loop.
        marine.actions.clear()
        roach.actions.clear()
        t_on = TacticsConfig(micro_style="a_move", use_unit_skills=True)
        tc_on = TacticalController(SparringRace.TERRAN, IDS)
        tc_on._command_army(bot, [marine, roach], t_on, enemy.position, marine.position)
        self.assertIsNotNone(tc_on._micro_controller)
        self.assertEqual(marine.actions[0][0], "attack")
        self.assertIs(marine.actions[0][1], enemy)
        self.assertEqual(roach.actions[0][0], "attack")
        self.assertEqual(roach.actions[0][1], enemy.position)


if __name__ == "__main__":
    unittest.main()
