---
name: aiarena-release
description: >-
  Safely A/B-gate, package, upload, canary-test, monitor, and roll back SC2 bots
  on AI Arena using scripts/ab_gate.py, scripts/upload_to_aiarena.py,
  scripts/request_matches.py, and scripts/ladder_timeline.py. Use when preparing
  a bot upload, checking online Elo regressions, or rolling back a ladder build.
---

# AI Arena Safe Release & Rollback Runbook

## Guardrails
- **Never overfit a race-wide default opening to one opponent.** Keep macro-safe defaults (e.g., `SafeExpandTerran`) and handle opponent-specific rushes via scouting reactions.
- **Separate micro PRs from opening/macro PRs.** Keep pure combat-micro upgrades separate from build-order or expansion-reserve changes so regressions can be isolated cleanly.
- **Always A/B-gate against the last proven good live commit** in `<bot>/results/uploads.jsonl` (never against an unverified or already-regressed commit).
- **Enforce invariant budgets:** Keep all `phoenix/bot/*.py` methods `<= 125` lines and define all `self._*` attributes on `PhoenixBot.__init__`.

## 1. Pre-Upload Gate (Required)
Run unit invariant tests and the multi-race A/B benchmark against the live commit recorded in `<bot>/results/uploads.jsonl`:
```bash
/home/ferryzhou/venv/bin/python scripts/ab_gate.py --bot phoenix --concurrency 2 --timeout 1000
```
- Only proceed on `GATE PASS` (`candidate_wins >= baseline_wins` and `0` W→L regressions).
- Inspect any candidate loss replays with `analysis/loss_analysis.py` to confirm no new `ROBO_IDLE`, `LATE_THIRD_BASE`, or worker-count regressions.

## 2. Package & Upload
Merge to `main` via PR first, fast-forward local `main`, then package and upload (automatically appends `{timestamp_utc, git_sha, elo_before}` to `<bot>/results/uploads.jsonl`):
```bash
/home/ferryzhou/venv/bin/python scripts/create_ladder_zip.py --bot phoenix \
  --site-packages /home/ferryzhou/venv/lib/python3.12/site-packages
/home/ferryzhou/venv/bin/python scripts/upload_to_aiarena.py \
  --bot phoenix --bot-id 772 --note "<short summary>"
```

## 3. Post-Upload Canary & Monitoring
Optional fast canary against diverse ladder opponents:
```bash
/home/ferryzhou/venv/bin/python scripts/request_matches.py \
  --opponent taric yenniku Citadel Copycat Liquid --games 1
```
Check version-by-version Elo and rollback alerts:
```bash
/home/ferryzhou/venv/bin/python scripts/ladder_timeline.py --bot phoenix --bot-id 772 --plot elo.png
```
Pull recent ladder loss replays for root-cause analysis:
```bash
/home/ferryzhou/venv/bin/python harness/ladder_replays.py --bot-id 772 --losses-only --limit 8
```

## 4. Fast Rollback (On `ROLLBACK ALERT`)
If `ladder_timeline.py` flags `ROLLBACK ALERT` (`< 35%` WR or `<= -20` Elo over `>= 10` ranked games), package and upload the previous proven SHA from `<bot>/results/uploads.jsonl` in a clean detached worktree, then sync `main` via a revert PR:
```bash
git worktree add --detach /tmp/sc2_rollback <PROVEN_SHA>
(cd /tmp/sc2_rollback && \
  /home/ferryzhou/venv/bin/python scripts/create_ladder_zip.py --bot phoenix \
    --site-packages /home/ferryzhou/venv/lib/python3.12/site-packages && \
  /home/ferryzhou/venv/bin/python scripts/upload_to_aiarena.py \
    --bot phoenix --bot-id 772 --note "rollback to <PROVEN_SHA>")
git worktree remove --force /tmp/sc2_rollback
```
