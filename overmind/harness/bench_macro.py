"""Tier 2 Scripted-Policy SC2 Macro Benchmark (decoupled from MacroPolicy NN).

Runs `ZergMacroExecutor` directly against a passive `VeryEasy` Terran AI under
a fixed, known-feasible GM-style `MacroDecision` schedule. Measures pure
execution milestones without any neural-network variance:
  - 2nd Hatchery, 3rd Hatchery, Lair, Roach Warren, Hydralisk Den INIT times
  - Hydra Den starvation lag (t_hd_init - t_lair_ready_and_hydra_requested)
  - Workers @ 5:00 and 6:00, Roach/Hydra counts @ 8:00
  - 200-supply max-out clock, supply-blocked seconds, floating bank, mix L1

Usage:
    /home/antigravity/venv312/bin/python -m overmind.harness.bench_macro --map PylonAIE_v4
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

from ares import AresBot
from sc2 import maps
from sc2.data import Difficulty, Race
from sc2.ids.unit_typeid import UnitTypeId
from sc2.main import run_game
from sc2.player import Bot, Computer

from overmind.bot.macro import ZergMacroExecutor
from overmind.bot.policy import MacroDecision
from overmind.bot.rl_schema import Posture, TechTarget

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def scripted_roach_hydra_schedule(t: float) -> MacroDecision:
    """Deterministic GM-like 3-base -> 4-base Roach/Hydra max-out schedule."""
    if t < 135.0:
        return MacroDecision(
            posture=Posture.MACRO_EXPAND,
            tech_target=TechTarget.ECONOMY_QUEEN,
            drone_ratio=0.95,
            target_bases=2,
            target_gas=1,
            unit_mix=(0.90, 0.10, 0.0, 0.0),
        )
    if t < 180.0:
        return MacroDecision(
            posture=Posture.MACRO_EXPAND,
            tech_target=TechTarget.ECONOMY_QUEEN,
            drone_ratio=0.92,
            target_bases=3,
            target_gas=2,
            unit_mix=(0.80, 0.20, 0.0, 0.0),
        )
    if t < 270.0:
        return MacroDecision(
            posture=Posture.MACRO_EXPAND,
            tech_target=TechTarget.ROACH_RAVAGER,
            drone_ratio=0.85,
            target_bases=3,
            target_gas=4,
            unit_mix=(0.25, 0.75, 0.0, 0.0),
        )
    if t < 330.0:
        return MacroDecision(
            posture=Posture.MACRO_EXPAND,
            tech_target=TechTarget.ROACH_HYDRA,
            drone_ratio=0.70,
            target_bases=4 if t >= 300.0 else 3,
            target_gas=6,
            unit_mix=(0.10, 0.50, 0.40, 0.0),
        )
    return MacroDecision(
        posture=Posture.MACRO_EXPAND,
        tech_target=TechTarget.ROACH_HYDRA,
        drone_ratio=0.15,
        target_bases=4,
        target_gas=6,
        unit_mix=(0.05, 0.45, 0.50, 0.0),
    )


class ScriptedMacroBenchBot(AresBot):
    """Drives ZergMacroExecutor with a fixed schedule and records SLA metrics."""

    def __init__(self, max_time: float = 630.0, game_step_override: int = 4) -> None:
        super().__init__(game_step_override=game_step_override)
        self.macro = ZergMacroExecutor()
        self.max_time = max_time
        self.metrics: dict[str, Any] = {
            "t_2nd_hatch": None,
            "t_pool": None,
            "t_3rd_hatch": None,
            "t_lair_init": None,
            "t_lair_ready": None,
            "t_rw_init": None,
            "t_hd_eligible": None,
            "t_hd_init": None,
            "t_maxout": None,
            "workers_5m": None,
            "workers_6m": None,
            "army_8m": None,
            "supply_8m": None,
            "supply_block_sec": 0.0,
            "float_m_samples": [],
            "float_g_samples": [],
            "base_err_samples": [],
            "end_time": 0.0,
            "end_supply": 0,
        }
        self._last_t: float = 0.0
        self._left: bool = False

    async def on_step(self, iteration: int) -> None:
        await super().on_step(iteration)
        t = float(self.time)
        dt = max(0.0, t - self._last_t)
        self._last_t = t

        dec = scripted_roach_hydra_schedule(t)
        await self.macro.execute(self, dec, iteration=iteration)

        # Basic home defense only if VeryEasy AI pokes our bases
        if self.enemy_units.exists and self.townhalls.exists:
            home = self.townhalls.closest_to(self.game_info.map_center).position
            threats = self.enemy_units.closer_than(28.0, home)
            if threats.exists:
                target = threats.closest_to(home).position
                for u in self.units({UnitTypeId.ZERGLING, UnitTypeId.ROACH, UnitTypeId.RAVAGER, UnitTypeId.HYDRALISK}):
                    if u.is_idle:
                        u.attack(target)

        # Record milestones
        m = self.metrics
        total_hatches = self.townhalls.ready.amount + self.already_pending(UnitTypeId.HATCHERY)
        if m["t_2nd_hatch"] is None and total_hatches >= 2:
            m["t_2nd_hatch"] = round(t, 1)
        if m["t_3rd_hatch"] is None and total_hatches >= 3:
            m["t_3rd_hatch"] = round(t, 1)
        if m["t_pool"] is None and (
            self.structures(UnitTypeId.SPAWNINGPOOL).exists or self.already_pending(UnitTypeId.SPAWNINGPOOL)
        ):
            m["t_pool"] = round(t, 1)
        if m["t_lair_init"] is None and (
            self.structures({UnitTypeId.LAIR, UnitTypeId.HIVE}).exists or self.already_pending(UnitTypeId.LAIR)
        ):
            m["t_lair_init"] = round(t, 1)
        lair_ready = self.structures({UnitTypeId.LAIR, UnitTypeId.HIVE}).ready.exists
        if m["t_lair_ready"] is None and lair_ready:
            m["t_lair_ready"] = round(t, 1)
        if m["t_rw_init"] is None and (
            self.structures(UnitTypeId.ROACHWARREN).exists or self.already_pending(UnitTypeId.ROACHWARREN)
        ):
            m["t_rw_init"] = round(t, 1)
        if m["t_hd_eligible"] is None and lair_ready and dec.unit_mix[2] >= 0.12 and dec.tech_target != TechTarget.ECONOMY_QUEEN:
            m["t_hd_eligible"] = round(t, 1)
        if m["t_hd_init"] is None and (
            self.structures(UnitTypeId.HYDRALISKDEN).exists or self.already_pending(UnitTypeId.HYDRALISKDEN)
        ):
            m["t_hd_init"] = round(t, 1)
        if m["t_maxout"] is None and self.supply_used >= 196:
            m["t_maxout"] = round(t, 1)

        if m["workers_5m"] is None and t >= 300.0:
            m["workers_5m"] = self.workers.amount
        if m["workers_6m"] is None and t >= 360.0:
            m["workers_6m"] = self.workers.amount
        if m["army_8m"] is None and t >= 480.0:
            m["supply_8m"] = int(self.supply_used)
            m["army_8m"] = {
                "ling": self.units(UnitTypeId.ZERGLING).amount,
                "roach": self.units(UnitTypeId.ROACH).amount + self.units(UnitTypeId.RAVAGER).amount,
                "hydra": self.units(UnitTypeId.HYDRALISK).amount + self.units(UnitTypeId.LURKERMP).amount,
                "queen": self.units(UnitTypeId.QUEEN).amount,
            }

        if self.supply_left <= 0 and self.supply_cap < 200:
            m["supply_block_sec"] += dt
        if iteration % 20 == 0 and t >= 120.0 and self.supply_used < 194:
            m["float_m_samples"].append(float(self.minerals))
            m["float_g_samples"].append(float(self.vespene))
            m["base_err_samples"].append(abs(total_hatches - dec.target_bases))

        m["end_time"] = round(t, 1)
        m["end_supply"] = int(self.supply_used)

        if not self._left and (self.supply_used >= 198 or t >= self.max_time):
            self._left = True
            await self.client.leave()


def _fmt_t(sec: float | None) -> str:
    if sec is None:
        return "NEVER"
    mm = int(sec) // 60
    ss = int(sec) % 60
    return f"{mm}:{ss:02d} ({sec:.0f}s)"


def print_scorecard(m: dict[str, Any]) -> None:
    hd_lag = None
    if m["t_hd_eligible"] is not None and m["t_hd_init"] is not None:
        hd_lag = max(0.0, m["t_hd_init"] - m["t_hd_eligible"])
    avg_m = sum(m["float_m_samples"]) / max(1, len(m["float_m_samples"]))
    avg_g = sum(m["float_g_samples"]) / max(1, len(m["float_g_samples"]))
    base_mae = sum(m["base_err_samples"]) / max(1, len(m["base_err_samples"]))

    print("\n=== Tier 2 Scripted Macro Scorecard (roach_hydra_maxout) ===")
    print(f"  2nd Hatchery INIT : {_fmt_t(m['t_2nd_hatch'])}   (SLA <= 1:05)")
    print(f"  Spawning Pool     : {_fmt_t(m['t_pool'])}")
    print(f"  3rd Hatchery INIT : {_fmt_t(m['t_3rd_hatch'])}   (SLA <= 3:15)")
    print(f"  Roach Warren INIT : {_fmt_t(m['t_rw_init'])}   (req @ 3:00)")
    print(f"  Lair INIT / Ready : {_fmt_t(m['t_lair_init'])} / {_fmt_t(m['t_lair_ready'])}")
    print(f"  Hydra Den Eligible: {_fmt_t(m['t_hd_eligible'])}")
    print(f"  Hydra Den INIT    : {_fmt_t(m['t_hd_init'])}   (lag={f'{hd_lag:.1f}s' if hd_lag is not None else 'N/A'}, SLA <= 25s)")
    print(f"  Workers @ 5m / 6m : {m['workers_5m']} / {m['workers_6m']}   (SLA >= 44 / 60)")
    print(f"  Supply / Army @8m : {m['supply_8m']} | {m['army_8m']}")
    print(f"  200-Supply Maxout : {_fmt_t(m['t_maxout'])}   (SLA <= 9:30)")
    print(f"  Supply Blocked    : {m['supply_block_sec']:.1f}s   (SLA <= 10s)")
    print(f"  Base Tracking MAE : {base_mae:.2f} | Avg Float: {avg_m:.0f}m / {avg_g:.0f}g")
    print(f"  Ended @ {_fmt_t(m['end_time'])} with {m['end_supply']} supply")


def main() -> int:
    ap = argparse.ArgumentParser(description="Run Tier 2 scripted-policy Zerg macro benchmark.")
    ap.add_argument("--map", default="PylonAIE_v4", help="Map name without .SC2Map")
    ap.add_argument("--max-time", type=float, default=630.0, help="Max game seconds (default 10:30)")
    ap.add_argument("--game-step", type=int, default=4, help="Game step override (default 4)")
    args = ap.parse_args()

    os.environ.setdefault("SC2PATH", str(Path.home() / "StarCraftII"))
    replay_dir = REPO_ROOT / "overmind" / "replays"
    replay_dir.mkdir(parents=True, exist_ok=True)
    replay_path = replay_dir / f"bench_macro_roach_hydra_{args.map}.SC2Replay"

    bench_bot = ScriptedMacroBenchBot(max_time=args.max_time, game_step_override=args.game_step)
    run_game(
        maps.get(args.map),
        [
            Bot(Race.Zerg, bench_bot, "OvermindMacroBench"),
            Computer(Race.Terran, Difficulty.VeryEasy),
        ],
        realtime=False,
        save_replay_as=str(replay_path),
    )
    print_scorecard(bench_bot.metrics)
    print(f"  Replay saved: {replay_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
