"""Online A/B comparison between a Control bot and Canary bot on AI Arena.

Compares two AI Arena bot IDs over the exact same time window (`--since`):
  1. Side-by-side overall W-L-T, Win%, Elo trajectory, and Elo delta.
  2. Paired shared-opponent table (every ladder opponent faced by BOTH bots),
     eliminating ladder-meta drift and opponent-strength luck.
  3. Direct Control vs. Canary head-to-head record (if any matches exist).
  4. Automatic PROMOTE / KEEP RUNNING / REJECT verdict.

Usage:
    python scripts/online_ab.py --control 772 --canary 777 --since 2026-12-10T00:00:00Z
    python scripts/online_ab.py --control 772 --canary 1529 --days 5
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any


def _api(path: str, token: str) -> Any:
    req = urllib.request.Request(
        "https://aiarena.net/api/" + path,
        headers={"Authorization": "Token " + token},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def _fetch_bot_matches(bot_id: int, since_iso: str, token: str, limit: int = 120) -> tuple[str, list[dict[str, Any]]]:
    info = _api(f"bots/{bot_id}/?format=json", token)
    bot_name = info.get("name", f"bot_{bot_id}")

    # Pull match-participations ordered newest-first for exact Elo & result
    rows: list[dict[str, Any]] = []
    offset = 0
    while len(rows) < limit:
        page = _api(
            f"match-participations/?format=json&bot={bot_id}&ordering=-match&limit=50&offset={offset}",
            token,
        )
        results = page.get("results", [])
        if not results:
            break
        rows.extend(results)
        if not page.get("next"):
            break
        offset += 50

    # Fetch recent matches for timestamps & opponent names
    match_meta: dict[int, dict[str, Any]] = {}
    offset = 0
    while len(match_meta) < limit + 30:
        page = _api(
            f"matches/?format=json&bot={bot_id}&ordering=-id&limit=50&offset={offset}",
            token,
        )
        results = page.get("results", [])
        if not results:
            break
        stop = False
        for m in results:
            created = m.get("created") or ""
            if created and created < since_iso:
                stop = True
                continue
            match_meta[m["id"]] = m
        if stop or not page.get("next"):
            break
        offset += 50

    records: list[dict[str, Any]] = []
    for p in rows:
        mid = p.get("match")
        if mid not in match_meta:
            continue
        m = match_meta[mid]
        res = m.get("result") or {}
        rtype = res.get("type")
        if rtype not in ("Player1Win", "Player2Win", "Tie"):
            continue
        pnum = p.get("participant_number")
        b1, b2 = res.get("bot1_name", "?"), res.get("bot2_name", "?")
        opp = b2 if pnum == 1 else b1
        if rtype == "Tie":
            outcome = "T"
        elif (rtype == "Player1Win" and pnum == 1) or (rtype == "Player2Win" and pnum == 2):
            outcome = "W"
        else:
            outcome = "L"
        records.append({
            "match_id": mid,
            "created": m.get("created", ""),
            "opponent": opp,
            "outcome": outcome,
            "elo_change": p.get("elo_change"),
            "resultant_elo": p.get("resultant_elo"),
            "ranked": p.get("elo_change") is not None,
        })
    records.sort(key=lambda r: r["match_id"])
    return bot_name, records


def _summarize(recs: list[dict[str, Any]]) -> dict[str, Any]:
    ranked = [r for r in recs if r["ranked"]]
    w = sum(r["outcome"] == "W" for r in ranked)
    l = sum(r["outcome"] == "L" for r in ranked)
    t = sum(r["outcome"] == "T" for r in ranked)
    wr = w / max(1, w + l)
    elos = [r["resultant_elo"] for r in ranked if r["resultant_elo"] is not None]
    start_elo = (elos[0] - (ranked[0]["elo_change"] or 0)) if elos else None
    end_elo = elos[-1] if elos else None
    delta = (end_elo - start_elo) if (start_elo is not None and end_elo is not None) else 0
    return {
        "n": len(ranked),
        "w": w,
        "l": l,
        "t": t,
        "wr": wr,
        "start_elo": start_elo,
        "end_elo": end_elo,
        "delta": delta,
        "peak_elo": max(elos) if elos else None,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Online A/B comparison for Control vs Canary AI Arena bots")
    parser.add_argument("--control", type=int, required=True, help="Control (production) AI Arena bot ID")
    parser.add_argument("--canary", type=int, required=True, help="Canary (experimental) AI Arena bot ID")
    parser.add_argument("--since", type=str, default=None, help="UTC ISO timestamp (e.g. 2026-12-10T00:00:00Z)")
    parser.add_argument("--days", type=float, default=3.0, help="Lookback window in days if --since is omitted")
    parser.add_argument("--min-games", type=int, default=40, help="Min Canary ranked games required to PROMOTE")
    args = parser.parse_args()

    token = os.environ.get("AIARENA_API_TOKEN") or os.environ.get("AA_API_TOKEN")
    if not token:
        sys.exit("Set AIARENA_API_TOKEN (or AA_API_TOKEN) in environment.")

    since_iso = args.since or (
        datetime.now(timezone.utc) - timedelta(days=args.days)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")

    ctrl_name, ctrl_recs = _fetch_bot_matches(args.control, since_iso, token)
    can_name, can_recs = _fetch_bot_matches(args.canary, since_iso, token)
    cs = _summarize(ctrl_recs)
    bs = _summarize(can_recs)

    print(f"=== Online A/B Report (since {since_iso}) ===")
    print(f"  Control (A): {ctrl_name} (id={args.control})")
    print(f"  Canary  (B): {can_name} (id={args.canary})\n")

    print(f"{'Role':12s} | {'Bot':16s} | {'N':>4s} | {'W-L-T':>9s} | {'Win%':>6s} | {'Elo':>11s} | {'Delta':>6s}")
    print("-" * 78)
    for role, name, s in [("Control (A)", ctrl_name, cs), ("Canary  (B)", can_name, bs)]:
        elo_str = f"{s['start_elo']}->{s['end_elo']}" if s["end_elo"] is not None else "-"
        print(
            f"{role:12s} | {name:16s} | {s['n']:>4d} | "
            f"{s['w']:>2d}-{s['l']:>2d}-{s['t']:<2d} | {s['wr']:>5.1%} | {elo_str:>11s} | {s['delta']:>+6d}"
        )

    # Shared-opponent paired breakdown
    by_opp_a: dict[str, list[str]] = defaultdict(list)
    by_opp_b: dict[str, list[str]] = defaultdict(list)
    for r in ctrl_recs:
        if r["outcome"] in ("W", "L"):
            by_opp_a[r["opponent"]].append(r["outcome"])
    for r in can_recs:
        if r["outcome"] in ("W", "L"):
            by_opp_b[r["opponent"]].append(r["outcome"])

    shared = sorted(set(by_opp_a) & set(by_opp_b))
    shared_a_w = shared_a_n = shared_b_w = shared_b_n = 0
    if shared:
        print(f"\nShared opponents faced by BOTH bots ({len(shared)}):")
        print(f"  {'Opponent':22s} | {'Control (A)':>12s} | {'Canary (B)':>12s} | Diff")
        print("  " + "-" * 62)
        for opp in shared:
            aw = sum(x == "W" for x in by_opp_a[opp])
            an = len(by_opp_a[opp])
            bw = sum(x == "W" for x in by_opp_b[opp])
            bn = len(by_opp_b[opp])
            shared_a_w += aw
            shared_a_n += an
            shared_b_w += bw
            shared_b_n += bn
            diff = (bw / bn) - (aw / an)
            tag = f"{diff:+.0%}"
            print(f"  {opp:22s} | {aw:>2d}/{an:<2d} ({aw/an:>4.0%}) | {bw:>2d}/{bn:<2d} ({bw/bn:>4.0%}) | {tag}")
        a_sh_wr = shared_a_w / max(1, shared_a_n)
        b_sh_wr = shared_b_w / max(1, shared_b_n)
        print(f"\n  Shared-opponent aggregate: Control {shared_a_w}/{shared_a_n} ({a_sh_wr:.1%}) "
              f"vs Canary {shared_b_w}/{shared_b_n} ({b_sh_wr:.1%})  [delta {b_sh_wr - a_sh_wr:+.1%}]")
    else:
        a_sh_wr = cs["wr"]
        b_sh_wr = bs["wr"]
        print("\nShared opponents: none yet in this window.")

    # Direct Head-to-Head
    h2h = [r for r in can_recs if r["opponent"].lower() == ctrl_name.lower()]
    if h2h:
        hw = sum(r["outcome"] == "W" for r in h2h)
        hl = sum(r["outcome"] == "L" for r in h2h)
        print(f"  Direct H2H (Canary vs Control): {hw}W-{hl}L")

    # Verdict
    print("\n--- Verdict ---")
    if bs["n"] >= 15 and bs["wr"] < 0.35:
        print(f"  REJECT (early stop): Canary WR is {bs['wr']:.1%} over {bs['n']} ranked games (<35%).")
    elif bs["n"] < args.min_games:
        print(f"  KEEP RUNNING: Canary has {bs['n']}/{args.min_games} ranked games (need more sample before promoting).")
    else:
        # Two-proportion z-score on overall ranked WR
        p_pool = (cs["w"] + bs["w"]) / max(1, cs["w"] + cs["l"] + bs["w"] + bs["l"])
        se = math.sqrt(max(1e-9, p_pool * (1 - p_pool) * (1 / max(1, cs["w"] + cs["l"]) + 1 / max(1, bs["w"] + bs["l"]))))
        z = (bs["wr"] - cs["wr"]) / se
        elo_ok = (bs["end_elo"] or 0) >= (cs["end_elo"] or 0)
        if b_sh_wr >= a_sh_wr and elo_ok and bs["wr"] >= cs["wr"]:
            print(f"  PROMOTE: Canary beats Control on Elo ({bs['end_elo']} vs {cs['end_elo']}), "
                  f"overall WR ({bs['wr']:.1%} vs {cs['wr']:.1%}, z={z:+.2f}), and shared opponents ({b_sh_wr:.1%} vs {a_sh_wr:.1%}).")
        else:
            print(f"  REJECT / DO NOT PROMOTE: Canary trails Control (Elo {bs['end_elo']} vs {cs['end_elo']}, "
                  f"shared WR {b_sh_wr:.1%} vs {a_sh_wr:.1%}, z={z:+.2f}).")


if __name__ == "__main__":
    main()
