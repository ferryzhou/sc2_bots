"""Pure-Python unit tests for the race-agnostic ``milestones/`` package."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from milestones import (
    MilestoneBenchmarkSpec,
    MilestoneRequirement,
    MilestoneTracker,
    list_milestone_specs,
    load_milestone_spec,
)
from milestones.benchmark import main as bench_main
from sparring.engine.loader import load_strategy


class _Id:
    def __init__(self, name: str) -> None:
        self.name = name

    def __hash__(self) -> int:
        return hash(self.name)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _Id) and self.name == other.name


class _Pt:
    def __init__(self, x: float, y: float) -> None:
        self.x = float(x)
        self.y = float(y)


@dataclass
class _Obj:
    tag: int
    type_id: _Id
    position: _Pt
    is_ready: bool = True
    is_idle: bool = False
    build_progress: float = 1.0


@dataclass
class _MockBot:
    start_location: _Pt = field(default_factory=lambda: _Pt(0.0, 0.0))
    enemy_start_locations: list[_Pt] = field(default_factory=lambda: [_Pt(100.0, 0.0)])
    time: float = 0.0
    minerals: int = 50
    vespene: int = 0
    supply_left: float = 3.0
    supply_cap: float = 14.0
    supply_workers: int = 12
    units: list[_Obj] = field(default_factory=list)
    structures: list[_Obj] = field(default_factory=list)
    townhalls: list[_Obj] = field(default_factory=list)
    workers: list[_Obj] = field(default_factory=list)
    larva: list[_Obj] = field(default_factory=list)
    pending_counts: dict[_Id, int] = field(default_factory=dict)
    state: Any = field(default_factory=lambda: SimpleNamespace(upgrades=set(), score=None))


class TestMilestones(unittest.TestCase):
    def test_all_builtin_configs_load_and_reference_valid_strategies(self) -> None:
        names = list_milestone_specs()
        self.assertEqual(
            names,
            [
                "protoss_blink_timing",
                "protoss_proxy_4gate",
                "terran_2base_bio_stim",
                "zerg_12pool_rush",
                "zerg_12pool_speedling",
            ],
        )
        for nm in names:
            spec = load_milestone_spec(nm)
            strat = load_strategy(spec.default_strategy)
            self.assertEqual(strat.race.value, spec.race)
            roundtrip = MilestoneBenchmarkSpec.from_dict(spec.to_dict())
            self.assertEqual(roundtrip.name, spec.name)
            self.assertEqual(roundtrip.m1.units, spec.m1.units)

    def test_all_procedures_load_and_match_race(self) -> None:
        proc_dir = REPO_ROOT / "milestones" / "procedures"
        for nm in list_milestone_specs():
            spec = load_milestone_spec(nm)
            proc_path = proc_dir / f"{nm}_opt.yml"
            self.assertTrue(proc_path.exists(), f"Missing procedure config: {proc_path}")
            strat = load_strategy(proc_path)
            self.assertEqual(strat.race.value, spec.race)
            self.assertTrue(strat.economy.reserve_resources)
            self.assertTrue(strat.economy.pre_dispatch_builders)

    def test_tracker_m0_built_arrive_slack_and_sustain(self) -> None:
        spec = MilestoneBenchmarkSpec(
            name="test_zerg_speed",
            race="zerg",
            default_strategy="mimic_12poolbot",
            sustain_window_s=60.0,
            m0=MilestoneRequirement(name="pool_ready", structures={"SPAWNINGPOOL": 1}, require_staging=False),
            m1=MilestoneRequirement(
                name="speedlings",
                structures={"SPAWNINGPOOL": 1},
                upgrades=["ZERGLINGMOVEMENTSPEED"],
                units={"ZERGLING": 2},
                staging_progress=0.70,
                require_staging=True,
            ),
        )
        tracker = MilestoneTracker(spec)
        hatch = _Obj(1, _Id("HATCHERY"), _Pt(0, 0))
        bot = _MockBot(townhalls=[hatch], structures=[hatch], minerals=200)
        tracker.on_start(bot)

        # t=10: Pool affordable (200m), not started yet.
        bot.time = 10.0
        tracker.step(bot)

        # t=15: Pool starts (builder delay = 5.0s). Supply blocked from t=15..20.
        pool = _Obj(2, _Id("SPAWNINGPOOL"), _Pt(3, 0), is_ready=False, build_progress=0.1)
        bot.time = 15.0
        bot.structures.append(pool)
        bot.minerals = 100
        bot.supply_left = 0.0
        tracker.step(bot)

        # t=20: Pool ready (M0 reached), supply unblocked, 2 lings at home.
        pool.is_ready = True
        pool.build_progress = 1.0
        l1 = _Obj(10, _Id("ZERGLING"), _Pt(10, 0))
        l2 = _Obj(11, _Id("ZERGLING"), _Pt(10, 0))
        bot.time = 20.0
        bot.supply_left = 4.0
        bot.units = [l1, l2]
        tracker.step(bot)
        self.assertEqual(tracker.t_m0_s, 20.0)
        self.assertIsNone(tracker.t_built_s)

        # t=30: Speed finishes -> M1 built, not staged yet.
        bot.time = 30.0
        bot.state.upgrades.add(_Id("ZERGLINGMOVEMENTSPEED"))
        tracker.step(bot)
        self.assertEqual(tracker.t_built_s, 30.0)
        self.assertIsNone(tracker.t_arrive_s)

        # t=42: Lings reach staging (x=75 -> progress=0.75). march_gap=12s.
        l1.position = _Pt(75, 0)
        l2.position = _Pt(72, 0)
        bot.time = 42.0
        tracker.step(bot)
        self.assertEqual(tracker.t_arrive_s, 42.0)

        # t=72 (30s after arrive): l1 dies, 2 new lings spawn (1.0 supply total).
        l3 = _Obj(12, _Id("ZERGLING"), _Pt(0, 0))
        l4 = _Obj(13, _Id("ZERGLING"), _Pt(0, 0))
        bot.time = 72.0
        bot.units = [l2, l3, l4]
        tracker.step(bot)
        self.assertFalse(tracker.should_stop(bot))

        # t=102 (60s after arrive): 2 more new lings spawn (total 4 new lings = 2.0 supply).
        l5 = _Obj(14, _Id("ZERGLING"), _Pt(0, 0))
        l6 = _Obj(15, _Id("ZERGLING"), _Pt(0, 0))
        bot.time = 102.0
        bot.units = [l2, l3, l4, l5, l6]
        tracker.step(bot)
        self.assertTrue(tracker.should_stop(bot))

        rep = tracker.build_report()
        self.assertTrue(rep.reached_m0)
        self.assertTrue(rep.reached_m1_built)
        self.assertTrue(rep.reached_m1_arrive)
        self.assertEqual(rep.waste.march_gap_s, 12.0)
        self.assertEqual(rep.bottleneck_track, "STAGING")
        self.assertAlmostEqual(rep.waste.supply_block_s, 5.0, places=2)
        pool_delay = next(b for b in rep.waste.builder_delays if b.structure == "SPAWNINGPOOL")
        self.assertAlmostEqual(pool_delay.delay_s or 0.0, 5.0, places=2)
        self.assertAlmostEqual(rep.sustain_60s_supply, 2.0, places=2)
        self.assertAlmostEqual(rep.sustain_60s_rate, 2.0, places=2)
        self.assertEqual(rep.sustain_units, {"ZERGLING": 4})

    def test_structure_equivalences_and_idle_prod_tracking(self) -> None:
        # Protoss: WARPGATE counts as GATEWAY; idle non-warpgate prod adds idle_prod_s.
        p_spec = MilestoneBenchmarkSpec(
            name="eq_p",
            race="protoss",
            default_strategy="protoss_proxy_4gate",
            m1=MilestoneRequirement(name="g", structures={"GATEWAY": 2}, require_staging=False),
        )
        pt = MilestoneTracker(p_spec)
        pbot = _MockBot(
            structures=[
                _Obj(1, _Id("PYLON"), _Pt(0, 0)),
                _Obj(2, _Id("WARPGATE"), _Pt(2, 0), is_idle=True),
                _Obj(3, _Id("GATEWAY"), _Pt(4, 0), is_idle=True),
            ]
        )
        pt.on_start(pbot)
        pbot.time = 10.0
        pt.step(pbot)
        prep = pt.build_report()
        self.assertTrue(prep.reached_m1_built)
        # Only non-WarpGate GATEWAY is counted as idle_prod_s (1 * 10s = 10s).
        self.assertAlmostEqual(prep.waste.idle_prod_s, 10.0, places=2)

        # Terran: ORBITALCOMMAND counts as COMMANDCENTER base.
        t_spec = MilestoneBenchmarkSpec(
            name="eq_t",
            race="terran",
            default_strategy="terran_2base_bio_stim",
            m1=MilestoneRequirement(name="b", min_bases=2, require_staging=False),
        )
        tt = MilestoneTracker(t_spec)
        tbot = _MockBot(
            structures=[
                _Obj(1, _Id("ORBITALCOMMAND"), _Pt(0, 0)),
                _Obj(2, _Id("COMMANDCENTER"), _Pt(20, 0)),
            ],
            townhalls=[],
        )
        tt.on_start(tbot)
        tbot.time = 5.0
        tt.step(tbot)
        self.assertTrue(tt.build_report().reached_m1_built)

        # Zerg: LAIR counts as HATCHERY; >=3 nearby larva triggers idle_prod_s.
        z_spec = MilestoneBenchmarkSpec(
            name="eq_z",
            race="zerg",
            default_strategy="zerg_12pool_rush",
            m1=MilestoneRequirement(name="h", structures={"HATCHERY": 1}, require_staging=False),
        )
        zt = MilestoneTracker(z_spec)
        lair = _Obj(1, _Id("LAIR"), _Pt(0, 0))
        zbot = _MockBot(
            structures=[lair],
            townhalls=[lair],
            larva=[
                _Obj(10, _Id("LARVA"), _Pt(1, 0)),
                _Obj(11, _Id("LARVA"), _Pt(2, 0)),
                _Obj(12, _Id("LARVA"), _Pt(3, 0)),
            ],
        )
        zt.on_start(zbot)
        zbot.time = 8.0
        zt.step(zbot)
        zrep = zt.build_report()
        self.assertTrue(zrep.reached_m1_built)
        self.assertAlmostEqual(zrep.waste.idle_prod_s, 8.0, places=2)

    def test_cli_list_and_compare_without_sc2(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = bench_main(["--list"])
        self.assertEqual(rc, 0)
        self.assertIn("zerg_12pool_rush", buf.getvalue())

        base_spec = load_milestone_spec("zerg_12pool_rush")
        t1 = MilestoneTracker(base_spec)
        t1.on_start(_MockBot())
        t1.t_built_s = 120.0
        t1.t_arrive_s = 140.0
        t1._waste_time_s = 140.0
        t1._mineral_float_int = 14000.0
        r_before = t1.build_report()

        t2 = MilestoneTracker(base_spec)
        t2.on_start(_MockBot())
        t2.t_built_s = 110.0
        t2.t_arrive_s = 125.0
        t2._waste_time_s = 125.0
        t2._mineral_float_int = 8000.0
        r_after = t2.build_report()

        with tempfile.TemporaryDirectory() as td:
            p_b = Path(td) / "before.json"
            p_a = Path(td) / "after.json"
            p_b.write_text(json.dumps([r_before.to_dict()]), encoding="utf-8")
            p_a.write_text(json.dumps([r_after.to_dict()]), encoding="utf-8")
            out = io.StringIO()
            with redirect_stdout(out):
                rc2 = bench_main(["--compare", str(p_b), str(p_a)])
        self.assertEqual(rc2, 0)
        text = out.getvalue()
        self.assertIn("zerg_12pool_rush", text)
        self.assertIn("-15.0s", text)
        self.assertIn("-10.0s", text)

    def test_tracker_excludes_mule_and_interceptor_from_combat_and_sustain(self) -> None:
        spec = MilestoneBenchmarkSpec(
            name="terran_non_combat_filter",
            race="terran",
            default_strategy="terran_2base_bio_stim",
            sustain_window_s=60.0,
            m1=MilestoneRequirement(name="marines", units={"MARINE": 1}, require_staging=False),
        )
        tracker = MilestoneTracker(spec)
        cc = _Obj(1, _Id("ORBITALCOMMAND"), _Pt(0, 0))
        m1 = _Obj(10, _Id("MARINE"), _Pt(10, 0))
        bot = _MockBot(townhalls=[cc], structures=[cc], units=[m1])
        tracker.on_start(bot)

        bot.time = 10.0
        tracker.step(bot)
        self.assertEqual(tracker.t_arrive_s, 10.0)

        # Add a second Marine plus MULE, INTERCEPTOR, and creep tumor during Sustain60s.
        bot.time = 40.0
        bot.units = [
            m1,
            _Obj(11, _Id("MARINE"), _Pt(10, 0)),
            _Obj(20, _Id("MULE"), _Pt(2, 0)),
            _Obj(21, _Id("INTERCEPTOR"), _Pt(3, 0)),
            _Obj(22, _Id("CREEPTUMOR"), _Pt(4, 0)),
        ]
        tracker.step(bot)
        rep = tracker.build_report()
        self.assertEqual(rep.sustain_units, {"MARINE": 1})
        self.assertAlmostEqual(rep.sustain_60s_supply, 1.0, places=2)


if __name__ == "__main__":
    unittest.main()
