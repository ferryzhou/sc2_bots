"""Single-process multi-round SC2 Micro Arena harness.

Runs N controlled micro scenarios × R rounds back-to-back inside ONE headless
SC2 game using the Debug API (debug_create_unit / debug_kill_unit / debug_upgrade).
Each unit type is controlled exclusively by its isolated UnitSkill from
archon/bot/skills/, guaranteeing zero coupling to macro or other skills.

Supports both:
- Deterministic sparring opponent (`MicroOpponentBot`) with configurable
  `enemy_ai` profiles (a_move, focus_fire, kite, snipe_support, smart)
- Legacy Blizzard `Computer(VeryHard)` mode (`enemy_ai: computer`)
"""

from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any
import json
import math
import sys

from sc2.bot_ai import BotAI
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.position import Point2

REPO_ROOT = Path(__file__).resolve().parent.parent
ARCHON_DIR = REPO_ROOT / "archon"
if str(ARCHON_DIR) not in sys.path:
    sys.path.insert(0, str(ARCHON_DIR))

import bot.compat  # noqa: F401
from bot.skills.registry import build_skill_registry
from bot.types import Posture, SkillContext
from micro_arena.opponent_bot import ArenaSharedState, BASE_TYPES, WORKER_TYPES

ARENA_RADIUS = 55.0

FRONTLINE_TYPES = {
    UnitID.ZEALOT,
    UnitID.ARCHON,
    UnitID.IMMORTAL,
    UnitID.ZERGLING,
    UnitID.BANELING,
    UnitID.ROACH,
    UnitID.MARAUDER,
    UnitID.DARKTEMPLAR,
    UnitID.HELLIONTANK,
}
BACKLINE_TYPES = {
    UnitID.COLOSSUS,
    UnitID.DISRUPTOR,
    UnitID.HIGHTEMPLAR,
    UnitID.SENTRY,
    UnitID.WARPPRISM,
    UnitID.OBSERVER,
    UnitID.MEDIVAC,
    UnitID.RAVEN,
    UnitID.GHOST,
    UnitID.INFESTOR,
    UnitID.VIPER,
    UnitID.SIEGETANK,
    UnitID.SIEGETANKSIEGED,
    UnitID.BANSHEE,
    UnitID.RAVAGER,
    UnitID.TEMPEST,
    UnitID.CARRIER,
    UnitID.MISSILETURRET,
}

POSTURE_MAP: dict[str, Posture] = {
    "attack": Posture.ATTACK,
    "defend": Posture.DEFEND,
    "hold": Posture.HOLD,
    "pressure": Posture.PRESSURE,
}

AMBIENT_TYPES = {
    UnitID.LARVA,
    UnitID.EGG,
    UnitID.CREEPTUMOR,
    UnitID.CREEPTUMORBURROWED,
    UnitID.CREEPTUMORQUEEN,
}


@dataclass
class Scenario:
    name: str
    skill: str
    our_units: dict[str, int]
    enemy_units: dict[str, int]
    spawn_distance: float = 14.0
    rounds: int = 3
    max_seconds: float = 40.0
    upgrades: bool = False
    objective: str = "destroy"  # "destroy" or "survive_detect"
    enemy_ai: str = "smart"  # a_move | focus_fire | kite | snipe_support | smart | computer
    tier: str = "standard"  # standard | hard
    formation: str = "layered"  # layered | tight
    enemy_upgrades: bool | None = None
    posture: str = "attack"
    our_race: str = "protoss"

    @property
    def effective_enemy_upgrades(self) -> bool:
        return self.upgrades if self.enemy_upgrades is None else self.enemy_upgrades


def _unit_id(name: str) -> UnitID:
    return UnitID[name.upper()]


def compute_round_score(
    *,
    objective: str,
    our_alive: bool,
    obs_alive: bool,
    enemy_combat_left: int,
    mobile_enemies_left: int,
    survival_pct: float,
    killed_pct: float,
) -> tuple[float, float]:
    """Pure scoring helper (also unit-tested in Gate 1)."""
    if objective == "survive_detect":
        won = 1.0 if (obs_alive and mobile_enemies_left == 0) else (0.5 if obs_alive else 0.0)
        score = 50.0 * won + 25.0 * (1.0 if obs_alive else 0.0) + 25.0 * killed_pct
        return won, score

    if enemy_combat_left == 0 and our_alive:
        won = 1.0
    elif not our_alive:
        won = 0.0
    else:
        won = 0.5 if killed_pct > (1.0 - survival_pct) else 0.0
    score = 50.0 * won + 25.0 * killed_pct + 25.0 * survival_pct
    return won, score


class MicroArenaBot(BotAI):
    """Drives a batch of micro scenarios inside a single SC2 process."""

    def __init__(
        self,
        scenarios: list[Scenario],
        out_json: Path,
        target_skill: str | None = None,
        shared: ArenaSharedState | None = None,
        registry_builder: Any = None,
        context_cls: Any = None,
        posture_map: dict[str, Any] | None = None,
        game_step: int | None = None,
    ) -> None:
        super().__init__()
        self.scenarios = scenarios
        self.out_json = out_json
        self.target_skill = target_skill
        self.shared = shared or ArenaSharedState()
        self._registry_builder = registry_builder or build_skill_registry
        self._context_cls = context_cls or SkillContext
        self._posture_map = posture_map if posture_map is not None else POSTURE_MAP
        self._default_posture = self._posture_map.get("attack", Posture.ATTACK)
        self._game_step = game_step
        self._by_unit, self._by_name = self._registry_builder()

        # Round state machine
        self._queue: list[tuple[Scenario, int]] = [
            (sc, r) for sc in scenarios for r in range(sc.rounds)
        ]
        self._q_idx = 0
        self._phase = "INIT"
        self._wait_until_iter = 0
        self._round_start_time = 0.0
        self._upgrades_applied = False

        self._our_init_val = 0.0
        self._enemy_init_val = 0.0
        self._our_init_hp = 0.0
        self._our_init_count = 0
        self._enemy_init_count = 0
        self._dps_active_ticks = 0
        self._dps_total_ticks = 0

        self._round_our_tags: set[int] = set()
        self._round_enemy_tags: set[int] = set()
        self._our_spawn_pos = Point2((0.0, 0.0))
        self._enemy_spawn_pos = Point2((0.0, 0.0))
        self._arena_center = Point2((0.0, 0.0))

        self._results: dict[str, list[dict[str, Any]]] = defaultdict(list)

    async def on_start(self) -> None:
        if self._game_step is not None:
            self.client.game_step = int(self._game_step)
        self._arena_center = self._find_open_arena_center()
        self.shared.arena_center = self._arena_center
        await self.client.debug_show_map()
        # Kill all starting workers and ambient Zerg Overlords so neither side mines/builds/skew-values
        # (leave corner townhalls alive so SC2 never ends the match early).
        ambient_overlords = [u.tag for u in self.units if u.type_id == UnitID.OVERLORD]
        workers_to_kill = (
            [u.tag for u in self.workers]
            + [e.tag for e in self.enemy_units if e.type_id in WORKER_TYPES]
            + ambient_overlords
        )
        if workers_to_kill:
            await self.client.debug_kill_unit(workers_to_kill)
        self._phase = "CLEANUP"
        self._wait_until_iter = 6

    def _is_open_disk(self, center: Point2, radius: int = 10) -> tuple[float, bool]:
        """Return (pathable_fraction, flat_terrain) for integer grid points within radius."""
        cx, cy = int(round(center.x)), int(round(center.y))
        base_h = self.get_terrain_height(center)
        total = 0
        good = 0
        flat = True
        r2 = radius * radius
        for dx in range(-radius, radius + 1, 2):
            for dy in range(-radius, radius + 1, 2):
                if dx * dx + dy * dy > r2:
                    continue
                p = Point2((cx + dx, cy + dy))
                total += 1
                if self.in_pathing_grid(p):
                    if abs(self.get_terrain_height(p) - base_h) <= 1:
                        good += 1
                    else:
                        flat = False
        return (good / max(1, total)), flat

    def _find_open_arena_center(self) -> Point2:
        center = self.game_info.map_center
        best_pt = center
        best_score = -1.0
        # Spiral out from map center to find a flat, unobstructed circular arena (radius >= 11)
        candidates = [center]
        for radius in range(2, 46, 3):
            for deg in range(0, 360, 20):
                rad = math.radians(deg)
                candidates.append(
                    Point2((center.x + radius * math.cos(rad), center.y + radius * math.sin(rad)))
                )
        for cand in candidates:
            if not self.in_pathing_grid(cand):
                continue
            frac, flat = self._is_open_disk(cand, radius=11)
            score = frac + (0.05 if flat else 0.0) - 0.0005 * cand.distance_to(center)
            if score > best_score:
                best_score = score
                best_pt = cand
            if frac >= 0.99 and flat:
                return cand
        return best_pt

    def _current_scenario_units(self, side: str) -> set[str]:
        if self._q_idx >= len(self._queue):
            return set()
        sc, _ = self._queue[self._q_idx]
        mapping = sc.our_units if side == "ours" else sc.enemy_units
        return {k.upper() for k in mapping}

    def _all_non_base_our_units(self):
        allow_overlord = "OVERLORD" in self._current_scenario_units("ours")
        return [
            u
            for u in self.units
            if u.type_id not in BASE_TYPES
            and u.type_id not in WORKER_TYPES
            and u.type_id not in AMBIENT_TYPES
            and (allow_overlord or u.type_id != UnitID.OVERLORD)
        ]

    def _all_non_base_enemy_units(self):
        allow_overlord = "OVERLORD" in self._current_scenario_units("enemy")
        units = [
            e
            for e in self.enemy_units
            if e.type_id not in BASE_TYPES
            and e.type_id not in WORKER_TYPES
            and e.type_id not in AMBIENT_TYPES
            and (allow_overlord or e.type_id != UnitID.OVERLORD)
        ]
        structs = [s for s in self.enemy_structures if s.type_id not in BASE_TYPES]
        return units, structs

    def _round_ours(self):
        live = self._all_non_base_our_units()
        for u in live:
            if u.type_id in (UnitID.ARCHON, UnitID.DISRUPTORPHASED) and u.tag not in self._round_our_tags:
                self._round_our_tags.add(u.tag)
        return [u for u in live if u.tag in self._round_our_tags]

    def _round_enemies(self):
        units = [e for e in self.enemy_units if e.tag in self._round_enemy_tags]
        structs = [s for s in self.enemy_structures if s.tag in self._round_enemy_tags]
        return units, structs

    def _value(self, units) -> float:
        total = 0.0
        for u in units:
            try:
                c = self.calculate_unit_value(u.type_id)
                total += float(c.minerals + c.vespene)
            except Exception:
                total += 100.0
        return total

    @staticmethod
    def _hp_sum(units) -> float:
        return sum(float(u.health + u.shield) for u in units)

    def _spawn_pos_for(self, uid: UnitID, base_pos: Point2, toward_pos: Point2, formation: str) -> Point2:
        if formation != "layered":
            return base_pos
        if uid in FRONTLINE_TYPES:
            cand = base_pos.towards(toward_pos, 1.5)
        elif uid in BACKLINE_TYPES:
            cand = base_pos.towards(toward_pos, -2.5)
        else:
            return base_pos
        return cand if self.in_pathing_grid(cand) else base_pos

    async def on_step(self, iteration: int) -> None:
        if iteration < self._wait_until_iter:
            return

        if self._q_idx >= len(self._queue):
            self.shared.fight_active = False
            self.shared.done = True
            self._write_report()
            try:
                await self.client.leave()
            except Exception:
                pass
            return

        sc, round_idx = self._queue[self._q_idx]

        if self._phase == "CLEANUP":
            self.shared.fight_active = False
            ours = self._all_non_base_our_units()
            e_units, e_structs = self._all_non_base_enemy_units()
            tags = [u.tag for u in ours] + [e.tag for e in e_units] + [s.tag for s in e_structs]
            p2_remaining = sc.enemy_ai != "computer" and self.shared.p2_unit_count > 0
            if tags or p2_remaining:
                self.shared.cleanup_needed = True
                if tags:
                    await self.client.debug_kill_unit(tags)
                self._wait_until_iter = iteration + 4
                return
            self.shared.cleanup_needed = False
            if sc.upgrades and not self._upgrades_applied:
                await self.client.debug_upgrade()
                self._upgrades_applied = True
                self._wait_until_iter = iteration + 4
                return
            if sc.effective_enemy_upgrades and sc.enemy_ai != "computer" and not self.shared.enemy_upgrades_applied:
                self.shared.want_enemy_upgrades = True
                self._wait_until_iter = iteration + 4
                return
            self._phase = "SPAWN"

        if self._phase == "SPAWN":
            angle = math.radians((round_idx * 45) % 360)
            half = sc.spawn_distance / 2.0
            dx, dy = half * math.cos(angle), half * math.sin(angle)
            our_pos = Point2((self._arena_center.x - dx, self._arena_center.y - dy))
            enemy_pos = Point2((self._arena_center.x + dx, self._arena_center.y + dy))
            if not self.in_pathing_grid(our_pos) or not self.in_pathing_grid(enemy_pos):
                our_pos = Point2((self._arena_center.x - half, self._arena_center.y))
                enemy_pos = Point2((self._arena_center.x + half, self._arena_center.y))
            self._our_spawn_pos = our_pos
            self._enemy_spawn_pos = enemy_pos
            self.shared.our_spawn_pos = our_pos
            self.shared.enemy_spawn_pos = enemy_pos
            self.shared.enemy_ai = sc.enemy_ai

            cmds = []
            for uname, qty in sc.our_units.items():
                uid = _unit_id(uname)
                pos = self._spawn_pos_for(uid, our_pos, enemy_pos, sc.formation)
                cmds.append([uid, int(qty), pos, 1])
            for uname, qty in sc.enemy_units.items():
                uid = _unit_id(uname)
                pos = self._spawn_pos_for(uid, enemy_pos, our_pos, sc.formation)
                cmds.append([uid, int(qty), pos, 2])
            await self.client.debug_create_unit(cmds)
            self._phase = "SETTLE"
            self._wait_until_iter = iteration + 2
            return

        if self._phase == "SETTLE":
            ours = self._all_non_base_our_units()
            e_units, e_structs = self._all_non_base_enemy_units()
            self._round_our_tags = {u.tag for u in ours}
            self._round_enemy_tags = {e.tag for e in e_units} | {s.tag for s in e_structs}
            self._our_init_val = max(1.0, self._value(ours))
            self._our_init_hp = max(1.0, self._hp_sum(ours))
            self._our_init_count = len(ours)
            if sc.enemy_ai != "computer":
                self._enemy_init_val = max(1.0, self.shared.p2_total_value)
                self._enemy_init_count = self.shared.p2_unit_count
            else:
                self._enemy_init_val = max(1.0, self._value(e_units) + self._value(e_structs))
                self._enemy_init_count = len(e_units) + len(e_structs)
            exp_our = sum(int(v) for v in sc.our_units.values())
            exp_enemy = sum(int(v) for v in sc.enemy_units.values())
            if self._our_init_count < exp_our or self._enemy_init_count < exp_enemy:
                print(
                    f"[WARN] {sc.name} r{round_idx}: spawn mismatch "
                    f"ours={self._our_init_count}/{exp_our} enemies={self._enemy_init_count}/{exp_enemy} "
                    f"center={self._arena_center} our_pos={self._our_spawn_pos} enemy_pos={self._enemy_spawn_pos}"
                )
            self._dps_active_ticks = 0
            self._dps_total_ticks = 0
            self._round_start_time = self.time
            caster_tags = [
                u.tag
                for u in ours
                if u.type_id in (UnitID.HIGHTEMPLAR, UnitID.SENTRY, UnitID.ORACLE, UnitID.MOTHERSHIP)
            ]
            if caster_tags:
                await self.client.debug_set_unit_value(caster_tags, 1, 125.0)
            self._by_unit, self._by_name = self._registry_builder()
            self.shared.fight_active = True
            self._phase = "FIGHT"

        if self._phase == "FIGHT":
            ours = self._round_ours()
            if sc.enemy_ai != "computer":
                e_units, e_structs = self._all_non_base_enemy_units()
                enemy_combat_count = self.shared.p2_combat_count
            else:
                e_units, e_structs = self._round_enemies()
                enemy_combat_count = sum(1 for e in (e_units + e_structs) if self._is_combat_unit(e))
            all_enemies = e_units + e_structs
            elapsed = self.time - self._round_start_time

            our_combat = [
                u
                for u in ours
                if self._is_combat_unit(u)
                or u.type_id == UnitID.OBSERVER
                or (u.type_id == UnitID.WARPPRISM and getattr(u, "cargo_used", 0) > 0)
            ]

            done = (
                len(our_combat) == 0
                or enemy_combat_count == 0
                or elapsed >= sc.max_seconds
            )
            if done:
                self.shared.fight_active = False
                self._record_round(sc, round_idx, ours, all_enemies, elapsed)
                self._q_idx += 1
                self._phase = "CLEANUP"
                self._wait_until_iter = iteration + 4
                return

            # Track DPS uptime across non-support combat units
            for u in ours:
                if self._is_combat_unit(u):
                    self._dps_total_ticks += 1
                    if u.weapon_cooldown > 0 or u.is_attacking:
                        self._dps_active_ticks += 1

            # Target live enemy centroid so skills chase if enemy kites/retreats
            if e_units:
                ex = sum(e.position.x for e in e_units) / len(e_units)
                ey = sum(e.position.y for e in e_units) / len(e_units)
                live_target = Point2((ex, ey))
            elif sc.enemy_ai != "computer" and self.shared.p2_centroid is not None:
                live_target = self.shared.p2_centroid
            elif e_structs:
                live_target = e_structs[0].position
            else:
                live_target = self._enemy_spawn_pos

            retreat_pt = self._our_spawn_pos.towards(live_target, -8.0)
            posture = self._posture_map.get(sc.posture.lower(), self._default_posture)
            by_type = defaultdict(list)
            for u in ours:
                by_type[u.type_id].append(u)

            for ut, group in by_type.items():
                skill = self._by_unit.get(ut) or self._by_unit.get(getattr(ut, "name", str(ut)).upper())
                if skill is not None:
                    ctx = self._context_cls(
                        bot=self,
                        units=group,
                        allies=ours,
                        enemies=all_enemies,
                        target=live_target,
                        retreat_point=retreat_pt,
                        posture=posture,
                        grid=None,
                        air_grid=None,
                        in_arena=True,
                    )
                    skill.execute(ctx)
                else:
                    for u in group:
                        u.attack(live_target)

    @staticmethod
    def _is_combat_unit(u) -> bool:
        return u.can_attack or u.type_id in {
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

    def _record_round(self, sc: Scenario, round_idx: int, ours, all_enemies, elapsed: float) -> None:
        our_rem = self._value(ours)
        if sc.enemy_ai != "computer":
            enemy_rem = self.shared.p2_total_value
            enemy_combat_left = self.shared.p2_combat_count
            mobile_enemies_left = self.shared.p2_mobile_count
            enemy_rem_count = self.shared.p2_unit_count
        else:
            enemy_rem = self._value(all_enemies)
            enemy_combat_left = sum(1 for e in all_enemies if self._is_combat_unit(e))
            mobile_enemies_left = sum(1 for e in all_enemies if not e.is_structure)
            enemy_rem_count = len(all_enemies)

        our_lost = max(0.0, self._our_init_val - our_rem)
        enemy_killed = max(0.0, self._enemy_init_val - enemy_rem)

        survival_pct = min(1.0, our_rem / self._our_init_val)
        killed_pct = min(1.0, enemy_killed / self._enemy_init_val)
        hp_surv_pct = min(1.0, self._hp_sum(ours) / self._our_init_hp)
        dps_uptime_pct = (
            self._dps_active_ticks / self._dps_total_ticks
            if self._dps_total_ticks > 0
            else 0.0
        )
        trade_ratio = enemy_killed / max(50.0, our_lost)
        timed_out = elapsed >= sc.max_seconds

        obs_alive = any(u.type_id == UnitID.OBSERVER for u in ours)

        won, score = compute_round_score(
            objective=sc.objective,
            our_alive=len(ours) > 0,
            obs_alive=obs_alive,
            enemy_combat_left=enemy_combat_left,
            mobile_enemies_left=mobile_enemies_left,
            survival_pct=survival_pct,
            killed_pct=killed_pct,
        )

        self._results[sc.name].append(
            {
                "round": round_idx,
                "won": round(won, 3),
                "score": round(score, 2),
                "survival_pct": round(survival_pct * 100.0, 1),
                "hp_surv_pct": round(hp_surv_pct * 100.0, 1),
                "killed_pct": round(killed_pct * 100.0, 1),
                "trade_ratio": round(trade_ratio, 2),
                "dps_uptime_pct": round(dps_uptime_pct * 100.0, 1),
                "our_lost_units": max(0, self._our_init_count - len(ours)),
                "enemy_killed_units": max(0, self._enemy_init_count - enemy_rem_count),
                "timed_out": timed_out,
                "elapsed_s": round(elapsed, 1),
            }
        )

    def _write_report(self) -> None:
        by_skill: dict[str, dict[str, Any]] = {}
        for sc in self.scenarios:
            rounds = self._results.get(sc.name, [])
            if not rounds:
                continue
            n = len(rounds)
            avg_score = round(sum(r["score"] for r in rounds) / n, 2)
            avg_win = round(sum(r["won"] for r in rounds) / n * 100.0, 1)
            avg_surv = round(sum(r["survival_pct"] for r in rounds) / n, 1)
            avg_hp = round(sum(r["hp_surv_pct"] for r in rounds) / n, 1)
            avg_kill = round(sum(r["killed_pct"] for r in rounds) / n, 1)
            avg_trade = round(sum(r["trade_ratio"] for r in rounds) / n, 2)
            avg_dps = round(sum(r["dps_uptime_pct"] for r in rounds) / n, 1)
            timeout_pct = round(sum(1 for r in rounds if r["timed_out"]) / n * 100.0, 1)
            avg_elapsed = round(sum(r["elapsed_s"] for r in rounds) / n, 1)

            sk = by_skill.setdefault(sc.skill, {"scenarios": {}, "composite_score": 0.0})
            sk["scenarios"][sc.name] = {
                "score": avg_score,
                "win_pct": avg_win,
                "survival_pct": avg_surv,
                "hp_surv_pct": avg_hp,
                "killed_pct": avg_kill,
                "trade_ratio": avg_trade,
                "dps_uptime_pct": avg_dps,
                "timeout_pct": timeout_pct,
                "avg_elapsed_s": avg_elapsed,
                "tier": sc.tier,
                "enemy_ai": sc.enemy_ai,
                "rounds": n,
                "raw": rounds,
            }

        for sk_name, sk_data in by_skill.items():
            sc_scores = [v["score"] for v in sk_data["scenarios"].values()]
            sk_data["composite_score"] = round(sum(sc_scores) / max(1, len(sc_scores)), 2)

        self.out_json.parent.mkdir(parents=True, exist_ok=True)
        self.out_json.write_text(json.dumps({"skills": by_skill}, indent=2) + "\n")
