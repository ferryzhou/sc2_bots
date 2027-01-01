"""Headless SC2 solitaire timing benchmark and comparison CLI for ``milestones/``.

Zero top-level ``sc2`` or ``ares`` imports so ``--list`` and ``--compare`` run
in bare Python without StarCraft II installed.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Sequence

from sparring.engine.loader import load_strategy

from .schema import MilestoneBenchmarkSpec, list_milestone_specs, load_milestone_spec
from .tracker import MilestoneReport, MilestoneTracker


def _fmt_t(val: float | None) -> str:
    if val is None:
        return "  -  "
    mins = int(val // 60)
    secs = val - mins * 60
    return f"{mins}:{secs:04.1f}"


def _fmt_s(val: float | None) -> str:
    return "-" if val is None else f"{val:.1f}s"


def _fmt_delta(after: float | None, before: float | None, unit: str = "s") -> str:
    if after is None or before is None:
        return "-"
    return f"{after - before:+.1f}{unit}"


def _make_milestone_bot_class() -> type:
    from sparring.engine.bot import ConfigDrivenSparringBot

    class _MilestoneBenchBot(ConfigDrivenSparringBot):
        def __init__(self, strategy: Any, tracker: MilestoneTracker) -> None:
            super().__init__(strategy)
            self.tracker = tracker

        async def on_start(self) -> None:
            await super().on_start()
            self.tracker.on_start(self)

        async def on_step(self, iteration: int) -> None:
            await super().on_step(iteration)
            self.tracker.step(self)
            if self.tracker.should_stop(self):
                await self.client.leave()

    return _MilestoneBenchBot


def run_one_milestone(
    spec: MilestoneBenchmarkSpec,
    *,
    strategy_override: str | None = None,
    overrides: Sequence[str] | None = None,
    map_override: str | None = None,
) -> MilestoneReport:
    """Execute one solitaire headless SC2 timing run and return its ``MilestoneReport``."""
    from loguru import logger
    from sc2 import maps
    from sc2.data import Difficulty, Race
    from sc2.main import run_game
    from sc2.player import Bot, Computer

    logger.disable("sc2")
    strategy_src = strategy_override or spec.default_strategy
    merged_overrides = list(spec.default_overrides) + list(overrides or ())
    strategy = load_strategy(strategy_src, overrides=merged_overrides or None)
    map_name = map_override or spec.map_name
    tracker = MilestoneTracker(spec, strategy_name=strategy.name)
    bot_cls = _make_milestone_bot_class()
    bot = bot_cls(strategy, tracker)

    t0 = time.time()
    run_game(
        maps.get(map_name),
        [Bot(strategy.race.to_sc2_race(), bot), Computer(Race.Protoss, Difficulty.VeryEasy)],
        realtime=False,
        disable_fog=False,
    )
    wall_s = time.time() - t0
    report = tracker.build_report(wall_s=wall_s)
    report.map_name = map_name
    return report


def format_scorecard(reports: Sequence[MilestoneReport], *, detailed: bool = False) -> str:
    """Render an ASCII scorecard table (plus optional per-track/builder breakdown)."""
    headers = [
        "milestone",
        "race",
        "T_m0",
        "T_built",
        "T_arrive",
        "march",
        "bottleneck",
        "Sustain60s",
        "sup_blk",
        "bld_dly",
        "idle_w",
        "idle_p",
        "m_flt",
    ]
    rows: list[list[str]] = []
    for r in reports:
        w = r.waste
        rows.append(
            [
                r.name,
                r.race[0].upper(),
                _fmt_t(r.t_m0_s),
                _fmt_t(r.t_built_s),
                _fmt_t(r.t_arrive_s),
                _fmt_s(w.march_gap_s),
                r.bottleneck_track or "-",
                f"{r.sustain_60s_rate:.1f}/m" if r.sustain_window_actual_s > 1.0 else "-",
                f"{w.supply_block_s:.1f}s",
                f"{w.total_builder_delay_s:.1f}s",
                f"{w.idle_worker_s:.1f}s",
                f"{w.idle_prod_s:.1f}s",
                f"{w.mean_mineral_float:.0f}",
            ]
        )

    widths = [max(len(headers[i]), *(len(row[i]) for row in rows)) for i in range(len(headers))] if rows else [len(h) for h in headers]

    def _fmt_row(cols: Sequence[str]) -> str:
        return " | ".join(cols[i].ljust(widths[i]) for i in range(len(cols)))

    lines = [_fmt_row(headers), "-+-".join("-" * w for w in widths)]
    lines.extend(_fmt_row(row) for row in rows)

    if detailed:
        for r in reports:
            lines.append("")
            lines.append(
                f"--- {r.name} ({r.race}, strategy={r.strategy}, map={r.map_name}, "
                f"dur={r.duration_s:.1f}s, wall={r.wall_s:.1f}s, "
                f"arrive_w={r.workers_at_arrive}, bases={r.bases_at_arrive}, army={r.army_supply_at_arrive:.1f}) ---"
            )
            lines.append("  Tracks:")
            for tr in r.tracks:
                ct = _fmt_t(tr.completed_at_s)
                sl = _fmt_s(tr.slack_s)
                mark = "  <-- bottleneck" if tr.name == r.bottleneck_track else ""
                lines.append(f"    {tr.name:28s}  done={ct:>6s}  slack={sl:>7s}{mark}")
            if r.waste.builder_delays:
                lines.append("  Builder delays:")
                for bd in r.waste.builder_delays:
                    lines.append(
                        f"    {bd.structure} x{bd.target_count:<2d}  "
                        f"afford={_fmt_t(bd.first_affordable_s):>6s}  "
                        f"start={_fmt_t(bd.first_started_s):>6s}  "
                        f"delay={_fmt_s(bd.delay_s):>7s}"
                    )
            lines.append(
                f"  Sustain ({r.sustain_window_actual_s:.1f}s window): "
                f"{r.sustain_60s_supply:.1f} sup ({r.sustain_60s_rate:.1f}/m) units={r.sustain_units}"
            )
            lines.append(
                f"  Mean float: {r.waste.mean_mineral_float:.1f}m / {r.waste.mean_vespene_float:.1f}g"
            )
    return "\n".join(lines)


def _load_reports_file(path: str | Path) -> list[MilestoneReport]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    items = raw.get("reports", raw) if isinstance(raw, dict) else raw
    return [MilestoneReport.from_dict(item) for item in items]


def format_comparison(before_reports: Sequence[MilestoneReport], after_reports: Sequence[MilestoneReport]) -> str:
    """Render a before→after delta table keyed by milestone name."""
    before_map = {r.name: r for r in before_reports}
    headers = [
        "milestone",
        "built(b->a)",
        "d_built",
        "arrive(b->a)",
        "d_arrive",
        "d_march",
        "d_sustain",
        "d_sup_blk",
        "d_bld_dly",
        "d_idle_p",
        "d_m_flt",
    ]
    rows: list[list[str]] = []
    for a in after_reports:
        b = before_map.get(a.name)
        if b is None:
            continue
        rows.append(
            [
                a.name,
                f"{_fmt_t(b.t_built_s).strip()}->{_fmt_t(a.t_built_s).strip()}",
                _fmt_delta(a.t_built_s, b.t_built_s),
                f"{_fmt_t(b.t_arrive_s).strip()}->{_fmt_t(a.t_arrive_s).strip()}",
                _fmt_delta(a.t_arrive_s, b.t_arrive_s),
                _fmt_delta(a.waste.march_gap_s, b.waste.march_gap_s),
                _fmt_delta(a.sustain_60s_rate, b.sustain_60s_rate, "/m"),
                _fmt_delta(a.waste.supply_block_s, b.waste.supply_block_s),
                _fmt_delta(a.waste.total_builder_delay_s, b.waste.total_builder_delay_s),
                _fmt_delta(a.waste.idle_prod_s, b.waste.idle_prod_s),
                _fmt_delta(a.waste.mean_mineral_float, b.waste.mean_mineral_float, ""),
            ]
        )
    if not rows:
        return "No overlapping milestones found between before and after JSON reports."
    widths = [max(len(headers[i]), *(len(row[i]) for row in rows)) for i in range(len(headers))]

    def _fmt_row(cols: Sequence[str]) -> str:
        return " | ".join(cols[i].ljust(widths[i]) for i in range(len(cols)))

    lines = [_fmt_row(headers), "-+-".join("-" * w for w in widths)]
    lines.extend(_fmt_row(row) for row in rows)
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Race-agnostic SC2 milestone timing benchmark CLI.")
    parser.add_argument("--list", action="store_true", help="List built-in milestone specs.")
    parser.add_argument("--milestone", action="append", default=[], help="Milestone preset name or YAML/JSON path (repeatable).")
    parser.add_argument("--all", action="store_true", help="Run all built-in milestone specs.")
    parser.add_argument("--strategy", default=None, help="Override strategy preset or path.")
    parser.add_argument("--procedures-dir", default=None, help="Directory containing <name>_opt.yml or <name>.yml procedure configs.")
    parser.add_argument("--set", dest="overrides", action="append", default=[], help="Strategy override key=value (repeatable).")
    parser.add_argument("--map", dest="map_name", default=None, help="Override map name.")
    parser.add_argument("--json-out", default=None, help="Write JSON report list to this path.")
    parser.add_argument("--detailed", action="store_true", help="Print per-track slack and builder delay breakdowns.")
    parser.add_argument("--compare", nargs=2, metavar=("BEFORE_JSON", "AFTER_JSON"), help="Compare two saved report JSON files.")
    return parser


def _resolve_procedure_override(procedures_dir: str | None, milestone_name: str, explicit_strategy: str | None) -> str | None:
    if explicit_strategy is not None:
        return explicit_strategy
    if not procedures_dir:
        return None
    base = Path(procedures_dir)
    for cand in (base / f"{milestone_name}_opt.yml", base / f"{milestone_name}.yml", base / f"{milestone_name}_opt.yaml", base / f"{milestone_name}.yaml"):
        if cand.exists():
            return str(cand)
    raise FileNotFoundError(f"No procedure config found for {milestone_name!r} in {procedures_dir!r}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.list:
        for name in list_milestone_specs():
            spec = load_milestone_spec(name)
            print(f"{spec.name:26s}  race={spec.race:7s}  strategy={spec.default_strategy}")
        return 0

    if args.compare:
        before = _load_reports_file(args.compare[0])
        after = _load_reports_file(args.compare[1])
        print(format_comparison(before, after))
        return 0

    names: list[str] = []
    if args.all:
        names.extend(list_milestone_specs())
    names.extend(args.milestone)
    if not names:
        parser.error("Specify --list, --compare, --all, or at least one --milestone.")

    reports: list[MilestoneReport] = []
    for nm in names:
        spec = load_milestone_spec(nm)
        strat_override = _resolve_procedure_override(args.procedures_dir, spec.name, args.strategy)
        report = run_one_milestone(
            spec,
            strategy_override=strat_override,
            overrides=args.overrides,
            map_override=args.map_name,
        )
        reports.append(report)

    print(format_scorecard(reports, detailed=args.detailed))
    if args.json_out:
        out_path = Path(args.json_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps([r.to_dict() for r in reports], indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
