"""Lightweight, exact-antisymmetric SC2 win-probability scorer (JSON weights).

Trained on online-only replays (AI Arena + Spawning Tool Pro) using
`analysis/replay_features.py` v3 features. Uses pure-math logistic scoring from
`analysis/win_prob_weights.json` (no pickle files, instant inference) and
computes minute-by-minute win-probability curves + turning-point detection for
both wins and losses.

Train / refresh weights:
    python analysis/win_prob_model.py --train \\
        --pool aa:/path/to/aa --pool human:/path/to/human
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

_ANALYSIS_DIR = str(Path(__file__).resolve().parent)
if _ANALYSIS_DIR not in sys.path:
    sys.path.insert(0, _ANALYSIS_DIR)

from replay_features import (
    ACTION_FEATURE_KEYS,
    CONTEXT_KEYS,
    FEATURE_KEYS,
    FLAG_KEYS,
    extract_pair_at,
    extract_player_snapshot,
    load_replay_events,
)
from loss_analysis import TH_NAMES, WORKERS, alive_army, deaths_in, mmss

WEIGHTS_PATH = Path(__file__).resolve().parent / "win_prob_weights.json"
GBDT_PATH = Path(__file__).resolve().parent / "win_prob_gbdt.joblib"
BOT_WEIGHTS_PATH = Path(__file__).resolve().parent / "win_prob_bot_weights.json"
BOT_GBDT_PATH = Path(__file__).resolve().parent / "win_prob_bot_gbdt.joblib"
ACTION_GBDT_PATH = Path(__file__).resolve().parent / "win_prob_actions_gbdt.joblib"
_CACHED_WEIGHTS: dict[str, Any] | None = None
_CACHED_GBDT: Any = "__UNLOADED__"
_CACHED_BOT_WEIGHTS: dict[str, Any] | None = None
_CACHED_BOT_GBDT: Any = "__UNLOADED__"
_CACHED_ACTION_GBDT: Any = "__UNLOADED__"

# Exact mutually-exclusive mapping of every feature in FEATURE_KEYS -> causal SC2 pillar.
FEATURE_PILLARS: dict[str, str] = {
    # 1) Economy & Bases
    "workers": "Economy & Bases",
    "bases": "Economy & Bases",
    "income": "Economy & Bases",
    "mined": "Economy & Bases",
    "eco_val": "Economy & Bases",
    "in_prog_eco": "Economy & Bases",
    "third_base_delay": "Economy & Bases",
    "delta_workers_60s": "Economy & Bases",
    "delta_income_60s": "Economy & Bases",
    "log_workers_ratio": "Economy & Bases",
    "log_income_ratio": "Economy & Bases",
    "log_eco_val_ratio": "Economy & Bases",
    "log_mined_ratio": "Economy & Bases",
    # 2) Macro & Production Hygiene
    "bank": "Macro & Production",
    "avg_bank": "Macro & Production",
    "sq": "Macro & Production",
    "prod_buildings": "Macro & Production",
    "in_prog_army": "Macro & Production",
    "supply_block_frac": "Macro & Production",
    "supply_overbuild_frac": "Macro & Production",
    "prod_idle_sec": "Macro & Production",
    "food_used": "Macro & Production",
    "food_made": "Macro & Production",
    "retention_ratio": "Macro & Production",
    "log_supply_ratio": "Macro & Production",
    "log_food_made_ratio": "Macro & Production",
    "log_prod_ratio": "Macro & Production",
    # 3) Army Strength & Net Worth
    "active_army": "Army Strength",
    "army_val": "Army Strength",
    "army_made": "Army Strength",
    "army_share": "Army Strength",
    "army_supply": "Army Strength",
    "army_supply_frac": "Army Strength",
    "net_worth": "Army Strength",
    "total_wealth": "Army Strength",
    "delta_army_60s": "Army Strength",
    "delta_army_120s": "Army Strength",
    "delta_net_worth_60s": "Army Strength",
    "delta_net_worth_120s": "Army Strength",
    "delta_log_net_worth_120s": "Army Strength",
    "delta_supply_60s": "Army Strength",
    "log_active_army_ratio": "Army Strength",
    "log_total_army_ratio": "Army Strength",
    "log_army_supply_ratio": "Army Strength",
    "log_net_worth_ratio": "Army Strength",
    "log_total_wealth_ratio": "Army Strength",
    # 4) Combat & Fight Trades
    "army_lost": "Combat & Trades",
    "res_lost": "Combat & Trades",
    "res_killed": "Combat & Trades",
    "trade_eff": "Combat & Trades",
    "army_trade_eng": "Combat & Trades",
    "total_trade_eff": "Combat & Trades",
    "recent_lost_60s": "Combat & Trades",
    "recent_trade_60s": "Combat & Trades",
    "recent_army_trade_60s": "Combat & Trades",
    "log_res_lost_ratio": "Combat & Trades",
    # 5) Harass & Base Damage
    "workers_lost": "Harass & Base Damage",
    "bases_lost": "Harass & Base Damage",
    "lost_eco": "Harass & Base Damage",
    "killed_eco": "Harass & Base Damage",
    "lost_tech": "Harass & Base Damage",
    "eco_trade_eff": "Harass & Base Damage",
    "recent_eco_trade_60s": "Harass & Base Damage",
    "log_eco_lost_ratio": "Harass & Base Damage",
    # 6) Tech, Composition & Upgrades
    "tech_val": "Tech & Composition",
    "upgrades": "Tech & Composition",
    "combat_upgrades": "Tech & Composition",
    "air_army_val": "Tech & Composition",
    "splash_val": "Tech & Composition",
    "anti_air_val": "Tech & Composition",
    "air_uncontested": "Tech & Composition",
    "siege_zone_val": "Tech & Composition",
    "anti_armored_edge": "Tech & Composition",
    "anti_light_edge": "Tech & Composition",
    "cloak_threat_val": "Tech & Composition",
    "detector_val": "Tech & Composition",
    "cloak_uncontested": "Tech & Composition",
    "static_def_val": "Army Strength",
    "log_static_def_ratio": "Army Strength",
    "log_splash_ratio": "Tech & Composition",
    "log_air_ratio": "Tech & Composition",
    "log_anti_armored_ratio": "Tech & Composition",
    "log_anti_light_ratio": "Tech & Composition",
    # 7) Map Control & Positioning (v4 spatial)
    "home_deaths_60s": "Map Control & Positioning",
    "enemy_base_pressure_60s": "Map Control & Positioning",
    "frontline_pos_60s": "Map Control & Positioning",
    "frontline_pos_all": "Map Control & Positioning",
    "proxy_closeness": "Map Control & Positioning",
    "exp_spread": "Map Control & Positioning",
    # v4/v5 peak-to-current drawdowns
    "army_drawdown": "Army Strength",
    "supply_drawdown": "Army Strength",
    "net_worth_drawdown": "Army Strength",
    "worker_drawdown": "Economy & Bases",
    "income_drawdown": "Economy & Bases",
    # Race baseline offset (excluded from blame/credit)
    "is_protoss": "_race_offset",
    "is_terran": "_race_offset",
    "is_zerg": "_race_offset",
}

CAUSAL_PILLARS = [
    "Economy & Bases",
    "Macro & Production",
    "Army Strength",
    "Combat & Trades",
    "Harass & Base Damage",
    "Tech & Composition",
    "Map Control & Positioning",
]

# Domain-direction sets used only to suppress sign-inverted collinear artifacts
# in human-readable "What went RIGHT / WRONG" bullets (model & pillar sums stay exact).
LOWER_IS_BETTER_FEATURES: set[str] = {
    "bank",
    "avg_bank",
    "bases_lost",
    "workers_lost",
    "army_lost",
    "res_lost",
    "lost_eco",
    "lost_tech",
    "recent_lost_60s",
    "log_res_lost_ratio",
    "log_eco_lost_ratio",
    "supply_block_frac",
    "supply_overbuild_frac",
    "prod_idle_sec",
    "third_base_delay",
    "home_deaths_60s",
}
NEUTRAL_DIRECTION_FEATURES: set[str] = {
    "army_share",
    "army_supply_frac",
    "proxy_closeness",
    "exp_spread",
}


def _is_sign_consistent(key: str, z: float, our_diff: float) -> bool:
    """Return True if feature contribution `z` matches domain causality given `our_diff`."""
    if key in NEUTRAL_DIRECTION_FEATURES or abs(our_diff) <= 1e-12:
        return True
    if key in LOWER_IS_BETTER_FEATURES:
        return (z > 0.0 and our_diff < 0.0) or (z < 0.0 and our_diff > 0.0)
    return (z > 0.0 and our_diff > 0.0) or (z < 0.0 and our_diff < 0.0)


def decompose_log_odds(
    pair_diff: dict[str, float], our_pid: int = 1, weights: dict[str, Any] | None = None
) -> tuple[float, dict[str, float], dict[str, float]]:
    """Exact additive log-odds decomposition: total_z, per_pillar_z, per_feature_z."""
    w = weights or load_weights()
    if w is None:
        return 0.0, {p: 0.0 for p in CAUSAL_PILLARS}, {}
    sign = 1.0 if our_pid == 1 else -1.0
    feat_z: dict[str, float] = {}
    pillar_z: dict[str, float] = {p: 0.0 for p in CAUSAL_PILLARS}
    total_z = 0.0
    for key, scale, coef in zip(w["features"], w["scales"], w["coefs"]):
        val = float(pair_diff.get(key, 0.0)) * sign
        z_i = (val / scale) * coef if scale > 1e-12 else 0.0
        feat_z[key] = z_i
        total_z += z_i
        pillar = FEATURE_PILLARS.get(key, "_other")
        if pillar in pillar_z:
            pillar_z[pillar] += z_i
    return total_z, pillar_z, feat_z


def _fmt_top_comp(comp) -> str:
    if not comp:
        return "none"
    return ", ".join(f"{n}x {u}" for u, n in comp.most_common(4))


def analyze_engagement_window(
    parsed: dict[str, Any], our_pid: int, t_end: int, window: int = 60
) -> dict[str, Any]:
    """Zoom into [t_end - window, t_end] to separate micro vs comp vs upgrades vs macro vs harass."""
    enemy_pid = 2 if our_pid == 1 else 1
    t0 = max(0, t_end - window)
    units = parsed["units"]

    ov, _, oc = alive_army(units, our_pid, t0)
    ev, _, ec = alive_army(units, enemy_pid, t0)
    army_ratio = ov / max(1.0, float(ev)) if ev > 0 else (2.0 if ov > 0 else 1.0)

    our_lost, our_lc = deaths_in(units, our_pid, t0, t_end)
    en_lost, en_lc = deaths_in(units, enemy_pid, t0, t_end)
    trade = (en_lost / our_lost) if our_lost > 0 else (9.9 if en_lost > 0 else 1.0)

    wkrs_lost = sum(
        1 for o, n, _, d in units.values()
        if o == our_pid and n in WORKERS and d is not None and t0 < d <= t_end
    )
    bases_lost = sum(
        1 for o, n, _, d in units.values()
        if o == our_pid and n in TH_NAMES and d is not None and t0 < d <= t_end
    )

    own_pre = extract_player_snapshot(parsed, our_pid, t0)
    en_pre = extract_player_snapshot(parsed, enemy_pid, t0)
    own_post = extract_player_snapshot(parsed, our_pid, t_end)

    upg_diff = int(own_pre["combat_upgrades"] - en_pre["combat_upgrades"])
    en_uncontested_air = max(0.0, en_pre["air_army_val"] - own_pre["anti_air_val"])
    splash_deficit = max(0.0, en_pre["splash_val"] - own_pre["splash_val"])

    fp = own_post["frontline_pos_60s"]
    if fp < 0.36:
        zone = "INSIDE OUR MAIN/NAT"
    elif fp > 0.64:
        zone = "INSIDE ENEMY BASE"
    else:
        zone = "MID-MAP"

    # Classify battle / turning-point root cause cleanly
    if bases_lost >= 1 or (wkrs_lost >= 5 and wkrs_lost * 50 >= 0.40 * max(1, our_lost + wkrs_lost * 50)):
        verdict = (
            f"UNDEFENDED_HARASS_OR_BASE_SNIPE "
            f"(lost {wkrs_lost} workers, {bases_lost} base(s) in {zone})"
        )
    elif max(our_lost, en_lost) < 400:
        verdict = "MACRO_DRIFT_NO_MAJOR_FIGHT (<400 army died — pure macro/production bleed)"
    elif army_ratio < 0.75:
        verdict = (
            f"OUTNUMBERED_MACRO_DEFICIT "
            f"(entered with {army_ratio:.2f}x army: {ov}v vs {ev}v; trade={trade:.2f})"
        )
    elif en_uncontested_air >= 400 and trade < 0.85:
        verdict = (
            f"COMPOSITION_UNCONTESTED_AIR "
            f"(enemy air {int(en_pre['air_army_val'])}v vs our anti-air {int(own_pre['anti_air_val'])}v; trade={trade:.2f})"
        )
    elif splash_deficit >= 600 and trade < 0.85:
        verdict = (
            f"COMPOSITION_SPLASH_GAP "
            f"(enemy splash {int(en_pre['splash_val'])}v vs ours {int(own_pre['splash_val'])}v; trade={trade:.2f})"
        )
    elif upg_diff <= -2 and trade < 0.85:
        verdict = f"UPGRADE_DEFICIT (combat upgrades {upg_diff:+d} going in; trade={trade:.2f})"
    elif army_ratio >= 0.85 and trade < 0.70:
        verdict = (
            f"BAD_ENGAGEMENT_OR_MICRO "
            f"(entered even/ahead {army_ratio:.2f}x [{ov}v vs {ev}v] in {zone}, traded {trade:.2f})"
        )
    else:
        verdict = f"EVEN_SKIRMISH_LOSS (ratio={army_ratio:.2f}x, trade={trade:.2f}, upg={upg_diff:+d}, {zone})"

    return {
        "t0": t0,
        "t_end": t_end,
        "army_before": (ov, _fmt_top_comp(oc), ev, _fmt_top_comp(ec)),
        "our_lost": our_lost,
        "en_lost": en_lost,
        "our_lost_comp": _fmt_top_comp(our_lc),
        "en_lost_comp": _fmt_top_comp(en_lc),
        "trade": trade,
        "wkrs_lost": wkrs_lost,
        "bases_lost": bases_lost,
        "upg_diff": upg_diff,
        "zone": zone,
        "verdict": verdict,
    }


def explain_game_reasons(
    path: str | Path,
    our_pid: int = 1,
    step: int = 60,
    include_actions: bool = False,
    domain: str = "mixed",
) -> dict[str, Any] | None:
    """Universal causal win/loss reason decomposer (race-, bot-, and outcome-agnostic).

    Decomposes win-probability shifts at turning points and at pre-75% into exact
    additive SC2 pillar contributions, separating root causes from downstream
    symptoms and surfacing hidden mistakes even in wins.
    """
    parsed = load_replay_events(path, include_actions=include_actions)
    if parsed is None:
        return None
    length = parsed["length"]
    enemy_pid = 2 if our_pid == 1 else 1
    resolved_domain = detect_replay_domain(path, parsed) if domain == "auto" else domain
    w, _ = _resolve_domain_models(resolved_domain, None, None)

    timeline: list[dict[str, Any]] = []
    prev_p = 0.5
    prev_pz = {p: 0.0 for p in CAUSAL_PILLARS}
    t_first_behind: int | None = None
    first_behind_pillars: dict[str, float] = {}
    worst_drop = None
    best_gain = None

    sample_times = list(range(120, length + 1, step))
    if not sample_times or sample_times[-1] < length:
        sample_times.append(length)
    for t in sample_times:
        pair = extract_pair_at(parsed, t)
        z, pz, fz = decompose_log_odds(pair["diff"], our_pid=our_pid, weights=w)
        p = predict_win_prob(
            pair["diff"],
            our_pid=our_pid,
            weights=w,
            context=pair["context"],
            action_diff=pair["action_diff"],
            use_actions=include_actions,
            domain=resolved_domain,
        )
        dp = p - prev_p
        dpz = {k: pz[k] - prev_pz[k] for k in CAUSAL_PILLARS}
        flags = pair["f1"] if our_pid == 1 else pair["f2"]
        active_flags = [k for k in FLAG_KEYS if flags.get(k)]

        if t_first_behind is None and p < 0.40:
            t_first_behind = t
            first_behind_pillars = dict(pz)

        entry = {
            "t": t,
            "win_prob": p,
            "delta_p": dp,
            "pillar_z": pz,
            "delta_pillar_z": dpz,
            "flags": active_flags,
        }
        timeline.append(entry)

        if worst_drop is None or dp < worst_drop["delta_p"]:
            ov, _, oc = alive_army(parsed["units"], our_pid, max(0, t - step))
            ev, _, ec = alive_army(parsed["units"], enemy_pid, max(0, t - step))
            worst_drop = {
                "t": t,
                "from_p": prev_p,
                "to_p": p,
                "delta_p": dp,
                "drivers": sorted(dpz.items(), key=lambda kv: kv[1])[:3],
                "army_before": (ov, _fmt_top_comp(oc), ev, _fmt_top_comp(ec)),
                "forensics": None,
            }
        if best_gain is None or dp > best_gain["delta_p"]:
            ov, _, oc = alive_army(parsed["units"], our_pid, max(0, t - step))
            ev, _, ec = alive_army(parsed["units"], enemy_pid, max(0, t - step))
            best_gain = {
                "t": t,
                "from_p": prev_p,
                "to_p": p,
                "delta_p": dp,
                "drivers": sorted(dpz.items(), key=lambda kv: -kv[1])[:3],
                "army_before": (ov, _fmt_top_comp(oc), ev, _fmt_top_comp(ec)),
            }
        prev_p = p
        prev_pz = pz

    if worst_drop and worst_drop["delta_p"] <= -0.08:
        worst_drop["forensics"] = analyze_engagement_window(parsed, our_pid, worst_drop["t"], window=step)

    pre75 = max(120, min(int(length * 0.75), length - 60))
    p75_pair = extract_pair_at(parsed, pre75)
    p75_z, p75_pz, p75_fz = decompose_log_odds(p75_pair["diff"], our_pid=our_pid, weights=w)
    p75_prob = predict_win_prob(
        p75_pair["diff"],
        our_pid=our_pid,
        weights=w,
        context=p75_pair["context"],
        action_diff=p75_pair["action_diff"],
        use_actions=include_actions,
        domain=resolved_domain,
    )
    own_s = p75_pair["p1"] if our_pid == 1 else p75_pair["p2"]
    en_s = p75_pair["p2"] if our_pid == 1 else p75_pair["p1"]
    p75_flags = [k for k in FLAG_KEYS if (p75_pair["f1"] if our_pid == 1 else p75_pair["f2"]).get(k)]

    # Determine primary causal archetype (root cause vs symptom)
    neg_pillars = sorted([(k, v) for k, v in p75_pz.items() if v < -0.15], key=lambda kv: kv[1])
    pos_pillars = sorted([(k, v) for k, v in p75_pz.items() if v > 0.15], key=lambda kv: -kv[1])

    root_cause = "EVEN_GAME"
    if t_first_behind is not None and t_first_behind <= 360:
        fb_top = min(first_behind_pillars.items(), key=lambda kv: kv[1])[0]
        if fb_top in ("Harass & Base Damage", "Army Strength", "Combat & Trades"):
            root_cause = f"EARLY_PRESSURE_OR_HARASS (fell <40% by {mmss(t_first_behind)}, driven by {fb_top})"
        else:
            root_cause = f"EARLY_MACRO_DEFICIT (fell <40% by {mmss(t_first_behind)}, driven by {fb_top})"
    elif worst_drop and worst_drop["from_p"] >= 0.50 and worst_drop["delta_p"] <= -0.15:
        top_drop_pillar = worst_drop["drivers"][0][0]
        if top_drop_pillar in ("Combat & Trades", "Army Strength", "Harass & Base Damage"):
            root_cause = (
                f"TURNING_POINT_THROW (held {worst_drop['from_p']:.0%} then dropped "
                f"{worst_drop['delta_p']:+.0%} at {mmss(worst_drop['t'])} via {top_drop_pillar})"
            )
        else:
            root_cause = (
                f"MIDGAME_MACRO_SLIP (dropped {worst_drop['delta_p']:+.0%} at "
                f"{mmss(worst_drop['t'])} via {top_drop_pillar})"
            )
    elif neg_pillars and p75_prob < 0.45:
        if t_first_behind is not None:
            fb_top = min(first_behind_pillars.items(), key=lambda kv: kv[1])[0]
            root_cause = f"SUSTAINED_DEFICIT (first fell behind at {mmss(t_first_behind)} via {fb_top}; pre-75% worst: {neg_pillars[0][0]})"
        else:
            root_cause = f"SUSTAINED_DEFICIT (pre-75% worst: {neg_pillars[0][0]})"
    elif pos_pillars and p75_prob >= 0.55:
        if t_first_behind is not None:
            root_cause = f"COMEBACK_ADVANTAGE (recovered from <40% at {mmss(t_first_behind)}; led via {pos_pillars[0][0]})"
        else:
            root_cause = f"CLEAN_ADVANTAGE (led via {pos_pillars[0][0]})"

    # Concrete evidence numbers for top positive & negative features (sign-consistent only)
    our_sign = 1.0 if our_pid == 1 else -1.0
    p75_diff = p75_pair["diff"]
    top_neg_feats = sorted(
        [
            (k, v)
            for k, v in p75_fz.items()
            if FEATURE_PILLARS.get(k) in CAUSAL_PILLARS
            and v < -0.08
            and _is_sign_consistent(k, v, float(p75_diff.get(k, 0.0)) * our_sign)
        ],
        key=lambda kv: kv[1],
    )[:4]
    top_pos_feats = sorted(
        [
            (k, v)
            for k, v in p75_fz.items()
            if FEATURE_PILLARS.get(k) in CAUSAL_PILLARS
            and v > 0.08
            and _is_sign_consistent(k, v, float(p75_diff.get(k, 0.0)) * our_sign)
        ],
        key=lambda kv: -kv[1],
    )[:4]

    winner_pid = parsed["winner_pid"]
    outcome = None
    if winner_pid in (1, 2):
        outcome = "WIN" if winner_pid == our_pid else "LOSS"

    return {
        "filename": parsed["filename"],
        "map_name": parsed["map_name"],
        "length": length,
        "our_pid": our_pid,
        "our_name": parsed["players"][our_pid]["name"],
        "our_race": parsed["players"][our_pid]["race"],
        "enemy_name": parsed["players"][enemy_pid]["name"],
        "enemy_race": parsed["players"][enemy_pid]["race"],
        "outcome": outcome,
        "pre75_t": pre75,
        "pre75_win_prob": p75_prob,
        "pre75_flags": p75_flags,
        "pillar_z": p75_pz,
        "root_cause": root_cause,
        "worst_drop": worst_drop,
        "best_gain": best_gain,
        "top_pos_feats": top_pos_feats,
        "top_neg_feats": top_neg_feats,
        "own_snap": own_s,
        "enemy_snap": en_s,
        "timeline": timeline,
    }


def format_causal_report(exp: dict[str, Any]) -> str:
    """Render a crisp, human-readable causal win/loss explanation (works for wins & losses)."""
    lines = []
    oc = f" [{exp['outcome']}]" if exp.get("outcome") else ""
    lines.append(
        f"=== Causal Game Assessment: {exp['our_name']} ({exp['our_race']}) vs "
        f"{exp['enemy_name']} ({exp['enemy_race']}){oc} | {exp['filename']} ({mmss(exp['length'])}) ==="
    )
    lines.append(f"  Primary diagnosis: {exp['root_cause']}")
    lines.append(
        f"  Pre-75% ({mmss(exp['pre75_t'])}): win_prob={exp['pre75_win_prob']:.1%} | "
        f"calibrated flags={exp['pre75_flags'] or ['NONE']}"
    )

    # Pillar scorecard sorted by impact
    lines.append("  Causal pillar contributions @ pre-75% (log-odds; + helps us, - hurts us):")
    for pillar, z in sorted(exp["pillar_z"].items(), key=lambda kv: -kv[1]):
        bar = "+" * min(12, int(abs(z) * 4)) if z >= 0 else "-" * min(12, int(abs(z) * 4))
        lines.append(f"    {pillar:22s}: {z:+6.2f}  {bar}")

    # Strengths & Weaknesses (shown for BOTH wins and losses!)
    own_s, en_s = exp["own_snap"], exp["enemy_snap"]

    def _fmt_feat(k: str, z: float) -> str:
        if k in own_s and k in en_s:
            a, b = own_s[k], en_s[k]
            if max(abs(a), abs(b)) < 10.0:
                return f"{k} ({z:+.2f}; us {a:.2f} vs enemy {b:.2f})"
            return f"{k} ({z:+.2f}; us {a:.0f} vs enemy {b:.0f})"
        return f"{k} ({z:+.2f})"

    if exp["top_pos_feats"]:
        lines.append("  What went RIGHT: " + "; ".join(_fmt_feat(k, z) for k, z in exp["top_pos_feats"][:3]))
    if exp["top_neg_feats"]:
        lines.append("  What went WRONG: " + "; ".join(_fmt_feat(k, z) for k, z in exp["top_neg_feats"][:3]))

    # Turning points
    wd = exp["worst_drop"]
    if wd and wd["delta_p"] <= -0.08:
        ov, oc_str, ev, ec_str = wd["army_before"]
        drv = ", ".join(f"{p} ({dz:+.2f})" for p, dz in wd["drivers"] if dz < -0.05)
        lines.append(
            f"  Biggest mistake / drop @ {mmss(wd['t'])}: "
            f"{wd['from_p']:.0%} -> {wd['to_p']:.0%} ({wd['delta_p']:+.0%}) | drivers: {drv or 'mixed'}"
        )
        lines.append(f"    army entering {mmss(wd['t'] - 60)}: us {ov}v [{oc_str}] vs enemy {ev}v [{ec_str}]")
        fx = wd.get("forensics")
        if fx:
            lines.append(f"    engagement verdict: {fx['verdict']}")
            if max(fx["our_lost"], fx["en_lost"]) >= 200:
                lines.append(
                    f"    window losses ({mmss(fx['t0'])}-{mmss(fx['t_end'])}): "
                    f"us -{fx['our_lost']}v [{fx['our_lost_comp']}] vs enemy -{fx['en_lost']}v [{fx['en_lost_comp']}] "
                    f"(upg {fx['upg_diff']:+d}, {fx['zone']})"
                )

    bg = exp["best_gain"]
    if bg and bg["delta_p"] >= 0.08:
        drv = ", ".join(f"{p} ({dz:+.2f})" for p, dz in bg["drivers"] if dz > 0.05)
        lines.append(
            f"  Biggest swing / win driver @ {mmss(bg['t'])}: "
            f"{bg['from_p']:.0%} -> {bg['to_p']:.0%} ({bg['delta_p']:+.0%}) | drivers: {drv or 'mixed'}"
        )

    curve = "  ".join(f"{mmss(pt['t'])}:{pt['win_prob']:.0%}" for pt in exp["timeline"])
    lines.append(f"  Win% curve: {curve}")
    return "\n".join(lines)


def load_weights(path: Path = WEIGHTS_PATH) -> dict[str, Any] | None:
    global _CACHED_WEIGHTS
    if _CACHED_WEIGHTS is not None and path == WEIGHTS_PATH:
        return _CACHED_WEIGHTS
    if not path.is_file():
        return None
    data = json.loads(path.read_text())
    if path == WEIGHTS_PATH:
        _CACHED_WEIGHTS = data
    return data


def load_gbdt(path: Path = GBDT_PATH) -> dict[str, Any] | None:
    global _CACHED_GBDT
    if _CACHED_GBDT != "__UNLOADED__" and path == GBDT_PATH:
        return _CACHED_GBDT
    if not path.is_file():
        if path == GBDT_PATH:
            _CACHED_GBDT = None
        return None
    try:
        import joblib

        bundle = joblib.load(path)
    except Exception:
        bundle = None
    if path == GBDT_PATH:
        _CACHED_GBDT = bundle
    return bundle


def load_bot_weights(path: Path = BOT_WEIGHTS_PATH) -> dict[str, Any] | None:
    global _CACHED_BOT_WEIGHTS
    if _CACHED_BOT_WEIGHTS is not None and path == BOT_WEIGHTS_PATH:
        return _CACHED_BOT_WEIGHTS
    if not path.is_file():
        return None
    data = json.loads(path.read_text())
    if path == BOT_WEIGHTS_PATH:
        _CACHED_BOT_WEIGHTS = data
    return data


def load_bot_gbdt(path: Path = BOT_GBDT_PATH) -> dict[str, Any] | None:
    global _CACHED_BOT_GBDT
    if _CACHED_BOT_GBDT != "__UNLOADED__" and path == BOT_GBDT_PATH:
        return _CACHED_BOT_GBDT
    if not path.is_file():
        if path == BOT_GBDT_PATH:
            _CACHED_BOT_GBDT = None
        return None
    try:
        import joblib

        bundle = joblib.load(path)
    except Exception:
        bundle = None
    if path == BOT_GBDT_PATH:
        _CACHED_BOT_GBDT = bundle
    return bundle


def load_action_gbdt(path: Path = ACTION_GBDT_PATH) -> dict[str, Any] | None:
    global _CACHED_ACTION_GBDT
    if _CACHED_ACTION_GBDT != "__UNLOADED__" and path == ACTION_GBDT_PATH:
        return _CACHED_ACTION_GBDT
    if not path.is_file():
        if path == ACTION_GBDT_PATH:
            _CACHED_ACTION_GBDT = None
        return None
    try:
        import joblib

        bundle = joblib.load(path)
    except Exception:
        bundle = None
    if path == ACTION_GBDT_PATH:
        _CACHED_ACTION_GBDT = bundle
    return bundle


def detect_replay_domain(replay_path: str | Path, parsed: dict[str, Any] | None = None) -> str:
    """Detect whether a replay is a bot game ('bot') or human/mixed ('mixed')."""
    fname = Path(replay_path).name
    if fname.startswith("aa_") or "_vs_" in fname:
        return "bot"
    if parsed is not None:
        map_name = str(parsed.get("map_name") or "")
        if "AIE" in map_name:
            return "bot"
        players = parsed.get("players") or {}
        names = [str((players.get(pid) or {}).get("name") or "") for pid in (1, 2)]
        if set(names) == {"P1", "P2"}:
            return "bot"
        if not parsed.get("has_actions") and any(n in ("P1", "P2") for n in names):
            return "bot"
    return "mixed"


def _resolve_domain_models(
    domain: str,
    weights: dict[str, Any] | None,
    gbdt_bundle: dict[str, Any] | None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Resolve (weights, gbdt_bundle) for `domain` ('mixed' or 'bot'), with safe fallback."""
    if domain == "bot":
        w = weights if weights is not None else (load_bot_weights() or load_weights())
        gb = gbdt_bundle if gbdt_bundle is not None else (load_bot_gbdt() or load_gbdt())
        return w, gb
    w = weights if weights is not None else load_weights()
    gb = gbdt_bundle if gbdt_bundle is not None else load_gbdt()
    return w, gb


def _phase_temperature_for_time(
    game_time_sec: float | None, temp_cal: dict[str, float] | None
) -> float:
    """Return phase-specific calibration temperature keyed solely on swap-invariant game time."""
    if not temp_cal or game_time_sec is None:
        return 1.0
    t = float(game_time_sec)
    if t < 420.0:
        return float(temp_cal.get("early", 1.0))
    if t < 720.0:
        return float(temp_cal.get("mid", 1.0))
    return float(temp_cal.get("late", 1.0))


def _apply_phase_temperature(
    p: float, game_time_sec: float | None, temp_cal: dict[str, float] | None
) -> float:
    """Exact-antisymmetric temperature scaling on probability `p`."""
    if not temp_cal:
        return p
    temp = _phase_temperature_for_time(game_time_sec, temp_cal)
    if temp <= 0.0 or abs(temp - 1.0) < 1e-9:
        return p
    p_c = max(1e-6, min(1.0 - 1e-6, float(p)))
    logit = math.log(p_c / (1.0 - p_c))
    z = max(-20.0, min(20.0, logit / temp))
    return 1.0 / (1.0 + math.exp(-z))


def _apply_phase_temperature_vec(
    probs: Any, game_times: Any, temp_cal: dict[str, float] | None
) -> Any:
    """Vectorized exact-antisymmetric temperature scaling."""
    import numpy as np

    arr = np.asarray(probs, dtype=np.float64)
    if not temp_cal:
        return arr
    ts = np.asarray(game_times, dtype=np.float64)
    t_early = float(temp_cal.get("early", 1.0))
    t_mid = float(temp_cal.get("mid", 1.0))
    t_late = float(temp_cal.get("late", 1.0))
    temps = np.where(ts < 420.0, t_early, np.where(ts < 720.0, t_mid, t_late))
    temps = np.where(temps > 0.0, temps, 1.0)
    p_c = np.clip(arr, 1e-6, 1.0 - 1e-6)
    logits = np.log(p_c / (1.0 - p_c))
    z = np.clip(logits / temps, -20.0, 20.0)
    return 1.0 / (1.0 + np.exp(-z))


def predict_win_prob(
    pair_diff: dict[str, float],
    our_pid: int = 1,
    weights: dict[str, Any] | None = None,
    context: dict[str, float] | None = None,
    gbdt_bundle: dict[str, Any] | None = None,
    action_diff: dict[str, float] | None = None,
    use_actions: bool = False,
    domain: str = "mixed",
) -> float:
    """Return P(our_pid wins) in [0, 1] using exact-antisymmetric Logistic+GBDT ensemble.

    When `domain="bot"`, uses the AI Arena bot-only calibrated model
    (`win_prob_bot_weights.json` + `win_prob_bot_gbdt.joblib`) if present.
    When `use_actions=True` and `action_diff` has non-zero action features (both
    players recorded `load_level=4` action streams), automatically uses the
    action-aware Human Pro GBDT bundle (`win_prob_actions_gbdt.joblib`) if present.
    """
    has_act = bool(use_actions and action_diff and any(abs(v) > 1e-12 for v in action_diff.values()))
    if has_act:
        w = weights or load_weights()
        gb = gbdt_bundle if gbdt_bundle is not None else (load_action_gbdt() or load_gbdt())
    else:
        w, gb = _resolve_domain_models(domain, weights, gbdt_bundle)
    sign = 1.0 if our_pid == 1 else -1.0

    p_log = 0.5
    if w is not None:
        z = 0.0
        for key, scale, coef in zip(w["features"], w["scales"], w["coefs"]):
            val = float(pair_diff.get(key, 0.0)) * sign
            if scale > 1e-12:
                z += (val / scale) * coef
        z = max(-20.0, min(20.0, z))
        p_log = 1.0 / (1.0 + math.exp(-z))

    p_out = p_log
    temp_cal = (gb.get("phase_temperatures") if isinstance(gb, dict) else None) or (
        w.get("phase_temperatures") if isinstance(w, dict) else None
    )
    game_time_sec = context.get("game_time_sec") if context is not None else None

    if gb is not None and context is not None:
        try:
            import numpy as np

            feats = gb["features"]
            ctxs = gb["context_keys"]
            merged = pair_diff if not has_act else {**pair_diff, **(action_diff or {})}
            x_pos = np.array(
                [[float(merged.get(k, 0.0)) * sign for k in feats] + [float(context.get(c, 0.0)) for c in ctxs]],
                dtype=float,
            )
            x_neg = np.array(
                [[-float(merged.get(k, 0.0)) * sign for k in feats] + [float(context.get(c, 0.0)) for c in ctxs]],
                dtype=float,
            )
            model = gb["model"]
            p_pos = float(model.predict_proba(x_pos)[0, 1])
            p_neg = float(model.predict_proba(x_neg)[0, 1])
            p_gbdt = 0.5 * (p_pos + (1.0 - p_neg))
            gbdt_w = float(gb.get("gbdt_weight", 0.70))
            p_out = (1.0 - gbdt_w) * p_log + gbdt_w * p_gbdt
        except Exception:
            p_out = p_log

    return _apply_phase_temperature(p_out, game_time_sec, temp_cal)


def predict_win_prob_batch(
    pair_diffs: list[dict[str, float]],
    our_pids: list[int],
    contexts: list[dict[str, float]],
    weights: dict[str, Any] | None = None,
    gbdt_bundle: dict[str, Any] | None = None,
    domain: str = "mixed",
) -> list[float]:
    """Vectorized exact-antisymmetric v5 win-probability scorer (100x faster for batch jobs)."""
    import numpy as np

    n = len(pair_diffs)
    if n == 0:
        return []
    w, gb = _resolve_domain_models(domain, weights, gbdt_bundle)
    signs = np.asarray([1.0 if p == 1 else -1.0 for p in our_pids], dtype=np.float64)

    if w is not None:
        w_feats = w["features"]
        scales = np.asarray(w["scales"], dtype=np.float64)
        coefs = np.asarray(w["coefs"], dtype=np.float64)
        valid = scales > 1e-12
        inv_s = np.where(valid, coefs / np.where(valid, scales, 1.0), 0.0)
        X_w = np.asarray([[float(d.get(k, 0.0)) for k in w_feats] for d in pair_diffs], dtype=np.float64)
        z = np.clip((X_w @ inv_s) * signs, -20.0, 20.0)
        p_log = 1.0 / (1.0 + np.exp(-z))
    else:
        p_log = np.full(n, 0.5, dtype=np.float64)

    p_out = p_log
    temp_cal = (gb.get("phase_temperatures") if isinstance(gb, dict) else None) or (
        w.get("phase_temperatures") if isinstance(w, dict) else None
    )
    if gb is not None:
        feats = gb["features"]
        ctxs = gb["context_keys"]
        X_f = np.asarray([[float(d.get(k, 0.0)) for k in feats] for d in pair_diffs], dtype=np.float64)
        X_c = np.asarray([[float(c.get(k, 0.0)) for k in ctxs] for c in contexts], dtype=np.float64)
        X_pos = np.hstack([X_f * signs[:, None], X_c])
        X_neg = np.hstack([-X_f * signs[:, None], X_c])
        model = gb["model"]
        p_pos = model.predict_proba(X_pos)[:, 1]
        p_neg = model.predict_proba(X_neg)[:, 1]
        p_gbdt = 0.5 * (p_pos + (1.0 - p_neg))
        gbdt_w = float(gb.get("gbdt_weight", 0.70))
        p_out = (1.0 - gbdt_w) * p_log + gbdt_w * p_gbdt

    if temp_cal:
        game_times = [float(c.get("game_time_sec", 600.0)) for c in contexts]
        p_out = _apply_phase_temperature_vec(p_out, game_times, temp_cal)
    return p_out.tolist()


def analyze_replay_trajectory(
    path: str | Path,
    our_pid: int = 1,
    step: int = 60,
    include_actions: bool = False,
    domain: str = "mixed",
) -> dict[str, Any] | None:
    """Compute minute-by-minute win probability, turning points, and v5 flags (works on wins & losses)."""
    parsed = load_replay_events(path, include_actions=include_actions)
    if parsed is None:
        return None
    length = parsed["length"]
    resolved_domain = detect_replay_domain(path, parsed) if domain == "auto" else domain
    w, _ = _resolve_domain_models(resolved_domain, None, None)

    timeline: list[dict[str, Any]] = []
    prev_p = 0.5
    worst_drop = (0.0, 0, 0.5, 0.5)  # (delta, t, p_before, p_after)
    best_gain = (0.0, 0, 0.5, 0.5)

    sample_times = list(range(120, length + 1, step))
    if not sample_times or sample_times[-1] < length:
        sample_times.append(length)
    for t in sample_times:
        pair = extract_pair_at(parsed, t)
        p = predict_win_prob(
            pair["diff"],
            our_pid=our_pid,
            weights=w,
            context=pair["context"],
            action_diff=pair["action_diff"],
            use_actions=include_actions,
            domain=resolved_domain,
        )
        flags = pair["f1"] if our_pid == 1 else pair["f2"]
        active_flags = [k for k in FLAG_KEYS if flags.get(k)]
        dp = p - prev_p
        if dp < worst_drop[0]:
            worst_drop = (dp, t, prev_p, p)
        if dp > best_gain[0]:
            best_gain = (dp, t, prev_p, p)
        timeline.append({
            "t": t,
            "win_prob": p,
            "delta_p": dp,
            "flags": active_flags,
        })
        prev_p = p

    pre75 = max(120, min(int(length * 0.75), length - 60))
    p75_pair = extract_pair_at(parsed, pre75)
    p75_prob = predict_win_prob(
        p75_pair["diff"],
        our_pid=our_pid,
        weights=w,
        context=p75_pair["context"],
        action_diff=p75_pair["action_diff"],
        use_actions=include_actions,
        domain=resolved_domain,
    )
    p75_flags = [k for k in FLAG_KEYS if (p75_pair["f1"] if our_pid == 1 else p75_pair["f2"]).get(k)]
    own_snap = p75_pair["p1"] if our_pid == 1 else p75_pair["p2"]

    return {
        "filename": parsed["filename"],
        "length": length,
        "our_pid": our_pid,
        "domain": resolved_domain,
        "pre75_t": pre75,
        "pre75_win_prob": p75_prob,
        "pre75_flags": p75_flags,
        "pre75_snap": own_snap,
        "timeline": timeline,
        "worst_drop": {
            "t": worst_drop[1],
            "delta": worst_drop[0],
            "from_p": worst_drop[2],
            "to_p": worst_drop[3],
        },
        "best_gain": {
            "t": best_gain[1],
            "delta": best_gain[0],
            "from_p": best_gain[2],
            "to_p": best_gain[3],
        },
    }


def _train_worker(
    args: tuple[str, dict[str, dict], bool, bool]
) -> tuple[list[tuple[list[float], list[float], int, int, bool]], str] | None:
    path_str, aa_meta, with_actions, bot_only = args
    parsed = load_replay_events(path_str, include_actions=with_actions)
    if parsed is None:
        return None
    if with_actions and not parsed.get("has_actions"):
        return None
    # Skip built-in Blizzard computer A.I. practice games
    if any(parsed["players"][pid]["name"].startswith("A.I.") for pid in (1, 2)):
        return None
    winner_pid = parsed["winner_pid"]
    fname = parsed["filename"]
    if winner_pid is None and fname.startswith("aa_"):
        parts = Path(fname).stem.split("_")
        if len(parts) >= 2 and parts[1] in aa_meta:
            mt = aa_meta[parts[1]].get("type")
            winner_pid = 1 if mt == "Player1Win" else (2 if mt == "Player2Win" else None)
    if winner_pid not in (1, 2):
        return None

    length = parsed["length"]
    y = 1 if winner_pid == 1 else 0
    pre75 = max(180 if bot_only else 120, min(int(length * 0.75), length - 60))
    if bot_only:
        # Balanced trajectory cutoffs (dropping final length-60 near-GG collapse snapshot)
        raw_cutoffs = [180, 240, 300, 360, 420, 480, 540, 600, 720, 840, 960, 1080, pre75]
        cutoffs = sorted({t for t in raw_cutoffs if 180 <= t <= length - 60})
    else:
        cutoffs = sorted({
            t for t in [240, 360, 480, 600, pre75, max(120, length - 60)]
            if 120 <= t <= length - 45
        })
    r1 = (parsed["players"].get(1) or {}).get("race", "?")
    r2 = (parsed["players"].get(2) or {}).get("race", "?")
    order = {"P": 0, "T": 1, "Z": 2, "R": 3}
    a, b = sorted([r1, r2], key=lambda ch: order.get(ch, 9))
    matchup = f"{a}v{b}"

    rows = []
    for c in cutoffs:
        pair = extract_pair_at(parsed, c)
        if with_actions and not any(abs(v) > 1e-12 for v in pair["action_diff"].values()):
            continue
        x = [float(pair["diff"][k]) for k in FEATURE_KEYS]
        if with_actions:
            x = x + [float(pair["action_diff"][k]) for k in ACTION_FEATURE_KEYS]
        ctx = [float(pair["context"][k]) for k in CONTEXT_KEYS]
        rows.append((x, ctx, y, int(c), bool(c == pre75)))
    if not rows:
        return None
    return rows, matchup


def _compute_ece(y_true: Any, probs: Any, n_bins: int = 10) -> float:
    import numpy as np

    yt = np.asarray(y_true, dtype=np.float64)
    pr = np.clip(np.asarray(probs, dtype=np.float64), 0.0, 1.0)
    if len(yt) == 0:
        return 0.0
    edges = np.linspace(0.0, 1.0, n_bins + 1)
    ece = 0.0
    n = float(len(yt))
    for i in range(n_bins):
        lo, hi = edges[i], edges[i + 1]
        mask = (pr >= lo) & (pr <= hi if i == n_bins - 1 else pr < hi)
        if not np.any(mask):
            continue
        ece += (float(np.sum(mask)) / n) * abs(float(np.mean(yt[mask])) - float(np.mean(pr[mask])))
    return float(ece)


def _bucket_metrics(y_true: Any, probs: Any) -> dict[str, float]:
    import numpy as np
    from sklearn.metrics import brier_score_loss, log_loss, roc_auc_score

    yt = np.asarray(y_true, dtype=int)
    pr = np.clip(np.asarray(probs, dtype=np.float64), 1e-6, 1.0 - 1e-6)
    auc = float(roc_auc_score(yt, pr)) if len(np.unique(yt)) == 2 else 0.5
    return {
        "n": float(len(yt)),
        "auc": auc,
        "brier": float(brier_score_loss(yt, pr)),
        "logloss": float(log_loss(yt, pr, labels=[0, 1])),
        "ece": _compute_ece(yt, pr),
    }


def _fit_temperature(y_true: Any, probs: Any) -> float:
    import numpy as np
    from scipy.optimize import minimize_scalar

    yt = np.asarray(y_true, dtype=np.float64)
    pr = np.clip(np.asarray(probs, dtype=np.float64), 1e-6, 1.0 - 1e-6)
    if len(yt) < 30 or len(np.unique(yt)) < 2:
        return 1.0
    logits = np.log(pr / (1.0 - pr))

    def _obj(temp: float) -> float:
        z = np.clip(logits / temp, -20.0, 20.0)
        p_t = np.clip(1.0 / (1.0 + np.exp(-z)), 1e-7, 1.0 - 1e-7)
        return float(-np.mean(yt * np.log(p_t) + (1.0 - yt) * np.log(1.0 - p_t)))

    res = minimize_scalar(_obj, bounds=(0.5, 4.0), method="bounded")
    return round(float(res.x), 4)


def train_and_save(
    pool_dirs: list[Path],
    out_path: Path | None = None,
    gbdt_path: Path | None = None,
    workers: int = 6,
    with_actions: bool = False,
    bot_only: bool = False,
) -> None:
    import joblib
    import numpy as np
    from collections import Counter
    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import log_loss, roc_auc_score
    from sklearn.model_selection import GroupKFold

    if bot_only:
        out_path = out_path or BOT_WEIGHTS_PATH
        gbdt_path = gbdt_path or BOT_GBDT_PATH
    else:
        out_path = out_path or WEIGHTS_PATH
        gbdt_path = gbdt_path or GBDT_PATH

    aa_meta: dict[str, dict] = {}
    tasks: list[tuple[str, dict[str, dict], bool, bool]] = []
    for d in pool_dirs:
        mf = d / "aa_meta.json"
        if mf.is_file():
            aa_meta.update(json.loads(mf.read_text()))
    for d in pool_dirs:
        for rp in sorted(d.glob("*.SC2Replay")):
            tasks.append((str(rp), aa_meta, with_actions, bot_only))

    raw_X: list[list[float]] = []
    raw_ctx: list[list[float]] = []
    raw_y: list[int] = []
    raw_groups: list[int] = []
    raw_times: list[int] = []
    raw_pre75: list[bool] = []
    mu_counts: Counter[str] = Counter()
    used_replays = 0

    with ProcessPoolExecutor(max_workers=workers) as ex:
        for res in ex.map(_train_worker, tasks):
            if not res:
                continue
            rows, matchup = res
            gid = used_replays
            used_replays += 1
            mu_counts[matchup] += 1
            for x, ctx, y, c_sec, is_p75 in rows:
                raw_X.append(x)
                raw_ctx.append(ctx)
                raw_y.append(y)
                raw_groups.append(gid)
                raw_times.append(c_sec)
                raw_pre75.append(is_p75)

    if used_replays == 0:
        raise RuntimeError("No valid replays found for training.")

    X_raw = np.asarray(raw_X, dtype=np.float64)
    C_raw = np.asarray(raw_ctx, dtype=np.float64)
    y_raw = np.asarray(raw_y, dtype=int)
    groups = np.asarray(raw_groups, dtype=int)
    times = np.asarray(raw_times, dtype=np.float64)
    is_pre75 = np.asarray(raw_pre75, dtype=bool)
    active_feats = FEATURE_KEYS + (ACTION_FEATURE_KEYS if with_actions else [])

    # Exact antisymmetric augmentation: (x, ctx, y) and (-x, ctx, 1-y)
    X_aug = np.vstack([X_raw, -X_raw])
    C_aug = np.vstack([C_raw, C_raw])
    X_gb_aug = np.hstack([X_aug, C_aug])
    y_aug = np.concatenate([y_raw, 1 - y_raw])

    if not bot_only:
        gb = HistGradientBoostingClassifier(
            max_depth=3,
            learning_rate=0.03,
            max_iter=250,
            min_samples_leaf=20,
            l2_regularization=4.0,
            random_state=42,
        )
        gb.fit(X_gb_aug, y_aug)
        p_gb = gb.predict_proba(X_gb_aug)[:, 1]
        gb_auc = float(roc_auc_score(y_aug, p_gb))

        if with_actions:
            target_gb = ACTION_GBDT_PATH if gbdt_path == GBDT_PATH else gbdt_path
            joblib.dump(
                {"version": "v5-actions", "features": active_feats, "context_keys": CONTEXT_KEYS, "model": gb},
                target_gb,
                compress=3,
            )
            print(
                f"Trained action-aware GBDT on {used_replays} clean replays ({len(X_raw)} snapshots): "
                f"GBDT AUC={gb_auc:.3f}\n  saved {target_gb} ({target_gb.stat().st_size // 1024} KB)"
            )
            return

        scales = np.std(X_aug, axis=0)
        scales = np.where(scales < 1e-9, 1.0, scales)
        X_scaled = X_aug / scales
        clf = LogisticRegression(C=0.03, fit_intercept=False, max_iter=1000)
        clf.fit(X_scaled, y_aug)
        p_log = clf.predict_proba(X_scaled)[:, 1]
        log_auc = float(roc_auc_score(y_aug, p_log))
        ens_auc = float(roc_auc_score(y_aug, 0.30 * p_log + 0.70 * p_gb))

        payload = {
            "version": "v5",
            "n_replays": used_replays,
            "n_snapshots": len(X_raw),
            "train_auc": round(log_auc, 4),
            "gbdt_train_auc": round(gb_auc, 4),
            "ensemble_train_auc": round(ens_auc, 4),
            "features": FEATURE_KEYS,
            "scales": [round(float(s), 6) for s in scales],
            "coefs": [round(float(c), 6) for c in clf.coef_[0]],
        }
        out_path.write_text(json.dumps(payload, indent=2) + "\n")
        joblib.dump(
            {"version": "v5", "features": FEATURE_KEYS, "context_keys": CONTEXT_KEYS, "model": gb},
            gbdt_path,
            compress=3,
        )
        print(
            f"Trained on {used_replays} clean replays ({len(X_raw)} snapshots): "
            f"Log AUC={log_auc:.3f} | GBDT AUC={gb_auc:.3f} | Ens AUC={ens_auc:.3f}\n"
            f"  saved {out_path} & {gbdt_path} ({gbdt_path.stat().st_size // 1024} KB)"
        )
        return

    # --- Bot-only 5-fold GroupKFold OOF evaluation + exact-antisymmetric phase temperature calibration ---
    print(f"Bot-only pool: {used_replays} clean replays, {len(X_raw)} snapshots, matchups={dict(sorted(mu_counts.items()))}")
    gkf = GroupKFold(n_splits=5)
    oof_log = np.zeros(len(X_raw), dtype=np.float64)
    oof_gb = np.zeros(len(X_raw), dtype=np.float64)

    for tr_idx, va_idx in gkf.split(X_raw, y_raw, groups):
        X_tr = np.vstack([X_raw[tr_idx], -X_raw[tr_idx]])
        C_tr = np.vstack([C_raw[tr_idx], C_raw[tr_idx]])
        y_tr = np.concatenate([y_raw[tr_idx], 1 - y_raw[tr_idx]])
        X_tr_gb = np.hstack([X_tr, C_tr])

        sc_f = np.std(X_tr, axis=0)
        sc_f = np.where(sc_f < 1e-9, 1.0, sc_f)
        clf_f = LogisticRegression(C=0.01, fit_intercept=False, max_iter=1000)
        clf_f.fit(X_tr / sc_f, y_tr)
        oof_log[va_idx] = clf_f.predict_proba(X_raw[va_idx] / sc_f)[:, 1]

        gb_f = HistGradientBoostingClassifier(
            max_depth=3,
            learning_rate=0.03,
            max_iter=250,
            min_samples_leaf=30,
            l2_regularization=6.0,
            random_state=42,
        )
        gb_f.fit(X_tr_gb, y_tr)
        Xv_pos = np.hstack([X_raw[va_idx], C_raw[va_idx]])
        Xv_neg = np.hstack([-X_raw[va_idx], C_raw[va_idx]])
        oof_gb[va_idx] = 0.5 * (gb_f.predict_proba(Xv_pos)[:, 1] + (1.0 - gb_f.predict_proba(Xv_neg)[:, 1]))

    # Tune blend weight on OOF log-loss
    best_w = 0.70
    best_ll = 1e9
    for cand_w in (0.70, 0.80, 0.85, 0.90, 1.00):
        blend = np.clip((1.0 - cand_w) * oof_log + cand_w * oof_gb, 1e-6, 1.0 - 1e-6)
        ll = float(log_loss(y_raw, blend, labels=[0, 1]))
        print(f"  OOF blend gbdt_weight={cand_w:.2f}: logloss={ll:.4f}, auc={roc_auc_score(y_raw, blend):.4f}, ece={_compute_ece(y_raw, blend):.4f}")
        if ll < best_ll:
            best_ll = ll
            best_w = cand_w

    oof_uncal = np.clip((1.0 - best_w) * oof_log + best_w * oof_gb, 1e-6, 1.0 - 1e-6)
    early_mask = times < 420.0
    mid_mask = (times >= 420.0) & (times < 720.0)
    late_mask = times >= 720.0

    # Fit exact-antisymmetric phase temperatures on OOF predictions
    phase_temps = {
        "early": _fit_temperature(y_raw[early_mask], oof_uncal[early_mask]),
        "mid": _fit_temperature(y_raw[mid_mask], oof_uncal[mid_mask]),
        "late": _fit_temperature(y_raw[late_mask], oof_uncal[late_mask]),
    }
    oof_cal = _apply_phase_temperature_vec(oof_uncal, times, phase_temps)

    # Evaluate existing pooled v5 on the exact same snapshots for comparison
    diff_dicts = [{k: float(row[j]) for j, k in enumerate(FEATURE_KEYS)} for row in X_raw]
    ctx_dicts = [{k: float(row[j]) for j, k in enumerate(CONTEXT_KEYS)} for row in C_raw]
    pooled_probs = np.asarray(
        predict_win_prob_batch(diff_dicts, [1] * len(diff_dicts), ctx_dicts, domain="mixed"),
        dtype=np.float64,
    )

    print(f"\nSelected gbdt_weight={best_w:.2f}, phase_temperatures={phase_temps}")
    print(f"{'Model':22s} | {'Slice':8s} | {'N':>5s} | {'AUC':>6s} | {'Brier':>6s} | {'LogLoss':>7s} | {'ECE':>6s}")
    print("-" * 74)
    slices = [
        ("all", np.ones(len(y_raw), dtype=bool)),
        ("early", early_mask),
        ("mid", mid_mask),
        ("late", late_mask),
        ("pre75", is_pre75),
    ]
    all_metrics: dict[str, dict[str, dict[str, float]]] = {}
    for mlabel, mprobs in (
        ("pooled_v5", pooled_probs),
        ("bot_uncalibrated", oof_uncal),
        ("bot_phase_calibrated", oof_cal),
    ):
        all_metrics[mlabel] = {}
        for slabel, smask in slices:
            if not np.any(smask):
                continue
            bm = _bucket_metrics(y_raw[smask], mprobs[smask])
            all_metrics[mlabel][slabel] = {k: round(v, 4) for k, v in bm.items()}
            print(
                f"{mlabel:22s} | {slabel:8s} | {int(bm['n']):5d} | {bm['auc']:6.4f} | "
                f"{bm['brier']:6.4f} | {bm['logloss']:7.4f} | {bm['ece']:6.4f}"
            )

    # Fit final model on 100% of clean bot replays (augmented symmetrically)
    scales = np.std(X_aug, axis=0)
    scales = np.where(scales < 1e-9, 1.0, scales)
    clf_full = LogisticRegression(C=0.01, fit_intercept=False, max_iter=1000)
    clf_full.fit(X_aug / scales, y_aug)
    gb_full = HistGradientBoostingClassifier(
        max_depth=3,
        learning_rate=0.03,
        max_iter=250,
        min_samples_leaf=30,
        l2_regularization=6.0,
        random_state=42,
    )
    gb_full.fit(X_gb_aug, y_aug)

    cal_m = all_metrics["bot_phase_calibrated"]
    payload = {
        "version": "v5-bot",
        "n_replays": used_replays,
        "n_snapshots": len(X_raw),
        "matchups": dict(sorted(mu_counts.items())),
        "gbdt_weight": round(float(best_w), 4),
        "phase_temperatures": phase_temps,
        "oof_auc": cal_m["all"]["auc"],
        "oof_ece": cal_m["all"]["ece"],
        "oof_brier": cal_m["all"]["brier"],
        "oof_logloss": cal_m["all"]["logloss"],
        "early_oof_ece": cal_m["early"]["ece"],
        "mid_oof_ece": cal_m["mid"]["ece"],
        "late_oof_ece": cal_m["late"]["ece"],
        "pre75_oof_auc": cal_m["pre75"]["auc"],
        "pre75_oof_ece": cal_m["pre75"]["ece"],
        "pooled_v5_all_ece": all_metrics["pooled_v5"]["all"]["ece"],
        "pooled_v5_early_ece": all_metrics["pooled_v5"]["early"]["ece"],
        "features": FEATURE_KEYS,
        "scales": [round(float(s), 6) for s in scales],
        "coefs": [round(float(c), 6) for c in clf_full.coef_[0]],
    }
    out_path.write_text(json.dumps(payload, indent=2) + "\n")
    joblib.dump(
        {
            "version": "v5-bot",
            "features": FEATURE_KEYS,
            "context_keys": CONTEXT_KEYS,
            "gbdt_weight": round(float(best_w), 4),
            "phase_temperatures": phase_temps,
            "model": gb_full,
            "metrics": all_metrics,
        },
        gbdt_path,
        compress=3,
    )
    print(f"\nSaved {out_path} & {gbdt_path} ({gbdt_path.stat().st_size // 1024} KB)")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--train", action="store_true", help="Train and save win_prob weights & GBDT")
    p.add_argument("--bot-only", action="store_true", help="Train calibrated AI Arena bot-only model (v5-bot)")
    p.add_argument("--out-weights", type=str, default=None, help="Override weights JSON output path")
    p.add_argument("--out-gbdt", type=str, default=None, help="Override GBDT joblib output path")
    p.add_argument("--pool", action="append", default=[], help="Replay dir (or label:dir)")
    p.add_argument("--workers", type=int, default=6)
    p.add_argument("--with-actions", action="store_true", help="Enable load_level=4 APM/EPM/camera action features")
    p.add_argument("--domain", choices=["mixed", "bot", "auto"], default="mixed")
    p.add_argument("--replay", type=str, default=None, help="Score a single replay")
    p.add_argument("--explain", type=str, default=None, help="Print full causal win/loss explanation for a replay")
    p.add_argument("--pid", type=int, default=1)
    args = p.parse_args()

    if args.train:
        dirs = [Path(s.split(":", 1)[1] if ":" in s else s).expanduser() for s in args.pool]
        train_and_save(
            dirs,
            out_path=Path(args.out_weights) if args.out_weights else None,
            gbdt_path=Path(args.out_gbdt) if args.out_gbdt else None,
            workers=args.workers,
            with_actions=args.with_actions,
            bot_only=args.bot_only,
        )
    elif args.explain:
        exp = explain_game_reasons(
            args.explain, our_pid=args.pid, include_actions=args.with_actions, domain=args.domain
        )
        if not exp:
            sys.exit("Could not parse replay.")
        print(format_causal_report(exp))
    elif args.replay:
        res = analyze_replay_trajectory(
            args.replay, our_pid=args.pid, include_actions=args.with_actions, domain=args.domain
        )
        if not res:
            sys.exit("Could not parse replay.")
        print(f"Replay: {res['filename']} (pid={res['our_pid']}, domain={res['domain']}, len={res['length']}s)")
        print(f"  pre-75% ({res['pre75_t']}s): win_prob={res['pre75_win_prob']:.1%} | flags={res['pre75_flags']}")
        wd = res["worst_drop"]
        print(f"  biggest drop: {wd['from_p']:.1%} -> {wd['to_p']:.1%} ({wd['delta']:+.1%}) at {wd['t']}s")
        for pt in res["timeline"]:
            print(f"    {pt['t']//60:02d}:{pt['t']%60:02d}  win%={pt['win_prob']:5.1%} ({pt['delta_p']:+5.1%})  flags={pt['flags']}")


if __name__ == "__main__":
    main()
