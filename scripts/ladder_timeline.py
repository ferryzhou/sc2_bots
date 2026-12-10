"""Print and optionally plot AI Arena Elo & win-rate timeline by uploaded bot version.

Reads upload timestamps from `<bot>/results/uploads.jsonl` (auto-recorded by
`scripts/upload_to_aiarena.py`), fetches recent ranked AI Arena matches, and
flags regression alerts when the latest upload drops below 35% WR or -20 Elo
over >= 10 ranked games.

Usage:
    AIARENA_API_TOKEN=... python scripts/ladder_timeline.py --bot phoenix --bot-id 772
    AIARENA_API_TOKEN=... python scripts/ladder_timeline.py --bot phoenix --bot-id 772 --limit 200 --plot elo.png
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from os import environ
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PST = timezone(timedelta(hours=-8))


def _api_get(url: str, token: str) -> dict:
    req = urllib.request.Request(url, headers={"Authorization": f"Token {token}"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())


def load_uploads(bot: str) -> list[dict]:
    path = REPO_ROOT / bot / "results" / "uploads.jsonl"
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    rows.sort(key=lambda r: r["timestamp_utc"])
    return rows


def fetch_ranked_timeline(token: str, bot_id: str, limit: int) -> tuple[int, list[dict]]:
    cp = _api_get(
        f"https://aiarena.net/api/competition-participations/?bot={bot_id}&ordering=-id&limit=1",
        token,
    ).get("results") or []
    cur_elo = cp[0]["elo"] if cp else 1600

    parts: list[dict] = []
    url: str | None = (
        f"https://aiarena.net/api/match-participations/?bot={bot_id}&ordering=-match&limit=100"
    )
    while url and len(parts) < limit:
        page = _api_get(url, token)
        parts.extend(page.get("results") or [])
        url = page.get("next")
    parts = parts[:limit]

    done = [
        p
        for p in parts
        if p.get("result") in ("win", "loss", "tie") and p.get("elo_change") is not None
    ]

    def _fetch_match(p: dict) -> dict | None:
        m = _api_get(f"https://aiarena.net/api/matches/{p['match']}/", token)
        started = m.get("started")
        if not started:
            return None
        return {
            "match": p["match"],
            "started_utc": started.replace("+00:00", "Z"),
            "result": p["result"],
            "elo_change": p["elo_change"],
            "cause": p.get("result_cause"),
        }

    with ThreadPoolExecutor(max_workers=8) as ex:
        rows = [r for r in ex.map(_fetch_match, done) if r is not None]

    rows.sort(key=lambda r: r["started_utc"])
    elo = cur_elo
    for r in reversed(rows):
        r["elo_after"] = elo
        elo -= r["elo_change"]
    return cur_elo, rows


def bucket_by_uploads(rows: list[dict], uploads: list[dict]) -> list[tuple[str, str, list[dict]]]:
    if not uploads:
        return [("all-matches", "", rows)]
    buckets: list[tuple[str, str, list[dict]]] = []
    first_ts = uploads[0]["timestamp_utc"]
    pre = [r for r in rows if r["started_utc"] < first_ts]
    if pre:
        buckets.append((f"before {uploads[0]['git_sha']}", "", pre))
    for i, up in enumerate(uploads):
        t0 = up["timestamp_utc"]
        t1 = uploads[i + 1]["timestamp_utc"] if i + 1 < len(uploads) else "9999-12-31T23:59:59Z"
        sub = [r for r in rows if t0 <= r["started_utc"] < t1]
        note = f" ({up['note']})" if up.get("note") else ""
        label = f"{up['git_sha']} @ {t0[:16]}Z{note}"
        buckets.append((label, t0, sub))
    return buckets


def plot_timeline(rows: list[dict], uploads: list[dict], out_path: Path, bot_id: str) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.dates as mdates
    import matplotlib.pyplot as plt

    xs = [datetime.fromisoformat(r["started_utc"].replace("Z", "+00:00")).astimezone(PST) for r in rows]
    ys = [r["elo_after"] for r in rows]
    peak_i = max(range(len(ys)), key=lambda i: ys[i])

    fig, ax = plt.subplots(figsize=(12, 5.0), dpi=140)
    ax.plot(xs, ys, color="#2563eb", linewidth=2.0)
    ax.fill_between(xs, min(ys) - 10, ys, color="#2563eb", alpha=0.08)
    ax.scatter([xs[peak_i]], [ys[peak_i]], color="#16a34a", s=55, zorder=5)
    ax.annotate(
        f"Peak: {ys[peak_i]}",
        (xs[peak_i], ys[peak_i]),
        xytext=(6, 6),
        textcoords="offset points",
        fontsize=9,
        fontweight="bold",
        color="#15803d",
    )
    ax.scatter([xs[-1]], [ys[-1]], color="#dc2626", s=55, zorder=5)
    ax.annotate(
        f"Current: {ys[-1]}",
        (xs[-1], ys[-1]),
        xytext=(-55, -14),
        textcoords="offset points",
        fontsize=9,
        fontweight="bold",
        color="#b91c1c",
    )
    for up in uploads:
        dt = datetime.fromisoformat(up["timestamp_utc"].replace("Z", "+00:00")).astimezone(PST)
        if xs[0] <= dt <= xs[-1]:
            ax.axvline(dt, color="#dc2626", linestyle="--", linewidth=1.2, alpha=0.75)
            ax.text(dt, min(ys) - 6, f" {up['git_sha']}", color="#dc2626", fontsize=8, va="bottom")
    ax.set_title(f"AI Arena Elo vs Bot Version (bot-id {bot_id}, {len(rows)} ranked matches)")
    ax.set_ylabel("Elo")
    ax.set_xlabel("Date (PST)")
    ax.set_ylim(min(ys) - 12, max(ys) + 14)
    ax.grid(True, alpha=0.25)
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %d"))
    fig.tight_layout()
    plt.savefig(out_path)
    print(f"Saved chart: {out_path}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bot", default="phoenix")
    parser.add_argument("--bot-id", default="772")
    parser.add_argument("--limit", type=int, default=150)
    parser.add_argument("--plot", default=None, help="optional PNG output path")
    args = parser.parse_args()

    token = environ.get("AIARENA_API_TOKEN")
    if not token:
        sys.exit("Set AIARENA_API_TOKEN")

    uploads = load_uploads(args.bot)
    cur_elo, rows = fetch_ranked_timeline(token, args.bot_id, args.limit)
    if not rows:
        sys.exit("No ranked matches found.")

    peak = max(r["elo_after"] for r in rows)
    start_elo = rows[0]["elo_after"] - rows[0]["elo_change"]
    print(f"Bot {args.bot} (id={args.bot_id}): {len(rows)} ranked matches | Elo {start_elo} -> {cur_elo} (Peak {peak})\n")
    print(f"{'Version Window':48s} | {'N':>3} | {'W-L-T':>8} | {'Win%':>6} | {'Elo':>11} | {'Delta':>6} | Status")
    print("-" * 106)

    buckets = bucket_by_uploads(rows, uploads)
    for i, (label, _, sub) in enumerate(buckets):
        if not sub:
            print(f"{label[:48]:48s} | {0:3d} | {'0-0-0':>8} | {'  -':>6} | {'     -':>11} | {'  -':>6} | awaiting games")
            continue
        w = sum(1 for r in sub if r["result"] == "win")
        l = sum(1 for r in sub if r["result"] == "loss")
        t = sum(1 for r in sub if r["result"] == "tie")
        e0 = sub[0]["elo_after"] - sub[0]["elo_change"]
        e1 = sub[-1]["elo_after"]
        delta = e1 - e0
        wr = 100.0 * w / max(w + l, 1)
        status = "OK"
        if (w + l) >= 10 and (wr < 35.0 or delta <= -20):
            status = "ROLLBACK ALERT"
        elif (w + l) < 10 and i == len(buckets) - 1:
            status = "canary (<10g)"
        print(f"{label[:48]:48s} | {len(sub):3d} | {w:2d}-{l:2d}-{t:<2d} | {wr:5.1f}% | {e0:4d}->{e1:4d} | {delta:+5d}  | {status}")

    if args.plot:
        plot_timeline(rows, uploads, Path(args.plot), args.bot_id)


if __name__ == "__main__":
    main()
