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

## 2. Latest Benchmark Scorecard (v4 — 778 Online Replays)

### Pillar 1: Result-Blind, Time-Truncated Win Prediction (5-Fold CV)

| Horizon | N | Log AUC | GBDT AUC | Ens AUC | Ens Acc | Brier | Flags AUC |
|---|---:|---:|---:|---:|---:|---:|---:|
| `04:00` | 766 | 0.731 | 0.722 | **0.739** | 67.2% | 0.205 | 0.520 |
| `06:00` | 723 | 0.761 | **0.782** | **0.782** | 69.7% | 0.190 | 0.627 |
| `08:00` | 670 | 0.846 | 0.843 | **0.854** | 77.0% | 0.157 | 0.727 |
| `10:00` | 612 | 0.888 | 0.883 | **0.892** | 80.6% | 0.135 | 0.807 |
| **`pre-75%`** | **778** | **0.957** | **0.969** | **0.968** | **90.5%** | **0.071** | **0.903** |
| **`T_end-60s`** | **777** | **0.991** | **0.997** | **0.996** | **97.2%** | **0.025** | **0.978** |

- **By pool (`pre-75%` OOF AUC):** AI Arena (`n=500`) **0.997** (own-pool `0.997`); Human Pro (`n=278`) **0.824** (own-pool `0.781`).
- **By matchup (`pre-75%`):** `TvT 0.999`, `PvT 0.984`, `PvZ 0.973`, `PvP 0.971`, `ZvZ 0.937`, `TvZ 0.926`.

### Pillar 2: Actionable Mistake Impact & Turning-Point Coverage (`1,556` Player-Games)

| Flag | Freq | WR w/ Flag | ΔWR vs 50% | Expected Impact |
|---|---:|---:|---:|---:|
| `POOR_TRADE` | 24.3% | 9.5% | -40.5% | **9.83 pp** |
| `WORKER_DEFICIT` | 28.0% | 15.2% | -34.8% | **9.74 pp** |
| `LATE_THIRD_BASE` | 19.7% | 25.7% | -24.3% | **4.79 pp** |
| `TECH_SPRAWL` | 5.7% | 10.2% | -39.8% | **2.25 pp** |
| `EARLY_WORKER_LOSS` | 4.5% | 11.4% | -38.6% | **1.74 pp** |
| `PROD_IDLE` | 4.3% | 11.9% | -38.1% | **1.64 pp** |
| `SUPPLY_OVERBUILD` | 10.2% | 36.1% | -13.9% | 1.41 pp |
| `HIGH_BANK` | 4.2% | 35.4% | -14.6% | 0.61 pp |
| `LOW_SQ` | 2.6% | 37.5% | -12.5% | 0.32 pp |
| `SUPPLY_BLOCK` | 12.0% | 47.8% | -2.2% | 0.26 pp |

- **Throw explanation coverage (loser peaked `>= 60%`):** **`181/184 (98.4%)`** had a concrete `>= 15%` turning-point drop or calibrated leak flag.
- **Win audit (`n=777`):** `49.8%` clean wins | `25.1%` wins with a `>= 15%` midgame blunder | `37.2%` wins with a leak flag.

### Pillar 3: Flag Calibration & Integrity
- **9 of 10 flags `SIGNAL`**, 1 `NEUTRAL` (`SUPPLY_BLOCK`, Loss/Win `1.09x`), **0 `NOISY`**, **0 `INVERTED`**.
  - Top Loss/Win lifts: `POOR_TRADE` (`9.50x`), `TECH_SPRAWL` (`8.78x`), `EARLY_WORKER_LOSS` (`7.75x`), `PROD_IDLE` (`7.38x`), `WORKER_DEFICIT` (`5.59x`), `LATE_THIRD_BASE` (`2.89x`).
- **Player-swap antisymmetry (`15` replays):** `max_err = 8.88e-16` (**PASS**).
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

## 4. Open / Suggested Next Steps

1. **Human Pro generalization gap (v5 implemented — retrain combined pool next):**
   - Fixed missing army/morph unit costs in `analysis/loss_analysis.py` (`Disruptor`, `SiegeTankSieged`, `LiberatorAG`, `WidowMineBurrowed`, `HellionTank`, `WarpPrismPhasing`, `VikingAssault`, `ThorAP`, `LurkerMPBurrowed`, `GhostAlternate`) and filtered cosmetic `RewardDance*` / `GameHeart*` upgrades in `analysis/replay_features.py`.
   - Added 14 exact-antisymmetric v5 features (`log_total_wealth_ratio`, `log_eco_val_ratio`, `log_food_made_ratio`, `log_army_supply_ratio`, `delta_log_net_worth_120s`, `delta_net_worth_120s`, `net_worth_drawdown`, `retention_ratio`, engine `army_trade_eng`, 60s army/eco trade), tightened Logistic L2 (`C=0.02` + antisymmetric augmentation) & GBDT (`max_depth=3, lr=0.03, l2=4.0`), and shifted ensemble blend to `0.30 Log + 0.70 GBDT`.
   - On 325 clean Spawning Tool pro replays (5-fold CV @ `pre-75%`):
     - `load_level=3`: Log `0.816 -> 0.832`, Ens `0.859 -> 0.865`, `PvT 0.810 -> 0.840`, `ZvZ 0.859 -> 0.876`, antisymmetry `2.50e-16`, fault injection `20/20`.
     - `load_level=4 (--with-actions)`: Log `0.840`, GBDT `0.873`, Ens **`0.876`** (Brier `0.145`; `04:00` `0.623 -> 0.675`, `PvT 0.854`, `PvP 0.892`, `ZvZ 0.891`; surprise throws `>=70%` cut from `36 -> 27`).
   - *Next:* Re-fetch AI Arena replays (note: AI Arena expects `Authorization: Token <token>`) and run `win_prob_model.py --train --pool aa:... --pool human:...` to update `win_prob_weights.json` & `win_prob_gbdt.joblib` to v5 on the full combined pool (existing v4 weights remain 100% backwards-compatible in the meantime).
2. **`SUPPLY_BLOCK` flag (calibrated — `0.97x NEUTRAL -> 2.42x SIGNAL`):** Tightened trigger in `analysis/replay_features.py` from `supply_block_frac >= 0.12` (which fired on `31.7%` of Zerg pro wins due to brief overlord caps) to `supply_block_frac >= 0.20 or supply_block_max_streak_sec >= 60.0` (100% opponent-blind). On 325 Human Pro replays: TopWins `20.3% -> 3.7%`, Losses `8.9%`, Loss/Win **`2.42x SIGNAL`** across all 3 races (`P 2.14x`, `T 3.06x`, `Z 2.39x`), Expected Impact `0.00 pp -> 1.31 pp` (#3 leak flag), `Flags AUC @ pre-75%` `0.709 -> 0.731`, fault-injection recall `20/20 (100%)`.
3. **Replay dataset on new PC / remote:** Raw `.SC2Replay` files in `results/` are gitignored and not in Git; re-fetch AI Arena replays via `harness/ladder_replays.py` (or the benchmark fetcher scripts in `analysis/` / `scripts/`) when running benchmarks on a fresh machine.
4. **Optional workspace guardrails:** Create `AGENTS.md` and `.agents/skills/aiarena-release/SKILL.md` in the repo if you want the anti-regression release rules enforced automatically on every machine.
