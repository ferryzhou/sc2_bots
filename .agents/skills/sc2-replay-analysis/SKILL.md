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
- **Live Fog-of-War Macro Policy & DR-OPE (`analysis/fow_macro_policy.py` + `analysis/fow_macro_q.joblib`):** 100% live-observable macro director (`<1 ms`, zero omniscient inputs; DR-OPE `+0.79 pp`, `z=3.34` gated; `+0.56 pp`, `z=2.54` pure macro):
  ```python
  from analysis.fow_macro_policy import recommend_macro_action
  rec = recommend_macro_action(self_snap, time_sec=420.0, opp_race="Z", use_attack_gate=True)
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
