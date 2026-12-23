"""Tier-0 fast (<2s) decision snapshot regression gate for PhoenixBot.

Locks proven `phoenix-iter56` (68d8824 / 27730a9) early-game (t < 300s) and
midgame PvP tech-sequencing decisions so future PRs cannot silently re-introduce
tech bloat like `iter65` (3W-12L PvP) or `iter67` (5W-13L PvP).

Run with:
    pytest phoenix/tests/test_decision_snapshots.py -q
"""

from __future__ import annotations

import pathlib
import sys

PHOENIX_TESTS = pathlib.Path(__file__).resolve().parent
PHOENIX_DIR = PHOENIX_TESTS.parent
for _p in (str(PHOENIX_DIR), str(PHOENIX_TESTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from ares.behaviors.macro import BuildStructure, MacroPlan  # noqa: E402
from sc2.data import Race  # noqa: E402
from sc2.ids.unit_typeid import UnitTypeId as UnitID  # noqa: E402
from sc2.position import Point2  # noqa: E402

from bot.consts import MIXED_ROBO_COMP  # noqa: E402
from test_invariants import make_bot, make_unit  # noqa: E402


def _queued_structures(plan: MacroPlan) -> list[UnitID]:
    return [m.structure_id for m in plan.macros if isinstance(m, BuildStructure)]


def test_early_game_no_premature_colossus_or_ta_all_races() -> None:
    """At t < 270s, no matchup should trigger proactive RoboticsBay or TemplarArchive."""
    for race in (Race.Terran, Race.Protoss, Race.Zerg):
        th1 = make_unit(UnitID.NEXUS, (20.0, 20.0))
        th2 = make_unit(UnitID.NEXUS, (40.0, 20.0))
        robo = make_unit(UnitID.ROBOTICSFACILITY, (25.0, 25.0))
        tc = make_unit(UnitID.TWILIGHTCOUNCIL, (28.0, 25.0))
        bot = make_bot(
            time=240.0,
            minerals=350,
            vespene=250,
            townhalls=[th1, th2],
            structures=[th1, th2, robo, tc],
            units=[make_unit(UnitID.STALKER) for _ in range(6)],
            enemy_race=race,
        )
        bot._enemy_air_supply = lambda: 0.0
        assert bot._proactive_colossus_timing(armored=6.0, light=6.0) is False

        plan = MacroPlan()
        bot._plan_scaling_and_late_tech(
            plan, MIXED_ROBO_COMP, Point2((20.0, 20.0)), True, False, True, 16.0, 0, 0
        )
        queued = _queued_structures(plan)
        assert UnitID.TEMPLARARCHIVE not in queued
        assert UnitID.ROBOTICSBAY not in queued


def test_pvp_three_base_360s_does_not_force_proactive_robobay() -> None:
    """Guard against iter67 PR #315 forcing early 3-base PvP RoboticsBay at 360s."""
    th1 = make_unit(UnitID.NEXUS, (20.0, 20.0))
    th2 = make_unit(UnitID.NEXUS, (40.0, 20.0))
    th3 = make_unit(UnitID.NEXUS, (60.0, 20.0))
    robo = make_unit(UnitID.ROBOTICSFACILITY, (25.0, 25.0))
    bot = make_bot(
        time=365.0,
        minerals=400,
        vespene=300,
        townhalls=[th1, th2, th3],
        structures=[th1, th2, th3, robo],
        units=[make_unit(UnitID.IMMORTAL) for _ in range(2)]
        + [make_unit(UnitID.STALKER) for _ in range(8)],
        enemy_race=Race.Protoss,
    )
    bot._enemy_air_supply = lambda: 0.0
    assert bot._proactive_colossus_timing(armored=6.0, light=2.0) is False


def test_pvp_low_army_defers_templar_archive() -> None:
    """Guard against iter67 PR #315 lowering PvP TemplarArchive gate from 26 -> 18 army supply."""
    th1 = make_unit(UnitID.NEXUS, (20.0, 20.0))
    th2 = make_unit(UnitID.NEXUS, (40.0, 20.0))
    th3 = make_unit(UnitID.NEXUS, (60.0, 20.0))
    r1 = make_unit(UnitID.ROBOTICSFACILITY, (25.0, 25.0))
    r2 = make_unit(UnitID.ROBOTICSFACILITY, (28.0, 25.0))
    tc = make_unit(UnitID.TWILIGHTCOUNCIL, (30.0, 25.0))
    bot = make_bot(
        time=400.0,
        minerals=400,
        vespene=300,
        townhalls=[th1, th2, th3],
        structures=[th1, th2, th3, r1, r2, tc],
        units=[make_unit(UnitID.STALKER) for _ in range(9)],
        enemy_race=Race.Protoss,
    )
    bot._enemy_air_supply = lambda: 0.0
    plan = MacroPlan()
    bot._plan_scaling_and_late_tech(
        plan, MIXED_ROBO_COMP, Point2((20.0, 20.0)), True, False, True, 18.0, 0, 0
    )
    assert UnitID.TEMPLARARCHIVE not in _queued_structures(plan)


def test_urgent_pvp_archon_threat_still_unlocks_templar_archive() -> None:
    """Negative test: >=2 enemy Archons with adequate army still unlocks TemplarArchive."""
    th1 = make_unit(UnitID.NEXUS, (20.0, 20.0))
    th2 = make_unit(UnitID.NEXUS, (40.0, 20.0))
    th3 = make_unit(UnitID.NEXUS, (60.0, 20.0))
    r1 = make_unit(UnitID.ROBOTICSFACILITY, (25.0, 25.0))
    r2 = make_unit(UnitID.ROBOTICSFACILITY, (28.0, 25.0))
    tc = make_unit(UnitID.TWILIGHTCOUNCIL, (30.0, 25.0))
    bot = make_bot(
        time=420.0,
        minerals=400,
        vespene=300,
        townhalls=[th1, th2, th3],
        structures=[th1, th2, th3, r1, r2, tc],
        units=[make_unit(UnitID.STALKER) for _ in range(14)],
        enemy_army_dict={UnitID.ARCHON: [make_unit(UnitID.ARCHON) for _ in range(2)]},
        enemy_race=Race.Protoss,
    )
    bot._enemy_air_supply = lambda: 0.0
    plan = MacroPlan()
    bot._plan_scaling_and_late_tech(
        plan, MIXED_ROBO_COMP, Point2((20.0, 20.0)), True, False, True, 28.0, 0, 0
    )
    assert UnitID.TEMPLARARCHIVE in _queued_structures(plan)
