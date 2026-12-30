"""Combat coordinator: decides army objective, siege staging & dispatches each unit to its UnitSkill."""

import math
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

from sc2.ids.unit_typeid import UnitTypeId as UnitID
from sc2.position import Point2

from bot.battle_eval import estimate_battle
from bot.skills.base import can_shoot_target, effective_range
from bot.skills.registry import build_skill_registry
from bot.types import BattleAction, BattleEstimate, EnemyRead, Plan, Posture, SkillContext

ARMY_EXCLUDED = {UnitID.PROBE, UnitID.INTERCEPTOR, UnitID.HIGHTEMPLAR}
NON_COMBAT_ARMY = {UnitID.OBSERVER, UnitID.WARPPRISM, UnitID.WARPPRISMPHASING}
BACKBONE_TYPES = {
    UnitID.COLOSSUS,
    UnitID.IMMORTAL,
    UnitID.ARCHON,
    UnitID.HIGHTEMPLAR,
    UnitID.CARRIER,
    UnitID.TEMPEST,
}
VANGUARD_TYPES = {UnitID.ZEALOT, UnitID.ADEPT, UnitID.STALKER}

# Threat radii for entrenched siege units (range + unit radii)
SIEGE_THREAT_RADIUS: dict[UnitID, float] = {
    UnitID.SIEGETANKSIEGED: 14.5,
    UnitID.LIBERATORAG: 11.0,
}
SIEGE_SAFETY_BUFFER = 2.5
DEFAULT_GROUPING_RADIUS = 11.0
STAGE_COHESION_ENTER = 0.75
STAGE_COHESION_EXIT = 0.82
REINFORCEMENT_JOIN_DIST = 14.0


@dataclass(frozen=True)
class SiegeZone:
    """Active enemy siege threat zone (Sieged Tank or Defender-Mode Liberator)."""

    position: Point2
    radius: float
    unit_type: UnitID


def _point_to_segment_distance(p: Point2, a: Point2, b: Point2) -> float:
    dx = b.x - a.x
    dy = b.y - a.y
    seg_len_sq = dx * dx + dy * dy
    if seg_len_sq < 1e-6:
        return p.distance_to(a)
    t = max(0.0, min(1.0, ((p.x - a.x) * dx + (p.y - a.y) * dy) / seg_len_sq))
    proj = Point2((a.x + t * dx, a.y + t * dy))
    return p.distance_to(proj)


def _step_towards(origin: Point2, dest: Point2, distance: float) -> Point2:
    dx = dest.x - origin.x
    dy = dest.y - origin.y
    mag = math.hypot(dx, dy)
    if mag < 1e-6:
        return origin
    return Point2((origin.x + (dx / mag) * distance, origin.y + (dy / mag) * distance))


def extract_siege_zones(enemies: Iterable) -> list[SiegeZone]:
    """Extract active Siege Tank (sieged) and Liberator (AG) threat zones from enemy units."""
    zones: list[SiegeZone] = []
    for e in enemies:
        radius = SIEGE_THREAT_RADIUS.get(e.type_id)
        if radius is None:
            continue
        if getattr(e, "is_cloaked", False) and not getattr(e, "is_revealed", True):
            continue
        zones.append(SiegeZone(position=e.position, radius=radius, unit_type=e.type_id))
    return zones


def siege_zones_blocking_approach(
    siege_zones: Sequence[SiegeZone],
    army_center: Point2,
    objective: Point2,
    corridor_margin: float = 6.0,
) -> list[SiegeZone]:
    """Return siege zones guarding the approach corridor between army_center and objective."""
    blocking: list[SiegeZone] = []
    for z in siege_zones:
        if _point_to_segment_distance(z.position, army_center, objective) <= z.radius + corridor_margin:
            blocking.append(z)
    return blocking


def compute_army_cohesion(
    units_supply: Sequence[tuple[Point2, float]],
    grouping_radius: float = DEFAULT_GROUPING_RADIUS,
    anchor: Point2 | None = None,
) -> tuple[Point2, float, float]:
    """Compute (main_centroid, cohesion_ratio, total_supply) for a combat army.

    When `anchor` is None, locates the densest supply cluster within `grouping_radius`
    so a few trailing reinforcements do not pull the main centroid into empty space.
    When `anchor` is provided, measures cohesion around `anchor`.
    """
    if not units_supply:
        return (anchor if anchor is not None else Point2((0.0, 0.0)), 0.0, 0.0)

    total_supply = sum(max(0.0, s) for _, s in units_supply)
    if total_supply <= 0.0:
        avg_x = sum(p.x for p, _ in units_supply) / len(units_supply)
        avg_y = sum(p.y for p, _ in units_supply) / len(units_supply)
        return (Point2((avg_x, avg_y)), 1.0, 0.0)

    if anchor is not None:
        center = anchor
    else:
        best_pos = units_supply[0][0]
        best_nearby = -1.0
        for pos_i, _ in units_supply:
            nearby = sum(max(0.0, s_j) for pos_j, s_j in units_supply if pos_i.distance_to(pos_j) <= grouping_radius)
            if nearby > best_nearby:
                best_nearby = nearby
                best_pos = pos_i
        center = best_pos

    grouped = [(p, s) for p, s in units_supply if center.distance_to(p) <= grouping_radius]
    grouped_supply = sum(max(0.0, s) for _, s in grouped)
    if grouped_supply <= 0.0:
        return (center, 0.0, total_supply)

    cx = sum(p.x * max(0.0, s) for p, s in grouped) / grouped_supply
    cy = sum(p.y * max(0.0, s) for p, s in grouped) / grouped_supply
    centroid = Point2((cx, cy))

    # Re-evaluate supply within grouping_radius of the refined centroid when anchor is None
    if anchor is None:
        refined_supply = sum(max(0.0, s) for p, s in units_supply if centroid.distance_to(p) <= grouping_radius)
        cohesion = min(1.0, refined_supply / total_supply)
    else:
        cohesion = min(1.0, grouped_supply / total_supply)

    return (centroid, cohesion, total_supply)


def _is_outside_zones(point: Point2, siege_zones: Sequence[SiegeZone], margin: float) -> bool:
    return all(point.distance_to(z.position) >= z.radius + margin for z in siege_zones)


def _is_pathable(pathable_fn: Callable[[Point2], bool] | None, point: Point2) -> bool:
    if pathable_fn is None:
        return True
    try:
        return bool(pathable_fn(point))
    except (AssertionError, IndexError, ValueError):
        return False


def find_siege_staging_point(
    siege_zones: Sequence[SiegeZone],
    objective: Point2,
    retreat_point: Point2,
    safety_buffer: float = SIEGE_SAFETY_BUFFER,
    pathable_fn: Callable[[Point2], bool] | None = None,
) -> Point2:
    """Compute a safe staging point outside all siege threat zones, stepped back toward retreat_point."""
    if not siege_zones:
        return objective

    # Start from the siege zone closest to our retreat_point (frontmost threat)
    front_zone = min(siege_zones, key=lambda z: z.position.distance_to(retreat_point))
    dist_to_retreat = front_zone.position.distance_to(retreat_point)
    standoff = front_zone.radius + safety_buffer

    if dist_to_retreat <= 0.5:
        return retreat_point

    # Step back from front_zone toward retreat_point; do not overshoot past retreat_point
    if dist_to_retreat <= standoff:
        cand = retreat_point
    else:
        cand = _step_towards(front_zone.position, retreat_point, standoff)

    # Iteratively push candidate outside any overlapping siege zones
    for _ in range(8):
        worst_zone: SiegeZone | None = None
        worst_deficit = 0.0
        for z in siege_zones:
            req = z.radius + safety_buffer
            deficit = req - cand.distance_to(z.position)
            if deficit > worst_deficit:
                worst_deficit = deficit
                worst_zone = z
        if worst_zone is None or worst_deficit <= 1e-3:
            break

        # Blend push direction: away from violating zone + toward retreat_point
        away_dx = cand.x - worst_zone.position.x
        away_dy = cand.y - worst_zone.position.y
        away_mag = math.hypot(away_dx, away_dy)
        ret_dx = retreat_point.x - cand.x
        ret_dy = retreat_point.y - cand.y
        ret_mag = math.hypot(ret_dx, ret_dy)
        if ret_mag < 0.5:
            cand = retreat_point
            break

        if away_mag > 1e-4:
            dir_x = 0.6 * (away_dx / away_mag) + 0.4 * (ret_dx / ret_mag)
            dir_y = 0.6 * (away_dy / away_mag) + 0.4 * (ret_dy / ret_mag)
        else:
            dir_x, dir_y = ret_dx / ret_mag, ret_dy / ret_mag

        dir_mag = math.hypot(dir_x, dir_y)
        if dir_mag < 1e-4:
            cand = retreat_point
            break

        push = worst_deficit + 0.5
        cand = Point2((cand.x + (dir_x / dir_mag) * push, cand.y + (dir_y / dir_mag) * push))

    # If still inside any siege zone after pushing, fall back to retreat_point if it is safer
    if not _is_outside_zones(cand, siege_zones, safety_buffer - 0.1) and _is_outside_zones(
        retreat_point, siege_zones, 0.0
    ):
        cand = retreat_point

    if _is_pathable(pathable_fn, cand):
        return cand

    # Search nearby angular offsets from front_zone for a pathable safe staging point
    base_angle = math.atan2(cand.y - front_zone.position.y, cand.x - front_zone.position.x)
    base_dist = max(standoff, cand.distance_to(front_zone.position))
    for extra_dist in (0.0, 2.5, 5.0):
        r = base_dist + extra_dist
        for deg in (0, 20, -20, 40, -40, 60, -60):
            ang = base_angle + math.radians(deg)
            alt = Point2((front_zone.position.x + r * math.cos(ang), front_zone.position.y + r * math.sin(ang)))
            if _is_outside_zones(alt, siege_zones, safety_buffer * 0.5) and _is_pathable(pathable_fn, alt):
                return alt

    return retreat_point


def should_stage_before_siege(
    *,
    is_attacking: bool,
    home_threat_value: float,
    posture: Posture,
    siege_zones: Sequence[SiegeZone],
    army_supply: float,
    attack_supply: float,
    cohesion: float,
    was_staging: bool = False,
    engaged_in_breach: bool = False,
    min_siege_supply_ratio: float = 0.85,
    cohesion_enter: float = STAGE_COHESION_ENTER,
    cohesion_exit: float = STAGE_COHESION_EXIT,
) -> bool:
    """Decide whether the attacking army should stage outside siege range before committing."""
    # Never delay home defense
    if home_threat_value > 0 or posture == Posture.DEFEND:
        return False
    if not is_attacking or not siege_zones:
        return False

    min_required_supply = max(12.0, attack_supply * min_siege_supply_ratio)
    if army_supply < min_required_supply:
        return True

    # If the main ball is already actively breaching with critical mass, do not abort mid-fight
    # solely because fresh reinforcements just warped in at home.
    if engaged_in_breach and not was_staging:
        return False

    threshold = cohesion_exit if was_staging else cohesion_enter
    return cohesion < threshold


def is_straggling_reinforcement(
    unit_pos: Point2,
    main_centroid: Point2,
    objective: Point2,
    join_distance: float = REINFORCEMENT_JOIN_DIST,
) -> bool:
    """Return True when a combat unit is far behind the main ball during an attack."""
    if unit_pos.distance_to(main_centroid) <= join_distance:
        return False
    return unit_pos.distance_to(objective) > main_centroid.distance_to(objective) + 2.0


def should_regroup_home_defense(
    *,
    posture: Posture,
    combat_supply: float,
    home_threat_value: float,
    has_home_siege: bool,
    enemies_inside_main: bool,
    near_shield_batteries: int,
) -> bool:
    """L038 (MicroMachine): Prevent 1-by-1 trickle into an entrenched siege/ranged contain at our natural.

    While defending with a thin force (<12 supply vs active Siege Zone, or <=4 supply vs heavy >=450
    non-siege pressure without Batteries) and enemies have not breached our main base, group on the
    high-ground ramp choke until we have enough units to break the contain together.
    """
    if posture != Posture.DEFEND or enemies_inside_main:
        return False
    if has_home_siege:
        return combat_supply < 12.0
    if home_threat_value >= 600.0 and combat_supply < 8.0:
        return True
    return home_threat_value >= 450.0 and combat_supply <= 4.0 and near_shield_batteries == 0


def select_base_defense_target(near_base: Sequence, townhall_positions: Sequence[Point2]) -> Point2:
    """L068: Target the highest-threat enemy cluster near our bases instead of the single closest unit.

    Prevents 1 flying Banshee in our main (dist=4) from pulling our entire ground army (Immortals,
    Colossi, Zealots, Stalkers) off a 5-Tank + 20-Marine assault at our natural (dist=14).
    """
    best_e = near_base[0]
    best_score = -1e9
    for e in near_base:
        cluster_val = 0.0
        for other in near_base:
            if e.position.distance_to(other.position) <= 10.0:
                w = 1.0 if getattr(other, "is_flying", False) else 1.6
                cluster_val += w * max(1.0, float(getattr(other, "supply_cost", 1.0) or 1.0))
        min_th_dist = min((e.position.distance_to(th) for th in townhall_positions), default=15.0)
        score = cluster_val - 0.55 * min_th_dist
        if score > best_score:
            best_score = score
            best_e = e
    return best_e.position


def filter_macro_hold_enemies(
    enemies: Sequence,
    *,
    rally: Point2,
    townhall_positions: Sequence[Point2],
    siege_zones: Sequence[SiegeZone],
    base_leash: float = 22.0,
    rally_leash: float = 13.0,
) -> list:
    """L040: During MACRO/HOLD (not attack-committed, not DEFEND), keep our army leashed to our bases/rally.

    Prevents combat skills from chasing distant armies or marching out of our natural into an
    entrenched Siege Tank / Liberator line parked outside our base.
    """
    filtered = []
    for e in enemies:
        ep = e.position
        near_base = any(ep.distance_to(th) <= base_leash for th in townhall_positions)
        near_rally = ep.distance_to(rally) <= rally_leash
        if not (near_base or near_rally):
            continue
        # Do not walk into an entrenched siege zone outside our bases while macroing/holding
        inside_outside_siege = any(
            ep.distance_to(z.position) <= z.radius + 0.5
            and all(z.position.distance_to(th) > 18.0 for th in townhall_positions)
            for z in siege_zones
        )
        if inside_outside_siege and not any(ep.distance_to(th) <= 15.0 for th in townhall_positions):
            continue
        filtered.append(e)
    return filtered


_PROXY_PRIORITY: dict[UnitID, tuple[int, int]] = {
    UnitID.PHOTONCANNON: (0, 4),
    UnitID.BUNKER: (1, 4),
    UnitID.SHIELDBATTERY: (2, 3),
    UnitID.PYLON: (3, 2),
}


def select_proxy_defense_assignments(
    workers: Sequence,
    enemy_structures: Sequence,
    townhall_positions: Sequence[Point2],
    game_time: float,
) -> list[tuple[object, object]]:
    """L095: Pull Probes to snipe warping-in proxy Cannons/Bunkers/Pylons near our bases (<04:00).

    Generic cannon-rush & proxy-bunker defense: never pulls into already-finished Cannon/Bunker fire
    and always leaves at least 8 Probes mining.
    """
    if game_time >= 240.0 or not townhall_positions or len(workers) <= 8:
        return []
    ready_guns = [
        s.position
        for s in enemy_structures
        if s.type_id in (UnitID.PHOTONCANNON, UnitID.BUNKER) and getattr(s, "is_ready", True)
    ]
    targets = [
        s
        for s in enemy_structures
        if s.type_id in _PROXY_PRIORITY
        and not getattr(s, "is_ready", True)
        and any(s.position.distance_to(th) <= 24.0 for th in townhall_positions)
        and not any(s.position.distance_to(g) <= 7.5 for g in ready_guns)
    ]
    if not targets:
        return []
    targets.sort(key=lambda s: (_PROXY_PRIORITY[s.type_id][0], min(s.position.distance_to(th) for th in townhall_positions)))
    max_pull = min(8, len(workers) - 8)
    healthy = [w for w in workers if getattr(w, "health_percentage", 1.0) >= 0.45]
    used_tags: set[int] = set()
    assignments: list[tuple[object, object]] = []
    for tgt in targets:
        need = _PROXY_PRIORITY[tgt.type_id][1]
        cands = sorted(
            (w for w in healthy if getattr(w, "tag", id(w)) not in used_tags),
            key=lambda w: w.position.distance_to(tgt.position),
        )
        for w in cands[:need]:
            if len(assignments) >= max_pull:
                return assignments
            used_tags.add(getattr(w, "tag", id(w)))
            assignments.append((w, tgt))
    return assignments


def find_overextended_vanguard(
    combat_units: Sequence,
    target: Point2,
    enemies: Sequence,
) -> tuple[Point2, Point2, set[int]] | None:
    """L105: Keep fast vanguard (Zealot/Adept/Stalker) synced with slow backbone (Colossus/Immortal/Archon).

    Returns (backbone_centroid, screen_point, overextended_tags) when fast vanguard units are
    sprinting >9 tiles ahead of the main backbone cluster toward `target` (and not locked in melee),
    so the whole army hits simultaneously instead of feeding Zealots 2v9 before Colossi/Immortals arrive.
    """
    backbone = [u for u in combat_units if u.type_id in BACKBONE_TYPES]
    vanguard = [u for u in combat_units if u.type_id in VANGUARD_TYPES]
    if len(vanguard) < 2:
        return None
    if len(backbone) < 2 and not any(u.type_id in (UnitID.COLOSSUS, UnitID.ARCHON) for u in backbone):
        return None

    bb_centroid, _, _ = compute_army_cohesion(
        [(u.position, 4.0) for u in backbone], grouping_radius=16.0
    )
    bb_to_tgt = bb_centroid.distance_to(target)
    if bb_to_tgt < 8.0 or bb_to_tgt > 55.0:
        return None

    screen_pt = bb_centroid.towards(target, 5.0)
    overextended: set[int] = set()
    for u in vanguard:
        if u.position.distance_to(bb_centroid) <= 9.0:
            continue
        if u.position.distance_to(target) >= bb_to_tgt - 5.0:
            continue
        # Never pull a Zealot/vanguard unit that is already locked in close melee
        if any(u.position.distance_to(e.position) <= 3.0 for e in enemies):
            continue
        overextended.add(u.tag)
    if not overextended:
        return None
    return bb_centroid, screen_pt, overextended


def choose_safe_retreat_point(
    rally_point: Point2,
    high_ground_ramp: Point2,
    enemy_units: Sequence,
) -> Point2:
    """L105: Never retreat into a contested natural; fall back to high-ground main ramp if enemies are <=14 tiles from rally."""
    if any(
        getattr(e, "can_attack", True) and e.position.distance_to(rally_point) <= 14.0
        for e in enemy_units
    ):
        return high_ground_ramp
    return rally_point


def select_retreat_volley_target(unit, enemies: Sequence, ready_cd: float) -> object | None:
    """L105: Let ranged units caught inside enemy fire during battle_retreat fire a ready volley before moving back."""
    max_rng = max(float(getattr(unit, "ground_range", 0.0)), float(getattr(unit, "air_range", 0.0)))
    if max_rng < 3.0 or float(getattr(unit, "weapon_cooldown", 0.0)) > ready_cd:
        return None
    cands = []
    for e in enemies:
        if not can_shoot_target(unit, e):
            continue
        dist = unit.position.distance_to(e.position)
        if dist <= effective_range(unit, e) and dist <= effective_range(e, unit) + 2.0:
            cands.append((float(getattr(e, "health", 50.0) + getattr(e, "shield", 0.0)), dist, e))
    if not cands:
        return None
    cands.sort(key=lambda item: (item[0], item[1]))
    return cands[0][2]


ENEMY_RUNBY_TH_TYPES = {
    UnitID.NEXUS,
    UnitID.COMMANDCENTER,
    UnitID.ORBITALCOMMAND,
    UnitID.HATCHERY,
    UnitID.LAIR,
    UnitID.HIVE,
}
WORKER_UNIT_TYPES = {UnitID.PROBE, UnitID.SCV, UnitID.DRONE, UnitID.MULE}


def pick_runby_target(
    enemy_start: Point2 | None,
    expansion_locations: Sequence[Point2],
    enemy_structures: Sequence,
    main_objective: Point2,
    own_townhalls: Sequence[Point2],
    runby_idx: int = 0,
) -> Point2 | None:
    """L108: Pick an undefended outer enemy expansion >=20 tiles from main_objective (never a PlanetaryFortress)."""
    pf_positions = [s.position for s in enemy_structures if s.type_id == UnitID.PLANETARYFORTRESS]

    def _safe_outer(pt: Point2, min_obj_dist: float) -> bool:
        if pt.distance_to(main_objective) < min_obj_dist:
            return False
        if any(pt.distance_to(th) <= 22.0 for th in own_townhalls):
            return False
        if any(pt.distance_to(pf) <= 10.0 for pf in pf_positions):
            return False
        return True

    # 1. Prefer visible non-PF enemy outer bases farthest from enemy main
    visible_ths = [
        s.position
        for s in enemy_structures
        if s.type_id in ENEMY_RUNBY_TH_TYPES and _safe_outer(s.position, 20.0)
    ]
    if visible_ths and enemy_start is not None:
        visible_ths.sort(key=lambda p: p.distance_to(enemy_start), reverse=True)
        return visible_ths[runby_idx % len(visible_ths)]

    # 2. Fallback: rotate across enemy's 3rd / 4th / 5th / natural expansion slots
    if enemy_start is not None and expansion_locations:
        ordered = sorted(expansion_locations, key=lambda p: p.distance_to(enemy_start))
        outer_slots = [ordered[i] for i in (2, 3, 4, 1) if i < len(ordered) and _safe_outer(ordered[i], 18.0)]
        if outer_slots:
            return outer_slots[runby_idx % len(outer_slots)]
    return None


def select_zealot_runby_squad(
    *,
    zealots: Sequence,
    combat_supply: float,
    has_charge: bool,
    posture: Posture,
    home_threat_value: float,
    air_share: float,
    now: float,
    next_runby_t: float,
    raid_target: Point2 | None,
    squad_size: int = 4,
) -> list[int]:
    """L108: Peel 4 healthy Charge Zealots for an outer-base counter-raid when main army is strong & safe."""
    if (
        not has_charge
        or posture == Posture.DEFEND
        or home_threat_value > 0.0
        or combat_supply < 52.0
        or len(zealots) < 8
        or air_share >= 0.55
        or now < next_runby_t
        or raid_target is None
    ):
        return []
    healthy = [z for z in zealots if getattr(z, "health_percentage", 1.0) >= 0.75]
    if len(healthy) < squad_size:
        return []
    healthy.sort(key=lambda z: z.position.distance_to(raid_target))
    return [z.tag for z in healthy[:squad_size]]


def step_zealot_runby(
    runby_zealots: Sequence,
    raid_target: Point2,
    enemy_units: Sequence,
    enemy_structures: Sequence,
) -> None:
    """L108: Sprint runby Zealots straight to outer mineral line and prioritize workers over buildings."""
    visible_ground = [
        e for e in enemy_units if not getattr(e, "is_flying", False) and (not getattr(e, "is_cloaked", False) or getattr(e, "is_revealed", True))
    ]
    workers_at_base = [
        e for e in visible_ground if e.type_id in WORKER_UNIT_TYPES and e.position.distance_to(raid_target) <= 14.0
    ]
    structs_at_base = [
        s for s in enemy_structures
        if s.type_id != UnitID.PLANETARYFORTRESS and s.position.distance_to(raid_target) <= 12.0
    ]
    for z in runby_zealots:
        if z.position.distance_to(raid_target) > 13.0:
            blockers = [e for e in visible_ground if z.position.distance_to(e.position) <= 3.0]
            if blockers:
                z.attack(min(blockers, key=lambda e: z.position.distance_to(e.position)))
            else:
                z.move(raid_target)
            continue
        if workers_at_base:
            tgt = min(workers_at_base, key=lambda e: (z.position.distance_to(e.position), getattr(e, "health", 40.0)))
            z.attack(tgt)
        elif structs_at_base:
            tgt = min(structs_at_base, key=lambda s: (0 if s.type_id in ENEMY_RUNBY_TH_TYPES else 1, z.position.distance_to(s.position)))
            z.attack(tgt)
        else:
            local_ground = [e for e in visible_ground if z.position.distance_to(e.position) <= 9.0]
            if local_ground:
                z.attack(min(local_ground, key=lambda e: z.position.distance_to(e.position)))
            else:
                z.attack(raid_target)


class CombatCoordinator:
    """Routes each unit type cleanly to its isolated UnitSkill."""

    def __init__(self) -> None:
        self._by_unit, self._by_name = build_skill_registry()
        self._attack_committed = False
        self._staging_for_siege = False
        self._battle_retreat_until = 0.0
        self._defend_hold_ramp = False
        self._runby_tags: set[int] = set()
        self._runby_target: Point2 | None = None
        self._runby_expires_at: float = 0.0
        self._next_runby_t: float = 0.0
        self._runby_idx: int = 0
        self._search_idx = 0

    def _step_runby(
        self,
        bot,
        all_army: list,
        plan: Plan,
        intel: EnemyRead,
        objective: Point2,
        now: float,
        enemies_inside_main: bool,
    ) -> set[int]:
        """Manage active Charge-Zealot outer-base runby squad; return active runby unit tags."""
        from sc2.ids.upgrade_id import UpgradeId

        live_tags = {u.tag for u in all_army if u.type_id == UnitID.ZEALOT}
        self._runby_tags &= live_tags

        pf_near_target = bool(
            self._runby_target is not None
            and any(
                s.type_id == UnitID.PLANETARYFORTRESS and s.position.distance_to(self._runby_target) <= 10.0
                for s in bot.enemy_structures
            )
        )
        if (
            self._runby_tags
            and (
                now >= self._runby_expires_at
                or enemies_inside_main
                or (plan.posture == Posture.DEFEND and intel.home_threat_value >= 800.0)
                or pf_near_target
            )
        ):
            self._runby_tags.clear()
            self._runby_target = None

        if not self._runby_tags:
            zealots = [u for u in all_army if u.type_id == UnitID.ZEALOT]
            combat_supply_all = sum(
                float(bot.calculate_supply_cost(u.type_id)) for u in all_army if u.type_id not in NON_COMBAT_ARMY
            )
            has_charge = (
                hasattr(bot, "already_pending_upgrade")
                and bot.already_pending_upgrade(UpgradeId.CHARGE) >= 1.0
            )
            enemy_start = bot.enemy_start_locations[0] if getattr(bot, "enemy_start_locations", None) else None
            raid_tgt = pick_runby_target(
                enemy_start,
                list(getattr(bot, "expansion_locations_list", [])),
                list(bot.enemy_structures),
                objective,
                [th.position for th in bot.townhalls],
                runby_idx=self._runby_idx,
            )
            chosen = select_zealot_runby_squad(
                zealots=zealots,
                combat_supply=combat_supply_all,
                has_charge=has_charge,
                posture=plan.posture,
                home_threat_value=intel.home_threat_value,
                air_share=intel.threat.air_share,
                now=now,
                next_runby_t=self._next_runby_t,
                raid_target=raid_tgt,
            )
            if chosen and raid_tgt is not None:
                self._runby_tags = set(chosen)
                self._runby_target = raid_tgt
                self._runby_expires_at = now + 45.0
                self._next_runby_t = now + 55.0
                self._runby_idx += 1

        if self._runby_tags and self._runby_target is not None:
            runby_zealots = [u for u in all_army if u.tag in self._runby_tags]
            arrived_empty = bool(runby_zealots) and all(
                z.position.distance_to(self._runby_target) <= 9.0 for z in runby_zealots
            ) and not any(
                e.position.distance_to(self._runby_target) <= 13.0 for e in bot.enemy_units
            ) and not any(
                s.position.distance_to(self._runby_target) <= 13.0 for s in bot.enemy_structures
            )
            if arrived_empty:
                self._runby_tags.clear()
                self._runby_target = None
                return set()
            step_zealot_runby(runby_zealots, self._runby_target, bot.enemy_units, bot.enemy_structures)
            return set(self._runby_tags)
        return set()

    def step(self, bot, plan: Plan, intel: EnemyRead) -> None:
        # L095: Early proxy Cannon/Bunker/Pylon Probe defense runs even when all_army is empty
        if getattr(bot, "time", 0.0) < 240.0 and bot.townhalls and bot.enemy_structures:
            proxy_assigns = select_proxy_defense_assignments(
                list(bot.workers),
                list(bot.enemy_structures),
                [th.position for th in bot.townhalls],
                float(getattr(bot, "time", 0.0)),
            )
            for probe, tgt in proxy_assigns:
                probe.attack(tgt)

        all_army = [
            u for u in bot.units
            if u.type_id not in ARMY_EXCLUDED and not getattr(u, "is_hallucination", False)
        ]
        if not all_army:
            return

        # Hysteresis on attack commitment so army doesn't oscillate at threshold
        army_supply = sum(bot.calculate_supply_cost(u.type_id) for u in all_army)
        if plan.posture == Posture.DEFEND:
            self._attack_committed = False
        elif plan.posture == Posture.ATTACK:
            self._attack_committed = True
        elif self._attack_committed and army_supply < max(14, plan.attack_supply * 0.55):
            self._attack_committed = False

        retreat_point = self._rally_point(bot)
        high_ground_ramp = bot.main_base_ramp.top_center.towards(bot.start_location, 3.0)
        safe_retreat = choose_safe_retreat_point(retreat_point, high_ground_ramp, bot.enemy_units)
        objective = self._pick_objective(bot, plan, intel, retreat_point)

        now = float(getattr(bot, "time", 0.0))
        enemies_inside_main = any(
            e.position.distance_to(bot.start_location) <= 14.0 for e in bot.enemy_units
        )
        # L108: Dispatch optional Charge-Zealot outer-base runby squad & isolate from main army cohesion/BattleEval
        active_runby_tags = self._step_runby(bot, all_army, plan, intel, objective, now, enemies_inside_main)
        main_army = [u for u in all_army if u.tag not in active_runby_tags] if active_runby_tags else all_army

        combat_units = [u for u in main_army if u.type_id not in NON_COMBAT_ARMY]
        units_supply = [(u.position, float(bot.calculate_supply_cost(u.type_id))) for u in combat_units]
        main_centroid, cohesion, combat_supply = compute_army_cohesion(units_supply)

        siege_zones = extract_siege_zones(bot.enemy_units)
        blocking_zones = siege_zones_blocking_approach(siege_zones, main_centroid, objective)

        min_siege_supply = max(12.0, plan.attack_supply * 0.85)
        main_ball_supply = combat_supply * cohesion
        in_siege_now = any(
            main_centroid.distance_to(z.position) <= z.radius - 1.5 for z in blocking_zones
        )
        engaged_in_breach = in_siege_now and main_ball_supply >= min_siege_supply * STAGE_COHESION_ENTER

        self._staging_for_siege = should_stage_before_siege(
            is_attacking=self._attack_committed,
            home_threat_value=intel.home_threat_value,
            posture=plan.posture,
            siege_zones=blocking_zones,
            army_supply=combat_supply,
            attack_supply=float(plan.attack_supply),
            cohesion=cohesion,
            was_staging=self._staging_for_siege,
            engaged_in_breach=engaged_in_breach,
        )

        # Pillar 5 v3 (L035/L039/L050/L100/L105): Calibrated Tactical Battle Outcome Estimator with
        # live Shield Batteries & upgrades, safe high-ground retreat, and anti-ping-pong ramp hold.
        if enemies_inside_main or intel.home_threat_value <= 0 or self._attack_committed or combat_supply >= plan.attack_supply:
            self._defend_hold_ramp = False

        _DEFENSIVE_STRUCTS = {
            UnitID.PHOTONCANNON,
            UnitID.SHIELDBATTERY,
            UnitID.BUNKER,
            UnitID.PLANETARYFORTRESS,
            UnitID.SPINECRAWLER,
            UnitID.SPORECRAWLER,
        }
        now = float(getattr(bot, "time", 0.0))
        battle_retreat = now < self._battle_retreat_until and not enemies_inside_main
        if (
            not self._staging_for_siege
            and not enemies_inside_main
            and getattr(bot, "supply_used", 0) < 190
            and (bot.enemy_units or bot.enemy_structures)
        ):
            local_ours = Counter(
                u.type_id.name for u in combat_units if u.position.distance_to(main_centroid) <= 16.0
            )
            local_enemies = Counter(
                e.type_id.name for e in bot.enemy_units if e.position.distance_to(main_centroid) <= 18.0
            )
            for s in bot.enemy_structures:
                if (
                    s.type_id in _DEFENSIVE_STRUCTS
                    and getattr(s, "is_ready", True)
                    and s.position.distance_to(main_centroid) <= 18.0
                ):
                    local_enemies[s.type_id.name] += 1
            if local_ours and local_enemies:
                # L100: Wire live Shield Battery defender's advantage & upgrade delta into BattleEval
                near_bats = sum(
                    1
                    for b in (bot.structures(UnitID.SHIELDBATTERY).ready if hasattr(bot, "structures") else [])
                    if b.position.distance_to(main_centroid) <= 14.0 and getattr(b, "energy", 50.0) >= 20.0
                )
                our_up = max(
                    (getattr(u, "attack_upgrade_level", 0) + getattr(u, "armor_upgrade_level", 0) for u in combat_units),
                    default=0,
                )
                local_e_units = [e for e in bot.enemy_units if e.position.distance_to(main_centroid) <= 18.0]
                en_up = max(
                    (getattr(e, "attack_upgrade_level", 0) + getattr(e, "armor_upgrade_level", 0) for e in local_e_units),
                    default=0,
                )
                est = estimate_battle(
                    local_ours,
                    local_enemies,
                    in_siege_zone=bool(blocking_zones),
                    near_shield_batteries=near_bats,
                    cohesion=cohesion,
                    our_upgrade_adv=our_up - en_up,
                )
                self.last_battle_estimate: BattleEstimate | None = est
                if self._attack_committed:
                    retreat_cutoff = 0.40 if blocking_zones else 0.36
                    if est.win_prob < retreat_cutoff:
                        self._attack_committed = False
                        self._battle_retreat_until = now + 4.0
                        battle_retreat = True
                    elif est.action == BattleAction.STAGE and blocking_zones:
                        self._staging_for_siege = True
                else:
                    # L088/L105: In MACRO or outer-base DEFEND, pull back to high-ground ramp / Batteries
                    # when facing an unwinnable push (p_win < 0.34) outside main, and HOLD ramp with
                    # hysteresis (exit >= 0.42) to stop 4-second ping-pong suicides.
                    closest_e_main = min(
                        (e.position.distance_to(bot.start_location) for e in bot.enemy_units),
                        default=999.0,
                    )
                    if est.win_prob < 0.34 and closest_e_main > 16.0:
                        self._defend_hold_ramp = True
                        self._battle_retreat_until = now + 3.5
                        battle_retreat = True
                    elif self._defend_hold_ramp and est.win_prob >= 0.42:
                        self._defend_hold_ramp = False

        # L038 (MicroMachine) + L105: Defensive anti-trickle / high-ground ramp hold
        home_siege = any(
            bot.townhalls and bot.townhalls.closest_distance_to(z.position) <= 28.0 for z in siege_zones
        )
        ready_batteries = bot.structures(UnitID.SHIELDBATTERY).ready.amount if hasattr(bot, "structures") else 0
        defensive_regroup = should_regroup_home_defense(
            posture=plan.posture,
            combat_supply=combat_supply,
            home_threat_value=intel.home_threat_value,
            has_home_siege=home_siege,
            enemies_inside_main=enemies_inside_main,
            near_shield_batteries=ready_batteries,
        ) or (self._defend_hold_ramp and not enemies_inside_main and plan.posture == Posture.DEFEND)

        if self._staging_for_siege:
            pathable_fn = getattr(bot, "in_pathing_grid", None)
            target = find_siege_staging_point(
                blocking_zones,
                objective,
                safe_retreat,
                pathable_fn=pathable_fn,
            )
            dispatch_posture = Posture.HOLD
        elif battle_retreat:
            target = safe_retreat
            dispatch_posture = Posture.HOLD
        elif defensive_regroup:
            target = high_ground_ramp
            dispatch_posture = Posture.HOLD
        else:
            target = objective
            dispatch_posture = Posture.ATTACK if self._attack_committed else plan.posture

        # Group main-army units by UnitTypeId (active L108 runby Zealots are already dispatched separately)
        by_type = defaultdict(list)
        for u in main_army:
            by_type[u.type_id].append(u)

        enemies = list(bot.enemy_units)
        if bot.townhalls and bot.enemy_structures:
            near_structs = [s for s in bot.enemy_structures if bot.townhalls.closest_distance_to(s) < 28.0]
            if near_structs:
                enemies.extend(near_structs)
        if self._attack_committed and not enemies:
            enemies = list(bot.enemy_structures)

        grid = bot.mediator.get_ground_grid
        air_grid = bot.mediator.get_air_grid
        game_step = float(getattr(getattr(bot, "client", None), "game_step", 4))
        retreat_ready_cd = game_step + 1.5

        anti_trickle_active = (
            self._attack_committed
            and not self._staging_for_siege
            and intel.home_threat_value <= 0
            and plan.posture != Posture.DEFEND
            and len(combat_units) >= 2
        )

        # L105: Sync fast vanguard (Zealot/Adept/Stalker) with slow backbone (Colossus/Immortal/Archon)
        vanguard_pacing = (
            find_overextended_vanguard(combat_units, target, enemies)
            if (not self._staging_for_siege and not defensive_regroup and not battle_retreat and not enemies_inside_main)
            else None
        )

        # L068: Identify flying harassers near our bases so Phoenixes peel off to erase Banshees/Medivacs
        # without pulling Immortals/Colossi/Zealots off the main ground front.
        air_near_base = [
            e for e in enemies
            if e.is_flying and (not e.is_cloaked or e.is_revealed)
            and bot.townhalls and bot.townhalls.closest_distance_to(e) < 26.0
        ]

        for unit_type, group in by_type.items():
            # L068: Peel Phoenixes onto flying base harassers (e.g. Banshees) when main objective is elsewhere
            if unit_type == UnitID.PHOENIX and air_near_base and not self._staging_for_siege:
                far_air = [e for e in air_near_base if e.position.distance_to(target) > 12.0]
                if far_air:
                    air_tgt = min(far_air, key=lambda e: bot.townhalls.closest_distance_to(e)).position
                    skill = self._by_unit.get(unit_type)
                    if skill is not None:
                        skill.execute(
                            SkillContext(
                                bot=bot, units=group, allies=all_army, enemies=air_near_base,
                                target=air_tgt, retreat_point=safe_retreat, posture=Posture.DEFEND,
                                grid=grid, air_grid=air_grid, in_arena=False,
                            )
                        )
                        continue

            # L069/L088/L105: During battle_retreat, move out-of-position units to safe_retreat
            # (firing a ready volley if already caught in enemy range so slow Immortals/Colossi never die
            # for 0 damage), while units already at safe_retreat (<=6 tiles) fight locally via UnitSkill.
            if battle_retreat and unit_type not in NON_COMBAT_ARMY:
                at_safe_group = []
                for u in group:
                    if u.distance_to(safe_retreat) > 6.0:
                        volley_tgt = select_retreat_volley_target(u, enemies, retreat_ready_cd)
                        if volley_tgt is not None:
                            u.attack(volley_tgt)
                        else:
                            u.move(safe_retreat)
                    else:
                        at_safe_group.append(u)
                if not at_safe_group:
                    continue
                group = at_safe_group

            # While staging outside a siege line, pull back any combat unit currently inside siege fire
            if self._staging_for_siege and unit_type not in NON_COMBAT_ARMY:
                active_group = []
                for u in group:
                    if any(u.position.distance_to(z.position) <= z.radius + 0.5 for z in blocking_zones):
                        u.move(target)
                    else:
                        active_group.append(u)
                if not active_group:
                    continue
                group = active_group

            # Anti-trickling rally discipline & L105 vanguard-backbone pacing
            dispatches: list[tuple[list, Point2, str]] = []
            paced_group = []
            normal_group = group
            if vanguard_pacing is not None and unit_type in VANGUARD_TYPES:
                bb_centroid, screen_pt, ov_tags = vanguard_pacing
                paced_group = [u for u in group if u.tag in ov_tags]
                normal_group = [u for u in group if u.tag not in ov_tags]
                if paced_group:
                    dispatches.append((paced_group, screen_pt, "vanguard_pace"))

            if anti_trickle_active and unit_type not in NON_COMBAT_ARMY and normal_group:
                main_group = []
                reinf_group = []
                for u in normal_group:
                    if is_straggling_reinforcement(u.position, main_centroid, target):
                        reinf_group.append(u)
                    else:
                        main_group.append(u)
                if main_group:
                    dispatches.append((main_group, target, "normal"))
                if reinf_group:
                    dispatches.append((reinf_group, main_centroid, "reinf"))
            elif normal_group:
                dispatches.append((normal_group, target, "normal"))

            skill = self._by_unit.get(unit_type)
            for sub_group, sub_target, mode in dispatches:
                if battle_retreat and unit_type not in NON_COMBAT_ARMY:
                    sub_enemies = [
                        e
                        for e in enemies
                        if e.position.distance_to(safe_retreat) <= 10.5
                        or any(e.position.distance_to(u.position) <= 8.0 for u in sub_group)
                    ]
                elif self._staging_for_siege and unit_type not in NON_COMBAT_ARMY:
                    # Only expose enemies outside blocking siege zones that are locally threatening
                    # the staging group, so UnitSkills cleanly move to staging_point when uncontested.
                    sub_enemies = [
                        e
                        for e in enemies
                        if not any(e.position.distance_to(z.position) <= z.radius + 0.5 for z in blocking_zones)
                        and any(e.position.distance_to(u.position) <= 12.0 for u in sub_group)
                    ]
                elif defensive_regroup and unit_type not in NON_COMBAT_ARMY:
                    # Only fight enemies that walk up to our high-ground ramp (<=9.5 range) while regrouping
                    sub_enemies = [
                        e for e in enemies if any(e.position.distance_to(u.position) <= 9.5 for u in sub_group)
                    ]
                elif mode == "vanguard_pace" and vanguard_pacing is not None:
                    bb_centroid = vanguard_pacing[0]
                    sub_enemies = [
                        e
                        for e in enemies
                        if e.position.distance_to(bb_centroid) <= 8.5
                        or any(e.position.distance_to(u.position) <= 5.5 for u in sub_group)
                    ]
                elif mode == "reinf":
                    # Reinforcements rally to main_centroid unless locally ambushed en route.
                    sub_enemies = [
                        e
                        for e in enemies
                        if any(e.position.distance_to(u.position) <= 12.0 for u in sub_group)
                    ]
                elif not self._attack_committed and plan.posture != Posture.DEFEND and unit_type not in NON_COMBAT_ARMY:
                    # L040: Leash MACRO/HOLD army to bases & rally; never suicide into outside siege lines.
                    sub_enemies = filter_macro_hold_enemies(
                        enemies,
                        rally=retreat_point,
                        townhall_positions=[th.position for th in bot.townhalls],
                        siege_zones=siege_zones,
                    )
                else:
                    sub_enemies = enemies

                if skill is not None:
                    ctx = SkillContext(
                        bot=bot,
                        units=sub_group,
                        allies=all_army,
                        enemies=sub_enemies,
                        target=sub_target,
                        retreat_point=safe_retreat,
                        posture=dispatch_posture,
                        grid=grid,
                        air_grid=air_grid,
                        in_arena=False,
                    )
                    skill.execute(ctx)
                else:
                    for u in sub_group:
                        if u.distance_to(sub_target) > 4.0:
                            u.attack(sub_target)

        # Probe evacuation skill when bases are threatened (L106: also catch close mineral-line raiders <=14 tiles)
        probe_skill = self._by_unit.get(UnitID.PROBE)
        base_raided = bool(
            bot.townhalls
            and bot.enemy_units
            and any(bot.townhalls.closest_distance_to(e) <= 14.0 for e in bot.enemy_units)
        )
        if probe_skill is not None and (intel.home_threat_value > 0 or base_raided):
            probe_ctx = SkillContext(
                bot=bot,
                units=list(bot.workers),
                allies=all_army,
                enemies=list(bot.enemy_units),
                target=safe_retreat,
                retreat_point=bot.start_location,
                posture=Posture.DEFEND,
                grid=grid,
                air_grid=air_grid,
                in_arena=False,
            )
            probe_skill.execute(probe_ctx)

    def _rally_point(self, bot) -> Point2:
        if bot.townhalls.amount >= 2:
            nat = bot.mediator.get_own_nat
            if nat:
                return nat.towards(bot.game_info.map_center, 3.5)
        return bot.main_base_ramp.top_center.towards(bot.start_location, 2.5)

    def _pick_objective(self, bot, plan: Plan, intel: EnemyRead, rally: Point2) -> Point2:
        # 1. Defend threatened bases first
        # Generic choke discipline: on 1 base with tiny early army (<4 combat units) in
        # HOLD/DEFEND, hold the ramp/main choke (<=14 range) instead of running down the
        # ramp into a surround (fixes 12-pool / early ling-flood lone-Zealot feed).
        if bot.townhalls and bot.enemy_units:
            combat_count = sum(
                1 for u in bot.units
                if u.type_id not in ARMY_EXCLUDED and u.type_id not in NON_COMBAT_ARMY
            )
            defend_radius = (
                14.0
                if (bot.townhalls.amount == 1 and combat_count < 4 and plan.posture in (Posture.HOLD, Posture.DEFEND))
                else 28.0
            )
            has_ready_obs = any(
                u.type_id == UnitID.OBSERVER and getattr(u, "is_ready", True)
                for u in bot.units
            )
            near_base = [
                e for e in bot.enemy_units
                if (not e.is_cloaked or e.is_revealed or has_ready_obs)
                and bot.townhalls.closest_distance_to(e) < defend_radius
            ]
            if near_base:
                return select_base_defense_target(near_base, [th.position for th in bot.townhalls])
        if bot.townhalls and bot.enemy_structures:
            near_structs = [
                s for s in bot.enemy_structures
                if bot.townhalls.closest_distance_to(s) < 28.0
            ]
            if near_structs:
                return min(near_structs, key=lambda s: bot.townhalls.closest_distance_to(s)).position

        # 2. Hold rally if not committed to attacking
        if not self._attack_committed:
            return rally

        # 3. Attack visible enemy structures or army, else sweep expansions
        if bot.enemy_structures:
            return bot.enemy_structures.closest_to(bot.start_location).position
        if bot.enemy_units:
            visible = [e for e in bot.enemy_units if not e.is_cloaked or e.is_revealed]
            if visible:
                return visible[0].position

        exps = list(bot.expansion_locations_list)
        if exps:
            tgt = exps[self._search_idx % len(exps)]
            if any(u.distance_to(tgt) < 7.0 for u in bot.units if u.type_id != UnitID.PROBE):
                self._search_idx += 1
            return tgt
        return bot.enemy_start_locations[0]
