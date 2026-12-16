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

## 4. Completed Suite & Live Bot Handoff (PRs #273 – #303+)

All items below are merged to `main` (verified with `25/25` passing `pytest analysis/tests/` invariants, `max_err = 4.44e-16` antisymmetry, `20/20` fault-injection recall, `0` sign-inverted causal bullets, and online-only replay pools):

| Component | File(s) | Verified Quality (5-Fold `GroupKFold` OOF) |
|---|---|---|
| **Omniscient `v5` (+ Comp Counters)** | `analysis/win_prob_model.py`, `win_prob_weights.json`, `win_prob_gbdt.joblib` | Retrained on `1,222` online replays with 5 exact-antisymmetric composition hard-counters: `pre-75%` **Human Pro `0.860`** (`+3.2 pp`), **AI Arena `0.999`**, **`TvZ 0.948`** (`+3.3 pp`); `predict_win_prob_batch()` (~100x faster) |
| **Action-Aware `v5`** | `analysis/win_prob_actions_gbdt.joblib` (`--with-actions`) | `0.922` GBDT AUC on action-bearing games (`load_level=4`) |
| **Live FoW `fow_v3` & `fow_scout_v1`** | `analysis/fow_win_prob.py`, `fow_win_prob_gbdt.joblib`, `fow_scout_win_prob_gbdt.joblib` | Zero-scouting `fow_v3`: `0.888` AI Arena AUC (`0.0082` ECE). With optional 60s-lagged `scout_intel` (`fow_scout_v1`, `1,403` replays): **`0.9018` AI Arena AUC (`99.6%` of oracle)**, **`+3.05 pp` late game**, **`0.0030` ECE** (`<1 ms`) |
| **Live FoW Macro Policy `v2`** | `analysis/fow_macro_policy.py`, `fow_macro_q.joblib` (`220 KB`) | `120s` horizon + live power-spike timing features; DR-OPE `q_gated` **`+1.19 ± 0.26 pp` (`z=4.56`)** overall, **`+1.22 pp` (`z=3.56`)** AI Arena; `q_macro_only` **`+0.86 pp` (`z=3.43`)** |
| **Doubly Robust Macro $Q(s, a)$** | `analysis/macro_decision_eval.py`, `analysis/horizon_ablation.py` | 9-matchup DR tables + overlap-free binary DR ATEs + 5-horizon (`60s–terminal`) & power-spike timing ablation (`ATTACK` jumps `+1.63 → +4.51 pp` on fresh splash/Medivac spike) |
| **Dense RL Shaping API** | `analysis/shaping.py`, `analysis/tests/test_shaping.py` | Frozen Ng–Harada–Russell potential-based shaping (`win_prob` & `logit` modes), exact telescoping & P1↔P2 zero-sum |
| **Error & Calibration Audit** | `analysis/error_audit.py` | Per-matchup AUC (`PvP 0.881` → `TvZ 0.830`); `69.9%` of confident misses (`|y-p|>0.70`) are real future throws/base-races, only `7.4%` final-minute upsets |
| **Repo Guardrails & Skills** | `AGENTS.md`, `.agents/skills/sc2-replay-analysis/SKILL.md`, `.agents/skills/aiarena-release/SKILL.md` | Machine-portable skills & mandatory anti-regression / analyzer invariants |

### Ready-to-Execute Next Steps (in Separate Bot-Dev Conversations)
1. **PhoenixBot (`phoenix/`):** Follow [`docs/phoenix_throw_forensics.md`](phoenix_throw_forensics.md) to implement & A/B-gate the 3 isolated throw fixes (tech-sprawl/HT gating, `Charge`-first / `DESIRED_UPGRADES` fix, 3+ base front Shield Batteries).
2. **Live Bot & RL Integration (`phoenix/`, `archon/`, `overmind/`):** Follow [`docs/fow_bot_integration.md`](fow_bot_integration.md) to wire `predict_fow_win_prob`, `recommend_macro_action` (`q_gated` / `q_macro_only`), and `compute_replay_shaping` into live A/B-gated experiments.
3. **Replay dataset on fresh machines:** Raw `.SC2Replay` files are gitignored; re-fetch AI Arena replays via `harness/ladder_replays.py` (or `analysis/aa_download.py`) and Human Pro replays via `analysis/spawningtool_download.py`.
