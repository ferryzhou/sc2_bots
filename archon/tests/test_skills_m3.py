"""Unit tests for M3 Air & SkyToss Fleet Core skills."""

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

from bot.skills.base import get_tick_damage_ledger
from bot.skills.carrier import CarrierSkill
from bot.skills.mothership import MothershipSkill
from bot.skills.oracle import OracleSkill
from bot.skills.phoenix import PhoenixSkill
from bot.skills.tempest import TempestSkill
from bot.skills.void_ray import VoidRaySkill
from bot.types import Posture, SkillContext


class _CallableUnit:
    def __init__(
        self,
        ut: UnitID,
        x: float,
        y: float,
        *,
        tag: int = 1,
        hp: float = 100.0,
        hp_max: float = 100.0,
        shield: float = 60.0,
        shield_max: float = 60.0,
        is_flying: bool = True,
        ground_range: float = 0.0,
        air_range: float = 0.0,
        can_attack_ground: bool = True,
        can_attack_air: bool = True,
        radius: float = 0.75,
        energy: float = 100.0,
        real_speed: float = 4.0,
        weapon_cooldown: float = 0.0,
    ) -> None:
        self.type_id = ut
        self.position = Point2((x, y))
        self.tag = tag
        self.health = hp
        self.health_max = hp_max
        self.shield = shield
        self.shield_max = shield_max
        self.is_flying = is_flying
        self.is_cloaked = False
        self.is_burrowed = False
        self.is_revealed = True
        self.is_structure = False
        self.is_light = False
        self.is_armored = False
        self.is_massive = False
        self.is_biological = False
        self.ground_range = ground_range
        self.air_range = air_range
        self.can_attack_ground = can_attack_ground
        self.can_attack_air = can_attack_air
        self.can_attack = can_attack_ground or can_attack_air
        self.radius = radius
        self.energy = energy
        self.real_speed = real_speed
        self.weapon_cooldown = weapon_cooldown
        self.attack_upgrade_level = 0
        self.armor = 0
        self.armor_upgrade_level = 0
        self.shield_upgrade_level = 0
        self.orders: list = []
        self.buffs: set = set()
        self.is_mine = True
        self._bot_object = None
        self.cmds: list = []

    @property
    def shield_percentage(self) -> float:
        return self.shield / self.shield_max if self.shield_max > 0 else 0.0

    @property
    def health_percentage(self) -> float:
        return self.health / self.health_max if self.health_max > 0 else 0.0

    def distance_to(self, other) -> float:
        pos = other.position if hasattr(other, "position") else other
        return self.position.distance_to(pos)

    def has_buff(self, buff: BuffId) -> bool:
        return buff in self.buffs

    def move(self, pt: Point2) -> None:
        self.cmds.append(("move", pt))

    def attack(self, target) -> None:
        self.cmds.append(("attack", target))

    def __call__(self, ability: AbilityId, target=None) -> None:
        self.cmds.append((ability, target))


def _ctx(bot, units, enemies, *, allies=None, target=Point2((30.0, 20.0)), retreat=Point2((10.0, 20.0))):
    return SkillContext(
        bot=bot,
        units=units,
        allies=allies if allies is not None else units,
        enemies=enemies,
        target=target,
        retreat_point=retreat,
        posture=Posture.ATTACK,
        grid=None,
        air_grid=None,
        in_arena=True,
    )


class OracleM3Tests(unittest.TestCase):
    def test_oracle_damage_tracker_peels_only_when_hit_and_avoids_overkill(self):
        o1 = _CallableUnit(
            UnitID.ORACLE, 20.0, 20.0, tag=1, hp=100.0, hp_max=100.0, shield=60.0, shield_max=60.0,
            ground_range=4.0, can_attack_air=False, real_speed=5.6,
        )
        o2 = _CallableUnit(
            UnitID.ORACLE, 20.0, 21.0, tag=2, hp=100.0, hp_max=100.0, shield=60.0, shield_max=60.0,
            ground_range=4.0, can_attack_air=False, real_speed=5.6,
        )
        o1.buffs.add(BuffId.ORACLEWEAPON)
        o2.buffs.add(BuffId.ORACLEWEAPON)

        m_low = _CallableUnit(
            UnitID.MARINE, 23.0, 20.0, tag=10, hp=15.0, hp_max=45.0, shield=0.0, shield_max=0.0,
            is_flying=False, ground_range=5.0, air_range=5.0, radius=0.375,
        )
        m_low.is_light = True
        m_full = _CallableUnit(
            UnitID.MARINE, 23.2, 20.5, tag=11, hp=45.0, hp_max=45.0, shield=0.0, shield_max=0.0,
            is_flying=False, ground_range=5.0, air_range=5.0, radius=0.375,
        )
        m_full.is_light = True

        bot = SimpleNamespace(
            time=10.0,
            client=SimpleNamespace(game_step=4),
            state=SimpleNamespace(game_loop=100, effects=[]),
            game_info=SimpleNamespace(playable_area=Rect((0, 0, 64, 64))),
        )
        skill = OracleSkill()
        skill.execute(_ctx(bot, [o1, o2], [m_low, m_full]))

        # o1 finishes 15-HP Marine (22 dmg vs Light), o2 splits onto m_full instead of overkilling m_low
        self.assertEqual(o1.cmds[-1], ("attack", m_low))
        self.assertEqual(o2.cmds[-1], ("attack", m_full))

        # Now o1 takes damage down to low shield (10/60) & 90/100 HP -> peels back
        o1.cmds.clear()
        o2.cmds.clear()
        o1.shield = 10.0
        o1.health = 90.0
        bot.time = 10.2
        bot.state.game_loop = 104
        skill.execute(_ctx(bot, [o1, o2], [m_low, m_full]))
        self.assertEqual(o1.cmds[0][0], "move")
        self.assertLess(o1.cmds[0][1].x, o1.position.x)

        # Once aggro switches off (>0.60s later with shields above critical 12%), o1 immediately re-engages
        o1.cmds.clear()
        o1.shield = 12.0
        bot.time = 10.9
        bot.state.game_loop = 118
        skill.execute(_ctx(bot, [o1, o2], [m_low, m_full]))
        self.assertEqual(o1.cmds[0][0], "attack")

        # When Pulsar Beam is OFF and target is beyond 6.2 range, Oracle moves rather than calling attack() without a weapon
        o_off = _CallableUnit(
            UnitID.ORACLE, 12.0, 20.0, tag=3, hp=100.0, hp_max=100.0, shield=60.0, shield_max=60.0,
            ground_range=4.0, can_attack_air=False, real_speed=5.6,
        )
        bot.state.game_loop = 119
        skill.execute(_ctx(bot, [o_off], [m_full]))
        self.assertEqual(o_off.cmds[0][0], "move")


class VoidRayM3Tests(unittest.TestCase):
    def test_void_ray_does_not_flee_faster_corruptor_but_peels_vs_slower_stalker(self):
        vr1 = _CallableUnit(
            UnitID.VOIDRAY, 20.0, 20.0, tag=1, hp=150.0, hp_max=150.0, shield=100.0, shield_max=100.0,
            ground_range=6.0, air_range=6.0, real_speed=3.85,
        )
        vr2 = _CallableUnit(
            UnitID.VOIDRAY, 20.0, 22.0, tag=2, hp=150.0, hp_max=150.0, shield=100.0, shield_max=100.0,
            ground_range=6.0, air_range=6.0, real_speed=3.85,
        )
        cor = _CallableUnit(
            UnitID.CORRUPTOR, 24.0, 20.0, tag=10, hp=200.0, hp_max=200.0, shield=0.0, shield_max=0.0,
            air_range=6.0, can_attack_ground=False, real_speed=4.725,
        )
        cor.is_armored = True

        bot = SimpleNamespace(
            time=10.0,
            state=SimpleNamespace(game_loop=100, effects=[]),
            game_info=SimpleNamespace(playable_area=Rect((0, 0, 64, 64))),
        )
        skill = VoidRaySkill()
        skill.execute(_ctx(bot, [vr1, vr2], [cor]))

        # Take heavy damage down to 18% shields & 90% HP against faster Corruptor (4.725 > 3.85)
        vr1.cmds.clear()
        vr1.shield = 18.0
        vr1.health = 135.0
        bot.time = 10.2
        bot.state.game_loop = 104
        skill.execute(_ctx(bot, [vr1, vr2], [cor]))
        # Must NOT break beam to flee un-outrunnable Corruptor
        self.assertEqual(vr1.cmds[-1], ("attack", cor))

        # Against slower Stalker (speed 4.13) at >5.0 range or slower ground threat, wounded VR CAN peel
        vr1.cmds.clear()
        slow_stalker = _CallableUnit(
            UnitID.STALKER, 25.5, 20.0, tag=20, hp=80.0, hp_max=80.0, shield=80.0, shield_max=80.0,
            is_flying=False, ground_range=6.0, air_range=6.0, real_speed=3.15,
        )
        slow_stalker.is_armored = True
        bot.time = 10.3
        bot.state.game_loop = 106
        skill.execute(_ctx(bot, [vr1, vr2], [slow_stalker]))
        self.assertEqual(vr1.cmds[0][0], "move")
        self.assertLess(vr1.cmds[0][1].x, vr1.position.x)

    def test_void_ray_cooldown_gates_tick_damage_ledger(self):
        vr = _CallableUnit(
            UnitID.VOIDRAY, 20.0, 20.0, tag=1, hp=150.0, hp_max=150.0, shield=100.0, shield_max=100.0,
            ground_range=6.0, air_range=6.0, real_speed=3.85, weapon_cooldown=15.0,
        )
        cor = _CallableUnit(
            UnitID.CORRUPTOR, 25.0, 20.0, tag=10, hp=200.0, hp_max=200.0, shield=0.0, shield_max=0.0,
            air_range=6.0, can_attack_ground=False, real_speed=4.725,
        )
        cor.is_armored = True
        bot = SimpleNamespace(
            time=10.0,
            client=SimpleNamespace(game_step=4),
            state=SimpleNamespace(game_loop=200, effects=[]),
            game_info=SimpleNamespace(playable_area=Rect((0, 0, 64, 64))),
        )
        skill = VoidRaySkill()
        skill.execute(_ctx(bot, [vr], [cor]))
        self.assertEqual(get_tick_damage_ledger(bot), {})

        # Active beam tick (weapon_cooldown=8.0 <= game_step + 4.5 = 8.5) records damage in range
        vr.weapon_cooldown = 8.0
        bot.state.game_loop = 201
        skill.execute(_ctx(bot, [vr], [cor]))
        self.assertGreater(get_tick_damage_ledger(bot).get(10, 0.0), 0.0)


class PhoenixM3Tests(unittest.TestCase):
    def test_phoenix_move_shoot_kites_muta_and_corruptor_but_engages_viking(self):
        bot = SimpleNamespace(
            time=10.0,
            client=SimpleNamespace(game_step=4),
            state=SimpleNamespace(game_loop=100, effects=[], upgrades={UpgradeId.PHOENIXRANGEUPGRADE}),
            game_info=SimpleNamespace(playable_area=Rect((0, 0, 64, 64))),
        )
        phx = _CallableUnit(
            UnitID.PHOENIX, 20.0, 20.0, tag=1, hp=120.0, hp_max=120.0, shield=60.0, shield_max=60.0,
            air_range=5.0, can_attack_ground=False, real_speed=5.95, weapon_cooldown=0.0,
        )
        phx._bot_object = bot
        # Corruptor at 5.5 range (inside Corruptor's 6 range, well inside upgraded Phoenix 7 range)
        cor = _CallableUnit(
            UnitID.CORRUPTOR, 25.5, 20.0, tag=10, hp=200.0, hp_max=200.0, shield=0.0, shield_max=0.0,
            air_range=6.0, can_attack_ground=False, real_speed=4.725,
        )
        skill = PhoenixSkill()
        skill.execute(_ctx(bot, [phx], [cor]))
        # Move-shoot kites away even with weapon_cooldown == 0 to stay outside Corruptor 6-range
        self.assertEqual(phx.cmds[0][0], "move")
        self.assertLess(phx.cmds[0][1].x, phx.position.x)

        # Against 9-range Viking, healthy Phoenix does NOT kite out of its own range
        phx.cmds.clear()
        vik = _CallableUnit(
            UnitID.VIKINGFIGHTER, 26.0, 20.0, tag=11, hp=135.0, hp_max=135.0, shield=0.0, shield_max=0.0,
            air_range=9.0, can_attack_ground=False, real_speed=3.85,
        )
        bot.state.game_loop = 101
        skill.execute(_ctx(bot, [phx], [vik]))
        self.assertEqual(phx.cmds[0], ("attack", vik))

    def test_phoenix_missing_orders_attribute_is_safe(self):
        bot = SimpleNamespace(
            time=10.0,
            client=SimpleNamespace(game_step=4),
            state=SimpleNamespace(game_loop=210, effects=[]),
            game_info=SimpleNamespace(playable_area=Rect((0, 0, 64, 64))),
        )
        phx = _CallableUnit(
            UnitID.PHOENIX, 20.0, 20.0, tag=1, hp=120.0, hp_max=120.0, shield=60.0, shield_max=60.0,
            air_range=5.0, can_attack_ground=False, real_speed=5.95, weapon_cooldown=0.0,
        )
        del phx.orders
        vik = _CallableUnit(
            UnitID.VIKINGFIGHTER, 25.0, 20.0, tag=11, hp=135.0, hp_max=135.0, shield=0.0, shield_max=0.0,
            air_range=9.0, can_attack_ground=False, real_speed=3.85,
        )
        PhoenixSkill().execute(_ctx(bot, [phx], [vik]))
        self.assertEqual(phx.cmds[0], ("attack", vik))


class CarrierM3Tests(unittest.TestCase):
    def test_carrier_leash_reattacks_beyond_11_2_and_dodges_bile(self):
        car = _CallableUnit(
            UnitID.CARRIER, 20.0, 20.0, tag=1, hp=300.0, hp_max=300.0, shield=150.0, shield_max=150.0,
            ground_range=8.0, air_range=8.0, real_speed=2.625,
        )
        c1 = _CallableUnit(
            UnitID.HYDRALISK, 26.0, 20.0, tag=10, hp=90.0, hp_max=90.0, shield=0.0, shield_max=0.0,
            is_flying=False, ground_range=6.0, air_range=6.0, real_speed=3.15,
        )
        bot = SimpleNamespace(
            time=10.0,
            minerals=0.0,
            state=SimpleNamespace(game_loop=100, effects=[]),
            game_info=SimpleNamespace(playable_area=Rect((0, 0, 64, 64))),
        )
        skill = CarrierSkill()
        skill.execute(_ctx(bot, [car], [c1]))
        self.assertEqual(car.cmds[-1], ("attack", c1))

        # When gliding back goes past 11.2 leash range, Carrier immediately re-attacks so Interceptors never recall
        car.cmds.clear()
        c1.position = Point2((31.5, 20.0))
        bot.time = 10.6
        bot.state.game_loop = 112
        skill.execute(_ctx(bot, [car], [c1]))
        self.assertEqual(car.cmds[-1], ("attack", c1))

        # Corrosive Bile under Carrier triggers flyer dodge
        car.cmds.clear()
        bot.time = 10.7
        bot.state.game_loop = 115
        bot.state.effects = [SimpleNamespace(id=EffectId.RAVAGERCORROSIVEBILECP, positions=[Point2((20.1, 20.0))])]
        skill.execute(_ctx(bot, [car], [c1]))
        self.assertEqual(car.cmds[0][0], "move")
        self.assertGreater(car.cmds[0][1].distance_to(Point2((20.1, 20.0))), 1.25 + 0.75)

    def test_carrier_ledger_write_gating_range_cooldown_and_move_glide(self):
        car = _CallableUnit(
            UnitID.CARRIER, 20.0, 20.0, tag=1, hp=300.0, hp_max=300.0, shield=150.0, shield_max=150.0,
            ground_range=8.0, air_range=8.0, radius=1.25, real_speed=2.625, weapon_cooldown=0.0,
        )
        # Launch range is 8.0 + 1.25 + 0.75 = 10.0; place enemy at 10.5 (within old LEASH_MAX_RANGE 10.8, outside launch range)
        cor = _CallableUnit(
            UnitID.CORRUPTOR, 30.5, 20.0, tag=10, hp=200.0, hp_max=200.0, shield=0.0, shield_max=0.0,
            air_range=6.0, radius=0.75, can_attack_ground=False, real_speed=4.725,
        )
        bot = SimpleNamespace(
            time=10.0,
            minerals=0.0,
            client=SimpleNamespace(game_step=4),
            state=SimpleNamespace(game_loop=300, effects=[]),
            game_info=SimpleNamespace(playable_area=Rect((0, 0, 64, 64))),
        )
        skill = CarrierSkill()
        skill.execute(_ctx(bot, [car], [cor]))
        self.assertEqual(car.cmds[-1], ("attack", cor))
        self.assertEqual(get_tick_damage_ledger(bot), {})

        # Inside launch range (dist=8.0) with high cooldown (weapon_cooldown=12.0 > ready_cd=5.5) -> NOT recorded
        cor.position = Point2((28.0, 20.0))
        car.weapon_cooldown = 12.0
        bot.state.game_loop = 301
        skill.execute(_ctx(bot, [car], [cor]))
        self.assertEqual(get_tick_damage_ledger(bot), {})

        # Inside launch range with ready weapon -> recorded
        car.cmds.clear()
        car.weapon_cooldown = 0.0
        bot.state.game_loop = 302
        skill.execute(_ctx(bot, [car], [cor]))
        self.assertEqual(car.cmds[-1], ("attack", cor))
        self.assertGreater(get_tick_damage_ledger(bot).get(10, 0.0), 0.0)

        # During move-glide (t=10.6, since_launch=0.6) -> Carrier moves instead of attacking -> NOT recorded
        car.cmds.clear()
        bot.time = 10.6
        bot.state.game_loop = 310
        skill.execute(_ctx(bot, [car], [cor]))
        self.assertEqual(car.cmds[0][0], "move")
        self.assertEqual(get_tick_damage_ledger(bot), {})


class TempestM3Tests(unittest.TestCase):
    def test_tempest_shares_tick_ledger_and_kites_corner_safely(self):
        t1 = _CallableUnit(
            UnitID.TEMPEST, 1.0, 1.0, tag=1, hp=200.0, hp_max=200.0, shield=100.0, shield_max=100.0,
            ground_range=10.0, air_range=14.0, real_speed=3.15, weapon_cooldown=30.0,
        )
        cor = _CallableUnit(
            UnitID.CORRUPTOR, 6.0, 6.0, tag=10, hp=200.0, hp_max=200.0, shield=0.0, shield_max=0.0,
            air_range=6.0, can_attack_ground=False, real_speed=4.725,
        )
        bot = SimpleNamespace(
            time=10.0,
            client=SimpleNamespace(game_step=4),
            state=SimpleNamespace(game_loop=100, effects=[]),
            game_info=SimpleNamespace(playable_area=Rect((0, 0, 64, 64))),
        )
        skill = TempestSkill()
        skill.execute(_ctx(bot, [t1], [cor], retreat=Point2((0.0, 0.0))))
        self.assertEqual(t1.cmds[0][0], "move")
        pt = t1.cmds[0][1]
        self.assertTrue(0.0 <= pt.x < 64.0 and 0.0 <= pt.y < 64.0)


class MothershipM3Tests(unittest.TestCase):
    def test_mothership_keeps_firing_when_weapon_ready_and_positions_cloak_tightly(self):
        ms = _CallableUnit(
            UnitID.MOTHERSHIP, 20.0, 20.0, tag=1, hp=350.0, hp_max=350.0, shield=210.0, shield_max=350.0,
            ground_range=7.0, air_range=7.0, radius=1.375, energy=50.0, weapon_cooldown=0.0,
        )
        car = _CallableUnit(
            UnitID.CARRIER, 20.5, 20.0, tag=2, hp=300.0, hp_max=300.0, shield=150.0, shield_max=150.0,
            ground_range=8.0, air_range=8.0,
        )
        cor = _CallableUnit(
            UnitID.CORRUPTOR, 26.0, 20.0, tag=10, hp=200.0, hp_max=200.0, shield=0.0, shield_max=0.0,
            air_range=6.0, can_attack_ground=False,
        )
        bot = SimpleNamespace(
            time=10.0,
            client=SimpleNamespace(game_step=4),
            state=SimpleNamespace(game_loop=100, effects=[]),
            game_info=SimpleNamespace(playable_area=Rect((0, 0, 64, 64))),
        )
        skill = MothershipSkill()
        skill.execute(_ctx(bot, [ms], [cor], allies=[ms, car]))
        # Even at 60% shield (<0.75) with AA nearby, Mothership fires when weapon_cooldown is ready!
        self.assertEqual(ms.cmds[0], ("attack", cor))

        # On weapon cooldown when healthy, cloak anchor stays within 5.0-radius Cloaking Field of Carriers
        ms.cmds.clear()
        ms.weapon_cooldown = 20.0
        ms.position = Point2((15.0, 20.0))
        bot.time = 10.2
        bot.state.game_loop = 104
        skill.execute(_ctx(bot, [ms], [cor], allies=[ms, car]))
        self.assertEqual(ms.cmds[0][0], "move")
        self.assertLessEqual(ms.cmds[0][1].distance_to(car.position), 2.5)


if __name__ == "__main__":
    unittest.main()
