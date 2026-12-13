#!/usr/bin/env python3
"""Version stamping, release tagging, and one-command rollback for PhoenixBot."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
PHOENIX_DIR = REPO_ROOT / "phoenix"
VERSION_FILE = PHOENIX_DIR / "bot" / "version.py"
RELEASES_FILE = PHOENIX_DIR / "RELEASES.jsonl"


def _git(*args: str) -> str:
    res = subprocess.run(
        ["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, check=True
    )
    return res.stdout.strip()


def _md5(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def cmd_list(_args: argparse.Namespace) -> None:
    if not RELEASES_FILE.exists():
        print("No releases recorded yet.")
        return
    print(f"{'Tag':<16} {'Version':<18} {'SHA':<9} {'Uploaded (UTC)':<22} {'MD5':<10} Notes")
    print("-" * 100)
    for line in RELEASES_FILE.read_text().splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        print(
            f"{str(r.get('git_tag') or '-'):<16} "
            f"{str(r.get('version') or '-'):<18} "
            f"{str(r.get('git_sha') or '-'):<9} "
            f"{str(r.get('uploaded_at') or '-'):<22} "
            f"{str(r.get('zip_md5') or '-')[:8]:<10} "
            f"{r.get('notes', '')}"
        )


def cmd_stamp(args: argparse.Namespace) -> None:
    sha = args.sha or _git("rev-parse", "--short", "HEAD")
    version = f"iter{args.iter}-{sha}"
    VERSION_FILE.write_text(
        '"""PhoenixBot release version metadata stamped on every AI Arena upload."""\n\n'
        f"BOT_ITER: int = {args.iter}\n"
        f'GIT_SHA: str = "{sha}"\n'
        f'BOT_VERSION: str = f"iter{{BOT_ITER}}-{{GIT_SHA}}"\n'
    )
    print(f"Stamped {VERSION_FILE.relative_to(REPO_ROOT)} -> {version}")


def cmd_record(args: argparse.Namespace) -> None:
    sha = args.sha or _git("rev-parse", "--short", "HEAD")
    tag = f"phoenix-iter{args.iter}"
    version = f"iter{args.iter}-{sha}"
    zip_md5 = _md5(Path(args.zip_path)) if args.zip_path else None
    entry = {
        "uploaded_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "iter": args.iter,
        "version": version,
        "git_sha": sha,
        "git_tag": tag,
        "bot_id": args.bot_id,
        "zip_md5": zip_md5,
        "notes": args.notes or "",
    }
    with RELEASES_FILE.open("a") as f:
        f.write(json.dumps(entry) + "\n")
    if args.tag:
        subprocess.run(
            ["git", "tag", "-f", "-a", tag, sha, "-m", f"PhoenixBot {version}: {args.notes or ''}"],
            cwd=REPO_ROOT,
            check=True,
        )
        print(f"Tagged {tag} -> {sha}")
    print(f"Recorded release {version} in {RELEASES_FILE.relative_to(REPO_ROOT)}")


def cmd_revert(args: argparse.Namespace) -> None:
    target = args.to
    # Resolve iter number like "56" -> "phoenix-iter56" if needed
    if target.isdigit():
        target = f"phoenix-iter{target}"
    # Verify git ref exists
    sha = _git("rev-parse", "--short", target)
    if args.dry_run:
        print(f"[dry-run] Would restore phoenix/ to {target} ({sha}):")
        print(f"  git checkout {target} -- phoenix/")
        return
    subprocess.run(["git", "checkout", target, "--", "phoenix/"], cwd=REPO_ROOT, check=True)
    print(f"Restored phoenix/ working tree to {target} ({sha}).")
    print("Review with `git status` and commit/PR when ready.")


def main() -> int:
    p = argparse.ArgumentParser(description="PhoenixBot version stamping, release ledger & rollback")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="List recorded PhoenixBot releases").set_defaults(func=cmd_list)

    p_stamp = sub.add_parser("stamp", help="Stamp phoenix/bot/version.py with iter & git SHA")
    p_stamp.add_argument("--iter", type=int, required=True)
    p_stamp.add_argument("--sha", type=str, default=None)
    p_stamp.set_defaults(func=cmd_stamp)

    p_rec = sub.add_parser("record", help="Record an AI Arena upload in RELEASES.jsonl and optionally tag")
    p_rec.add_argument("--iter", type=int, required=True)
    p_rec.add_argument("--sha", type=str, default=None)
    p_rec.add_argument("--zip-path", type=str, default=None)
    p_rec.add_argument("--bot-id", type=int, default=772)
    p_rec.add_argument("--notes", type=str, default="")
    p_rec.add_argument("--tag", action="store_true", help="Create annotated git tag phoenix-iter<N>")
    p_rec.set_defaults(func=cmd_record)

    p_rev = sub.add_parser("revert", help="Restore phoenix/ to any tagged release or commit SHA")
    p_rev.add_argument("--to", required=True, help="Tag (e.g. phoenix-iter56), iter number (e.g. 56), or git SHA")
    p_rev.add_argument("--dry-run", action="store_true")
    p_rev.set_defaults(func=cmd_revert)

    args = p.parse_args()
    args.func(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
