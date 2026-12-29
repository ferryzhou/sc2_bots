"""Pillar 5: Pure, side-effect-free Battle Outcome Estimator.

Estimates win probability and expected trade ratio for any local engagement using:
  1. Effective combat value (minerals + 1.25 * vespene for tech weighting)
  2. Counter-matrix matchup multiplier (e.g., Colossi/Archons vs Light, Immortals vs Armored,
     Phoenixes vs Light Air, VoidRays vs Armored Air)
  3. Tactical modifiers: Shield Batteries, entrenched Siege Zones, army cohesion, upgrades.

Independently calibrated & verified offline against real historical battles extracted
from `.SC2Replay` files via `archon/eval/evaluate_replays.py`.
"""

import math
from collections.abc import Mapping

from bot.types import BattleAction, BattleEstimate

# Approximate (minerals, vespene) combat values keyed by lowercase unit type name
# so this module works identically on live python-sc2 UnitTypeId AND offline sc2reader replays.
UNIT_VALUE_BY_NAME: dict[str, tuple[int, int]] = {
    # Protoss
    "zealot": (100, 0),
    "stalker": (125, 50),
    "adept": (100, 25),
    "sentry": (50, 100),
    "immortal": (275, 100),
    "colossus": (300, 200),
    "archon": (100, 300),
    "hightemplar": (50, 150),
    "darktemplar": (125, 125),
    "phoenix": (150, 100),
    "voidray": (250, 150),
    "oracle": (150, 150),
    "tempest": (250, 175),
    "carrier": (350, 250),
    "disruptor": (150, 150),
    # Terran
    "marine": (50, 0),
    "marauder": (100, 25),
    "reaper": (50, 50),
    "ghost": (150, 125),
    "hellion": (100, 0),
    "hellbat": (100, 0),
    "widowmine": (75, 25),
    "cyclone": (125, 50),
    "siegetank": (150, 125),
    "siegetanksieged": (200, 160),
    "thor": (300, 200),
    "vikingfighter": (150, 75),
    "medivac": (100, 100),
    "liberator": (150, 125),
    "liberatorag": (195, 160),
    "banshee": (150, 100),
    "raven": (100, 150),
    "battlecruiser": (400, 300),
    # Zerg
    "zergling": (25, 0),
    "baneling": (50, 25),
    "roach": (75, 25),
    "ravager": (100, 100),
    "hydralisk": (100, 50),
    "lurker": (150, 150),
    "lurkermp": (150, 150),
    "lurkermpburrowed": (195, 185),
    "queen": (150, 0),
    "mutalisk": (100, 100),
    "corruptor": (150, 100),
    "broodlord": (300, 250),
    "ultralisk": (275, 200),
    "infestor": (100, 150),
    "swarmhostmp": (100, 75),
    "viper": (100, 200),
    "locustmp": (30, 0),
    # Static Defense (L082: prevent suiciding into 15-Cannon / Bunker / PF / Spine fortresses)
    "photoncannon": (150, 0),
    "shieldbattery": (100, 50),
    "bunker": (250, 0),
    "planetaryfortress": (400, 150),
    "spinecrawler": (150, 0),
    "sporecrawler": (75, 0),
    "missileturret": (100, 0),
}

_LIGHT_GROUND = {"marine", "zergling", "baneling", "hydralisk", "zealot", "adept", "reaper", "hellion", "hellbat", "locustmp"}
_ARMORED_GROUND = {"marauder", "roach", "ravager", "stalker", "immortal", "siegetank", "siegetanksieged", "thor", "ultralisk", "lurker", "lurkermp", "lurkermpburrowed", "photoncannon", "bunker", "planetaryfortress", "spinecrawler"}
_LIGHT_AIR = {"banshee", "mutalisk", "phoenix", "oracle", "interceptor"}
_ARMORED_AIR = {"voidray", "corruptor", "battlecruiser", "carrier", "tempest", "broodlord", "vikingfighter", "liberator", "liberatorag"}
_ANTI_AIR = {"stalker", "archon", "phoenix", "voidray", "tempest", "carrier", "marine", "vikingfighter", "thor", "cyclone", "hydralisk", "queen", "mutalisk", "corruptor", "photoncannon", "bunker", "sporecrawler", "missileturret"}
_SPLASH_VS_LIGHT = {"colossus", "archon", "baneling", "siegetank", "siegetanksieged", "hellbat", "hellion", "lurker", "lurkermp", "planetaryfortress"}
_ANTI_ARMOR = {"immortal", "marauder", "voidray", "siegetank", "siegetanksieged", "stalker", "tempest"}


def _unit_power(name: str) -> float:
    m, g = UNIT_VALUE_BY_NAME.get(name.lower(), (75, 25))
    return float(m) + 1.25 * float(g)


def _army_power_and_profile(counts: Mapping[str, int]) -> tuple[float, float, float, float, float]:
    """Return (total_power, light_g_share, armor_g_share, air_share, aa_share)."""
    total = lg = ag = air = aa = 0.0
    for raw_name, cnt in counts.items():
        if cnt <= 0:
            continue
        name = raw_name.lower()
        p = _unit_power(name) * cnt
        total += p
        if name in _LIGHT_GROUND:
            lg += p
        if name in _ARMORED_GROUND:
            ag += p
        if name in _LIGHT_AIR or name in _ARMORED_AIR:
            air += p
        if name in _ANTI_AIR:
            aa += p
    if total <= 0.0:
        return 0.0, 0.0, 0.0, 0.0, 0.0
    return total, lg / total, ag / total, air / total, aa / total


def _matchup_multiplier(counts: Mapping[str, int], opp_lg: float, opp_ag: float, opp_air: float) -> float:
    """Compute counter-synergy multiplier (~0.65..1.45) against opponent's composition profile."""
    total = sum(_unit_power(k) * v for k, v in counts.items() if v > 0)
    if total <= 0.0:
        return 1.0
    splash_share = sum(_unit_power(k) * v for k, v in counts.items() if v > 0 and k.lower() in _SPLASH_VS_LIGHT) / total
    anti_armor_share = sum(_unit_power(k) * v for k, v in counts.items() if v > 0 and k.lower() in _ANTI_ARMOR) / total
    aa_share = sum(_unit_power(k) * v for k, v in counts.items() if v > 0 and k.lower() in _ANTI_AIR) / total

    mult = 1.0
    mult += 0.35 * splash_share * opp_lg
    mult += 0.28 * anti_armor_share * opp_ag
    # L100: Medivac + Bio (Marine/Marauder) healing synergy
    medivacs = sum(v for k, v in counts.items() if k.lower() == "medivac" and v > 0)
    bio_cnt = sum(v for k, v in counts.items() if k.lower() in ("marine", "marauder") and v > 0)
    if medivacs > 0 and bio_cnt >= 4:
        mult += min(0.18, 0.045 * medivacs)
    if opp_air >= 0.30 and aa_share < opp_air * 0.70:
        # Severe penalty if unable to shoot enemy air
        mult *= max(0.45, 0.55 + 0.60 * (aa_share / max(0.01, opp_air)))
    return max(0.45, min(1.45, mult))


def estimate_battle(
    our_counts: Mapping[str, int],
    enemy_counts: Mapping[str, int],
    *,
    in_siege_zone: bool = False,
    near_shield_batteries: int = 0,
    cohesion: float = 1.0,
    our_upgrade_adv: int = 0,
) -> BattleEstimate:
    """Estimate win probability, expected trade ratio, and recommended BattleAction."""
    our_raw, our_lg, our_ag, our_air, _ = _army_power_and_profile(our_counts)
    enemy_raw, en_lg, en_ag, en_air, _ = _army_power_and_profile(enemy_counts)

    if our_raw <= 0.0 and enemy_raw <= 0.0:
        return BattleEstimate(0.5, 1.0, BattleAction.STAGE, 0.0, 0.0, "no_combat_units")
    if enemy_raw <= 0.0:
        return BattleEstimate(0.99, 5.0, BattleAction.ENGAGE, our_raw, 0.0, "uncontested")
    if our_raw <= 0.0:
        return BattleEstimate(0.01, 0.0, BattleAction.RETREAT, 0.0, enemy_raw, "no_friendly_army")

    our_mult = _matchup_multiplier(our_counts, en_lg, en_ag, en_air)
    enemy_mult = _matchup_multiplier(enemy_counts, our_lg, our_ag, our_air)

    # Tactical modifiers: Lanchester concentration (cohesion), upgrades, batteries, siege zones
    cohesion_mod = max(0.60, min(1.0, 0.55 + 0.45 * cohesion))
    upgrade_mod = 1.0 + 0.07 * max(-3, min(3, our_upgrade_adv))
    battery_bonus = 220.0 * min(3, max(0, near_shield_batteries))
    siege_breakers = sum(
        _unit_power(k) * v
        for k, v in our_counts.items()
        if v > 0 and k.lower() in {"tempest", "colossus", "immortal", "disruptor", "carrier"}
    )
    has_siege_breakers = our_raw > 0 and (siege_breakers / our_raw) >= 0.20
    siege_penalty = (0.80 if has_siege_breakers else 0.68) if in_siege_zone else 1.0

    our_eff = (our_raw * our_mult * cohesion_mod * upgrade_mod * siege_penalty) + battery_bonus
    enemy_eff = enemy_raw * enemy_mult

    # Lanchester log-ratio -> calibrated win probability (L100: slope=1.5 cuts overconfident Brier errors)
    ratio = our_eff / max(1.0, enemy_eff)
    log_adv = math.log(max(0.05, ratio))
    win_prob = 1.0 / (1.0 + math.exp(-1.5 * log_adv))
    expected_trade = round(min(5.0, ratio ** 1.35), 2)

    if win_prob >= 0.58:
        action = BattleAction.ENGAGE
        reason = "favorable_trade"
    elif win_prob >= 0.42:
        action = BattleAction.STAGE if (in_siege_zone or cohesion < 0.80) else BattleAction.KITE
        reason = "even_fight_need_advantage"
    else:
        action = BattleAction.RETREAT
        reason = "unfavorable_fight"

    return BattleEstimate(
        win_prob=round(win_prob, 3),
        expected_trade_ratio=expected_trade,
        action=action,
        our_power=round(our_eff, 1),
        enemy_power=round(enemy_eff, 1),
        reason=reason,
    )


FREE_SUMMONS: frozenset[str] = frozenset({
    "locustmp",
    "locustmpflying",
    "interceptor",
    "autoturret",
    "broodling",
})
