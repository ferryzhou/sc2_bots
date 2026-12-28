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
import gzip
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

    hd_micro_tags: Counter[str] = Counter()
    for r in ordered:
        for f in r.get("engagements") or []:
            for tg in f.get("hd_tags") or []:
                hd_micro_tags[tg] += 1

    throw_types: Counter[str] = Counter()
    throw_reasons: Counter[str] = Counter()
    loss_categories: Counter[str] = Counter()
    outmacroed_losses = 0
    paper_tiger_games = 0
    throw_peaks: list[float] = []
    throw_drops: list[float] = []
    for r in ordered:
        ta = r.get("throw_analysis") or {}
        ms = r.get("macro_summary") or {}
        if ta.get("paper_tiger_lead") or r["summary"].get("paper_tiger_lead"):
            paper_tiger_games += 1
        tt_raw = ta.get("throw_type") or r["summary"].get("throw_type") or ""
        if tt_raw == "OUTMACROED" or ms.get("outmacroed"):
            outmacroed_losses += 1
        if r["summary"]["was_throw"]:
            tt = tt_raw or "REAL_THROW"
            tr = ta.get("throw_reason") or r["summary"].get("throw_reason") or "UNCLASSIFIED"
            throw_types[tt] += 1
            throw_reasons[tr] += 1
            loss_categories[tt] += 1
            throw_peaks.append(float(r["summary"]["peak_v5"]) * 100.0)
            throw_drops.append(float(r["turning_point"]["delta_v5_pp"]))
        elif tt_raw == "OUTMACROED" or ms.get("outmacroed"):
            loss_categories["OUTMACROED"] += 1
        else:
            loss_categories["OTHER_LOSS"] += 1

    n_th = len(throws)
    throw_metrics = {
        "throw_rate_of_losses_pct": round(100.0 * n_th / max(len(ordered), 1), 1),
        "real_throws": throw_types.get("REAL_THROW", 0),
        "model_blindspots": throw_types.get("MODEL_BLINDSPOT", 0),
        "outmacroed_losses": outmacroed_losses,
        "loss_categories": dict(loss_categories),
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
        "outmacroed_losses": outmacroed_losses,
        "loss_categories": dict(loss_categories),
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
        "top_hd_micro_tags": dict(hd_micro_tags.most_common(8)),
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
        "games": [
            {
                "match_id": r.get("match_id"),
                "replay": r["replay"],
                "matchup": r["matchup"],
                "duration": r["duration_str"],
                "peak_v5": round(r["summary"]["peak_v5"] * 100.0, 1),
                "sustained_peak_v5": round(float(r["summary"].get("sustained_peak_v5", r["summary"]["peak_v5"])) * 100.0, 1),
                "turning_point": r["turning_point"]["window_str"],
                "tp_drop_pp": r["turning_point"]["delta_v5_pp"],
                "was_throw": bool(r["summary"]["was_throw"]),
                "throw_type": (r.get("throw_analysis") or {}).get("throw_type", ""),
                "throw_reason": (r.get("throw_analysis") or {}).get("throw_reason") if r["summary"]["was_throw"] else (
                    (r.get("throw_analysis") or {}).get("throw_reason", "")
                    if (r.get("throw_analysis") or {}).get("throw_type") == "OUTMACROED"
                    else ""
                ),
                "match_url": r.get("match_url"),
                "replay_url": r.get("replay_url"),
                "frames_gz_url": r.get("frames_gz_url"),
                "replay_player_url": r.get("replay_player_url") or "https://ferryzhou.github.io/web-apps/sc2-replay-player/",
                "replay_player_gz_url": r.get("replay_player_gz_url"),
            }
            for r in ordered
        ],
    }


def _sc2_headless_available() -> bool:
    """Return True if a headless SC2 installation exists under SC2PATH or ~/StarCraftII."""
    sc2_dir = Path(os.environ.get("SC2PATH", str(Path.home() / "StarCraftII")))
    return (sc2_dir / "Versions").is_dir()


def select_hd_combat_windows(
    report: dict[str, Any],
    *,
    max_fights: int = 3,
    pad_sec: float = 4.0,
    max_span_sec: float = 60.0,
) -> list[tuple[float, float]]:
    """Select and merge top decisive fight windows [lo, hi] (sec) for fast HD SC2 export."""
    engs = list(report.get("engagements") or [])
    if not engs:
        tp = report.get("turning_point") or {}
        if tp.get("t_start") is not None and tp.get("t_end") is not None:
            lo = max(0.0, float(tp["t_start"]) - pad_sec)
            hi = min(float(tp["t_end"]) + pad_sec, lo + max_span_sec)
            return [(round(lo, 1), round(hi, 1))]
        return []

    tp = report.get("turning_point") or {}
    tp_lo = float(tp.get("t_start") or -1)
    tp_hi = float(tp.get("t_end") or -1)

    def _score(e: dict[str, Any]) -> tuple[int, float]:
        t0, t1 = float(e.get("t_start") or 0), float(e.get("t_end") or 0)
        overlaps_tp = int(tp_lo >= 0 and t0 <= tp_hi and t1 >= tp_lo)
        vol = float(e.get("our_lost") or 0) + float(e.get("opp_lost") or 0)
        return (overlaps_tp, vol)

    picked = sorted(engs, key=_score, reverse=True)[: max(1, int(max_fights))]
    raw_wins: list[tuple[float, float]] = []
    for e in picked:
        t0 = float(e.get("t_start") or 0)
        t1 = float(e.get("t_end") or t0)
        lo = max(0.0, t0 - pad_sec)
        hi = min(t1 + pad_sec, lo + max_span_sec)
        raw_wins.append((round(lo, 1), round(max(lo + 5.0, hi), 1)))
    raw_wins.sort()

    merged: list[tuple[float, float]] = []
    for lo, hi in raw_wins:
        if merged and lo <= merged[-1][1] + 2.0:
            merged[-1] = (merged[-1][0], max(merged[-1][1], hi))
        else:
            merged.append((lo, hi))
    return merged


def maybe_attach_hd_frames(
    rep: dict[str, Any],
    replay_path: Path,
    *,
    sample_hz: float = 2.0,
    max_fights: int = 3,
    timeout_sec: int = 120,
) -> bool:
    """Export (or load cached) SC2-engine HD frames + terrain for `rep` and attach them in-place."""
    import subprocess
    import sys

    target_pid = int((rep.get("coached_player") or {}).get("pid") or 1)
    gz_path = replay_path.with_suffix(".frames.json.gz")
    raw_path = replay_path.with_suffix(".frames.json")
    existing_path = gz_path if gz_path.exists() else (raw_path if raw_path.exists() else None)
    frames_path = existing_path or gz_path
    needs_export = existing_path is None
    if not needs_export and _sc2_headless_available():
        try:
            raw_bytes = frames_path.read_bytes()
            text = (gzip.decompress(raw_bytes) if raw_bytes[:2] == b"\x1f\x8b" else raw_bytes).decode("utf-8")
            hdr = json.loads(text)
            if abs(float(hdr.get("loops_per_sec") or 0.0) - 16.0) > 1e-3:
                needs_export = True
                frames_path = gz_path
        except Exception:
            needs_export = True
            frames_path = gz_path
    if needs_export:
        if not _sc2_headless_available():
            return False
        wins = select_hd_combat_windows(rep, max_fights=max_fights)
        if not wins:
            return False
        win_spec = ",".join(f"{lo:.0f}-{hi:.0f}" for lo, hi in wins)
        exporter_script = Path(__file__).resolve().parent / "render_replay_video.py"
        env = dict(os.environ)
        env.setdefault("SC2PATH", str(Path.home() / "StarCraftII"))
        try:
            proc = subprocess.run(
                [
                    sys.executable,
                    str(exporter_script),
                    str(replay_path),
                    "--export-combat-frames",
                    str(frames_path),
                    "--sample-hz",
                    str(sample_hz),
                    "--windows",
                    win_spec,
                    "--observed-id",
                    str(target_pid),
                ],
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout_sec,
            )
            if proc.returncode != 0:
                return False
        except Exception:
            return False

    cf = gc.load_combat_frames(frames_path, target_pid)
    if cf and cf.get("frames"):
        rep["combat_frames"] = cf
        gc.attach_hd_combat_diagnostics(rep)
        return True
    return False


def _fetch_filtered_participations(
    bot_id: int,
    token: str,
    *,
    limit: int = 30,
    since: str | None = None,
    until: str | None = None,
) -> list[dict[str, Any]]:
    """Fetch match participations, paginating by -id when time-window filters are supplied."""
    if not since and not until:
        url = f"https://aiarena.net/api/match-participations/?bot={bot_id}&ordering=-match&limit={limit}"
        return _api_get(url, token).get("results", [])

    since_n = (since or "").replace("Z", "")[:19]
    until_n = (until or "").replace("Z", "")[:19]
    url: str | None = f"https://aiarena.net/api/match-participations/?bot={bot_id}&ordering=-id&limit=100"
    matched: list[dict[str, Any]] = []
    seen: set[int] = set()
    older_streak = 0
    while url and older_streak < 35 and len(matched) < limit:
        page = _api_get(url, token)
        for p in page.get("results", []):
            mid = int(p["match"])
            if mid in seen:
                continue
            seen.add(mid)
            if (p.get("result") or "").lower() not in ("win", "loss", "tie"):
                continue
            md = _api_get(f"https://aiarena.net/api/matches/{mid}/", token)
            started = (md.get("started") or "").replace("Z", "")[:19]
            if not started:
                continue
            if since_n and started < since_n:
                older_streak += 1
                if older_streak >= 35:
                    break
                continue
            older_streak = 0
            if until_n and started >= until_n:
                continue
            matched.append(p)
            if len(matched) >= limit:
                break
        url = page.get("next") if older_streak < 35 else None
    return matched


def build_replay_player_gz_url(
    player_url: str,
    gz_url: str,
    *,
    seek_sec: float | None = None,
) -> str:
    """Build a sc2-replay-player deep link that auto-loads `gz_url` and optionally seeks to `seek_sec`."""
    from urllib.parse import urlencode

    params: dict[str, str] = {"gz": gz_url}
    if seek_sec is not None and seek_sec >= 0:
        params["t"] = f"{seek_sec:g}"
    sep = "&" if "?" in player_url else "?"
    return f"{player_url}{sep}{urlencode(params)}"


def attach_frames_gz_links(
    rep: dict[str, Any],
    replay_path: Path,
    frames_url_base: str | None,
) -> None:
    """Populate `frames_gz_url` and `replay_player_gz_url` when `frames_url_base` is supplied."""
    if not frames_url_base:
        return
    gz_url = f"{frames_url_base.rstrip('/')}/{replay_path.stem}.frames.json.gz"
    player_url = rep.get("replay_player_url") or "https://ferryzhou.github.io/web-apps/sc2-replay-player/"
    tp_start = (rep.get("turning_point") or {}).get("t_start")
    seek = float(tp_start) if tp_start is not None else None
    rep["frames_gz_url"] = gz_url
    rep["replay_player_gz_url"] = build_replay_player_gz_url(player_url, gz_url, seek_sec=seek)


def batch_coach_aiarena(
    bot_id: int,
    bot_name: str,
    *,
    limit: int = 30,
    max_losses: int = 12,
    since: str | None = None,
    until: str | None = None,
    matchup: str | None = None,
    cache_dir: Path | None = None,
    hd_frames: bool = False,
    hd_sample_hz: float = 2.0,
    hd_max_fights: int = 3,
    frames_url_base: str | None = None,
    domain: str = "bot",
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Download recent AI Arena ranked losses for `bot_id` and batch-coach them."""
    token = _get_aiarena_token()
    if not token:
        raise RuntimeError(
            "No AI Arena token found. Set AIARENA_RAW_TOKEN (preferred for Token auth) or AIARENA_API_TOKEN."
        )
    out_dir = cache_dir or (Path("/tmp/bot_coach_replays") / bot_name.lower())
    out_dir.mkdir(parents=True, exist_ok=True)

    parts = _fetch_filtered_participations(bot_id, token, limit=limit, since=since, until=until)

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

    mu_filter = matchup.strip().upper() if matchup else None
    reports: list[dict[str, Any]] = []
    for p in loss_items:
        if len(reports) >= max_losses:
            break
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
            rep = gc.coach_replay(
                rp_path,
                pid=our_pid,
                winner_override=winner_pid,
                win_prob_domain=domain,
            )
            if mu_filter and (rep.get("matchup") or "").upper() != mu_filter:
                continue
            rep["coached_player"]["name"] = f"{bot_name} #{mid}"
            rep["match_id"] = int(mid)
            rep["match_url"] = f"https://aiarena.net/matches/{mid}/"
            rep["replay_url"] = replay_file_url
            attach_frames_gz_links(rep, rp_path, frames_url_base)
            if hd_frames:
                maybe_attach_hd_frames(rep, rp_path, sample_hz=hd_sample_hz, max_fights=hd_max_fights)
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
    hd_frames: bool = False,
    hd_sample_hz: float = 2.0,
    hd_max_fights: int = 3,
    frames_url_base: str | None = None,
    domain: str = "auto",
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Batch-coach replays from a local directory."""
    reports: list[dict[str, Any]] = []
    for rp in sorted(replay_dir.glob("*.SC2Replay")):
        try:
            rep = gc.coach_replay(rp, player_name=player_name, win_prob_domain=domain)
            attach_frames_gz_links(rep, rp, frames_url_base)
            if hd_frames:
                maybe_attach_hd_frames(rep, rp, sample_hz=hd_sample_hz, max_fights=hd_max_fights)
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
        f"Coached Losses: {summary['coached_losses']} | Throws: {summary['throws_detected']} | "
        f"Out-macro'd: {summary.get('outmacroed_losses', 0)} | "
        f"Median TP Drop: {summary['median_tp_drop_pp']:+.1f} pp | Median Bank @ TP: {int(summary['median_bank_at_tp'])}"
    )
    tm = summary.get("throw_metrics") or {}
    if summary.get("loss_categories"):
        lines.append(f"Loss Categories        : {summary['loss_categories']}")
    if summary["throws_detected"] > 0 and tm:
        lines.append(
            f"Throw Breakdown        : {tm.get('throw_rate_of_losses_pct', 0):.1f}% of losses | "
            f"Real Throws {tm.get('real_throws', 0)} ({tm.get('real_throw_share_pct', 0):.0f}%) vs "
            f"Model Blind-Spots {tm.get('model_blindspots', 0)} | "
            f"Out-macro'd: {tm.get('outmacroed_losses', 0)} | "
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
    if summary.get("top_hd_micro_tags"):
        lines.append(f"HD Micro/Terrain Causes: {summary['top_hd_micro_tags']}")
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


def format_leak_diff(prev: dict[str, Any], curr: dict[str, Any]) -> str:
    """Render a version-to-version systemic leak delta between two batch_coach summaries."""
    p_name = prev.get("bot_name", "Previous")
    c_name = curr.get("bot_name", "Current")
    lines = [f"=== Leak Diff: {p_name} -> {c_name} ==="]

    p_rec = prev.get("recent_record") or {}
    c_rec = curr.get("recent_record") or {}
    if p_rec and c_rec:
        p_wr = float(p_rec.get("win_rate_pct", 0.0))
        c_wr = float(c_rec.get("win_rate_pct", 0.0))
        lines.append(f"  Win Rate        : {p_wr:.1f}% -> {c_wr:.1f}% ({c_wr - p_wr:+.1f} pp)")

    p_tm = prev.get("throw_metrics") or {}
    c_tm = curr.get("throw_metrics") or {}
    p_tr = float(p_tm.get("throw_rate_of_losses_pct", 0.0))
    c_tr = float(c_tm.get("throw_rate_of_losses_pct", 0.0))
    lines.append(
        f"  Throw Rate      : {p_tr:.1f}% ({prev.get('throws_detected', 0)}) -> "
        f"{c_tr:.1f}% ({curr.get('throws_detected', 0)}) ({c_tr - p_tr:+.1f} pp)"
    )
    p_rt = int(p_tm.get("real_throws", 0))
    c_rt = int(c_tm.get("real_throws", 0))
    lines.append(f"  Real Throws     : {p_rt} -> {c_rt} ({c_rt - p_rt:+d})")
    p_tp = float(prev.get("median_tp_drop_pp", 0.0))
    c_tp = float(curr.get("median_tp_drop_pp", 0.0))
    lines.append(f"  Median TP Drop  : {p_tp:+.1f} pp -> {c_tp:+.1f} pp ({c_tp - p_tp:+.1f} pp)")
    p_si = int(prev.get("games_with_stale_intel_90s", 0))
    c_si = int(curr.get("games_with_stale_intel_90s", 0))
    lines.append(f"  Stale Intel>=90s: {p_si} -> {c_si} ({c_si - p_si:+d} games)")

    if prev.get("avg_pre_fight_win_prob_pct") is not None and curr.get("avg_pre_fight_win_prob_pct") is not None:
        p_pf = float(prev["avg_pre_fight_win_prob_pct"])
        c_pf = float(curr["avg_pre_fight_win_prob_pct"])
        lines.append(f"  Pre-Fight P(win): {p_pf:.1f}% -> {c_pf:.1f}% ({c_pf - p_pf:+.1f} pp)")

    p_loss = prev.get("top_combat_loss_reasons") or {}
    c_loss = curr.get("top_combat_loss_reasons") or {}
    all_reasons = sorted(set(p_loss) | set(c_loss), key=lambda k: -(int(c_loss.get(k, 0)) + int(p_loss.get(k, 0))))
    if all_reasons:
        lines.append("  Loss Reasons    : " + ", ".join(
            f"{k} {p_loss.get(k, 0)}->{c_loss.get(k, 0)} ({int(c_loss.get(k, 0)) - int(p_loss.get(k, 0)):+d})"
            for k in all_reasons[:6]
        ))

    p_lv = prev.get("top_missed_levers") or {}
    c_lv = curr.get("top_missed_levers") or {}
    all_lvs = sorted(
        set(p_lv) | set(c_lv),
        key=lambda k: -(float((c_lv.get(k) or {}).get("total_lift_pp", 0.0)) + float((p_lv.get(k) or {}).get("total_lift_pp", 0.0))),
    )
    if all_lvs:
        lines.append("  Missed Levers   : " + ", ".join(
            f"{k} {float((p_lv.get(k) or {}).get('total_lift_pp', 0.0)):.0f}->"
            f"{float((c_lv.get(k) or {}).get('total_lift_pp', 0.0)):.0f}pp"
            for k in all_lvs[:5]
        ))
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description="Batch SC2 Ladder Loss Coach & Systemic Leak Aggregator")
    ap.add_argument("--bot-id", type=int, default=None, help="AI Arena bot ID (e.g. 772, 1529)")
    ap.add_argument("--bot-name", type=str, default="Bot", help="Display name for reports")
    ap.add_argument("--replay-dir", type=str, default="", help="Local directory of .SC2Replay files")
    ap.add_argument("--player-name", type=str, default=None, help="Target player name substring (local mode)")
    ap.add_argument("--limit", type=int, default=30, help="Recent AI Arena matches to scan")
    ap.add_argument("--max-losses", type=int, default=12, help="Max losses to coach")
    ap.add_argument("--since", type=str, default=None, help="ISO UTC lower bound for match start time (AI Arena mode)")
    ap.add_argument("--until", type=str, default=None, help="ISO UTC upper bound (exclusive) for match start time")
    ap.add_argument("--matchup", type=str, default=None, help="Filter coached losses to one matchup (e.g. PvP, PvT, PvZ)")
    ap.add_argument("--domain", choices=["auto", "bot", "mixed"], default="auto", help="Win-probability model domain")
    ap.add_argument("--diff-json", type=str, default="", help="Compare systemic summary against a previous --out-json file")
    ap.add_argument("--out-json", type=str, default="")
    ap.add_argument("--out-html", type=str, default="")
    ap.add_argument("--hd-frames", action="store_true", help="Auto-export SC2-engine per-frame HD combat + terrain data for key fights (requires headless SC2 4.10)")
    ap.add_argument("--hd-sample-hz", type=float, default=2.0, help="Sampling rate (Hz) for --hd-frames (default: 2.0)")
    ap.add_argument("--hd-max-fights", type=int, default=3, help="Max top fights per replay to export with --hd-frames (default: 3)")
    ap.add_argument(
        "--frames-url-base",
        type=str,
        default="",
        help="Optional public base URL hosting <stem>.frames.json.gz files (adds sc2-replay-player ?gz= deep links)",
    )
    args = ap.parse_args()

    frames_url_base = args.frames_url_base.strip() or None
    if args.bot_id is not None:
        summary, reports = batch_coach_aiarena(
            args.bot_id,
            args.bot_name,
            limit=args.limit,
            max_losses=args.max_losses,
            since=args.since,
            until=args.until,
            matchup=args.matchup,
            hd_frames=args.hd_frames,
            hd_sample_hz=args.hd_sample_hz,
            hd_max_fights=args.hd_max_fights,
            frames_url_base=frames_url_base,
            domain="bot" if args.domain == "auto" else args.domain,
        )
    elif args.replay_dir:
        target_player = args.player_name or (args.bot_name if args.bot_name != "Bot" else None)
        summary, reports = batch_coach_directory(
            Path(args.replay_dir),
            args.bot_name,
            player_name=target_player,
            max_replays=args.max_losses,
            hd_frames=args.hd_frames,
            hd_sample_hz=args.hd_sample_hz,
            hd_max_fights=args.hd_max_fights,
            frames_url_base=frames_url_base,
            domain=args.domain,
        )
    else:
        raise SystemExit("Provide either --bot-id <ID> or --replay-dir <DIR>.")

    if args.out_json:
        Path(args.out_json).write_text(json.dumps(summary, indent=2))
    if args.out_html and reports:
        cv.render_interactive_html(reports, args.out_html)
    print(format_systemic_report(summary))
    if args.diff_json:
        prev = json.loads(Path(args.diff_json).read_text())
        print("\n" + format_leak_diff(prev, summary))


if __name__ == "__main__":
    main()
