"""Pure-Python persistent worker-to-resource assignment and balancing."""

from __future__ import annotations

from typing import Any, Sequence

from .config import MiningConfig
from .geometry import dist_sq, xy


def effective_workers_per_gas(
    desired: int,
    current_vespene: int,
    vespene_cap: int | None,
) -> int:
    """Ramp workers off gas as vespene approaches ``vespene_cap`` to avoid over-mining."""
    if desired <= 0:
        return 0
    if vespene_cap is None:
        return desired
    if current_vespene >= vespene_cap:
        return 0
    if current_vespene >= vespene_cap - 4:
        return min(desired, 1)
    if current_vespene >= vespene_cap - 8:
        return min(desired, 2)
    return desired


class ResourceAssigner:
    """Tracks persistent worker assignments across mineral patches, gas, and townhalls."""

    def __init__(self) -> None:
        self.worker_to_mineral: dict[int, int] = {}
        self.mineral_to_workers: dict[int, set[int]] = {}
        self.worker_to_gas: dict[int, int] = {}
        self.gas_to_workers: dict[int, set[int]] = {}
        self.worker_to_townhall: dict[int, int] = {}

    def reset(self) -> None:
        self.worker_to_mineral.clear()
        self.mineral_to_workers.clear()
        self.worker_to_gas.clear()
        self.gas_to_workers.clear()
        self.worker_to_townhall.clear()

    def unassign_worker(self, worker_tag: int) -> None:
        m_tag = self.worker_to_mineral.pop(worker_tag, None)
        if m_tag is not None and m_tag in self.mineral_to_workers:
            self.mineral_to_workers[m_tag].discard(worker_tag)
        g_tag = self.worker_to_gas.pop(worker_tag, None)
        if g_tag is not None and g_tag in self.gas_to_workers:
            self.gas_to_workers[g_tag].discard(worker_tag)
        self.worker_to_townhall.pop(worker_tag, None)

    def assign_mineral(self, worker_tag: int, mineral_tag: int, townhall_tag: int | None = None) -> None:
        self.unassign_worker(worker_tag)
        self.worker_to_mineral[worker_tag] = mineral_tag
        self.mineral_to_workers.setdefault(mineral_tag, set()).add(worker_tag)
        if townhall_tag is not None:
            self.worker_to_townhall[worker_tag] = townhall_tag

    def assign_gas(self, worker_tag: int, gas_tag: int, townhall_tag: int | None = None) -> None:
        self.unassign_worker(worker_tag)
        self.worker_to_gas[worker_tag] = gas_tag
        self.gas_to_workers.setdefault(gas_tag, set()).add(worker_tag)
        if townhall_tag is not None:
            self.worker_to_townhall[worker_tag] = townhall_tag

    def initial_split(
        self,
        workers: Sequence[Any],
        minerals: Sequence[Any],
        townhall: Any,
        mineral_radius: float = 10.0,
    ) -> dict[int, int]:
        """Split starting workers optimally: 2 on closest 4 patches, 1 on farthest 4."""
        if not workers or not minerals or townhall is None:
            return {}
        th_xy = xy(townhall)
        th_tag = int(townhall.tag)
        rad_sq = mineral_radius * mineral_radius
        local = [m for m in minerals if dist_sq(xy(m), th_xy) <= rad_sq]
        if not local:
            local = list(minerals)
        local_sorted = sorted(local, key=lambda m: dist_sq(xy(m), th_xy))

        remaining_workers = list(workers)
        assigned: dict[int, int] = {}
        # Assign farthest patches first (1 worker), then closest 4 patches (2 workers).
        for i, mf in enumerate(reversed(local_sorted)):
            if not remaining_workers:
                break
            m_xy = xy(mf)
            m_tag = int(mf.tag)
            remaining_workers.sort(key=lambda w: dist_sq(xy(w), m_xy))
            n_total = len(local_sorted)
            close_count = max(0, n_total - 4)
            take = 1 if i < close_count else 2
            chosen = remaining_workers[:take]
            remaining_workers = remaining_workers[take:]
            for w in chosen:
                w_tag = int(w.tag)
                self.assign_mineral(w_tag, m_tag, th_tag)
                assigned[w_tag] = m_tag

        # Any extra starting workers beyond standard 12 fill closest patches.
        for w in remaining_workers:
            best_m = min(local_sorted, key=lambda m: (len(self.mineral_to_workers.get(int(m.tag), set())), dist_sq(xy(m), th_xy)))
            w_tag = int(w.tag)
            m_tag = int(best_m.tag)
            self.assign_mineral(w_tag, m_tag, th_tag)
            assigned[w_tag] = m_tag
        return assigned

    def _local_minerals_by_th(
        self,
        townhalls: Sequence[Any],
        minerals: Sequence[Any],
        rad_sq: float,
    ) -> dict[int, list[Any]]:
        out: dict[int, list[Any]] = {}
        for th in townhalls:
            th_xy = xy(th)
            th_tag = int(th.tag)
            local = [m for m in minerals if dist_sq(xy(m), th_xy) <= rad_sq]
            local.sort(key=lambda m: dist_sq(xy(m), th_xy))
            out[th_tag] = local
        return out

    def _pick_mineral_patch(
        self,
        worker: Any,
        usable_ths: Sequence[Any],
        all_minerals: Sequence[Any],
        local_by_th: dict[int, list[Any]],
        config: MiningConfig,
    ) -> tuple[int, int] | None:
        w_xy = xy(worker)
        max_per = config.max_workers_per_patch

        # 1. Under-saturated local patches at active townhalls (closest patches first).
        candidates: list[tuple[float, int, int, int]] = []
        for th in usable_ths:
            th_tag = int(th.tag)
            th_xy = xy(th)
            for mf in local_by_th.get(th_tag, ()):
                m_tag = int(mf.tag)
                cnt = len(self.mineral_to_workers.get(m_tag, set()))
                if cnt < max_per:
                    if config.close_patch_priority:
                        score = (cnt, dist_sq(xy(mf), th_xy), dist_sq(w_xy, th_xy))
                    else:
                        score = (dist_sq(w_xy, xy(mf)), cnt, 0.0)
                    candidates.append((score[0], score[1], m_tag, th_tag))
        if candidates:
            # Prefer fewer workers per patch, then closest patch to its townhall.
            candidates.sort(key=lambda item: (item[0], item[1]))
            return (candidates[0][2], candidates[0][3])

        # 2. Overflow onto local patches (up to 3 workers per patch) if all are at 2.
        overflow: list[tuple[int, float, int, int]] = []
        for th in usable_ths:
            th_tag = int(th.tag)
            th_xy = xy(th)
            for mf in local_by_th.get(th_tag, ()):
                m_tag = int(mf.tag)
                cnt = len(self.mineral_to_workers.get(m_tag, set()))
                if cnt < max_per + 1:
                    overflow.append((cnt, dist_sq(xy(mf), th_xy), m_tag, th_tag))
        if overflow:
            overflow.sort()
            return (overflow[0][2], overflow[0][3])

        # 3. Optional long-distance mining onto closest remaining visible mineral field.
        if config.long_distance_mine and all_minerals:
            nearest_m = min(all_minerals, key=lambda m: dist_sq(w_xy, xy(m)))
            nearest_th = min(usable_ths, key=lambda t: dist_sq(w_xy, xy(t))) if usable_ths else None
            return (int(nearest_m.tag), int(nearest_th.tag) if nearest_th is not None else -1)
        return None

    def sync_and_balance(
        self,
        workers: Sequence[Any],
        townhalls: Sequence[Any],
        minerals: Sequence[Any],
        gas_buildings: Sequence[Any],
        config: MiningConfig,
        *,
        workers_per_gas: int | None = None,
        current_vespene: int = 0,
        vespene_cap: int | None = None,
        force_rebalance: bool = False,
    ) -> int:
        """Prune stale assignments, manage gas saturation, and balance mineral workers.

        Returns the number of workers reassigned during this sync.
        """
        reassigned = 0
        worker_by_tag = {int(w.tag): w for w in workers}
        mineral_by_tag = {int(m.tag): m for m in minerals}
        th_by_tag = {int(t.tag): t for t in townhalls}
        usable_ths = [t for t in townhalls if float(getattr(t, "build_progress", 1.0)) >= 0.85]
        usable_th_tags = {int(t.tag) for t in usable_ths}
        ready_gas = [
            g
            for g in gas_buildings
            if getattr(g, "is_ready", float(getattr(g, "build_progress", 1.0)) >= 1.0)
            and float(getattr(g, "vespene_contents", 1.0)) > 0.0
        ]
        gas_by_tag = {int(g.tag): g for g in ready_gas}

        # Prune dead/excluded workers and gone resources.
        for w_tag in list(self.worker_to_mineral):
            m_tag = self.worker_to_mineral[w_tag]
            if w_tag not in worker_by_tag or m_tag not in mineral_by_tag:
                self.unassign_worker(w_tag)
        for w_tag in list(self.worker_to_gas):
            g_tag = self.worker_to_gas[w_tag]
            if w_tag not in worker_by_tag or g_tag not in gas_by_tag:
                self.unassign_worker(w_tag)
        for w_tag, th_tag in list(self.worker_to_townhall.items()):
            if w_tag not in worker_by_tag or (th_tag not in th_by_tag and th_tag != -1):
                self.worker_to_townhall.pop(w_tag, None)
        for m_tag in list(self.mineral_to_workers):
            if m_tag not in mineral_by_tag:
                self.mineral_to_workers.pop(m_tag, None)
        for g_tag in list(self.gas_to_workers):
            if g_tag not in gas_by_tag:
                self.gas_to_workers.pop(g_tag, None)

        if not usable_ths or not minerals:
            return reassigned

        rad_sq = config.townhall_mineral_radius * config.townhall_mineral_radius
        local_by_th = self._local_minerals_by_th(usable_ths, minerals, rad_sq)

        desired_wpg = config.workers_per_gas if workers_per_gas is None else workers_per_gas
        eff_wpg = effective_workers_per_gas(desired_wpg, current_vespene, vespene_cap)

        # Pull excess gas workers when eff_wpg drops (e.g., vespene_cap approached/hit).
        for g in ready_gas:
            g_tag = int(g.tag)
            assigned = sorted(self.gas_to_workers.get(g_tag, set()))
            if len(assigned) > eff_wpg:
                excess = assigned[eff_wpg:]
                for w_tag in excess:
                    self.unassign_worker(w_tag)
                    reassigned += 1

        # Fill under-saturated ready gas buildings while keeping minimum mineral workers.
        if eff_wpg > 0 and ready_gas:
            for g in ready_gas:
                g_tag = int(g.tag)
                g_xy = xy(g)
                nearest_th = min(usable_ths, key=lambda t: dist_sq(g_xy, xy(t)))
                nearest_th_tag = int(nearest_th.tag)
                while len(self.gas_to_workers.get(g_tag, set())) < eff_wpg:
                    # Prefer unassigned workers first, then mineral workers above the floor.
                    unassigned = [
                        w
                        for w in workers
                        if int(w.tag) not in self.worker_to_mineral
                        and int(w.tag) not in self.worker_to_gas
                    ]
                    if unassigned:
                        chosen = min(unassigned, key=lambda w: dist_sq(xy(w), g_xy))
                        self.assign_gas(int(chosen.tag), g_tag, nearest_th_tag)
                        reassigned += 1
                        continue
                    mineral_assigned = [
                        worker_by_tag[wt]
                        for wt in self.worker_to_mineral
                        if wt in worker_by_tag
                    ]
                    if len(mineral_assigned) <= config.keep_min_mineral_workers:
                        break
                    # Avoid yanking a worker currently carrying minerals back to townhall.
                    idle_handed = [
                        w
                        for w in mineral_assigned
                        if not getattr(w, "is_carrying_resource", False)
                        and not getattr(w, "is_carrying_minerals", False)
                    ]
                    pool = idle_handed or mineral_assigned
                    chosen = min(pool, key=lambda w: dist_sq(xy(w), g_xy))
                    self.assign_gas(int(chosen.tag), g_tag, nearest_th_tag)
                    reassigned += 1

        # Assign all remaining unassigned workers to best mineral patches.
        for w in workers:
            w_tag = int(w.tag)
            if w_tag in self.worker_to_mineral or w_tag in self.worker_to_gas:
                continue
            pick = self._pick_mineral_patch(w, usable_ths, minerals, local_by_th, config)
            if pick is not None:
                m_tag, th_tag = pick
                self.assign_mineral(w_tag, m_tag, th_tag if th_tag != -1 else None)
                reassigned += 1

        # Periodically rebalance over-saturated patches to under-saturated patches/bases.
        if force_rebalance:
            max_per = config.max_workers_per_patch
            under_slots: list[tuple[int, int, float, int]] = []
            for th in usable_ths:
                th_tag = int(th.tag)
                th_xy = xy(th)
                for mf in local_by_th.get(th_tag, ()):
                    m_tag = int(mf.tag)
                    cnt = len(self.mineral_to_workers.get(m_tag, set()))
                    if cnt < max_per:
                        under_slots.append((cnt, m_tag, dist_sq(xy(mf), th_xy), th_tag))
            under_slots.sort(key=lambda s: (s[0], s[2]))

            if under_slots:
                slot_idx = 0
                for m_tag, w_tags in list(self.mineral_to_workers.items()):
                    if len(w_tags) <= max_per:
                        continue
                    extras = [
                        worker_by_tag[wt]
                        for wt in sorted(w_tags)
                        if wt in worker_by_tag
                        and not getattr(worker_by_tag[wt], "is_carrying_resource", False)
                        and not getattr(worker_by_tag[wt], "is_carrying_minerals", False)
                    ]
                    if not extras:
                        continue
                    need_move = len(w_tags) - max_per
                    for w in extras[:need_move]:
                        if slot_idx >= len(under_slots):
                            break
                        _, dst_m_tag, _, dst_th_tag = under_slots[slot_idx]
                        if dst_m_tag != m_tag and dst_th_tag in usable_th_tags:
                            self.assign_mineral(int(w.tag), dst_m_tag, dst_th_tag)
                            reassigned += 1
                            slot_idx += 1

        return reassigned


__all__ = ["ResourceAssigner", "effective_workers_per_gas"]
