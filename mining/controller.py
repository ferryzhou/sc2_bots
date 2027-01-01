"""Standalone worker mining controller combining split, saturation, and speed-mining."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Collection, Sequence

from .assigner import ResourceAssigner
from .config import MiningConfig
from .geometry import (
    Vec2,
    compute_gas_target_point,
    compute_mineral_targets,
    compute_townhall_return_point,
    dist_sq,
    to_point_like,
    xy,
)

_NON_MINING_TOKENS = ("BUILD", "ATTACK", "PATROL", "HOLD", "REPAIR", "SPRAY")


@dataclass
class MiningMetrics:
    """Cumulative telemetry emitted by ``MiningController`` for benchmarking/debugging."""

    steps: int = 0
    initial_split_done: bool = False
    mineral_boosts: int = 0
    return_boosts: int = 0
    gas_boosts: int = 0
    idle_recoveries: int = 0
    rebalances: int = 0
    assigned_mineral_workers: int = 0
    assigned_gas_workers: int = 0


def _order_ability_name(order: Any) -> str:
    ab = getattr(order, "ability", None)
    ab_id = getattr(ab, "id", ab)
    return getattr(ab_id, "name", str(ab_id)).upper()


def _order_target_tag(worker: Any) -> int | None:
    tgt = getattr(worker, "order_target", None)
    if isinstance(tgt, int):
        return tgt
    orders = getattr(worker, "orders", None)
    if orders:
        o_tgt = getattr(orders[0], "target", None)
        if isinstance(o_tgt, int):
            return o_tgt
    return None


def _is_carrying(worker: Any) -> bool:
    return bool(
        getattr(worker, "is_carrying_resource", False)
        or getattr(worker, "is_carrying_minerals", False)
        or getattr(worker, "is_carrying_vespene", False)
    )


def _issue_smart(worker: Any, target: Any, queue: bool = False) -> bool:
    smart_fn = getattr(worker, "smart", None)
    if callable(smart_fn):
        try:
            smart_fn(target, queue=queue)
        except TypeError:
            smart_fn(target)
        return True
    if queue:
        return False
    return False


def _issue_boost(worker: Any, move_pos: Any, smart_target: Any, fallback: str) -> None:
    worker.move(move_pos)
    if not _issue_smart(worker, smart_target, queue=True):
        if fallback == "return" and callable(getattr(worker, "return_resource", None)):
            worker.return_resource(smart_target)
        elif callable(getattr(worker, "gather", None)):
            worker.gather(smart_target)


class MiningController:
    """Reusable, zero-``ares`` StarCraft II mining optimizer."""

    def __init__(self, config: MiningConfig | None = None) -> None:
        self.config = config or MiningConfig()
        self.assigner = ResourceAssigner()
        self.metrics = MiningMetrics()
        self.mineral_targets: dict[int, Vec2] = {}
        self.gas_targets: dict[int, Vec2] = {}
        self._last_rebalance_step: int = -9999
        self._known_base_xys: list[Vec2] = []

    def reset(self) -> None:
        self.assigner.reset()
        self.metrics = MiningMetrics()
        self.mineral_targets.clear()
        self.gas_targets.clear()
        self._last_rebalance_step = -9999
        self._known_base_xys.clear()

    def _base_positions(self, bot: Any) -> list[Any]:
        exp_locs = getattr(bot, "expansion_locations_list", None)
        if exp_locs:
            return list(exp_locs)
        ths = list(getattr(bot, "townhalls", []))
        if ths:
            return [t.position for t in ths]
        start = getattr(bot, "start_location", None)
        return [start] if start is not None else []

    def _refresh_mineral_targets(self, bot: Any) -> None:
        minerals = list(getattr(bot, "mineral_field", []))
        if not minerals:
            return
        bases = self._base_positions(bot)
        if not bases:
            return
        missing = [m for m in minerals if int(m.tag) not in self.mineral_targets]
        if missing or not self.mineral_targets:
            computed = compute_mineral_targets(minerals, bases, self.config)
            self.mineral_targets.update(computed)

    def _is_non_mining_worker(
        self,
        worker: Any,
        townhalls: Sequence[Any],
        excluded_tags: Collection[int] | None,
    ) -> bool:
        w_tag = int(getattr(worker, "tag", -1))
        if excluded_tags and w_tag in excluded_tags:
            return True
        if getattr(worker, "is_constructing_scv", False):
            return True
        if getattr(worker, "is_attacking", False):
            return True
        orders = getattr(worker, "orders", None) or []
        for order in orders:
            ab_name = _order_ability_name(order)
            if any(tok in ab_name for tok in _NON_MINING_TOKENS):
                return True
        # Leave single-order long-distance move scouts untouched.
        if len(orders) == 1 and "MOVE" in _order_ability_name(orders[0]):
            tgt = getattr(orders[0], "target", None)
            if tgt is not None and not isinstance(tgt, int):
                t_xy = xy(tgt)
                if townhalls and all(dist_sq(t_xy, xy(th)) > 144.0 for th in townhalls):
                    return True
        return False

    def _effective_max_dist(self, base_max: float, bot: Any) -> float:
        if not self.config.adapt_window_to_step:
            return base_max
        client = getattr(bot, "client", None)
        game_step = getattr(client, "game_step", 2)
        if not isinstance(game_step, (int, float)) or game_step <= 2:
            return base_max
        # Workers travel ~0.176 tiles per game loop at Faster speed.
        scaled = 0.75 + 0.176 * float(game_step) * 1.15
        return min(3.0, max(base_max, scaled))

    def on_start(self, bot: Any) -> None:
        self.reset()
        if not self.config.enabled:
            return
        self._refresh_mineral_targets(bot)
        townhalls = list(getattr(bot, "townhalls", []))
        minerals = list(getattr(bot, "mineral_field", []))
        workers = list(getattr(bot, "workers", []))
        if not (self.config.initial_split and townhalls and minerals and workers):
            return
        split = self.assigner.initial_split(
            workers,
            minerals,
            townhalls[0],
            mineral_radius=self.config.townhall_mineral_radius,
        )
        m_by_tag = {int(m.tag): m for m in minerals}
        for w in workers:
            m_tag = split.get(int(w.tag))
            if m_tag is not None and m_tag in m_by_tag:
                w.gather(m_by_tag[m_tag])
        self.metrics.initial_split_done = bool(split)
        self.metrics.assigned_mineral_workers = len(split)

    def step(
        self,
        bot: Any,
        *,
        excluded_tags: Collection[int] | None = None,
        workers_per_gas: int | None = None,
        vespene_cap: int | None = None,
        iteration: int | None = None,
    ) -> MiningMetrics:
        """Advance mining assignment and speed-mining commands for one step."""
        if not self.config.enabled:
            return self.metrics

        self.metrics.steps += 1
        step_idx = self.metrics.steps if iteration is None else int(iteration)
        townhalls = list(getattr(bot, "townhalls", []))
        minerals = list(getattr(bot, "mineral_field", []))
        gas_buildings = list(getattr(bot, "gas_buildings", []))
        all_workers = list(getattr(bot, "workers", []))
        if not townhalls or not minerals or not all_workers:
            return self.metrics

        self._refresh_mineral_targets(bot)
        eligible = [
            w for w in all_workers if not self._is_non_mining_worker(w, townhalls, excluded_tags)
        ]
        # Prune any excluded/non-mining workers immediately before balancing.
        eligible_tags = {int(w.tag) for w in eligible}
        for w_tag in list(self.assigner.worker_to_mineral) + list(self.assigner.worker_to_gas):
            if w_tag not in eligible_tags:
                self.assigner.unassign_worker(w_tag)

        force_rebalance = (step_idx - self._last_rebalance_step) >= self.config.rebalance_interval_steps
        if force_rebalance:
            self._last_rebalance_step = step_idx
        reassigned = self.assigner.sync_and_balance(
            eligible,
            townhalls,
            minerals,
            gas_buildings,
            self.config,
            workers_per_gas=workers_per_gas,
            current_vespene=int(getattr(bot, "vespene", 0)),
            vespene_cap=vespene_cap,
            force_rebalance=force_rebalance,
        )
        if reassigned > 0 and force_rebalance:
            self.metrics.rebalances += reassigned

        self.metrics.assigned_mineral_workers = len(self.assigner.worker_to_mineral)
        self.metrics.assigned_gas_workers = len(self.assigner.worker_to_gas)

        m_by_tag = {int(m.tag): m for m in minerals}
        g_by_tag = {int(g.tag): g for g in gas_buildings}
        th_by_tag = {int(t.tag): t for t in townhalls}

        m_min_sq = self.config.mineral_boost_min_dist ** 2
        m_max_sq = self._effective_max_dist(self.config.mineral_boost_max_dist, bot) ** 2
        r_min_sq = self.config.return_boost_min_dist ** 2
        r_max_sq = self._effective_max_dist(self.config.return_boost_max_dist, bot) ** 2
        g_min_sq = self.config.gas_boost_min_dist ** 2
        g_max_sq = self._effective_max_dist(self.config.gas_boost_max_dist, bot) ** 2

        for w in eligible:
            w_tag = int(w.tag)
            orders = getattr(w, "orders", None) or []
            if len(orders) >= 2:
                continue
            w_xy = xy(w)
            is_returning = bool(getattr(w, "is_returning", False))
            carrying = _is_carrying(w)
            is_idle = bool(getattr(w, "is_idle", False))
            is_gathering = bool(getattr(w, "is_gathering", False))
            is_moving = bool(getattr(w, "is_moving", False))

            # 1. Returning resource to assigned (or closest) townhall.
            if is_returning or carrying:
                th = th_by_tag.get(self.assigner.worker_to_townhall.get(w_tag, -1))
                if th is None:
                    th = min(townhalls, key=lambda t: dist_sq(w_xy, xy(t)))
                ret_xy = compute_townhall_return_point(w_xy, xy(th), self.config)
                d_sq = dist_sq(w_xy, ret_xy)
                if self.config.speed_mining and r_min_sq < d_sq < r_max_sq:
                    _issue_boost(w, to_point_like(th.position, ret_xy), th, "return")
                    self.metrics.return_boosts += 1
                elif not is_returning:
                    if not _issue_smart(w, th, queue=False) and callable(getattr(w, "return_resource", None)):
                        w.return_resource(th)
                    self.metrics.idle_recoveries += 1
                continue

            # 2. Gathering assigned mineral patch.
            m_tag = self.assigner.worker_to_mineral.get(w_tag)
            if m_tag is not None and m_tag in m_by_tag:
                mf = m_by_tag[m_tag]
                tgt_xy = self.mineral_targets.get(m_tag)
                if tgt_xy is None:
                    th = th_by_tag.get(self.assigner.worker_to_townhall.get(w_tag, -1)) or townhalls[0]
                    tgt_xy = compute_mineral_targets([mf], [th.position], self.config).get(m_tag, xy(mf))
                    self.mineral_targets[m_tag] = tgt_xy
                d_sq = dist_sq(w_xy, tgt_xy)
                if self.config.speed_mining and (m_min_sq < d_sq < m_max_sq or is_idle):
                    _issue_boost(w, to_point_like(mf.position, tgt_xy), mf, "gather")
                    self.metrics.mineral_boosts += 1
                elif (
                    is_idle
                    or (not is_gathering and not is_moving)
                    or (is_gathering and len(orders) == 1 and _order_target_tag(w) != m_tag)
                ):
                    w.gather(mf)
                    self.metrics.idle_recoveries += 1
                continue

            # 3. Gathering assigned gas building.
            g_tag = self.assigner.worker_to_gas.get(w_tag)
            if g_tag is not None and g_tag in g_by_tag:
                gas = g_by_tag[g_tag]
                n_on_gas = len(self.assigner.gas_to_workers.get(g_tag, ()))
                g_tgt_xy = self.gas_targets.get(g_tag)
                if g_tgt_xy is None:
                    nearest_th = min(townhalls, key=lambda t: dist_sq(xy(gas), xy(t)))
                    g_tgt_xy = compute_gas_target_point(xy(gas), xy(nearest_th))
                    self.gas_targets[g_tag] = g_tgt_xy
                d_sq = dist_sq(w_xy, g_tgt_xy)
                if self.config.vespene_boost and n_on_gas < 3 and g_min_sq < d_sq < g_max_sq:
                    _issue_boost(w, to_point_like(gas.position, g_tgt_xy), gas, "gather")
                    self.metrics.gas_boosts += 1
                elif is_idle or _order_target_tag(w) != g_tag:
                    w.gather(gas)
                    self.metrics.idle_recoveries += 1

        return self.metrics


__all__ = ["MiningController", "MiningMetrics"]
