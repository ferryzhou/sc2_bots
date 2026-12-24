"""Opt-in structured JSONL telemetry logger for offline 5-pillar evaluation.

Completely inactive (zero disk I/O, negligible overhead) unless the environment
variable `ARCHON_TELEMETRY_DIR` is set — keeping live AI Arena ladder runs clean.
"""

import json
import os
import time
from pathlib import Path

from bot.types import EnemyRead, MacroSnapshot, OpponentAssessment, Plan


class TelemetryLogger:
    """Periodic + event-driven JSONL recorder for Intel, Assessment, Plan, and Execution."""

    def __init__(self, interval_s: float = 10.0) -> None:
        self._dir = os.environ.get("ARCHON_TELEMETRY_DIR", "").strip()
        self._interval_s = interval_s
        self._last_log_t = -999.0
        self._last_posture = ""
        self._fh = None

    @property
    def enabled(self) -> bool:
        return bool(self._dir)

    def _ensure_open(self, bot) -> None:
        if self._fh is not None or not self._dir:
            return
        out_dir = Path(self._dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        opp_race = getattr(getattr(bot, "enemy_race", None), "name", "Unknown")
        ts = time.strftime("%Y%m%d_%H%M%S")
        path = out_dir / f"archon_telemetry_{opp_race}_{ts}.jsonl"
        self._fh = path.open("a", encoding="utf-8")

    def maybe_log(
        self,
        bot,
        snap: MacroSnapshot,
        intel: EnemyRead,
        assessment: OpponentAssessment,
        plan: Plan,
    ) -> None:
        if not self._dir:
            return
        posture_changed = plan.posture.value != self._last_posture
        if not posture_changed and (snap.time - self._last_log_t) < self._interval_s:
            return
        self._ensure_open(bot)
        if self._fh is None:
            return

        self._last_log_t = snap.time
        self._last_posture = plan.posture.value
        record = {
            "t": round(snap.time, 1),
            "snap": {
                "m": snap.minerals,
                "g": snap.vespene,
                "w": snap.workers,
                "bases": snap.bases,
                "pending_bases": snap.pending_bases,
                "gates": snap.gateways,
                "robos": snap.robos,
                "sgs": snap.stargates,
                "forges": snap.forges,
                "fleet_beacons": snap.fleet_beacons,
                "has_cyber": snap.has_cyber,
                "has_twilight": snap.has_twilight,
                "has_robo_bay": snap.has_robo_bay,
                "has_templar": snap.has_templar,
                "opening_complete": snap.opening_complete,
                "supply": f"{snap.supply_used}/{snap.supply_cap}",
                "army_val": round(snap.army_value, 1),
                "army_sup": round(snap.army_supply, 1),
            },
            "intel": {
                "race": intel.race,
                "seen_bases": intel.seen_bases,
                "enemy_army_val": round(intel.enemy_army_value, 1),
                "remembered_army_val": round(intel.remembered_army_value, 1),
                "remembered_air_val": round(intel.remembered_air_value, 1),
                "home_threat": round(intel.home_threat_value, 1),
                "lethal": intel.lethal_home_threat,
                "flags": {
                    "early_aggro": intel.seen_early_aggression,
                    "air_combat": intel.seen_air_combat,
                    "mass_air": intel.seen_mass_air,
                    "cloak": intel.seen_cloak_or_burrow,
                    "siege": intel.seen_siege_tanks,
                    "bio": intel.seen_bio,
                    "mech": intel.seen_mech,
                    "splash": intel.seen_splash,
                    "ling_flood": intel.seen_ling_flood,
                    "one_base_allin": intel.seen_one_base_allin,
                    "mass_roach": intel.seen_mass_roach,
                    "tempest": intel.seen_tempest,
                    "capital_air": intel.seen_capital_air,
                    "lurker": intel.seen_lurker,
                    "broodlord": intel.seen_greater_spire_or_broodlord,
                },
                "threat": {
                    "lg": round(intel.threat.light_ground, 2),
                    "ag": round(intel.threat.armored_ground, 2),
                    "la": round(intel.threat.light_air, 2),
                    "aa": round(intel.threat.armored_air, 2),
                    "siege": round(intel.threat.long_range_siege, 2),
                },
            },
            "assessment": {
                "archetype": assessment.archetype,
                "cheese_prob": assessment.cheese_prob,
                "est_bases": assessment.est_bases,
                "est_workers": assessment.est_workers,
                "est_army_val": assessment.est_army_value,
                "confidence": assessment.confidence,
                "weaknesses": list(assessment.weaknesses),
            },
            "plan": {
                "id": plan.plan_id,
                "win_prob": plan.win_prob_estimate,
                "posture": plan.posture.value,
                "target_bases": plan.target_bases,
                "allow_expand": plan.allow_expand,
                "target_gates": plan.target_gateways,
                "target_robos": plan.target_robos,
                "target_sgs": plan.target_stargates,
                "upgrades": [u.name for u in plan.upgrades],
                "comp": {u.name: round(w, 2) for u, w in plan.composition.items()},
            },
        }
        self._fh.write(json.dumps(record) + "\n")
        self._fh.flush()

    def close(self) -> None:
        if self._fh is not None:
            self._fh.close()
            self._fh = None
