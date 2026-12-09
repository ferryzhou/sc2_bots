"""Unit tests for Milestone M2 (Ground Combat Core) skills."""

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
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.ids.upgrade_id import UpgradeId
from sc2.position import Point2, Rect

from bot.skills.adept import AdeptSkill
from bot.skills.base import get_tick_damage_ledger
from bot.skills.dark_templar import DarkTemplarSkill
from bot.skills.immortal import ImmortalSkill
from bot.skills.stalker import StalkerSkill
from bot.skills.zealot import ZealotSkill
from bot.types import Posture, SkillContext


class _CallableUnit:
    def __init__(
        self,
        ut: UnitID,
        x: float,
        y: float,
        tag: int,
        *,
        hp: float = 100.0,
        hp_max: float = 100.0,
        shield: float = 80.0,
        shield_max: float = 80.0,
        ground_range: float = 6.0,
        air_range: float = 6.0,
        can_attack: bool = True,
        can_attack_ground: bool = True,
        can_attack_air: bool = True,
        is_flying: bool = False,
        is_armored: bool = False,
        is_light: bool = False,
        is_revealed: bool = True,
        radius: float = 0.6,
        weapon_cooldown: float = 0.0,
        real_speed: float = 4.0,
        buffs: set | None = None,
    ) -> None:
        self.type_id = ut
        self.position = Point2((x, y))
        self.tag = tag
        self.health = hp
        self.health_max = hp_max
        self.shield = shield
        self.shield_max = shield_max
        self.health_percentage = hp / max(1.0, hp_max)
        self.shield_percentage = shield / max(1.0, shield_max)
        self.ground_range = ground_range
        self.air_range = air_range
        self.can_attack = can_attack
        self.can_attack_ground = can_attack_ground
        self.can_attack_air = can_attack_air
        self.is_flying = is_flying
        self.is_cloaked = False
        self.is_revealed = is_revealed
        self.is_armored = is_armored
        self.is_light = is_light
        self.is_biological = False
        self.is_massive = False
        self.radius = radius
        self.weapon_cooldown = weapon_cooldown
        self.real_speed = real_speed
        self.attack_upgrade_level = 0
        self.armor = 0
        self.armor_upgrade_level = 0
        self.shield_upgrade_level = 0
        self._buffs = set(buffs or ())
        self.cmds: list = []

    def distance_to(self, other) -> float:
        pos = other.position if hasattr(other, "position") else other
        return self.position.distance_to(pos)

    def has_buff(self, b) -> bool:
        return b in self._buffs

    def move(self, pt: Point2) -> None:
        self.cmds.append(("move", pt))

    def attack(self, target) -> None:
        self.cmds.append(("attack", target))

    def __call__(self, ability, target=None) -> None:
        self.cmds.append((ability, target))


def _ctx(bot, units, enemies, allies=None, target=(28.0, 20.0), retreat=(10.0, 20.0)) -> SkillContext:
    return SkillContext(
        bot=bot,
        units=units,
        allies=list(allies) if allies is not None else list(units),
        enemies=enemies,
        target=Point2(target),
        retreat_point=Point2(retreat),
        posture=Posture.ATTACK,
        grid=None,
        air_grid=None,
        in_arena=True,
    )


class DarkTemplarM2Tests(unittest.TestCase):
    def test_dt_overkill_spread_and_hydra_over_roach_priority(self):
        dt1 = _CallableUnit(UnitID.DARKTEMPLAR, 20.0, 20.0, 1, hp=40, hp_max=40, shield=80, shield_max=80, ground_range=0.1, radius=0.375)
        dt2 = _CallableUnit(UnitID.DARKTEMPLAR, 20.2, 20.4, 2, hp=40, hp_max=40, shield=80, shield_max=80, ground_range=0.1, radius=0.375)
        # Charging DT far away (dist=10) must NOT poison the tick ledger
        dt_far = _CallableUnit(UnitID.DARKTEMPLAR, 10.8, 20.0, 3, hp=40, hp_max=40, shield=80, shield_max=80, ground_range=0.1, radius=0.375)

        m1 = _CallableUnit(UnitID.MARINE, 20.8, 20.0, 10, hp=45, hp_max=45, shield=0, shield_max=0, ground_range=5.0, is_light=True, radius=0.375)
        m2 = _CallableUnit(UnitID.MARINE, 20.9, 20.5, 11, hp=45, hp_max=45, shield=0, shield_max=0, ground_range=5.0, is_light=True, radius=0.375)

        bot = SimpleNamespace(
            time=10.0,
            client=SimpleNamespace(game_step=4),
            state=SimpleNamespace(game_loop=100, effects=[]),
            already_pending_upgrade=lambda _u: 0.0,
            in_pathing_grid=lambda _pt: True,
        )
        DarkTemplarSkill().execute(_ctx(bot, [dt_far, dt1, dt2], [m1, m2]))

        self.assertEqual(dt1.cmds[0][0], "attack")
        self.assertEqual(dt2.cmds[0][0], "attack")
        # dt1 and dt2 split onto m1 and m2 instead of overkilling 1 Marine
        self.assertNotEqual(dt1.cmds[0][1].tag, dt2.cmds[0][1].tag)

        # Revealed DT prioritizes fragile high-DPS Hydralisk over tanky Roach in melee
        dt_solo = _CallableUnit(UnitID.DARKTEMPLAR, 20.0, 20.0, 4, hp=40, hp_max=40, shield=80, shield_max=80, ground_range=0.1, radius=0.375)
        roach = _CallableUnit(UnitID.ROACH, 20.8, 20.0, 20, hp=145, hp_max=145, shield=0, shield_max=0, ground_range=4.0, is_armored=True)
        hydra = _CallableUnit(UnitID.HYDRALISK, 20.9, 20.1, 21, hp=90, hp_max=90, shield=0, shield_max=0, ground_range=5.0, is_light=True)
        bot.state.game_loop = 101
        DarkTemplarSkill().execute(_ctx(bot, [dt_solo], [roach, hydra]))
        self.assertEqual(dt_solo.cmds[0][1].tag, 21)

    def test_dt_defensive_shadow_stride_and_nova_dodge(self):
        dt = _CallableUnit(
            UnitID.DARKTEMPLAR, 20.0, 20.0, 1,
            hp=40, hp_max=40, shield=10, shield_max=80,
            ground_range=0.1, weapon_cooldown=12.0, is_revealed=True,
        )
        hydra = _CallableUnit(UnitID.HYDRALISK, 24.0, 20.0, 10, hp=90, hp_max=90, shield=0, shield_max=0, ground_range=5.0)
        bot = SimpleNamespace(
            time=10.0,
            client=SimpleNamespace(game_step=4),
            state=SimpleNamespace(game_loop=200, effects=[]),
            already_pending_upgrade=lambda u: 1.0 if u == UpgradeId.DARKTEMPLARBLINKUPGRADE else 0.0,
            in_pathing_grid=lambda _pt: True,
        )
        DarkTemplarSkill().execute(_ctx(bot, [dt], [hydra]))
        self.assertEqual(dt.cmds[0][0], AbilityId.EFFECT_SHADOWSTRIDE)
        self.assertLess(dt.cmds[0][1].x, 15.0)

        # Enemy Disruptor Nova triggers dodge
        dt2 = _CallableUnit(UnitID.DARKTEMPLAR, 20.0, 20.0, 2, hp=40, hp_max=40, shield=80, shield_max=80, ground_range=0.1)
        nova = _CallableUnit(UnitID.DISRUPTORPHASED, 20.5, 20.0, 99, can_attack=False, ground_range=0.0)
        bot.state.game_loop = 201
        DarkTemplarSkill().execute(_ctx(bot, [dt2], [hydra, nova]))
        self.assertEqual(dt2.cmds[0][0], "move")
        self.assertGreater(dt2.cmds[0][1].distance_to(nova.position), 1.75)


class StalkerM2Tests(unittest.TestCase):
    def test_stalker_ravager_priority_and_write_gated_shared_ledger(self):
        st1 = _CallableUnit(UnitID.STALKER, 20.0, 20.0, 1, hp=80, hp_max=80, shield=80, shield_max=80, ground_range=6.0, radius=0.625)
        st_cd = _CallableUnit(UnitID.STALKER, 20.0, 21.0, 2, hp=80, hp_max=80, shield=80, shield_max=80, ground_range=6.0, radius=0.625, weapon_cooldown=18.0)

        roach = _CallableUnit(UnitID.ROACH, 25.0, 20.0, 10, hp=145, hp_max=145, shield=0, shield_max=0, ground_range=4.0, is_armored=True, radius=0.5)
        rav = _CallableUnit(UnitID.RAVAGER, 25.2, 20.2, 11, hp=120, hp_max=120, shield=0, shield_max=0, ground_range=6.0, is_armored=False, radius=0.75)

        # Minimal bot without already_pending_upgrade / game_info
        bot = SimpleNamespace(
            time=10.0,
            client=SimpleNamespace(game_step=4),
            state=SimpleNamespace(game_loop=300, effects=[]),
            in_pathing_grid=lambda _pt: True,
        )
        StalkerSkill().execute(_ctx(bot, [st1, st_cd], [roach, rav]))
        self.assertEqual(st1.cmds[0][0], "attack")
        self.assertEqual(st1.cmds[0][1].tag, 11)
        # Only st1 fired; st_cd was on cooldown so ledger has exact 13.0 on ravager
        ledger = get_tick_damage_ledger(bot)
        self.assertAlmostEqual(ledger.get(11, 0.0), 13.0)
        self.assertNotIn(10, ledger)

    def test_stalker_defensive_blink_range_and_double_dispatch_safety(self):
        skill = StalkerSkill()
        st_main = _CallableUnit(UnitID.STALKER, 20.0, 20.0, 1, hp=80, hp_max=80, shield=80, shield_max=80, ground_range=6.0, radius=0.625)
        st_reinf = _CallableUnit(UnitID.STALKER, 12.0, 20.0, 2, hp=80, hp_max=80, shield=80, shield_max=80, ground_range=6.0, radius=0.625)
        rav = _CallableUnit(UnitID.RAVAGER, 25.5, 20.0, 10, hp=120, hp_max=120, shield=0, shield_max=0, ground_range=6.0, radius=0.75)

        bot = SimpleNamespace(
            time=10.0,
            client=SimpleNamespace(game_step=4),
            state=SimpleNamespace(game_loop=400, effects=[]),
            already_pending_upgrade=lambda u: 1.0 if u == UpgradeId.BLINKTECH else 0.0,
            in_pathing_grid=lambda _pt: True,
        )
        # Same-tick anti_trickle_active double-dispatch
        skill.execute(_ctx(bot, [st_main], [rav], allies=[st_main, st_reinf]))
        skill.execute(_ctx(bot, [st_reinf], [rav], allies=[st_main, st_reinf]))

        # Next tick st_main takes 20 shield dmg (< 0.48 threshold? 60/80=0.75, wait 45 dmg -> 35/80=0.4375)
        st_main.cmds.clear()
        st_main.shield = 35.0
        st_main.shield_percentage = 35.0 / 80.0
        bot.time = 10.2
        bot.state.game_loop = 404
        skill.execute(_ctx(bot, [st_main], [rav], allies=[st_main, st_reinf]))
        self.assertEqual(st_main.cmds[0][0], AbilityId.EFFECT_BLINK_STALKER)
        # 6.5-tile hop exits Ravager 6-range focus fire
        self.assertGreaterEqual(st_main.cmds[0][1].distance_to(st_main.position), 6.0)

    def test_stalker_dodges_enemy_disruptor_nova_in_ctx_enemies(self):
        st = _CallableUnit(UnitID.STALKER, 20.0, 20.0, 1, hp=80, hp_max=80, shield=80, shield_max=80, ground_range=6.0)
        enemy_st = _CallableUnit(UnitID.STALKER, 26.0, 20.0, 10, hp=80, hp_max=80, shield=80, shield_max=80, ground_range=6.0)
        nova = _CallableUnit(UnitID.DISRUPTORPHASED, 20.4, 20.0, 99, can_attack=False, ground_range=0.0)

        bot = SimpleNamespace(
            time=10.0,
            client=SimpleNamespace(game_step=4),
            state=SimpleNamespace(game_loop=405, effects=[]),
            in_pathing_grid=lambda _pt: True,
        )
        StalkerSkill().execute(_ctx(bot, [st], [enemy_st, nova]))
        self.assertEqual(st.cmds[0][0], "move")
        self.assertGreater(st.cmds[0][1].distance_to(nova.position), 1.75)

        # Also when ONLY DISRUPTORPHASED exists (shootable enemies empty)
        st2 = _CallableUnit(UnitID.STALKER, 20.0, 20.0, 2, hp=80, hp_max=80, shield=80, shield_max=80, ground_range=6.0)
        bot.state.game_loop = 406
        StalkerSkill().execute(_ctx(bot, [st2], [nova]))
        self.assertEqual(st2.cmds[0][0], "move")
        self.assertGreater(st2.cmds[0][1].distance_to(nova.position), 1.75)


class ImmortalM2Tests(unittest.TestCase):
    def test_immortal_anti_splash_and_strict_bounds_safety(self):
        imm1 = _CallableUnit(UnitID.IMMORTAL, 20.0, 20.0, 1, hp=200, hp_max=200, shield=100, shield_max=100, ground_range=6.0, weapon_cooldown=18.0, radius=0.75)
        imm2 = _CallableUnit(UnitID.IMMORTAL, 20.0, 20.8, 2, hp=200, hp_max=200, shield=100, shield_max=100, ground_range=6.0, weapon_cooldown=18.0, radius=0.75)
        tank = _CallableUnit(UnitID.SIEGETANKSIEGED, 26.0, 20.4, 10, hp=175, hp_max=175, shield=0, shield_max=0, ground_range=13.0, is_armored=True, radius=0.875)

        def strict_grid(pt: Point2) -> bool:
            assert 0 <= round(pt.x) < 64 and 0 <= round(pt.y) < 64
            return True

        bot = SimpleNamespace(
            time=10.0,
            game_info=SimpleNamespace(playable_area=Rect((0, 0, 64, 64))),
            client=SimpleNamespace(game_step=4),
            state=SimpleNamespace(game_loop=500, effects=[]),
            in_pathing_grid=strict_grid,
        )
        ImmortalSkill().execute(_ctx(bot, [imm1, imm2], [tank]))
        self.assertEqual(imm1.cmds[0][0], "move")
        # Stepped apart vertically from imm2 (y < 20.0)
        self.assertLess(imm1.cmds[0][1].y, 20.0)

        # Corner bounds safety (AssertionError on negative grid query must not raise)
        imm_corner = _CallableUnit(UnitID.IMMORTAL, 1.0, 1.0, 3, hp=80, hp_max=200, shield=0, shield_max=100, ground_range=6.0, weapon_cooldown=15.0)
        marauder = _CallableUnit(UnitID.MARAUDER, 5.5, 1.0, 11, hp=125, hp_max=125, shield=0, shield_max=0, ground_range=6.0, is_armored=True)
        ImmortalSkill().execute(_ctx(bot, [imm_corner, imm2], [marauder], retreat=(1.0, 1.0)))

    def test_immortal_concussive_slow_avoids_futile_retreat(self):
        skill = ImmortalSkill()
        imm = _CallableUnit(
            UnitID.IMMORTAL, 20.0, 20.0, 1,
            hp=150, hp_max=200, shield=15, shield_max=100,
            ground_range=6.0, weapon_cooldown=18.0,
            buffs={BuffId.DUTCHMARAUDERSLOW},
        )
        imm_ally = _CallableUnit(UnitID.IMMORTAL, 19.0, 24.0, 2, hp=200, hp_max=200, shield=100, shield_max=100, ground_range=6.0)
        marauder = _CallableUnit(UnitID.MARAUDER, 25.0, 20.0, 10, hp=125, hp_max=125, shield=0, shield_max=0, ground_range=6.0, is_armored=True)

        bot = SimpleNamespace(
            time=10.0,
            client=SimpleNamespace(game_step=4),
            state=SimpleNamespace(game_loop=600, effects=[]),
            in_pathing_grid=lambda _pt: True,
        )
        skill.execute(_ctx(bot, [imm, imm_ally], [marauder]))
        imm.cmds.clear()
        imm.shield = 12.0  # 12% < 20%, recently hit, but Concussive-slowed (not < 8% critical)
        bot.time = 10.2
        bot.state.game_loop = 604
        skill.execute(_ctx(bot, [imm, imm_ally], [marauder]))
        self.assertEqual(imm.cmds[0][0], "attack")


class ZealotM2Tests(unittest.TestCase):
    def test_zealot_preserves_ready_swing_and_dodges_on_cooldown(self):
        z_ready = _CallableUnit(UnitID.ZEALOT, 20.0, 20.0, 1, hp=100, hp_max=100, shield=50, shield_max=50, ground_range=0.1, weapon_cooldown=0.0, radius=0.5)
        z_cd = _CallableUnit(UnitID.ZEALOT, 20.0, 21.0, 2, hp=100, hp_max=100, shield=50, shield_max=50, ground_range=0.1, weapon_cooldown=12.0, radius=0.5)
        ling = _CallableUnit(UnitID.ZERGLING, 20.8, 20.0, 10, hp=35, hp_max=35, shield=0, shield_max=0, ground_range=0.1, is_light=True, radius=0.375)
        nova = _CallableUnit(UnitID.DISRUPTORPHASED, 20.2, 20.5, 99, can_attack=False, ground_range=0.0)

        bot = SimpleNamespace(
            time=10.0,
            client=SimpleNamespace(game_step=4),
            state=SimpleNamespace(game_loop=700, effects=[]),
            in_pathing_grid=lambda _pt: True,
        )
        ZealotSkill().execute(_ctx(bot, [z_ready, z_cd], [ling, nova]))
        # Ready Zealot in melee finishes swing; cooldown Zealot dodges Nova
        self.assertEqual(z_ready.cmds[0][0], "attack")
        self.assertEqual(z_cd.cmds[0][0], "move")
        self.assertGreater(z_cd.cmds[0][1].distance_to(nova.position), 1.75)

    def test_zealot_anti_baneling_spread_and_overkill_ledger(self):
        z1 = _CallableUnit(UnitID.ZEALOT, 20.0, 20.0, 1, hp=100, hp_max=100, shield=50, shield_max=50, ground_range=0.1, weapon_cooldown=0.0, radius=0.5)
        z2 = _CallableUnit(UnitID.ZEALOT, 20.0, 20.5, 2, hp=100, hp_max=100, shield=50, shield_max=50, ground_range=0.1, weapon_cooldown=0.0, radius=0.5)

        l1 = _CallableUnit(UnitID.ZERGLING, 20.8, 20.0, 10, hp=12, hp_max=35, shield=0, shield_max=0, ground_range=0.1, is_light=True, radius=0.375)
        l2 = _CallableUnit(UnitID.ZERGLING, 20.8, 20.9, 11, hp=35, hp_max=35, shield=0, shield_max=0, ground_range=0.1, is_light=True, radius=0.375)
        bane = _CallableUnit(UnitID.BANELING, 23.5, 20.0, 12, hp=30, hp_max=30, shield=0, shield_max=0, ground_range=0.1, is_light=True, radius=0.375)

        bot = SimpleNamespace(
            time=10.0,
            client=SimpleNamespace(game_step=4),
            state=SimpleNamespace(game_loop=701, effects=[]),
            in_pathing_grid=lambda _pt: True,
        )
        ZealotSkill().execute(_ctx(bot, [z1, z2], [l1, l2, bane]))
        self.assertEqual(z1.cmds[0][1].tag, 10)
        self.assertEqual(z2.cmds[0][1].tag, 11)

    def test_zealot_ignores_friendly_storm_but_still_dodges_bile_at_same_coord(self):
        from sc2.ids.effect_id import EffectId

        ht = _CallableUnit(UnitID.HIGHTEMPLAR, 15.0, 20.0, 50, hp=40, hp_max=40, shield=40, shield_max=40, ground_range=6.0)
        z_storm_only = _CallableUnit(UnitID.ZEALOT, 20.0, 20.0, 1, hp=100, hp_max=100, shield=50, shield_max=50, ground_range=0.1, weapon_cooldown=12.0, radius=0.5)
        ling = _CallableUnit(UnitID.ZERGLING, 21.5, 20.0, 10, hp=35, hp_max=35, shield=0, shield_max=0, ground_range=0.1, is_light=True, radius=0.375)
        storm_pos = Point2((20.2, 20.2))

        bot = SimpleNamespace(
            time=10.0,
            client=SimpleNamespace(game_step=4),
            state=SimpleNamespace(
                game_loop=702,
                effects=[SimpleNamespace(id=EffectId.PSISTORMPERSISTENT, positions=[storm_pos])],
            ),
            in_pathing_grid=lambda _pt: True,
        )
        ZealotSkill().execute(_ctx(bot, [z_storm_only], [ling], allies=[z_storm_only, ht]))
        self.assertEqual(z_storm_only.cmds[0][0], "attack")

        # Same coordinate also has a Corrosive Bile -> must still dodge!
        z_bile = _CallableUnit(UnitID.ZEALOT, 20.0, 20.0, 2, hp=100, hp_max=100, shield=50, shield_max=50, ground_range=0.1, weapon_cooldown=12.0, radius=0.5)
        bot.state.game_loop = 703
        bot.state.effects = [
            SimpleNamespace(id=EffectId.PSISTORMPERSISTENT, positions=[storm_pos]),
            SimpleNamespace(id=EffectId.RAVAGERCORROSIVEBILECP, positions=[storm_pos]),
        ]
        ZealotSkill().execute(_ctx(bot, [z_bile], [ling], allies=[z_bile, ht]))
        self.assertEqual(z_bile.cmds[0][0], "move")


class AdeptM2Tests(unittest.TestCase):
    def test_adept_shade_gated_on_cooldown_and_handles_phaseshift_unit(self):
        skill = AdeptSkill()
        self.assertEqual(skill.unit_types, (UnitID.ADEPT, UnitID.ADEPTPHASESHIFT))

        ad = _CallableUnit(UnitID.ADEPT, 20.0, 20.0, 1, hp=70, hp_max=70, shield=12, shield_max=70, ground_range=4.0, weapon_cooldown=14.0, radius=0.625)
        shade = _CallableUnit(UnitID.ADEPTPHASESHIFT, 18.0, 20.0, 2, hp=1, hp_max=1, shield=0, shield_max=0, ground_range=0.0)
        ling1 = _CallableUnit(UnitID.ZERGLING, 22.0, 20.0, 10, hp=35, hp_max=35, shield=0, shield_max=0, ground_range=0.1, is_light=True, radius=0.375)
        ling2 = _CallableUnit(UnitID.ZERGLING, 22.0, 20.8, 11, hp=35, hp_max=35, shield=0, shield_max=0, ground_range=0.1, is_light=True, radius=0.375)
        ling3 = _CallableUnit(UnitID.ZERGLING, 22.0, 19.2, 12, hp=35, hp_max=35, shield=0, shield_max=0, ground_range=0.1, is_light=True, radius=0.375)

        bot = SimpleNamespace(
            time=10.0,
            client=SimpleNamespace(game_step=4),
            state=SimpleNamespace(game_loop=800, effects=[]),
            in_pathing_grid=lambda _pt: True,
        )
        skill.execute(_ctx(bot, [ad, shade], [ling1, ling2, ling3]))
        self.assertEqual(len(ad.cmds), 1)
        self.assertEqual(ad.cmds[0][0], AbilityId.ADEPTPHASESHIFT_ADEPTPHASESHIFT)
        self.assertEqual(shade.cmds[0][0], "move")

    def test_adept_light_target_selection_and_overkill_ledger(self):
        a1 = _CallableUnit(UnitID.ADEPT, 20.0, 20.0, 1, hp=70, hp_max=70, shield=70, shield_max=70, ground_range=4.0, weapon_cooldown=0.0, radius=0.625)
        a2 = _CallableUnit(UnitID.ADEPT, 20.0, 20.8, 2, hp=70, hp_max=70, shield=70, shield_max=70, ground_range=4.0, weapon_cooldown=0.0, radius=0.625)
        ling1 = _CallableUnit(UnitID.ZERGLING, 23.8, 20.0, 10, hp=20, hp_max=35, shield=0, shield_max=0, ground_range=0.1, is_light=True, radius=0.375)
        ling2 = _CallableUnit(UnitID.ZERGLING, 23.8, 21.0, 11, hp=35, hp_max=35, shield=0, shield_max=0, ground_range=0.1, is_light=True, radius=0.375)
        roach = _CallableUnit(UnitID.ROACH, 23.8, 20.4, 12, hp=20, hp_max=145, shield=0, shield_max=0, ground_range=4.0, is_light=False, is_armored=True, radius=0.5)

        bot = SimpleNamespace(
            time=10.0,
            client=SimpleNamespace(game_step=4),
            state=SimpleNamespace(game_loop=801, effects=[]),
            in_pathing_grid=lambda _pt: True,
        )
        AdeptSkill().execute(_ctx(bot, [a1, a2], [roach, ling1, ling2]))
        # a1 finishes the 20 HP Light Zergling (22 Light dmg lethal), a2 switches cleanly to ling2 instead of overkilling or shooting Roach
        self.assertEqual(a1.cmds[0][1].tag, 10)
        self.assertEqual(a2.cmds[0][1].tag, 11)

    def test_adept_excludes_disruptor_nova_from_ground_enemies(self):
        ad = _CallableUnit(UnitID.ADEPT, 20.0, 20.0, 1, hp=70, hp_max=70, shield=70, shield_max=70, ground_range=4.0, weapon_cooldown=0.0, radius=0.625)
        # Nova outside dodge radius (3.5 tiles away), real enemy 12 tiles away -> out-of-range fallback picks ling_far, never nova
        nova = _CallableUnit(UnitID.DISRUPTORPHASED, 23.5, 20.0, 99, can_attack=False, ground_range=0.0)
        ling_far = _CallableUnit(UnitID.ZERGLING, 32.0, 20.0, 10, hp=35, hp_max=35, shield=0, shield_max=0, ground_range=0.1, is_light=True)

        bot = SimpleNamespace(
            time=10.0,
            client=SimpleNamespace(game_step=4),
            state=SimpleNamespace(game_loop=802, effects=[]),
            in_pathing_grid=lambda _pt: True,
        )
        AdeptSkill().execute(_ctx(bot, [ad], [nova, ling_far]))
        self.assertEqual(ad.cmds[0][0], "attack")
        self.assertEqual(ad.cmds[0][1].tag, 10)

        ad2 = _CallableUnit(UnitID.ADEPT, 20.0, 20.0, 2, hp=70, hp_max=70, shield=70, shield_max=70, ground_range=4.0, weapon_cooldown=0.0, radius=0.625)
        AdeptSkill().execute(_ctx(bot, [ad2], [nova], target=(40.0, 20.0)))
        self.assertEqual(ad2.cmds[0][0], "attack")
        self.assertEqual(ad2.cmds[0][1], Point2((40.0, 20.0)))


if __name__ == "__main__":
    unittest.main()
