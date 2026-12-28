---
name: sc2-replay-analysis
description: >-
  Run result-blind SC2 replay forensics, v5 win-probability curves, causal
  win/loss attribution, and ladder throw investigations using
  analysis/replay_features.py, analysis/win_prob_model.py,
  analysis/loss_analysis.py, and analysis/benchmark_analyzer.py. Use when
  diagnosing bot losses or throws, auditing AI Arena replays, comparing bots vs
  human pros, or modifying/retraining the replay analyzer.
---

# SC2 Replay Analysis & Throw Forensics Runbook (`v5`)

Use this skill whenever diagnosing StarCraft II replays, auditing AI Arena ladder performance, investigating throws (`peak win_prob >= 60%` in losses), or modifying/retraining the `analysis/` suite.

Set `PYTHON` to the virtualenv containing `sc2reader`, `scikit-learn`, `numpy`, `scipy`, `joblib`, `matplotlib`, and `pytest` (e.g. `PYTHON=${VENV:-.venv}/bin/python`).

---

## 1. Single-Replay Causal Forensics

Print full minute-by-minute win-probability trajectory, pillar attribution (`Economy`, `Army`, `Trades`, `Tech`, `Execution`), turning points, and sign-consistent `What went RIGHT / WRONG` bullets:
```bash
$PYTHON analysis/win_prob_model.py --explain <path/to/replay.SC2Replay> --pid <1|2>
```

For deep macro/combat forensics and a 6-panel metrics PNG:
```bash
$PYTHON analysis/loss_analysis.py <path/to/replay.SC2Replay> <1|2> --plot /tmp/loss_dashboard.png
```

Enable optional `load_level=4` APM/EPM/camera action features (uses `analysis/win_prob_actions_gbdt.joblib`; slower parse):
```bash
$PYTHON analysis/win_prob_model.py --explain <path/to/replay.SC2Replay> --pid <1|2> --with-actions
```

---

## 2. Batch Ladder Audit & Throw Forensics (`peak >= 60%`)

### Downloading AI Arena Replays
- Use `harness/ladder_replays.py --bot-id <ID> --limit <N>` (or query `https://aiarena.net/api/match-participations/?bot=<ID>`).
- **Auth gotcha:** AI Arena's REST API requires `Authorization: Token <token>` (not `Bearer`). Never print, log, or commit `$AIARENA_API_TOKEN` or raw `.SC2Replay` files.
- **`our_pid` mapping gotcha:** Always match by the bot's **ladder handle**, not just its repo folder name:
  - PhoenixBot (`bot-id 772`) plays on AI Arena as **`lishimin`**.
  - ArchonBot (`bot-id 1529`) plays on AI Arena as **`ArchonBot`**.
  - Verify `our_pid` against `bot1`/`bot2` names from match metadata (`p1` vs `p2`), never fall back blindly to `pid=2`.

### Programmatic 30-Second Throw Detection
```python
from analysis import replay_features as rf, win_prob_model as wpm

ev = rf.load_replay_events(replay_path)  # default load_level=3 (fast)
# ev["length"] = duration in seconds
# ev["players"][pid]["race"] = 'P' | 'T' | 'Z'
# ev["units"] = {uid: [pid, unit_name, born_sec, died_sec]}
# ev["upgrades"][pid] = [(sec, upgrade_name), ...]

times = range(60, int(ev["length"]) + 1, 30)
curve = []
for t in times:
    pair = rf.extract_pair_at(ev, t)
    prob = float(wpm.predict_win_prob(
        pair["diff"], our_pid=our_pid, context=pair.get("context")
    ))
    curve.append((t, prob, pair[f"p{our_pid}"], pair[f"p{3 - our_pid}"]))

peak_t, peak_p, _, _ = max(curve, key=lambda x: x[1])
is_throw = (not our_won) and (peak_p >= 0.60)
```

- **Multiprocessing pitfall (mandatory):** Never call `wpm.predict_win_prob()` inside forked `ProcessPoolExecutor` workers — `HistGradientBoostingClassifier` + OpenMP deadlocks on fork. Parse replays (`rf.load_replay_events` + `rf.extract_pair_at`) in worker processes, then score in the main process using vectorized `wpm.predict_win_prob_batch(diffs, pids, contexts)` (~100x faster than row-by-row calls).
- **Collapse diagnosis workflow:**
  1. For each throw (`not won` and `peak_p >= 0.60`), inspect the 30-second drop window (`peak_t` → `p < 20%`).
  2. Compare `our_s["army_val"]` vs `opp_s["army_val"]` and `our_s["tech_val"]` vs `opp_s["tech_val"]` alongside `workers`, `bases`, and upgrade completion timestamps (`ev["upgrades"][our_pid]`).
  3. Cross-check flags (`TECH_SPRAWL`, `SUPPLY_BLOCK`, `BAD_ENGAGEMENT_OR_MICRO`, `UNDEFENDED_HARASS_OR_BASE_SNIPE`, `POOR_TRADE`) against the bot's actual source code (`<bot>/bot/macro.py`, `production.py`, `strategy.py`, `micro.py`) before proposing any fix.

---

## 3. Decision-Analysis, Fog-of-War, RL Shaping, & Error Audits

- **Dense RL Reward Shaping (`analysis/shaping.py`):** Frozen Ng–Harada–Russell potential-based shaping $F(s_t, s_{t+1}) = \gamma \Phi(s_{t+1}) - \Phi(s_t)$ (`mode="win_prob"` or `"logit"`), ready for offline/online RL pipelines (`overmind/`):
  ```python
  from analysis.shaping import compute_replay_shaping, shaping_reward
  traj = compute_replay_shaping("game.SC2Replay", our_pid=1, step_sec=15, gamma=0.99)
  ```
- **Fog-of-War Value Model (`analysis/fow_win_prob.py` + `fow_win_prob_gbdt.joblib` / `fow_scout_win_prob_gbdt.joblib`):** Strictly live-observable win probability (`0.888` AI Arena AUC without scouting; **`0.9018` AI Arena AUC = `99.6%` of oracle, `0.0030` ECE** when `scout_intel` is passed):
  ```python
  from analysis.fow_win_prob import predict_fow_win_prob
  p_live = predict_fow_win_prob(
      self_snap,
      time_sec=420.0,
      opp_race="T",
      scout_intel={"scouted_enemy_bases": 2, "scouted_enemy_tech_tier": 2, "scouted_army_val_lag60": 1400},
  )
  ```
- **Propensity-Adjusted (Doubly Robust) Macro Decision $Q(s, a)$ (`analysis/macro_decision_eval.py`):** Estimates state-conditioned and DR-debiased 90-second value lift across `EXPAND`, `ADD_TECH`, `ATTACK`, and `BUILD_ARMY`, including per-matchup splits:
  ```bash
  $PYTHON analysis/macro_decision_eval.py --pool aa:<aa_dir> --pool human:<human_dir> --workers 4
  ```
- **Unified Post-Game SC2 Replay Coach, Combat Win Predictor v2, Throw Metrics & Batch Ladder Audit (`analysis/game_coach.py`, `analysis/combat_model.py`, `analysis/coach_viewer.py`, `analysis/batch_coach.py`):**
  - **2D Mini SC2 Replay Player (client-side browser playback):** `https://ferryzhou.github.io/web-apps/sc2-replay-player/` — linked directly in every `coach_viewer.py` game header alongside the AI Arena match URL and `.SC2Replay` download link.
  - **Replay Combat Win Predictor v2 (`analysis/combat_model.py` + `combat_win_model.joblib`):** Omniscient (`0.8625` AI Arena AUC, `0.0161` ECE, exact `<1e-9` antisymmetry) + Fog-of-War (`0.8443` AI Arena AUC = `97.9%` of oracle). Plots the amber `Combat P(win)` trajectory curve alongside `v5` & `FoW`, separates `MICRO_THROW` vs `BAD_FIGHT_SELECTION` vs `MICRO_OUTPLAY`, and flags `BLINDSIDED_UNSCOUTED` traps.
  - **Domain-Routed `v5-bot` Win Probability (`--domain auto|bot|mixed`):** Bot replays (`aa_*`, `*_vs_*`, `AIE` maps) auto-route to the dedicated AI Arena calibrated `v5-bot` model (`win_prob_bot_weights.json` + `win_prob_bot_gbdt.joblib`, 800 replays / 8,716 balanced trajectory snapshots, exact-antisymmetric per-phase temperature calibration; `all` OOF AUC `0.8796` vs pooled `0.8619`, ECE `0.0256` vs `0.0325`, `pre75` AUC `0.9967`), while Human Pro/mixed replays keep using pooled `v5` (`win_prob_weights.json` + `win_prob_gbdt.joblib`).
  - **Throw Metrics & Loss Categories (`classify_throw()`):** Requires a **sustained lead** (`>=70%` over 2 consecutive 30s windows at `>=8:00`, `>=78%` sustained with `>=1,200` army, or `>=85%` peak at `>=8:00` with `>=2,000` army) before flagging a throw candidate. Separates `REAL_THROW` (`MICRO_OR_DIVE`, `WORKER_RAID`, `MACRO_FLOAT_OR_SB`, `BAD_ENGAGEMENT`) vs `MODEL_BLINDSPOT` (`COMP_COUNTER` / Paper-Tiger, `ECO_VS_ALLIN`, `BEHIND_IN_ECO`, `NOISE_OR_MACRO_DRIFT`) vs `OUTMACROED` (`OUTMACROED_ECO_DEFICIT`, `SLOW_BLEED_OR_OUTMACROED` — never counted as `REAL_THROW`). Also surfaces `MACRO_DEFICIT` coaching takeaways and `macro_summary`.
  - Single replay (text + PNG scorecard + fight-by-fight combat breakdown):
    ```bash
    $PYTHON analysis/game_coach.py <path/to/replay.SC2Replay> --player-name ArchonBot --domain auto --out-png /tmp/coach_card.png
    ```
  - Interactive multi-game HTML viewer (synchronized win-prob + Combat `P(win)` curve, macro telemetry, clickable fight breakdown, 2D Mini Replay Player & AI Arena links):
    ```bash
    $PYTHON analysis/coach_viewer.py --replay-dir /tmp/my_losses --limit 6 --out-html /tmp/coach_viewer.html
    ```
  - 1-command AI Arena live batch audit + Throw/Outmacroed Breakdown + Combat Model Audit + HTML viewer (reads `AIARENA_RAW_TOKEN` or `AIARENA_API_TOKEN`; defaults to `--domain bot`):
    ```bash
    # ArchonBot (bot-id 1529)
    $PYTHON analysis/batch_coach.py --bot-id 1529 --bot-name ArchonBot --limit 30 --max-losses 12 --out-html /tmp/archon_coach.html --out-json /tmp/archon_leaks.json
    # PhoenixBot (bot-id 772)
    $PYTHON analysis/batch_coach.py --bot-id 772 --bot-name PhoenixBot --limit 30 --max-losses 12 --out-html /tmp/phoenix_coach.html --out-json /tmp/phoenix_leaks.json
    ```
- **Two-Layer Fog-of-War SC2 Director (`analysis/army_style_eval.py` + `analysis/multilabel_macro.py`):**
  - **Layer 1 (`army_style_director.joblib`):** Recommends 1 of 4 race-specific army styles (`Delta_V150` DR-OPE: Protoss `+2.39 pp, z=4.81`, Terran `+3.37 pp, z=8.26`, Zerg `+1.76 pp, z=3.47`) conditioned on scouted opponent style:
    ```python
    from analysis.army_style_eval import recommend_army_style
    l1 = recommend_army_style(self_snap, time_sec=420.0, our_race="P", opp_race="T", current_style="GATEWAY_CORE", scout_opp_style="BIO_MEDIVAC")
    ```
  - **Layer 2 (`multilabel_macro_director.joblib`):** Simultaneous binary checklist over `EXPAND`, `UPGRADE` (180s), `SCOUT` (with `scout_age_sec >= 45s` gate), `HARASS` (`+2.71 pp` DR-ATE), and `FULL_ATTACK` (`+2.65 pp` DR-ATE, supersedes `HARASS`):
    ```python
    from analysis.multilabel_macro import recommend_simultaneous_levers
    l2 = recommend_simultaneous_levers(self_snap, time_sec=420.0, opp_race="T", scout_age_sec=75.0)
    ```
- **Legacy 1-of-4 FoW Macro Policy (`analysis/fow_macro_policy.py` + `analysis/fow_macro_q.joblib`):** 4-model T-learner v3 with `attack_gate` + `expand_gate` (`<1 ms`; DR-OPE `+1.80 ± 0.20 pp, z=9.07` gated; `+1.37 pp, z=7.28` pure macro):
  ```python
  from analysis.fow_macro_policy import recommend_macro_action
  rec = recommend_macro_action(self_snap, time_sec=420.0, opp_race="Z", use_attack_gate=True, use_expand_gate=True)
  ```
- **Per-Matchup Calibration & Confident-Error Audit (`analysis/error_audit.py`):** Audits top confident misses (`|y - p| > 0.70`) and per-matchup AUC/Brier/ECE for both omniscient v5 and $V_{\text{fow}}$:
  ```bash
  $PYTHON analysis/error_audit.py --pool aa:<aa_dir> --pool human:<human_dir> --workers 4
  ```

---

## 4. Modifying or Retraining `analysis/` (Mandatory Gates)

Any change to `analysis/replay_features.py`, `analysis/win_prob_model.py`, or `analysis/loss_analysis.py` MUST satisfy all invariants from `AGENTS.md`:

1. **Result-blind & antisymmetric:** Every feature in `FEATURE_KEYS` must use only events `<= cutoff`, satisfy exact P1↔P2 antisymmetry (`f(P1, P2) == -f(P2, P1)`), be mapped in `FEATURE_PILLARS` in `analysis/win_prob_model.py`, and if lower-is-better (e.g. `supply_block_frac`, `army_lost_val`, `unspent_ratio`), be listed in `LOWER_IS_BETTER_FEATURES` so causal explanations stay sign-consistent.
2. **Online-only training data:** Retrain `analysis/win_prob_weights.json`, `analysis/win_prob_gbdt.joblib`, `analysis/win_prob_actions_gbdt.joblib`, and `analysis/fow_win_prob_gbdt.joblib` exclusively on online replays (AI Arena + Human Pro); never mix in Blizzard A.I. or local practice games.
3. **Run fast invariant tests + full benchmark before PR:**
   ```bash
   $PYTHON -m pytest analysis/tests/
   $PYTHON analysis/benchmark_analyzer.py
   ```
   Verify:
   - Player-swap antisymmetry `max_err < 1e-9`
   - Synthetic fault-injection recall `20/20`
   - `0` `NOISY` / `INVERTED` feature flags
   - `0` sign-inverted causal explanation bullets
4. **HD SC2-Engine Combat Frames & Terrain (AI Arena `4.10` replays):**
   - Pass `--hd-frames` to `analysis/batch_coach.py` (or run `analysis/render_replay_video.py <replay> --export-combat-frames <out.frames.json> --loops-per-sec 16.0 --observed-id <pid>`) when headless SC2 `4.10` (`~/StarCraftII/Versions/Base75689`) is installed to export 1:1-aligned per-frame unit HP/shields, `weapon_cooldown`, and playable-area terrain/ramp grids, automatically unlocking **HD ENGINE + TERRAIN** Zoom-In playback and [`analysis/hd_combat_metrics.py`](../../../analysis/hd_combat_metrics.py) micro root-cause tags (`SPLIT_ARMY`, `TRICKLE_FEED`, `UPHILL_CHOKE_TRAP`, `IDLE_OR_STUTTER_DPS`, `NO_FOCUS_FIRE`, `SPLASH_CLUMP`, `LOW_PRE_FIGHT_EHP`).
5. **Update the Model Accuracy Dashboard on every model/feature iteration:**
   - Append the verified 5-fold `GroupKFold` metrics to `analysis/accuracy_history.json` and regenerate `docs/MODEL_ACCURACY_LOG.md` (and optional HTML dashboard):
     ```bash
     $PYTHON analysis/render_accuracy_dashboard.py --out-md docs/MODEL_ACCURACY_LOG.md --out-html /tmp/accuracy_dashboard.html
     ```
