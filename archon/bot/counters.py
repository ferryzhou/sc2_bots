"""Data-driven Protoss counter matrix for generic threat-vector adaptation.

Replaces brittle per-opponent boolean if/elif chains with a continuous
ThreatProfile x CounterMatrix blend so mixed or unseen enemy compositions
(e.g. Roach+Ling+Hydra, Phoenix+Immortal, Stalker+Tempest) automatically
produce balanced, regression-free unit weights.
"""

from sc2.ids.unit_typeid import UnitTypeId as UnitID

from bot.types import EnemyRead, MacroSnapshot, ThreatProfile

# Per-unit effectiveness score against each orthogonal threat bucket.
# Positive = strong counter; negative = countered by that threat (avoid building).
COUNTER_MATRIX: dict[UnitID, dict[str, float]] = {
    UnitID.ZEALOT: {
        "light_ground": 0.75,
        "armored_ground": 0.20,
        "light_air": -0.70,
        "armored_air": -0.80,
        "long_range_siege": -0.15,
    },
    UnitID.STALKER: {
        "light_ground": 0.25,
        "armored_ground": 0.45,
        "light_air": 0.85,
        "armored_air": 0.85,
        "long_range_siege": 0.55,
    },
    UnitID.IMMORTAL: {
        "light_ground": 0.15,
        "armored_ground": 1.25,
        "light_air": -0.70,
        "armored_air": -0.80,
        "long_range_siege": 0.25,
    },
    UnitID.COLOSSUS: {
        "light_ground": 1.20,
        "armored_ground": 0.15,
        "light_air": -0.60,
        "armored_air": -1.00,
        "long_range_siege": -0.65,
    },
    UnitID.HIGHTEMPLAR: {  # Auto-morphed into Archons (splash vs bio/light + anti-air)
        "light_ground": 1.05,
        "armored_ground": 0.45,
        "light_air": 0.80,
        "armored_air": 0.30,
        "long_range_siege": 0.10,
    },
    UnitID.PHOENIX: {
        "light_ground": -0.30,
        "armored_ground": -0.50,
        "light_air": 1.35,
        "armored_air": 0.20,
        "long_range_siege": 0.15,
    },
    UnitID.VOIDRAY: {
        "light_ground": 0.00,
        "armored_ground": 0.30,
        "light_air": 0.30,
        "armored_air": 1.25,
        "long_range_siege": 0.50,
    },
}


def threat_signal(threat: ThreatProfile) -> float:
    return (
        threat.light_ground
        + threat.armored_ground
        + threat.light_air
        + threat.armored_air
        + threat.long_range_siege
    )


def score_unit_vs_threat(unit_id: UnitID, threat: ThreatProfile) -> float:
    row = COUNTER_MATRIX.get(unit_id)
    if not row:
        return 0.0
    return (
        row["light_ground"] * threat.light_ground
        + row["armored_ground"] * threat.armored_ground
        + row["light_air"] * threat.light_air
        + row["armored_air"] * threat.armored_air
        + row["long_range_siege"] * threat.long_range_siege
    )


UNIT_PRIORITY_ORDER: tuple[UnitID, ...] = (
    UnitID.COLOSSUS,
    UnitID.IMMORTAL,
    UnitID.TEMPEST,
    UnitID.CARRIER,
    UnitID.PHOENIX,
    UnitID.VOIDRAY,
    UnitID.STALKER,
    UnitID.ZEALOT,
    UnitID.HIGHTEMPLAR,
)


def _priority_key(u: UnitID) -> int:
    try:
        return UNIT_PRIORITY_ORDER.index(u)
    except ValueError:
        return len(UNIT_PRIORITY_ORDER)


def blend_counter_weights(
    base_weights: dict[UnitID, float],
    threat: ThreatProfile,
    snap: MacroSnapshot,
    intel: EnemyRead,
    *,
    want_robo_bay: bool,
    allow_ht: bool = True,
    blend_strength: float = 0.45,
) -> dict[UnitID, float]:
    """Smoothly blend base composition weights with ThreatProfile x COUNTER_MATRIX.

    Respects unlocked tech (RoboBay for Colossus, TemplarArchive for HighTemplar/Archon,
    Stargate for Phoenix/VoidRay) and outputs keys in deterministic priority order (L022).
    """
    if threat_signal(threat) <= 0.05:
        return {u: base_weights[u] for u in sorted(base_weights.keys(), key=_priority_key)}

    candidates = set(base_weights.keys()) | {UnitID.ZEALOT, UnitID.STALKER, UnitID.IMMORTAL}
    if want_robo_bay and snap.has_robo_bay:
        candidates.add(UnitID.COLOSSUS)
    if allow_ht and snap.has_templar:
        candidates.add(UnitID.HIGHTEMPLAR)
    else:
        candidates.discard(UnitID.HIGHTEMPLAR)
    if snap.stargates > 0:
        terran_pure_bio_support = (
            intel.race == "Terran"
            and intel.seen_bio
            and not intel.seen_mass_air
            and threat.armored_air < 0.20
            and threat.light_air < 0.15
        )
        if not terran_pure_bio_support:
            candidates.add(UnitID.VOIDRAY)
            if threat.light_air >= 0.15:
                candidates.add(UnitID.PHOENIX)

    raw_scores: dict[UnitID, float] = {}
    for u in sorted(candidates, key=_priority_key):
        s = score_unit_vs_threat(u, threat)
        if s > 0.05:
            raw_scores[u] = s

    if not raw_scores:
        return {u: base_weights[u] for u in sorted(base_weights.keys(), key=_priority_key)}

    score_sum = sum(raw_scores.values()) or 1.0
    counter_dist = {u: s / score_sum for u, s in raw_scores.items()}

    base_sum = sum(base_weights.values()) or 1.0
    base_dist = {u: w / base_sum for u, w in base_weights.items()}

    merged: dict[UnitID, float] = {}
    for u in sorted(set(base_dist.keys()) | set(counter_dist.keys()), key=_priority_key):
        if u == UnitID.HIGHTEMPLAR and not allow_ht:
            continue
        b = base_dist.get(u, 0.0)
        c = counter_dist.get(u, 0.0)
        val = (1.0 - blend_strength) * b + blend_strength * c
        # Strongly suppress units that have a negative counter score (e.g. Colossus vs Armored Air/Tempest)
        if score_unit_vs_threat(u, threat) < -0.20:
            val *= 0.25
        if val > 0.01:
            merged[u] = val

    return merged or {u: base_weights[u] for u in sorted(base_weights.keys(), key=_priority_key)}
