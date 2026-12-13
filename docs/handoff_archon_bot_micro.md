# Handoff: ArchonBot Micro Optimization

> **Origin:** Distilled from local AGY conversation `Archon Bot Micro` (`0b809451-c69f-429a-8d90-5aff201be610`) on 2026-12-13 before PC reformat.
> **Repo state at handoff:** `main` at `5cdd590` (includes PR #240 `978359d` and PR #268 `2671939`).
> **To resume in a new AGY session (local or remote):**
> *"Read `docs/handoff_archon_bot_micro.md` and let's continue working on ArchonBot's micro skills."*

---

## 1. Objective & Integrity Rules

Improve ArchonBot's StarCraft II micro skills (`archon/bot/skills/*.py` and shared micro utilities in `archon/bot/skills/base.py`) to maximize trade ratio against high-volume opponent armies (`--tier extreme` and `--enemy-scale` stress sweeps) while maintaining **zero regressions** across `standard`, `hard`, `elite`, and `combined_arms`.

- **No scenario hardcoding:** Never hardcode Micro Arena spawn coordinates, unit counts, or scripted timings — all improvements must be general-purpose micro logic.
- **Regression gate:** Keep `archon/benchmarks/micro_scores.json` unmodified as the baseline gate.

---

## 2. Current State (Completed & Merged)

- **PR #240 (`978359d`, merged to `main`):** Broad micro upgrade across `archon/bot/skills/*.py` (`48 files changed`, `201 passed, 265 subtests passed`).
  - Final polish fixed `carrier.py` (shared composite `81.38` vs `79.66` baseline, `+1.72`; restored `0.20/0.85` peel thresholds, `2.0s` Interceptor leash-kite window, and `shield >= 0.40` press vs `air_range >= 9` AA), `warp_prism.py` (100% pass including `100.00` on `warp_prism_immortal_vs_roaches`), and `archon.py` (`85.42` vs `zerglings_hydras`, `66.62` vs `muta_ling`, `87.50` on `elite`).
  - Packaged `ArchonBot.zip` via `scripts/create_ladder_zip.py` and uploaded to **ArchonBot (`bot-id 1529`)** on AI Arena (`HTTP 200`).
- **PR #268 (`2671939`, merged to `main`):** Follow-up Archon v2.27 5-pillar upgrade (L087–L090: Hallucination scout, BattleEval retreat, 2-base Zerg guard, gas balance).

---

## 3. Key Verification Commands (on a machine with headless SC2 installed)

Set `SC2PATH` to your headless StarCraft II directory (Linux SC2 `4.10.0` / `Base75689`):

```bash
# Run unit tests
pytest

# Non-regression gate across standard / hard / elite / combined_arms
SC2PATH=/path/to/StarCraftII python micro_arena/runner.py \
  --compare archon/benchmarks/micro_scores.json

# Extreme high-volume tier benchmark (21 extreme scenarios)
SC2PATH=/path/to/StarCraftII python micro_arena/runner.py \
  --tier extreme --json-out /tmp/extreme_after.json

# Enemy-scale stress sweeps (1.25x, 1.5x, 2.0x+)
SC2PATH=/path/to/StarCraftII python micro_arena/runner.py \
  --tier elite --enemy-scale 1.5 --json-out /tmp/sweep_1.5.json
```

### Packaging & Uploading to AI Arena (`bot-id 1529`)
```bash
python scripts/create_ladder_zip.py --bot archon --site-packages <path/to/site-packages>
python scripts/upload_to_aiarena.py --bot archon --bot-id 1529 --note "<short summary>"
```

*(Tip: When watching `Base75689` headless replays in a live `5.0.x` Battle.net client, use **Return to Score Screen / Exit Replay** between replays instead of quitting SC2 so Battle.net doesn't drop your login session; or render MP4s via `analysis/render_replay_video.py`.)*
