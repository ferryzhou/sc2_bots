"""Config-driven macro and strategy execution engine (Protoss, Terran, Zerg).

Zero top-level ``sc2`` imports: ``SparringController`` operates against any
duck-typed ``BotAI``-compatible instance and an ``SC2Ids`` namespace so full
multi-step simulations run in pure Python without StarCraft II installed.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from mining import MiningConfig, MiningController

from .catalog import (
    ADDON_FOR_STRUCTURE,
    RACE_DEFAULTS,
    STRUCTURES,
    UNITS,
    UPGRADES,
    equivalent_structure_names,
    equivalent_unit_names,
)
from .conditions import GameSnapshot, evaluate_condition, select_active_phase
from .enums import (
    AddonType,
    BuildOrderMode,
    BuildStepAction,
    ChronoTarget,
    PlacementMode,
    SparringRace,
    SupplyPolicy,
    WorkerPolicy,
)
from .macro_exec import (
    PendingReservation,
    compute_addon_slot_reservations,
    compute_dynamic_supply_buffer,
    should_pre_dispatch,
)
from .micro import SC2Ids, TacticalController
from .schema import (
    BuildStepConfig,
    EconomyConfig,
    ProductionConfig,
    RaceMechanicsConfig,
    StrategyConfig,
    StructureTarget,
    UnitMixEntry,
)

_SKIP_UNIT_SUPPLY = frozenset({"LARVA", "EGG", "OVERLORDCOCOON", "BANELINGCOCOON", "RAVAGERCOCOON", "LURKERMPEGG"})


def _safe_name(obj: Any) -> str:
    tid = getattr(obj, "type_id", obj)
    return getattr(tid, "name", str(tid))


def _upgrade_name(obj: Any) -> str:
    return getattr(obj, "name", str(obj))


@dataclass
class _StepBudget:
    """Tracks same-frame spend and assignments so loops avoid stale burnysc2 caches."""

    minerals: int
    vespene: int
    supply_left: float
    used_larva_tags: set[int] = field(default_factory=set)
    used_morph_tags: set[int] = field(default_factory=set)
    used_warpgate_tags: set[int] = field(default_factory=set)
    added_orders_by_tag: dict[int, int] = field(default_factory=dict)
    initial_orders_by_tag: dict[int, int] = field(default_factory=dict)
    added_unit_counts: dict[str, int] = field(default_factory=dict)
    warpgate_abilities: dict[int, set[Any]] | None = None


class SparringController:
    """Executes a declarative ``StrategyConfig`` step by step."""

    def __init__(self, strategy: StrategyConfig, ids: SC2Ids | None = None) -> None:
        self.strategy = strategy
        self.ids = ids
        self.race = strategy.race
        self.defaults = RACE_DEFAULTS[self.race]
        self.tactical = TacticalController(self.race, ids) if ids is not None else None
        self.miner = MiningController(
            MiningConfig(
                enabled=strategy.economy.speed_mining or strategy.economy.initial_worker_split,
                initial_split=strategy.economy.initial_worker_split,
                speed_mining=strategy.economy.speed_mining,
                workers_per_gas=strategy.economy.workers_per_gas,
            )
        )

        # Runtime state
        self.proxy_pos: Any = None
        self.forward_pos: Any = None
        self.proxy_builder_tag: int | None = None
        self.opening_done: bool = len(strategy.opening_build) == 0
        self.completed_steps: set[int] = set()
        self.current_phase_idx: int | None = None
        self.phase_history: list[tuple[float, str]] = []
        self.last_expand_time: float = -999.0
        self.last_distribute_step: int = -999
        self.last_result: Any = None
        self._resolved_cache: dict[int | None, Any] = {}
        self._proxy_busy_state: tuple[int, float, float, float] | None = None
        self._last_proxy_build_step: int = -1
        self._current_iteration: int = -1
        self.pre_dispatch_worker_tag: int | None = None
        self._pre_dispatch_key: str | None = None
        self._pre_dispatch_started_s: float = -999.0
        self._pre_dispatch_timed_out_key: str | None = None
        self._cached_next_expand: Any = None
        self._cached_expand_bases: int = -1
        self._reserved_addon_slots: dict[str, int] = {}
        self._addon_attempts: dict[int, int] = {}
        self._addon_blocked_tags: set[int] = set()
        self._upgrade_progress: dict[str, float] = {}
        self._active_budget: _StepBudget | None = None

    def bind_ids(self, ids: SC2Ids) -> None:
        self.ids = ids
        self.tactical = TacticalController(self.race, ids)

    def _get_resolved(self, phase_idx: int | None) -> Any:
        if phase_idx not in self._resolved_cache:
            self._resolved_cache[phase_idx] = self.strategy.resolve_phase(phase_idx)
        return self._resolved_cache[phase_idx]

    def _refine_proxy_pos(self, bot: Any, raw_pos: Any) -> Any:
        """Snap raw proxy point to nearby open buildable ground to avoid cliff pockets."""
        grid = getattr(getattr(bot, "game_info", None), "placement_grid", None)
        arr = getattr(grid, "data_numpy", None)
        if arr is None:
            return raw_pos
        h, w = arr.shape
        cx, cy = int(round(float(raw_pos.x))), int(round(float(raw_pos.y)))
        start = bot.start_location
        enemy = bot.enemy_start_locations[0]

        best_pref: tuple[float, int, int] | None = None
        best_any: tuple[int, float, int, int] | None = None
        x_lo, x_hi = max(5, cx - 24), min(w - 6, cx + 24)
        y_lo, y_hi = max(5, cy - 24), min(h - 6, cy + 24)
        for y in range(y_lo, y_hi + 1, 2):
            for x in range(x_lo, x_hi + 1, 2):
                d_raw = math.hypot(x - float(raw_pos.x), y - float(raw_pos.y))
                if d_raw > 26.0:
                    continue
                if math.hypot(x - float(start.x), y - float(start.y)) < 14.0:
                    continue
                if math.hypot(x - float(enemy.x), y - float(enemy.y)) < 14.0:
                    continue
                open_tiles = int((arr[y - 5 : y + 6, x - 5 : x + 6] != 0).sum())
                if open_tiles >= 95:
                    if best_pref is None or d_raw < best_pref[0]:
                        best_pref = (d_raw, x, y)
                if best_any is None or open_tiles > best_any[0] or (
                    open_tiles == best_any[0] and d_raw < best_any[1]
                ):
                    best_any = (open_tiles, d_raw, x, y)

        if best_pref is not None:
            _, bx, by = best_pref
            return type(raw_pos)((float(bx), float(by)))
        if best_any is not None:
            _, _, bx, by = best_any
            return type(raw_pos)((float(bx), float(by)))
        return raw_pos

    def _worker_has_build_order(self, worker: Any) -> bool:
        for order in getattr(worker, "orders", []):
            ab = getattr(order, "ability", None)
            ab_id = getattr(ab, "id", ab)
            ab_name = getattr(ab_id, "name", str(ab_id)).upper()
            if "BUILD" in ab_name:
                return True
        return False

    def on_start(self, bot: Any) -> None:
        if self.ids is None:
            from .bot import build_sc2_ids

            self.bind_ids(build_sc2_ids())
        start = bot.start_location
        enemy = bot.enemy_start_locations[0]
        dist = float(start.distance_to(enemy))
        raw_proxy = start.towards(enemy, dist * self.strategy.economy.proxy_fraction)
        self.proxy_pos = self._refine_proxy_pos(bot, raw_proxy)
        raw_forward = start.towards(enemy, dist * self.strategy.economy.forward_fraction)
        self.forward_pos = self._refine_proxy_pos(bot, raw_forward)
        self.proxy_builder_tag = None
        self.completed_steps.clear()
        self.opening_done = len(self.strategy.opening_build) == 0
        self.current_phase_idx = None
        self.phase_history = [(0.0, "base")]
        self.last_expand_time = -999.0
        self.last_distribute_step = -999
        self._proxy_busy_state = None
        self._last_proxy_build_step = -1
        self._current_iteration = -1
        self.pre_dispatch_worker_tag = None
        self._pre_dispatch_key = None
        self._pre_dispatch_started_s = -999.0
        self._pre_dispatch_timed_out_key = None
        self._cached_next_expand = None
        self._cached_expand_bases = -1
        self._reserved_addon_slots = {}
        self._addon_attempts = {}
        self._addon_blocked_tags = set()
        self._upgrade_progress = {}
        self._resolved_cache.clear()
        if self.tactical is not None:
            self.tactical.reset()
        if self.strategy.economy.speed_mining or self.strategy.economy.initial_worker_split:
            self.miner.config.enabled = True
            self.miner.config.initial_split = self.strategy.economy.initial_worker_split
            self.miner.config.speed_mining = self.strategy.economy.speed_mining
            self.miner.config.workers_per_gas = self.strategy.economy.workers_per_gas
            self.miner.on_start(bot)
        else:
            self.miner.reset()

    def build_snapshot(self, bot: Any) -> GameSnapshot:
        """Build a pure-Python ``GameSnapshot`` from the live ``bot`` state."""
        unit_counts: dict[str, int] = {}
        struct_ready: dict[str, int] = {}
        struct_total: dict[str, int] = {}

        for u in bot.units:
            raw = _safe_name(u)
            unit_counts[raw] = unit_counts.get(raw, 0) + 1
        # Roll up equivalent unit forms (e.g. SIEGETANK + SIEGETANKSIEGED -> SIEGETANK)
        rolled_units = dict(unit_counts)
        for canon in UNITS:
            fam = equivalent_unit_names(canon)
            if len(fam) > 1:
                rolled_units[canon] = sum(unit_counts.get(n, 0) for n in fam)
        # Include pending units in unit_counts for build decisions? Keep snapshot exact to live units;
        # pending checks are done explicitly in executor helpers.

        for s in bot.structures:
            raw = _safe_name(s)
            struct_total[raw] = struct_total.get(raw, 0) + 1
            if getattr(s, "is_ready", getattr(s, "build_progress", 1.0) >= 1.0):
                struct_ready[raw] = struct_ready.get(raw, 0) + 1

        rolled_ready = dict(struct_ready)
        rolled_total = dict(struct_total)
        for canon in STRUCTURES:
            fam = equivalent_structure_names(canon)
            if len(fam) > 1:
                rolled_ready[canon] = sum(struct_ready.get(n, 0) for n in fam)
                rolled_total[canon] = sum(struct_total.get(n, 0) for n in fam)

        upgrades_raw = getattr(getattr(bot, "state", None), "upgrades", set())
        completed_upgs = {_upgrade_name(u) for u in upgrades_raw}
        pending_upgs: set[str] = set()
        upgrade_progress: dict[str, float] = {}
        assert self.ids is not None
        for upg_name in UPGRADES:
            upg_obj = self.ids.upgrade(upg_name)
            if upg_obj is None:
                continue
            fn = getattr(bot, "already_pending_upgrade", None)
            if callable(fn):
                prog = float(fn(upg_obj))
                if prog >= 1.0:
                    completed_upgs.add(upg_name)
                    upgrade_progress[upg_name] = 1.0
                elif prog > 0.0:
                    pending_upgs.add(upg_name)
                    upgrade_progress[upg_name] = prog
        self._upgrade_progress = upgrade_progress

        workers = int(getattr(bot, "supply_workers", rolled_units.get(self.defaults.worker, 0)))
        supply_used = int(getattr(bot, "supply_used", 0))
        supply_cap = int(getattr(bot, "supply_cap", 0))
        supply_left = int(getattr(bot, "supply_left", max(0, supply_cap - supply_used)))
        army_supply = float(getattr(bot, "supply_army", max(0, supply_used - workers)))
        bases_total = len(bot.townhalls) + self._pending_base_count(bot)
        bases_ready = len([th for th in bot.townhalls if getattr(th, "is_ready", True)])

        return GameSnapshot(
            time_s=float(getattr(bot, "time", 0.0)),
            supply_used=supply_used,
            supply_cap=supply_cap,
            supply_left=supply_left,
            workers=workers,
            army_supply=army_supply,
            minerals=int(getattr(bot, "minerals", 0)),
            vespene=int(getattr(bot, "vespene", 0)),
            bases_total=bases_total,
            bases_ready=bases_ready,
            unit_counts=rolled_units,
            structure_counts_ready=rolled_ready,
            structure_counts_total=rolled_total,
            completed_upgrades=completed_upgs,
            pending_upgrades=pending_upgs,
            opening_complete=self.opening_done,
        )

    def _pending_count(self, bot: Any, name: str) -> int:
        assert self.ids is not None
        obj = self.ids.unit(name)
        if obj is None:
            return 0
        fn = getattr(bot, "already_pending", None)
        if not callable(fn):
            return 0
        val = fn(obj)
        return int(val) if isinstance(val, (int, float)) else 0

    def _pending_base_count(self, bot: Any) -> int:
        total = 0
        for th_name in self.defaults.townhall_family:
            # Already-morphing structures may show in bot.townhalls; only count pending base orders
            if th_name == self.defaults.townhall:
                total += self._pending_count(bot, th_name)
        return total

    def _struct_started_count(self, bot: Any, name: str, include_pending: bool = True) -> int:
        fam = equivalent_structure_names(name)
        total = 0
        for s in bot.structures:
            if _safe_name(s) in fam:
                total += 1
        if include_pending:
            for s_name in fam:
                # Avoid double-counting structures already placed on the map with build_progress < 1
                in_world_unready = sum(
                    1
                    for s in bot.structures
                    if _safe_name(s) == s_name and getattr(s, "build_progress", 1.0) < 1.0
                )
                pend = self._pending_count(bot, s_name)
                if pend > in_world_unready:
                    total += pend - in_world_unready
        return total

    def _unit_total_count(self, bot: Any, name: str, added_counts: dict[str, int] | None = None) -> int:
        fam = equivalent_unit_names(name)
        cnt = sum(1 for u in bot.units if _safe_name(u) in fam)
        pend = self._pending_count(bot, name)
        spec = UNITS.get(name)
        batch = spec.batch_size if spec is not None else 1
        extra = added_counts.get(name, 0) if added_counts is not None else 0
        return cnt + pend * batch + extra

    def _has_incomplete_proxy_step(self) -> bool:
        return any(
            i not in self.completed_steps and s.placement == PlacementMode.PROXY
            for i, s in enumerate(self.strategy.opening_build)
        )

    def _needs_proxy_builder(self, bot: Any, prod: ProductionConfig, snap: GameSnapshot) -> bool:
        if self._has_incomplete_proxy_step():
            return True
        for target in prod.structures:
            if target.placement != PlacementMode.PROXY:
                continue
            if not evaluate_condition(target.when, snap):
                continue
            desired = target.count
            if target.per_base is not None:
                desired = max(desired, int(math.ceil(target.per_base * max(1, snap.bases_total))))
            if target.max_count is not None:
                desired = min(desired, target.max_count)
            if self._struct_started_count(bot, target.structure) < desired:
                return True
        return False

    def _struct_near_pos_count(
        self,
        bot: Any,
        name: str,
        pos: Any,
        radius: float = 20.0,
    ) -> int:
        fam = equivalent_structure_names(name)
        placed = [
            s
            for s in bot.structures
            if _safe_name(s) in fam and float(s.distance_to(pos)) < radius
        ]
        total = len(placed)
        for w in getattr(bot, "workers", []):
            for order in getattr(w, "orders", []):
                ab = getattr(order, "ability", None)
                ab_id = getattr(ab, "id", ab)
                ab_name = getattr(ab_id, "name", str(ab_id)).upper()
                if not any(s_name in ab_name for s_name in fam):
                    continue
                tgt = getattr(order, "target", None)
                if tgt is None or not hasattr(tgt, "distance_to"):
                    continue
                if float(tgt.distance_to(pos)) >= radius:
                    continue
                if any(float(s.distance_to(tgt)) < 1.5 for s in placed):
                    continue
                total += 1
        return total

    def _pending_near_proxy(self, bot: Any, name: str, radius: float = 20.0) -> int:
        if self.proxy_pos is None:
            return 0
        return sum(
            1
            for s in bot.structures
            if _safe_name(s) == name
            and getattr(s, "build_progress", 1.0) < 1.0
            and float(s.distance_to(self.proxy_pos)) < radius
        )

    def _structures_by_name(self, bot: Any, name: str, ready_only: bool = False) -> list[Any]:
        fam = equivalent_structure_names(name)
        out = [s for s in bot.structures if _safe_name(s) in fam]
        if ready_only:
            out = [s for s in out if getattr(s, "is_ready", getattr(s, "build_progress", 1.0) >= 1.0)]
        return out

    def _prereqs_ready(self, bot: Any, prereqs: tuple[str, ...]) -> bool:
        for req in prereqs:
            if not self._structures_by_name(bot, req, ready_only=True):
                return False
        return True

    def _can_afford(self, bot: Any, name: str) -> bool:
        assert self.ids is not None
        obj = self.ids.unit(name) or self.ids.upgrade(name)
        if obj is not None:
            fn = getattr(bot, "can_afford", None)
            if callable(fn):
                return bool(fn(obj))
        spec = UNITS.get(name) or STRUCTURES.get(name) or UPGRADES.get(name)
        if spec is None:
            return False
        return bot.minerals >= spec.minerals and bot.vespene >= spec.vespene

    def _get_proxy_builder(self, bot: Any) -> Any | None:
        workers = list(bot.workers)
        if not workers:
            return None
        if self.proxy_builder_tag is not None:
            for w in workers:
                if w.tag == self.proxy_builder_tag:
                    return w
        gathering = [w for w in workers if getattr(w, "is_gathering", True)]
        pool = gathering or workers
        chosen = min(pool, key=lambda w: float(w.distance_to(self.proxy_pos)))
        self.proxy_builder_tag = chosen.tag
        return chosen

    def _placement_pos(self, bot: Any, mode: PlacementMode, offset: float | None = None) -> Any:
        start = bot.start_location
        center = bot.game_info.map_center
        if mode == PlacementMode.PROXY and self.proxy_pos is not None:
            return self.proxy_pos
        if mode == PlacementMode.FORWARD and self.forward_pos is not None:
            return self.forward_pos
        if mode == PlacementMode.RAMP:
            ramp = getattr(bot, "main_base_ramp", None)
            top = getattr(ramp, "top_center", None)
            if top is not None:
                return top.towards(start, offset if offset is not None else 3.5)
            return start.towards(center, offset if offset is not None else 7.0)
        if mode == PlacementMode.NATURAL:
            return start.towards(center, offset if offset is not None else 18.0)
        if mode == PlacementMode.MINERAL_LINE:
            mfs = list(getattr(bot, "mineral_field", []))
            if mfs:
                mf = min(mfs, key=lambda m: float(m.distance_to(start)))
                return start.towards(mf.position, offset if offset is not None else 3.0)
            return start
        return start.towards(center, offset if offset is not None else 5.5)

    def _resolve_build_anchor(
        self,
        bot: Any,
        name: str,
        mode: PlacementMode,
        offset: float | None = None,
    ) -> Any:
        anchor = self._placement_pos(bot, mode, offset)
        spec = STRUCTURES.get(name)
        if self.race == SparringRace.PROTOSS and spec is not None and spec.needs_pylon:
            pylons = self._structures_by_name(bot, "PYLON", ready_only=True)
            if not pylons:
                return anchor
            if mode == PlacementMode.FORWARD:
                fwd_pylons = [p for p in pylons if float(p.distance_to(self.forward_pos)) < 22.0]
                if fwd_pylons:
                    return fwd_pylons[0].position
                return min(pylons, key=lambda p: float(p.distance_to(anchor))).position.towards(anchor, 2.0)
            return min(pylons, key=lambda p: float(p.distance_to(anchor))).position.towards(
                bot.game_info.map_center, 3.5
            )
        return anchor

    async def _place_structure(
        self,
        bot: Any,
        name: str,
        mode: PlacementMode,
        offset: float | None = None,
    ) -> bool:
        assert self.ids is not None
        spec = STRUCTURES[name]
        struct_id = self.ids.unit(name)
        if struct_id is None:
            return False

        if spec.is_morph_from:
            return self._morph_structure(bot, name, spec.is_morph_from, spec.morph_ability)

        if not self._prereqs_ready(bot, spec.tech_prereqs):
            return False

        # Start proxy Pylon builder walking before saving full 100 minerals
        if mode == PlacementMode.PROXY and name == "PYLON":
            builder = self._get_proxy_builder(bot)
            if builder is None:
                return False
            if float(builder.distance_to(self.proxy_pos)) > 12.0:
                builder.move(self.proxy_pos)
                return False

        if not self._can_afford(bot, name):
            return False

        if mode == PlacementMode.PROXY:
            if self._last_proxy_build_step == self._current_iteration:
                return False
            builder = self._get_proxy_builder(bot)
            if builder is None:
                return False
            if name != "PYLON" and self.race == SparringRace.PROTOSS:
                proxy_pylons = [
                    p
                    for p in self._structures_by_name(bot, "PYLON", ready_only=True)
                    if float(p.distance_to(self.proxy_pos)) < 20.0
                ]
                if not proxy_pylons:
                    return False
                near_pt = proxy_pylons[0].position
                cand_pts = [p.position for p in proxy_pylons]
                near_workers = [w for w in bot.workers if float(w.distance_to(self.proxy_pos)) < 35.0]
            else:
                near_pt = self.proxy_pos
                cand_pts = [self.proxy_pos]
                near_workers = [builder]

            busy = [w for w in near_workers if self._worker_has_build_order(w)]
            if busy:
                bw = busy[0]
                now = float(getattr(bot, "time", 0.0))
                bx, by = float(bw.position.x), float(bw.position.y)
                if (
                    self._proxy_busy_state is not None
                    and self._proxy_busy_state[0] == bw.tag
                    and math.hypot(bx - self._proxy_busy_state[1], by - self._proxy_busy_state[2]) < 0.5
                ):
                    if (now - self._proxy_busy_state[3]) < 8.0:
                        return False
                    near_workers = [w for w in near_workers if w.tag != bw.tag]
                    if bw.tag == self.proxy_builder_tag:
                        self.proxy_builder_tag = None
                    if not near_workers:
                        near_workers = [w for w in bot.workers if w.tag != bw.tag and not self._worker_has_build_order(w)]
                    self._proxy_busy_state = None
                else:
                    self._proxy_busy_state = (bw.tag, bx, by, now)
                    return False
            else:
                self._proxy_busy_state = None

            loc = None
            for step_sz in (3, 2):
                for cand_pt in cand_pts:
                    try:
                        loc = await bot.find_placement(
                            struct_id,
                            cand_pt,
                            max_distance=12,
                            random_alternative=False,
                            placement_step=step_sz,
                        )
                    except TypeError:
                        loc = await bot.find_placement(struct_id, cand_pt, max_distance=10)
                    if loc is not None:
                        break
                if loc is not None:
                    break
            if loc is None:
                return False
            chosen_w = min(near_workers, key=lambda w: float(w.distance_to(loc))) if near_workers else builder
            chosen_w.build(struct_id, loc)
            self._last_proxy_build_step = self._current_iteration
            self._spend(name)
            return True

        anchor = self._resolve_build_anchor(bot, name, mode, offset)
        if self.race == SparringRace.PROTOSS and spec.needs_pylon and not self._structures_by_name(bot, "PYLON", ready_only=True):
            return False

        if self.race == SparringRace.TERRAN and name in ("BARRACKS", "FACTORY", "STARPORT"):
            try:
                await bot.build(struct_id, near=anchor, placement_step=4)
            except TypeError:
                await bot.build(struct_id, near=anchor)
        else:
            await bot.build(struct_id, near=anchor)
        self._spend(name)
        if self.pre_dispatch_worker_tag is not None:
            self._clear_pre_dispatch()
        return True

    def _morph_structure(
        self,
        bot: Any,
        target_name: str,
        from_name: str,
        ability_name: str | None,
    ) -> bool:
        assert self.ids is not None
        if not self._can_afford(bot, target_name):
            return False
        candidates = [
            s for s in self._structures_by_name(bot, from_name, ready_only=True)
            if _safe_name(s) == from_name and getattr(s, "is_idle", True)
        ]
        if not candidates:
            return False
        src = candidates[0]
        if ability_name:
            ab = self.ids.ability(ability_name)
            if ab is not None:
                src(ab)
                self._spend(target_name)
                return True
        tid = self.ids.unit(target_name)
        if tid is not None:
            src.build(tid)
            self._spend(target_name)
            return True
        return False

    async def _build_gas(self, bot: Any, desired: int) -> bool:
        assert self.ids is not None
        gas_name = self.defaults.gas_structure
        gas_id = self.ids.unit(gas_name)
        if gas_id is None:
            return False
        current = self._struct_started_count(bot, gas_name)
        if current >= desired or not self._can_afford(bot, gas_name):
            return False
        ready_halls = [th for th in bot.townhalls if getattr(th, "is_ready", True)]
        if not ready_halls:
            return False
        gas_buildings = list(getattr(bot, "gas_buildings", []))
        for th in ready_halls:
            for geyser in getattr(bot, "vespene_geyser", []):
                if float(geyser.distance_to(th)) > 12.0:
                    continue
                if any(float(gb.distance_to(geyser)) < 1.5 for gb in gas_buildings):
                    continue
                w = bot.select_build_worker(geyser.position)
                if w is not None:
                    w.build_gas(geyser)
                    self._spend(gas_name)
                    return True
        return False

    def _is_step_complete(self, bot: Any, step: BuildStepConfig, snap: GameSnapshot) -> bool:
        if step.action == BuildStepAction.WAIT:
            return (
                (step.at_supply is None or snap.supply_used >= step.at_supply)
                and (step.at_time_s is None or snap.time_s >= step.at_time_s)
                and evaluate_condition(step.when, snap)
            )
        if step.action == BuildStepAction.BUILD:
            if step.placement == PlacementMode.PROXY and self.proxy_pos is not None:
                return self._struct_near_pos_count(bot, step.target, self.proxy_pos, radius=20.0) >= step.count
            return self._struct_started_count(bot, step.target) >= step.count
        if step.action == BuildStepAction.EXPAND:
            return snap.bases_total >= step.count
        if step.action == BuildStepAction.GAS:
            return self._struct_started_count(bot, self.defaults.gas_structure) >= step.count
        if step.action == BuildStepAction.UPGRADE:
            return step.target in snap.completed_upgrades or step.target in snap.pending_upgrades
        if step.action in (BuildStepAction.TRAIN, BuildStepAction.MORPH):
            return self._unit_total_count(bot, step.target) >= step.count
        return True

    def _step_ready_to_trigger(self, step: BuildStepConfig, snap: GameSnapshot) -> bool:
        if step.at_supply is not None and snap.supply_used < step.at_supply:
            return False
        if step.at_time_s is not None and snap.time_s < step.at_time_s:
            return False
        return evaluate_condition(step.when, snap)

    async def _execute_step(
        self,
        bot: Any,
        step: BuildStepConfig,
        eco: EconomyConfig | None = None,
        snap: GameSnapshot | None = None,
        budget: _StepBudget | None = None,
    ) -> bool:
        assert self.ids is not None
        if step.action == BuildStepAction.BUILD:
            ok = await self._place_structure(bot, step.target, step.placement, step.placement_offset)
            if ok and step.addon != AddonType.NONE:
                self._try_build_addon(bot, step.target, step.addon)
            return ok
        if step.action == BuildStepAction.EXPAND:
            if self._can_afford(bot, self.defaults.townhall) and self._pending_base_count(bot) == 0:
                await bot.expand_now()
                self._spend(self.defaults.townhall)
                if self.pre_dispatch_worker_tag is not None:
                    self._clear_pre_dispatch()
                self.last_expand_time = float(getattr(bot, "time", 0.0))
                return True
            return False
        if step.action == BuildStepAction.GAS:
            return await self._build_gas(bot, step.count)
        if step.action == BuildStepAction.UPGRADE:
            return self._try_research_upgrade(bot, step.target)
        if step.action == BuildStepAction.TRAIN:
            if (
                eco is not None
                and eco.reserve_resources
                and snap is not None
                and not self._has_incomplete_proxy_step()
                and self._is_urgent_supply_needed(bot, eco, snap)
            ):
                return False
            return await self._try_train_unit(bot, step.target, budget=budget)
        if step.action == BuildStepAction.MORPH:
            return self._try_morph_unit(bot, step.target, budget=budget)
        return False

    async def _run_opening(
        self,
        bot: Any,
        snap: GameSnapshot,
        eco: EconomyConfig | None = None,
        budget: _StepBudget | None = None,
    ) -> tuple[bool, bool]:
        """Advance opening build steps. Return ``(block_workers, block_army)``."""
        steps = self.strategy.opening_build
        if not steps:
            self.opening_done = True
            return (False, False)

        block_workers = False
        block_army = False

        # Check completion (and timeout expiry) for all steps first.
        for i, step in enumerate(steps):
            if i in self.completed_steps:
                continue
            if self._is_step_complete(bot, step, snap):
                self.completed_steps.add(i)
            elif step.timeout_s is not None and snap.time_s >= step.timeout_s:
                self.completed_steps.add(i)

        if len(self.completed_steps) == len(steps):
            self.opening_done = True
            return (False, False)

        if self.strategy.build_order_mode == BuildOrderMode.STRICT_SEQUENTIAL:
            for i, step in enumerate(steps):
                if i in self.completed_steps:
                    continue
                if step.block_workers:
                    block_workers = True
                if step.block_army:
                    block_army = True
                if self._step_ready_to_trigger(step, snap):
                    if (
                        await self._execute_step(bot, step, eco=eco, snap=snap, budget=budget)
                        and self._is_step_complete(bot, step, snap)
                    ):
                        self.completed_steps.add(i)
                break
        else:
            for i, step in enumerate(steps):
                if i in self.completed_steps:
                    continue
                if step.block_workers:
                    block_workers = True
                if step.block_army:
                    block_army = True
                if self._step_ready_to_trigger(step, snap):
                    await self._execute_step(bot, step, eco=eco, snap=snap, budget=budget)
                    if self._is_step_complete(bot, step, snap):
                        self.completed_steps.add(i)

        # Keep proxy builder staged if requested even while waiting on minerals
        if (
            self.strategy.economy.keep_proxy_builder
            and any(
                i not in self.completed_steps and s.placement == PlacementMode.PROXY
                for i, s in enumerate(steps)
            )
        ):
            self._get_proxy_builder(bot)

        self.opening_done = len(self.completed_steps) == len(steps)
        return (block_workers, block_army)

    def _supply_params(self, bot: Any, eco: EconomyConfig, snap: GameSnapshot) -> tuple[int, int]:
        if eco.supply_policy == SupplyPolicy.DYNAMIC_LOOKAHEAD:
            ready = [
                s
                for s in getattr(bot, "structures", ())
                if getattr(s, "is_ready", getattr(s, "build_progress", 1.0) >= 1.0)
            ]
            return compute_dynamic_supply_buffer(self.race, eco, snap, ready)
        return (self._supply_buffer(eco, snap), eco.max_pending_supply)

    def _supply_buffer(self, eco: EconomyConfig, snap: GameSnapshot) -> int:
        if eco.supply_policy == SupplyPolicy.SCALING_BUFFER:
            if snap.supply_used < 36:
                return min(eco.supply_buffer, 4)
            if snap.supply_used < 90:
                return max(eco.supply_buffer, 10)
            return max(eco.supply_buffer, 16)
        return eco.supply_buffer

    async def _manage_supply(
        self,
        bot: Any,
        eco: EconomyConfig,
        snap: GameSnapshot,
        budget: _StepBudget | None = None,
    ) -> None:
        assert self.ids is not None
        if snap.supply_cap >= 200:
            return
        buf, max_pend = self._supply_params(bot, eco, snap)
        supply_name = self.defaults.supply_id
        if self.defaults.supply_is_unit:
            pending = self._pending_count(bot, supply_name)
            if (snap.supply_left + pending * 8) <= buf and pending < max_pend:
                larva = [
                    lv for lv in getattr(bot, "larva", [])
                    if budget is None or lv.tag not in budget.used_larva_tags
                ]
                if larva and self._can_afford(bot, supply_name):
                    ov_id = self.ids.unit(supply_name)
                    if ov_id is not None:
                        larva[0].train(ov_id)
                        if budget is not None:
                            budget.used_larva_tags.add(larva[0].tag)
                            budget.minerals -= 100
        else:
            pending = self._pending_count(bot, supply_name)
            if self.race == SparringRace.PROTOSS and self._has_incomplete_proxy_step():
                pending = max(0, pending - self._pending_near_proxy(bot, supply_name))
            if (snap.supply_left + pending * 8) < buf and pending < max_pend:
                if self._can_afford(bot, supply_name):
                    placed = await self._place_structure(bot, supply_name, PlacementMode.MAIN, 6.0)
                    if placed and budget is not None and self._active_budget is None:
                        budget.minerals -= 100

    def _desired_workers(self, eco: EconomyConfig, snap: GameSnapshot) -> int:
        if eco.worker_policy == WorkerPolicy.ECONOMY_FIRST:
            return min(eco.target_workers, eco.workers_per_base * max(1, snap.bases_total))
        return eco.target_workers

    def _train_workers(
        self,
        bot: Any,
        eco: EconomyConfig,
        snap: GameSnapshot,
        blocked: bool,
        budget: _StepBudget | None = None,
    ) -> None:
        assert self.ids is not None
        if blocked:
            return
        if eco.worker_policy == WorkerPolicy.PAUSE_FOR_OPENING and not self.opening_done:
            return
        if eco.pause_workers_until is not None and not evaluate_condition(eco.pause_workers_until, snap):
            return
        worker_name = self.defaults.worker
        want = self._desired_workers(eco, snap)
        # burnysc2 supply_workers excludes workers in production/eggs
        total_workers = snap.workers + self._pending_count(bot, worker_name)
        need = want - total_workers
        if need <= 0:
            return
        worker_id = self.ids.unit(worker_name)
        if worker_id is None or not self._can_afford(bot, worker_name):
            return

        rem_minerals = budget.minerals if budget is not None else int(getattr(bot, "minerals", 0))
        rem_supply = budget.supply_left if budget is not None else float(snap.supply_left)
        trained = 0
        if self.race == SparringRace.ZERG:
            for lv in list(getattr(bot, "larva", [])):
                if trained >= need or rem_minerals < 50 or rem_supply < 1:
                    break
                if budget is not None and lv.tag in budget.used_larva_tags:
                    continue
                lv.train(worker_id)
                if budget is not None:
                    budget.used_larva_tags.add(lv.tag)
                rem_minerals -= 50
                rem_supply -= 1
                trained += 1
        else:
            for th in bot.townhalls:
                if trained >= need or rem_minerals < 50 or rem_supply < 1:
                    break
                if getattr(th, "is_ready", True) and getattr(th, "is_idle", True):
                    th.train(worker_id)
                    if budget is not None:
                        budget.added_orders_by_tag[th.tag] = budget.added_orders_by_tag.get(th.tag, 0) + 1
                    rem_minerals -= 50
                    rem_supply -= 1
                    trained += 1
        if budget is not None and trained > 0:
            budget.minerals = rem_minerals
            budget.supply_left = rem_supply

    async def _manage_expansions(self, bot: Any, eco: EconomyConfig, snap: GameSnapshot) -> None:
        if snap.bases_total >= eco.max_bases:
            return
        if self._pending_base_count(bot) >= eco.max_pending_bases:
            return
        if eco.expand_trigger is not None and not evaluate_condition(eco.expand_trigger, snap):
            return
        if eco.expand_interval_s > 0 and (snap.time_s - self.last_expand_time) < eco.expand_interval_s:
            return
        if self._can_afford(bot, self.defaults.townhall):
            await bot.expand_now()
            self._spend(self.defaults.townhall)
            if self.pre_dispatch_worker_tag is not None:
                self._clear_pre_dispatch()
            self.last_expand_time = snap.time_s

    async def _manage_gas(self, bot: Any, eco: EconomyConfig, snap: GameSnapshot) -> None:
        if eco.gas_trigger is not None and not evaluate_condition(eco.gas_trigger, snap):
            return
        if eco.gas_stages:
            desired = 0
            for stage in eco.gas_stages:
                if evaluate_condition(stage.when, snap):
                    desired = max(desired, stage.count)
        elif eco.gas_target is not None:
            desired = eco.gas_target
        else:
            desired = eco.gas_per_base * max(1, snap.bases_ready)
        if desired > 0:
            await self._build_gas(bot, desired)

    async def _manage_race_mechanics(
        self,
        bot: Any,
        mech: RaceMechanicsConfig,
        eco: EconomyConfig,
        snap: GameSnapshot,
    ) -> None:
        assert self.ids is not None
        if self.race == SparringRace.PROTOSS:
            await self._protoss_mechanics(bot, mech, eco, snap)
        elif self.race == SparringRace.TERRAN:
            await self._terran_mechanics(bot, mech, snap)
        elif self.race == SparringRace.ZERG:
            self._zerg_mechanics(bot, mech, snap)

    async def _protoss_mechanics(
        self,
        bot: Any,
        mech: RaceMechanicsConfig,
        eco: EconomyConfig,
        snap: GameSnapshot,
    ) -> None:
        assert self.ids is not None
        # WarpGate research & morphing
        if mech.use_warpgate:
            if (
                "WARPGATERESEARCH" not in snap.completed_upgrades
                and "WARPGATERESEARCH" not in snap.pending_upgrades
                and (mech.warpgate_when is None or evaluate_condition(mech.warpgate_when, snap))
            ):
                self._try_research_upgrade(bot, "WARPGATERESEARCH")
            elif "WARPGATERESEARCH" in snap.completed_upgrades:
                morph_ab = self.ids.ability("MORPH_WARPGATE")
                if morph_ab is not None:
                    for gate in bot.structures:
                        if _safe_name(gate) == "GATEWAY" and getattr(gate, "is_ready", True) and getattr(gate, "is_idle", True):
                            gate(morph_ab)

        # Forward pylon for WarpGate reinforcement
        if mech.forward_pylon_when is not None and evaluate_condition(mech.forward_pylon_when, snap):
            fwd_pylons = [
                p
                for p in self._structures_by_name(bot, "PYLON", ready_only=False)
                if float(p.distance_to(self.forward_pos)) < 20.0
            ]
            if not fwd_pylons and self._can_afford(bot, "PYLON"):
                await self._place_structure(bot, "PYLON", PlacementMode.FORWARD)

        # Chrono Boost
        if mech.chrono_target == ChronoTarget.NONE:
            return
        chrono_ab = self.ids.ability("EFFECT_CHRONOBOOSTENERGYCOST")
        chrono_buff = self.ids.buff("CHRONOBOOSTENERGYCOST")
        if chrono_ab is None:
            return
        chronoed_tags: set[int] = set()
        for nx in bot.townhalls:
            if float(getattr(nx, "energy", 0.0)) < 50.0:
                continue
            target = self._pick_chrono_target(
                bot, nx, mech, eco, snap, chrono_buff, chronoed_tags=chronoed_tags
            )
            if target is not None:
                nx(chrono_ab, target)
                t_tag = getattr(target, "tag", None)
                if t_tag is not None:
                    chronoed_tags.add(int(t_tag))

    def _pick_chrono_target(
        self,
        bot: Any,
        nexus: Any,
        mech: RaceMechanicsConfig,
        eco: EconomyConfig,
        snap: GameSnapshot,
        chrono_buff: Any,
        chronoed_tags: set[int] | None = None,
    ) -> Any | None:
        def _eligible(s: Any) -> bool:
            if not getattr(s, "is_ready", True) or getattr(s, "is_idle", True):
                return False
            t_tag = getattr(s, "tag", None)
            if chronoed_tags and t_tag is not None and int(t_tag) in chronoed_tags:
                return False
            hb = getattr(s, "has_buff", None)
            if callable(hb) and chrono_buff is not None and hb(chrono_buff):
                return False
            return True

        def _first_busy(names: tuple[str, ...]) -> Any | None:
            for nm in names:
                for s in self._structures_by_name(bot, nm, ready_only=True):
                    if _eligible(s):
                        return s
            return None

        def _needs_priority_reserve(nm: str) -> bool:
            for s in self._structures_by_name(bot, nm, ready_only=False):
                prog = float(getattr(s, "build_progress", 1.0))
                is_ready = bool(getattr(s, "is_ready", prog >= 1.0))
                if not is_ready and 0.30 <= prog < 1.0:
                    return True
                if is_ready:
                    return True
            return False

        nx_energy = float(getattr(nexus, "energy", 0.0))
        if mech.chrono_structures:
            reserve_blocked = False
            for nm in mech.chrono_structures:
                if nm == "NEXUS":
                    if reserve_blocked and nx_energy < 100.0:
                        return None
                    if snap.workers < eco.target_workers and _eligible(nexus):
                        return nexus
                    continue
                hit = _first_busy((nm,))
                if hit is not None:
                    if reserve_blocked and nx_energy < 100.0:
                        return None
                    return hit
                if mech.chrono_reserve_for_priority and _needs_priority_reserve(nm):
                    reserve_blocked = True
            if reserve_blocked and nx_energy < 100.0:
                return None

        order_map: dict[ChronoTarget, tuple[str, ...]] = {
            ChronoTarget.STARGATE_FIRST: ("STARGATE", "ROBOTICSFACILITY", "GATEWAY", "CYBERNETICSCORE", "NEXUS"),
            ChronoTarget.ROBO_FIRST: ("ROBOTICSFACILITY", "STARGATE", "GATEWAY", "CYBERNETICSCORE", "NEXUS"),
            ChronoTarget.GATES_FIRST: ("GATEWAY", "ROBOTICSFACILITY", "STARGATE", "CYBERNETICSCORE", "NEXUS"),
            ChronoTarget.UPGRADES_FIRST: ("TWILIGHTCOUNCIL", "FORGE", "CYBERNETICSCORE", "ROBOTICSBAY", "GATEWAY", "NEXUS"),
            ChronoTarget.WORKERS_FIRST: ("NEXUS", "GATEWAY", "ROBOTICSFACILITY", "STARGATE"),
            ChronoTarget.PRODUCTION_FIRST: ("GATEWAY", "STARGATE", "ROBOTICSFACILITY", "TWILIGHTCOUNCIL", "NEXUS"),
        }
        for nm in order_map.get(mech.chrono_target, ("GATEWAY", "NEXUS")):
            if nm == "NEXUS":
                if snap.workers < eco.target_workers and _eligible(nexus):
                    return nexus
                continue
            hit = _first_busy((nm,))
            if hit is not None:
                return hit
        return None

    async def _terran_mechanics(
        self,
        bot: Any,
        mech: RaceMechanicsConfig,
        snap: GameSnapshot,
    ) -> None:
        assert self.ids is not None
        if mech.upgrade_orbital and self._structures_by_name(bot, "BARRACKS", ready_only=True):
            orbitals = self._struct_started_count(bot, "ORBITALCOMMAND")
            if orbitals < mech.max_orbitals:
                self._morph_structure(bot, "ORBITALCOMMAND", "COMMANDCENTER", "UPGRADETOORBITAL_ORBITALCOMMAND")

        if mech.calldown_mules:
            mfs = list(getattr(bot, "mineral_field", []))
            mule_ab = self.ids.ability("CALLDOWNMULE_CALLDOWNMULE")
            if mule_ab is not None and mfs:
                for th in bot.townhalls:
                    if _safe_name(th) == "ORBITALCOMMAND" and float(getattr(th, "energy", 0.0)) >= 50.0:
                        close_mfs = [m for m in mfs if float(m.distance_to(th)) <= 12.0]
                        if close_mfs:
                            best_mf = max(
                                close_mfs,
                                key=lambda m: (
                                    float(getattr(m, "mineral_contents", 900)),
                                    -float(m.distance_to(th)),
                                ),
                            )
                            th(mule_ab, best_mf)
            if mfs:
                ready_ths = [th for th in bot.townhalls if getattr(th, "is_ready", True)]
                base_mfs = [
                    m for m in mfs if any(float(m.distance_to(th)) <= 12.0 for th in ready_ths)
                ] if ready_ths else []
                pool_mfs = base_mfs or mfs
                for u in getattr(bot, "units", ()):
                    if (
                        _safe_name(u) == "MULE"
                        and getattr(u, "is_idle", False)
                        and callable(getattr(u, "gather", None))
                    ):
                        target_mf = min(pool_mfs, key=lambda m: float(m.distance_to(u)))
                        u.gather(target_mf)

        if mech.lower_depots:
            lower_ab = self.ids.ability("MORPH_SUPPLYDEPOT_LOWER")
            if lower_ab is not None:
                for s in bot.structures:
                    if _safe_name(s) == "SUPPLYDEPOT" and getattr(s, "is_ready", True):
                        s(lower_ab)

        if mech.build_bunker_at_ramp and self._structures_by_name(bot, "BARRACKS", ready_only=True):
            bunkers = self._struct_started_count(bot, "BUNKER")
            if bunkers < mech.max_bunkers and self._can_afford(bot, "BUNKER"):
                await self._place_structure(bot, "BUNKER", PlacementMode.RAMP, 4.0)

    def _zerg_mechanics(
        self,
        bot: Any,
        mech: RaceMechanicsConfig,
        snap: GameSnapshot,
    ) -> None:
        assert self.ids is not None
        # Queens
        if self._structures_by_name(bot, "SPAWNINGPOOL", ready_only=True):
            want_q = min(mech.max_queens, mech.queens_per_hatch * max(1, len(bot.townhalls)))
            have_q = self._unit_total_count(bot, "QUEEN")
            if have_q < want_q and self._can_afford(bot, "QUEEN"):
                q_id = self.ids.unit("QUEEN")
                for th in bot.townhalls:
                    if getattr(th, "is_ready", True) and getattr(th, "is_idle", True) and q_id is not None:
                        th.train(q_id)
                        break

        # Queen larva inject & optional creep spread
        inject_ab = self.ids.ability("EFFECT_INJECTLARVA")
        inject_buff = self.ids.buff("QUEENSPAWNLARVATIMER")
        creep_ab = self.ids.ability("BUILD_CREEPTUMOR_QUEEN")
        if mech.inject_larva and inject_ab is not None:
            ready_halls = [th for th in bot.townhalls if getattr(th, "is_ready", True)]
            for q in bot.units:
                if _safe_name(q) != "QUEEN" or float(getattr(q, "energy", 0.0)) < 25.0:
                    continue
                if not getattr(q, "is_idle", True):
                    continue
                if ready_halls:
                    th = min(ready_halls, key=lambda h: float(h.distance_to(q)))
                    hb = getattr(th, "has_buff", None)
                    already_injected = bool(callable(hb) and inject_buff is not None and hb(inject_buff))
                    if not already_injected:
                        q(inject_ab, th)
                        continue
                if mech.spread_creep and creep_ab is not None and float(getattr(q, "energy", 0.0)) >= 50.0:
                    q(creep_ab, q.position.towards(bot.game_info.map_center, 5.0))

        # Lair / Hive morphing
        if mech.lair_trigger is not None and evaluate_condition(mech.lair_trigger, snap):
            if self._struct_started_count(bot, "LAIR") == 0:
                self._morph_structure(bot, "LAIR", "HATCHERY", None)
        if mech.hive_trigger is not None and evaluate_condition(mech.hive_trigger, snap):
            if self._struct_started_count(bot, "HIVE") == 0 and self._structures_by_name(
                bot, "INFESTATIONPIT", ready_only=True
            ):
                self._morph_structure(bot, "HIVE", "LAIR", None)

        # Auto Overseers for detection once Lair is ready
        if mech.auto_overseer_count > 0 and self._structures_by_name(bot, "LAIR", ready_only=True):
            have_ov = self._unit_total_count(bot, "OVERSEER")
            if have_ov < mech.auto_overseer_count:
                self._try_morph_unit(bot, "OVERSEER")

    def _try_build_addon(self, bot: Any, struct_name: str, addon_type: AddonType) -> bool:
        assert self.ids is not None
        addon_name = ADDON_FOR_STRUCTURE.get((struct_name, addon_type))
        if addon_name is None or not self._can_afford(bot, addon_name):
            return False
        addon_id = self.ids.unit(addon_name)
        if addon_id is None:
            return False
        for s in self._structures_by_name(bot, struct_name, ready_only=True):
            if s.tag in self._addon_blocked_tags:
                continue
            if getattr(s, "is_idle", True) and getattr(s, "add_on_tag", 0) == 0:
                attempts = self._addon_attempts.get(s.tag, 0) + 1
                self._addon_attempts[s.tag] = attempts
                if attempts > 4:
                    self._addon_blocked_tags.add(s.tag)
                    continue
                s.build(addon_id)
                self._spend(addon_name)
                return True
        return False

    def _manage_structure_targets(
        self,
        bot: Any,
        prod: ProductionConfig,
        snap: GameSnapshot,
    ) -> None:
        for target in prod.structures:
            if not evaluate_condition(target.when, snap):
                continue
            desired = target.count
            if target.per_base is not None:
                desired = max(desired, int(math.ceil(target.per_base * max(1, snap.bases_total))))
            if target.max_count is not None:
                desired = min(desired, target.max_count)

            have = self._struct_started_count(bot, target.structure)
            if have < desired:
                # Avoid spamming; place one if affordable (caller runs every step)
                self._pending_coros.append(
                    self._place_structure(bot, target.structure, target.placement)
                )

            # Manage Terran add-ons
            if self.race == SparringRace.TERRAN and (
                target.techlab_count is not None
                or target.reactor_count is not None
                or target.addon != AddonType.NONE
            ):
                self._manage_addons_for_target(bot, target)

    def _manage_addons_for_target(self, bot: Any, target: StructureTarget) -> None:
        sname = target.structure
        tl_name = ADDON_FOR_STRUCTURE.get((sname, AddonType.TECHLAB))
        rc_name = ADDON_FOR_STRUCTURE.get((sname, AddonType.REACTOR))
        if tl_name is None or rc_name is None:
            return
        tl_have = self._struct_started_count(bot, tl_name)
        rc_have = self._struct_started_count(bot, rc_name)
        if target.techlab_count is not None and tl_have < target.techlab_count:
            self._try_build_addon(bot, sname, AddonType.TECHLAB)
            return
        if target.reactor_count is not None and rc_have < target.reactor_count:
            self._try_build_addon(bot, sname, AddonType.REACTOR)
            return
        if target.addon != AddonType.NONE:
            self._try_build_addon(bot, sname, target.addon)

    def _try_research_upgrade(self, bot: Any, upg_name: str) -> bool:
        assert self.ids is not None
        spec = UPGRADES[upg_name]
        upg_id = self.ids.upgrade(upg_name)
        if upg_id is None:
            return False
        if not self._prereqs_ready(bot, spec.tech_prereqs):
            return False
        if not self._can_afford(bot, upg_name):
            return False
        buildings = [
            b
            for b in self._structures_by_name(bot, spec.research_building, ready_only=True)
            if getattr(b, "is_idle", True)
        ]
        if not buildings:
            return False
        b = buildings[0]
        if hasattr(b, "research"):
            b.research(upg_id)
        else:
            bot.research(upg_id)
        self._spend(upg_name)
        return True

    def _manage_upgrades(self, bot: Any, prod: ProductionConfig, snap: GameSnapshot) -> None:
        blocked_buildings: set[str] = set()
        for item in prod.upgrades:
            if not evaluate_condition(item.when, snap):
                continue
            if item.upgrade in snap.completed_upgrades or item.upgrade in snap.pending_upgrades:
                continue
            spec = UPGRADES.get(item.upgrade)
            if spec is None or spec.research_building in blocked_buildings:
                continue
            prereqs_ok = self._prereqs_ready(bot, spec.tech_prereqs)
            idle_rb = [
                b
                for b in self._structures_by_name(bot, spec.research_building, ready_only=True)
                if getattr(b, "is_idle", True)
            ]
            if prereqs_ok and idle_rb:
                if not self._try_research_upgrade(bot, item.upgrade):
                    blocked_buildings.add(spec.research_building)

    def _try_morph_unit(
        self,
        bot: Any,
        unit_name: str,
        budget: _StepBudget | None = None,
    ) -> bool:
        assert self.ids is not None
        spec = UNITS[unit_name]
        if not spec.is_morph or not spec.morph_ability:
            return False
        if not self._prereqs_ready(bot, spec.tech_prereqs):
            return False
        if budget is not None:
            if budget.minerals < spec.minerals or budget.vespene < spec.vespene:
                return False
            if spec.supply > 0 and budget.supply_left < spec.supply:
                return False
        elif not self._can_afford(bot, unit_name):
            return False
        ab = self.ids.ability(spec.morph_ability)
        if ab is None:
            return False
        candidates = [
            u
            for u in bot.units
            if _safe_name(u) == spec.producer
            and (budget is None or u.tag not in budget.used_morph_tags)
        ]
        if not candidates:
            return False
        if unit_name == "ARCHON":
            if len(candidates) < 2:
                return False
            candidates[0](ab)
            if budget is not None:
                budget.used_morph_tags.add(candidates[0].tag)
                budget.used_morph_tags.add(candidates[1].tag)
        else:
            candidates[0](ab)
            if budget is not None:
                budget.used_morph_tags.add(candidates[0].tag)
        if budget is not None:
            budget.minerals -= spec.minerals
            budget.vespene -= spec.vespene
            budget.supply_left -= spec.supply
            budget.added_unit_counts[unit_name] = (
                budget.added_unit_counts.get(unit_name, 0) + spec.batch_size
            )
        return True

    async def _try_train_unit(
        self,
        bot: Any,
        unit_name: str,
        budget: _StepBudget | None = None,
    ) -> bool:
        assert self.ids is not None
        spec = UNITS[unit_name]
        if spec.is_morph:
            return self._try_morph_unit(bot, unit_name, budget=budget)
        if not self._prereqs_ready(bot, spec.tech_prereqs):
            return False
        if budget is not None:
            if budget.minerals < spec.minerals or budget.vespene < spec.vespene:
                return False
            if spec.supply > 0 and budget.supply_left < spec.supply:
                return False
        else:
            if not self._can_afford(bot, unit_name):
                return False
            if spec.supply > 0 and float(getattr(bot, "supply_left", 0)) < spec.supply:
                return False

        unit_id = self.ids.unit(unit_name)
        if unit_id is None:
            return False

        if spec.producer == "LARVA":
            larva = [
                lv
                for lv in getattr(bot, "larva", [])
                if budget is None or lv.tag not in budget.used_larva_tags
            ]
            if not larva:
                return False
            larva[0].train(unit_id)
            if budget is not None:
                budget.used_larva_tags.add(larva[0].tag)
                budget.minerals -= spec.minerals
                budget.vespene -= spec.vespene
                budget.supply_left -= spec.supply
                budget.added_unit_counts[unit_name] = (
                    budget.added_unit_counts.get(unit_name, 0) + spec.batch_size
                )
            return True

        # Prefer Protoss WarpGate warp-in when enabled and a WarpGate is ready
        if (
            self.race == SparringRace.PROTOSS
            and spec.warpgate_ability
            and self._get_resolved(self.current_phase_idx).race_mechanics.use_warpgate
        ):
            wg_ab = self.ids.ability(spec.warpgate_ability)
            if wg_ab is not None:
                candidate_wgs = [
                    g
                    for g in bot.structures
                    if _safe_name(g) == "WARPGATE"
                    and getattr(g, "is_ready", True)
                    and getattr(g, "is_powered", True)
                    and (budget is None or g.tag not in budget.used_warpgate_tags)
                ]
                warpgates: list[Any] = []
                if candidate_wgs:
                    # Use pre-populated .abilities if present (mocks / ares); else query burnysc2 once per step
                    has_prepop = any(bool(getattr(g, "abilities", None)) for g in candidate_wgs)
                    if has_prepop:
                        warpgates = [g for g in candidate_wgs if wg_ab in getattr(g, "abilities", set())]
                    elif callable(getattr(bot, "get_available_abilities", None)):
                        if budget is not None and budget.warpgate_abilities is None:
                            ab_lists = await bot.get_available_abilities(candidate_wgs)
                            budget.warpgate_abilities = {
                                g.tag: set(abs_i) for g, abs_i in zip(candidate_wgs, ab_lists)
                            }
                        ab_map = budget.warpgate_abilities if budget is not None else None
                        if ab_map is None:
                            ab_lists = await bot.get_available_abilities(candidate_wgs)
                            ab_map = {
                                g.tag: set(abs_i) for g, abs_i in zip(candidate_wgs, ab_lists)
                            }
                        warpgates = [g for g in candidate_wgs if wg_ab in ab_map.get(g.tag, set())]
                pylons = self._structures_by_name(bot, "PYLON", ready_only=True)
                if warpgates and pylons:
                    fwd_pylons = (
                        [p for p in pylons if float(p.distance_to(self.forward_pos)) < 22.0]
                        if self.forward_pos is not None
                        else []
                    )
                    fwd_tags = {getattr(p, "tag", id(p)) for p in fwd_pylons}
                    home_pylons = [
                        p for p in reversed(pylons) if getattr(p, "tag", id(p)) not in fwd_tags
                    ]
                    ordered_pylons = fwd_pylons + home_pylons
                    find_fn = getattr(bot, "find_placement", None)
                    warp_pos = None
                    for ref_pylon in ordered_pylons:
                        anchor = ref_pylon.position.towards(bot.game_info.map_center, 3.0)
                        if not callable(find_fn):
                            warp_pos = anchor
                            break
                        try:
                            found = await find_fn(wg_ab, anchor, max_distance=10, placement_step=1)
                        except TypeError:
                            found = await find_fn(wg_ab, anchor, max_distance=10)
                        if found is not None:
                            warp_pos = found
                            break
                    if warp_pos is not None:
                        warpgates[0].warp_in(unit_id, warp_pos)
                        if budget is not None:
                            budget.used_warpgate_tags.add(warpgates[0].tag)
                            budget.minerals -= spec.minerals
                            budget.vespene -= spec.vespene
                            budget.supply_left -= spec.supply
                            budget.added_unit_counts[unit_name] = (
                                budget.added_unit_counts.get(unit_name, 0) + spec.batch_size
                            )
                        return True

        producers = self._structures_by_name(bot, spec.producer, ready_only=True)
        reserved_tags: set[int] = set()
        if self.race == SparringRace.TERRAN and spec.required_addon == AddonType.NONE:
            reserve_cnt = self._reserved_addon_slots.get(spec.producer, 0)
            if reserve_cnt > 0:
                unaddoned = [
                    p
                    for p in producers
                    if getattr(p, "add_on_tag", 0) == 0 and p.tag not in self._addon_blocked_tags
                ]
                reserved_tags = {p.tag for p in unaddoned[:reserve_cnt]}
            # Keep TechLab buildings free for TechLab units when a non-TechLab building is available
            producers.sort(key=lambda p: (1 if getattr(p, "has_techlab", False) else 0))

        for prod in producers:
            if _safe_name(prod) == "WARPGATE":
                continue
            if prod.tag in reserved_tags:
                continue
            if spec.required_addon == AddonType.TECHLAB and not getattr(prod, "has_techlab", False):
                continue
            # Respect Reactor double-queue capacity on Terran structures
            cap = 2 if getattr(prod, "has_reactor", False) else 1
            orders = getattr(prod, "orders", None)
            queued_raw = len(orders) if orders is not None else (0 if getattr(prod, "is_idle", True) else 1)
            if budget is not None:
                initial = budget.initial_orders_by_tag.setdefault(prod.tag, queued_raw)
                queued = max(queued_raw, initial + budget.added_orders_by_tag.get(prod.tag, 0))
            else:
                queued = queued_raw
            if queued < cap:
                prod.train(unit_id)
                if budget is not None:
                    budget.added_orders_by_tag[prod.tag] = budget.added_orders_by_tag.get(prod.tag, 0) + 1
                    budget.minerals -= spec.minerals
                    budget.vespene -= spec.vespene
                    budget.supply_left -= spec.supply
                    budget.added_unit_counts[unit_name] = (
                        budget.added_unit_counts.get(unit_name, 0) + spec.batch_size
                    )
                return True
        return False

    def _select_next_units(
        self,
        bot: Any,
        prod: ProductionConfig,
        snap: GameSnapshot,
        added_counts: dict[str, int] | None = None,
    ) -> list[str]:
        """Rank eligible ``unit_mix`` entries by minimum requirement, priority, and ratio deficit."""
        active = [entry for entry in prod.unit_mix if evaluate_condition(entry.when, snap)]
        if not active:
            return []

        counts = {
            e.unit: self._unit_total_count(bot, e.unit, added_counts=added_counts)
            for e in active
        }
        eligible: list[UnitMixEntry] = [
            e for e in active if e.max_count is None or counts[e.unit] < e.max_count
        ]
        if not eligible:
            return []

        total_weight = sum(e.weight for e in eligible) or 1.0
        total_have = max(1, sum(counts[e.unit] for e in eligible))

        def sort_key(e: UnitMixEntry) -> tuple[int, int, float]:
            needs_min = 0 if counts[e.unit] < e.min_count else 1
            target_share = e.weight / total_weight
            actual_share = counts[e.unit] / total_have
            deficit = target_share - actual_share
            return (needs_min, -e.priority, -deficit)

        eligible.sort(key=sort_key)
        return [e.unit for e in eligible]

    async def _produce_army(
        self,
        bot: Any,
        prod: ProductionConfig,
        snap: GameSnapshot,
        blocked: bool,
        budget: _StepBudget | None = None,
    ) -> None:
        if blocked:
            return
        if prod.pause_army_until is not None and not evaluate_condition(prod.pause_army_until, snap):
            return
        if not prod.unit_mix:
            return

        if budget is None:
            budget = _StepBudget(
                minerals=int(getattr(bot, "minerals", 0)),
                vespene=int(getattr(bot, "vespene", 0)),
                supply_left=float(snap.supply_left),
            )

        # Drain available larva/production slots up to a bounded iteration guard
        max_attempts = 16 if self.race == SparringRace.ZERG else 10
        for _ in range(max_attempts):
            ranked = self._select_next_units(
                bot, prod, snap, added_counts=budget.added_unit_counts
            )
            if not ranked:
                break
            made_any = False
            for unit_name in ranked:
                if await self._try_train_unit(bot, unit_name, budget=budget):
                    made_any = True
                    break
            if not made_any:
                break

    def _saturate_gas(self, bot: Any) -> None:
        """Fill under-saturated ready gas buildings even below 1-base mineral saturation.

        burnysc2's ``distribute_workers()`` leaves 0 workers in gas until minerals
        have surplus harvesters (>16 on 1 base), starving 1-base gas openings.
        """
        gas_ready = [
            g
            for g in getattr(bot, "gas_buildings", [])
            if getattr(g, "is_ready", getattr(g, "build_progress", 1.0) >= 1.0)
        ]
        if not gas_ready:
            return
        gas_tags = {g.tag for g in gas_ready}
        mineral_tags = {m.tag for m in getattr(bot, "mineral_field", [])}
        if not mineral_tags:
            return
        mineral_workers = [
            w
            for w in getattr(bot, "workers", [])
            if getattr(w, "tag", None) != self.proxy_builder_tag
            and getattr(w, "is_gathering", False)
            and not getattr(w, "is_carrying_vespene", False)
            and not getattr(w, "is_carrying_minerals", False)
            and getattr(w, "order_target", None) in mineral_tags
            and getattr(w, "order_target", None) not in gas_tags
        ]
        if len(mineral_workers) <= 6:
            return
        for g in gas_ready:
            assigned = getattr(g, "assigned_harvesters", None)
            ideal = getattr(g, "ideal_harvesters", None)
            if not isinstance(assigned, (int, float)) or not isinstance(ideal, (int, float)):
                continue
            if assigned < ideal and len(mineral_workers) > 6:
                w = min(mineral_workers, key=lambda u: float(u.distance_to(g)))
                w.gather(g)
                return

    def _spend(self, name: str) -> None:
        budget = getattr(self, "_active_budget", None)
        if budget is None:
            return
        spec = STRUCTURES.get(name) or UPGRADES.get(name) or UNITS.get(name)
        if spec is None:
            return
        budget.minerals -= spec.minerals
        budget.vespene -= spec.vespene

    def _clear_pre_dispatch(self, *, clear_timeout: bool = True) -> None:
        self.pre_dispatch_worker_tag = None
        self._pre_dispatch_key = None
        self._pre_dispatch_started_s = -999.0
        if clear_timeout:
            self._pre_dispatch_timed_out_key = None

    def _is_urgent_supply_needed(self, bot: Any, eco: EconomyConfig, snap: GameSnapshot) -> bool:
        if snap.supply_cap >= 200:
            return False
        buf, max_pend = self._supply_params(bot, eco, snap)
        supply_name = self.defaults.supply_id
        pending = self._pending_count(bot, supply_name)
        if self.defaults.supply_is_unit:
            return (snap.supply_left + pending * 8) <= buf and pending < max_pend
        if self.race == SparringRace.PROTOSS and self._has_incomplete_proxy_step():
            pending = max(0, pending - self._pending_near_proxy(bot, supply_name))
        return (snap.supply_left + pending * 8) < buf and pending < max_pend

    def _select_pending_reservation(
        self,
        bot: Any,
        eco: EconomyConfig,
        mech: RaceMechanicsConfig,
        prod: ProductionConfig,
        snap: GameSnapshot,
        budget: _StepBudget,
    ) -> PendingReservation | None:
        # 1. Urgent supply (highest priority so macro never supply-blocks).
        if self._is_urgent_supply_needed(bot, eco, snap):
            if budget.minerals < 100:
                sup_name = self.defaults.supply_id
                is_struct = not self.defaults.supply_is_unit
                return PendingReservation(
                    key=f"supply:{sup_name}",
                    minerals=100,
                    vespene=0,
                    blocks_workers=True,
                    blocks_army=True,
                    structure=sup_name if is_struct else None,
                    placement=PlacementMode.MAIN if is_struct else None,
                    placement_offset=6.0 if is_struct else None,
                )

        # 2. First incomplete, ready-to-trigger, prereq-ready opening step.
        for i, step in enumerate(self.strategy.opening_build):
            if i in self.completed_steps:
                continue
            if not self._step_ready_to_trigger(step, snap):
                if self.strategy.build_order_mode == BuildOrderMode.STRICT_SEQUENTIAL:
                    break
                continue
            if step.action == BuildStepAction.BUILD and step.target in STRUCTURES:
                spec = STRUCTURES[step.target]
                if not self._prereqs_ready(bot, spec.tech_prereqs):
                    if self.strategy.build_order_mode == BuildOrderMode.STRICT_SEQUENTIAL:
                        break
                    continue
                if self.race == SparringRace.PROTOSS and spec.needs_pylon and not self._structures_by_name(bot, "PYLON", ready_only=True):
                    if self.strategy.build_order_mode == BuildOrderMode.STRICT_SEQUENTIAL:
                        break
                    continue
                if budget.minerals < spec.minerals or budget.vespene < spec.vespene:
                    return PendingReservation(
                        key=f"open:{i}:{step.target}",
                        minerals=spec.minerals,
                        vespene=spec.vespene,
                        blocks_workers=True,
                        blocks_army=True,
                        structure=step.target if (not spec.is_addon and not spec.is_morph_from) else None,
                        placement=step.placement,
                        placement_offset=step.placement_offset,
                    )
            elif step.action == BuildStepAction.EXPAND:
                if snap.bases_total < step.count and self._pending_base_count(bot) == 0:
                    th_spec = STRUCTURES[self.defaults.townhall]
                    if budget.minerals < th_spec.minerals:
                        return PendingReservation(
                            key=f"open:{i}:EXPAND:{step.count}",
                            minerals=th_spec.minerals,
                            vespene=0,
                            blocks_workers=True,
                            blocks_army=True,
                            is_expand=True,
                        )
            elif step.action == BuildStepAction.GAS:
                gas_name = self.defaults.gas_structure
                if self._struct_started_count(bot, gas_name) < step.count:
                    g_spec = STRUCTURES[gas_name]
                    if budget.minerals < g_spec.minerals:
                        return PendingReservation(
                            key=f"open:{i}:GAS:{step.count}",
                            minerals=g_spec.minerals,
                            vespene=0,
                            blocks_workers=True,
                            blocks_army=True,
                        )
            elif step.action == BuildStepAction.UPGRADE and step.target in UPGRADES:
                u_spec = UPGRADES[step.target]
                if self._prereqs_ready(bot, u_spec.tech_prereqs):
                    idle_rb = [
                        b for b in self._structures_by_name(bot, u_spec.research_building, ready_only=True)
                        if getattr(b, "is_idle", True)
                    ]
                    if idle_rb and (budget.minerals < u_spec.minerals or budget.vespene < u_spec.vespene):
                        return PendingReservation(
                            key=f"open:{i}:UPG:{step.target}",
                            minerals=u_spec.minerals,
                            vespene=u_spec.vespene,
                            blocks_workers=True,
                            blocks_army=True,
                        )
            if self.strategy.build_order_mode == BuildOrderMode.STRICT_SEQUENTIAL:
                break

        # 3. Terran Orbital Command upgrade (high priority for MULE economy).
        if self.race == SparringRace.TERRAN and mech.upgrade_orbital:
            if self._structures_by_name(bot, "BARRACKS", ready_only=True):
                if self._struct_started_count(bot, "ORBITALCOMMAND") < mech.max_orbitals:
                    idle_ccs = [
                        s for s in self._structures_by_name(bot, "COMMANDCENTER", ready_only=True)
                        if _safe_name(s) == "COMMANDCENTER" and getattr(s, "is_idle", True)
                    ]
                    if idle_ccs and budget.minerals < 150:
                        return PendingReservation(
                            key="mech:ORBITALCOMMAND",
                            minerals=150,
                            vespene=0,
                            blocks_workers=True,
                            blocks_army=True,
                        )

        # 4. Ready-to-research production upgrades.
        for item in prod.upgrades:
            if not evaluate_condition(item.when, snap):
                continue
            if item.upgrade in snap.completed_upgrades or item.upgrade in snap.pending_upgrades:
                continue
            u_spec = UPGRADES.get(item.upgrade)
            if u_spec is None or not self._prereqs_ready(bot, u_spec.tech_prereqs):
                continue
            idle_rb = [
                b for b in self._structures_by_name(bot, u_spec.research_building, ready_only=True)
                if getattr(b, "is_idle", True)
            ]
            if idle_rb and (budget.minerals < u_spec.minerals or budget.vespene < u_spec.vespene):
                return PendingReservation(
                    key=f"upg:{item.upgrade}",
                    minerals=u_spec.minerals,
                    vespene=u_spec.vespene,
                    blocks_workers=False,
                    blocks_army=True,
                )

        # 5. Needed Terran add-ons (TechLab / Reactor).
        if self.race == SparringRace.TERRAN:
            for target in prod.structures:
                if not evaluate_condition(target.when, snap):
                    continue
                unaddoned = [
                    s for s in self._structures_by_name(bot, target.structure, ready_only=True)
                    if getattr(s, "add_on_tag", 0) == 0 and s.tag not in self._addon_blocked_tags
                ]
                if not unaddoned:
                    continue
                checks: list[tuple[AddonType, int | None]] = [
                    (AddonType.TECHLAB, target.techlab_count),
                    (AddonType.REACTOR, target.reactor_count),
                ]
                for addon_t, desired_cnt in checks:
                    if desired_cnt is None:
                        continue
                    addon_name = ADDON_FOR_STRUCTURE.get((target.structure, addon_t))
                    if addon_name is None:
                        continue
                    if self._struct_started_count(bot, addon_name) < desired_cnt:
                        a_spec = STRUCTURES[addon_name]
                        if budget.minerals < a_spec.minerals or budget.vespene < a_spec.vespene:
                            return PendingReservation(
                                key=f"addon:{addon_name}",
                                minerals=a_spec.minerals,
                                vespene=a_spec.vespene,
                                blocks_workers=False,
                                blocks_army=True,
                            )

        # 6. Needed 1st-of-kind production/tech structures (scaling copies build from surplus).
        for target in prod.structures:
            if not evaluate_condition(target.when, snap):
                continue
            if self._struct_started_count(bot, target.structure) > 0:
                continue
            s_spec = STRUCTURES.get(target.structure)
            if s_spec is None or not self._prereqs_ready(bot, s_spec.tech_prereqs):
                continue
            if self.race == SparringRace.PROTOSS and s_spec.needs_pylon and not self._structures_by_name(bot, "PYLON", ready_only=True):
                continue
            if budget.minerals < s_spec.minerals or budget.vespene < s_spec.vespene:
                return PendingReservation(
                    key=f"struct:{target.structure}",
                    minerals=s_spec.minerals,
                    vespene=s_spec.vespene,
                    blocks_workers=False,
                    blocks_army=True,
                    structure=target.structure if (not s_spec.is_addon and not s_spec.is_morph_from) else None,
                    placement=target.placement,
                )

        # 7. Ready-to-trigger economy expansion.
        if (
            snap.bases_total < eco.max_bases
            and self._pending_base_count(bot) < eco.max_pending_bases
            and (eco.expand_trigger is None or evaluate_condition(eco.expand_trigger, snap))
            and (eco.expand_interval_s <= 0 or (snap.time_s - self.last_expand_time) >= eco.expand_interval_s)
        ):
            th_spec = STRUCTURES[self.defaults.townhall]
            if budget.minerals < th_spec.minerals:
                return PendingReservation(
                    key=f"expand:{snap.bases_total + 1}",
                    minerals=th_spec.minerals,
                    vespene=0,
                    blocks_workers=False,
                    blocks_army=True,
                    is_expand=True,
                )
        return None

    async def _update_pre_dispatch(
        self,
        bot: Any,
        eco: EconomyConfig,
        snap: GameSnapshot,
        res: PendingReservation | None,
        iteration: int,
    ) -> None:
        if not eco.pre_dispatch_builders or res is None:
            self._clear_pre_dispatch(clear_timeout=True)
            return
        if not (res.is_expand or res.blocks_workers):
            self._clear_pre_dispatch(clear_timeout=True)
            return
        if not res.is_expand and (res.structure is None or res.placement == PlacementMode.PROXY):
            self._clear_pre_dispatch(clear_timeout=True)
            return
        if self._pre_dispatch_timed_out_key is not None and self._pre_dispatch_timed_out_key != res.key:
            self._pre_dispatch_timed_out_key = None
        if res.key == self._pre_dispatch_timed_out_key:
            return

        if res.is_expand:
            if self._cached_expand_bases != snap.bases_total or self._cached_next_expand is None:
                get_exp = getattr(bot, "get_next_expansion", None)
                if callable(get_exp):
                    self._cached_next_expand = await get_exp()
                    self._cached_expand_bases = snap.bases_total
                else:
                    self._cached_next_expand = self._placement_pos(bot, PlacementMode.NATURAL)
                    self._cached_expand_bases = snap.bases_total
            target_pos = self._cached_next_expand
        else:
            target_pos = self._resolve_build_anchor(
                bot, res.structure or "", res.placement or PlacementMode.MAIN, res.placement_offset
            )

        if target_pos is None:
            self._clear_pre_dispatch(clear_timeout=True)
            return

        if self._pre_dispatch_key != res.key:
            self.pre_dispatch_worker_tag = None
            self._pre_dispatch_key = res.key
        elif self.pre_dispatch_worker_tag is not None and (snap.time_s - self._pre_dispatch_started_s) > 8.0:
            self._pre_dispatch_timed_out_key = res.key
            self._clear_pre_dispatch(clear_timeout=False)
            return

        workers = list(getattr(bot, "workers", ()))
        chosen = None
        if self.pre_dispatch_worker_tag is not None:
            chosen = next((w for w in workers if w.tag == self.pre_dispatch_worker_tag), None)
            if chosen is None or self._worker_has_build_order(chosen):
                self.pre_dispatch_worker_tag = None
                chosen = None

        if chosen is None:
            candidates = [
                w
                for w in workers
                if w.tag != self.proxy_builder_tag
                and not self._worker_has_build_order(w)
                and not getattr(w, "is_constructing_scv", False)
                and not getattr(w, "is_carrying_minerals", False)
                and not getattr(w, "is_carrying_vespene", False)
            ]
            if not candidates:
                self._clear_pre_dispatch(clear_timeout=False)
                return
            chosen = min(candidates, key=lambda w: float(w.distance_to(target_pos)))
            walk_dist = float(chosen.distance_to(target_pos))
            score = getattr(getattr(bot, "state", None), "score", None)
            raw_rate = getattr(score, "collection_rate_minerals", 0.0) if score is not None else 0.0
            rate_s = (float(raw_rate) / 60.0) if raw_rate and raw_rate > 0 else max(5.0, snap.workers * 0.9)
            if not should_pre_dispatch(
                float(getattr(bot, "minerals", 0)),
                float(getattr(bot, "vespene", 0)),
                float(res.minerals),
                float(res.vespene),
                rate_s,
                walk_dist,
            ):
                return
            self.pre_dispatch_worker_tag = chosen.tag
            self._pre_dispatch_started_s = snap.time_s

        if float(chosen.distance_to(target_pos)) > 3.0:
            if (
                getattr(chosen, "is_idle", False)
                or not getattr(chosen, "is_moving", False)
                or (iteration % 4 == 0)
            ):
                chosen.move(target_pos)

    async def on_step(self, bot: Any, iteration: int) -> None:
        self._current_iteration = iteration
        if self.ids is None or self.tactical is None:
            from .bot import build_sc2_ids

            self.bind_ids(build_sc2_ids())

        snap = self.build_snapshot(bot)
        new_phase_idx = select_active_phase(self.strategy.phases, self.current_phase_idx, snap)
        if new_phase_idx != self.current_phase_idx:
            self.current_phase_idx = new_phase_idx
            pname = "base" if new_phase_idx is None else self.strategy.phases[new_phase_idx].name
            self.phase_history.append((snap.time_s, pname))

        resolved = self._get_resolved(self.current_phase_idx)
        eco: EconomyConfig = resolved.economy
        mech: RaceMechanicsConfig = resolved.race_mechanics
        prod: ProductionConfig = resolved.production
        tactics = resolved.tactics

        if not bot.townhalls:
            self.tactical.step(
                bot,
                tactics,
                snap,
                self.proxy_pos,
                self.forward_pos,
                army_blocked=False,
                upgrade_progress=self._upgrade_progress,
            )
            return

        if self.proxy_builder_tag is not None and not self._needs_proxy_builder(bot, prod, snap):
            pw = next((w for w in getattr(bot, "workers", ()) if w.tag == self.proxy_builder_tag), None)
            if pw is None or not self._worker_has_build_order(pw):
                self.proxy_builder_tag = None

        if eco.speed_mining:
            self.miner.config.enabled = True
            self.miner.config.speed_mining = True
            excluded = {
                t for t in (self.proxy_builder_tag, self.pre_dispatch_worker_tag) if t is not None
            } or None
            self.miner.step(
                bot,
                excluded_tags=excluded,
                workers_per_gas=eco.workers_per_gas,
                vespene_cap=eco.vespene_cap,
                iteration=iteration,
            )
        elif eco.distribute_workers and (iteration - self.last_distribute_step) >= eco.distribute_interval_steps:
            self.last_distribute_step = iteration
            await bot.distribute_workers()
            self._saturate_gas(bot)

        budget = _StepBudget(
            minerals=int(getattr(bot, "minerals", 0)),
            vespene=int(getattr(bot, "vespene", 0)),
            supply_left=float(snap.supply_left),
        )
        self._active_budget = budget if eco.reserve_resources else None
        if (
            eco.reserve_resources
            and self.race == SparringRace.TERRAN
            and budget.minerals >= 50
            and budget.vespene >= 25
        ):
            self._reserved_addon_slots = compute_addon_slot_reservations(
                self.race,
                prod,
                snap,
                lambda nm: self._struct_started_count(bot, nm),
                ADDON_FOR_STRUCTURE,
                AddonType.TECHLAB,
                AddonType.REACTOR,
            )
        else:
            self._reserved_addon_slots = {}

        try:
            if eco.reserve_resources and not self._has_incomplete_proxy_step():
                await self._manage_supply(bot, eco, snap, budget=budget)
                block_workers, block_army = await self._run_opening(bot, snap, eco=eco, budget=budget)
            else:
                block_workers, block_army = await self._run_opening(bot, snap, eco=eco, budget=budget)
                await self._manage_supply(bot, eco, snap, budget=budget)
            await self._manage_expansions(bot, eco, snap)
            await self._manage_gas(bot, eco, snap)
            await self._manage_race_mechanics(bot, mech, eco, snap)

            self._manage_upgrades(bot, prod, snap)

            self._pending_coros: list[Any] = []
            self._manage_structure_targets(bot, prod, snap)
            for coro in self._pending_coros:
                await coro
            self._pending_coros = []

            reservation = (
                self._select_pending_reservation(bot, eco, mech, prod, snap, budget)
                if eco.reserve_resources
                else None
            )
            await self._update_pre_dispatch(bot, eco, snap, reservation, iteration)

            worker_budget = budget
            if reservation is not None and reservation.blocks_workers and snap.workers >= 8:
                worker_budget = _StepBudget(
                    minerals=max(0, budget.minerals - reservation.minerals),
                    vespene=max(0, budget.vespene - reservation.vespene),
                    supply_left=budget.supply_left,
                    used_larva_tags=budget.used_larva_tags,
                    added_orders_by_tag=budget.added_orders_by_tag,
                )
            self._train_workers(bot, eco, snap, blocked=block_workers, budget=worker_budget)
            if worker_budget is not budget:
                spent_m = max(0, budget.minerals - reservation.minerals) - worker_budget.minerals
                budget.minerals = max(0, budget.minerals - max(0, spent_m))
                budget.supply_left = worker_budget.supply_left

            if reservation is not None:
                budget.minerals = max(0, budget.minerals - reservation.minerals)
                budget.vespene = max(0, budget.vespene - reservation.vespene)

            await self._produce_army(bot, prod, snap, blocked=block_army, budget=budget)
        finally:
            self._active_budget = None

        self.tactical.step(
            bot,
            tactics,
            snap,
            self.proxy_pos,
            self.forward_pos,
            army_blocked=block_army,
            upgrade_progress=self._upgrade_progress,
        )

    def on_end(self, bot: Any, result: Any) -> None:
        self.last_result = result

    def end_summary(self) -> dict[str, Any]:
        return {
            "name": self.strategy.name,
            "race": self.race.value,
            "archetype": self.strategy.archetype.value,
            "opening_done": self.opening_done,
            "steps_completed": len(self.completed_steps),
            "current_phase": (
                None if self.current_phase_idx is None else self.strategy.phases[self.current_phase_idx].name
            ),
            "phase_history": list(self.phase_history),
            "attack_count": self.tactical.attack_count if self.tactical is not None else 0,
            "result": str(self.last_result) if self.last_result is not None else None,
        }


__all__ = ["SparringController"]
