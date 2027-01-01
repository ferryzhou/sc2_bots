"""Pure-Python unit tests for the standalone mining library (zero sc2/ares imports)."""

from __future__ import annotations

import math
import sys
import unittest
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from mining import (
    MiningConfig,
    MiningController,
    ResourceAssigner,
    circle_intersections,
    compute_mineral_targets,
    effective_workers_per_gas,
    footprint_mining_leg,
    leg_blocked,
)


class _Pt:
    def __init__(self, coords: tuple[float, float]) -> None:
        self.x = float(coords[0])
        self.y = float(coords[1])

    def __repr__(self) -> str:
        return f"_Pt({self.x:.2f}, {self.y:.2f})"


@dataclass
class _Obj:
    tag: int
    position: _Pt
    is_ready: bool = True
    build_progress: float = 1.0
    vespene_contents: float = 2000.0
    is_idle: bool = False
    is_gathering: bool = True
    is_moving: bool = False
    is_returning: bool = False
    is_carrying_resource: bool = False
    is_carrying_minerals: bool = False
    is_carrying_vespene: bool = False
    is_constructing_scv: bool = False
    is_attacking: bool = False
    order_target: int | None = None
    orders: list[Any] = field(default_factory=list)
    actions: list[tuple[Any, ...]] = field(default_factory=list)

    def move(self, pos: Any) -> None:
        self.actions.append(("move", pos))

    def smart(self, target: Any, queue: bool = False) -> None:
        self.actions.append(("smart", target.tag, queue))

    def gather(self, target: Any) -> None:
        self.actions.append(("gather", target.tag))

    def return_resource(self, target: Any = None) -> None:
        self.actions.append(("return", target.tag if target else None))


class _Bot:
    def __init__(
        self,
        workers: list[_Obj],
        townhalls: list[_Obj],
        minerals: list[_Obj],
        gas_buildings: list[_Obj] | None = None,
        vespene: int = 0,
        game_step: int = 2,
    ) -> None:
        self.workers = workers
        self.townhalls = townhalls
        self.mineral_field = minerals
        self.gas_buildings = gas_buildings or []
        self.vespene = vespene
        self.start_location = townhalls[0].position
        self.expansion_locations_list = [t.position for t in townhalls]
        self.client = SimpleNamespace(game_step=game_step)


def _standard_base_minerals(th_xy: tuple[float, float] = (30.0, 30.0), start_tag: int = 100) -> list[_Obj]:
    # 4 close patches (dist ~5.5) and 4 slightly farther patches (dist ~7.0).
    offsets = [
        (-5.5, -1.0), (-5.5, 1.0), (-5.2, -3.0), (-5.2, 3.0),
        (-7.0, -2.0), (-7.0, 2.0), (-6.8, -4.0), (-6.8, 4.0),
    ]
    return [
        _Obj(tag=start_tag + i, position=_Pt((th_xy[0] + dx, th_xy[1] + dy)))
        for i, (dx, dy) in enumerate(offsets)
    ]


class TestMiningLibrary(unittest.TestCase):
    def test_footprint_mining_leg_and_blocked_fallback(self) -> None:
        th = (30.0, 30.0)
        mf = (24.5, 30.0)
        m_end, th_end = footprint_mining_leg(mf, th, worker_radius=0.375, offset=0.10)
        self.assertGreater(m_end[0], mf[0] + 1.0)
        self.assertLess(th_end[0], th[0] - 2.5)
        self.assertAlmostEqual(m_end[1], 30.0, places=3)
        self.assertFalse(leg_blocked(m_end, th_end, []))
        self.assertTrue(leg_blocked(m_end, th_end, [(26.5, 30.0)]))

    def test_circle_intersection_avoids_adjacent_patch(self) -> None:
        pts = circle_intersections(0.0, 0.0, 1.35, 1.8, 0.0, 1.35)
        self.assertEqual(len(pts), 2)
        self.assertAlmostEqual(pts[0][0], 0.9, places=4)
        self.assertGreater(abs(pts[0][1]), 0.5)
        # Disjoint circles return empty list.
        self.assertEqual(circle_intersections(0.0, 0.0, 1.0, 10.0, 0.0, 1.0), [])

        # Adjacent patches shift target cleanly toward townhall side without NaN.
        th = _Obj(tag=1, position=_Pt((30.0, 30.0)))
        m1 = _Obj(tag=10, position=_Pt((24.0, 29.3)))
        m2 = _Obj(tag=11, position=_Pt((24.0, 30.7)))
        targets = compute_mineral_targets([m1, m2], [th.position], MiningConfig(use_footprint_leg=False))
        self.assertIn(10, targets)
        self.assertIn(11, targets)
        for t in targets.values():
            self.assertFalse(math.isnan(t[0]) or math.isnan(t[1]))
            self.assertGreater(t[0], 24.0)

    def test_initial_12_worker_split_pairs_closest_4_patches(self) -> None:
        th = _Obj(tag=1, position=_Pt((30.0, 30.0)))
        minerals = _standard_base_minerals()
        workers = [_Obj(tag=10 + i, position=_Pt((28.0, 28.0 + i * 0.3))) for i in range(12)]
        assigner = ResourceAssigner()
        split = assigner.initial_split(workers, minerals, th)
        self.assertEqual(len(split), 12)
        # Closest 4 patches (tags 100..103) get 2 workers; farther 4 (104..107) get 1 each.
        for tag in range(100, 104):
            self.assertEqual(len(assigner.mineral_to_workers[tag]), 2)
        for tag in range(104, 108):
            self.assertEqual(len(assigner.mineral_to_workers[tag]), 1)

    def test_gas_saturation_and_vespene_cap_ramp_down(self) -> None:
        self.assertEqual(effective_workers_per_gas(3, 0, 100), 3)
        self.assertEqual(effective_workers_per_gas(3, 91, 100), 3)
        self.assertEqual(effective_workers_per_gas(3, 92, 100), 2)
        self.assertEqual(effective_workers_per_gas(3, 96, 100), 1)
        self.assertEqual(effective_workers_per_gas(3, 100, 100), 0)

        th = _Obj(tag=1, position=_Pt((30.0, 30.0)))
        minerals = _standard_base_minerals()
        gas = _Obj(tag=50, position=_Pt((30.0, 24.0)))
        workers = [_Obj(tag=10 + i, position=_Pt((29.0, 29.0))) for i in range(12)]
        cfg = MiningConfig(workers_per_gas=3, keep_min_mineral_workers=6)
        assigner = ResourceAssigner()

        assigner.sync_and_balance(workers, [th], minerals, [gas], cfg, current_vespene=0, vespene_cap=100)
        self.assertEqual(len(assigner.gas_to_workers[50]), 3)
        self.assertEqual(len(assigner.worker_to_mineral), 9)

        assigner.sync_and_balance(workers, [th], minerals, [gas], cfg, current_vespene=92, vespene_cap=100)
        self.assertEqual(len(assigner.gas_to_workers[50]), 2)
        self.assertEqual(len(assigner.worker_to_mineral), 10)

        assigner.sync_and_balance(workers, [th], minerals, [gas], cfg, current_vespene=96, vespene_cap=100)
        self.assertEqual(len(assigner.gas_to_workers[50]), 1)

        assigner.sync_and_balance(workers, [th], minerals, [gas], cfg, current_vespene=100, vespene_cap=100)
        self.assertEqual(len(assigner.gas_to_workers.get(50, set())), 0)
        self.assertEqual(len(assigner.worker_to_mineral), 12)

    def test_multi_base_rebalance_and_depleted_patch_reassignment(self) -> None:
        th1 = _Obj(tag=1, position=_Pt((30.0, 30.0)))
        th2 = _Obj(tag=2, position=_Pt((60.0, 30.0)), build_progress=0.90)
        m1 = _standard_base_minerals((30.0, 30.0), start_tag=100)
        m2 = _standard_base_minerals((60.0, 30.0), start_tag=200)
        workers = [_Obj(tag=10 + i, position=_Pt((28.0, 29.0))) for i in range(18)]
        assigner = ResourceAssigner()
        cfg = MiningConfig(max_workers_per_patch=2)

        # Fill base 1 (16 ideal + 2 overflow = 18 workers on base 1).
        assigner.sync_and_balance(workers, [th1], m1, [], cfg)
        self.assertEqual(len(assigner.worker_to_mineral), 18)
        self.assertTrue(any(len(s) > 2 for s in assigner.mineral_to_workers.values()))

        # Natural reaches 90% -> force rebalance moves overflow workers to base 2.
        moved = assigner.sync_and_balance(workers, [th1, th2], m1 + m2, [], cfg, force_rebalance=True)
        self.assertGreaterEqual(moved, 2)
        self.assertTrue(all(len(s) <= 2 for s in assigner.mineral_to_workers.values()))

        # Deplete a patch at base 1 -> orphaned workers automatically reassign.
        remaining_minerals = [m for m in m1 + m2 if m.tag != 100]
        assigner.sync_and_balance(workers, [th1, th2], remaining_minerals, [], cfg)
        self.assertNotIn(100, assigner.mineral_to_workers)
        self.assertEqual(len(assigner.worker_to_mineral), 18)

    def test_speed_mining_triggers_move_plus_queued_smart_in_window(self) -> None:
        th = _Obj(tag=1, position=_Pt((30.0, 30.0)))
        mf = _Obj(tag=100, position=_Pt((24.5, 30.0)))
        m_end, _ = footprint_mining_leg((24.5, 30.0), (30.0, 30.0))
        # Worker 1.2 tiles away from mineral target (inside [0.75, 2.00] window).
        w_gather = _Obj(tag=10, position=_Pt((m_end[0] + 1.2, m_end[1])), is_gathering=True, order_target=100)
        # Worker returning resource, 1.2 tiles away from return point.
        ret_x = 30.0 - 2.75 * 1.08
        w_ret = _Obj(tag=11, position=_Pt((ret_x - 1.2, 30.0)), is_returning=True, is_carrying_resource=True)
        bot = _Bot([w_gather, w_ret], [th], [mf])

        ctrl = MiningController(MiningConfig(initial_split=False, speed_mining=True))
        m = ctrl.step(bot, iteration=1)

        self.assertEqual(m.mineral_boosts, 1)
        self.assertEqual(m.return_boosts, 1)
        self.assertEqual(w_gather.actions[0][0], "move")
        self.assertEqual(w_gather.actions[1], ("smart", 100, True))
        self.assertEqual(w_ret.actions[0][0], "move")
        self.assertEqual(w_ret.actions[1], ("smart", 1, True))

    def test_non_interference_skips_excluded_builders_and_distant_scouts(self) -> None:
        th = _Obj(tag=1, position=_Pt((30.0, 30.0)))
        minerals = _standard_base_minerals()
        w_proxy = _Obj(tag=10, position=_Pt((50.0, 50.0)), is_idle=True)
        w_builder = _Obj(
            tag=11,
            position=_Pt((32.0, 32.0)),
            orders=[SimpleNamespace(ability=SimpleNamespace(name="PROTOSSBUILD_PYLON"), target=_Pt((33.0, 33.0)))],
        )
        w_scout = _Obj(
            tag=12,
            position=_Pt((40.0, 40.0)),
            orders=[SimpleNamespace(ability=SimpleNamespace(name="MOVE_MOVE"), target=_Pt((120.0, 120.0)))],
        )
        w_miner = _Obj(tag=13, position=_Pt((27.0, 30.0)), is_idle=True)
        bot = _Bot([w_proxy, w_builder, w_scout, w_miner], [th], minerals)

        ctrl = MiningController(MiningConfig(initial_split=False))
        ctrl.step(bot, excluded_tags={10}, iteration=1)

        self.assertEqual(w_proxy.actions, [])
        self.assertEqual(w_builder.actions, [])
        self.assertEqual(w_scout.actions, [])
        self.assertGreater(len(w_miner.actions), 0)

    def test_config_roundtrip(self) -> None:
        cfg = MiningConfig(townhall_return_factor=1.14, mineral_target_offset=0.18, use_footprint_leg=False)
        reloaded = MiningConfig.from_dict(cfg.to_dict())
        self.assertEqual(reloaded, cfg)


if __name__ == "__main__":
    unittest.main()
