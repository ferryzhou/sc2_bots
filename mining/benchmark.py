"""Standalone headless SC2 benchmark and parameter-sweep harness for ``mining/``.

Zero top-level ``sc2`` or ``ares`` imports: ``python3 -m mining.benchmark --help``
works anywhere. SC2 runs live inside ``run_game`` when invoked with ``$HOME/venv/bin/python``.
"""

from __future__ import annotations

import argparse
import itertools
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from .config import (
    SPEED_MINING_CONFIG,
    SPLIT_ONLY_CONFIG,
    VANILLA_CONFIG,
    MiningConfig,
)
from .controller import MiningController


def _make_bench_bot_class() -> type:
    from sc2.bot_ai import BotAI
    from sc2.ids.unit_typeid import UnitTypeId

    class _MiningBenchBot(BotAI):
        def __init__(
            self,
            cfg: MiningConfig,
            *,
            game_step: int = 2,
            scenario: str = "fixed12",
            duration_s: float = 180.0,
        ) -> None:
            super().__init__()
            self.mining_cfg = cfg
            self.miner = MiningController(cfg)
            self.target_game_step = int(game_step)
            self.scenario = scenario
            self.duration_s = float(duration_s)
            self.checkpoints: dict[str, dict[str, Any]] = {}
            self._next_cps = [60, 120, int(round(duration_s))]
            self._next_cps = sorted(set(c for c in self._next_cps if c <= int(round(duration_s))))

        async def on_start(self) -> None:
            self.client.game_step = self.target_game_step
            self.miner.on_start(self)

        def _record_checkpoint(self, cp_s: int) -> None:
            sd = getattr(getattr(self, "state", None), "score", None)
            collected = float(getattr(sd, "collected_minerals", 0.0)) if sd else 0.0
            rate = float(getattr(sd, "collection_rate_minerals", 0.0)) if sd else 0.0
            idle_t = float(getattr(sd, "idle_worker_time", 0.0)) if sd else 0.0
            self.checkpoints[str(cp_s)] = {
                "time_s": round(self.time, 2),
                "workers": int(self.supply_workers),
                "collected_minerals": round(collected, 1),
                "collection_rate_minerals": round(rate, 1),
                "idle_worker_time": round(idle_t, 2),
                "minerals": int(self.minerals),
                "mineral_boosts": self.miner.metrics.mineral_boosts,
                "return_boosts": self.miner.metrics.return_boosts,
                "idle_recoveries": self.miner.metrics.idle_recoveries,
            }

        async def _ramp_1base(self) -> None:
            if not self.townhalls:
                return
            th = self.townhalls.first
            # Supply
            if self.supply_left <= 3 and self.supply_cap < 200:
                if self.race.name == "Protoss" and self.already_pending(UnitTypeId.PYLON) == 0 and self.can_afford(UnitTypeId.PYLON):
                    await self.build(UnitTypeId.PYLON, near=th.position.towards(self.game_info.map_center, 5))
                elif self.race.name == "Terran" and self.already_pending(UnitTypeId.SUPPLYDEPOT) == 0 and self.can_afford(UnitTypeId.SUPPLYDEPOT):
                    await self.build(UnitTypeId.SUPPLYDEPOT, near=th.position.towards(self.game_info.map_center, 5))
                elif self.race.name == "Zerg" and self.already_pending(UnitTypeId.OVERLORD) == 0 and self.larva and self.can_afford(UnitTypeId.OVERLORD):
                    self.larva.first.train(UnitTypeId.OVERLORD)
            # Workers up to 22
            w_type = {
                "Protoss": UnitTypeId.PROBE,
                "Terran": UnitTypeId.SCV,
                "Zerg": UnitTypeId.DRONE,
            }[self.race.name]
            total_w = self.supply_workers + self.already_pending(w_type)
            if total_w < 22 and self.can_afford(w_type):
                if self.race.name == "Zerg":
                    if self.larva:
                        self.larva.first.train(w_type)
                elif th.is_ready and th.is_idle:
                    th.train(w_type)

        async def on_step(self, iteration: int) -> None:
            if self.scenario == "ramp1base":
                await self._ramp_1base()
            self.miner.step(self, iteration=iteration)

            while self._next_cps and self.time >= self._next_cps[0]:
                cp = self._next_cps.pop(0)
                self._record_checkpoint(cp)

            if self.time >= self.duration_s:
                final_key = str(int(round(self.duration_s)))
                if final_key not in self.checkpoints:
                    self._record_checkpoint(int(round(self.duration_s)))
                await self.client.leave()

    return _MiningBenchBot


def run_one(
    name: str,
    cfg: MiningConfig,
    *,
    game_step: int,
    scenario: str,
    race_name: str,
    map_name: str,
    duration_s: float,
) -> dict[str, Any]:
    from loguru import logger
    from sc2 import maps
    from sc2.data import Difficulty, Race
    from sc2.main import run_game
    from sc2.player import Bot, Computer

    logger.disable("sc2")
    bench_cls = _make_bench_bot_class()
    race = Race[race_name.capitalize()]
    bot = bench_cls(cfg, game_step=game_step, scenario=scenario, duration_s=duration_s)
    t0 = time.time()
    run_game(
        maps.get(map_name),
        [Bot(race, bot), Computer(Race.Protoss, Difficulty.Easy)],
        realtime=False,
        disable_fog=False,
    )
    wall_s = round(time.time() - t0, 1)
    end_key = str(int(round(duration_s)))
    end_cp = bot.checkpoints.get(end_key) or (list(bot.checkpoints.values())[-1] if bot.checkpoints else {})
    return {
        "name": name,
        "race": race_name,
        "scenario": scenario,
        "map": map_name,
        "game_step": game_step,
        "duration_s": duration_s,
        "wall_s": wall_s,
        "config": cfg.to_dict(),
        "checkpoints": bot.checkpoints,
        "final_collected": end_cp.get("collected_minerals", 0.0),
        "final_rate": end_cp.get("collection_rate_minerals", 0.0),
        "final_idle_time": end_cp.get("idle_worker_time", 0.0),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python3 -m mining.benchmark",
        description="Benchmark and sweep SC2 worker mining configs headlessly.",
    )
    ap.add_argument("--mode", choices=("compare", "sweep"), default="compare")
    ap.add_argument("--scenario", choices=("fixed12", "ramp1base"), default="fixed12")
    ap.add_argument("--race", choices=("protoss", "terran", "zerg"), default="protoss")
    ap.add_argument("--map", default="PylonAIE_v4")
    ap.add_argument("--duration", type=float, default=180.0)
    ap.add_argument("--json-out", default=None)
    args = ap.parse_args(argv)

    os.environ.setdefault("SC2PATH", os.path.expanduser("~/StarCraftII"))
    results: list[dict[str, Any]] = []

    if args.mode == "compare":
        runs = [
            ("vanilla@step8", VANILLA_CONFIG, 8),
            ("split_only@step8", SPLIT_ONLY_CONFIG, 8),
            ("speed_mining@step8", SPEED_MINING_CONFIG, 8),
            ("speed_mining@step4", SPEED_MINING_CONFIG, 4),
            ("speed_mining@step2", SPEED_MINING_CONFIG, 2),
        ]
        print(f"=== Mining Benchmark: mode=compare scenario={args.scenario} race={args.race} map={args.map} dur={args.duration:.0f}s ===")
        base_col = None
        for name, cfg, gs in runs:
            rec = run_one(name, cfg, game_step=gs, scenario=args.scenario, race_name=args.race, map_name=args.map, duration_s=args.duration)
            results.append(rec)
            if base_col is None:
                base_col = max(1.0, rec["final_collected"])
            pct = 100.0 * (rec["final_collected"] - base_col) / base_col
            print(
                f"  {name:20s} | collected={rec['final_collected']:6.0f} ({pct:+5.1f}%) "
                f"| rate={rec['final_rate']:5.0f} | idle={rec['final_idle_time']:5.2f}s | wall={rec['wall_s']:4.1f}s",
                flush=True,
            )
    else:
        factors = [1.04, 1.08, 1.14]
        offsets = [0.05, 0.10, 0.18]
        legs = [True, False]
        combos = list(itertools.product(factors, offsets, legs))
        print(f"=== Mining Sweep ({len(combos)} configs): scenario={args.scenario} race={args.race} map={args.map} step=2 dur={args.duration:.0f}s ===")
        for idx, (fac, off, use_leg) in enumerate(combos, start=1):
            cfg = MiningConfig(
                enabled=True,
                initial_split=True,
                speed_mining=True,
                vespene_boost=True,
                townhall_return_factor=fac,
                mineral_target_offset=off,
                use_footprint_leg=use_leg,
            )
            name = f"f={fac:.2f}_o={off:.2f}_leg={int(use_leg)}"
            rec = run_one(name, cfg, game_step=2, scenario=args.scenario, race_name=args.race, map_name=args.map, duration_s=args.duration)
            results.append(rec)
            print(
                f"  [{idx:2d}/{len(combos)}] {name:20s} | collected={rec['final_collected']:6.0f} "
                f"| rate={rec['final_rate']:5.0f} | idle={rec['final_idle_time']:5.2f}s | wall={rec['wall_s']:4.1f}s",
                flush=True,
            )
        results.sort(key=lambda r: (-r["final_collected"], r["final_idle_time"]))
        print("\nTop 5 configs:")
        for r in results[:5]:
            print(f"  {r['name']:20s}: collected={r['final_collected']:.0f} rate={r['final_rate']:.0f} idle={r['final_idle_time']:.2f}s")

    if args.json_out:
        out_p = Path(args.json_out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
        print(f"Wrote JSON: {out_p}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
