"""Single-process multi-round SC2 Micro Arena harness.

Runs N controlled micro scenarios × R rounds back-to-back inside ONE headless
SC2 game using the Debug API (debug_create_unit / debug_kill_unit / debug_upgrade).
Each unit type is controlled exclusively by its isolated UnitSkill from
archon/bot/skills/, guaranteeing zero coupling to macro or other skills.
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

ARENA_RADIUS = 55.0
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


def _unit_id(name: str) -> UnitID:
    return UnitID[name.upper()]


class MicroArenaBot(BotAI):
    """Drives a batch of micro scenarios inside a single SC2 process."""

    def __init__(
        self,
        scenarios: list[Scenario],
        out_json: Path,
        target_skill: str | None = None,
    ) -> None:
        super().__init__()
        self.scenarios = scenarios
        self.out_json = out_json
        self.target_skill = target_skill
        self._by_unit, self._by_name = build_skill_registry()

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
        self._round_our_tags: set[int] = set()
        self._round_enemy_tags: set[int] = set()
        self._our_spawn_pos = Point2((0.0, 0.0))
        self._enemy_spawn_pos = Point2((0.0, 0.0))
        self._arena_center = Point2((0.0, 0.0))

        self._results: dict[str, list[dict[str, Any]]] = defaultdict(list)

    async def on_start(self) -> None:
        self._arena_center = self._find_open_arena_center()
        await self.client.debug_show_map()
        # Kill all starting workers so neither side mines/builds during micro tests
        # (leave corner townhalls alive so SC2 never ends the match early).
        workers_to_kill = [u.tag for u in self.workers] + [
            e.tag for e in self.enemy_units if e.type_id in WORKER_TYPES
        ]
        if workers_to_kill:
            await self.client.debug_kill_unit(workers_to_kill)
        self._phase = "CLEANUP"
        self._wait_until_iter = 6

    def _find_open_arena_center(self) -> Point2:
        center = self.game_info.map_center
        if self.in_pathing_grid(center):
            return center
        for radius in range(2, 24, 2):
            for deg in range(0, 360, 30):
                rad = math.radians(deg)
                p = Point2((center.x + radius * math.cos(rad), center.y + radius * math.sin(rad)))
                if self.in_pathing_grid(p):
                    return p
        return center

    def _all_non_base_our_units(self):
        return [u for u in self.units if u.type_id not in BASE_TYPES and u.type_id not in WORKER_TYPES]

    def _all_non_base_enemy_units(self):
        units = [e for e in self.enemy_units if e.type_id not in BASE_TYPES and e.type_id not in WORKER_TYPES]
        structs = [s for s in self.enemy_structures if s.type_id not in BASE_TYPES]
        return units, structs

    def _round_ours(self):
        return [u for u in self.units if u.tag in self._round_our_tags]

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

    async def on_step(self, iteration: int) -> None:
        if iteration < self._wait_until_iter:
            return

        if self._q_idx >= len(self._queue):
            self._write_report()
            await self.client.leave()
            return

        sc, round_idx = self._queue[self._q_idx]

        if self._phase == "CLEANUP":
            ours = self._all_non_base_our_units()
            e_units, e_structs = self._all_non_base_enemy_units()
            tags = [u.tag for u in ours] + [e.tag for e in e_units] + [s.tag for s in e_structs]
            if tags:
                await self.client.debug_kill_unit(tags)
                self._wait_until_iter = iteration + 6
                return
            if sc.upgrades and not self._upgrades_applied:
                await self.client.debug_upgrade()
                self._upgrades_applied = True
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

            cmds = []
            for uname, qty in sc.our_units.items():
                cmds.append([_unit_id(uname), int(qty), our_pos, 1])
            for uname, qty in sc.enemy_units.items():
                cmds.append([_unit_id(uname), int(qty), enemy_pos, 2])
            await self.client.debug_create_unit(cmds)
            self._phase = "SETTLE"
            self._wait_until_iter = iteration + 4
            return

        if self._phase == "SETTLE":
            ours = self._all_non_base_our_units()
            e_units, e_structs = self._all_non_base_enemy_units()
            self._round_our_tags = {u.tag for u in ours}
            self._round_enemy_tags = {e.tag for e in e_units} | {s.tag for s in e_structs}
            self._our_init_val = max(1.0, self._value(ours))
            self._enemy_init_val = max(1.0, self._value(e_units) + self._value(e_structs))
            self._round_start_time = self.time
            self._by_unit, self._by_name = build_skill_registry()
            self._phase = "FIGHT"

        if self._phase == "FIGHT":
            ours = self._round_ours()
            e_units, e_structs = self._round_enemies()
            all_enemies = e_units + e_structs
            elapsed = self.time - self._round_start_time

            our_combat = [u for u in ours if self._is_combat_unit(u) or u.type_id == UnitID.OBSERVER]
            enemy_combat = [e for e in all_enemies if self._is_combat_unit(e)]

            done = (
                len(our_combat) == 0
                or len(enemy_combat) == 0
                or elapsed >= sc.max_seconds
            )
            if done:
                self._record_round(sc, round_idx, ours, all_enemies, elapsed)
                self._q_idx += 1
                self._phase = "CLEANUP"
                self._wait_until_iter = iteration + 4
                return

            # Target live enemy centroid so skills chase if enemy kites/retreats
            if e_units:
                ex = sum(e.position.x for e in e_units) / len(e_units)
                ey = sum(e.position.y for e in e_units) / len(e_units)
                live_target = Point2((ex, ey))
            elif e_structs:
                live_target = e_structs[0].position
            else:
                live_target = self._enemy_spawn_pos

            retreat_pt = self._our_spawn_pos.towards(live_target, -8.0)
            by_type = defaultdict(list)
            for u in ours:
                by_type[u.type_id].append(u)

            for ut, group in by_type.items():
                skill = self._by_unit.get(ut)
                if skill is not None:
                    ctx = SkillContext(
                        bot=self,
                        units=group,
                        allies=ours,
                        enemies=e_units,
                        target=live_target,
                        retreat_point=retreat_pt,
                        posture=Posture.ATTACK,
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
        }

    def _record_round(self, sc: Scenario, round_idx: int, ours, all_enemies, elapsed: float) -> None:
        our_rem = self._value(ours)
        enemy_rem = self._value(all_enemies)
        our_lost = max(0.0, self._our_init_val - our_rem)
        enemy_killed = max(0.0, self._enemy_init_val - enemy_rem)

        survival_pct = min(1.0, our_rem / self._our_init_val)
        killed_pct = min(1.0, enemy_killed / self._enemy_init_val)
        trade_ratio = enemy_killed / max(50.0, our_lost)

        enemy_combat_left = [e for e in all_enemies if self._is_combat_unit(e)]
        our_alive = len(ours) > 0
        if sc.objective == "survive_detect":
            obs_alive = any(u.type_id == UnitID.OBSERVER for u in ours)
            # Win requires observer survived AND non-structure enemies killed (or >50% killed)
            mobile_enemies = [e for e in all_enemies if not e.is_structure]
            won = 1.0 if (obs_alive and len(mobile_enemies) == 0) else (0.5 if obs_alive else 0.0)
            score = 50.0 * won + 25.0 * (1.0 if obs_alive else 0.0) + 25.0 * killed_pct
        else:
            if len(enemy_combat_left) == 0 and our_alive:
                won = 1.0
            elif not our_alive:
                won = 0.0
            else:
                won = 0.5 if killed_pct > (1.0 - survival_pct) else 0.0
            score = 50.0 * won + 25.0 * killed_pct + 25.0 * survival_pct

        self._results[sc.name].append(
            {
                "round": round_idx,
                "won": round(won, 3),
                "score": round(score, 2),
                "survival_pct": round(survival_pct * 100.0, 1),
                "killed_pct": round(killed_pct * 100.0, 1),
                "trade_ratio": round(trade_ratio, 2),
                "elapsed_s": round(elapsed, 1),
            }
        )

    def _write_report(self) -> None:
        by_skill: dict[str, dict[str, Any]] = {}
        for sc in self.scenarios:
            rounds = self._results.get(sc.name, [])
            if not rounds:
                continue
            avg_score = round(sum(r["score"] for r in rounds) / len(rounds), 2)
            avg_win = round(sum(r["won"] for r in rounds) / len(rounds) * 100.0, 1)
            avg_surv = round(sum(r["survival_pct"] for r in rounds) / len(rounds), 1)
            avg_kill = round(sum(r["killed_pct"] for r in rounds) / len(rounds), 1)
            avg_trade = round(sum(r["trade_ratio"] for r in rounds) / len(rounds), 2)
            sk = by_skill.setdefault(sc.skill, {"scenarios": {}, "composite_score": 0.0})
            sk["scenarios"][sc.name] = {
                "score": avg_score,
                "win_pct": avg_win,
                "survival_pct": avg_surv,
                "killed_pct": avg_kill,
                "trade_ratio": avg_trade,
                "rounds": len(rounds),
                "raw": rounds,
            }

        for sk_name, sk_data in by_skill.items():
            sc_scores = [v["score"] for v in sk_data["scenarios"].values()]
            sk_data["composite_score"] = round(sum(sc_scores) / max(1, len(sc_scores)), 2)

        self.out_json.parent.mkdir(parents=True, exist_ok=True)
        self.out_json.write_text(json.dumps({"skills": by_skill}, indent=2) + "\n")
