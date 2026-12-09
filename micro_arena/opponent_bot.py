"""Deterministic sparring opponent bot for the Per-Unit Micro Arena.

Replaces Blizzard's built-in Computer(VeryHard) AI—which randomly retreats
debug-spawned units back to its corner base, rarely focus-fires, and causes
high timeout variance—with a controllable, deterministic micro opponent.

Supported enemy_ai profiles:
  - a_move        : Attack-move directly at our army (baseline sanity check).
  - focus_fire    : Focus lowest-HP reachable target + use combat abilities.
  - kite          : Focus-fire + stutter-step back on weapon cooldown vs shorter range.
  - snipe_support : Prioritize Observers, Colossi, Medivacs, Immortals + abilities.
  - smart         : Full tactical micro (abilities + focus-fire + kiting + support snipe).
"""

from dataclasses import dataclass, field

from sc2.bot_ai import BotAI
from sc2.ids.ability_id import AbilityId
from sc2.ids.buff_id import BuffId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.position import Point2
from sc2.unit import Unit

BASE_TYPES = {
    UnitID.NEXUS,
    UnitID.COMMANDCENTER,
    UnitID.ORBITALCOMMAND,
    UnitID.PLANETARYFORTRESS,
    UnitID.HATCHERY,
    UnitID.LAIR,
    UnitID.HIVE,
}
WORKER_TYPES = {UnitID.PROBE, UnitID.SCV, UnitID.DRONE}

SUPPORT_SNIPE_BONUS: dict[UnitID, float] = {
    UnitID.OBSERVER: 120.0,
    UnitID.HIGHTEMPLAR: 95.0,
    UnitID.COLOSSUS: 90.0,
    UnitID.WARPPRISM: 85.0,
    UnitID.MEDIVAC: 80.0,
    UnitID.IMMORTAL: 50.0,
    UnitID.VOIDRAY: 40.0,
    UnitID.PHOENIX: 35.0,
}

BEAM_RANGE: dict[UnitID, float] = {
    UnitID.VOIDRAY: 6.0,
    UnitID.CARRIER: 8.0,
}

VALID_ENEMY_AI_MODES = ("a_move", "focus_fire", "kite", "snipe_support", "smart", "computer")


@dataclass
class ArenaSharedState:
    """In-process state shared between MicroArenaBot (P1) and MicroOpponentBot (P2)."""

    fight_active: bool = False
    enemy_ai: str = "smart"
    want_enemy_upgrades: bool = False
    enemy_upgrades_applied: bool = False
    our_spawn_pos: Point2 = field(default_factory=lambda: Point2((0.0, 0.0)))
    enemy_spawn_pos: Point2 = field(default_factory=lambda: Point2((0.0, 0.0)))
    arena_center: Point2 = field(default_factory=lambda: Point2((0.0, 0.0)))
    done: bool = False
    cleanup_needed: bool = False
    # Ground-truth Player 2 unit stats (avoids fog-of-war clipping at spawn_distance > 9)
    p2_unit_count: int = 0
    p2_combat_count: int = 0
    p2_mobile_count: int = 0
    p2_total_value: float = 0.0
    p2_centroid: Point2 | None = None


def _can_shoot(unit: Unit, target: Unit) -> bool:
    if target.is_cloaked and not target.is_revealed:
        return False
    if unit.type_id in BEAM_RANGE:
        return True
    if target.is_flying:
        return unit.can_attack_air
    return unit.can_attack_ground


def _eff_range(unit: Unit, target: Unit) -> float:
    if unit.type_id in BEAM_RANGE:
        base = BEAM_RANGE[unit.type_id]
    else:
        base = unit.air_range if target.is_flying else unit.ground_range
    return base + unit.radius + target.radius


def _step_away(unit: Unit, threats: list[Unit], distance: float, fallback: Point2) -> Point2:
    if not threats:
        return fallback
    cx = sum(t.position.x for t in threats) / len(threats)
    cy = sum(t.position.y for t in threats) / len(threats)
    center = Point2((cx, cy))
    if unit.position.distance_to(center) < 0.1:
        return fallback
    return unit.position.towards(center, -distance)


class MicroOpponentBot(BotAI):
    """Deterministic Player-2 sparring opponent for MicroArenaBot."""

    def __init__(self, shared: ArenaSharedState) -> None:
        super().__init__()
        self.shared = shared
        self._ability_cd: dict[tuple[int, str], float] = {}

    async def on_start(self) -> None:
        await self.client.debug_show_map()
        if self.workers:
            await self.client.debug_kill_unit([w.tag for w in self.workers])

    def _update_shared_telemetry(self) -> list[Unit]:
        ours = [u for u in self.units if u.type_id not in BASE_TYPES and u.type_id not in WORKER_TYPES]
        structs = [s for s in self.structures if s.type_id not in BASE_TYPES]
        all_p2 = ours + structs
        self.shared.p2_unit_count = len(all_p2)
        self.shared.p2_mobile_count = len(ours)
        self.shared.p2_combat_count = sum(
            1
            for u in all_p2
            if u.can_attack
            or u.type_id
            in {
                UnitID.VOIDRAY,
                UnitID.CARRIER,
                UnitID.ORACLE,
                UnitID.BANSHEE,
                UnitID.DISRUPTOR,
                UnitID.WIDOWMINE,
                UnitID.WIDOWMINEBURROWED,
                UnitID.LURKERMP,
                UnitID.LURKERMPBURROWED,
                UnitID.BANELING,
                UnitID.RAVAGER,
            }
        )
        val = 0.0
        for u in all_p2:
            try:
                c = self.calculate_unit_value(u.type_id)
                val += float(c.minerals + c.vespene)
            except Exception:
                val += 100.0
        self.shared.p2_total_value = val
        if ours:
            cx = sum(u.position.x for u in ours) / len(ours)
            cy = sum(u.position.y for u in ours) / len(ours)
            self.shared.p2_centroid = Point2((cx, cy))
        elif structs:
            self.shared.p2_centroid = structs[0].position
        else:
            self.shared.p2_centroid = None
        return ours

    async def on_step(self, iteration: int) -> None:
        if self.shared.done:
            return

        if self.shared.cleanup_needed:
            ours = [u for u in self.units if u.type_id not in BASE_TYPES and u.type_id not in WORKER_TYPES]
            structs = [s for s in self.structures if s.type_id not in BASE_TYPES]
            tags = [u.tag for u in ours] + [s.tag for s in structs]
            if tags:
                await self.client.debug_kill_unit(tags)
            self._update_shared_telemetry()
            return

        ours = self._update_shared_telemetry()

        if self.shared.want_enemy_upgrades and not self.shared.enemy_upgrades_applied:
            await self.client.debug_upgrade()
            self.shared.enemy_upgrades_applied = True
            return

        if not self.shared.fight_active:
            return

        mode = self.shared.enemy_ai
        if mode == "computer":
            return

        if not ours:
            return

        enemies = [
            e
            for e in self.enemy_units
            if e.type_id not in BASE_TYPES
            and e.type_id not in WORKER_TYPES
            and (not e.is_cloaked or e.is_revealed)
        ]
        if not enemies:
            return

        ex = sum(e.position.x for e in enemies) / len(enemies)
        ey = sum(e.position.y for e in enemies) / len(enemies)
        enemy_center = Point2((ex, ey))

        if mode == "a_move":
            for u in ours:
                if u.type_id == UnitID.MEDIVAC:
                    self._micro_medivac(u, ours, enemy_center)
                else:
                    u.attack(enemy_center)
            return

        use_abilities = mode in ("focus_fire", "kite", "snipe_support", "smart")
        do_kite = mode in ("kite", "smart")
        snipe_support = mode in ("snipe_support", "smart")

        now = self.time
        # Pre-select a shared focus target near the enemy centroid for cohesive focus-fire
        for u in ours:
            if u.type_id == UnitID.MEDIVAC:
                self._micro_medivac(u, ours, enemy_center)
                continue

            if use_abilities and self._try_abilities(u, enemies, now):
                continue

            shootable = [e for e in enemies if _can_shoot(u, e)]
            if not shootable:
                # Non-shooting / mismatched units stay near fight center
                if u.distance_to(enemy_center) > 6.0:
                    u.move(enemy_center)
                continue

            # Wounded Blink-back for enemy Stalkers in kite/smart mode
            if (
                do_kite
                and u.type_id == UnitID.STALKER
                and u.shield_percentage < 0.15
                and now >= self._ability_cd.get((u.tag, "blink"), 0.0)
            ):
                blink_pt = _step_away(u, shootable, 7.0, self.shared.enemy_spawn_pos)
                if self.in_pathing_grid(blink_pt):
                    u(AbilityId.EFFECT_BLINK_STALKER, blink_pt)
                    self._ability_cd[(u.tag, "blink")] = now + 7.2
                    continue

            # Kiting on weapon cooldown against shorter-range threats
            if do_kite and u.weapon_cooldown > 0 and u.type_id not in (
                UnitID.ZERGLING,
                UnitID.ZEALOT,
                UnitID.BANELING,
                UnitID.DARKTEMPLAR,
                UnitID.SIEGETANKSIEGED,
            ):
                threats = [
                    e
                    for e in enemies
                    if _can_shoot(e, u)
                    and u.distance_to(e) <= _eff_range(e, u) + 1.5
                    and _eff_range(u, e) >= _eff_range(e, u) - 0.5
                ]
                if threats:
                    retreat_pt = _step_away(u, threats, 3.0, self.shared.enemy_spawn_pos)
                    if u.is_flying or self.in_pathing_grid(retreat_pt):
                        u.move(retreat_pt)
                        continue

            target = self._pick_target(u, shootable, snipe_support=snipe_support)
            if target is not None:
                u.attack(target)
            else:
                u.attack(enemy_center)

    def _micro_medivac(self, medivac: Unit, allies: list[Unit], enemy_center: Point2) -> None:
        bio = [a for a in allies if a.is_biological and a.tag != medivac.tag]
        if not bio:
            medivac.move(self.shared.enemy_spawn_pos)
            return
        injured = [a for a in bio if a.health_percentage < 0.99]
        if injured:
            patient = min(injured, key=lambda a: (a.health_percentage, medivac.distance_to(a)))
            medivac(AbilityId.MEDIVACHEAL_HEAL, patient)
        else:
            cx = sum(a.position.x for a in bio) / len(bio)
            cy = sum(a.position.y for a in bio) / len(bio)
            follow_pt = Point2((cx, cy)).towards(enemy_center, -2.5)
            medivac.move(follow_pt)

    def _try_abilities(self, u: Unit, enemies: list[Unit], now: float) -> bool:
        ut = u.type_id
        closest = min(enemies, key=lambda e: u.distance_to(e))
        dist = u.distance_to(closest)

        # Marine / Marauder Stimpack
        if ut == UnitID.MARINE:
            if (
                dist <= 8.5
                and u.health_percentage > 0.5
                and not u.has_buff(BuffId.STIMPACK)
                and now >= self._ability_cd.get((u.tag, "stim"), 0.0)
            ):
                u(AbilityId.EFFECT_STIM_MARINE)
                self._ability_cd[(u.tag, "stim")] = now + 10.0
                return True
        elif ut == UnitID.MARAUDER:
            if (
                dist <= 8.5
                and u.health_percentage > 0.5
                and not u.has_buff(BuffId.STIMPACKMARAUDER)
                and now >= self._ability_cd.get((u.tag, "stim"), 0.0)
            ):
                u(AbilityId.EFFECT_STIM_MARAUDER)
                self._ability_cd[(u.tag, "stim")] = now + 10.0
                return True

        # Banshee Cloak
        elif ut == UnitID.BANSHEE:
            if (
                dist <= 13.0
                and not u.is_cloaked
                and u.energy >= 28
                and now >= self._ability_cd.get((u.tag, "cloak"), 0.0)
            ):
                u(AbilityId.BEHAVIOR_CLOAKON_BANSHEE)
                self._ability_cd[(u.tag, "cloak")] = now + 4.0
                return True

        # Void Ray Prismatic Alignment
        elif ut == UnitID.VOIDRAY:
            armored_near = any(e.is_armored and u.distance_to(e) <= 7.5 for e in enemies)
            if (
                (armored_near or dist <= 6.5)
                and now >= self._ability_cd.get((u.tag, "align"), 0.0)
            ):
                u(AbilityId.EFFECT_VOIDRAYPRISMATICALIGNMENT)
                self._ability_cd[(u.tag, "align")] = now + 22.0
                return True

        # Siege Tank Siege Mode
        elif ut == UnitID.SIEGETANK:
            ground_near = [e for e in enemies if not e.is_flying and u.distance_to(e) <= 13.0]
            too_close = any(not e.is_flying and u.distance_to(e) <= 3.0 for e in enemies)
            if ground_near and not too_close and now >= self._ability_cd.get((u.tag, "siege"), 0.0):
                u(AbilityId.SIEGEMODE_SIEGEMODE)
                self._ability_cd[(u.tag, "siege")] = now + 5.0
                return True

        # Ravager Corrosive Bile
        elif ut == UnitID.RAVAGER:
            in_bile = [e for e in enemies if u.distance_to(e) <= 9.0]
            if in_bile and now >= self._ability_cd.get((u.tag, "bile"), 0.0):
                target = max(in_bile, key=lambda e: (e.health_max + e.shield_max, -u.distance_to(e)))
                u(AbilityId.EFFECT_CORROSIVEBILE, target.position)
                self._ability_cd[(u.tag, "bile")] = now + 7.2
                return True

        # Lurker Burrow when ground enemies are within spine range (9)
        elif ut == UnitID.LURKERMP:
            ground_near = [e for e in enemies if not e.is_flying and u.distance_to(e) <= 9.2]
            if ground_near and now >= self._ability_cd.get((u.tag, "burrow"), 0.0):
                u(AbilityId.BURROWDOWN_LURKER)
                self._ability_cd[(u.tag, "burrow")] = now + 4.0
                return True

        return False

    @staticmethod
    def _pick_target(u: Unit, shootable: list[Unit], snipe_support: bool) -> Unit | None:
        best: Unit | None = None
        best_score = -1e9
        for e in shootable:
            d = u.distance_to(e)
            rng = _eff_range(u, e)
            hp_max = max(1.0, e.health_max + e.shield_max)
            hp_frac = (e.health + e.shield) / hp_max
            in_range_bonus = 50.0 if d <= rng + 0.25 else -9.0 * (d - rng)
            low_hp_bonus = 45.0 * (1.0 - hp_frac)
            support_bonus = SUPPORT_SNIPE_BONUS.get(e.type_id, 0.0) if snipe_support else 0.0
            # Vikings / air-only shooters strongly prefer Colossi and high-value air
            if u.type_id == UnitID.VIKINGFIGHTER and e.type_id == UnitID.COLOSSUS:
                support_bonus += 60.0
            score = in_range_bonus + low_hp_bonus + support_bonus - 1.5 * d
            if score > best_score:
                best_score = score
                best = e
        return best
