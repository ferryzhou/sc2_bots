# Handoff: SC2 Win Probability & Replay Analyzer

> **Origin:** Distilled from local AGY conversation `SC2 Win Probability` (`efd8b74e-e6e1-4b53-a6f6-30376138c5bb`) on 2026-12-13 before PC reformat.
> **Repo state at handoff:** `main` at `5cdd590` (after PR #269 `9707850`).
> **To resume in a new AGY session (local or remote):**
> *"Read `docs/handoff_sc2_win_probability.md` and let's continue working on the SC2 replay analyzer / win probability models."*

---

## 1. Current State & Architecture

The SC2 replay analyzer and live win-probability models live in `analysis/`:
- `analysis/replay_features.py` — feature extraction, leak flags, timeline snapshots (fixed for the `1.4x` Faster game-clock scaling so `pre-75%` and `T_end-60s` reflect the true final quarter of every match).
- `analysis/benchmark_analyzer.py` — 3-pillar online-only benchmark runner and 4-panel scorecard generator.
- `analysis/loss_analysis.py` — per-replay diagnostic report and root-cause leak breakdown.
- `analysis/render_replay_video.py` & `scripts/record_sc2_replay.sh` — replay video rendering utilities.

### Key Design Decisions Made
1. **Online-only clean benchmark dataset:** Zero local practice games and zero Blizzard A.I. games. Benchmark v4 uses **778 clean online 1v1 replays** (`500` AI Arena across `105+` bots from `1539–2347` Elo, plus `278` Spawning Tool pure 2-human pro replays; all 6 matchups covered: `PvT 195`, `PvZ 181`, `TvZ 159`, `PvP 100`, `TvT 82`, `ZvZ 60`).
2. **True `1.4x` game-clock fix:** Fixed a bug that previously truncated the final ~29% of every replay. Live Logistic + GBDT models were retrained on true `1.4x` game-clock timelines (`c048543`, PR #265) and again on the 778-replay pool (`4,336` snapshots: Log AUC `0.906`, GBDT AUC `0.945`, Ensemble AUC `0.933`).
3. **Pillar 2 replaced Elo with Actionable Mistake Impact (PR #269):** We explicitly rejected Elo correlation for Pillar 2 because Elo is an external rating label, not an actionable gameplay signal. Pillar 2 now measures **Expected Win% Cost (`Freq × ΔWR`)**, **Throw Explanation Coverage**, and **Win Audit** (sloppy-win detection) with zero Elo dependency.

---

## 2. Latest Benchmark Scorecard (v5 — 825 Online Replays)

### Pillar 1: Result-Blind, Time-Truncated Win Prediction (5-Fold CV)

| Horizon | N | Log AUC | GBDT AUC | Ens AUC | Ens Acc | Brier | Flags AUC |
|---|---:|---:|---:|---:|---:|---:|---:|
| `04:00` | 803 | 0.745 | 0.753 | **0.759** | 68.0% | 0.199 | 0.594 |
| `06:00` | 757 | 0.787 | 0.787 | **0.794** | 70.0% | 0.184 | 0.678 |
| `08:00` | 701 | 0.831 | 0.840 | **0.844** | 76.9% | 0.161 | 0.745 |
| `10:00` | 621 | 0.867 | 0.876 | **0.878** | 78.4% | 0.143 | 0.804 |
| **`pre-75%`** | **825** | **0.952** | **0.963** | **0.962** | **89.2%** | **0.078** | **0.901** |
| **`T_end-60s`** | **824** | **0.990** | **0.993** | **0.994** | **95.3%** | **0.033** | **0.970** |

- **By pool (`pre-75%` OOF AUC):** AI Arena (`n=500`) **0.996** (own-pool `0.997`); Human Pro (`n=325`) **0.828** (own-pool `0.832`, up from v4 `0.781`; `0.876` with `--with-actions`).
- **By matchup (`pre-75%`):** `TvT 0.996`, `PvP 0.980`, `PvT 0.975`, `PvZ 0.959`, `TvZ 0.915`, `ZvZ 0.913`.
- **Retrained live v5 models (`win_prob_weights.json` & `win_prob_gbdt.joblib`):** Trained on `825` clean online replays (`4,549` snapshots: Log AUC `0.905`, GBDT AUC `0.927`, Ens AUC `0.924`; `114 KB`).

### Pillar 2: Actionable Mistake Impact & Turning-Point Coverage (`1,650` Player-Games)

| Flag | Freq | WR w/ Flag | ΔWR vs 50% | Expected Impact |
|---|---:|---:|---:|---:|
| `POOR_TRADE` | 25.1% | 8.2% | -41.8% | **10.48 pp** |
| `WORKER_DEFICIT` | 27.1% | 16.1% | -33.9% | **9.18 pp** |
| `LATE_THIRD_BASE` | 18.8% | 25.8% | -24.2% | **4.55 pp** |
| `EARLY_WORKER_LOSS` | 5.8% | 15.8% | -34.2% | **1.97 pp** |
| `TECH_SPRAWL` | 4.9% | 18.5% | -31.5% | **1.55 pp** |
| `PROD_IDLE` | 3.9% | 10.8% | -39.2% | **1.55 pp** |
| `SUPPLY_OVERBUILD` | 8.0% | 35.6% | -14.4% | 1.15 pp |
| `LOW_SQ` | 4.6% | 28.9% | -21.1% | 0.97 pp |
| `SUPPLY_BLOCK` | 5.3% | 37.5% | -12.5% | 0.67 pp |
| `HIGH_BANK` | 3.1% | 35.3% | -14.7% | 0.45 pp |

- **Throw explanation coverage (loser peaked `>= 60%`):** **`201/203 (99.0%)`** had a concrete `>= 15%` turning-point drop or calibrated leak flag.
- **Win audit (`n=824`):** `53.5%` clean wins | `23.2%` wins with a `>= 15%` midgame blunder | `31.8%` wins with a leak flag.

### Pillar 3: Flag Calibration & Integrity
- **10 of 10 flags `SIGNAL`**, **0 `NEUTRAL`**, **0 `NOISY`**, **0 `INVERTED`**.
  - Top Loss/Win lifts: `POOR_TRADE` (`11.18x`), `PROD_IDLE` (`7.03x`), `EARLY_WORKER_LOSS` (`5.33x`), `WORKER_DEFICIT` (`5.21x`), `TECH_SPRAWL` (`4.40x`), `LATE_THIRD_BASE` (`2.88x`), `LOW_SQ` (`2.45x`), `HIGH_BANK` (`1.83x`), `SUPPLY_OVERBUILD` (`1.81x`), `SUPPLY_BLOCK` (`1.67x`).
- **Player-swap antisymmetry (`15` replays):** `max_err = 4.44e-16` (**PASS**).
- **Synthetic fault-injection recall:** `20/20 (100.0%)` across all 5 injected bugs.

---

## 3. Bot / AI Arena Operational Context

- **PhoenixBot (`bot-id 772`):** Reset `main` to `phoenix-iter56` (`27730a9`) with `BOT_VERSION` logging in PR #266 (`68d8824`) after an earlier regression cliff on PR #239 (`05949e7`).
- **Anti-regression guardrails (proposed, not yet committed as `AGENTS.md`):**
  1. Never overfit a race-wide default opening to one opponent (keep macro-safe defaults like `SafeExpandTerran`).
  2. Separate combat-micro PRs from opening/macro PRs.
  3. Always run `scripts/ab_gate.py` against the last proven good live SHA in `<bot>/results/uploads.jsonl` and `pytest <bot>/tests/test_invariants.py` before uploading.
  4. Monitor live uploads with `scripts/ladder_timeline.py`; roll back if `< 35%` WR or `<= -20` Elo over `>= 10` ranked games.

---

## 4. Final Completed `analysis/` Stack (PRs #273 – #327+)

All items below are merged to `main` (verified with `36+` passing `pytest analysis/tests/` invariants, bit-exact `0.0 ULP` player-swap antisymmetry via `_log_ratio`, `20/20` fault-injection recall, `0` sign-inverted causal bullets, and online-only replay pools):

| Component | File(s) | Verified Quality (`1,403` Online Replays, 5-Fold `GroupKFold`) |
|---|---|---|
| **Omniscient `v5` (+ Comp Counters, Cloak & Static Def)** | `analysis/replay_features.py`, `win_prob_model.py`, `win_prob_weights.json`, `win_prob_gbdt.joblib` | `0.9041` AI Arena AUC, `0.858–0.860` Human Pro `pre-75%`, bit-exact `0.0 ULP` player-swap antisymmetry, `predict_win_prob_batch()` (~100x faster) |
| **Live FoW `fow_v3` & `fow_scout`** | `analysis/fow_win_prob.py`, `fow_win_prob_gbdt.joblib`, `fow_scout_win_prob_gbdt.joblib` | Zero-scouting: `0.8853` AI Arena AUC (`0.0070` ECE). With 60s-lagged `scout_intel`: **`0.9032` AI Arena AUC (`99.9%` of oracle)**, `0.0055` overall ECE (`<1 ms`) |
| **Layer 1: Army Style Director v2** | `analysis/army_style_eval.py`, `army_style_director.joblib` | 4 race-specific army styles/race + Empirical-Bayes shrinkage (`k=600`) + `1.5 pp` transition hysteresis (`-15 to -21 pp` less flip-flopping); DR-OPE Protoss `+1.65 pp (z=3.45)`, Terran `+2.60 pp (z=7.52)`, Zerg `+0.57 pp` |
| **Layer 2: Simultaneous Macro/Tempo Levers v2** | `analysis/multilabel_macro.py`, `multilabel_macro_director.joblib` | 5 simultaneous binary levers (`EXPAND`, `UPGRADE` 180s, `SCOUT` w/ `scout_age_sec>=45s` gate, `HARASS`, `FULL_ATTACK` > `HARASS`); DR-ATE `HARASS +2.71 pp`, `FULL_ATTACK +2.65 pp`, `EXPAND +1.65 pp`, `SCOUT +0.45 pp` AA |
| **Unified Game Coach + HTML Viewer + Batch CLI** | `analysis/game_coach.py`, `coach_viewer.py`, `batch_coach.py` | Combines `v5` turning points, fight-by-fight combat breakdown, Layer 1 style transitions, Layer 2 missed levers, synchronized 5-chart interactive HTML viewer, and 1-command AI Arena batch audit |
| **Dense RL Shaping & Error Audit** | `analysis/shaping.py`, `analysis/error_audit.py` | Frozen Ng–Harada–Russell potential shaping (`win_prob`/`logit`), exact telescoping & zero-sum; `69.9%` of confident misses are genuine future throws/base-races |
| **Repo Guardrails & Skills** | `AGENTS.md`, `.agents/skills/sc2-replay-analysis/SKILL.md`, `docs/fow_bot_integration.md` | Machine-portable skills & mandatory anti-regression / analyzer invariants |

---

## 5. Fresh Ladder Coaching Findings & Copy-Paste Bot-Dev Prompts

From our latest `batch_coach.py` audit across live AI Arena ranked games:
- **PhoenixBot (`bot-id 772` / `lishimin`):** `7W–11L (38.9% WR)`, `4` throws (`peak 70–96%`). Top leaks: stuck on `GATEWAY_CORE` vs Terran `BIO_MEDIVAC` / `AIR_HARASS_BC` (`5/6` PvT losses), `66` missed `HARASS` + `42` missed `FULL_ATTACK` windows, floating `5k–10k` bank in late game (`#5208588`), and `10/11` losses with `>=90s` stale intel.
- **ArchonBot (`bot-id 1529`):** `8W–11L (42.1% WR)`, **`9/11` losses were throws (`peak 68–79%`)**. Top leaks: **`19` unforced greed-expands while behind/under attack**, early `30–46%` supply block delaying the `7:00` defense hold (`#5207258`: lost 19 workers at `7:00→9:00`), and `74` missed `HARASS` windows.

### Ready-to-Paste Prompt — New `phoenix/` Conversation
> *"Read `AGENTS.md`, `.agents/skills/sc2-replay-analysis/SKILL.md`, `docs/fow_bot_integration.md`, and `docs/phoenix_throw_forensics.md`. Run `python analysis/batch_coach.py --bot-id 772 --bot-name PhoenixBot --limit 30 --out-html /tmp/phoenix_coach.html` to inspect the latest ladder losses, then propose and implement one isolated macro/comp-transition PR (fixing late-game `GATEWAY_CORE` freeze vs Terran `BIO`/`AIR_HARASS_BC` + `5k+` bank dumping, or wiring `v_fow` + Layer 2 `HARASS`/`FULL_ATTACK` in shadow mode). A/B-gate with `scripts/ab_gate.py` against the last proven SHA in `phoenix/results/uploads.jsonl` before uploading."*

### Ready-to-Paste Prompt — New `archon/` Conversation
> *"Read `AGENTS.md`, `.agents/skills/sc2-replay-analysis/SKILL.md`, and `docs/fow_bot_integration.md`. Run `python analysis/batch_coach.py --bot-id 1529 --bot-name ArchonBot --limit 30 --out-html /tmp/archon_coach.html` to inspect the latest throws (9/11 losses peaked at 68–79% then collapsed). Fix the top two systemic leaks in isolated PRs: (1) block greed-expanding when behind/under attack (`v_fow < 0.35` or home threat active), and (2) fix the 3:00–4:30 supply-block delay before the 7:00 PvT defense hold. Verify with `pytest archon/tests/` and `scripts/ab_gate.py` without touching `phoenix/`."*

