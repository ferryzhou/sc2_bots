"""Pillar 2: Pure, side-effect-free Opponent Assessment & Prediction.

Separates raw perception (`EnemyRead` from `intel.py`) from higher-level inference
(`OpponentAssessment`: estimated economy, hidden army, archetype, cheese probability,
predicted next actions, and exploitable weaknesses).

Because this module has zero SC2 runtime side effects, it can be evaluated offline
against partial-visibility replay logs and calibrated against replay ground truth.
"""

from bot.types import EnemyRead, OpponentAssessment


def assess_opponent(intel: EnemyRead, game_time: float) -> OpponentAssessment:
    """Infer hidden opponent state, archetype, weaknesses, and next actions from Intel."""
    t = max(0.0, float(game_time))

    # 1. Archetype & cheese probability
    cheese_prob = 0.05
    if intel.seen_ling_flood:
        archetype = "ling_flood"
        cheese_prob = 0.92
    elif intel.seen_one_base_allin and t < 360.0:
        archetype = "one_base_allin"
        cheese_prob = 0.85
    elif intel.seen_greater_spire_or_broodlord:
        archetype = "lategame_air_siege"
        cheese_prob = 0.05
    elif intel.seen_mass_air or intel.seen_tempest or intel.threat.air_share >= 0.35:
        archetype = "air_commit"
        cheese_prob = 0.35 if t < 360.0 else 0.10
    elif intel.seen_mass_roach:
        archetype = "mass_roach"
        cheese_prob = 0.25 if t < 330.0 else 0.10
    elif intel.seen_early_aggression and t < 300.0:
        archetype = "early_pressure"
        cheese_prob = 0.65
    else:
        archetype = "macro_standard"
        cheese_prob = 0.10 if t < 270.0 else 0.05

    # 2. Hidden economy estimation (blend scouted bases with time-based prior)
    time_base_prior = 1 if t < 150.0 else (2 if t < 330.0 else (3 if t < 540.0 else min(6, 3 + int((t - 420.0) // 180.0))))
    if archetype in ("ling_flood", "one_base_allin"):
        est_bases = max(1, intel.seen_bases)
        est_workers = min(28, 13 + int(t / 25.0))
    else:
        est_bases = max(intel.seen_bases, time_base_prior)
        per_base_w = 18 if t < 360.0 else 20
        race_bonus = 4 if intel.race == "Zerg" and t >= 240.0 else 0
        est_workers = min(80, max(12 + int(t / 15.0), est_bases * per_base_w + race_bonus))

    # 3. Hidden army value estimation (floor observed + fog-remembered army with time/archetype prior)
    known_army = max(intel.enemy_army_value, intel.remembered_army_value)
    if archetype in ("ling_flood", "one_base_allin"):
        army_prior = max(0.0, (t - 100.0) * 4.5)
    else:
        army_prior = max(0.0, (t - 180.0) * 4.0)
    est_army_value = max(known_army, min(6000.0, army_prior))

    # Confidence rises when we actively see or recently remembered enemy army or multiple bases
    vis_ratio = min(1.0, known_army / max(200.0, est_army_value))
    confidence = round(min(0.95, 0.25 + 0.50 * vis_ratio + (0.15 if intel.seen_bases >= 2 else 0.0)), 2)

    # 4. Exploitable weaknesses & predicted next actions
    weaknesses: list[str] = []
    next_actions: list[str] = []

    if intel.threat.light_ground >= 0.55:
        weaknesses.append("vulnerable_to_splash")
    if intel.threat.armored_ground >= 0.50 and intel.threat.air_share < 0.20:
        weaknesses.append("vulnerable_to_immortal_or_air")
    if intel.threat.light_air >= 0.25:
        weaknesses.append("vulnerable_to_phoenix")
    if intel.threat.armored_air >= 0.30:
        weaknesses.append("vulnerable_to_voidray_stalker")
    if intel.seen_siege_tanks or intel.threat.long_range_siege >= 0.25:
        weaknesses.append("immobile_siege_line")
    if est_bases >= 3 and intel.enemy_army_value < 400.0 and t < 360.0:
        weaknesses.append("greedy_economy")

    if archetype == "ling_flood":
        next_actions.append("continuous_ling_waves")
    elif archetype == "one_base_allin":
        next_actions.append("committed_allin_hit_before_05:00")
    elif intel.seen_cloak_or_burrow:
        next_actions.append("cloaked_or_burrowed_harass")
    elif archetype == "air_commit":
        next_actions.append("air_harass_and_sky_scaling")
    else:
        next_actions.append("midgame_expand_and_timing")

    return OpponentAssessment(
        est_bases=est_bases,
        est_workers=est_workers,
        est_army_value=round(est_army_value, 1),
        confidence=confidence,
        archetype=archetype,
        cheese_prob=round(cheese_prob, 2),
        weaknesses=tuple(weaknesses),
        predicted_next_actions=tuple(next_actions),
    )
