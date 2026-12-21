"""Batch SC2 Ladder Loss Coach & Systemic Leak Aggregator (`analysis/batch_coach.py`).

Pulls recent AI Arena ranked losses (or scans a local replay directory), runs
`analysis/game_coach.py` across every loss, aggregates systemic leaks (throws,
combat disasters by map zone, recurring Layer-1 comp mismatches, top missed
Layer-2 macro/tempo levers, unforced gate errors), and optionally renders an
interactive multi-game HTML viewer (`analysis/coach_viewer.py`).

Usage (AI Arena live ladder):
    python analysis/batch_coach.py --bot-id 772 --bot-name PhoenixBot --limit 30 \
        --out-html /tmp/phoenix_coach.html --out-json /tmp/phoenix_leaks.json

Usage (local replay folder):
    python analysis/batch_coach.py --replay-dir /tmp/my_losses --player-name PhoenixBot \
        --out-html /tmp/local_coach.html
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

_ANALYSIS_DIR = str(Path(__file__).resolve().parent)
if _ANALYSIS_DIR not in sys.path:
    sys.path.insert(0, _ANALYSIS_DIR)

import coach_viewer as cv
import game_coach as gc


def _get_aiarena_token() -> str:
    return os.environ.get("AIARENA_RAW_TOKEN") or os.environ.get("AIARENA_API_TOKEN", "")


def _api_get(url: str, token: str) -> Any:
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Token {token}",
            "Accept": "application/json",
            "User-Agent": "sc2-bots-batch-coach/1.0",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _download_replay(url: str, dest: Path) -> None:
    if dest.exists() and dest.stat().st_size > 1024:
        return
    # S3/media URLs reject Authorization headers
    req = urllib.request.Request(url, headers={"User-Agent": "sc2-bots-batch-coach/1.0"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        dest.write_bytes(resp.read())


def aggregate_systemic_leaks(
    bot_name: str,
    reports: list[dict[str, Any]],
    *,
    record: dict[str, Any] | None = None,
    bot_id: int | None = None,
) -> dict[str, Any]:
    """Aggregate individual `coach_replay()` reports into a ranked systemic leaks summary."""
    ordered = sorted(
        reports,
        key=lambda r: (not r["summary"]["was_throw"], -r["summary"]["peak_v5"]),
    )
    throws = [r for r in ordered if r["summary"]["was_throw"]]
    mu_losses = Counter(r["matchup"] for r in ordered)
    missed_tot: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"games": 0, "windows": 0, "total_lift_pp": 0.0}
    )
    comp_pairs: Counter[str] = Counter()
    comp_gains: dict[str, list[float]] = defaultdict(list)
    unforced_types: Counter[str] = Counter()
    disaster_zones: Counter[str] = Counter()
    combat_loss_reasons: Counter[str] = Counter()
    combat_win_reasons: Counter[str] = Counter()
    combat_grades: Counter[str] = Counter()
    pre_fight_probs: list[float] = []
    exec_resids: list[float] = []
    tp_banks: list[float] = []
    tp_drops: list[float] = []
    stale_games = 0

    for r in ordered:
        tp = r["turning_point"]
        tp_banks.append(float(tp["bank_at_end"]))
        tp_drops.append(float(tp["delta_v5_pp"]))
        if r["summary"]["n_stale_intel_windows"] > 0:
            stale_games += 1
        for lv, info in r["missed_lever_summary"].items():
            missed_tot[lv]["games"] += 1
            missed_tot[lv]["windows"] += info["count"]
            missed_tot[lv]["total_lift_pp"] += info["total_lift_pp"]
        seen_pairs: set[str] = set()
        for cm in r["comp_mismatches"]:
            key = f"{r['matchup']}: {cm['our_style']} -> {cm['recommended_style']} (vs {cm['opp_style']})"
            comp_gains[key].append(float(cm["expected_gain_pp"]))
            if key not in seen_pairs:
                comp_pairs[key] += 1
                seen_pairs.add(key)
        for ue in r["unforced_errors"]:
            unforced_types[ue["lever"]] += 1
        for f in r.get("engagements", []):
            v = f.get("verdict")
            if v == "DISASTER":
                disaster_zones[f["zone"]] += 1
            if v in ("DISASTER", "BAD_TRADE"):
                for tag in f.get("reason_tags", []):
                    combat_loss_reasons[tag] += 1
            elif v == "WON_FIGHT":
                for tag in f.get("reason_tags", []):
                    combat_win_reasons[tag] += 1
            if f.get("p_win_fight") is not None:
                pre_fight_probs.append(float(f["p_win_fight"]))
            if f.get("execution_residual") is not None:
                exec_resids.append(float(f["execution_residual"]))
            if f.get("combat_grade") and f["combat_grade"] != "CONTESTED":
                combat_grades[f["combat_grade"]] += 1

    throw_types: Counter[str] = Counter()
    throw_reasons: Counter[str] = Counter()
    paper_tiger_games = 0
    throw_peaks: list[float] = []
    throw_drops: list[float] = []
    for r in ordered:
        ta = r.get("throw_analysis") or {}
        if ta.get("paper_tiger_lead") or r["summary"].get("paper_tiger_lead"):
            paper_tiger_games += 1
        if r["summary"]["was_throw"]:
            tt = ta.get("throw_type") or r["summary"].get("throw_type") or "REAL_THROW"
            tr = ta.get("throw_reason") or r["summary"].get("throw_reason") or "UNCLASSIFIED"
            throw_types[tt] += 1
            throw_reasons[tr] += 1
            throw_peaks.append(float(r["summary"]["peak_v5"]) * 100.0)
            throw_drops.append(float(r["turning_point"]["delta_v5_pp"]))

    n_th = len(throws)
    throw_metrics = {
        "throw_rate_of_losses_pct": round(100.0 * n_th / max(len(ordered), 1), 1),
        "real_throws": throw_types.get("REAL_THROW", 0),
        "model_blindspots": throw_types.get("MODEL_BLINDSPOT", 0),
        "real_throw_share_pct": round(100.0 * throw_types.get("REAL_THROW", 0) / max(n_th, 1), 1) if n_th else 0.0,
        "paper_tiger_games": paper_tiger_games,
        "avg_peak_v5_on_throws_pct": round(sum(throw_peaks) / n_th, 1) if n_th else 0.0,
        "median_throw_drop_pp": round(sorted(throw_drops)[n_th // 2], 1) if n_th else 0.0,
        "throws_by_reason": dict(throw_reasons.most_common()),
    }

    return {
        "bot_name": bot_name,
        "bot_id": bot_id,
        "recent_record": record,
        "coached_losses": len(ordered),
        "throws_detected": len(throws),
        "throw_metrics": throw_metrics,
        "losses_by_matchup": dict(mu_losses),
        "median_tp_drop_pp": round(sorted(tp_drops)[len(tp_drops) // 2], 1) if tp_drops else 0.0,
        "median_bank_at_tp": round(sorted(tp_banks)[len(tp_banks) // 2], 0) if tp_banks else 0.0,
        "games_with_stale_intel_90s": stale_games,
        "disaster_fights_by_zone": dict(disaster_zones),
        "avg_pre_fight_win_prob_pct": round(100.0 * sum(pre_fight_probs) / len(pre_fight_probs), 1) if pre_fight_probs else None,
        "avg_execution_residual": round(sum(exec_resids) / len(exec_resids), 3) if exec_resids else None,
        "combat_grades": dict(combat_grades),
        "top_combat_loss_reasons": dict(combat_loss_reasons.most_common(6)),
        "top_combat_win_reasons": dict(combat_win_reasons.most_common(6)),
        "top_missed_levers": {
            lv: {
                "games": v["games"],
                "windows": v["windows"],
                "total_lift_pp": round(v["total_lift_pp"], 1),
            }
            for lv, v in sorted(missed_tot.items(), key=lambda kv: -kv[1]["total_lift_pp"])
        },
        "top_comp_mismatches": [
            {
                "transition": k,
                "games": cnt,
                "avg_gain_pp": round(sum(comp_gains[k]) / len(comp_gains[k]), 2),
            }
            for k, cnt in comp_pairs.most_common(5)
        ],
        "unforced_errors_by_lever": dict(unforced_types),
        "throw_games": [
            {
                "replay": r["replay"],
                "matchup": r["matchup"],
                "duration": r["duration_str"],
                "peak_v5": round(r["summary"]["peak_v5"] * 100.0, 1),
                "turning_point": r["turning_point"]["window_str"],
                "tp_drop_pp": r["turning_point"]["delta_v5_pp"],
                "throw_type": (r.get("throw_analysis") or {}).get("throw_type", "REAL_THROW"),
                "throw_reason": (r.get("throw_analysis") or {}).get("throw_reason", "UNCLASSIFIED"),
                "top_takeaway": r["top_takeaways"][0]["headline"] if r["top_takeaways"] else "",
            }
            for r in throws
        ],
    }


def batch_coach_aiarena(
    bot_id: int,
    bot_name: str,
    *,
    limit: int = 30,
    max_losses: int = 12,
    cache_dir: Path | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Download recent AI Arena ranked losses for `bot_id` and batch-coach them."""
    token = _get_aiarena_token()
    if not token:
        raise RuntimeError(
            "No AI Arena token found. Set AIARENA_RAW_TOKEN (preferred for Token auth) or AIARENA_API_TOKEN."
        )
    out_dir = cache_dir or (Path("/tmp/bot_coach_replays") / bot_name.lower())
    out_dir.mkdir(parents=True, exist_ok=True)

    url = f"https://aiarena.net/api/match-participations/?bot={bot_id}&ordering=-match&limit={limit}"
    parts = _api_get(url, token).get("results", [])

    wins = losses = ties = 0
    loss_items: list[dict[str, Any]] = []
    for p in parts:
        res = (p.get("result") or "").lower()
        if res == "win":
            wins += 1
        elif res == "loss":
            losses += 1
            loss_items.append(p)
        elif res == "tie":
            ties += 1

    reports: list[dict[str, Any]] = []
    for p in loss_items[:max_losses]:
        mid = p["match"]
        our_pid = int(p["participant_number"])
        winner_pid = 3 - our_pid
        res_list = _api_get(f"https://aiarena.net/api/results/?match={mid}", token).get("results", [])
        if not res_list or not res_list[0].get("replay_file"):
            continue
        rp_path = out_dir / f"aa_{mid}.SC2Replay"
        replay_file_url = res_list[0]["replay_file"]
        try:
            _download_replay(replay_file_url, rp_path)
            rep = gc.coach_replay(rp_path, pid=our_pid, winner_override=winner_pid)
            rep["coached_player"]["name"] = f"{bot_name} #{mid}"
            rep["match_id"] = int(mid)
            rep["match_url"] = f"https://aiarena.net/matches/{mid}/"
            rep["replay_url"] = replay_file_url
            reports.append(rep)
        except Exception:
            continue

    total_g = wins + losses + ties
    record = {
        "games": total_g,
        "wins": wins,
        "losses": losses,
        "ties": ties,
        "win_rate_pct": round(100.0 * wins / max(total_g, 1), 1),
    }
    summary = aggregate_systemic_leaks(bot_name, reports, record=record, bot_id=bot_id)
    ordered = sorted(reports, key=lambda r: (not r["summary"]["was_throw"], -r["summary"]["peak_v5"]))
    return summary, ordered


def batch_coach_directory(
    replay_dir: Path,
    bot_name: str,
    *,
    player_name: str | None = None,
    max_replays: int = 12,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Batch-coach replays from a local directory."""
    reports: list[dict[str, Any]] = []
    for rp in sorted(replay_dir.glob("*.SC2Replay")):
        try:
            rep = gc.coach_replay(rp, player_name=player_name)
            reports.append(rep)
        except Exception:
            continue
        if len(reports) >= max_replays:
            break
    summary = aggregate_systemic_leaks(bot_name, reports)
    ordered = sorted(reports, key=lambda r: (not r["summary"]["was_throw"], -r["summary"]["peak_v5"]))
    return summary, ordered


def format_systemic_report(summary: dict[str, Any]) -> str:
    """Render a concise terminal summary of systemic leaks."""
    lines = [f"=== Systemic Leak Audit: {summary['bot_name']} ==="]
    rec = summary.get("recent_record")
    if rec:
        lines.append(
            f"Recent Record: {rec['wins']}W-{rec['losses']}L-{rec['ties']}T ({rec['win_rate_pct']}% WR)"
        )
    lines.append(
        f"Coached Losses: {summary['coached_losses']} | Throws (peak>=65%): {summary['throws_detected']} | "
        f"Median TP Drop: {summary['median_tp_drop_pp']:+.1f} pp | Median Bank @ TP: {int(summary['median_bank_at_tp'])}"
    )
    tm = summary.get("throw_metrics") or {}
    if summary["throws_detected"] > 0 and tm:
        lines.append(
            f"Throw Breakdown        : {tm.get('throw_rate_of_losses_pct', 0):.1f}% of losses | "
            f"Real Throws {tm.get('real_throws', 0)} ({tm.get('real_throw_share_pct', 0):.0f}%) vs "
            f"Model Blind-Spots {tm.get('model_blindspots', 0)} | "
            f"Paper-Tiger Leads: {tm.get('paper_tiger_games', 0)} | "
            f"Reasons: {tm.get('throws_by_reason', {})}"
        )
    if summary["disaster_fights_by_zone"]:
        lines.append(f"Disaster Fights by Zone: {summary['disaster_fights_by_zone']}")
    if summary.get("avg_pre_fight_win_prob_pct") is not None:
        lines.append(
            f"Combat Model Audit     : Avg Pre-Fight P(win) {summary['avg_pre_fight_win_prob_pct']:.1f}% | "
            f"Micro Residual {summary['avg_execution_residual']:+.3f} | Grades {summary.get('combat_grades', {})}"
        )
    if summary.get("top_combat_loss_reasons"):
        lines.append(f"Top Combat Loss Reasons: {summary['top_combat_loss_reasons']}")
    if summary.get("top_combat_win_reasons"):
        lines.append(f"Top Combat Win Reasons : {summary['top_combat_win_reasons']}")
    if summary["top_missed_levers"]:
        lines.append("\nTop Missed Macro/Tempo Levers:")
        for lv, info in summary["top_missed_levers"].items():
            lines.append(
                f"  - {lv:11s}: {info['windows']}x across {info['games']} games (total +{info['total_lift_pp']:.1f} pp)"
            )
    if summary["top_comp_mismatches"]:
        lines.append("\nTop Recurring Comp Mismatches:")
        for cm in summary["top_comp_mismatches"][:3]:
            lines.append(f"  - {cm['transition']} ({cm['games']} games, avg +{cm['avg_gain_pp']:.1f} pp)")
    if summary["unforced_errors_by_lever"]:
        lines.append(f"\nUnforced Gate Errors: {summary['unforced_errors_by_lever']}")
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description="Batch SC2 Ladder Loss Coach & Systemic Leak Aggregator")
    ap.add_argument("--bot-id", type=int, default=None, help="AI Arena bot ID (e.g. 772, 1529)")
    ap.add_argument("--bot-name", type=str, default="Bot", help="Display name for reports")
    ap.add_argument("--replay-dir", type=str, default="", help="Local directory of .SC2Replay files")
    ap.add_argument("--player-name", type=str, default=None, help="Target player name substring (local mode)")
    ap.add_argument("--limit", type=int, default=30, help="Recent AI Arena matches to scan")
    ap.add_argument("--max-losses", type=int, default=12, help="Max losses to coach")
    ap.add_argument("--out-json", type=str, default="")
    ap.add_argument("--out-html", type=str, default="")
    args = ap.parse_args()

    if args.bot_id is not None:
        summary, reports = batch_coach_aiarena(
            args.bot_id, args.bot_name, limit=args.limit, max_losses=args.max_losses
        )
    elif args.replay_dir:
        target_player = args.player_name or (args.bot_name if args.bot_name != "Bot" else None)
        summary, reports = batch_coach_directory(
            Path(args.replay_dir), args.bot_name, player_name=target_player, max_replays=args.max_losses
        )
    else:
        raise SystemExit("Provide either --bot-id <ID> or --replay-dir <DIR>.")

    if args.out_json:
        Path(args.out_json).write_text(json.dumps(summary, indent=2))
    if args.out_html and reports:
        cv.render_interactive_html(reports, args.out_html)
    print(format_systemic_report(summary))


if __name__ == "__main__":
    main()
