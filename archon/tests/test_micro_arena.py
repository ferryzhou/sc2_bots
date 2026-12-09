"""Gate 1 pure-Python validation for the Per-Unit Micro Arena harness and scenarios."""

from pathlib import Path
import sys
import unittest
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
ARCHON_DIR = REPO_ROOT / "archon"
for p in (str(REPO_ROOT), str(ARCHON_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.position import Point2

from bot.skills.registry import ALL_SKILL_CLASSES
from micro_arena.arena_bot import compute_round_score
from micro_arena.opponent_bot import MicroOpponentBot, VALID_ENEMY_AI_MODES
from micro_arena.runner import load_scenarios


def _fake_unit(
    ut: UnitID,
    x: float,
    y: float,
    *,
    hp: float = 100.0,
    hp_max: float = 100.0,
    shield: float = 0.0,
    shield_max: float = 0.0,
    is_flying: bool = False,
    ground_range: float = 6.0,
    air_range: float = 6.0,
    can_attack_ground: bool = True,
    can_attack_air: bool = True,
    radius: float = 0.6,
):
    pos = Point2((x, y))
    u = SimpleNamespace(
        type_id=ut,
        position=pos,
        health=hp,
        health_max=hp_max,
        shield=shield,
        shield_max=shield_max,
        is_flying=is_flying,
        is_cloaked=False,
        is_revealed=True,
        ground_range=ground_range,
        air_range=air_range,
        can_attack_ground=can_attack_ground,
        can_attack_air=can_attack_air,
        radius=radius,
    )
    u.distance_to = lambda other: pos.distance_to(other.position)
    return u


class MicroArenaHarnessTests(unittest.TestCase):
    def test_all_combat_skills_have_scenario_coverage_and_hard_tier(self):
        scenarios = load_scenarios()
        by_skill: dict[str, list] = {}
        seen_names: set[str] = set()
        for sc in scenarios:
            self.assertNotIn(sc.name, seen_names, f"Duplicate scenario name: {sc.name}")
            seen_names.add(sc.name)
            self.assertIn(sc.enemy_ai, VALID_ENEMY_AI_MODES)
            self.assertIn(sc.tier, ("standard", "hard", "elite", "extreme"))
            self.assertGreater(len(sc.our_units), 0)
            self.assertGreater(len(sc.enemy_units), 0)
            for uname, qty in {**sc.our_units, **sc.enemy_units}.items():
                self.assertIn(uname.upper(), UnitID.__members__, f"Unknown UnitTypeId '{uname}' in {sc.name}")
                self.assertGreater(int(qty), 0)
            by_skill.setdefault(sc.skill, []).append(sc)

        # Every non-worker UnitSkill must have a Micro Arena suite with >=1 hard scenario
        for cls in ALL_SKILL_CLASSES:
            name = cls.name
            if name == "probe":
                continue
            self.assertIn(name, by_skill, f"Skill '{name}' has no Micro Arena scenario suite")
            tiers = {sc.tier for sc in by_skill[name]}
            self.assertIn("hard", tiers, f"Skill '{name}' must have at least one 'hard' tier scenario")

    def test_load_scenarios_filters_by_skill_scenario_tier_and_ai(self):
        hard_stalker = load_scenarios(skill_filter="stalker", tier_filter="hard", enemy_ai_override="kite")
        self.assertGreaterEqual(len(hard_stalker), 2)
        for sc in hard_stalker:
            self.assertEqual(sc.skill, "stalker")
            self.assertEqual(sc.tier, "hard")
            self.assertEqual(sc.enemy_ai, "kite")

        single = load_scenarios(scenario_filter="phoenix_vs_mutalisks")
        self.assertEqual(len(single), 1)
        self.assertEqual(single[0].skill, "phoenix")

    def test_compute_round_score_destroy_and_detect(self):
        won, score = compute_round_score(
            objective="destroy",
            our_alive=True,
            obs_alive=False,
            enemy_combat_left=0,
            mobile_enemies_left=0,
            survival_pct=0.8,
            killed_pct=1.0,
        )
        self.assertEqual(won, 1.0)
        self.assertAlmostEqual(score, 95.0)

        won_l, score_l = compute_round_score(
            objective="destroy",
            our_alive=False,
            obs_alive=False,
            enemy_combat_left=3,
            mobile_enemies_left=3,
            survival_pct=0.0,
            killed_pct=0.4,
        )
        self.assertEqual(won_l, 0.0)
        self.assertAlmostEqual(score_l, 10.0)

        won_obs, score_obs = compute_round_score(
            objective="survive_detect",
            our_alive=True,
            obs_alive=False,
            enemy_combat_left=0,
            mobile_enemies_left=0,
            survival_pct=0.9,
            killed_pct=1.0,
        )
        self.assertEqual(won_obs, 0.0)
        self.assertAlmostEqual(score_obs, 25.0)

    def test_opponent_bot_snipes_support_and_focuses_low_hp(self):
        viking = _fake_unit(UnitID.VIKINGFIGHTER, 0.0, 0.0, is_flying=True, air_range=9.0, can_attack_ground=False)
        colossus = _fake_unit(UnitID.COLOSSUS, 5.0, 0.0, hp=200.0, hp_max=200.0, shield=150.0, shield_max=150.0, is_flying=True)
        phoenix = _fake_unit(UnitID.PHOENIX, 4.5, 0.0, hp=120.0, hp_max=120.0, shield=60.0, shield_max=60.0, is_flying=True)

        target = MicroOpponentBot._pick_target(viking, [phoenix, colossus], snipe_support=True)
        self.assertIs(target, colossus)

        marine = _fake_unit(UnitID.MARINE, 0.0, 0.0, ground_range=5.0)
        full_stalker = _fake_unit(UnitID.STALKER, 4.0, 0.0, hp=80.0, hp_max=80.0, shield=80.0, shield_max=80.0)
        low_stalker = _fake_unit(UnitID.STALKER, 4.5, 0.0, hp=20.0, hp_max=80.0, shield=0.0, shield_max=80.0)
        target2 = MicroOpponentBot._pick_target(marine, [full_stalker, low_stalker], snipe_support=False)
        self.assertIs(target2, low_stalker)

    def test_immortal_dodges_corrosive_bile_effect(self):
        from sc2.ids.effect_id import EffectId
        from bot.skills.immortal import ImmortalSkill
        from bot.types import Posture, SkillContext

        moves: list[Point2] = []
        attacks: list = []
        imm = _fake_unit(UnitID.IMMORTAL, 20.0, 20.0, hp=200.0, hp_max=200.0, shield=100.0, shield_max=100.0)
        imm.tag = 1
        imm.weapon_cooldown = 0.0
        imm.attack_upgrade_level = 0
        imm.has_buff = lambda _b: False
        imm.move = lambda pt: moves.append(pt)
        imm.attack = lambda t: attacks.append(t)

        rav = _fake_unit(UnitID.RAVAGER, 25.0, 20.0, hp=120.0, hp_max=120.0, ground_range=6.0)
        rav.tag = 2
        rav.is_armored = False
        rav.armor = 1
        rav.armor_upgrade_level = 0
        rav.shield_upgrade_level = 0

        bile = SimpleNamespace(id=EffectId.RAVAGERCORROSIVEBILECP, positions=[Point2((20.2, 20.0))])
        fake_bot = SimpleNamespace(
            time=10.0,
            client=SimpleNamespace(game_step=4),
            state=SimpleNamespace(effects=[bile]),
            in_pathing_grid=lambda _pt: True,
        )
        ctx = SkillContext(
            bot=fake_bot,
            units=[imm],
            allies=[imm],
            enemies=[rav],
            target=Point2((25.0, 20.0)),
            retreat_point=Point2((10.0, 20.0)),
            posture=Posture.ATTACK,
            grid=None,
            air_grid=None,
            in_arena=True,
        )
        ImmortalSkill().execute(ctx)
        self.assertEqual(len(moves), 1)
        self.assertEqual(len(attacks), 0)
        self.assertGreater(moves[0].distance_to(Point2((20.2, 20.0))), 1.8)

    def test_adept_shoots_when_weapon_ready_even_at_low_shield(self):
        from bot.skills.adept import AdeptSkill
        from bot.types import Posture, SkillContext

        moves: list[Point2] = []
        attacks: list = []
        adept = _fake_unit(UnitID.ADEPT, 20.0, 20.0, hp=70.0, hp_max=70.0, shield=5.0, shield_max=70.0, ground_range=4.0)
        adept.tag = 1
        adept.weapon_cooldown = 0.0
        adept.shield_percentage = 5.0 / 70.0
        adept.health_percentage = 1.0
        adept.target_in_range = lambda e, bonus_distance=0.0: adept.distance_to(e) <= 4.0 + bonus_distance
        adept.move = lambda pt: moves.append(pt)
        adept.attack = lambda t: attacks.append(t)

        ling = _fake_unit(UnitID.ZERGLING, 22.0, 20.0, hp=35.0, hp_max=35.0, ground_range=0.1)
        ling.tag = 2
        ling.is_light = True

        fake_bot = SimpleNamespace(
            time=10.0,
            client=SimpleNamespace(game_step=4),
            in_pathing_grid=lambda _pt: True,
        )
        ctx = SkillContext(
            bot=fake_bot,
            units=[adept],
            allies=[adept],
            enemies=[ling],
            target=Point2((22.0, 20.0)),
            retreat_point=Point2((10.0, 20.0)),
            posture=Posture.ATTACK,
            grid=None,
            air_grid=None,
            in_arena=True,
        )
        AdeptSkill().execute(ctx)
        self.assertEqual(len(attacks), 1)
        self.assertEqual(len(moves), 0)

    def test_stalker_dodges_corrosive_bile_and_ignores_distant_bile(self):
        from sc2.ids.effect_id import EffectId
        from bot.skills.stalker import StalkerSkill
        from bot.types import Posture, SkillContext

        def _make_stalker(x: float, y: float, tag: int):
            moves: list[Point2] = []
            attacks: list = []
            st = _fake_unit(UnitID.STALKER, x, y, hp=80.0, hp_max=80.0, shield=80.0, shield_max=80.0, ground_range=6.0)
            st.tag = tag
            st.radius = 0.625
            st.weapon_cooldown = 0.0
            st.real_speed = 4.13
            st.attack_upgrade_level = 0
            st.has_buff = lambda _b: False
            st.move = lambda pt: moves.append(pt)
            st.attack = lambda t: attacks.append(t)
            return st, moves, attacks

        st_in, moves_in, attacks_in = _make_stalker(20.0, 20.0, 1)
        st_safe, moves_safe, attacks_safe = _make_stalker(20.0, 22.2, 2)

        rav = _fake_unit(UnitID.RAVAGER, 25.0, 20.0, hp=120.0, hp_max=120.0, ground_range=6.0)
        rav.tag = 3
        rav.radius = 0.75
        rav.real_speed = 3.85
        rav.is_armored = False
        rav.armor = 1
        rav.armor_upgrade_level = 0
        rav.shield_upgrade_level = 0
        rav.can_attack = True
        rav.has_buff = lambda _b: False

        bile = SimpleNamespace(id=EffectId.RAVAGERCORROSIVEBILECP, positions=[Point2((20.1, 20.0))])
        fake_bot = SimpleNamespace(
            time=10.0,
            client=SimpleNamespace(game_step=4),
            state=SimpleNamespace(effects=[bile]),
            already_pending_upgrade=lambda _u: 0.0,
            in_pathing_grid=lambda _pt: True,
        )
        ctx = SkillContext(
            bot=fake_bot,
            units=[st_in, st_safe],
            allies=[st_in, st_safe],
            enemies=[rav],
            target=Point2((25.0, 20.0)),
            retreat_point=Point2((10.0, 20.0)),
            posture=Posture.ATTACK,
            grid=None,
            air_grid=None,
            in_arena=True,
        )
        StalkerSkill().execute(ctx)
        # Stalker inside Corrosive Bile radius steps out; Stalker 2.2 tiles away keeps firing
        self.assertEqual(len(moves_in), 1)
        self.assertEqual(len(attacks_in), 0)
        self.assertGreater(moves_in[0].distance_to(Point2((20.1, 20.0))), 1.55)
        self.assertEqual(len(attacks_safe), 1)
        self.assertEqual(len(moves_safe), 0)

    def test_stalker_escorting_colossus_prioritizes_viking_over_marauder(self):
        from bot.skills.stalker import StalkerSkill
        from bot.types import Posture, SkillContext

        attacks: list = []
        st = _fake_unit(UnitID.STALKER, 20.0, 20.0, hp=80.0, hp_max=80.0, shield=80.0, shield_max=80.0, ground_range=6.0)
        st.tag = 1
        st.radius = 0.625
        st.air_range = 6.0
        st.can_attack_air = True
        st.weapon_cooldown = 0.0
        st.real_speed = 4.13
        st.attack_upgrade_level = 0
        st.has_buff = lambda _b: False
        st.move = lambda _pt: None
        st.attack = lambda t: attacks.append(t)

        col = _fake_unit(UnitID.COLOSSUS, 17.0, 20.0, hp=200.0, hp_max=200.0, shield=150.0, shield_max=150.0, ground_range=9.0)
        col.tag = 2

        mar = _fake_unit(UnitID.MARAUDER, 25.0, 20.0, hp=125.0, hp_max=125.0, ground_range=6.0)
        mar.tag = 3
        mar.radius = 0.5625
        mar.real_speed = 3.15
        mar.is_armored = True
        mar.armor = 1
        mar.armor_upgrade_level = 0
        mar.shield_upgrade_level = 0
        mar.can_attack = True
        mar.has_buff = lambda _b: False

        vik = _fake_unit(UnitID.VIKINGFIGHTER, 27.5, 20.0, hp=135.0, hp_max=135.0, ground_range=0.0)
        vik.tag = 4
        vik.is_flying = True
        vik.radius = 0.75
        vik.air_range = 9.0
        vik.real_speed = 3.85
        vik.is_armored = True
        vik.armor = 0
        vik.armor_upgrade_level = 0
        vik.shield_upgrade_level = 0
        vik.can_attack = True
        vik.can_attack_air = True
        vik.has_buff = lambda _b: False

        fake_bot = SimpleNamespace(
            time=10.0,
            client=SimpleNamespace(game_step=4),
            state=SimpleNamespace(effects=[]),
            already_pending_upgrade=lambda _u: 0.0,
            in_pathing_grid=lambda _pt: True,
        )
        ctx = SkillContext(
            bot=fake_bot,
            units=[st],
            allies=[st, col],
            enemies=[mar, vik],
            target=Point2((26.0, 20.0)),
            retreat_point=Point2((10.0, 20.0)),
            posture=Posture.ATTACK,
            grid=None,
            air_grid=None,
            in_arena=True,
        )
        StalkerSkill().execute(ctx)
        self.assertEqual(len(attacks), 1)
        self.assertEqual(attacks[0].type_id, UnitID.VIKINGFIGHTER)

    def test_high_templar_non_stacking_psi_storm_and_priority_feedback(self):
        from sc2.ids.ability_id import AbilityId
        from bot.skills.high_templar import HighTemplarSkill
        from bot.types import Posture, SkillContext

        casts_1: list = []
        casts_2: list = []

        def _make_ht(x: float, y: float, tag: int, energy: float, sink: list):
            ht = _fake_unit(UnitID.HIGHTEMPLAR, x, y, hp=40.0, hp_max=40.0, shield=40.0, shield_max=40.0, ground_range=6.0)
            ht.tag = tag
            ht.energy = energy
            ht.health_percentage = 1.0
            ht.move = lambda pt: sink.append(("move", pt))
            ht.__call__ = None
            return ht

        class _CallableHT:
            def __init__(self, x: float, y: float, tag: int, energy: float, sink: list):
                self._u = _fake_unit(UnitID.HIGHTEMPLAR, x, y, hp=40.0, hp_max=40.0, shield=40.0, shield_max=40.0, ground_range=6.0)
                self._u.tag = tag
                self._u.energy = energy
                self._u.health_percentage = 1.0
                self._u.move = lambda pt: sink.append(("move", pt))
                self._sink = sink

            def __getattr__(self, name):
                return getattr(self._u, name)

            def __call__(self, ability, target=None):
                self._sink.append((ability, target))

        ht1 = _CallableHT(20.0, 20.0, 1, 100.0, casts_1)
        ht2 = _CallableHT(20.0, 21.0, 2, 100.0, casts_2)

        # Clump of 4 Marines at (27, 20) + high-energy Ghost at (28, 22)
        marines = []
        for idx, (mx, my) in enumerate(((27.0, 20.0), (27.4, 20.3), (26.8, 19.7), (27.2, 19.9)), start=10):
            m = _fake_unit(UnitID.MARINE, mx, my, hp=45.0, hp_max=45.0, ground_range=5.0)
            m.tag = idx
            m.is_biological = True
            m.is_structure = False
            m.can_attack = True
            m.energy = 0.0
            marines.append(m)

        ghost = _fake_unit(UnitID.GHOST, 28.0, 22.0, hp=100.0, hp_max=100.0, ground_range=6.0)
        ghost.tag = 99
        ghost.is_biological = True
        ghost.is_structure = False
        ghost.can_attack = True
        ghost.energy = 100.0

        fake_bot = SimpleNamespace(
            time=10.0,
            state=SimpleNamespace(effects=[]),
            in_pathing_grid=lambda _pt: True,
        )
        ctx = SkillContext(
            bot=fake_bot,
            units=[ht1, ht2],
            allies=[ht1, ht2],
            enemies=[*marines, ghost],
            target=Point2((27.0, 20.0)),
            retreat_point=Point2((12.0, 20.0)),
            posture=Posture.ATTACK,
            grid=None,
            air_grid=None,
            in_arena=True,
        )
        skill = HighTemplarSkill()
        skill.execute(ctx)
        # HT1 Feedbacks lethal Ghost first; HT2 Storms the Marine clump (no double-Feedback, no double-Storm)
        self.assertEqual(casts_1[0][0], AbilityId.FEEDBACK_FEEDBACK)
        self.assertEqual(casts_1[0][1].tag, 99)
        self.assertEqual(casts_2[0][0], AbilityId.PSISTORM_PSISTORM)

        # A 3rd HT on the next tick must NOT double-storm the already-stormed Marine clump
        casts_3: list = []
        ht3 = _CallableHT(20.0, 19.0, 3, 100.0, casts_3)
        ctx3 = SkillContext(
            bot=fake_bot,
            units=[ht3],
            allies=[ht3],
            enemies=marines,
            target=Point2((27.0, 20.0)),
            retreat_point=Point2((12.0, 20.0)),
            posture=Posture.ATTACK,
            grid=None,
            air_grid=None,
            in_arena=True,
        )
        skill.execute(ctx3)
        self.assertFalse(any(c[0] == AbilityId.PSISTORM_PSISTORM for c in casts_3))

    def test_sentry_non_overlapping_guardian_shield_and_force_field(self):
        from sc2.ids.ability_id import AbilityId
        from bot.skills.sentry import SentrySkill
        from bot.types import Posture, SkillContext

        class _CallableSentry:
            def __init__(self, x: float, y: float, tag: int, energy: float, sink: list):
                self._u = _fake_unit(UnitID.SENTRY, x, y, hp=40.0, hp_max=40.0, shield=40.0, shield_max=40.0, ground_range=5.0)
                self._u.tag = tag
                self._u.energy = energy
                self._u.shield_percentage = 1.0
                self._u.weapon_cooldown = 0.0
                self._u.has_buff = lambda _b: False
                self._u.move = lambda pt: sink.append(("move", pt))
                self._u.attack = lambda t: sink.append(("attack", t))
                self._sink = sink

            def __getattr__(self, name):
                return getattr(self._u, name)

            def __call__(self, ability, target=None):
                self._sink.append((ability, target))

        casts_1: list = []
        casts_2: list = []
        s1 = _CallableSentry(20.0, 20.0, 1, 125.0, casts_1)
        s2 = _CallableSentry(20.5, 20.5, 2, 125.0, casts_2)

        # Clump of 3 Zealots approaching + 2 Marines shooting from range
        zealots = []
        for idx, (zx, zy) in enumerate(((25.0, 20.0), (25.3, 20.4), (25.1, 19.6)), start=10):
            z = _fake_unit(UnitID.ZEALOT, zx, zy, hp=100.0, hp_max=100.0, ground_range=0.1)
            z.tag = idx
            z.is_flying = False
            z.is_structure = False
            z.is_massive = False
            z.can_attack = True
            z.air_range = 0.0
            zealots.append(z)
        marine = _fake_unit(UnitID.MARINE, 27.0, 20.0, hp=45.0, hp_max=45.0, ground_range=5.0)
        marine.tag = 50
        marine.is_flying = False
        marine.is_structure = False
        marine.is_massive = False
        marine.can_attack = True
        marine.air_range = 5.0

        fake_bot = SimpleNamespace(
            time=10.0,
            state=SimpleNamespace(effects=[]),
            in_pathing_grid=lambda _pt: True,
        )
        ctx = SkillContext(
            bot=fake_bot,
            units=[s1, s2],
            allies=[s1, s2],
            enemies=[*zealots, marine],
            target=Point2((26.0, 20.0)),
            retreat_point=Point2((12.0, 20.0)),
            posture=Posture.ATTACK,
            grid=None,
            air_grid=None,
            in_arena=True,
        )
        SentrySkill().execute(ctx)
        # Sentry 1 pops Guardian Shield; Sentry 2 does NOT stack Guardian Shield and casts Force Field instead
        self.assertEqual(casts_1[0][0], AbilityId.GUARDIANSHIELD_GUARDIANSHIELD)
        self.assertEqual(casts_2[0][0], AbilityId.FORCEFIELD_FORCEFIELD)

    def test_disruptor_staggered_nova_and_friendly_fire_safe_orb_steering(self):
        from sc2.ids.ability_id import AbilityId
        from bot.skills.disruptor import DisruptorSkill
        from bot.types import Posture, SkillContext

        class _CallableDisruptor:
            def __init__(self, uid, x: float, y: float, tag: int, sink: list):
                self._u = _fake_unit(uid, x, y, hp=100.0, hp_max=100.0, shield=100.0, shield_max=100.0, ground_range=0.0)
                self._u.tag = tag
                self._u.is_flying = False
                self._u.move = lambda pt: sink.append(("move", pt))
                self._sink = sink

            def __getattr__(self, name):
                return getattr(self._u, name)

            def __call__(self, ability, target=None):
                self._sink.append((ability, target))

        c1: list = []
        c2: list = []
        orb_moves: list = []
        d1 = _CallableDisruptor(UnitID.DISRUPTOR, 20.0, 20.0, 1, c1)
        d2 = _CallableDisruptor(UnitID.DISRUPTOR, 20.0, 21.5, 2, c2)
        orb = _CallableDisruptor(UnitID.DISRUPTORPHASED, 24.0, 20.0, 3, orb_moves)
        ally_stalker = _fake_unit(UnitID.STALKER, 25.0, 20.0, hp=80.0, hp_max=80.0, shield=80.0, shield_max=80.0)
        ally_stalker.tag = 4
        ally_stalker.is_flying = False

        # Enemy clump 1 is hugging our Stalker (unsafe friendly fire); clump 2 at (28, 20) is safe
        e_unsafe = _fake_unit(UnitID.MARAUDER, 25.3, 20.0, hp=125.0, hp_max=125.0, ground_range=6.0)
        e_unsafe.tag = 10
        e_unsafe.is_flying = False
        e_unsafe.is_structure = False
        e_unsafe.can_attack = True

        e_safe1 = _fake_unit(UnitID.MARAUDER, 28.0, 20.0, hp=125.0, hp_max=125.0, ground_range=6.0)
        e_safe1.tag = 11
        e_safe1.is_flying = False
        e_safe1.is_structure = False
        e_safe1.can_attack = True

        e_safe2 = _fake_unit(UnitID.MARAUDER, 28.3, 20.4, hp=125.0, hp_max=125.0, ground_range=6.0)
        e_safe2.tag = 12
        e_safe2.is_flying = False
        e_safe2.is_structure = False
        e_safe2.can_attack = True

        fake_bot = SimpleNamespace(
            time=10.0,
            state=SimpleNamespace(effects=[]),
            in_pathing_grid=lambda _pt: True,
        )
        ctx = SkillContext(
            bot=fake_bot,
            units=[d1, d2, orb],
            allies=[d1, d2, orb, ally_stalker],
            enemies=[e_unsafe, e_safe1, e_safe2],
            target=Point2((28.0, 20.0)),
            retreat_point=Point2((12.0, 20.0)),
            posture=Posture.ATTACK,
            grid=None,
            air_grid=None,
            in_arena=True,
        )
        DisruptorSkill().execute(ctx)
        # Orb steers to safe clump at ~28.15 (far from ally_stalker at 25.0)
        self.assertEqual(orb_moves[0][0], "move")
        self.assertGreater(orb_moves[0][1].distance_to(ally_stalker.position), 1.95)
        # Disruptor 1 fires Nova; Disruptor 2 staggers (does NOT fire simultaneously)
        self.assertEqual(c1[0][0], AbilityId.EFFECT_PURIFICATIONNOVA)
        self.assertFalse(any(a[0] == AbilityId.EFFECT_PURIFICATIONNOVA for a in c2))

    def test_oracle_casts_revelation_and_activates_pulsar_beam(self):
        from sc2.ids.ability_id import AbilityId
        from bot.skills.oracle import OracleSkill
        from bot.types import Posture, SkillContext

        class _CallableOracle:
            def __init__(self, x: float, y: float, tag: int, energy: float, sink: list):
                self._u = _fake_unit(UnitID.ORACLE, x, y, hp=100.0, hp_max=100.0, shield=60.0, shield_max=60.0, ground_range=4.0)
                self._u.tag = tag
                self._u.is_flying = True
                self._u.energy = energy
                self._u.shield_percentage = 1.0
                self._u.health_percentage = 1.0
                self._u.has_buff = lambda _b: False
                self._u.move = lambda pt: sink.append(("move", pt))
                self._u.attack = lambda t: sink.append(("attack", t))
                self._sink = sink

            def __getattr__(self, name):
                return getattr(self._u, name)

            def __call__(self, ability, target=None):
                self._sink.append((ability, target))

        c1: list = []
        c2: list = []
        o1 = _CallableOracle(20.0, 20.0, 1, 100.0, c1)
        o2 = _CallableOracle(20.0, 21.0, 2, 100.0, c2)

        dt = _fake_unit(UnitID.DARKTEMPLAR, 25.0, 20.0, hp=40.0, hp_max=40.0, shield=80.0, shield_max=80.0, ground_range=0.1)
        dt.tag = 10
        dt.is_cloaked = True
        dt.is_burrowed = False
        dt.is_revealed = False
        dt.is_flying = False
        dt.can_attack_air = False

        ling = _fake_unit(UnitID.ZERGLING, 23.0, 21.0, hp=35.0, hp_max=35.0, ground_range=0.1)
        ling.tag = 11
        ling.is_cloaked = False
        ling.is_burrowed = False
        ling.is_revealed = True
        ling.is_flying = False
        ling.is_light = True
        ling.can_attack_air = False

        fake_bot = SimpleNamespace(time=10.0, state=SimpleNamespace(effects=[]))
        ctx = SkillContext(
            bot=fake_bot,
            units=[o1, o2],
            allies=[o1, o2],
            enemies=[dt, ling],
            target=Point2((25.0, 20.0)),
            retreat_point=Point2((12.0, 20.0)),
            posture=Posture.ATTACK,
            grid=None,
            air_grid=None,
            in_arena=True,
        )
        OracleSkill().execute(ctx)
        # Oracle 1 reveals cloaked DT; Oracle 2 skips duplicate Revelation and activates Pulsar Beam
        self.assertEqual(c1[0][0], AbilityId.ORACLEREVELATION_ORACLEREVELATION)
        self.assertEqual(c2[0][0], AbilityId.BEHAVIOR_PULSARBEAMON)

    def test_tempest_prioritizes_massive_air_and_avoids_overkill(self):
        from bot.skills.tempest import TempestSkill
        from bot.types import Posture, SkillContext

        a1: list = []
        a2: list = []
        t1 = _fake_unit(UnitID.TEMPEST, 20.0, 20.0, hp=200.0, hp_max=200.0, shield=100.0, shield_max=100.0, ground_range=10.0)
        t1.tag = 1
        t1.air_range = 14.0
        t1.can_attack_air = True
        t1.weapon_cooldown = 0.0
        t1.shield_percentage = 1.0
        t1.health_percentage = 1.0
        t1.attack_upgrade_level = 0
        t1.move = lambda _pt: None
        t1.attack = lambda e: a1.append(e)

        t2 = _fake_unit(UnitID.TEMPEST, 20.0, 21.5, hp=200.0, hp_max=200.0, shield=100.0, shield_max=100.0, ground_range=10.0)
        t2.tag = 2
        t2.air_range = 14.0
        t2.can_attack_air = True
        t2.weapon_cooldown = 0.0
        t2.shield_percentage = 1.0
        t2.health_percentage = 1.0
        t2.attack_upgrade_level = 0
        t2.move = lambda _pt: None
        t2.attack = lambda e: a2.append(e)

        # Low-HP Brood Lord (30 HP -> 1 Tempest shot kills it) + full-HP Brood Lord
        bl1 = _fake_unit(UnitID.BROODLORD, 30.0, 20.0, hp=30.0, hp_max=225.0, ground_range=10.0)
        bl1.tag = 10
        bl1.is_flying = True
        bl1.is_massive = True
        bl1.can_attack_air = False
        bl1.armor = 1
        bl1.armor_upgrade_level = 0
        bl1.shield_upgrade_level = 0

        bl2 = _fake_unit(UnitID.BROODLORD, 31.0, 21.0, hp=225.0, hp_max=225.0, ground_range=10.0)
        bl2.tag = 11
        bl2.is_flying = True
        bl2.is_massive = True
        bl2.can_attack_air = False
        bl2.armor = 1
        bl2.armor_upgrade_level = 0
        bl2.shield_upgrade_level = 0

        fake_bot = SimpleNamespace(time=10.0, client=SimpleNamespace(game_step=4))
        ctx = SkillContext(
            bot=fake_bot,
            units=[t1, t2],
            allies=[t1, t2],
            enemies=[bl1, bl2],
            target=Point2((30.0, 20.0)),
            retreat_point=Point2((10.0, 20.0)),
            posture=Posture.ATTACK,
            grid=None,
            air_grid=None,
            in_arena=True,
        )
        TempestSkill().execute(ctx)
        # Tempest 1 finishes low-HP bl1; Tempest 2 avoids overkill and shoots bl2
        self.assertEqual(a1[0].tag, 10)
        self.assertEqual(a2[0].tag, 11)

    def test_carrier_leash_kiting_and_dt_shadow_stride(self):
        from sc2.ids.ability_id import AbilityId
        from bot.skills.carrier import CarrierSkill
        from bot.skills.dark_templar import DarkTemplarSkill
        from bot.types import Posture, SkillContext

        # 1. Carrier launches at <=8.6 then glides back on next tick away from Corruptor
        c_moves: list = []
        c_attacks: list = []
        car = _fake_unit(UnitID.CARRIER, 20.0, 20.0, hp=300.0, hp_max=300.0, shield=150.0, shield_max=150.0, ground_range=8.0)
        car.tag = 1
        car.is_flying = True
        car.air_range = 8.0
        car.can_attack_air = True
        car.shield_percentage = 1.0
        car.health_percentage = 1.0
        car.move = lambda pt: c_moves.append(pt)
        car.attack = lambda t: c_attacks.append(t)

        cor = _fake_unit(UnitID.CORRUPTOR, 26.5, 20.0, hp=200.0, hp_max=200.0, ground_range=0.0)
        cor.tag = 10
        cor.is_flying = True
        cor.air_range = 6.0
        cor.can_attack_air = True

        fake_bot = SimpleNamespace(time=10.0, minerals=0.0)
        ctx_c = SkillContext(
            bot=fake_bot,
            units=[car],
            allies=[car],
            enemies=[cor],
            target=Point2((26.5, 20.0)),
            retreat_point=Point2((10.0, 20.0)),
            posture=Posture.ATTACK,
            grid=None,
            air_grid=None,
            in_arena=True,
        )
        c_skill = CarrierSkill()
        c_skill.execute(ctx_c)
        self.assertEqual(len(c_attacks), 1)
        fake_bot.time = 10.6
        c_skill.execute(ctx_c)
        self.assertEqual(len(c_moves), 1)
        self.assertLess(c_moves[0].x, car.position.x)

        # 2. Dark Templar Shadow-Strides onto Missile Turret detector
        dt_cmds: list = []

        class _CallableDT:
            def __init__(self):
                self._u = _fake_unit(UnitID.DARKTEMPLAR, 20.0, 20.0, hp=40.0, hp_max=40.0, shield=80.0, shield_max=80.0, ground_range=0.1)
                self._u.tag = 2
                self._u.shield_percentage = 1.0
                self._u.health_percentage = 1.0
                self._u.weapon_cooldown = 0.0
                self._u.is_revealed = True
                self._u.move = lambda pt: dt_cmds.append(("move", pt))
                self._u.attack = lambda t: dt_cmds.append(("attack", t))

            def __getattr__(self, name):
                return getattr(self._u, name)

            def __call__(self, ability, target=None):
                dt_cmds.append((ability, target))

        dt = _CallableDT()
        turret = _fake_unit(UnitID.MISSILETURRET, 25.0, 20.0, hp=250.0, hp_max=250.0, ground_range=0.0)
        turret.tag = 20
        turret.is_flying = False
        turret.can_attack = False

        fake_bot_dt = SimpleNamespace(
            time=10.0,
            client=SimpleNamespace(game_step=4),
            state=SimpleNamespace(effects=[]),
            already_pending_upgrade=lambda _u: 1.0,
            in_pathing_grid=lambda _pt: True,
        )
        ctx_dt = SkillContext(
            bot=fake_bot_dt,
            units=[dt],
            allies=[dt],
            enemies=[turret],
            target=Point2((25.0, 20.0)),
            retreat_point=Point2((10.0, 20.0)),
            posture=Posture.ATTACK,
            grid=None,
            air_grid=None,
            in_arena=True,
        )
        DarkTemplarSkill().execute(ctx_dt)
        self.assertEqual(dt_cmds[0][0], AbilityId.EFFECT_SHADOWSTRIDE)

    def test_warp_prism_picks_up_wounded_immortal_and_unloads_after_juggle(self):
        from sc2.ids.ability_id import AbilityId
        from bot.skills.warp_prism import WarpPrismSkill
        from bot.types import Posture, SkillContext

        cmds: list = []

        class _CallablePrism:
            def __init__(self):
                self._u = _fake_unit(UnitID.WARPPRISM, 18.0, 20.0, hp=80.0, hp_max=80.0, shield=100.0, shield_max=100.0, ground_range=0.0)
                self._u.tag = 1
                self._u.is_flying = True
                self._u.cargo_used = 0
                self._u.cargo_max = 8
                self._u.shield_percentage = 1.0
                self._u.health_percentage = 1.0
                self._u.move = lambda pt: cmds.append(("move", pt))

            def __getattr__(self, name):
                return getattr(self._u, name)

            def __call__(self, ability, target=None):
                cmds.append((ability, target))

        prism = _CallablePrism()
        imm = _fake_unit(UnitID.IMMORTAL, 22.0, 20.0, hp=120.0, hp_max=200.0, shield=0.0, shield_max=100.0, ground_range=6.0)
        imm.tag = 2
        imm.is_flying = False
        imm.shield_percentage = 0.0
        imm.health_percentage = 0.60
        imm.weapon_cooldown = 10.0

        roach = _fake_unit(UnitID.ROACH, 25.0, 20.0, hp=145.0, hp_max=145.0, ground_range=4.0)
        roach.tag = 10
        roach.is_flying = False
        roach.can_attack_ground = True
        roach.can_attack_air = False

        fake_bot = SimpleNamespace(time=10.0, in_pathing_grid=lambda _pt: True)
        ctx = SkillContext(
            bot=fake_bot,
            units=[prism],
            allies=[prism, imm],
            enemies=[roach],
            target=Point2((25.0, 20.0)),
            retreat_point=Point2((10.0, 20.0)),
            posture=Posture.ATTACK,
            grid=None,
            air_grid=None,
            in_arena=True,
        )
        skill = WarpPrismSkill()
        skill.execute(ctx)
        self.assertEqual(cmds[0][0], AbilityId.LOAD_WARPPRISM)
        self.assertEqual(cmds[0][1].tag, 2)

        # After holding 0.7s with cargo_used=4, Prism unloads Immortal back onto ground
        prism._u.cargo_used = 4
        fake_bot.time = 10.75
        skill.execute(ctx)
        self.assertEqual(cmds[-1][0], AbilityId.UNLOADALLAT_WARPPRISM)

    def test_mothership_casts_time_warp_and_snipes_detector(self):
        from sc2.ids.ability_id import AbilityId
        from bot.skills.mothership import MothershipSkill
        from bot.types import Posture, SkillContext

        cmds: list = []

        class _CallableMS:
            def __init__(self, energy: float):
                self._u = _fake_unit(UnitID.MOTHERSHIP, 20.0, 20.0, hp=350.0, hp_max=350.0, shield=350.0, shield_max=350.0, ground_range=7.0)
                self._u.tag = 1
                self._u.is_flying = True
                self._u.air_range = 7.0
                self._u.can_attack_air = True
                self._u.energy = energy
                self._u.shield_percentage = 1.0
                self._u.health_percentage = 1.0
                self._u.move = lambda pt: cmds.append(("move", pt))
                self._u.attack = lambda t: cmds.append(("attack", t))

            def __getattr__(self, name):
                return getattr(self._u, name)

            def __call__(self, ability, target=None):
                cmds.append((ability, target))

        ms = _CallableMS(125.0)
        raven = _fake_unit(UnitID.RAVEN, 26.0, 20.0, hp=140.0, hp_max=140.0, ground_range=0.0)
        raven.tag = 10
        raven.is_flying = True
        raven.can_attack = False
        raven.can_attack_air = False

        v1 = _fake_unit(UnitID.VIKINGFIGHTER, 26.5, 20.5, hp=135.0, hp_max=135.0, ground_range=0.0)
        v1.tag = 11
        v1.is_flying = True
        v1.air_range = 9.0
        v1.can_attack = True
        v1.can_attack_air = True

        v2 = _fake_unit(UnitID.VIKINGFIGHTER, 26.8, 19.8, hp=135.0, hp_max=135.0, ground_range=0.0)
        v2.tag = 12
        v2.is_flying = True
        v2.air_range = 9.0
        v2.can_attack = True
        v2.can_attack_air = True

        fake_bot = SimpleNamespace(time=10.0)
        ctx = SkillContext(
            bot=fake_bot,
            units=[ms],
            allies=[ms],
            enemies=[raven, v1, v2],
            target=Point2((26.0, 20.0)),
            retreat_point=Point2((10.0, 20.0)),
            posture=Posture.ATTACK,
            grid=None,
            air_grid=None,
            in_arena=True,
        )
        skill = MothershipSkill()
        skill.execute(ctx)
        self.assertEqual(cmds[0][0], AbilityId.EFFECT_TIMEWARP)

        # With <100 energy, Mothership snipes the enemy Raven detector first
        ms._u.energy = 25.0
        skill.execute(ctx)
        self.assertEqual(cmds[-1][0], "attack")
        self.assertEqual(cmds[-1][1].tag, 10)


class BaseSkillHelpersM1Tests(unittest.TestCase):
    def test_effective_range_checks_upgrades_safely(self):
        from sc2.ids.upgrade_id import UpgradeId
        from bot.skills.base import effective_range

        phx = _fake_unit(UnitID.PHOENIX, 10.0, 10.0, is_flying=True, air_range=5.0, radius=0.75)
        muta = _fake_unit(UnitID.MUTALISK, 15.0, 10.0, is_flying=True, radius=0.5)
        # Mock without _bot_object / is_mine -> base range
        self.assertAlmostEqual(effective_range(phx, muta), 5.0 + 0.75 + 0.5)

        phx.is_mine = True
        phx._bot_object = SimpleNamespace(state=SimpleNamespace(upgrades={UpgradeId.PHOENIXRANGEUPGRADE}))
        self.assertAlmostEqual(effective_range(phx, muta), 7.0 + 0.75 + 0.5)

        # Enemy Phoenix must not receive our upgrade
        phx.is_mine = False
        self.assertAlmostEqual(effective_range(phx, muta), 5.0 + 0.75 + 0.5)

        col = _fake_unit(UnitID.COLOSSUS, 10.0, 10.0, is_flying=False, ground_range=7.0, radius=1.0)
        marine = _fake_unit(UnitID.MARINE, 16.0, 10.0, is_flying=False, radius=0.375)
        col.is_mine = True
        col._bot_object = SimpleNamespace(state=SimpleNamespace(upgrades={UpgradeId.EXTENDEDTHERMALLANCE}))
        self.assertAlmostEqual(effective_range(col, marine), 9.0 + 1.0 + 0.375)

    def test_is_pathable_or_flyable_bounds_and_exception_safety(self):
        from sc2.position import Rect
        from bot.skills.base import is_pathable_or_flyable

        def strict_grid(pt: Point2) -> bool:
            assert 0 <= round(pt.x) < 64
            assert 0 <= round(pt.y) < 64
            return round(pt.x) >= 2

        bot = SimpleNamespace(
            game_info=SimpleNamespace(playable_area=Rect((0, 0, 64, 64))),
            in_pathing_grid=strict_grid,
        )
        ground_u = _fake_unit(UnitID.STALKER, 10.0, 10.0, is_flying=False)
        flyer_u = _fake_unit(UnitID.PHOENIX, 10.0, 10.0, is_flying=True)

        self.assertFalse(is_pathable_or_flyable(bot, ground_u, Point2((-1.0, 10.0))))
        self.assertFalse(is_pathable_or_flyable(bot, ground_u, Point2((1.0, 10.0))))
        self.assertTrue(is_pathable_or_flyable(bot, ground_u, Point2((5.0, 10.0))))

        # Flyers ignore ground pathing grid obstacles inside playable_area, but respect playable_area bounds
        self.assertTrue(is_pathable_or_flyable(bot, flyer_u, Point2((1.0, 10.0))))
        self.assertFalse(is_pathable_or_flyable(bot, flyer_u, Point2((64.5, 10.0))))
        self.assertFalse(is_pathable_or_flyable(bot, flyer_u, Point2((-0.5, 10.0))))

    def test_safe_retreat_point_bounds_and_flyer_corner_escape(self):
        from sc2.position import Rect
        from bot.skills.base import is_pathable_or_flyable, safe_retreat_point

        bot = SimpleNamespace(
            game_info=SimpleNamespace(playable_area=Rect((0, 0, 64, 64))),
            in_pathing_grid=lambda pt: 0.0 <= pt.x < 64.0 and 0.0 <= pt.y < 64.0,
        )
        # Flyer trapped near bottom-left corner with threat approaching diagonally
        phx = _fake_unit(UnitID.PHOENIX, 0.5, 0.5, is_flying=True, air_range=7.0)
        muta = _fake_unit(UnitID.MUTALISK, 4.5, 4.5, is_flying=True, air_range=3.0)
        retreat = safe_retreat_point(bot, phx, [muta], 4.0, Point2((0.0, 0.0)))
        self.assertTrue(is_pathable_or_flyable(bot, phx, retreat))
        self.assertGreater(retreat.distance_to(phx.position), 1.5)

        # Ground unit near edge with blocked midpoint prefers valid angled point
        st = _fake_unit(UnitID.STALKER, 5.0, 20.0, is_flying=False, ground_range=6.0)
        roach = _fake_unit(UnitID.ROACH, 9.0, 20.0, is_flying=False, ground_range=4.0)
        ground_bot = SimpleNamespace(
            game_info=SimpleNamespace(playable_area=Rect((0, 0, 64, 64))),
            in_pathing_grid=lambda pt: pt.x >= 4.0,
        )
        g_retreat = safe_retreat_point(
            ground_bot, st, [roach], 3.5, Point2((32.0, 20.0)), check_midpoint=True
        )
        self.assertTrue(is_pathable_or_flyable(ground_bot, st, g_retreat))
        self.assertGreaterEqual(g_retreat.x, 4.0)

    def test_tick_damage_ledger_sharing_and_mock_isolation(self):
        from bot.skills.base import get_tick_damage_ledger, record_assigned_damage

        # With integer game_loop, ledger is shared across callers on same tick and resets on next tick
        real_bot = SimpleNamespace(state=SimpleNamespace(game_loop=100))
        l1 = get_tick_damage_ledger(real_bot)
        l2 = get_tick_damage_ledger(real_bot)
        self.assertIs(l1, l2)
        record_assigned_damage(l1, 42, 20.0)
        self.assertAlmostEqual(l2[42], 20.0)

        real_bot.state.game_loop = 101
        l3 = get_tick_damage_ledger(real_bot)
        self.assertEqual(l3, {})

        # With missing game_loop (mock tests), every call gets a fresh isolated dict
        mock_bot = SimpleNamespace(time=10.0)
        m1 = get_tick_damage_ledger(mock_bot)
        record_assigned_damage(m1, 42, 50.0)
        m2 = get_tick_damage_ledger(mock_bot)
        self.assertEqual(m2, {})

        # Splash damage accounting records neighbors within splash_radius
        p = _fake_unit(UnitID.ZERGLING, 10.0, 10.0)
        p.tag = 1
        near = _fake_unit(UnitID.ZERGLING, 10.8, 10.0)
        near.tag = 2
        far = _fake_unit(UnitID.ZERGLING, 12.5, 10.0)
        far.tag = 3
        splash_ledger: dict[int, float] = {}
        record_assigned_damage(
            splash_ledger, 1, 25.0, splash_enemies=[p, near, far], splash_center=p.position, splash_radius=1.1
        )
        self.assertAlmostEqual(splash_ledger[1], 25.0)
        self.assertAlmostEqual(splash_ledger[2], 25.0)
        self.assertNotIn(3, splash_ledger)

    def test_estimate_unit_damage_typeerror_and_beam_fallbacks(self):
        from sc2.ids.buff_id import BuffId
        from bot.skills.base import estimate_unit_damage

        # 1-arg calculate_damage_vs_target mock (like test_combat_siege.py) triggers TypeError retry
        stalker_1arg = _fake_unit(UnitID.STALKER, 0.0, 0.0)
        stalker_1arg.calculate_damage_vs_target = lambda _target: (13.0, 1.34, 6.0)
        target = _fake_unit(UnitID.MARINE, 4.0, 0.0)
        self.assertAlmostEqual(estimate_unit_damage(stalker_1arg, target), 13.0)

        # Beam unit returning (0, 0, 0) uses unit-type fallback table + Prismatic Alignment buff
        vr = _fake_unit(UnitID.VOIDRAY, 0.0, 0.0, is_flying=True)
        vr.attack_upgrade_level = 0
        vr.calculate_damage_vs_target = lambda _t, include_overkill_damage=True: (0, 0, 0)
        vr.has_buff = lambda b: b == BuffId.VOIDRAYSWARMDAMAGEBOOST
        cor = _fake_unit(UnitID.CORRUPTOR, 5.0, 0.0, is_flying=True)
        cor.is_armored = True
        cor.armor = 2
        cor.armor_upgrade_level = 0
        # 6 base + 4 armored + 6 aligned - 2 armor = 14
        self.assertAlmostEqual(estimate_unit_damage(vr, cor), 14.0)

        # Oracle vs Light vs non-Light
        oracle = _fake_unit(UnitID.ORACLE, 0.0, 0.0, is_flying=True)
        ling = _fake_unit(UnitID.ZERGLING, 2.0, 0.0)
        ling.is_light = True
        ling.armor = 0
        self.assertAlmostEqual(estimate_unit_damage(oracle, ling), 22.0)

        roach = _fake_unit(UnitID.ROACH, 2.0, 0.0)
        roach.is_light = False
        roach.is_armored = True
        roach.armor = 1
        self.assertAlmostEqual(estimate_unit_damage(oracle, roach), 14.0)

        # Tempest vs Massive air
        temp = _fake_unit(UnitID.TEMPEST, 0.0, 0.0, is_flying=True)
        bl = _fake_unit(UnitID.BROODLORD, 10.0, 0.0, is_flying=True)
        bl.is_massive = True
        bl.armor = 1
        self.assertAlmostEqual(estimate_unit_damage(temp, bl), 51.0)

        # Other Protoss units covered in fallback table
        dt = _fake_unit(UnitID.DARKTEMPLAR, 0.0, 0.0)
        self.assertAlmostEqual(estimate_unit_damage(dt, ling), 45.0)
        adept = _fake_unit(UnitID.ADEPT, 0.0, 0.0)
        self.assertAlmostEqual(estimate_unit_damage(adept, ling), 22.0)
        imm = _fake_unit(UnitID.IMMORTAL, 0.0, 0.0)
        self.assertAlmostEqual(estimate_unit_damage(imm, roach), 49.0)
        carrier = _fake_unit(UnitID.CARRIER, 0.0, 0.0, is_flying=True)
        self.assertAlmostEqual(estimate_unit_damage(carrier, ling), 10.0)

    def test_damage_and_velocity_trackers_same_tick_double_dispatch_safe(self):
        from bot.skills.base import DamageTracker, VelocityTracker

        # DamageTracker: CombatCoordinator splits main_group and reinf_group on the same tick
        dt_tracker = DamageTracker()
        u_main = _fake_unit(UnitID.STALKER, 20.0, 20.0, hp=80.0, hp_max=80.0, shield=80.0, shield_max=80.0)
        u_main.tag = 1
        u_reinf = _fake_unit(UnitID.STALKER, 5.0, 5.0, hp=80.0, hp_max=80.0, shield=80.0, shield_max=80.0)
        u_reinf.tag = 2

        dt_tracker.update([u_main], now=10.0)
        dt_tracker.update([u_reinf], now=10.0)
        # On next tick u_main takes 25 dmg: sibling dispatch at 10.0 must NOT have wiped u_main's prev_ehp
        u_main.shield = 55.0
        lost = dt_tracker.update([u_main], now=10.2)
        self.assertAlmostEqual(lost[1], 25.0)
        self.assertTrue(dt_tracker.recently_hit(1, now=10.2))

        # VelocityTracker: dt < 0.05 (same-tick double-dispatch) must preserve cached velocity
        vt = VelocityTracker()
        enemy = _fake_unit(UnitID.ZERGLING, 10.0, 10.0)
        enemy.tag = 99
        enemy.real_speed = 4.13
        vt.update([enemy], now=10.0)

        enemy.position = Point2((11.0, 10.0))
        vel1 = vt.update([enemy], now=10.25)
        self.assertAlmostEqual(vel1[99][0], 4.0)

        # Second dispatch in the same game tick (dt == 0.0) must NOT zero the cached velocity
        vel2 = vt.update([enemy], now=10.25)
        self.assertAlmostEqual(vel2[99][0], 4.0)

        # After ttl expires, stale entries are pruned
        vel_after_ttl = vt.update([], now=16.0, ttl=5.0)
        self.assertEqual(vel_after_ttl, {})

    def test_collect_danger_effects_with_novas_and_flyer_dodge(self):
        from sc2.ids.effect_id import EffectId
        from sc2.position import Rect
        from bot.skills.base import collect_danger_effects, dodge_effect_point

        bile = SimpleNamespace(id=EffectId.RAVAGERCORROSIVEBILECP, positions=[Point2((20.0, 20.0))])
        nova = _fake_unit(UnitID.DISRUPTORPHASED, 25.0, 20.0)
        bot = SimpleNamespace(
            game_info=SimpleNamespace(playable_area=Rect((0, 0, 64, 64))),
            state=SimpleNamespace(effects=[bile]),
            in_pathing_grid=lambda _pt: False,  # unpathable ground everywhere
        )

        # Default 1-arg call ignores Novas
        zones_default = collect_danger_effects(bot)
        self.assertEqual(len(zones_default), 1)

        zones_with_novas = collect_danger_effects(bot, enemies=[nova], include_novas=True)
        self.assertEqual(len(zones_with_novas), 2)
        self.assertAlmostEqual(zones_with_novas[1][1], 1.75)

        # Flying Oracle dodges Bile even when ground pathing grid returns False
        oracle = _fake_unit(UnitID.ORACLE, 20.2, 20.0, is_flying=True)
        dodge_pt = dodge_effect_point(bot, oracle, zones_with_novas, Point2((10.0, 20.0)))
        self.assertIsNotNone(dodge_pt)
        self.assertGreater(dodge_pt.distance_to(Point2((20.0, 20.0))), 1.25 + 0.6)

    def test_pick_best_target_with_assigned_damage_avoids_overkill(self):
        from bot.skills.base import pick_best_target

        st = _fake_unit(UnitID.STALKER, 20.0, 20.0, ground_range=6.0)
        e1 = _fake_unit(UnitID.MARINE, 24.0, 20.0, hp=10.0, hp_max=45.0)
        e1.tag = 1
        e2 = _fake_unit(UnitID.MARINE, 24.5, 20.0, hp=45.0, hp_max=45.0)
        e2.tag = 2

        # Without assigned_damage, picks injured e1
        self.assertIs(pick_best_target(st, [e1, e2]), e1)
        # Once 13 dmg is assigned to 10 HP e1, switches cleanly to e2
        self.assertIs(pick_best_target(st, [e1, e2], assigned_damage={1: 13.0}), e2)

    def test_can_shoot_target_excludes_disruptor_phased_nova(self):
        from bot.skills.base import can_shoot_target, collect_danger_effects

        nova = _fake_unit(UnitID.DISRUPTORPHASED, 22.0, 20.0, is_flying=False)
        for uid, flying in (
            (UnitID.STALKER, False),
            (UnitID.VOIDRAY, True),
            (UnitID.ORACLE, True),
            (UnitID.CARRIER, True),
        ):
            shooter = _fake_unit(uid, 20.0, 20.0, is_flying=flying)
            self.assertFalse(can_shoot_target(shooter, nova))

        # Danger effect collection still detects DISRUPTORPHASED even though can_shoot_target is False
        zones = collect_danger_effects(SimpleNamespace(state=SimpleNamespace(effects=[])), enemies=[nova], include_novas=True)
        self.assertEqual(len(zones), 1)
        self.assertAlmostEqual(zones[0][1], 1.75)

    def test_degenerate_empty_playable_area_does_not_clamp_or_block(self):
        from sc2.position import Rect
        from bot.skills.base import is_pathable_or_flyable, safe_retreat_point

        bot = SimpleNamespace(
            game_info=SimpleNamespace(playable_area=Rect((0, 0, 0, 0))),
            in_pathing_grid=lambda _pt: True,
        )
        stalker = _fake_unit(UnitID.STALKER, 20.0, 20.0, is_flying=False, ground_range=6.0)
        roach = _fake_unit(UnitID.ROACH, 24.0, 20.0, is_flying=False, ground_range=4.0)
        self.assertTrue(is_pathable_or_flyable(bot, stalker, Point2((20.0, 20.0))))

        retreat = safe_retreat_point(bot, stalker, [roach], 3.5, Point2((12.0, 20.0)))
        self.assertGreater(retreat.x, 0.0)
        self.assertGreater(retreat.y, 0.0)
        self.assertLess(retreat.x, stalker.position.x)

    def test_opponent_bot_cleanup_needed_kills_non_base_units_and_updates_telemetry(self):
        import asyncio
        from micro_arena.opponent_bot import ArenaSharedState

        killed: list[list[int]] = []

        async def _debug_kill(tags):
            killed.append(list(tags))

        shared = ArenaSharedState(fight_active=True, cleanup_needed=True)
        opp = MicroOpponentBot(shared)
        zergling = _fake_unit(UnitID.ZERGLING, 30.0, 30.0)
        zergling.tag = 101
        zergling.can_attack = True
        zergling.attack = lambda _t: self.fail("Should not attack during cleanup_needed")
        spore = _fake_unit(UnitID.SPORECRAWLER, 32.0, 30.0)
        spore.tag = 102
        spore.can_attack = True
        hatch = _fake_unit(UnitID.HATCHERY, 10.0, 10.0)
        hatch.tag = 103
        hatch.can_attack = False
        drone = _fake_unit(UnitID.DRONE, 11.0, 10.0)
        drone.tag = 104
        drone.can_attack = True

        opp._units = [zergling, drone]
        opp._structures = [spore, hatch]
        # BotAI exposes .units / .structures as properties or attributes; set on instance dict safely
        opp.__dict__["units"] = [zergling, drone]
        opp.__dict__["structures"] = [spore, hatch]
        opp.__dict__["enemy_units"] = []
        opp.client = SimpleNamespace(debug_kill_unit=_debug_kill)
        opp.calculate_unit_value = lambda _uid: SimpleNamespace(minerals=50, vespene=0)

        asyncio.run(opp.on_step(10))
        self.assertEqual(killed, [[101, 102]])
        self.assertEqual(shared.p2_unit_count, 2)

        # Once units are removed on the next tick, telemetry drops to 0
        opp.__dict__["units"] = [drone]
        opp.__dict__["structures"] = [hatch]
        asyncio.run(opp.on_step(11))
        self.assertEqual(shared.p2_unit_count, 0)


if __name__ == "__main__":
    unittest.main()
