"""Gate 2 Adversarial Challenger regression tests for ArchonBot micro skills & base helpers.

Covers:
1. Boundary & Geometry Probes (0/max/OOB/stacked coordinates, zero HP/shield max,
   empty playable_area, missing bot/state/effects/orders/enemy_structures).
2. Differential & Contract Probes (effective_range upgrade & is_mine gating,
   get_tick_damage_ledger write-gating across all 19 skills, Disruptor orb steering
   with two-ally flanking and surrounded/empty-enemy safety, DamageTracker & VelocityTracker
   same-tick dt==0.0 and partial-group safety, Adept Shade single-command invariant,
   Zealot non-storm danger preservation, Warp Prism unpathable-terrain unload safety,
   Phoenix map-corner kiting vs Mutalisks, Void Ray vs faster Corruptors, Carrier leash >11.2,
   ProbeSkill bot=None, Observer detection perimeter <=8.5).
3. Integrity & Non-Modification Checks (archon/benchmarks/micro_scores.json unmodified vs HEAD,
   no Micro Arena coupling or hardcoded scenario coordinates in archon/bot/skills/*.py).
"""

import ast
import asyncio
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
ARCHON_DIR = REPO_ROOT / "archon"
for p in (str(REPO_ROOT), str(ARCHON_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from sc2.ids.ability_id import AbilityId
from sc2.ids.buff_id import BuffId
from sc2.ids.effect_id import EffectId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.ids.upgrade_id import UpgradeId
from sc2.position import Point2, Rect

from bot.skills.base import (
    DISRUPTOR_NOVA_RADIUS,
    DamageTracker,
    VelocityTracker,
    can_shoot_target,
    collect_danger_effects,
    effective_range,
    get_tick_damage_ledger,
    safe_retreat_point,
)
from bot.skills.disruptor import NOVA_FRIENDLY_SAFE_DIST
from bot.skills.registry import build_skill_registry
from bot.skills.warp_prism import _safe_aa_retreat
from bot.types import Posture, SkillContext
from micro_arena.arena_bot import MicroArenaBot, Scenario
from micro_arena.opponent_bot import ArenaSharedState, MicroOpponentBot
from micro_arena.runner import load_scenarios
from archon.tests.test_combined_arms_acceptance import _MockUnit


def _make_bot(
    *,
    time: float = 10.0,
    game_loop: int = 100,
    playable_area: Rect | None = None,
    effects=None,
    upgrades=None,
    in_pathing_grid=None,
):
    pa = playable_area if playable_area is not None else Rect((0, 0, 64, 64))
    return SimpleNamespace(
        time=time,
        minerals=200,
        client=SimpleNamespace(game_step=4),
        state=SimpleNamespace(
            game_loop=game_loop,
            effects=[] if effects is None else effects,
            upgrades=set() if upgrades is None else upgrades,
        ),
        game_info=SimpleNamespace(playable_area=pa),
        in_pathing_grid=in_pathing_grid or (lambda _pt: True),
        already_pending_upgrade=lambda _u: 0.0,
        townhalls=[],
        enemy_structures=[],
    )


def _make_ctx(
    bot,
    units,
    enemies,
    *,
    allies=None,
    target=(30.0, 20.0),
    retreat=(10.0, 20.0),
    posture=Posture.ATTACK,
    in_arena=True,
) -> SkillContext:
    return SkillContext(
        bot=bot,
        units=list(units),
        allies=list(allies) if allies is not None else list(units),
        enemies=list(enemies),
        target=Point2(target),
        retreat_point=Point2(retreat),
        posture=posture,
        grid=None,
        air_grid=None,
        in_arena=in_arena,
    )


class BoundaryAndGeometryTests(unittest.TestCase):
    def test_extreme_and_degenerate_coordinates_and_zero_max_stats(self):
        _, by_name = build_skill_registry()
        scenarios = [
            ("zero_origin", (0.0, 0.0), (0.0, 0.0)),
            ("max_corner", (64.0, 64.0), (63.9, 63.9)),
            ("negative_oob", (-5.0, -5.0), (-2.0, -2.0)),
            ("positive_oob", (70.0, 70.0), (68.0, 68.0)),
            ("stacked_identical", (20.0, 20.0), (20.0, 20.0)),
        ]

        def strict_grid(pt: Point2) -> bool:
            assert 0 <= round(pt.x) < 64 and 0 <= round(pt.y) < 64, f"OOB grid query: {pt}"
            return True

        for label, upos, epos in scenarios:
            bot = _make_bot(in_pathing_grid=strict_grid)
            for name, skill in by_name.items():
                for ut in skill.unit_types:
                    u1 = _MockUnit(
                        ut, upos[0], upos[1], tag=1, is_mine=True,
                        hp=0.0, hp_max=0.0, shield=0.0, shield_max=0.0,
                    )
                    u2 = _MockUnit(ut, upos[0], upos[1], tag=2, is_mine=True)
                    e_g = _MockUnit(
                        UnitID.ROACH, epos[0], epos[1], tag=10, is_mine=False,
                        hp=0.0, hp_max=0.0, shield=0.0, shield_max=0.0,
                    )
                    e_a = _MockUnit(UnitID.MUTALISK, epos[0], epos[1], tag=11, is_mine=False)
                    with self.subTest(label=label, skill=name, unit=ut.name):
                        skill.execute(
                            _make_ctx(
                                bot,
                                [u1, u2],
                                [e_g, e_a],
                                target=epos,
                                retreat=(0.0, 0.0),
                            )
                        )

    def test_empty_playable_area_never_clamps_to_negative_oob(self):
        _, by_name = build_skill_registry()
        empty_pa = Rect((0, 0, 0, 0))
        bot = _make_bot(playable_area=empty_pa)

        stalker = _MockUnit(UnitID.STALKER, 20.0, 20.0, tag=1, is_mine=True)
        roach = _MockUnit(UnitID.ROACH, 22.0, 20.0, tag=10, is_mine=False)
        pt = safe_retreat_point(bot, stalker, [roach], 4.0, Point2((10.0, 20.0)))
        with self.subTest(case="safe_retreat_point"):
            self.assertGreaterEqual(pt.x, 0.0)
            self.assertGreaterEqual(pt.y, 0.0)

        obs = _MockUnit(UnitID.OBSERVER, 20.0, 20.0, tag=2, is_mine=True)
        dt = _MockUnit(UnitID.DARKTEMPLAR, 22.0, 20.0, tag=11, is_mine=False, is_cloaked=True, is_revealed=False)
        by_name["observer"].execute(_make_ctx(bot, [obs], [dt], target=(22.0, 20.0), retreat=(10.0, 20.0)))
        with self.subTest(case="observer_clamp_to_map"):
            self.assertTrue(obs.commands)
            dest = obs.commands[0][1]
            self.assertGreaterEqual(dest.x, 0.0)
            self.assertGreaterEqual(dest.y, 0.0)

    def test_missing_optional_attributes_across_all_19_skills(self):
        _, by_name = build_skill_registry()
        bot_configs = [
            ("bot_none", None),
            ("empty_ns", SimpleNamespace()),
            ("state_none", SimpleNamespace(time=10.0, state=None, client=None)),
            (
                "effects_and_lists_none",
                SimpleNamespace(
                    time=10.0,
                    state=SimpleNamespace(game_loop=10, effects=None, upgrades=None),
                    client=None,
                    enemy_structures=None,
                    townhalls=None,
                ),
            ),
        ]
        for label, bot_obj in bot_configs:
            for name, skill in by_name.items():
                for ut in skill.unit_types:
                    u = _MockUnit(ut, 20.0, 20.0, tag=1, is_mine=True)
                    del u.orders
                    e1 = _MockUnit(UnitID.ROACH, 22.0, 20.0, tag=10, is_mine=False)
                    e2 = _MockUnit(UnitID.MUTALISK, 22.0, 21.0, tag=11, is_mine=False)
                    e3 = _MockUnit(
                        UnitID.DARKTEMPLAR, 21.0, 20.0, tag=12, is_mine=False,
                        is_cloaked=True, is_revealed=False,
                    )
                    with self.subTest(label=label, skill=name, unit=ut.name):
                        skill.execute(
                            _make_ctx(
                                bot_obj,
                                [u],
                                [e1, e2, e3],
                                target=(25.0, 20.0),
                                retreat=(10.0, 20.0),
                                in_arena=False,
                            )
                        )


class DifferentialAndContractTests(unittest.TestCase):
    def test_effective_range_upgrades_and_is_mine_gating(self):
        bot_upg = SimpleNamespace(
            state=SimpleNamespace(
                upgrades={UpgradeId.PHOENIXRANGEUPGRADE, UpgradeId.EXTENDEDTHERMALLANCE}
            )
        )
        bot_no_upg = SimpleNamespace(state=SimpleNamespace(upgrades=set()))

        muta = _MockUnit(UnitID.MUTALISK, 15.0, 10.0, tag=10, is_mine=False)
        roach = _MockUnit(UnitID.ROACH, 15.0, 10.0, tag=11, is_mine=False)

        phx_mine = _MockUnit(UnitID.PHOENIX, 10.0, 10.0, tag=1, is_mine=True)
        phx_mine._bot_object = bot_no_upg
        self.assertAlmostEqual(effective_range(phx_mine, muta), 5.0 + phx_mine.radius + muta.radius)

        phx_mine._bot_object = bot_upg
        self.assertAlmostEqual(effective_range(phx_mine, muta), 7.0 + phx_mine.radius + muta.radius)

        # Enemy Phoenix must NEVER read our bot's upgrades even if _bot_object is attached
        phx_enemy = _MockUnit(UnitID.PHOENIX, 10.0, 10.0, tag=2, is_mine=False)
        phx_enemy._bot_object = bot_upg
        self.assertAlmostEqual(effective_range(phx_enemy, muta), 5.0 + phx_enemy.radius + muta.radius)

        col_mine = _MockUnit(UnitID.COLOSSUS, 10.0, 10.0, tag=3, is_mine=True)
        col_mine._bot_object = bot_no_upg
        self.assertAlmostEqual(effective_range(col_mine, roach), 7.0 + col_mine.radius + roach.radius)

        col_mine._bot_object = bot_upg
        self.assertAlmostEqual(effective_range(col_mine, roach), 9.0 + col_mine.radius + roach.radius)
        # Extended Thermal Lance does not apply to air
        self.assertAlmostEqual(effective_range(col_mine, muta), 0.0 + col_mine.radius + muta.radius)

        col_enemy = _MockUnit(UnitID.COLOSSUS, 10.0, 10.0, tag=4, is_mine=False)
        col_enemy._bot_object = bot_upg
        self.assertAlmostEqual(effective_range(col_enemy, roach), 7.0 + col_enemy.radius + roach.radius)

    def test_tick_damage_ledger_write_gating_all_19_skills(self):
        _, by_name = build_skill_registry()
        for name, skill in sorted(by_name.items()):
            # 1. Out of range (dist=12.0 for <=10-range units, 16.0 for Tempest)
            bot_oor = _make_bot(game_loop=100)
            u_oor = _MockUnit(skill.unit_types[0], 20.0, 20.0, tag=1, is_mine=True)
            if name == "oracle":
                u_oor.buffs.add(BuffId.ORACLEWEAPON)
            dist = 16.0 if name == "tempest" else 12.0
            e_g = _MockUnit(UnitID.ROACH, 20.0 + dist, 20.0, tag=101, is_mine=False)
            e_a = _MockUnit(UnitID.CORRUPTOR, 20.0 + dist, 20.0, tag=102, is_mine=False)
            skill.execute(_make_ctx(bot_oor, [u_oor], [e_g, e_a], target=(20.0 + dist, 20.0)))
            with self.subTest(skill=name, mode="out_of_range", dist=dist):
                self.assertEqual(
                    get_tick_damage_ledger(bot_oor),
                    {},
                    f"{name} poisoned ledger while out of range (dist={dist})",
                )

            # 2. On weapon cooldown (weapon_cooldown=15.0)
            bot_cd = _make_bot(game_loop=101)
            u_cd = _MockUnit(skill.unit_types[0], 20.0, 20.0, tag=2, is_mine=True, weapon_cooldown=15.0)
            if name == "oracle":
                u_cd.buffs.add(BuffId.ORACLEWEAPON)
            e_g2 = _MockUnit(UnitID.ROACH, 22.0, 20.0, tag=103, is_mine=False)
            e_a2 = _MockUnit(UnitID.CORRUPTOR, 22.0, 20.0, tag=104, is_mine=False)
            skill.execute(_make_ctx(bot_cd, [u_cd], [e_g2, e_a2], target=(22.0, 20.0)))
            with self.subTest(skill=name, mode="on_cooldown"):
                self.assertEqual(
                    get_tick_damage_ledger(bot_cd),
                    {},
                    f"{name} poisoned ledger while on weapon_cooldown=15.0",
                )

    def test_carrier_walking_in_outside_launch_range_does_not_poison_ledger(self):
        _, by_name = build_skill_registry()
        bot = _make_bot(game_loop=105)
        bot.minerals = 0
        car = _MockUnit(UnitID.CARRIER, 20.0, 20.0, tag=1, is_mine=True, weapon_cooldown=0.0)
        # dist=10.2 > Carrier launch range (8.0 + 1.25 + 0.625 = 9.875); Interceptors not yet launched
        cor = _MockUnit(UnitID.CORRUPTOR, 30.2, 20.0, tag=101, is_mine=False)
        by_name["carrier"].execute(_make_ctx(bot, [car], [cor], target=(30.2, 20.0)))
        self.assertEqual(get_tick_damage_ledger(bot), {})

    def test_disruptor_orb_two_ally_flank_and_surrounded_and_no_enemy_safety(self):
        _, by_name = build_skill_registry()
        skill = by_name["disruptor"]

        # Two allies flanking enemy on opposite sides -> zero friendly fire vs BOTH allies
        for gap in (1.5, 1.2, 0.8, 0.4):
            orb = _MockUnit(UnitID.DISRUPTORPHASED, 22.0, 20.0, tag=1, is_mine=True)
            a1 = _MockUnit(UnitID.ZEALOT, 26.0 - gap, 20.0, tag=2, is_mine=True)
            a2 = _MockUnit(UnitID.ZEALOT, 26.0 + gap, 20.0, tag=3, is_mine=True)
            enemy = _MockUnit(UnitID.ROACH, 26.0, 20.0, tag=10, is_mine=False)
            bot = _make_bot(game_loop=200)
            skill.execute(_make_ctx(bot, [orb], [enemy], allies=[orb, a1, a2], target=(26.0, 20.0)))
            with self.subTest(case="two_ally_flank", gap=gap):
                self.assertEqual(orb.commands[0][0], "move")
                dest = orb.commands[0][1]
                self.assertGreaterEqual(dest.distance_to(a1.position), NOVA_FRIENDLY_SAFE_DIST)
                self.assertGreaterEqual(dest.distance_to(a2.position), NOVA_FRIENDLY_SAFE_DIST)

        # Surrounded at enemy centroid (ctx.target == orb.position): must still evacuate allies
        orb_box = _MockUnit(UnitID.DISRUPTORPHASED, 26.0, 20.0, tag=4, is_mine=True)
        allies_box = [
            _MockUnit(UnitID.ZEALOT, 26.0 + dx, 20.0 + dy, tag=20 + i, is_mine=True)
            for i, (dx, dy) in enumerate(((1.0, 0.0), (-1.0, 0.0), (0.0, 1.0), (0.0, -1.0)))
        ]
        enemy_box = _MockUnit(UnitID.ROACH, 26.0, 20.0, tag=30, is_mine=False)
        bot_box = _make_bot(game_loop=201)
        skill.execute(
            _make_ctx(bot_box, [orb_box], [enemy_box], allies=[orb_box, *allies_box], target=(26.0, 20.0))
        )
        with self.subTest(case="surrounded_target_eq_orb"):
            self.assertEqual(orb_box.commands[0][0], "move")
            dest_box = orb_box.commands[0][1]
            for ally in allies_box:
                self.assertGreaterEqual(dest_box.distance_to(ally.position), NOVA_FRIENDLY_SAFE_DIST)

        # Ground enemies eliminated mid-flight while orb sits next to allies: must steer away from allies
        orb_idle = _MockUnit(UnitID.DISRUPTORPHASED, 26.0, 20.0, tag=5, is_mine=True)
        ally_l = _MockUnit(UnitID.ZEALOT, 25.5, 20.0, tag=40, is_mine=True)
        ally_r = _MockUnit(UnitID.ZEALOT, 26.5, 20.0, tag=41, is_mine=True)
        bot_empty = _make_bot(game_loop=202)
        skill.execute(_make_ctx(bot_empty, [orb_idle], [], allies=[orb_idle, ally_l, ally_r], target=(26.0, 20.0)))
        with self.subTest(case="no_ground_enemies_in_flight"):
            self.assertTrue(orb_idle.commands, "Orb in flight near allies must steer away when enemies=[]")
            self.assertEqual(orb_idle.commands[0][0], "move")
            self.assertGreaterEqual(orb_idle.commands[0][1].distance_to(ally_l.position), NOVA_FRIENDLY_SAFE_DIST)
            self.assertGreaterEqual(orb_idle.commands[0][1].distance_to(ally_r.position), NOVA_FRIENDLY_SAFE_DIST)

    def test_damage_and_velocity_trackers_same_tick_double_dispatch_and_partial_groups(self):
        dmg = DamageTracker()
        u1 = _MockUnit(UnitID.STALKER, 10.0, 10.0, tag=1, hp=80.0, shield=80.0)
        u2 = _MockUnit(UnitID.STALKER, 12.0, 10.0, tag=2, hp=80.0, shield=80.0)

        dmg.update([u1], 10.0)
        dmg.update([u2], 10.0)
        u1.shield = 50.0
        u2.shield = 60.0
        self.assertAlmostEqual(dmg.update([u1], 10.2)[1], 30.0)
        self.assertAlmostEqual(dmg.update([u2], 10.2)[2], 20.0)
        # Same-tick partial dispatch omitting u1 must preserve u1's recently_hit state
        dmg.update([u2], 10.2)
        self.assertTrue(dmg.recently_hit(1, 10.2))
        self.assertTrue(dmg.recently_hit(2, 10.2))

        vel = VelocityTracker()
        e1 = _MockUnit(UnitID.ZERGLING, 20.0, 20.0, tag=10)
        e2 = _MockUnit(UnitID.ZERGLING, 22.0, 20.0, tag=11)
        vel.update([e1, e2], 10.0)
        e1.position = Point2((21.0, 20.0))
        e2.position = Point2((22.0, 21.0))
        v_first = vel.update([e1, e2], 10.25)
        self.assertAlmostEqual(v_first[10][0], 4.0)
        self.assertAlmostEqual(v_first[11][1], 4.0)

        # Same-tick dt==0.0 partial dispatch must not zero cached velocity or drop missing tags
        v_partial = vel.update([e1], 10.25)
        self.assertAlmostEqual(v_partial[10][0], 4.0)
        v_full = vel.update([e1, e2], 10.25)
        self.assertAlmostEqual(v_full[10][0], 4.0)
        self.assertAlmostEqual(v_full[11][1], 4.0)

    def test_adept_shade_not_overwritten_by_cooldown_move_same_tick(self):
        _, by_name = build_skill_registry()
        ad = _MockUnit(
            UnitID.ADEPT, 20.0, 20.0, tag=1, is_mine=True,
            hp=70.0, hp_max=70.0, shield=10.0, shield_max=70.0, weapon_cooldown=14.0,
        )
        lings = [
            _MockUnit(UnitID.ZERGLING, 21.5, 20.0 + dy, tag=10 + i, is_mine=False)
            for i, dy in enumerate((-0.8, 0.0, 0.8))
        ]
        bot = _make_bot(game_loop=300)
        by_name["adept"].execute(_make_ctx(bot, [ad], lings, target=(25.0, 20.0), retreat=(10.0, 20.0)))
        self.assertEqual(
            len(ad.commands),
            1,
            f"Adept issued multiple orders in same tick (overwriting Shade): {ad.commands}",
        )
        self.assertEqual(ad.commands[0][0], AbilityId.ADEPTPHASESHIFT_ADEPTPHASESHIFT)

    def test_adept_out_of_range_fallback_never_targets_disruptor_orb(self):
        _, by_name = build_skill_registry()
        skill = by_name["adept"]

        # Closer DISRUPTORPHASED orb (dist=5.5) vs further Roach (dist=9.0), both out of Adept range:
        # Adept must ignore the invulnerable orb and target the Roach.
        ad = _MockUnit(UnitID.ADEPT, 20.0, 20.0, tag=1, is_mine=True)
        nova = _MockUnit(UnitID.DISRUPTORPHASED, 25.5, 20.0, tag=99, is_mine=False)
        roach = _MockUnit(UnitID.ROACH, 29.0, 20.0, tag=10, is_mine=False)
        bot = _make_bot(game_loop=301)
        skill.execute(_make_ctx(bot, [ad], [nova, roach], target=(29.0, 20.0)))
        self.assertEqual(ad.commands, [("attack", roach)])

        # When ONLY a DISRUPTORPHASED orb exists in ctx.enemies, Adept never attacks the orb unit
        ad2 = _MockUnit(UnitID.ADEPT, 20.0, 20.0, tag=2, is_mine=True)
        bot2 = _make_bot(game_loop=302)
        skill.execute(_make_ctx(bot2, [ad2], [nova], target=(30.0, 20.0)))
        for cmd in ad2.commands:
            self.assertNotEqual(cmd[1], nova)

    def test_zealot_friendly_storm_filter_preserves_bile_at_same_coordinate(self):
        _, by_name = build_skill_registry()
        z = _MockUnit(UnitID.ZEALOT, 20.0, 20.0, tag=1, is_mine=True, weapon_cooldown=10.0)
        ht = _MockUnit(UnitID.HIGHTEMPLAR, 15.0, 20.0, tag=2, is_mine=True)
        storm = SimpleNamespace(id=EffectId.PSISTORMPERSISTENT, positions=[Point2((20.1, 20.0))])
        bile = SimpleNamespace(id=EffectId.RAVAGERCORROSIVEBILECP, positions=[Point2((20.1, 20.0))])
        bot = _make_bot(game_loop=310, effects=[storm, bile])
        ling = _MockUnit(UnitID.ZERGLING, 22.5, 20.0, tag=10, is_mine=False)
        by_name["zealot"].execute(_make_ctx(bot, [z], [ling], allies=[z, ht], target=(22.5, 20.0)))
        self.assertEqual(z.commands[0][0], "move", "Zealot failed to dodge Corrosive Bile sharing coordinates with Storm")
        self.assertGreater(z.commands[0][1].distance_to(Point2((20.1, 20.0))), 1.25 + z.radius)

    def test_warp_prism_unload_over_unpathable_terrain_with_ground_threats(self):
        _, by_name = build_skill_registry()
        skill = by_name["warp_prism"]
        wp = _MockUnit(UnitID.WARPPRISM, 5.0, 20.0, tag=1, is_mine=True, cargo_used=4)
        wp.cargo_max = 8
        skill._picked_at[1] = 9.0
        roach = _MockUnit(UnitID.ROACH, 8.0, 20.0, tag=10, is_mine=False)
        roach.ground_range = 4.0
        bot = _make_bot(game_loop=320, in_pathing_grid=lambda pt: pt.x >= 10.0)
        skill.execute(_make_ctx(bot, [wp], [roach], target=(8.0, 20.0), retreat=(12.0, 20.0)))
        self.assertEqual(wp.commands[0][0], AbilityId.UNLOADALLAT_WARPPRISM)
        drop_pt = wp.commands[0][1]
        self.assertTrue(
            bot.in_pathing_grid(drop_pt),
            f"WarpPrism unloaded onto unpathable point {drop_pt}",
        )

    def test_phoenix_corner_kiting_voidray_vs_corruptors_carrier_leash_probe_observer(self):
        _, by_name = build_skill_registry()

        # 1. Phoenix at map corner vs Mutalisks stays inside playable_area
        for corner, muta_pos in [((0.0, 0.0), (3.0, 3.0)), ((64.0, 64.0), (61.0, 61.0))]:
            bot_phx = _make_bot(upgrades={UpgradeId.PHOENIXRANGEUPGRADE})
            phx = _MockUnit(UnitID.PHOENIX, corner[0], corner[1], tag=1, is_mine=True)
            phx._bot_object = bot_phx
            muta = _MockUnit(UnitID.MUTALISK, muta_pos[0], muta_pos[1], tag=10, is_mine=False)
            muta.air_range = 3.0
            muta.can_attack_air = True
            by_name["phoenix"].execute(_make_ctx(bot_phx, [phx], [muta], target=muta_pos, retreat=corner))
            self.assertEqual(phx.commands[0][0], "move")
            dest = phx.commands[0][1]
            self.assertTrue(0.0 <= dest.x < 64.0 and 0.0 <= dest.y < 64.0, f"OOB corner kite: {dest}")

        # 2. Void Ray vs swarm of faster Corruptors never breaks beam
        vr_skill = by_name["void_ray"]
        vr = _MockUnit(UnitID.VOIDRAY, 20.0, 20.0, tag=1, is_mine=True, hp=140.0, hp_max=150.0, shield=10.0, shield_max=100.0)
        vr.buffs.add(BuffId.VOIDRAYSWARMDAMAGEBOOST)
        vr.real_speed = 2.89
        cors = []
        for i in range(7):
            c = _MockUnit(UnitID.CORRUPTOR, 25.5, 18.0 + i * 0.6, tag=10 + i, is_mine=False)
            c.real_speed = 4.725
            c.air_range = 6.0
            c.can_attack_air = True
            c.is_armored = True
            cors.append(c)
        bot_vr = _make_bot(time=10.0, game_loop=10)
        vr_skill.execute(_make_ctx(bot_vr, [vr], cors, target=(25.5, 20.0)))
        bot_vr.time = 10.2
        bot_vr.state.game_loop = 14
        vr.shield = 5.0
        vr.commands.clear()
        vr_skill.execute(_make_ctx(bot_vr, [vr], cors, target=(25.5, 20.0)))
        self.assertEqual(vr.commands[-1][0], "attack")

        # 3. Carrier beyond 11.2 leash immediately re-attacks
        car_skill = by_name["carrier"]
        car = _MockUnit(UnitID.CARRIER, 20.0, 20.0, tag=1, is_mine=True)
        car_target = _MockUnit(UnitID.HYDRALISK, 31.5, 20.0, tag=10, is_mine=False)
        bot_car = _make_bot(time=10.6, game_loop=20)
        bot_car.minerals = 0
        car_skill._launched_at[1] = 10.0
        car_skill.execute(_make_ctx(bot_car, [car], [car_target], target=(31.5, 20.0)))
        self.assertEqual(car.commands[-1], ("attack", car_target))

        # 4. ProbeSkill with ctx.bot=None
        p_inj = _MockUnit(UnitID.PROBE, 12.0, 20.0, tag=1, hp=5.0, hp_max=20.0, shield=0.0, shield_max=20.0)
        p_ok = [_MockUnit(UnitID.PROBE, 10.5 + i * 0.2, 20.0, tag=2 + i) for i in range(8)]
        lings = [_MockUnit(UnitID.ZERGLING, 13.5, 20.0 + i * 0.5, tag=50 + i, is_mine=False) for i in range(3)]
        by_name["probe"].execute(_make_ctx(None, [p_inj, *p_ok], lings, target=(20.0, 20.0), retreat=(10.0, 20.0)))
        self.assertEqual(p_inj.commands[0][0], "move")
        self.assertEqual(sum(1 for p in p_ok if p.commands and p.commands[0][0] == "attack"), 4)

        # 5. Observer detection perimeter <= 8.5 from cloaked anchor
        obs = _MockUnit(UnitID.OBSERVER, 10.0, 20.0, tag=1, is_mine=True)
        stalker = _MockUnit(UnitID.STALKER, 12.0, 20.0, tag=2, is_mine=True)
        dt = _MockUnit(UnitID.DARKTEMPLAR, 25.0, 20.0, tag=10, is_mine=False, is_cloaked=True, is_revealed=False)
        bot_obs = _make_bot(game_loop=30)
        by_name["observer"].execute(_make_ctx(bot_obs, [obs], [dt], allies=[obs, stalker], target=(25.0, 20.0)))
        self.assertLessEqual(obs.commands[0][1].distance_to(dt.position), 8.5)

    def test_nova_only_enemies_not_shootable_but_flagged_and_dodged_plus_cleanup_sync(self):
        _, by_name = build_skill_registry()
        bot = _make_bot(game_loop=400)
        nova = _MockUnit(UnitID.DISRUPTORPHASED, 20.5, 20.0, tag=99, is_mine=False)

        for ut in (
            UnitID.ARCHON,
            UnitID.COLOSSUS,
            UnitID.SENTRY,
            UnitID.HIGHTEMPLAR,
            UnitID.WARPPRISM,
            UnitID.STALKER,
            UnitID.ZEALOT,
            UnitID.IMMORTAL,
        ):
            u = _MockUnit(ut, 20.0, 20.0, tag=1, is_mine=True)
            with self.subTest(can_shoot=ut.name):
                self.assertFalse(can_shoot_target(u, nova))

        zones = collect_danger_effects(bot, [nova], include_novas=True)
        self.assertEqual(len(zones), 1)
        self.assertEqual(zones[0][0], nova.position)
        self.assertAlmostEqual(zones[0][1], DISRUPTOR_NOVA_RADIUS)

        for skill_name, ut in (
            ("archon", UnitID.ARCHON),
            ("colossus", UnitID.COLOSSUS),
            ("sentry", UnitID.SENTRY),
            ("high_templar", UnitID.HIGHTEMPLAR),
        ):
            u = _MockUnit(ut, 20.0, 20.0, tag=2, is_mine=True)
            by_name[skill_name].execute(_make_ctx(bot, [u], [nova], target=(30.0, 20.0)))
            with self.subTest(nova_dodge=skill_name):
                self.assertTrue(u.commands)
                self.assertEqual(u.commands[0][0], "move")
                self.assertGreater(
                    u.commands[0][1].distance_to(nova.position),
                    DISRUPTOR_NOVA_RADIUS + u.radius,
                )

        # WarpPrism with cargo=4 unloads outside active Nova when only Nova is in ctx.enemies
        wp_skill = by_name["warp_prism"]
        wp = _MockUnit(UnitID.WARPPRISM, 20.0, 20.0, tag=3, is_mine=True, cargo_used=4)
        wp.cargo_max = 8
        wp_skill._picked_at[3] = 9.0
        wp_skill.execute(_make_ctx(bot, [wp], [nova], target=(30.0, 20.0)))
        self.assertEqual(wp.commands[0][0], AbilityId.UNLOADALLAT_WARPPRISM)
        self.assertGreater(wp.commands[0][1].distance_to(nova.position), DISRUPTOR_NOVA_RADIUS + 0.5)

        # MicroArenaBot / MicroOpponentBot CLEANUP sync kills P2 non-base units even when P1 sees 0 enemies
        shared = ArenaSharedState()
        sc = Scenario(name="sync_probe", skill="stalker", our_units={"stalker": 1}, enemy_units={"roach": 1})
        arena = MicroArenaBot([sc], Path("/tmp/unused_challenger.json"), shared=shared)
        opp = MicroOpponentBot(shared=shared)

        killed_p2: list[int] = []
        created_cmds: list = []

        async def _p1_kill(_tags):
            return None

        async def _p1_create(cmds):
            created_cmds.extend(cmds)

        async def _p2_kill(tags):
            killed_p2.extend(tags)

        arena.client = SimpleNamespace(debug_kill_unit=_p1_kill, debug_create_unit=_p1_create)
        arena.in_pathing_grid = lambda _pt: True
        arena._arena_center = Point2((32.0, 32.0))
        opp.client = SimpleNamespace(debug_kill_unit=_p2_kill)
        opp.calculate_unit_value = lambda _ut: SimpleNamespace(minerals=75, vespene=25)

        p2_roach = _MockUnit(UnitID.ROACH, 50.0, 50.0, tag=201, is_mine=True)
        p2_nexus = _MockUnit(UnitID.NEXUS, 10.0, 10.0, tag=202, is_mine=True)
        opp.units = [p2_roach, p2_nexus]
        opp.structures = []
        opp._update_shared_telemetry()
        self.assertEqual(shared.p2_unit_count, 1)

        arena.units = []
        arena.enemy_units = []
        arena.enemy_structures = []
        arena._phase = "CLEANUP"
        arena._wait_until_iter = 0

        async def _run_sync():
            await arena.on_step(10)
            self.assertTrue(shared.cleanup_needed)
            self.assertEqual(arena._phase, "CLEANUP")

            await opp.on_step(10)
            self.assertEqual(killed_p2, [201])

            opp.units = [p2_nexus]
            await opp.on_step(11)
            self.assertEqual(shared.p2_unit_count, 0)

            await arena.on_step(15)
            self.assertFalse(shared.cleanup_needed)
            self.assertEqual(arena._phase, "SETTLE")
            self.assertTrue(created_cmds)

        asyncio.run(_run_sync())

    def test_stalker_disruptor_nova_only_and_combined_plus_warp_prism_safe_aa_retreat(self):
        _, by_name = build_skill_registry()
        nova = _MockUnit(UnitID.DISRUPTORPHASED, 20.5, 20.0, tag=99, is_mine=False)
        roach = _MockUnit(UnitID.ROACH, 24.0, 20.0, tag=10, is_mine=False)

        # StalkerSkill: ONLY DISRUPTORPHASED -> inside dodges, outside never targets orb
        st_in = _MockUnit(UnitID.STALKER, 20.0, 20.0, tag=1, is_mine=True)
        st_out = _MockUnit(UnitID.STALKER, 15.0, 20.0, tag=2, is_mine=True)
        by_name["stalker"].execute(
            _make_ctx(_make_bot(game_loop=500), [st_in, st_out], [nova], target=(25.0, 20.0))
        )
        self.assertEqual(st_in.commands[0][0], "move")
        self.assertGreater(st_in.commands[0][1].distance_to(nova.position), DISRUPTOR_NOVA_RADIUS + st_in.radius)
        self.assertEqual(st_out.commands[0], ("attack", Point2((25.0, 20.0))))

        # StalkerSkill: DISRUPTORPHASED + Roach -> inside dodges, outside shoots Roach
        st_in2 = _MockUnit(UnitID.STALKER, 20.0, 20.0, tag=3, is_mine=True)
        st_out2 = _MockUnit(UnitID.STALKER, 18.0, 20.0, tag=4, is_mine=True)
        by_name["stalker"].execute(
            _make_ctx(_make_bot(game_loop=501), [st_in2, st_out2], [nova, roach], target=(24.0, 20.0))
        )
        self.assertEqual(st_in2.commands[0][0], "move")
        self.assertEqual(st_out2.commands[0], ("attack", roach))

        # DisruptorSkill: ONLY DISRUPTORPHASED -> inside dodges, outside never casts onto enemy orb
        dis_in = _MockUnit(UnitID.DISRUPTOR, 20.0, 20.0, tag=5, is_mine=True)
        dis_out = _MockUnit(UnitID.DISRUPTOR, 12.0, 20.0, tag=6, is_mine=True)
        by_name["disruptor"].execute(
            _make_ctx(_make_bot(game_loop=502), [dis_in, dis_out], [nova], target=(25.0, 20.0))
        )
        self.assertEqual(dis_in.commands[0][0], "move")
        self.assertGreater(dis_in.commands[0][1].distance_to(nova.position), DISRUPTOR_NOVA_RADIUS + dis_in.radius)
        self.assertEqual(dis_out.commands[0][0], "move")

        # DisruptorSkill: DISRUPTORPHASED + Roach -> inside dodges, outside fires Nova at Roach
        dis_in2 = _MockUnit(UnitID.DISRUPTOR, 20.0, 20.0, tag=7, is_mine=True)
        dis_out2 = _MockUnit(UnitID.DISRUPTOR, 16.0, 20.0, tag=8, is_mine=True)
        by_name["disruptor"].execute(
            _make_ctx(_make_bot(game_loop=503), [dis_in2, dis_out2], [nova, roach], target=(24.0, 20.0))
        )
        self.assertEqual(dis_in2.commands[0][0], "move")
        self.assertEqual(dis_out2.commands[0][0], AbilityId.EFFECT_PURIFICATIONNOVA)
        self.assertLess(dis_out2.commands[0][1].distance_to(roach.position), 1.0)

        # WarpPrismSkill._safe_aa_retreat near map edges, corners, and empty playable_area
        wp_edge = _MockUnit(UnitID.WARPPRISM, 1.0, 20.0, tag=10, is_mine=True)
        aa = _MockUnit(UnitID.VIKINGFIGHTER, 4.0, 20.0, tag=20, is_mine=False)
        pt_edge = _safe_aa_retreat(_make_bot(), wp_edge, [aa], 6.0, Point2((10.0, 20.0)))
        self.assertTrue(0.0 <= pt_edge.x < 64.0 and 0.0 <= pt_edge.y < 64.0)

        wp_corner = _MockUnit(UnitID.WARPPRISM, 63.5, 63.5, tag=11, is_mine=True)
        aa_corner = _MockUnit(UnitID.VIKINGFIGHTER, 60.0, 60.0, tag=21, is_mine=False)
        pt_corner = _safe_aa_retreat(_make_bot(), wp_corner, [aa_corner], 6.0, Point2((32.0, 32.0)))
        self.assertTrue(0.0 <= pt_corner.x < 64.0 and 0.0 <= pt_corner.y < 64.0)

        # Empty playable_area does not raise or produce NaN
        pt_empty = _safe_aa_retreat(_make_bot(playable_area=Rect((0, 0, 0, 0))), wp_edge, [aa], 6.0, Point2((10.0, 20.0)))
        self.assertIsInstance(pt_empty, Point2)


class IntegrityAndNonModificationTests(unittest.TestCase):
    def test_benchmarks_unmodified_and_no_scenario_hardcoding_or_magic_coords(self):
        scenarios = load_scenarios()
        scenario_names = {sc.name for sc in scenarios}
        self.assertGreater(len(scenario_names), 0)

        skills_dir = ARCHON_DIR / "bot" / "skills"
        for py_path in sorted(skills_dir.glob("*.py")):
            text = py_path.read_text(encoding="utf-8")
            for forbidden in ("micro_arena", "spawn_distance", "enemy_scale", "opponent_bot", "arena_bot"):
                self.assertNotIn(forbidden, text, f"{py_path.name} references {forbidden}")
            for sc_name in scenario_names:
                self.assertNotIn(sc_name, text, f"{py_path.name} hardcodes scenario {sc_name}")

            tree = ast.parse(text, filename=str(py_path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    fn_name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
                    if fn_name == "Point2" and node.args and isinstance(node.args[0], ast.Tuple):
                        elts = node.args[0].elts
                        if all(isinstance(el, ast.Constant) and isinstance(el.value, (int, float)) for el in elts):
                            vals = [el.value for el in elts]
                            self.assertIn(
                                vals,
                                ([0, 0], [0.0, 0.0]),
                                f"{py_path.name}:{node.lineno} contains hardcoded Point2({vals})",
                            )

        diff_proc = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "diff", "--quiet", "HEAD", "--", "archon/benchmarks/micro_scores.json"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(diff_proc.returncode, 0, "archon/benchmarks/micro_scores.json modified vs HEAD")


if __name__ == "__main__":
    unittest.main()
