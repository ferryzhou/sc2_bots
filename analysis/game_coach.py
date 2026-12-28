"""Unified Post-Game SC2 Replay Coach (`analysis/game_coach.py`).

Combines all three pillars of the `analysis/` stack into a single actionable coaching
report (JSON + plain-English summary + optional 3-panel visual scorecard PNG):
  1. `v5` Win-Probability Trajectory, Turning Point (biggest collapse), & Throw Detection
  2. Layer 1 Army Style Coaching (`army_style_eval.py`): tracks Our Style vs Opponent Style
     and flags high-EV composition counter-transition windows
  3. Layer 2 Simultaneous Macro/Tempo Coaching (`multilabel_macro.py`): flags missed
     high-EV `EXPAND` / `HARASS` / `FULL_ATTACK` / `SCOUT` / `UPGRADE` windows,
     unforced gate violations, and stale-intel stretches (`scout_age_sec >= 90s`)

Usage:
    python analysis/game_coach.py path/to/match.SC2Replay \
        --player-name PhoenixBot --out-png /tmp/coach_card.png --out-json /tmp/coach.json
"""

from __future__ import annotations

import argparse
import gzip
import json
import math
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import numpy as np

_ANALYSIS_DIR = str(Path(__file__).resolve().parent)
if _ANALYSIS_DIR not in sys.path:
    sys.path.insert(0, _ANALYSIS_DIR)

import army_style_eval as ase
import combat_model as cm_mod
import fow_macro_policy as fmp
import fow_win_prob as fow
import multilabel_macro as mlm
import replay_features as rf
import win_prob_model as wpm


def _fmt_time(sec: float) -> str:
    s = int(round(sec))
    return f"{s // 60}:{s % 60:02d}"


_HIGH_VALUE_TECH_UNITS = frozenset({
    "Colossus", "Tempest", "VoidRay", "Carrier", "Immortal", "HighTemplar", "Archon", "Disruptor", "Mothership",
    "SiegeTank", "SiegeTankSieged", "Battlecruiser", "Thor", "Liberator", "LiberatorAG", "Banshee", "Raven",
    "BroodLord", "Lurker", "LurkerMP", "LurkerMPBurrowed", "Ultralisk", "Viper", "Infestor", "SwarmHost",
})


def _diagnose_engagement(
    ev: dict[str, Any],
    target_pid: int,
    *,
    t_s: int,
    avg_pos: float,
    zone: str,
    verdict: str,
    our_lost: float,
    opp_lost: float,
    trade_ratio: float,
    our_w: int,
    opp_w: int,
    our_units: Counter[str],
    comp_mismatches: list[dict[str, Any]] | None = None,
) -> tuple[list[str], list[str], dict[str, Any]]:
    """Diagnose concrete replay-backed Win or Loss reasons for a single combat engagement."""
    opp_pid = 3 - target_pid
    pre_t = max(30, t_s - 5)
    try:
        pair = rf.extract_pair_at(ev, pre_t)
        s_own = pair[f"p{target_pid}"]
        s_opp = pair[f"p{opp_pid}"]
    except Exception:
        s_own, s_opp = {}, {}

    our_army = float(s_own.get("army_val", 0.0))
    opp_army = float(s_opp.get("army_val", 0.0))
    our_bank = float(s_own.get("bank", 0.0))
    opp_bank = float(s_opp.get("bank", 0.0))
    sb_frac = float(s_own.get("supply_block_frac", 0.0))
    upg_diff = int(round(float(s_own.get("combat_upgrades", 0.0)) - float(s_opp.get("combat_upgrades", 0.0))))
    opp_air = float(s_opp.get("air_army_val", 0.0))
    our_aa = float(s_own.get("anti_air_val", 0.0))
    opp_cloak = float(s_opp.get("cloak_threat_val", 0.0))
    our_det = float(s_own.get("detector_val", 0.0))
    opp_static = float(s_opp.get("static_def_val", 0.0))
    our_splash = float(s_own.get("splash_val", 0.0)) + float(s_own.get("siege_zone_val", 0.0))
    opp_splash = float(s_opp.get("splash_val", 0.0)) + float(s_opp.get("siege_zone_val", 0.0))

    # Replay Combat Win Predictor v2 (Omniscient + Fog-of-War)
    b_own = cm_mod.extract_role_buckets(ev, target_pid, pre_t) if s_own else None
    b_opp = cm_mod.extract_role_buckets(ev, opp_pid, pre_t) if s_opp else None
    cm_pred = (
        cm_mod.predict_combat_outcome(
            s_own, s_opp, t_start=t_s, avg_pos=avg_pos, zone=zone, b_own=b_own, b_opp=b_opp
        )
        if s_own
        else None
    )
    opp_race = (ev.get("players", {}).get(opp_pid, {}).get("race") or "?")[0].upper()
    fow_pred = None
    if s_own and ev.get("units"):
        sm = fow._scout_memory_at(ev, opp_pid, pre_t)
        sa = mlm.compute_scout_age_sec(ev, target_pid, pre_t)
        fow_pred = cm_mod.predict_combat_fow(
            s_own, t_start=t_s, avg_pos=avg_pos, zone=zone, opp_race=opp_race,
            b_own=b_own, scout_mem=sm, scout_age_sec=sa,
        )

    p_win_fight = cm_pred["p_win_fight"] if cm_pred else None
    p_win_fight_fow = fow_pred["p_win_fight_fow"] if fow_pred else None
    exp_ratio = cm_pred["expected_trade_ratio"] if cm_pred else None
    actual_lt = max(-2.5, min(2.5, math.log((opp_lost + 200.0) / (our_lost + 200.0))))
    exec_resid = round(actual_lt - cm_pred["expected_log_trade"], 3) if cm_pred else None

    combat_grade = "CONTESTED"
    if p_win_fight is not None:
        if verdict in ("DISASTER", "BAD_TRADE") and p_win_fight >= 0.62:
            combat_grade = "MICRO_THROW"
        elif verdict in ("DISASTER", "BAD_TRADE") and p_win_fight <= 0.38:
            combat_grade = "BAD_FIGHT_SELECTION"
        elif verdict == "WON_FIGHT" and p_win_fight <= 0.42:
            combat_grade = "MICRO_OUTPLAY"
        elif verdict == "WON_FIGHT" and p_win_fight >= 0.62:
            combat_grade = "CLEAN_EXECUTION"

    pre_ctx: dict[str, Any] = {
        "our_army_pre": round(our_army, 0),
        "opp_army_pre": round(opp_army, 0),
        "our_bank_pre": round(our_bank, 0),
        "upgrade_diff": upg_diff,
        "p_win_fight": p_win_fight,
        "p_win_fight_fow": p_win_fight_fow,
        "expected_trade_ratio": exp_ratio,
        "execution_residual": exec_resid,
        "combat_grade": combat_grade,
    }

    tags: list[str] = []
    reasons: list[str] = []

    if verdict in ("DISASTER", "BAD_TRADE"):
        if (
            p_win_fight is not None
            and p_win_fight_fow is not None
            and (p_win_fight_fow - p_win_fight) >= 0.20
        ):
            tags.append("BLINDSIDED_UNSCOUTED")
            reasons.append(
                f"Blindsided by unscouted army/tech (FoW looked {p_win_fight_fow * 100:.0f}%, true win prob was {p_win_fight * 100:.0f}%)"
            )
        if combat_grade == "MICRO_THROW" and p_win_fight is not None:
            tags.append("MICRO_THROW")
            reasons.append(
                f"Micro/positioning throw (entered at {p_win_fight * 100:.0f}% pre-fight win prob, traded {trade_ratio:.2f}x)"
            )
        elif combat_grade == "BAD_FIGHT_SELECTION" and p_win_fight is not None:
            tags.append("BAD_FIGHT_SELECTION")
            if zone == "HOME":
                reasons.append(f"Forced home defense at only {p_win_fight * 100:.0f}% pre-fight win prob")
            else:
                reasons.append(f"Bad fight selection (only {p_win_fight * 100:.0f}% pre-fight win prob — should have retreated)")
        # 1. Undefended mineral line raid at home
        if zone == "HOME" and our_w >= 6:
            tags.append("MINERAL_LINE_RAID")
            reasons.append(f"Mineral line raided at home ({our_w} workers lost)")

        # 2. Outnumbered going into the fight
        if opp_army > 0 and our_army < 0.78 * opp_army and (opp_army - our_army) >= 400:
            tags.append("OUTNUMBERED")
            reasons.append(f"Outnumbered going in ({int(our_army)} vs {int(opp_army)} army)")

        # 3. Macro float / unspent bank that should have been units
        if (our_bank >= 1200 and (our_bank - opp_bank) >= 500) or our_bank >= 3000:
            tags.append("MACRO_FLOAT")
            reasons.append(f"Floated {int(our_bank)} unspent bank instead of army")

        # 4. Early/mid supply block delayed army
        if t_s <= 600 and sb_frac >= 0.15:
            tags.append("SUPPLY_BLOCKED")
            reasons.append(f"Army delayed by {sb_frac * 100:.0f}% supply block")

        # 5. Overextended dive into enemy base / static defense
        if zone == "ENEMY":
            tags.append("SUICIDAL_DIVE")
            if opp_static >= 300:
                reasons.append(f"Dove into enemy base & static defense ({int(opp_static)} def val)")
            else:
                reasons.append("Overextended into enemy base / defender's advantage")

        # 6. Cloak without detection
        if opp_cloak >= 200 and our_det <= 0:
            tags.append("NO_DETECTION")
            reasons.append(f"No detection vs enemy cloak ({int(opp_cloak)} cloak val)")

        # 7. Insufficient anti-air
        if opp_air >= 600 and our_aa < 0.45 * opp_air:
            tags.append("NO_ANTI_AIR")
            reasons.append(f"Weak anti-air ({int(our_aa)} AA vs {int(opp_air)} enemy air)")

        # 8. Active Layer-1 comp mismatch near fight
        if comp_mismatches:
            near_cm = [cm for cm in comp_mismatches if abs(int(cm["t"]) - t_s) <= 60]
            if near_cm:
                cm = max(near_cm, key=lambda x: float(x["expected_gain_pp"]))
                tags.append("COMP_MISMATCH")
                reasons.append(
                    f"Comp mismatch: {cm['our_style']} vs {cm['opp_style']} (needed {cm['recommended_style']})"
                )

        # 9. Behind in combat upgrades
        if upg_diff <= -1:
            tags.append("UPGRADE_DEFICIT")
            reasons.append(f"Behind in combat upgrades ({upg_diff:+d})")

        # 10. High-value tech units sniped
        tech_lost = sum(cnt for u, cnt in our_units.items() if u in _HIGH_VALUE_TECH_UNITS)
        if tech_lost >= 2 and trade_ratio < 0.6:
            top_tech = [f"{cnt} {u}" for u, cnt in our_units.most_common() if u in _HIGH_VALUE_TECH_UNITS][:2]
            tags.append("TECH_UNIT_SNIPE")
            reasons.append(f"Lost key tech units ({', '.join(top_tech)}) with poor trade")

        # 11. Micro / bad engagement despite even or larger army
        if (our_army >= 0.90 * opp_army and our_army >= 600 and "MINERAL_LINE_RAID" not in tags) or not reasons:
            tags.append("MICRO_OR_POSITIONING")
            if our_army >= 0.90 * opp_army and our_army >= 600:
                reasons.append(
                    f"Bad engagement / micro (entered {int(our_army)} vs {int(opp_army)} army, traded {trade_ratio:.2f}x)"
                )
            else:
                reasons.append(f"Unfavorable {zone.lower()} trade ({trade_ratio:.2f}x, {int(opp_lost - our_lost):+d} net)")

    elif verdict == "WON_FIGHT":
        if combat_grade == "MICRO_OUTPLAY" and p_win_fight is not None:
            tags.append("MICRO_OUTPLAY")
            reasons.append(
                f"Micro outplay (won {trade_ratio:.2f}x from only {p_win_fight * 100:.0f}% pre-fight win prob)"
            )
        if opp_w >= 6:
            tags.append("WORKER_RAID")
            reasons.append(f"Damaging worker raid ({opp_w} enemy workers killed)")
        if our_army > 1.25 * max(opp_army, 1.0) and (our_army - opp_army) >= 400:
            tags.append("ARMY_ADVANTAGE")
            reasons.append(f"Larger army ({int(our_army)} vs {int(opp_army)})")
        if zone == "HOME" and our_army <= 1.25 * max(opp_army, 1.0):
            tags.append("HOME_DEFENSE")
            reasons.append("Strong home defense / defender's advantage")
        if upg_diff >= 1:
            tags.append("UPGRADE_LEAD")
            reasons.append(f"Combat upgrade lead ({upg_diff:+d})")
        if our_splash >= opp_splash + 400:
            tags.append("SPLASH_OR_SIEGE_EDGE")
            reasons.append(f"Splash / siege advantage ({int(our_splash)} vs {int(opp_splash)})")
        if ("MICRO_OUTPLAY" not in tags and our_army <= 1.15 * max(opp_army, 1.0) and opp_army >= 500) or not reasons:
            tags.append("MICRO_OUTPLAY")
            reasons.append(
                f"Superior engagement / micro ({trade_ratio:.2f}x trade with {int(our_army)} vs {int(opp_army)} army)"
            )
    else:
        tags.append("EVEN_TRADE")
        reasons.append(f"Even {zone.lower()} skirmish (pre-fight army {int(our_army)} vs {int(opp_army)})")

    return tags[:3], reasons[:3], pre_ctx


def summarize_combat_insights(engagements: list[dict[str, Any]]) -> list[str]:
    """Generate 2-3 concise game-level combat insights from diagnosed engagements."""
    if not engagements:
        return ["No major combat engagements (>=350 res) detected."]

    won_f = [e for e in engagements if e["verdict"] == "WON_FIGHT"]
    bad_f = [e for e in engagements if e["verdict"] in ("DISASTER", "BAD_TRADE")]
    tot_our = sum(float(e["our_lost"]) for e in engagements)
    tot_opp = sum(float(e["opp_lost"]) for e in engagements)
    overall_ratio = tot_opp / max(tot_our, 1.0)

    p_vals = [float(e["p_win_fight"]) for e in engagements if e.get("p_win_fight") is not None]
    r_vals = [float(e["execution_residual"]) for e in engagements if e.get("execution_residual") is not None]
    model_str = ""
    if p_vals and r_vals:
        avg_p = float(np.mean(p_vals)) * 100.0
        avg_r = float(np.mean(r_vals))
        model_str = f" | Avg Pre-Fight Win Prob: {avg_p:.0f}%, Micro Residual: {avg_r:+.2f}"

    insights = [
        f"Combat scorecard: {len(won_f)}W / {len(bad_f)}L across {len(engagements)} fights "
        f"(total trade {overall_ratio:.2f}x: lost {int(tot_our)} vs killed {int(tot_opp)} res){model_str}."
    ]

    if bad_f:
        loss_tags = Counter(tag for e in bad_f for tag in e.get("reason_tags", []))
        top_tags = ", ".join(f"{t} ({c}x)" for t, c in loss_tags.most_common(3))
        zones = Counter(e["zone"] for e in bad_f)
        top_zone, top_z_cnt = zones.most_common(1)[0]
        insights.append(
            f"Top loss drivers: {top_tags}. Most bad fights happened at {top_zone} ({top_z_cnt}/{len(bad_f)})."
        )
        worst = min(bad_f, key=lambda e: e["net_trade"])
        insights.append(
            f"Decisive bad fight ({worst['window_str']} [{worst['zone']}], {int(worst['net_trade']):+d} net): "
            f"{worst.get('primary_reason', '')}."
        )
    elif won_f:
        win_tags = Counter(tag for e in won_f for tag in e.get("reason_tags", []))
        top_tags = ", ".join(f"{t} ({c}x)" for t, c in win_tags.most_common(3))
        insights.append(f"Top win drivers: {top_tags}.")

    return insights


def _compute_macro_summary(timeline: list[dict[str, Any]]) -> dict[str, Any]:
    """Summarize full-game macro/economy comparison from timeline snapshots."""
    if not timeline:
        return {
            "peak_workers": 0,
            "opp_peak_workers": 0,
            "peak_income": 0.0,
            "opp_peak_income": 0.0,
            "peak_bases": 0,
            "opp_peak_bases": 0,
            "avg_worker_diff": 0.0,
            "avg_income_diff": 0.0,
            "avg_base_diff": 0.0,
            "avg_army_diff": 0.0,
            "outmacroed": False,
        }
    pw = max(int(r.get("workers", 0)) for r in timeline)
    opw = max(int(r.get("opp_workers", 0)) for r in timeline)
    pi = max(float(r.get("income", 0.0)) for r in timeline)
    opi = max(float(r.get("opp_income", 0.0)) for r in timeline)
    pb = max(int(r.get("bases", 0)) for r in timeline)
    opb = max(int(r.get("opp_bases", 0)) for r in timeline)
    n = float(len(timeline))
    avg_w = sum(float(r.get("workers", 0)) - float(r.get("opp_workers", 0)) for r in timeline) / n
    avg_i = sum(float(r.get("income", 0.0)) - float(r.get("opp_income", 0.0)) for r in timeline) / n
    avg_b = sum(float(r.get("bases", 0)) - float(r.get("opp_bases", 0)) for r in timeline) / n
    avg_a = sum(float(r.get("army_val", 0.0)) - float(r.get("opp_army_val", 0.0)) for r in timeline) / n
    outmacroed = bool(
        opi >= pi * 1.15
        and (avg_i <= -250.0 or avg_b <= -0.5 or opw >= pw + 8)
    )
    return {
        "peak_workers": pw,
        "opp_peak_workers": opw,
        "peak_income": round(pi, 0),
        "opp_peak_income": round(opi, 0),
        "peak_bases": pb,
        "opp_peak_bases": opb,
        "avg_worker_diff": round(avg_w, 1),
        "avg_income_diff": round(avg_i, 0),
        "avg_base_diff": round(avg_b, 2),
        "avg_army_diff": round(avg_a, 0),
        "outmacroed": outmacroed,
    }


def _compute_sustained_peak(
    timeline: list[dict[str, Any]],
    fallback_peak_v5: float,
    fallback_peak_t: int,
) -> tuple[float, int, int, int, float]:
    """Return (sustained_peak_v5, sustained_peak_t, n_ge_65, n_ge_70, peak_after_8m)."""
    if not timeline:
        return fallback_peak_v5, fallback_peak_t, 0, 0, 0.0
    n_ge_65 = sum(1 for r in timeline if float(r.get("v5", 0.0)) >= 0.65)
    n_ge_70 = sum(1 for r in timeline if float(r.get("v5", 0.0)) >= 0.70)
    after_8m = [float(r.get("v5", 0.0)) for r in timeline if int(r.get("t", 0)) >= 480]
    peak_after_8m = max(after_8m) if after_8m else 0.0
    if len(timeline) < 2:
        return fallback_peak_v5, fallback_peak_t, n_ge_65, n_ge_70, peak_after_8m
    best_v = -1.0
    best_t = int(timeline[0]["t"])
    for i in range(len(timeline) - 1):
        sv = min(float(timeline[i]["v5"]), float(timeline[i + 1]["v5"]))
        st = int(timeline[i]["t"])
        if sv > best_v or (abs(sv - best_v) < 1e-12 and st > best_t):
            best_v = sv
            best_t = st
    return best_v, best_t, n_ge_65, n_ge_70, peak_after_8m


def classify_throw(
    ev: dict[str, Any],
    target_pid: int,
    *,
    pairs: dict[int, dict[str, Any]],
    peak_t: int,
    peak_v5: float,
    won: bool | None,
    turning_point: dict[str, Any],
    engagements: list[dict[str, Any]],
    timeline: list[dict[str, Any]] | None = None,
    macro_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Classify a loss into REAL_THROW vs MODEL_BLINDSPOT vs OUTMACROED vs NOT_A_THROW.

    Requires a sustained winning position (or decisive >=85% mid/late army lead) before
    a loss counts as a throw candidate, and never labels SLOW_BLEED_OR_OUTMACROED or
    already-out-macro'd outnumbered fights as REAL_THROW.
    """
    opp_pid = 3 - target_pid
    s_pk = pairs[peak_t][f"p{target_pid}"]
    o_pk = pairs[peak_t][f"p{opp_pid}"]
    b_own_pk = cm_mod.extract_role_buckets(ev, target_pid, peak_t)
    b_opp_pk = cm_mod.extract_role_buckets(ev, opp_pid, peak_t)
    cm_pk = cm_mod.predict_combat_outcome(
        s_pk, o_pk, t_start=peak_t, avg_pos=0.5, zone="MID", b_own=b_own_pk, b_opp=b_opp_pk
    )
    p_fight_pk = float(cm_pk["p_win_fight"]) if cm_pk else 0.5
    paper_tiger = bool(peak_v5 >= 0.65 and p_fight_pk < 0.45)

    if timeline is not None:
        sust_peak_v5, sust_peak_t, _, _, _ = _compute_sustained_peak(timeline, peak_v5, peak_t)
    else:
        sust_peak_v5, sust_peak_t = peak_v5, peak_t

    is_throw_candidate = bool(
        won is False
        and (
            (sust_peak_v5 >= 0.70 and sust_peak_t >= 480)
            or (sust_peak_v5 >= 0.78 and float(s_pk.get("army_val", 0.0)) >= 1200.0)
            or (peak_v5 >= 0.85 and peak_t >= 480 and float(s_pk.get("army_val", 0.0)) >= 2000.0)
        )
    )

    if not is_throw_candidate:
        if won is False and macro_summary and macro_summary.get("outmacroed"):
            expl = (
                f"Out-macro'd (no sustained lead): peaked {macro_summary['peak_workers']} vs "
                f"{macro_summary['opp_peak_workers']} workers, {macro_summary['peak_income']:.0f} vs "
                f"{macro_summary['opp_peak_income']:.0f} income, {macro_summary['peak_bases']} vs "
                f"{macro_summary['opp_peak_bases']} bases (avg income {macro_summary['avg_income_diff']:+.0f}/min)."
            )
            return {
                "is_throw": False,
                "throw_type": "OUTMACROED",
                "throw_reason": "OUTMACROED_ECO_DEFICIT",
                "p_fight_at_peak": round(p_fight_pk, 3),
                "paper_tiger_lead": paper_tiger,
                "sustained_peak_v5": round(sust_peak_v5, 4),
                "sustained_peak_time": _fmt_time(sust_peak_t),
                "explanation": expl,
            }
        return {
            "is_throw": False,
            "throw_type": "NOT_A_THROW",
            "throw_reason": "NONE",
            "p_fight_at_peak": round(p_fight_pk, 3),
            "paper_tiger_lead": paper_tiger,
            "sustained_peak_v5": round(sust_peak_v5, 4),
            "sustained_peak_time": _fmt_time(sust_peak_t),
            "explanation": (
                f"Paper-tiger warning at {_fmt_time(peak_t)}: v5={peak_v5*100:.0f}% eco lead, "
                f"but combat P(win) was only {p_fight_pk*100:.0f}%."
                if paper_tiger
                else ""
            ),
        }

    tp_s_t = int(turning_point["t_start"])
    tp_e_t = int(turning_point["t_end"])
    worst_drop = float(turning_point["delta_v5_pp"]) / 100.0
    s_ts = pairs[tp_s_t][f"p{target_pid}"]
    o_ts = pairs[tp_s_t][f"p{opp_pid}"]

    # Find overlapping engagements during turning point window [tp_s_t - 15, tp_e_t + 15]
    tp_fights = [
        e for e in engagements
        if e["t_end"] >= tp_s_t - 15 and e["t_start"] <= tp_e_t + 15
    ]
    our_lost = sum(float(e["our_lost"]) for e in tp_fights)
    opp_lost = sum(float(e["opp_lost"]) for e in tp_fights)
    our_w_lost = sum(int(e["our_workers_lost"]) for e in tp_fights)
    net_trade = opp_lost - our_lost
    has_big_fight = (our_lost >= 500.0) or (our_w_lost >= 6)
    worst_tp_fight = min(tp_fights, key=lambda e: e["net_trade"]) if tp_fights else None
    zone = worst_tp_fight["zone"] if worst_tp_fight else "MID"
    p_fight_tp = float(worst_tp_fight["p_win_fight"]) if (worst_tp_fight and worst_tp_fight.get("p_win_fight") is not None) else p_fight_pk
    exec_resid = float(worst_tp_fight["execution_residual"]) if (worst_tp_fight and worst_tp_fight.get("execution_residual") is not None) else 0.0

    eco_greed_allin = (
        peak_t <= 390
        and (s_pk["workers"] >= o_pk["workers"] + 5 or s_pk["bases"] > o_pk["bases"])
        and s_pk["army_val"] <= o_pk["army_val"] * 1.05
    )
    comp_blindspot = (not eco_greed_allin) and (p_fight_pk < 0.45) and (s_pk["army_val"] >= o_pk["army_val"] * 0.85)
    behind_in_eco = (
        (s_pk["bases"] < o_pk["bases"] and s_pk["army_val"] <= o_pk["army_val"] * 1.25)
        or (s_pk["income"] < o_pk["income"] * 0.90 and s_pk["army_val"] < o_pk["army_val"])
    )
    real_micro_throw = has_big_fight and (net_trade <= -450.0) and (p_fight_tp >= 0.55) and (exec_resid <= -0.45)
    real_worker_raid = (
        (our_w_lost >= 8)
        and (zone == "HOME")
        and (s_ts["army_val"] >= o_ts["army_val"] * 0.65 or s_ts["workers"] >= o_ts["workers"])
    )
    real_macro_throw = (
        (s_ts["bank"] >= 1500 and s_ts["bank"] > o_ts["bank"] + 500)
        or (tp_s_t <= 600 and s_ts["supply_block_frac"] >= 0.18)
        or (s_pk["army_val"] > o_pk["army_val"] + 500 and s_ts["army_val"] < o_ts["army_val"] - 300)
    )
    real_bad_engage = (
        has_big_fight
        and net_trade <= -400
        and (
            s_ts["army_val"] >= o_ts["army_val"] * 0.78
            or s_ts["income"] >= o_ts["income"] * 0.92
            or p_fight_tp >= 0.45
        )
    )
    no_fight_cliff = (not has_big_fight) and (worst_drop <= -0.25)

    if eco_greed_allin:
        reason = "MODEL_BLINDSPOT_ECO_VS_ALLIN"
        expl = (
            f"Illusory early lead at {_fmt_time(peak_t)}: v5={peak_v5*100:.0f}% on worker/base greed "
            f"({int(s_pk['workers'])} vs {int(o_pk['workers'])} workers), but army was {int(s_pk['army_val'])} vs {int(o_pk['army_val'])}."
        )
    elif comp_blindspot:
        reason = "MODEL_BLINDSPOT_COMP_COUNTER"
        expl = (
            f"Paper-tiger / comp hard-counter at {_fmt_time(peak_t)}: v5={peak_v5*100:.0f}% on eco/army value, "
            f"but Combat Predictor already warned only {p_fight_pk*100:.0f}% fight win prob."
        )
    elif behind_in_eco:
        reason = "MODEL_BLINDSPOT_BEHIND_IN_ECO"
        expl = (
            f"Illusory lead at {_fmt_time(peak_t)} (v5={peak_v5*100:.0f}%): actually behind in bases/income "
            f"({int(s_pk['bases'])} vs {int(o_pk['bases'])} bases, {int(s_pk['income'])} vs {int(o_pk['income'])} inc, "
            f"{int(s_pk['army_val'])} vs {int(o_pk['army_val'])} army)."
        )
    elif no_fight_cliff:
        reason = "MODEL_NOISE_OR_MACRO_DRIFT"
        expl = (
            f"Steep {turning_point['delta_v5_pp']:+.1f} pp swing at {turning_point['window_str']} without a major fight "
            f"(sudden opponent remax/production spike or model drift)."
        )
    elif real_micro_throw:
        reason = "REAL_THROW_MICRO_OR_DIVE"
        expl = (
            f"Real micro/positioning throw at {turning_point['window_str']} ({zone}): entered favored "
            f"({p_fight_tp*100:.0f}% fight win prob), lost {int(our_lost)} vs {int(opp_lost)} res (resid {exec_resid:+.2f})."
        )
    elif real_worker_raid:
        reason = "REAL_THROW_WORKER_RAID"
        expl = (
            f"Real throw via home worker raid at {turning_point['window_str']}: lost {our_w_lost} workers "
            f"at HOME after peaking {peak_v5*100:.0f}%."
        )
    elif real_macro_throw:
        reason = "REAL_THROW_MACRO_FLOAT_OR_SB"
        expl = (
            f"Real macro collapse after {_fmt_time(peak_t)} peak ({peak_v5*100:.0f}%): "
            f"bank {int(s_ts['bank'])}, supply block {s_ts['supply_block_frac']*100:.0f}%."
        )
    elif real_bad_engage:
        reason = "REAL_THROW_BAD_ENGAGEMENT"
        expl = (
            f"Real throw via bad {zone} engagement at {turning_point['window_str']}: "
            f"lost {int(our_lost)} vs {int(opp_lost)} res ({int(net_trade):+d} net)."
        )
    else:
        reason = "SLOW_BLEED_OR_OUTMACROED"
        expl = (
            f"Slow bleed / out-macro'd after peaking {peak_v5*100:.0f}% at {_fmt_time(peak_t)}: "
            f"gradually out-scaled without throwing an even/ahead battle."
        )

    if reason.startswith("MODEL_"):
        throw_type = "MODEL_BLINDSPOT"
        is_real_throw = True
    elif reason == "SLOW_BLEED_OR_OUTMACROED":
        throw_type = "OUTMACROED"
        is_real_throw = False
    else:
        throw_type = "REAL_THROW"
        is_real_throw = True

    return {
        "is_throw": is_real_throw,
        "throw_type": throw_type,
        "throw_reason": reason,
        "p_fight_at_peak": round(p_fight_pk, 3),
        "paper_tiger_lead": paper_tiger,
        "sustained_peak_v5": round(sust_peak_v5, 4),
        "sustained_peak_time": _fmt_time(sust_peak_t),
        "explanation": expl,
    }


def extract_engagements(
    ev: dict[str, Any],
    target_pid: int,
    *,
    min_total_res: float = 350.0,
    gap_sec: int = 12,
    max_duration_sec: int = 90,
    max_engagements: int = 12,
    comp_mismatches: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Cluster death_events into discrete combat engagements with zone, trade ratio, unit losses, and Win/Loss reasons."""
    deaths = sorted(ev.get("death_events", []), key=lambda x: x[0])
    if not deaths:
        return []

    opp_pid = 3 - target_pid
    m_own = ev.get("main_loc", {}).get(target_pid)
    m_opp = ev.get("main_loc", {}).get(opp_pid)

    clusters: list[list[tuple[Any, ...]]] = []
    cur: list[tuple[Any, ...]] = []
    for d in deaths:
        sec, d_pid = d[0], d[1]
        if d_pid not in (1, 2):
            continue
        if not cur or ((sec - cur[-1][0]) <= gap_sec and (sec - cur[0][0]) <= max_duration_sec):
            cur.append(d)
        else:
            clusters.append(cur)
            cur = [d]
    if cur:
        clusters.append(cur)

    engagements: list[dict[str, Any]] = []
    for cl in clusters:
        our_lost = 0.0
        opp_lost = 0.0
        our_w = 0
        opp_w = 0
        our_units: Counter[str] = Counter()
        opp_units: Counter[str] = Counter()
        rel_positions: list[float] = []

        for sec, d_pid, uname, dx, dy in cl:
            cost = float(rf.val(uname))
            if cost <= 0.0:
                cost = 50.0 if uname in rf.WORKERS else 0.0
            if d_pid == target_pid:
                our_lost += cost
                our_units[uname] += 1
                if uname in rf.WORKERS:
                    our_w += 1
            elif d_pid == opp_pid:
                opp_lost += cost
                opp_units[uname] += 1
                if uname in rf.WORKERS:
                    opp_w += 1
            if m_own and m_opp and dx is not None and dy is not None:
                d_own = math.hypot(dx - m_own[0], dy - m_own[1])
                d_opp = math.hypot(dx - m_opp[0], dy - m_opp[1])
                rel_positions.append(d_own / max(d_own + d_opp, 1.0))

        total_res = our_lost + opp_lost
        if total_res < min_total_res:
            continue

        avg_pos = float(np.mean(rel_positions)) if rel_positions else 0.5
        zone = "HOME" if avg_pos < 0.36 else ("ENEMY" if avg_pos > 0.64 else "MID")
        net_trade = opp_lost - our_lost
        ratio = opp_lost / max(our_lost, 1.0)
        if net_trade <= -600.0 or our_w >= 8:
            verdict = "DISASTER"
        elif ratio < 0.75 and net_trade <= -200.0:
            verdict = "BAD_TRADE"
        elif ratio >= 1.35 and net_trade >= 200.0:
            verdict = "WON_FIGHT"
        else:
            verdict = "EVEN"

        t_s, t_e = int(cl[0][0]), int(cl[-1][0])
        cl_xs = [float(d[3]) for d in cl if d[3] is not None and d[4] is not None]
        cl_ys = [float(d[4]) for d in cl if d[3] is not None and d[4] is not None]
        cx = round(float(np.mean(cl_xs)), 1) if cl_xs else None
        cy = round(float(np.mean(cl_ys)), 1) if cl_ys else None

        reason_tags, reasons, pre_ctx = _diagnose_engagement(
            ev,
            target_pid,
            t_s=t_s,
            avg_pos=avg_pos,
            zone=zone,
            verdict=verdict,
            our_lost=our_lost,
            opp_lost=opp_lost,
            trade_ratio=min(ratio, 9.99),
            our_w=our_w,
            opp_w=opp_w,
            our_units=our_units,
            comp_mismatches=comp_mismatches,
        )

        # Estimate true local participating army (died units in fight + surviving units in UnitPositionsEvent within 26 tiles)
        our_part_units: Counter[str] = Counter()
        opp_part_units: Counter[str] = Counter()
        our_part_val = 0.0
        opp_part_val = 0.0
        local_xy: list[list[Any]] = []

        for sec, d_pid, uname, dx, dy in cl:
            sh = _unit_shape_code(uname)
            if dx is not None and dy is not None:
                local_xy.append([1 if d_pid == target_pid else 0, sh, 1, round(float(dx), 1), round(float(dy), 1), uname])
            if rf.is_army(uname):
                c_val = float(rf.val(uname))
                if d_pid == target_pid:
                    our_part_units[uname] += 1
                    our_part_val += c_val
                elif d_pid == opp_pid:
                    opp_part_units[uname] += 1
                    opp_part_val += c_val

        if cx is not None and cy is not None:
            seen_uids: set[int] = set()
            for p_sec, p_pid, p_name, px, py, uid in ev.get("pos_events", []):
                if not (t_s - 22 <= p_sec <= t_e + 18):
                    continue
                if uid in seen_uids or not rf.is_army(p_name):
                    continue
                if math.hypot(px - cx, py - cy) > 26.0:
                    continue
                # Skip if this unit already died inside the fight cluster (already counted above)
                u_rec = ev.get("units", {}).get(uid)
                if u_rec and u_rec[3] is not None and t_s <= u_rec[3] <= t_e:
                    continue
                seen_uids.add(uid)
                c_val = float(rf.val(p_name))
                sh = _unit_shape_code(p_name)
                local_xy.append([1 if p_pid == target_pid else 0, sh, 0, round(float(px), 1), round(float(py), 1), p_name])
                if p_pid == target_pid:
                    our_part_units[p_name] += 1
                    our_part_val += c_val
                elif p_pid == opp_pid:
                    opp_part_units[p_name] += 1
                    opp_part_val += c_val

        our_pre_a = float(pre_ctx.get("our_army_pre", 0.0))
        opp_pre_a = float(pre_ctx.get("opp_army_pre", 0.0))
        our_part_pct = round(min(100.0, 100.0 * our_part_val / max(our_pre_a, 1.0)), 0) if our_pre_a > 0 else 0.0
        opp_part_pct = round(min(100.0, 100.0 * opp_part_val / max(opp_pre_a, 1.0)), 0) if opp_pre_a > 0 else 0.0

        engagements.append(
            {
                "t_start": t_s,
                "t_end": t_e,
                "window_str": f"{_fmt_time(t_s)}-{_fmt_time(t_e)}" if t_e > t_s else _fmt_time(t_s),
                "zone": zone,
                "cx": cx,
                "cy": cy,
                "our_lost": round(our_lost, 0),
                "opp_lost": round(opp_lost, 0),
                "net_trade": round(net_trade, 0),
                "trade_ratio": round(min(ratio, 9.99), 2),
                "our_workers_lost": our_w,
                "opp_workers_lost": opp_w,
                "our_top_losses": [f"{cnt} {u}" for u, cnt in our_units.most_common(3)],
                "opp_top_losses": [f"{cnt} {u}" for u, cnt in opp_units.most_common(3)],
                "our_local_army_val": round(our_part_val, 0),
                "opp_local_army_val": round(opp_part_val, 0),
                "our_participation_pct": our_part_pct,
                "opp_participation_pct": opp_part_pct,
                "our_local_units": [f"{cnt} {u}" for u, cnt in our_part_units.most_common(6)],
                "opp_local_units": [f"{cnt} {u}" for u, cnt in opp_part_units.most_common(6)],
                "local_units_xy": local_xy[:140],
                "verdict": verdict,
                "reason_tags": reason_tags,
                "reasons": reasons,
                "primary_reason": reasons[0] if reasons else "",
                **pre_ctx,
            }
        )

    # Keep the largest/most impactful engagements, ordered chronologically
    if len(engagements) > max_engagements:
        engagements = sorted(engagements, key=lambda e: -(e["our_lost"] + e["opp_lost"]))[:max_engagements]
        engagements.sort(key=lambda e: e["t_start"])
    return engagements


_MINIMAP_BASES = frozenset({
    "Nexus", "CommandCenter", "OrbitalCommand", "PlanetaryFortress", "Hatchery", "Lair", "Hive",
})
_MINIMAP_STATIC_DEF = frozenset({
    "PhotonCannon", "ShieldBattery", "MissileTurret", "Bunker", "SensorTower",
    "SpineCrawler", "SporeCrawler", "SpineCrawlerUprooted", "SporeCrawlerUprooted",
})
_MINIMAP_CASTERS = frozenset({
    "HighTemplar", "Sentry", "Oracle", "Ghost", "Raven", "Viper", "Infestor",
})
_MINIMAP_AIR = frozenset(rf.AIR_UNITS)


def _unit_shape_code(uname: str) -> int:
    """Map SC2 unit name to 2D minimap shape code: 0=Core Circle, 1=Worker, 2=Heavy/Tech Diamond, 3=Air Triangle, 4=Caster Star, 5=Struct."""
    if uname in rf.WORKERS or uname == "MULE":
        return 1
    if uname in _MINIMAP_CASTERS:
        return 4
    if uname in _MINIMAP_AIR:
        return 3
    if uname in _HIGH_VALUE_TECH_UNITS:
        return 2
    if uname in _MINIMAP_BASES or uname in _MINIMAP_STATIC_DEF or not rf.is_army(uname):
        return 5
    return 0


def extract_minimap_data(ev: dict[str, Any], target_pid: int, *, max_deaths: int = 900, max_pos: int = 1200) -> dict[str, Any]:
    """Extract compact 2D minimap tracks (bases, structures, timed deaths, and live UnitPositionsEvent snapshots)."""
    opp_pid = 3 - target_pid
    xs: list[float] = []
    ys: list[float] = []

    mains: list[list[float] | None] = []
    for p in (target_pid, opp_pid):
        loc = ev.get("main_loc", {}).get(p)
        if loc and loc[0] is not None and loc[1] is not None:
            mains.append([round(float(loc[0]), 1), round(float(loc[1]), 1)])
            xs.append(float(loc[0]))
            ys.append(float(loc[1]))
        else:
            mains.append(None)

    # Index death locations for matching structure destruction times
    struct_deaths: dict[tuple[int, str], list[tuple[int, float, float]]] = defaultdict(list)
    deaths_out: list[list[Any]] = []
    raw_deaths = sorted((d for d in ev.get("death_events", []) if d[1] in (1, 2)), key=lambda x: x[0])

    for sec, d_pid, uname, dx, dy in raw_deaths:
        if dx is None or dy is None:
            continue
        fx, fy = round(float(dx), 1), round(float(dy), 1)
        xs.append(fx)
        ys.append(fy)
        is_own = 1 if d_pid == target_pid else 0
        cost = float(rf.val(uname))
        if cost <= 0.0:
            cost = 50.0 if uname in rf.WORKERS else 0.0
        sh = _unit_shape_code(uname)
        if sh == 5:
            struct_deaths[(d_pid, uname)].append((int(sec), fx, fy))
        deaths_out.append([int(sec), is_own, sh, int(round(cost)), fx, fy, uname])

    if len(deaths_out) > max_deaths:
        step = max(1, len(deaths_out) // max_deaths)
        kept = [d for i, d in enumerate(deaths_out) if d[2] in (1, 2, 3, 4) or d[3] >= 150 or (i % step == 0)]
        deaths_out = kept[:max_deaths]

    # Live surviving army positions from UnitPositionsEvent
    pos_out: list[list[Any]] = []
    for sec, p_pid, uname, px, py, _ in ev.get("pos_events", []):
        if not rf.is_army(uname):
            continue
        fx, fy = round(float(px), 1), round(float(py), 1)
        xs.append(fx)
        ys.append(fy)
        pos_out.append([int(sec), 1 if p_pid == target_pid else 0, _unit_shape_code(uname), fx, fy, uname])
    if len(pos_out) > max_pos:
        step = max(1, len(pos_out) // max_pos)
        pos_out = pos_out[::step][:max_pos]

    # Structures (bases, static defense, production/tech) from init_locs + main bases at t=0
    structs_out: list[list[Any]] = []
    for idx_p, p in enumerate((target_pid, opp_pid)):
        is_own = 1 if idx_p == 0 else 0
        if mains[idx_p] is not None:
            structs_out.append([0, 99999, is_own, 1, mains[idx_p][0], mains[idx_p][1]])
        for sec, uname, sx, sy in ev.get("init_locs", {}).get(p, []):
            if sx is None or sy is None:
                continue
            if rf.is_army(uname) or uname in rf.WORKERS:
                continue
            fx, fy = round(float(sx), 1), round(float(sy), 1)
            xs.append(fx)
            ys.append(fy)
            kind = 1 if uname in _MINIMAP_BASES else (2 if uname in _MINIMAP_STATIC_DEF else 0)
            t_died = 99999
            for d_sec, d_x, d_y in struct_deaths.get((p, uname), []):
                if d_sec >= sec and abs(d_x - fx) <= 3.0 and abs(d_y - fy) <= 3.0:
                    t_died = d_sec
                    break
            structs_out.append([int(sec), t_died, is_own, kind, fx, fy])

    if xs and ys:
        pad = 8.0
        bounds = [
            round(min(xs) - pad, 1),
            round(max(xs) + pad, 1),
            round(min(ys) - pad, 1),
            round(max(ys) + pad, 1),
        ]
    else:
        bounds = [0.0, 200.0, 0.0, 200.0]

    return {
        "bounds": bounds,
        "mains": mains,
        "structs": structs_out[:350],
        "deaths": deaths_out,
        "pos_snaps": pos_out,
    }


def _resolve_target_pid(
    ev: dict[str, Any],
    pid: int | None,
    player_name: str | None,
    winner_pid: int | None,
) -> int:
    if pid in (1, 2):
        return int(pid)
    if player_name:
        needle = player_name.lower()
        for p in (1, 2):
            nm = str(ev["players"][p].get("name", "")).lower()
            if needle in nm:
                return p
    # Default: coach the loser if winner is known, else player 1
    if winner_pid in (1, 2):
        return 3 - int(winner_pid)
    return 1


def load_combat_frames(frames_json: str | Path, target_pid: int) -> dict[str, Any] | None:
    """Load SC2-engine per-frame combat JSON normalized to `target_pid` and sc2reader's 16.0 loops/sec clock.

    Legacy files exported before `loops_per_sec` was recorded used 22.4 loops/sec (Faster real-time)
    and are automatically rescaled by `22.4 / 16.0 = 1.4` to match `replay_features.py` & `game_coach.py`.
    """
    p = Path(frames_json)
    if not p.exists():
        return None
    raw_bytes = p.read_bytes()
    text = (gzip.decompress(raw_bytes) if raw_bytes[:2] == b"\x1f\x8b" else raw_bytes).decode("utf-8")
    raw = json.loads(text)
    lps = float(raw.get("loops_per_sec") or 22.4)
    time_scale = lps / 16.0
    norm_frames: list[list[Any]] = []
    for item in raw.get("frames", []):
        if not isinstance(item, list) or len(item) < 2:
            continue
        t_sec = round(float(item[0]) * time_scale, 2)
        units = item[1]
        norm_u = []
        for u in units:
            # [pid, sh, x, y, hp, hp_max, shield, shield_max, uname, (optional) cd_tenths]
            if len(u) >= 10:
                norm_u.append([1 if int(u[0]) == target_pid else 0, u[1], u[2], u[3], u[4], u[5], u[6], u[7], u[8], u[9]])
            elif len(u) >= 9:
                norm_u.append([1 if int(u[0]) == target_pid else 0, u[1], u[2], u[3], u[4], u[5], u[6], u[7], u[8]])
        norm_frames.append([t_sec, norm_u])
    out: dict[str, Any] = {
        "loops_per_sec": 16.0,
        "sample_hz": raw.get("sample_hz", 2.0),
        "bounds": raw.get("bounds"),
        "frames": norm_frames,
    }
    if isinstance(raw.get("terrain"), dict):
        out["terrain"] = raw["terrain"]
    return out


def coach_replay(
    replay_path: str | Path,
    *,
    pid: int | None = None,
    player_name: str | None = None,
    winner_override: int | None = None,
    min_comp_gap_pp: float = 1.5,
    min_lever_lift_pp: float = 1.2,
    frames_json: str | Path | None = None,
    win_prob_domain: str = "auto",
) -> dict[str, Any]:
    """Generate a unified coaching report for one SC2 replay."""
    rp = Path(replay_path)
    ev = rf.load_replay_events(str(rp))
    if not ev:
        raise ValueError(f"Could not parse replay: {rp}")

    winner = ev.get("winner_pid")
    if winner not in (1, 2):
        if winner_override in (1, 2):
            winner = winner_override
        else:
            meta_w = fow._resolve_meta_winners(rp.parent)
            parts = rp.stem.split("_")
            mid = parts[1] if len(parts) > 1 and parts[0] == "aa" else rp.stem
            winner = meta_w.get(mid)

    target_pid = _resolve_target_pid(ev, pid, player_name, winner)
    opp_pid = 3 - target_pid
    our_info = ev["players"][target_pid]
    opp_info = ev["players"][opp_pid]
    our_race = (our_info.get("race") or "?")[0].upper()
    opp_race = (opp_info.get("race") or "?")[0].upper()
    if our_race not in ("P", "T", "Z") or opp_race not in ("P", "T", "Z"):
        raise ValueError(f"Unsupported non-standard races: {our_race} vs {opp_race}")

    dur = int(ev["length"])
    if dur < 210:
        raise ValueError(f"Replay too short for macro coaching ({dur}s < 210s): {rp.name}")

    cutoffs = list(range(180, min(dur, 1500) + 1, 30))
    pairs = {t: rf.extract_pair_at(ev, t) for t in cutoffs}

    # 1. Batch v5 omniscient win probability (bot-calibrated or mixed) + live FoW win probability
    resolved_domain = (
        wpm.detect_replay_domain(rp, ev) if win_prob_domain == "auto" else win_prob_domain
    )
    v5_list = wpm.predict_win_prob_batch(
        [pairs[t]["diff"] for t in cutoffs],
        [target_pid for _ in cutoffs],
        [pairs[t]["context"] for t in cutoffs],
        domain=resolved_domain,
    )
    style_bundle = ase.load_army_style_bundle()
    ml_bundle = mlm.load_multilabel_bundle()

    timeline: list[dict[str, Any]] = []
    comp_mismatches: list[dict[str, Any]] = []
    missed_levers: list[dict[str, Any]] = []
    unforced_errors: list[dict[str, Any]] = []
    stale_intel_times: list[int] = []

    for idx, t in enumerate(cutoffs):
        p_now = pairs[t]
        s_now = p_now[f"p{target_pid}"]
        s_opp = p_now[f"p{opp_pid}"]
        v5 = float(v5_list[idx])
        intel = fow._combat_intel_at(ev, opp_pid, t)
        spikes = fmp.extract_timing_spikes(ev, target_pid, t)
        scout_age = mlm.compute_scout_age_sec(ev, target_pid, t)
        if scout_age >= 90.0:
            stale_intel_times.append(t)

        # Layer 1 Army Style (every 60s from 4:00+)
        our_style, _ = ase.classify_army_style_at(ev, target_pid, our_race, t)
        opp_style, _ = ase.classify_army_style_at(ev, opp_pid, opp_race, t)
        opp_style_lag, _ = ase.classify_army_style_at(ev, opp_pid, opp_race, max(180, t - 60))
        l1_rec = ase.recommend_army_style(
            s_now,
            float(t),
            our_race,
            opp_race,
            our_style,
            scout_opp_style=opp_style_lag,
            combat_intel=intel,
            bundle=style_bundle,
        )
        v_fow = float(l1_rec["v_fow"])
        rec_style = l1_rec["target_style"]
        comp_gap_pp = (l1_rec["q_dv150"][rec_style] - l1_rec["q_dv150"][our_style]) * 100.0

        if t >= 240 and t % 60 == 0 and rec_style != our_style and comp_gap_pp >= min_comp_gap_pp:
            comp_mismatches.append(
                {
                    "t": t,
                    "time_str": _fmt_time(t),
                    "our_style": our_style,
                    "opp_style": opp_style,
                    "recommended_style": rec_style,
                    "expected_gain_pp": round(comp_gap_pp, 2),
                }
            )

        # Layer 2 Simultaneous Levers (compare recommended vs actual in [t, t+30))
        l2_rec = mlm.recommend_simultaneous_levers(
            s_now,
            float(t),
            opp_race,
            scout_age_sec=scout_age,
            combat_intel=intel,
            bundle=ml_bundle,
            **spikes,
        )
        obs_levers: dict[str, int] | None = None
        if t + 30 in pairs:
            s_30 = pairs[t + 30][f"p{target_pid}"]
            obs_levers = mlm.classify_simultaneous_levers(ev, target_pid, t, s_now, s_30, window=30)
            for lv in mlm.LEVERS:
                info = l2_rec["levers"][lv]
                if info["do"] and info["lift_pp"] >= min_lever_lift_pp and obs_levers[lv] == 0:
                    missed_levers.append(
                        {
                            "t": t,
                            "time_str": _fmt_time(t),
                            "lever": lv,
                            "lift_pp": info["lift_pp"],
                            "v_fow": round(v_fow, 3),
                            "army_val": round(float(s_now.get("army_val", 0.0)), 0),
                            "bases": int(round(float(s_now.get("bases", 0.0)))),
                        }
                    )
                if obs_levers[lv] == 1 and not info["gate_open"] and lv in ("EXPAND", "FULL_ATTACK"):
                    unforced_errors.append(
                        {
                            "t": t,
                            "time_str": _fmt_time(t),
                            "lever": lv,
                            "reason": (
                                f"Expanded while behind/under attack (V_fow={v_fow:.2f}, bases={int(s_now.get('bases', 0))})"
                                if lv == "EXPAND"
                                else f"Forced full attack with weak army/position (army={int(s_now.get('army_val', 0))}, V_fow={v_fow:.2f})"
                            ),
                        }
                    )

        b_own_t = cm_mod.extract_role_buckets(ev, target_pid, t)
        b_opp_t = cm_mod.extract_role_buckets(ev, opp_pid, t)
        cm_t = cm_mod.predict_combat_outcome(
            s_now, s_opp, t_start=t, avg_pos=0.5, zone="MID", b_own=b_own_t, b_opp=b_opp_t
        )
        p_combat = float(cm_t["p_win_fight"]) if cm_t else 0.5

        timeline.append(
            {
                "t": t,
                "time_str": _fmt_time(t),
                "v5": round(v5, 4),
                "v_fow": round(v_fow, 4),
                "p_combat": round(p_combat, 4),
                "our_style": our_style,
                "opp_style": opp_style,
                "rec_style": rec_style,
                "comp_gap_pp": round(comp_gap_pp, 2),
                "workers": int(round(float(s_now.get("workers", 0.0)))),
                "opp_workers": int(round(float(s_opp.get("workers", 0.0)))),
                "income": round(float(s_now.get("income", 0.0)), 0),
                "opp_income": round(float(s_opp.get("income", 0.0)), 0),
                "army_val": round(float(s_now.get("army_val", 0.0)), 0),
                "opp_army_val": round(float(s_opp.get("army_val", 0.0)), 0),
                "bases": int(round(float(s_now.get("bases", 0.0)))),
                "opp_bases": int(round(float(s_opp.get("bases", 0.0)))),
                "bank": round(float(s_now.get("bank", 0.0)), 0),
                "opp_bank": round(float(s_opp.get("bank", 0.0)), 0),
                "tech_val": round(float(s_now.get("tech_val", 0.0)), 0),
                "opp_tech_val": round(float(s_opp.get("tech_val", 0.0)), 0),
                "sq": round(float(s_now.get("sq", 0.0)), 1),
                "supply_block_frac": round(float(s_now.get("supply_block_frac", 0.0)), 3),
                "scout_age_sec": round(scout_age, 1),
                "obs_levers": obs_levers,
                "rec_levers": l2_rec["active_levers"],
            }
        )

    # 2. Identify Peak V5 & Biggest 60s-120s Collapse (Turning Point)
    v5_arr = np.asarray([row["v5"] for row in timeline], dtype=np.float64)
    peak_i = int(np.argmax(v5_arr))
    peak_v5 = float(v5_arr[peak_i])
    peak_t = int(timeline[peak_i]["t"])
    final_v5 = float(v5_arr[-1])
    won = (winner == target_pid) if winner in (1, 2) else None
    macro_summary = _compute_macro_summary(timeline)
    sust_peak_v5, sust_peak_t, n_win_65, n_win_70, peak_after_8m = _compute_sustained_peak(
        timeline, peak_v5, peak_t
    )

    worst_drop = 0.0
    tp_start_i = 0
    tp_end_i = min(1, len(timeline) - 1)
    for i in range(len(timeline)):
        for step in (2, 3, 4):  # 60s, 90s, 120s windows
            j = i + step
            if j < len(timeline):
                drop = float(v5_arr[j] - v5_arr[i])
                if drop < worst_drop:
                    worst_drop = drop
                    tp_start_i, tp_end_i = i, j

    tp_s, tp_e = timeline[tp_start_i], timeline[tp_end_i]
    turning_point = {
        "t_start": tp_s["t"],
        "t_end": tp_e["t"],
        "window_str": f"{tp_s['time_str']} -> {tp_e['time_str']}",
        "v5_start": tp_s["v5"],
        "v5_end": tp_e["v5"],
        "delta_v5_pp": round(worst_drop * 100.0, 1),
        "army_delta": round(tp_e["army_val"] - tp_s["army_val"], 0),
        "worker_delta": tp_e["workers"] - tp_s["workers"],
        "bank_at_end": tp_e["bank"],
        "supply_block_at_end": tp_e["supply_block_frac"],
    }

    # 3. Aggregate Missed Levers & Build Top-3 Prioritized Actionable Coaching Takeaways
    missed_by_lever: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for m in missed_levers:
        missed_by_lever[m["lever"]].append(m)

    missed_summary = {
        lv: {
            "count": len(items),
            "total_lift_pp": round(sum(x["lift_pp"] for x in items), 1),
            "best_window": max(items, key=lambda x: x["lift_pp"])["time_str"] if items else None,
            "max_lift_pp": round(max(x["lift_pp"] for x in items), 2) if items else 0.0,
        }
        for lv, items in sorted(missed_by_lever.items(), key=lambda kv: -sum(x["lift_pp"] for x in kv[1]))
    }

    takeaways: list[dict[str, Any]] = []
    # Candidate 1: Turning point collapse
    if worst_drop <= -0.15:
        causes = []
        if turning_point["army_delta"] <= -600:
            causes.append(f"army dropped by {int(-turning_point['army_delta'])} res")
        if turning_point["worker_delta"] <= -5:
            causes.append(f"lost {-turning_point['worker_delta']} workers")
        if turning_point["bank_at_end"] >= 1000:
            causes.append(f"floated {int(turning_point['bank_at_end'])} bank")
        if turning_point["supply_block_at_end"] >= 0.15:
            causes.append(f"supply-blocked {turning_point['supply_block_at_end']*100:.0f}%")
        cause_txt = f" ({', '.join(causes)})" if causes else ""
        takeaways.append(
            {
                "priority_score": round(abs(worst_drop) * 100.0, 1),
                "category": "TURNING_POINT",
                "headline": (
                    f"Game-deciding swing at {turning_point['window_str']}: "
                    f"win prob fell {tp_s['v5']*100:.0f}% -> {tp_e['v5']*100:.0f}% "
                    f"({turning_point['delta_v5_pp']:+.1f} pp){cause_txt}."
                ),
            }
        )

    # Candidate 2: Army Style Comp Mismatch
    if comp_mismatches:
        by_pair: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
        for cm in comp_mismatches:
            by_pair[(cm["our_style"], cm["opp_style"], cm["recommended_style"])].append(cm)
        best_key, best_items = max(by_pair.items(), key=lambda kv: sum(x["expected_gain_pp"] for x in kv[1]))
        our_st, opp_st, rec_st = best_key
        avg_gain = float(np.mean([x["expected_gain_pp"] for x in best_items]))
        times_s = ", ".join(x["time_str"] for x in best_items[:3])
        takeaways.append(
            {
                "priority_score": round(sum(x["expected_gain_pp"] for x in best_items) * 2.0, 1),
                "category": "ARMY_STYLE",
                "headline": (
                    f"Comp transition ({times_s}): stayed {our_st} vs {opp_race} {opp_st}; "
                    f"shifting to {rec_st} had +{avg_gain:.1f} pp higher expected Delta_V150."
                ),
            }
        )

    # Candidate 3+: Top Missed Simultaneous Levers
    for lv, info in list(missed_summary.items())[:2]:
        takeaways.append(
            {
                "priority_score": round(info["total_lift_pp"], 1),
                "category": f"MISSED_{lv}",
                "headline": (
                    f"Missed {info['count']} high-EV {lv} window(s) "
                    f"(strongest at {info['best_window']}, +{info['max_lift_pp']:.1f} pp)."
                ),
            }
        )

    # Candidate: Unforced Errors
    if unforced_errors:
        ue = unforced_errors[0]
        takeaways.append(
            {
                "priority_score": 12.0 + 3.0 * len(unforced_errors),
                "category": "UNFORCED_ERROR",
                "headline": f"Unforced {ue['lever']} at {ue['time_str']}: {ue['reason']}.",
            }
        )

    # Candidate: Worst Combat Disaster
    engagements = extract_engagements(ev, target_pid, comp_mismatches=comp_mismatches)
    combat_insights = summarize_combat_insights(engagements)
    throw_analysis = classify_throw(
        ev,
        target_pid,
        pairs=pairs,
        peak_t=peak_t,
        peak_v5=peak_v5,
        won=won,
        turning_point=turning_point,
        engagements=engagements,
        timeline=timeline,
        macro_summary=macro_summary,
    )
    was_throw = bool(throw_analysis["is_throw"])
    if won is False and macro_summary["outmacroed"]:
        pw = macro_summary["peak_workers"]
        opw = macro_summary["opp_peak_workers"]
        pi = macro_summary["peak_income"]
        opi = macro_summary["opp_peak_income"]
        pb = macro_summary["peak_bases"]
        opb = macro_summary["opp_peak_bases"]
        avg_inc = macro_summary["avg_income_diff"]
        m_prio = round(
            min(
                92.0,
                25.0
                + max(0.0, -avg_inc) / 30.0
                + max(0.0, opw - pw) * 1.2
                + max(0.0, opb - pb) * 8.0,
            ),
            1,
        )
        takeaways.append(
            {
                "priority_score": m_prio,
                "category": "MACRO_DEFICIT",
                "headline": (
                    f"Macro/economy deficit: peaked {pw} vs {opw} workers, "
                    f"{pi:.0f} vs {opi:.0f} income, {pb} vs {opb} bases "
                    f"(avg income {avg_inc:+.0f}/min)."
                ),
            }
        )
    disasters = [e for e in engagements if e["verdict"] == "DISASTER"]
    if disasters:
        worst_f = min(disasters, key=lambda e: e["net_trade"])
        lost_txt = ", ".join(worst_f["our_top_losses"])
        why_txt = f" — {worst_f['primary_reason']}" if worst_f.get("primary_reason") else ""
        takeaways.append(
            {
                "priority_score": round(min(90.0, abs(worst_f["net_trade"]) / 35.0 + worst_f["our_workers_lost"] * 2.5), 1),
                "category": "COMBAT_DISASTER",
                "headline": (
                    f"Worst fight at {worst_f['window_str']} ({worst_f['zone']}): "
                    f"lost {int(worst_f['our_lost'])} vs killed {int(worst_f['opp_lost'])} "
                    f"({worst_f['trade_ratio']:.2f}x; lost {lost_txt}){why_txt}."
                ),
            }
        )

    takeaways.sort(key=lambda x: -x["priority_score"])
    top3 = takeaways[:3]

    # Auto-detect AI Arena match ID from filename (e.g. aa_5207258.SC2Replay)
    match_id: int | None = None
    parts = rp.stem.split("_")
    if len(parts) >= 2 and parts[0] == "aa" and parts[1].isdigit():
        match_id = int(parts[1])

    player_base_url = "https://ferryzhou.github.io/web-apps/sc2-replay-player/"
    report = {
        "replay": rp.name,
        "match_id": match_id,
        "match_url": f"https://aiarena.net/matches/{match_id}/" if match_id else None,
        "replay_url": None,
        "replay_player_url": player_base_url,
        "frames_gz_url": None,
        "replay_player_gz_url": None,
        "duration_sec": dur,
        "duration_str": _fmt_time(dur),
        "coached_player": {
            "pid": target_pid,
            "name": our_info.get("name", f"P{target_pid}"),
            "race": our_race,
            "won": won,
        },
        "opponent": {
            "pid": opp_pid,
            "name": opp_info.get("name", f"P{opp_pid}"),
            "race": opp_race,
        },
        "matchup": f"{our_race}v{opp_race}",
        "summary": {
            "peak_v5": round(peak_v5, 4),
            "peak_time": _fmt_time(peak_t),
            "sustained_peak_v5": round(sust_peak_v5, 4),
            "sustained_peak_time": _fmt_time(sust_peak_t),
            "n_windows_ge_65": n_win_65,
            "n_windows_ge_70": n_win_70,
            "peak_v5_after_8m": round(peak_after_8m, 4),
            "win_prob_domain": resolved_domain,
            "final_v5": round(final_v5, 4),
            "was_throw": was_throw,
            "throw_type": throw_analysis["throw_type"],
            "throw_reason": throw_analysis["throw_reason"],
            "paper_tiger_lead": throw_analysis["paper_tiger_lead"],
            "n_comp_mismatches": len(comp_mismatches),
            "n_missed_levers": len(missed_levers),
            "n_unforced_errors": len(unforced_errors),
            "n_stale_intel_windows": len(stale_intel_times),
            "n_engagements": len(engagements),
            "n_disaster_fights": len(disasters),
        },
        "macro_summary": macro_summary,
        "turning_point": turning_point,
        "throw_analysis": throw_analysis,
        "top_takeaways": top3,
        "engagements": engagements,
        "combat_insights": combat_insights,
        "comp_mismatches": comp_mismatches,
        "missed_lever_summary": missed_summary,
        "missed_levers": missed_levers[:15],
        "unforced_errors": unforced_errors[:10],
        "timeline": timeline,
        "minimap": extract_minimap_data(ev, target_pid),
        "combat_frames": load_combat_frames(frames_json, target_pid) if frames_json else None,
    }
    attach_hd_combat_diagnostics(report)
    return report


def attach_hd_combat_diagnostics(report: dict[str, Any]) -> int:
    """Populate `eng['hd_diag']` and `eng['hd_tags']` on every fight covered by `report['combat_frames']`."""
    cf = report.get("combat_frames")
    if not cf or not cf.get("frames"):
        return 0
    try:
        from analysis.hd_combat_metrics import diagnose_hd_fight
    except ImportError:
        from hd_combat_metrics import diagnose_hd_fight  # type: ignore

    n_attached = 0
    for eng in report.get("engagements") or []:
        hd = diagnose_hd_fight(cf, eng)
        if hd is not None:
            eng["hd_diag"] = hd
            eng["hd_tags"] = hd["hd_tags"]
            n_attached += 1
    return n_attached


def render_coaching_scorecard(report: dict[str, Any], out_png: str | Path) -> Path:
    """Render a 3-panel visual Post-Game Coaching Scorecard PNG."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import matplotlib.gridspec as gridspec

    tl = report["timeline"]
    times = np.asarray([r["t"] / 60.0 for r in tl])
    v5 = np.asarray([r["v5"] * 100.0 for r in tl])
    vf = np.asarray([r["v_fow"] * 100.0 for r in tl])
    tp = report["turning_point"]
    cp = report["coached_player"]
    opp = report["opponent"]
    res_lbl = "WIN" if cp["won"] is True else ("LOSS" if cp["won"] is False else "UNKNOWN")
    throw_tag = " [THROW]" if report["summary"]["was_throw"] else ""

    fig = plt.figure(figsize=(15, 11), dpi=140)
    gs = gridspec.GridSpec(3, 2, height_ratios=[1.55, 0.85, 1.15], hspace=0.42, wspace=0.25)
    fig.suptitle(
        f"Unified SC2 Game Coach — {cp['name']} ({cp['race']}) vs {opp['name']} ({opp['race']}) | {res_lbl}{throw_tag} ({report['duration_str']})",
        fontsize=13.5,
        fontweight="bold",
        y=0.98,
    )

    # Panel 1 (Top full width): Win Probability Curve + Turning Point + Missed Lever Markers
    ax1 = fig.add_subplot(gs[0, :])
    ax1.plot(times, v5, color="#1a365d", lw=2.5, label="v5 Omniscient Win Prob (%)")
    ax1.plot(times, vf, color="#3182ce", lw=1.8, ls="--", alpha=0.85, label="FoW Live Win Prob (%)")
    if all("p_combat" in r for r in tl):
        pc = np.asarray([r["p_combat"] * 100.0 for r in tl])
        ax1.plot(times, pc, color="#d97706", lw=2.0, alpha=0.9, label="Combat P(win) MID (%)")
    ax1.axhline(50, color="#718096", lw=0.9, ls=":")
    ax1.axvspan(tp["t_start"] / 60.0, tp["t_end"] / 60.0, color="#feb2b2", alpha=0.45, label=f"Turning Point ({tp['window_str']}, {tp['delta_v5_pp']:+.1f} pp)")

    lv_colors = {"EXPAND": "#2f855a", "HARASS": "#dd6b20", "FULL_ATTACK": "#c53030", "SCOUT": "#805ad5", "UPGRADE": "#3182ce"}
    plotted_lv = set()
    for m in report["missed_levers"][:10]:
        mt = m["t"] / 60.0
        idx = int(np.argmin(np.abs(times - mt)))
        lv = m["lever"]
        lbl = f"Missed {lv}" if lv not in plotted_lv else None
        plotted_lv.add(lv)
        ax1.scatter([mt], [v5[idx]], color=lv_colors.get(lv, "#4a5568"), s=55, zorder=5, edgecolor="white", lw=0.8, label=lbl)

    ax1.set_ylim(0, 102)
    ax1.set_xlim(times[0] - 0.2, times[-1] + 0.3)
    ax1.set_ylabel("Win Probability (%)")
    ax1.set_xlabel("Game Time (min)")
    ax1.set_title("1. Win-Probability Trajectory, Turning Point & Missed High-EV Levers", fontweight="bold")
    ax1.legend(loc="best", fontsize=8.0, ncol=3)
    ax1.grid(alpha=0.25)

    # Panel 2 (Middle full width): Army Style Timeline (Ours vs Opponent) + Comp Mismatches
    ax2 = fig.add_subplot(gs[1, :])
    palette = ["#3182ce", "#2f855a", "#805ad5", "#dd6b20", "#c53030", "#d69e2e", "#319795", "#b83280"]
    all_seen = sorted({r["our_style"] for r in tl} | {r["opp_style"] for r in tl})
    st_color = {st: palette[i % len(palette)] for i, st in enumerate(all_seen)}

    for i, r in enumerate(tl):
        t0 = r["t"] / 60.0
        w = 0.5
        ax2.barh(1.0, w, left=t0, height=0.36, color=st_color[r["our_style"]], edgecolor="white", lw=0.4)
        ax2.barh(0.35, w, left=t0, height=0.36, color=st_color[r["opp_style"]], edgecolor="white", lw=0.4)
        if i == 0 or tl[i - 1]["our_style"] != r["our_style"]:
            ax2.text(t0 + 0.06, 1.0, r["our_style"].replace("_", "\n"), va="center", ha="left", fontsize=6.8, color="white", fontweight="bold")
        if i == 0 or tl[i - 1]["opp_style"] != r["opp_style"]:
            ax2.text(t0 + 0.06, 0.35, r["opp_style"].replace("_", "\n"), va="center", ha="left", fontsize=6.8, color="white", fontweight="bold")

    for ci, cm in enumerate(report["comp_mismatches"][:4]):
        y_txt = 1.40 if ci % 2 == 0 else 1.60
        ax2.annotate(
            f"-> {cm['recommended_style']} (+{cm['expected_gain_pp']:.1f}pp)",
            xy=(cm["t"] / 60.0 + 0.25, 1.19),
            xytext=(cm["t"] / 60.0 + 0.25, y_txt),
            ha="center",
            fontsize=7.3,
            fontweight="bold",
            color="#c05621",
            arrowprops=dict(arrowstyle="->", color="#c05621", lw=1.1),
        )
    ax2.set_yticks([0.35, 1.0])
    ax2.set_yticklabels([f"Opp ({opp['race']})", f"Ours ({cp['race']})"], fontsize=9, fontweight="bold")
    ax2.set_ylim(0.0, 1.72)
    ax2.set_xlim(times[0] - 0.2, times[-1] + 0.6)
    ax2.set_xlabel("Game Time (min)")
    ax2.set_title("2. Layer 1 Army Style Timeline & Recommended Counter-Transitions", fontweight="bold")

    # Panel 3 Left: Missed Opportunities by Lever
    ax3 = fig.add_subplot(gs[2, 0])
    ms = report["missed_lever_summary"]
    if ms:
        lvs = list(ms.keys())
        tots = [ms[lv]["total_lift_pp"] for lv in lvs]
        cnts = [ms[lv]["count"] for lv in lvs]
        y = np.arange(len(lvs))
        ax3.barh(y, tots, color=[lv_colors.get(lv, "#4a5568") for lv in lvs], alpha=0.9, height=0.58)
        for i, (tot, c) in enumerate(zip(tots, cnts)):
            ax3.text(tot + 0.3, i, f"+{tot:.1f} pp ({c}x)", va="center", fontsize=8.5, fontweight="bold")
        ax3.set_yticks(y)
        ax3.set_yticklabels(lvs, fontsize=9, fontweight="bold")
        ax3.invert_yaxis()
        ax3.set_xlim(0, max(tots) * 1.28)
    else:
        ax3.text(0.5, 0.5, "No major missed lever windows!", ha="center", va="center", fontsize=10)
    ax3.set_xlabel("Cumulative Missed Expected Lift (pp)")
    ax3.set_title("3a. Layer 2 Missed Opportunities by Lever", fontweight="bold")
    ax3.grid(axis="x", alpha=0.25)

    # Panel 3 Right: Top-3 Actionable Coaching Takeaways Card
    ax4 = fig.add_subplot(gs[2, 1])
    ax4.axis("off")
    ax4.set_title("3b. Top-3 Actionable Coaching Takeaways", fontweight="bold")
    lines = []
    for idx, tk in enumerate(report["top_takeaways"], 1):
        lines.append(f"{idx}. [{tk['category']}]\n   {tk['headline']}\n")
    if not lines:
        lines.append("Clean macro game — no major errors flagged.")
    ax4.text(
        0.02,
        0.95,
        "\n".join(lines),
        va="top",
        ha="left",
        fontsize=8.8,
        wrap=True,
        bbox=dict(boxstyle="round,pad=0.6", facecolor="#f7fafc", edgecolor="#cbd5e0", lw=1.2),
        transform=ax4.transAxes,
    )

    out_p = Path(out_png)
    fig.savefig(out_p, dpi=140, bbox_inches="tight")
    plt.close(fig)
    return out_p


def format_text_report(report: dict[str, Any]) -> str:
    """Format a concise plain-English terminal coaching summary."""
    cp = report["coached_player"]
    opp = report["opponent"]
    sm = report["summary"]
    res = "WIN" if cp["won"] is True else ("LOSS" if cp["won"] is False else "UNKNOWN")
    out = [
        f"=== Unified SC2 Game Coach: {report['replay']} ===",
        f"Player: {cp['name']} ({cp['race']}) vs {opp['name']} ({opp['race']}) | {res} ({report['duration_str']})",
        f"Win Prob: Peak {sm['peak_v5']*100:.1f}% @ {sm['peak_time']} -> Final {sm['final_v5']*100:.1f}%"
        + ("  [THROW DETECTED]" if sm["was_throw"] else ""),
        "",
        "Top-3 Coaching Takeaways:",
    ]
    for i, tk in enumerate(report["top_takeaways"], 1):
        out.append(f"  {i}. [{tk['category']}] {tk['headline']}")
    if report["missed_lever_summary"]:
        out.append("\nMissed Macro/Tempo Windows (Layer 2):")
        for lv, info in report["missed_lever_summary"].items():
            out.append(f"  - {lv:11s}: {info['count']}x missed (total +{info['total_lift_pp']:.1f} pp, best @ {info['best_window']})")
    return "\n".join(out)


def main() -> None:
    ap = argparse.ArgumentParser(description="Unified Post-Game SC2 Replay Coach")
    ap.add_argument("replay", type=str, help="Path to .SC2Replay file")
    ap.add_argument("--pid", type=int, choices=[1, 2], default=None)
    ap.add_argument("--player-name", type=str, default=None)
    ap.add_argument("--winner", type=int, choices=[1, 2], default=None)
    ap.add_argument("--domain", choices=["auto", "bot", "mixed"], default="auto")
    ap.add_argument("--out-json", type=str, default="")
    ap.add_argument("--out-png", type=str, default="")
    args = ap.parse_args()

    rep = coach_replay(
        args.replay,
        pid=args.pid,
        player_name=args.player_name,
        winner_override=args.winner,
        win_prob_domain=args.domain,
    )
    if args.out_json:
        Path(args.out_json).write_text(json.dumps(rep, indent=2))
    if args.out_png:
        render_coaching_scorecard(rep, args.out_png)
    print(format_text_report(rep))


if __name__ == "__main__":
    main()
