"""Unit tests for Milestone M4 skills (Archon, Colossus, Sentry, High Templar, Disruptor, Warp Prism, Observer, Probe)."""

from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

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

from bot.types import Posture, SkillContext


def _fake_unit(
    ut: UnitID,
    x: float,
    y: float,
    *,
    tag: int = 1,
    hp: float = 100.0,
    hp_max: float = 100.0,
    shield: float = 0.0,
    shield_max: float = 0.0,
    is_flying: bool = False,
    ground_range: float = 6.0,
    air_range: float = 6.0,
    can_attack_ground: bool = True,
    can_attack_air: bool = True,
    can_attack: bool = True,
    radius: float = 0.6,
    is_light: bool = False,
    is_armored: bool = False,
    is_biological: bool = False,
    is_massive: bool = False,
    weapon_cooldown: float = 0.0,
    energy: float = 0.0,
):
    pos = Point2((x, y))
    cmds: list = []
    u = SimpleNamespace(
        tag=tag,
        type_id=ut,
        position=pos,
        health=hp,
        health_max=hp_max,
        shield=shield,
        shield_max=shield_max,
        health_percentage=hp / max(1.0, hp_max),
        shield_percentage=(shield / shield_max) if shield_max > 0 else 1.0,
        is_flying=is_flying,
        is_cloaked=False,
        is_burrowed=False,
        is_revealed=True,
        is_structure=False,
        is_mine=True,
        ground_range=ground_range,
        air_range=air_range,
        can_attack_ground=can_attack_ground,
        can_attack_air=can_attack_air,
        can_attack=can_attack,
        radius=radius,
        is_light=is_light,
        is_armored=is_armored,
        is_biological=is_biological,
        is_massive=is_massive,
        weapon_cooldown=weapon_cooldown,
        attack_upgrade_level=0,
        armor=0,
        armor_upgrade_level=0,
        shield_upgrade_level=0,
        energy=energy,
        real_speed=4.0,
        orders=(),
        has_buff=lambda _b: False,
        move=lambda pt: cmds.append(("move", pt)),
        attack=lambda t: cmds.append(("attack", t)),
        cmds=cmds,
    )
    u.distance_to = lambda other: pos.distance_to(other.position if hasattr(other, "position") else other)
    return u


class _CallableUnit:
    def __init__(self, u):
        self._u = u

    def __getattr__(self, name):
        return getattr(self._u, name)

    def __call__(self, ability, target=None):
        self._u.cmds.append((ability, target))


def _make_bot(time: float = 10.0, game_loop: int = 200, effects=None, upgrades=None):
    return SimpleNamespace(
        time=time,
        client=SimpleNamespace(game_step=4),
        state=SimpleNamespace(game_loop=game_loop, effects=effects or [], upgrades=upgrades or set()),
        game_info=SimpleNamespace(playable_area=Rect((0, 0, 64, 64))),
        in_pathing_grid=lambda pt: 0.0 <= pt.x < 64.0 and 0.0 <= pt.y < 64.0,
        enemy_structures=[],
        townhalls=[],
    )


def _ctx(bot, units, allies, enemies, target=(30.0, 20.0), retreat=(10.0, 20.0)):
    return SkillContext(
        bot=bot,
        units=units,
        allies=allies,
        enemies=enemies,
        target=Point2(target),
        retreat_point=Point2(retreat),
        posture=Posture.ATTACK,
        grid=None,
        air_grid=None,
        in_arena=True,
    )


class ArchonM4Tests(unittest.TestCase):
    def test_archon_splash_ledger_spreads_volleys_and_snipes_baneling(self):
        from bot.skills.archon import ArchonSkill

        a1 = _fake_unit(UnitID.ARCHON, 20.0, 20.0, tag=1, hp=10.0, hp_max=10.0, shield=350.0, shield_max=350.0, ground_range=3.0, air_range=3.0, radius=1.125)
        a2 = _fake_unit(UnitID.ARCHON, 20.0, 23.8, tag=2, hp=10.0, hp_max=10.0, shield=350.0, shield_max=350.0, ground_range=3.0, air_range=3.0, radius=1.125)

        # Clump 1: 2 Zerglings (35 HP each -> 1 Archon splash shot kills both!)
        l1 = _fake_unit(UnitID.ZERGLING, 23.0, 20.0, tag=10, hp=35.0, hp_max=35.0, ground_range=0.1, radius=0.375, is_light=True, is_biological=True)
        l2 = _fake_unit(UnitID.ZERGLING, 23.4, 20.2, tag=11, hp=35.0, hp_max=35.0, ground_range=0.1, radius=0.375, is_light=True, is_biological=True)
        # Clump 2: Baneling at 3.2 distance
        b1 = _fake_unit(UnitID.BANELING, 23.2, 23.8, tag=12, hp=30.0, hp_max=30.0, ground_range=0.1, radius=0.375, is_biological=True)

        bot = _make_bot(game_loop=100)
        ArchonSkill().execute(_ctx(bot, [a1, a2], [a1, a2], [l1, l2, b1]))

        self.assertEqual(a1.cmds[0][0], "attack")
        self.assertEqual(a2.cmds[0][0], "attack")
        # Both clumps get covered without double-shooting l1/l2
        hit_tags = {a1.cmds[0][1].tag, a2.cmds[0][1].tag}
        self.assertIn(12, hit_tags)
        self.assertEqual(len(hit_tags), 2)

    def test_archon_baneling_spread_on_cooldown_and_nova_dodge(self):
        from bot.skills.archon import ArchonSkill

        # Stacked Archons on cooldown near Baneling spread apart
        a1 = _fake_unit(UnitID.ARCHON, 20.0, 20.0, tag=1, hp=10.0, hp_max=10.0, shield=350.0, shield_max=350.0, ground_range=3.0, radius=1.125, weapon_cooldown=15.0)
        a2 = _fake_unit(UnitID.ARCHON, 21.0, 20.0, tag=2, hp=10.0, hp_max=10.0, shield=350.0, shield_max=350.0, ground_range=3.0, radius=1.125, weapon_cooldown=15.0)
        bane = _fake_unit(UnitID.BANELING, 24.5, 20.0, tag=10, hp=30.0, hp_max=30.0, ground_range=0.1, radius=0.375, is_biological=True)

        bot = _make_bot(game_loop=101)
        ArchonSkill().execute(_ctx(bot, [a1, a2], [a1, a2], [bane]))
        self.assertEqual(a1.cmds[0][0], "move")
        self.assertEqual(a2.cmds[0][0], "move")
        # Must move apart from each other
        self.assertGreater(a1.cmds[0][1].distance_to(a2.cmds[0][1]), a1.distance_to(a2))

        # Enemy Purification Nova triggers dodge
        a3 = _fake_unit(UnitID.ARCHON, 20.0, 20.0, tag=3, hp=10.0, hp_max=10.0, shield=350.0, shield_max=350.0, ground_range=3.0, radius=1.125)
        nova = _fake_unit(UnitID.DISRUPTORPHASED, 20.5, 20.0, tag=20, can_attack=False, can_attack_ground=False)
        bot2 = _make_bot(game_loop=102)
        ArchonSkill().execute(_ctx(bot2, [a3], [a3], [nova]))
        self.assertEqual(a3.cmds[0][0], "move")
        self.assertGreater(a3.cmds[0][1].distance_to(nova.position), 1.75 + 1.125)


class ColossusM4Tests(unittest.TestCase):
    def test_colossus_uses_extended_thermal_lance_and_stays_in_aa_umbrella(self):
        from bot.skills.colossus import ColossusSkill

        bot = _make_bot(game_loop=200, upgrades={UpgradeId.EXTENDEDTHERMALLANCE})
        col = _fake_unit(UnitID.COLOSSUS, 20.0, 20.0, tag=1, hp=200.0, hp_max=200.0, shield=150.0, shield_max=150.0, ground_range=7.0, radius=1.0)
        col._bot_object = bot
        stalker = _fake_unit(UnitID.STALKER, 22.0, 20.0, tag=2, ground_range=6.0, air_range=6.0)

        # Marine at 9.8 distance (within 9.0 + 1.0 + 0.375 = 10.375 ETL range, outside base 7.0 + 1.375 = 8.375)
        marine = _fake_unit(UnitID.MARINE, 29.8, 20.0, tag=10, hp=45.0, hp_max=45.0, ground_range=5.0, radius=0.375, is_light=True)
        viking = _fake_unit(UnitID.VIKINGFIGHTER, 27.0, 20.0, tag=11, hp=135.0, hp_max=135.0, is_flying=True, ground_range=0.0, air_range=9.0, can_attack_ground=False)

        ColossusSkill().execute(_ctx(bot, [col], [col, stalker], [marine, viking]))
        # Must fire Thermal Lance even with Viking in range because weapon is ready and friendly AA escort is alive
        self.assertEqual(col.cmds[0][0], "attack")
        self.assertEqual(col.cmds[0][1].tag, 10)

    def test_colossus_ledger_splits_shots_when_first_colossus_lethals_cluster(self):
        from bot.skills.colossus import ColossusSkill

        bot = _make_bot(game_loop=201, upgrades={UpgradeId.EXTENDEDTHERMALLANCE})
        c1 = _fake_unit(UnitID.COLOSSUS, 20.0, 20.0, tag=1, hp=200.0, hp_max=200.0, shield=150.0, shield_max=150.0, ground_range=7.0, radius=1.0)
        c2 = _fake_unit(UnitID.COLOSSUS, 20.0, 22.0, tag=2, hp=200.0, hp_max=200.0, shield=150.0, shield_max=150.0, ground_range=7.0, radius=1.0)
        c1._bot_object = bot
        c2._bot_object = bot

        # Two separate 25 HP Marine pairs (1 Colossus 2-lance volley = 20-30 dmg -> lethals pair 1!)
        m1 = _fake_unit(UnitID.MARINE, 26.0, 18.0, tag=10, hp=20.0, hp_max=45.0, ground_range=5.0, radius=0.375, is_light=True)
        m2 = _fake_unit(UnitID.MARINE, 26.0, 19.0, tag=11, hp=20.0, hp_max=45.0, ground_range=5.0, radius=0.375, is_light=True)
        m3 = _fake_unit(UnitID.MARINE, 26.0, 24.0, tag=12, hp=45.0, hp_max=45.0, ground_range=5.0, radius=0.375, is_light=True)
        m4 = _fake_unit(UnitID.MARINE, 26.0, 25.0, tag=13, hp=45.0, hp_max=45.0, ground_range=5.0, radius=0.375, is_light=True)

        ColossusSkill().execute(_ctx(bot, [c1, c2], [c1, c2], [m1, m2, m3, m4]))
        self.assertEqual(c1.cmds[0][0], "attack")
        self.assertEqual(c2.cmds[0][0], "attack")
        self.assertIn(c1.cmds[0][1].tag, {10, 11})
        self.assertIn(c2.cmds[0][1].tag, {12, 13})


class SentryM4Tests(unittest.TestCase):
    def test_sentry_forcefield_wall_tight_and_gs_stays_tethered(self):
        from bot.skills.sentry import SentrySkill

        s1_raw = _fake_unit(UnitID.SENTRY, 20.0, 20.0, tag=1, hp=40.0, hp_max=40.0, shield=5.0, shield_max=40.0, ground_range=5.0, energy=40.0)
        s1_raw.has_buff = lambda b: b == BuffId.GUARDIANSHIELD
        s1 = _CallableUnit(s1_raw)

        s2 = _CallableUnit(_fake_unit(UnitID.SENTRY, 20.0, 21.0, tag=2, hp=40.0, hp_max=40.0, shield=40.0, shield_max=40.0, ground_range=5.0, energy=100.0))
        s3 = _CallableUnit(_fake_unit(UnitID.SENTRY, 20.0, 19.0, tag=4, hp=40.0, hp_max=40.0, shield=40.0, shield_max=40.0, ground_range=5.0, energy=100.0))
        stalker = _fake_unit(UnitID.STALKER, 21.5, 20.0, tag=3, ground_range=6.0)

        z1 = _fake_unit(UnitID.ZEALOT, 25.0, 20.0, tag=10, ground_range=0.1)
        z2 = _fake_unit(UnitID.ZEALOT, 25.2, 20.5, tag=11, ground_range=0.1)
        z3 = _fake_unit(UnitID.ZEALOT, 25.1, 19.5, tag=12, ground_range=0.1)
        marine = _fake_unit(UnitID.MARINE, 26.5, 20.0, tag=13, ground_range=5.0)

        bot = _make_bot(game_loop=300)
        SentrySkill().execute(_ctx(bot, [s1, s2, s3], [s1, s2, s3, stalker], [z1, z2, z3, marine]))

        # s1 has active GS and full HP -> must NOT flee away from Stalker (stays tethered / attacks)
        if s1.cmds[0][0] == "move":
            self.assertLessEqual(s1.cmds[0][1].distance_to(stalker.position), 3.6)
        # s2 places center Force Field ~1.85 in front of Zealots, and s3 builds adjacent wing ~2.3 away
        self.assertEqual(s2.cmds[0][0], AbilityId.FORCEFIELD_FORCEFIELD)
        self.assertEqual(s3.cmds[0][0], AbilityId.FORCEFIELD_FORCEFIELD)
        ff1 = s2.cmds[0][1]
        ff2 = s3.cmds[0][1]
        self.assertLess(ff1.distance_to(Point2((25.1, 20.0))), 2.3)
        self.assertAlmostEqual(ff1.distance_to(ff2), 2.3, delta=0.15)


class HighTemplarM4Tests(unittest.TestCase):
    def test_ht_leads_storm_and_retreats_when_low_energy_without_feedback_targets(self):
        from bot.skills.high_templar import HighTemplarSkill

        skill = HighTemplarSkill()
        ht1 = _CallableUnit(_fake_unit(UnitID.HIGHTEMPLAR, 20.0, 20.0, tag=1, hp=40.0, hp_max=40.0, shield=40.0, shield_max=40.0, energy=100.0))
        # HT2 has 60 energy (<75 for Storm) and NO enemy energy units -> must retreat to shelter!
        ht2 = _CallableUnit(_fake_unit(UnitID.HIGHTEMPLAR, 24.0, 20.0, tag=2, hp=40.0, hp_max=40.0, shield=40.0, shield_max=40.0, energy=60.0))
        stalker = _fake_unit(UnitID.STALKER, 22.0, 20.0, tag=3, ground_range=6.0)

        lings = [
            _fake_unit(UnitID.ZERGLING, 27.0, 20.0, tag=10 + i, ground_range=0.1, is_biological=True)
            for i in range(4)
        ]
        for l in lings:
            l.real_speed = 4.5
        bot1 = _make_bot(time=10.0)
        skill.execute(_ctx(bot1, [ht1, ht2], [ht1, ht2, stalker], lings))

        # On tick 2, lings move left at ~4.0 tiles/s (dt=0.25 -> -1.0 in x)
        for l in lings:
            l.position = Point2((l.position.x - 1.0, l.position.y))
        ht1._u.cmds.clear()
        ht2._u.cmds.clear()
        ht3 = _CallableUnit(_fake_unit(UnitID.HIGHTEMPLAR, 20.0, 23.0, tag=4, hp=40.0, hp_max=40.0, shield=40.0, shield_max=40.0, energy=100.0))
        # Clear recent storms for clean lead verification
        skill._recent_storms.clear()
        bot2 = _make_bot(time=10.25)
        skill.execute(_ctx(bot2, [ht3, ht2], [ht3, ht2, stalker], lings))

        self.assertEqual(ht3.cmds[0][0], AbilityId.PSISTORM_PSISTORM)
        storm_pt = ht3.cmds[0][1]
        # Must lead leftward (x < 26.0) ahead of moving Zerglings
        self.assertLess(storm_pt.x, 25.5)
        # HT2 with 60 energy and no enemy casters must retreat behind shelter
        self.assertEqual(ht2.cmds[0][0], "move")
        self.assertLess(ht2.cmds[0][1].x, ht2.position.x)

    def test_ht_handles_none_effects(self):
        from bot.skills.high_templar import HighTemplarSkill

        ht = _CallableUnit(_fake_unit(UnitID.HIGHTEMPLAR, 20.0, 20.0, tag=1, hp=40.0, hp_max=40.0, shield=40.0, shield_max=40.0, energy=100.0))
        stalker = _fake_unit(UnitID.STALKER, 21.0, 20.0, tag=2, ground_range=6.0)
        hydras = [
            _fake_unit(UnitID.HYDRALISK, 26.0, 20.0 + dy, tag=10 + i, ground_range=6.0, is_biological=True)
            for i, dy in enumerate((-0.4, 0.4))
        ]
        bot = _make_bot(time=10.0)
        bot.state.effects = None
        HighTemplarSkill().execute(_ctx(bot, [ht], [ht, stalker], hydras))
        self.assertEqual(ht.cmds[0][0], AbilityId.PSISTORM_PSISTORM)


class DisruptorM4Tests(unittest.TestCase):
    def test_disruptor_edge_offset_orb_avoids_multi_ally_friendly_fire(self):
        from bot.skills.disruptor import DisruptorSkill, NOVA_FRIENDLY_SAFE_DIST

        orb = _CallableUnit(_fake_unit(UnitID.DISRUPTORPHASED, 22.0, 20.0, tag=1, ground_range=0.0))
        # Two allies flanking an enemy on left & right, leaving top/bottom edge safe
        ally1 = _fake_unit(UnitID.STALKER, 24.5, 20.0, tag=2)
        ally2 = _fake_unit(UnitID.STALKER, 27.5, 20.0, tag=3)
        enemy = _fake_unit(UnitID.HYDRALISK, 26.0, 20.0, tag=10, ground_range=6.0)

        bot = _make_bot(time=10.0)
        DisruptorSkill().execute(_ctx(bot, [orb], [orb, ally1, ally2], [enemy]))
        self.assertEqual(orb.cmds[0][0], "move")
        dest = orb.cmds[0][1]
        self.assertGreaterEqual(dest.distance_to(ally1.position), NOVA_FRIENDLY_SAFE_DIST)
        self.assertGreaterEqual(dest.distance_to(ally2.position), NOVA_FRIENDLY_SAFE_DIST)

    def test_disruptor_orb_falls_back_when_fully_surrounded_by_allies(self):
        from bot.skills.disruptor import DisruptorSkill, NOVA_FRIENDLY_SAFE_DIST

        orb = _CallableUnit(_fake_unit(UnitID.DISRUPTORPHASED, 22.0, 20.0, tag=1, ground_range=0.0))
        # 4 allies boxing in a single enemy within 1.2 tiles -> no safe splash point exists
        allies = [
            _fake_unit(UnitID.ZEALOT, 26.0 + dx, 20.0 + dy, tag=2 + i)
            for i, (dx, dy) in enumerate(((1.0, 0.0), (-1.0, 0.0), (0.0, 1.0), (0.0, -1.0)))
        ]
        enemy = _fake_unit(UnitID.MARAUDER, 26.0, 20.0, tag=10, ground_range=6.0)

        bot = _make_bot(time=10.0)
        DisruptorSkill().execute(_ctx(bot, [orb], [orb, *allies], [enemy]))
        self.assertEqual(orb.cmds[0][0], "move")
        dest = orb.cmds[0][1]
        # Must move away from allies rather than detonating on top of them
        self.assertTrue(all(a.distance_to(dest) >= NOVA_FRIENDLY_SAFE_DIST for a in allies))

    def test_disruptor_orb_evacuates_when_boxed_in_by_allies_and_target_eq_orb(self):
        from bot.skills.disruptor import DisruptorSkill, NOVA_FRIENDLY_SAFE_DIST

        orb = _CallableUnit(_fake_unit(UnitID.DISRUPTORPHASED, 25.0, 20.0, tag=1, ground_range=0.0))
        # Allies surround the orb (including between orb and retreat_point) and box in the enemy
        allies = [
            _fake_unit(UnitID.ZEALOT, 25.0 + dx, 20.0 + dy, tag=2 + i)
            for i, (dx, dy) in enumerate(((-1.2, 0.0), (1.2, 0.0), (0.0, 1.2), (0.0, -1.2), (3.5, 0.0)))
        ]
        enemy = _fake_unit(UnitID.MARAUDER, 28.5, 20.0, tag=10, ground_range=6.0)
        bot = _make_bot(time=10.0)
        # ctx.target equals orb.position -> fallback alone would stay in place!
        DisruptorSkill().execute(_ctx(bot, [orb], [orb, *allies], [enemy], target=(25.0, 20.0)))
        self.assertEqual(orb.cmds[0][0], "move")
        dest = orb.cmds[0][1]
        self.assertGreater(dest.distance_to(orb.position), 0.5)
        self.assertTrue(all(a.distance_to(dest) >= NOVA_FRIENDLY_SAFE_DIST for a in allies))

    def test_disruptor_orb_evacuates_when_no_ground_enemies_remain(self):
        from bot.skills.disruptor import DisruptorSkill, NOVA_FRIENDLY_SAFE_DIST

        orb = _CallableUnit(_fake_unit(UnitID.DISRUPTORPHASED, 25.0, 20.0, tag=1, ground_range=0.0))
        ally = _fake_unit(UnitID.STALKER, 25.5, 20.0, tag=2)
        air_only = _fake_unit(UnitID.MUTALISK, 28.0, 20.0, tag=10, is_flying=True)
        bot = _make_bot(time=10.0)
        DisruptorSkill().execute(_ctx(bot, [orb], [orb, ally], [air_only]))
        self.assertEqual(orb.cmds[0][0], "move")
        self.assertGreaterEqual(orb.cmds[0][1].distance_to(ally.position), NOVA_FRIENDLY_SAFE_DIST)

    def test_disruptor_edge_splash_reaches_sieged_enemy_up_to_12_5(self):
        from bot.skills.disruptor import DisruptorSkill, NOVA_FRIENDLY_SAFE_DIST

        orb = _CallableUnit(_fake_unit(UnitID.DISRUPTORPHASED, 20.0, 20.0, tag=1, ground_range=0.0))
        # Sieged Lurker is 11.5 tiles away (> 10.6 mobile range, <= 12.5 siege range) with ally hugging left side
        lurker = _fake_unit(UnitID.LURKERMPBURROWED, 31.5, 20.0, tag=10, ground_range=9.0, can_attack_air=False)
        ally = _fake_unit(UnitID.ZEALOT, 30.6, 20.0, tag=2)
        bot = _make_bot(time=10.0)
        DisruptorSkill().execute(_ctx(bot, [orb], [orb, ally], [lurker]))
        self.assertEqual(orb.cmds[0][0], "move")
        dest = orb.cmds[0][1]
        self.assertGreaterEqual(dest.distance_to(ally.position), NOVA_FRIENDLY_SAFE_DIST)
        self.assertLess(dest.distance_to(lurker.position), 1.55)

    def test_disruptor_ignores_enemy_phased_nova_as_target_but_dodges_it(self):
        from bot.skills.disruptor import DisruptorSkill

        dis = _CallableUnit(_fake_unit(UnitID.DISRUPTOR, 20.0, 20.0, tag=1, ground_range=0.0))
        enemy_orb = _fake_unit(
            UnitID.DISRUPTORPHASED, 21.5, 20.0, tag=10, ground_range=0.0, can_attack=False
        )
        bot = _make_bot(time=10.0)
        DisruptorSkill().execute(_ctx(bot, [dis], [dis], [enemy_orb], target=(30.0, 20.0)))
        self.assertTrue(dis.cmds)
        # Must dodge enemy Purification Nova via collect_danger_effects, never target it
        self.assertEqual(dis.cmds[0][0], "move")
        self.assertNotEqual(dis.cmds[0][0], AbilityId.EFFECT_PURIFICATIONNOVA)
        self.assertGreater(dis.cmds[0][1].distance_to(enemy_orb.position), 2.5)

        # Friendly orb must steer toward real ground enemy, not closer invulnerable enemy orb
        friendly_orb = _CallableUnit(
            _fake_unit(UnitID.DISRUPTORPHASED, 20.0, 20.0, tag=2, ground_range=0.0)
        )
        enemy_stalker = _fake_unit(UnitID.STALKER, 28.0, 20.0, tag=11, ground_range=6.0)
        far_enemy_orb = _fake_unit(
            UnitID.DISRUPTORPHASED, 22.0, 20.0, tag=12, ground_range=0.0, can_attack=False
        )
        DisruptorSkill().execute(
            _ctx(bot, [friendly_orb], [friendly_orb], [far_enemy_orb, enemy_stalker])
        )
        self.assertEqual(friendly_orb.cmds[0][0], "move")
        self.assertLess(friendly_orb.cmds[0][1].distance_to(enemy_stalker.position), 1.5)


class WarpPrismAndSupportM4Tests(unittest.TestCase):
    def test_warp_prism_dual_immortal_rescue_and_bile_safe_unload(self):
        from bot.skills.warp_prism import WarpPrismSkill

        prism = _CallableUnit(_fake_unit(UnitID.WARPPRISM, 20.0, 20.0, tag=1, is_flying=True, ground_range=0.0))
        prism._u.cargo_used = 4
        prism._u.cargo_max = 8

        imm2 = _fake_unit(UnitID.IMMORTAL, 22.0, 20.0, tag=2, hp=100.0, hp_max=200.0, shield=40.0, shield_max=100.0, ground_range=6.0, weapon_cooldown=10.0)
        roach = _fake_unit(UnitID.ROACH, 25.0, 20.0, tag=10, ground_range=4.0, can_attack_air=False)

        skill = WarpPrismSkill()
        skill._picked_at[1] = 9.9
        bot = _make_bot(time=10.0)
        skill.execute(_ctx(bot, [prism], [prism, imm2], [roach]))
        # Picks up 2nd Immortal into remaining 4 cargo slots!
        self.assertEqual(prism.cmds[0][0], AbilityId.LOAD_WARPPRISM)
        self.assertEqual(prism.cmds[0][1].tag, 2)

        # Now after juggle hold time with a Corrosive Bile under the Prism, unloads outside Bile
        prism._u.cmds.clear()
        prism._u.cargo_used = 8
        bile = SimpleNamespace(id=EffectId.RAVAGERCORROSIVEBILECP, positions=[Point2((20.0, 20.0))])
        bot2 = _make_bot(time=10.75, effects=[bile])
        # First dodge bile if flying over it, or check unload safety
        prism._u.position = Point2((20.0, 20.0))
        prism._u.distance_to = lambda other: prism._u.position.distance_to(other.position if hasattr(other, "position") else other)
        skill.execute(_ctx(bot2, [prism], [prism], [roach]))
        self.assertEqual(prism.cmds[0][0], "move")
        self.assertGreater(prism.cmds[0][1].distance_to(Point2((20.0, 20.0))), 1.25 + 0.6)

        # Once outside Bile at (17.5, 20.0), unloads onto safe ground outside Bile & away from Roach
        prism._u.cmds.clear()
        prism._u.position = Point2((17.5, 20.0))
        prism._u.distance_to = lambda other: prism._u.position.distance_to(other.position if hasattr(other, "position") else other)
        skill.execute(_ctx(bot2, [prism], [prism], [roach]))
        self.assertEqual(prism.cmds[0][0], AbilityId.UNLOADALLAT_WARPPRISM)
        self.assertGreater(prism.cmds[0][1].distance_to(Point2((20.0, 20.0))), 2.0)

    def test_observer_and_probe_dodge_active_aoe_effects(self):
        from bot.skills.observer import ObserverSkill
        from bot.skills.probe import ProbeSkill

        bile = SimpleNamespace(id=EffectId.RAVAGERCORROSIVEBILECP, positions=[Point2((20.0, 20.0))])
        bot = _make_bot(time=10.0, effects=[bile])

        obs = _fake_unit(UnitID.OBSERVER, 20.1, 20.0, tag=1, is_flying=True, can_attack=False, can_attack_ground=False, can_attack_air=False, radius=0.5)
        stalker = _fake_unit(UnitID.STALKER, 18.0, 20.0, tag=2)
        rav = _fake_unit(UnitID.RAVAGER, 26.0, 20.0, tag=10, ground_range=6.0, can_attack_air=False)
        ObserverSkill().execute(_ctx(bot, [obs], [obs, stalker], [rav]))
        self.assertEqual(obs.cmds[0][0], "move")
        self.assertGreater(obs.cmds[0][1].distance_to(Point2((20.0, 20.0))), 1.25 + 0.5)

        probe = _fake_unit(UnitID.PROBE, 20.1, 20.0, tag=3, hp=20.0, hp_max=20.0, shield=20.0, shield_max=20.0, ground_range=0.1, radius=0.375)
        ProbeSkill().execute(_ctx(bot, [probe], [probe], [rav]))
        self.assertEqual(probe.cmds[0][0], "move")
        self.assertGreater(probe.cmds[0][1].distance_to(Point2((20.0, 20.0))), 1.25 + 0.375)

    def test_warp_prism_unload_never_targets_unpathable_terrain(self):
        from bot.skills.warp_prism import WarpPrismSkill

        prism = _CallableUnit(_fake_unit(UnitID.WARPPRISM, 25.0, 20.0, tag=1, is_flying=True, ground_range=0.0))
        prism._u.cargo_used = 4
        prism._u.cargo_max = 8
        roach = _fake_unit(UnitID.ROACH, 29.0, 20.0, tag=10, ground_range=4.0, can_attack_air=False)

        skill = WarpPrismSkill()
        skill._picked_at[1] = 9.0
        bot = _make_bot(time=10.0)
        # Terrain at x > 18.0 is unpathable cliff/void; retreat at x=10.0 is pathable
        bot.in_pathing_grid = lambda pt: 0.0 <= pt.x <= 18.0 and 0.0 <= pt.y < 64.0
        skill.execute(_ctx(bot, [prism], [prism], [roach], retreat=(16.0, 20.0)))
        self.assertEqual(prism.cmds[0][0], AbilityId.UNLOADALLAT_WARPPRISM)
        self.assertTrue(bot.in_pathing_grid(prism.cmds[0][1]))

    def test_observer_handles_none_structures_and_empty_playable_area(self):
        from bot.skills.observer import ObserverSkill

        bot = _make_bot(time=10.0)
        bot.enemy_structures = None
        bot.townhalls = None
        bot.game_info.playable_area = Rect((0, 0, 0, 0))

        obs = _fake_unit(UnitID.OBSERVER, 5.0, 5.0, tag=1, is_flying=True, can_attack=False, can_attack_ground=False, can_attack_air=False, radius=0.5)
        stalker = _fake_unit(UnitID.STALKER, 12.0, 12.0, tag=2)
        roach = _fake_unit(UnitID.ROACH, 25.0, 25.0, tag=10, ground_range=4.0, can_attack_air=False)
        ObserverSkill().execute(_ctx(bot, [obs], [obs, stalker], [roach]))
        self.assertTrue(len(obs.cmds) >= 1)
        self.assertEqual(obs.cmds[0][0], "move")
        self.assertGreater(obs.cmds[0][1].x, 0.0)
        self.assertGreater(obs.cmds[0][1].y, 0.0)


if __name__ == "__main__":
    unittest.main()
