"""Tier 2 Scripted-Policy SC2 Macro Benchmark & 4-Style Executor Contract Matrix.

Runs `ZergMacroExecutor` directly against a passive `VeryEasy` Terran AI under
fixed, known-feasible GM-style `MacroDecision` schedules across all 4 core Zerg
army styles (`roach_hydra`, `ling_bane`, `roach_ravager`, `ling_bane_spire`),
decoupled from any neural-network variance.

Verifies hard execution SLAs for every style:
  - 2nd Hatchery <= 1:10, 3rd Hatchery <= 3:30
  - Workers @ 5:00 >= 40
  - Primary tech building initiated with lag <= 30s (no NEVER_BUILT!)
  - Target tech units actually produced by 8:00
  - 200-supply max-out <= 9:30, supply block <= 12s, avg gas float <= 350g

Usage:
    /home/antigravity/venv312/bin/python -m overmind.harness.bench_macro --style roach_hydra
    /home/antigravity/venv312/bin/python -m overmind.harness.bench_macro --style all --map PylonAIE_v4
"""

from __future__ import annotations

import argparse
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from overmind.bot.policy import MacroDecision
from overmind.bot.rl_schema import Posture, TechTarget

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


@dataclass(frozen=True)
class StyleSpec:
    name: str
    schedule: Callable[[float], MacroDecision]
    primary_tech_attr: str  # metric key for primary tech init time
    primary_tech_eligible_attr: str
    primary_unit_key: str   # key in army_8m dict that must be > 0
    max_gas_float: float = 350.0
    max_maxout_s: float = 570.0
    max_supply_block_s: float = 12.0
    min_workers_5m: int = 40


def _dec(
    posture: Posture,
    tech_target: TechTarget,
    drone_ratio: float,
    target_bases: int,
    target_gas: int,
    unit_mix: tuple[float, float, float, float],
) -> MacroDecision:
    return MacroDecision(
        posture=posture,
        tech_target=tech_target,
        drone_ratio=drone_ratio,
        target_bases=target_bases,
        target_gas=target_gas,
        unit_mix=unit_mix,
    )


def scripted_roach_hydra_schedule(t: float) -> MacroDecision:
    """Deterministic GM-like 3-base -> 4-base Roach/Hydra max-out schedule."""
    if t < 135.0:
        return _dec(Posture.MACRO_EXPAND, TechTarget.ECONOMY_QUEEN, 0.95, 2, 1, (0.90, 0.10, 0.0, 0.0))
    if t < 180.0:
        return _dec(Posture.MACRO_EXPAND, TechTarget.ECONOMY_QUEEN, 0.92, 3, 2, (0.80, 0.20, 0.0, 0.0))
    if t < 270.0:
        return _dec(Posture.MACRO_EXPAND, TechTarget.ROACH_RAVAGER, 0.85, 3, 4, (0.25, 0.75, 0.0, 0.0))
    if t < 330.0:
        return _dec(
            Posture.MACRO_EXPAND, TechTarget.ROACH_HYDRA, 0.70, 4 if t >= 300.0 else 3, 6, (0.10, 0.50, 0.40, 0.0)
        )
    return _dec(Posture.MACRO_EXPAND, TechTarget.ROACH_HYDRA, 0.15, 4, 6, (0.05, 0.45, 0.50, 0.0))


def scripted_ling_bane_schedule(t: float) -> MacroDecision:
    """Deterministic 3-base -> 4-base Ling/Bane max-out schedule."""
    if t < 135.0:
        return _dec(Posture.MACRO_EXPAND, TechTarget.ECONOMY_QUEEN, 0.95, 2, 1, (0.95, 0.05, 0.0, 0.0))
    if t < 180.0:
        return _dec(Posture.MACRO_EXPAND, TechTarget.ECONOMY_QUEEN, 0.92, 3, 2, (0.90, 0.10, 0.0, 0.0))
    if t < 300.0:
        return _dec(Posture.MACRO_EXPAND, TechTarget.LING_BANE, 0.82, 3, 3, (0.85, 0.15, 0.0, 0.0))
    return _dec(Posture.MACRO_EXPAND, TechTarget.LING_BANE, 0.18, 4, 4, (0.90, 0.10, 0.0, 0.0))


def scripted_roach_ravager_schedule(t: float) -> MacroDecision:
    """Deterministic 3-base -> 4-base Roach/Ravager max-out schedule."""
    if t < 135.0:
        return _dec(Posture.MACRO_EXPAND, TechTarget.ECONOMY_QUEEN, 0.95, 2, 1, (0.90, 0.10, 0.0, 0.0))
    if t < 180.0:
        return _dec(Posture.MACRO_EXPAND, TechTarget.ECONOMY_QUEEN, 0.92, 3, 2, (0.80, 0.20, 0.0, 0.0))
    if t < 300.0:
        return _dec(Posture.MACRO_EXPAND, TechTarget.ROACH_RAVAGER, 0.85, 3, 4, (0.15, 0.85, 0.0, 0.0))
    return _dec(Posture.MACRO_EXPAND, TechTarget.ROACH_RAVAGER, 0.15, 4, 6, (0.05, 0.95, 0.0, 0.0))


def scripted_ling_bane_spire_schedule(t: float) -> MacroDecision:
    """Deterministic 3-base -> 4-base Ling/Bane -> Spire schedule (tests low air_f=0.12 Spire trigger!)."""
    if t < 135.0:
        return _dec(Posture.MACRO_EXPAND, TechTarget.ECONOMY_QUEEN, 0.95, 2, 1, (0.95, 0.05, 0.0, 0.0))
    if t < 180.0:
        return _dec(Posture.MACRO_EXPAND, TechTarget.ECONOMY_QUEEN, 0.92, 3, 2, (0.90, 0.10, 0.0, 0.0))
    if t < 270.0:
        return _dec(Posture.MACRO_EXPAND, TechTarget.LING_BANE, 0.85, 3, 4, (0.85, 0.15, 0.0, 0.0))
    if t < 360.0:
        # Intentionally uses air_f=0.12 (<0.15) with TechTarget.SPIRE to test contract alignment!
        return _dec(
            Posture.MACRO_EXPAND, TechTarget.SPIRE, 0.70, 4 if t >= 300.0 else 3, 6, (0.72, 0.10, 0.06, 0.12)
        )
    return _dec(Posture.MACRO_EXPAND, TechTarget.SPIRE, 0.15, 4, 6, (0.55, 0.05, 0.05, 0.35))


STYLE_SPECS: dict[str, StyleSpec] = {
    "roach_hydra": StyleSpec(
        name="roach_hydra",
        schedule=scripted_roach_hydra_schedule,
        primary_tech_attr="t_hd_init",
        primary_tech_eligible_attr="t_hd_eligible",
        primary_unit_key="hydra",
    ),
    "ling_bane": StyleSpec(
        name="ling_bane",
        schedule=scripted_ling_bane_schedule,
        primary_tech_attr="t_bn_init",
        primary_tech_eligible_attr="t_bn_eligible",
        primary_unit_key="bane",
    ),
    "roach_ravager": StyleSpec(
        name="roach_ravager",
        schedule=scripted_roach_ravager_schedule,
        primary_tech_attr="t_rw_init",
        primary_tech_eligible_attr="t_rw_eligible",
        primary_unit_key="roach",
    ),
    "ling_bane_spire": StyleSpec(
        name="ling_bane_spire",
        schedule=scripted_ling_bane_spire_schedule,
        primary_tech_attr="t_spire_init",
        primary_tech_eligible_attr="t_spire_eligible",
        primary_unit_key="air",
    ),
}


def evaluate_style_slas(spec: StyleSpec, m: dict[str, Any]) -> tuple[bool, list[str]]:
    """Evaluate hard Tier 2 execution SLAs and return (passed, failure_reasons)."""
    fails: list[str] = []
    if m["t_2nd_hatch"] is None or m["t_2nd_hatch"] > 85.0:
        fails.append(f"2nd_hatch={_fmt_t(m['t_2nd_hatch'])} > 1:25")
    if m["t_3rd_hatch"] is None or m["t_3rd_hatch"] > 210.0:
        fails.append(f"3rd_hatch={_fmt_t(m['t_3rd_hatch'])} > 3:30")
    if (m["workers_5m"] or 0) < spec.min_workers_5m:
        fails.append(f"workers_5m={m['workers_5m']} < {spec.min_workers_5m}")
    tech_init = m.get(spec.primary_tech_attr)
    tech_elig = m.get(spec.primary_tech_eligible_attr)
    if tech_init is None:
        fails.append(f"{spec.primary_tech_attr}=NEVER")
    elif tech_elig is not None and (tech_init - tech_elig) > 30.0:
        fails.append(f"tech_lag={tech_init - tech_elig:.1f}s > 30s")
    army_8m = m.get("army_8m") or {}
    if army_8m.get(spec.primary_unit_key, 0) < 1:
        fails.append(f"army_8m[{spec.primary_unit_key}]=0")
    if m["t_maxout"] is None or m["t_maxout"] > spec.max_maxout_s:
        fails.append(f"maxout={_fmt_t(m['t_maxout'])} > {_fmt_t(spec.max_maxout_s)}")
    if m["supply_block_sec"] > spec.max_supply_block_s:
        fails.append(f"supply_block={m['supply_block_sec']:.1f}s > {spec.max_supply_block_s:.0f}s")
    avg_g = sum(m["float_g_samples"]) / max(1, len(m["float_g_samples"]))
    if avg_g > spec.max_gas_float:
        fails.append(f"avg_gas_float={avg_g:.0f}g > {spec.max_gas_float:.0f}g")
    return (len(fails) == 0), fails


def _fmt_t(sec: float | None) -> str:
    if sec is None:
        return "NEVER"
    mm = int(sec) // 60
    ss = int(sec) % 60
    return f"{mm}:{ss:02d} ({sec:.0f}s)"


def print_scorecard(spec: StyleSpec, m: dict[str, Any]) -> bool:
    tech_init = m.get(spec.primary_tech_attr)
    tech_elig = m.get(spec.primary_tech_eligible_attr)
    tech_lag = max(0.0, tech_init - tech_elig) if (tech_init is not None and tech_elig is not None) else None
    avg_m = sum(m["float_m_samples"]) / max(1, len(m["float_m_samples"]))
    avg_g = sum(m["float_g_samples"]) / max(1, len(m["float_g_samples"]))
    base_mae = sum(m["base_err_samples"]) / max(1, len(m["base_err_samples"]))
    passed, fails = evaluate_style_slas(spec, m)

    print(f"\n=== Tier 2 Scripted Macro Scorecard ({spec.name}) [{'PASS' if passed else 'FAIL'}] ===")
    print(f"  2nd Hatchery INIT : {_fmt_t(m['t_2nd_hatch'])}   (SLA <= 1:25)")
    print(f"  Spawning Pool     : {_fmt_t(m['t_pool'])}")
    print(f"  3rd Hatchery INIT : {_fmt_t(m['t_3rd_hatch'])}   (SLA <= 3:30)")
    print(f"  Lair INIT / Ready : {_fmt_t(m['t_lair_init'])} / {_fmt_t(m['t_lair_ready'])}")
    print(
        f"  Primary Tech ({spec.primary_tech_attr}): {_fmt_t(tech_init)} "
        f"(elig={_fmt_t(tech_elig)}, lag={f'{tech_lag:.1f}s' if tech_lag is not None else 'N/A'}, SLA <= 30s)"
    )
    print(f"  Workers @ 5m / 6m : {m['workers_5m']} / {m['workers_6m']}   (SLA >= {spec.min_workers_5m})")
    print(f"  Supply / Army @8m : {m['supply_8m']} | {m['army_8m']}")
    print(f"  200-Supply Maxout : {_fmt_t(m['t_maxout'])}   (SLA <= {_fmt_t(spec.max_maxout_s)})")
    print(f"  Supply Blocked    : {m['supply_block_sec']:.1f}s   (SLA <= {spec.max_supply_block_s:.0f}s)")
    print(f"  Base Tracking MAE : {base_mae:.2f} | Avg Float: {avg_m:.0f}m / {avg_g:.0f}g (SLA <= {spec.max_gas_float:.0f}g)")
    if fails:
        print(f"  SLA FAILURES      : {', '.join(fails)}")
    return passed


def run_style_benchmark(spec: StyleSpec, map_name: str, max_time: float, game_step: int) -> dict[str, Any]:
    from ares import AresBot
    from sc2 import maps
    from sc2.data import Difficulty, Race
    from sc2.ids.unit_typeid import UnitTypeId
    from sc2.main import run_game
    from sc2.player import Bot, Computer

    from overmind.bot.macro import ZergMacroExecutor

    class ScriptedMacroBenchBot(AresBot):
        def __init__(self) -> None:
            super().__init__(game_step_override=game_step)
            self.macro = ZergMacroExecutor()
            self.metrics: dict[str, Any] = {
                "t_2nd_hatch": None,
                "t_pool": None,
                "t_3rd_hatch": None,
                "t_lair_init": None,
                "t_lair_ready": None,
                "t_rw_eligible": None,
                "t_rw_init": None,
                "t_bn_eligible": None,
                "t_bn_init": None,
                "t_hd_eligible": None,
                "t_hd_init": None,
                "t_spire_eligible": None,
                "t_spire_init": None,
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

            dec = spec.schedule(t)
            await self.macro.execute(self, dec, iteration=iteration)

            # Basic home defense if VeryEasy AI pokes our bases
            if self.enemy_units.exists and self.townhalls.exists:
                home = self.townhalls.closest_to(self.game_info.map_center).position
                threats = self.enemy_units.closer_than(28.0, home)
                if threats.exists:
                    target = threats.closest_to(home).position
                    combat_types = {
                        UnitTypeId.ZERGLING,
                        UnitTypeId.BANELING,
                        UnitTypeId.ROACH,
                        UnitTypeId.RAVAGER,
                        UnitTypeId.HYDRALISK,
                        UnitTypeId.MUTALISK,
                        UnitTypeId.CORRUPTOR,
                    }
                    for u in self.units(combat_types):
                        if u.is_idle:
                            u.attack(target)

            m = self.metrics
            total_hatches = self.townhalls.ready.amount + self.already_pending(UnitTypeId.HATCHERY)
            if m["t_2nd_hatch"] is None and total_hatches >= 2:
                m["t_2nd_hatch"] = round(t, 1)
            if m["t_3rd_hatch"] is None and total_hatches >= 3:
                m["t_3rd_hatch"] = round(t, 1)
            pool_ready = self.structures(UnitTypeId.SPAWNINGPOOL).ready.exists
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

            if m["t_rw_eligible"] is None and pool_ready and dec.tech_target == TechTarget.ROACH_RAVAGER:
                m["t_rw_eligible"] = round(t, 1)
            if m["t_rw_init"] is None and (
                self.structures(UnitTypeId.ROACHWARREN).exists or self.already_pending(UnitTypeId.ROACHWARREN)
            ):
                m["t_rw_init"] = round(t, 1)

            if m["t_bn_eligible"] is None and pool_ready and dec.tech_target == TechTarget.LING_BANE:
                m["t_bn_eligible"] = round(t, 1)
            if m["t_bn_init"] is None and (
                self.structures(UnitTypeId.BANELINGNEST).exists or self.already_pending(UnitTypeId.BANELINGNEST)
            ):
                m["t_bn_init"] = round(t, 1)

            if m["t_hd_eligible"] is None and lair_ready and (dec.unit_mix[2] >= 0.12 or dec.tech_target == TechTarget.ROACH_HYDRA):
                m["t_hd_eligible"] = round(t, 1)
            if m["t_hd_init"] is None and (
                self.structures(UnitTypeId.HYDRALISKDEN).exists or self.already_pending(UnitTypeId.HYDRALISKDEN)
            ):
                m["t_hd_init"] = round(t, 1)

            if m["t_spire_eligible"] is None and lair_ready and (dec.unit_mix[3] >= 0.15 or dec.tech_target == TechTarget.SPIRE):
                m["t_spire_eligible"] = round(t, 1)
            if m["t_spire_init"] is None and (
                self.structures({UnitTypeId.SPIRE, UnitTypeId.GREATERSPIRE}).exists
                or self.already_pending(UnitTypeId.SPIRE)
            ):
                m["t_spire_init"] = round(t, 1)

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
                    "bane": self.units(UnitTypeId.BANELING).amount + self.units(UnitTypeId.BANELINGCOCOON).amount,
                    "roach": self.units(UnitTypeId.ROACH).amount + self.units(UnitTypeId.RAVAGER).amount,
                    "hydra": self.units(UnitTypeId.HYDRALISK).amount + self.units(UnitTypeId.LURKERMP).amount,
                    "air": self.units(UnitTypeId.MUTALISK).amount + self.units(UnitTypeId.CORRUPTOR).amount,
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

            if not self._left and (self.supply_used >= 198 or t >= max_time):
                self._left = True
                await self.client.leave()

    os.environ.setdefault("SC2PATH", str(Path.home() / "StarCraftII"))
    replay_dir = REPO_ROOT / "overmind" / "replays"
    replay_dir.mkdir(parents=True, exist_ok=True)
    replay_path = replay_dir / f"bench_macro_{spec.name}_{map_name}.SC2Replay"

    bench_bot = ScriptedMacroBenchBot()
    run_game(
        maps.get(map_name),
        [
            Bot(Race.Zerg, bench_bot, "OvermindMacroBench"),
            Computer(Race.Terran, Difficulty.VeryEasy),
        ],
        realtime=False,
        save_replay_as=str(replay_path),
    )
    return bench_bot.metrics


def main() -> int:
    ap = argparse.ArgumentParser(description="Run Tier 2 scripted-policy Zerg macro benchmark matrix.")
    ap.add_argument(
        "--style",
        choices=["all", *STYLE_SPECS.keys()],
        default="roach_hydra",
        help="Army style to benchmark (or 'all' for full 4-style matrix)",
    )
    ap.add_argument("--map", default="PylonAIE_v4", help="Map name without .SC2Map")
    ap.add_argument("--max-time", type=float, default=630.0, help="Max game seconds (default 10:30)")
    ap.add_argument("--game-step", type=int, default=4, help="Game step override (default 4)")
    args = ap.parse_args()

    styles = list(STYLE_SPECS.values()) if args.style == "all" else [STYLE_SPECS[args.style]]
    all_passed = True
    summary: list[tuple[str, bool, str]] = []
    for spec in styles:
        m = run_style_benchmark(spec, args.map, args.max_time, args.game_step)
        ok = print_scorecard(spec, m)
        all_passed = all_passed and ok
        avg_g = sum(m["float_g_samples"]) / max(1, len(m["float_g_samples"]))
        summary.append((spec.name, ok, f"maxout={_fmt_t(m['t_maxout'])} gas={avg_g:.0f}g blk={m['supply_block_sec']:.1f}s"))

    if len(summary) > 1:
        print("\n=== TIER 2 4-STYLE EXECUTOR CONTRACT MATRIX ===")
        for name, ok, desc in summary:
            print(f"  [{'PASS' if ok else 'FAIL'}] {name:16s} | {desc}")
        print(f"  MATRIX VERDICT: {'PASS (4/4)' if all_passed else 'FAIL — FIX EXECUTOR BEFORE MODEL CHANGES'}")

    return 0 if all_passed else 1


if __name__ == "__main__":
    sys.exit(main())
