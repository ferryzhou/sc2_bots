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


def test_a1_immortal_first_vs_armored_dominance() -> None:
    """A1 positive: Roach/Ling and Marauder-heavy Bio train Immortal before first Colossus."""
    for race, armored_sup, light_sup in (
        (Race.Zerg, 30.0, 12.0),
        (Race.Terran, 24.0, 10.0),
    ):
        robo = make_unit(UnitID.ROBOTICSFACILITY, (25.0, 25.0))
        bay = make_unit(UnitID.ROBOTICSBAY, (28.0, 25.0))
        bot = make_bot(
            time=420.0,
            minerals=400,
            vespene=300,
            supply_used=90,
            supply_cap=110,
            structures=[robo, bay],
            units=[make_unit(UnitID.IMMORTAL)]
            + [make_unit(UnitID.STALKER) for _ in range(8)],
            enemy_race=race,
        )
        bot._enemy_armored_light_supply = lambda a=armored_sup, l=light_sup: (a, l)
        bot._enemy_air_supply = lambda: 0.0
        bot.can_afford = lambda _uid: True
        bot.calculate_supply_cost = lambda uid: 6 if uid == UnitID.COLOSSUS else 4

        bot._train_robo_units(MIXED_ROBO_COMP)
        robo.train.assert_called_once_with(UnitID.IMMORTAL)


def test_a1_negative_light_heavy_stays_colossus_first() -> None:
    """A1 negative: pure Marines / Zerglings (low armored) stay Colossus-first."""
    for race in (Race.Zerg, Race.Terran):
        robo = make_unit(UnitID.ROBOTICSFACILITY, (25.0, 25.0))
        bay = make_unit(UnitID.ROBOTICSBAY, (28.0, 25.0))
        bot = make_bot(
            time=420.0,
            minerals=400,
            vespene=300,
            supply_used=90,
            supply_cap=110,
            structures=[robo, bay],
            units=[make_unit(UnitID.IMMORTAL)]
            + [make_unit(UnitID.STALKER) for _ in range(8)],
            enemy_race=race,
        )
        bot._enemy_armored_light_supply = lambda: (4.0, 20.0)
        bot._enemy_air_supply = lambda: 0.0
        bot.can_afford = lambda _uid: True
        bot.calculate_supply_cost = lambda uid: 6 if uid == UnitID.COLOSSUS else 4

        bot._train_robo_units(MIXED_ROBO_COMP)
        robo.train.assert_called_once_with(UnitID.COLOSSUS)


def test_a2_pvz_robobay_requires_three_immortals_vs_armored() -> None:
    """A2 positive: armored-dominant PvZ gates proactive RoboBay on >=3 Immortals."""
    th1 = make_unit(UnitID.NEXUS, (20.0, 20.0))
    th2 = make_unit(UnitID.NEXUS, (40.0, 20.0))
    th3 = make_unit(UnitID.NEXUS, (60.0, 20.0))
    robo = make_unit(UnitID.ROBOTICSFACILITY, (25.0, 25.0))

    bot_two = make_bot(
        time=320.0,
        townhalls=[th1, th2, th3],
        structures=[th1, th2, th3, robo],
        units=[make_unit(UnitID.IMMORTAL) for _ in range(2)],
        enemy_race=Race.Zerg,
    )
    bot_two._enemy_air_supply = lambda: 0.0
    assert bot_two._proactive_colossus_timing(armored=16.0, light=6.0) is False

    bot_three = make_bot(
        time=320.0,
        townhalls=[th1, th2, th3],
        structures=[th1, th2, th3, robo],
        units=[make_unit(UnitID.IMMORTAL) for _ in range(3)],
        enemy_race=Race.Zerg,
    )
    bot_three._enemy_air_supply = lambda: 0.0
    assert bot_three._proactive_colossus_timing(armored=16.0, light=6.0) is True


def test_a2_negative_light_heavy_pvz_still_builds_robobay() -> None:
    """A2 negative: light-dominant PvZ (Ling/Hydra) still triggers proactive RoboBay."""
    th1 = make_unit(UnitID.NEXUS, (20.0, 20.0))
    th2 = make_unit(UnitID.NEXUS, (40.0, 20.0))
    th3 = make_unit(UnitID.NEXUS, (60.0, 20.0))
    robo = make_unit(UnitID.ROBOTICSFACILITY, (25.0, 25.0))
    bot = make_bot(
        time=320.0,
        townhalls=[th1, th2, th3],
        structures=[th1, th2, th3, robo],
        units=[make_unit(UnitID.IMMORTAL)],
        enemy_race=Race.Zerg,
    )
    bot._enemy_air_supply = lambda: 0.0
    assert bot._proactive_colossus_timing(armored=4.0, light=12.0) is True


def test_a3_sequential_templar_archive_waits_for_robobay_branch() -> None:
    """A3 positive: active RoboBay with <2 Colossi and <450 gas defers TemplarArchive."""
    th1 = make_unit(UnitID.NEXUS, (20.0, 20.0))
    th2 = make_unit(UnitID.NEXUS, (40.0, 20.0))
    th3 = make_unit(UnitID.NEXUS, (60.0, 20.0))
    r1 = make_unit(UnitID.ROBOTICSFACILITY, (25.0, 25.0))
    r2 = make_unit(UnitID.ROBOTICSFACILITY, (28.0, 25.0))
    bay = make_unit(UnitID.ROBOTICSBAY, (32.0, 25.0))
    tc = make_unit(UnitID.TWILIGHTCOUNCIL, (30.0, 25.0))
    bot = make_bot(
        time=420.0,
        minerals=400,
        vespene=300,
        townhalls=[th1, th2, th3],
        structures=[th1, th2, th3, r1, r2, bay, tc],
        units=[make_unit(UnitID.COLOSSUS)]
        + [make_unit(UnitID.STALKER) for _ in range(12)],
        enemy_race=Race.Zerg,
    )
    bot._enemy_air_supply = lambda: 0.0
    plan = MacroPlan()
    bot._plan_scaling_and_late_tech(
        plan, MIXED_ROBO_COMP, Point2((20.0, 20.0)), True, False, True, 28.0, 0, 0
    )
    assert UnitID.TEMPLARARCHIVE not in _queued_structures(plan)


def test_a3_negative_colossi_gas_and_urgent_unlock_templar_archive() -> None:
    """A3 negative: 2 Colossi, >=450 gas, or urgent Muta threat still unlocks TemplarArchive."""
    def _run(colossi: int, vespene: int, mutas: int) -> list[UnitID]:
        th1 = make_unit(UnitID.NEXUS, (20.0, 20.0))
        th2 = make_unit(UnitID.NEXUS, (40.0, 20.0))
        th3 = make_unit(UnitID.NEXUS, (60.0, 20.0))
        r1 = make_unit(UnitID.ROBOTICSFACILITY, (25.0, 25.0))
        r2 = make_unit(UnitID.ROBOTICSFACILITY, (28.0, 25.0))
        bay = make_unit(UnitID.ROBOTICSBAY, (32.0, 25.0))
        tc = make_unit(UnitID.TWILIGHTCOUNCIL, (30.0, 25.0))
        enemy_dict = (
            {UnitID.MUTALISK: [make_unit(UnitID.MUTALISK) for _ in range(mutas)]}
            if mutas
            else {}
        )
        bot = make_bot(
            time=420.0,
            minerals=400,
            vespene=vespene,
            townhalls=[th1, th2, th3],
            structures=[th1, th2, th3, r1, r2, bay, tc],
            units=[make_unit(UnitID.COLOSSUS) for _ in range(colossi)]
            + [make_unit(UnitID.STALKER) for _ in range(12)],
            enemy_army_dict=enemy_dict,
            enemy_race=Race.Zerg,
        )
        bot._enemy_air_supply = lambda: float(mutas * 2)
        plan = MacroPlan()
        bot._plan_scaling_and_late_tech(
            plan, MIXED_ROBO_COMP, Point2((20.0, 20.0)), True, False, True, 28.0, 0, 0
        )
        return _queued_structures(plan)

    assert UnitID.TEMPLARARCHIVE in _run(colossi=2, vespene=300, mutas=0)
    assert UnitID.TEMPLARARCHIVE in _run(colossi=1, vespene=460, mutas=0)
    assert UnitID.TEMPLARARCHIVE in _run(colossi=0, vespene=200, mutas=5)

