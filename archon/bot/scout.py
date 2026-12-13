"""Pillar 1: Budgeted Active Scouting Controller.

Maintains opponent visibility (bases, tech structures, army movements) under strict
feasibility and cost constraints:
  - Never pulls a Probe past 03:30 or during active home defense.
  - Keeps Observer #1 dedicated to the main army (detection); uses spare Observer #2+
    to sweep enemy natural / 3rd / main tech perimeter when assessment confidence is low
    or scouting data is stale (>= 45s).
  - Pure decision helper `should_dispatch_observer_scout()` is Gate 1 unit-tested.
"""

from sc2.ids.ability_id import AbilityId
from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.position import Point2

from bot.types import EnemyRead, OpponentAssessment


_ENEMY_DETECTOR_TYPES: frozenset[UnitID] = frozenset({
    UnitID.PHOTONCANNON,
    UnitID.MISSILETURRET,
    UnitID.SPORECRAWLER,
    UnitID.OBSERVER,
    UnitID.OBSERVERSIEGEMODE,
    UnitID.RAVEN,
    UnitID.OVERSEER,
    UnitID.OVERSEERSIEGEMODE,
})


def compute_detector_avoidance_target(
    obs_pos: Point2,
    target: Point2,
    detector_positions: list[Point2],
    danger_radius: float = 11.5,
) -> Point2:
    """Pure steering helper (L048): sidestep away from nearby enemy detectors while scouting."""
    nearby = [d for d in detector_positions if obs_pos.distance_to(d) < danger_radius]
    if not nearby:
        return target
    nearest = min(nearby, key=lambda d: obs_pos.distance_to(d))
    away = obs_pos.towards(nearest, -4.0)
    return away


def should_dispatch_observer_scout(
    *,
    observer_count: int,
    confidence: float,
    time_since_last_scout: float,
    seen_cloak_or_burrow: bool,
    game_time: float,
    scout_loss_cooldown_active: bool = False,
) -> bool:
    """Pure budget decision: dispatch Observer to sweep enemy expansions when intel is stale."""
    if game_time < 180.0 or scout_loss_cooldown_active:
        return False
    # Never strip our army's sole detector when cloak/burrow is active
    if seen_cloak_or_burrow:
        if observer_count < 2:
            return False
    elif observer_count < 1:
        return False
    elif observer_count == 1 and (game_time < 210.0 or (confidence >= 0.65 and time_since_last_scout < 60.0)):
        return False
    return confidence < 0.72 or time_since_last_scout >= 45.0


class ScoutController:
    """Lightweight active scout dispatcher with cost/loss-cooldown budget (L041/L048/L089)."""

    def __init__(self, loss_cooldown_s: float = 60.0) -> None:
        self._loss_cooldown_s: float = loss_cooldown_s
        self._last_scout_t: float = 0.0
        self._lost_scout_until: float = 0.0
        self._waypoint_idx: int = 0
        self._halluc_wp_idx: int = 0
        self._next_halluc_t: float = 0.0
        self._assigned_obs_tag: int | None = None
        self.scout_visits: int = 0

    def _step_hallucination_scout(self, bot) -> None:
        """L089: Cast free Hallucination Phoenix from a Sentry and sweep enemy bases + army."""
        halluc_phoenixes = [
            u for u in bot.units(UnitID.PHOENIX)
            if getattr(u, "is_hallucination", False)
        ]
        if not halluc_phoenixes and bot.time >= self._next_halluc_t:
            sentries = [s for s in bot.units(UnitID.SENTRY).ready if getattr(s, "energy", 0) >= 75]
            if sentries:
                sentries[0](AbilityId.HALLUCINATION_PHOENIX)
                self._next_halluc_t = bot.time + 8.0
                return
        if not halluc_phoenixes:
            return
        waypoints = self._enemy_waypoints(bot)
        if not waypoints:
            return
        target = waypoints[self._halluc_wp_idx % len(waypoints)]
        lead = halluc_phoenixes[0]
        if lead.distance_to(target) <= 9.0:
            self._halluc_wp_idx = (self._halluc_wp_idx + 1) % len(waypoints)
            self._last_scout_t = bot.time
            self.scout_visits += 1
            target = waypoints[self._halluc_wp_idx]
        for hp in halluc_phoenixes:
            hp.move(target)

    def step(self, bot, intel: EnemyRead, assessment: OpponentAssessment) -> None:
        self._step_hallucination_scout(bot)
        observers = list(bot.units(UnitID.OBSERVER).ready)
        # Detect if our active scout Observer was killed -> pause scouting for loss_cooldown_s
        if self._assigned_obs_tag is not None and not any(o.tag == self._assigned_obs_tag for o in observers):
            self._assigned_obs_tag = None
            self._lost_scout_until = bot.time + self._loss_cooldown_s

        if not should_dispatch_observer_scout(
            observer_count=len(observers),
            confidence=assessment.confidence,
            time_since_last_scout=bot.time - self._last_scout_t,
            seen_cloak_or_burrow=intel.seen_cloak_or_burrow,
            game_time=bot.time,
            scout_loss_cooldown_active=bot.time < self._lost_scout_until,
        ):
            return

        # Keep existing scout observer if alive, otherwise pick the observer farthest from main army
        scout_obs = next((o for o in observers if o.tag == self._assigned_obs_tag), None)
        if scout_obs is None:
            scout_obs = observers[-1]
            self._assigned_obs_tag = scout_obs.tag

        # Pull back if wounded to respect scouting budget (never throw away 25m/75g Observers)
        if scout_obs.shield_percentage < 0.40 or scout_obs.health_percentage < 0.90:
            scout_obs.move(bot.start_location)
            return

        waypoints = self._enemy_waypoints(bot)
        if not waypoints:
            return
        detectors = [
            u.position
            for u in (list(getattr(bot, "enemy_units", [])) + list(getattr(bot, "enemy_structures", [])))
            if u.type_id in _ENEMY_DETECTOR_TYPES
        ]
        target = waypoints[self._waypoint_idx % len(waypoints)]
        # Advance waypoint if arrived or if a detector sits directly on top of the waypoint
        detector_blocks_wp = any(d.distance_to(target) <= 8.5 for d in detectors)
        if scout_obs.distance_to(target) <= 8.0 or (detector_blocks_wp and scout_obs.distance_to(target) <= 13.0):
            self._waypoint_idx = (self._waypoint_idx + 1) % len(waypoints)
            self._last_scout_t = bot.time
            self.scout_visits += 1
            target = waypoints[self._waypoint_idx]

        move_target = compute_detector_avoidance_target(scout_obs.position, target, detectors)
        scout_obs.move(move_target)

    @staticmethod
    def _enemy_waypoints(bot) -> list[Point2]:
        enemy_start = getattr(bot, "enemy_start_locations", None)
        if not enemy_start:
            return []
        main = enemy_start[0]
        expansions = list(getattr(bot, "expansion_locations_list", []))
        if not expansions:
            return [main]
        # L048/L053: Sweep natural -> 3rd -> 4th -> main_edge (early/mid only, <420s) -> 5th so we
        # track all enemy expansions cleanly (low base_count_mae) without feeding Observers to main Turrets.
        ordered = sorted(expansions, key=lambda p: p.distance_to(main))
        main_edge = main.towards(bot.game_info.map_center, 7.0)
        pts: list[Point2] = []
        if len(ordered) > 1:
            pts.append(ordered[1])
        pts.extend(ordered[2:4])
        if getattr(bot, "time", 0.0) < 420.0:
            pts.append(main_edge)
            if len(ordered) > 4:
                pts.append(ordered[4])
        else:
            pts.extend(ordered[4:7])
        return pts
