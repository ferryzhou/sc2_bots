# ArchonBot Architecture & 5-Pillar Verification Development Notes

> **Core Principle**: Separate perception, opponent inference, goal-oriented planning, execution, and tactical battle estimation into **independent, game-agnostic, quantitatively verifiable modules**. Every pillar must have concrete metrics, structured telemetry, and an offline replay/simulation evaluator so improvements can be parallelized and validated without relying solely on slow end-to-end win/loss outcomes.

---

## Target Modular Architecture (5 Independent Pillars)

```mermaid
flowchart LR
    SC2["SC2 State"] --> P1["1. Intel & Scouting<br/>(bot/intel.py + scout.py)"]
    P1 -->|"IntelSnapshot<br/>(observed + memory + vis)"| P2["2. Opponent Assessment<br/>(bot/assessment.py)"]
    P2 -->|"OpponentAssessment<br/>(est eco/army/archetype/weakness)"| P3["3. Goal-Oriented Planner<br/>(bot/strategy.py)"]
    Snap["MacroSnapshot"] --> P3
    P3 -->|"Plan<br/>(goals, milestones, comp, EV)"| P4["4. Execution<br/>(bot/allocator.py + macro.py)"]
    P3 -->|"Posture & Objectives"| P5["5. Battle Estimator & Combat<br/>(bot/battle_eval.py + combat.py + skills/)"]
    P1 & P2 & P3 & P4 & P5 -.->|"Structured JSONL Telemetry"| Eval["Offline 5-Pillar Evaluator<br/>(archon/eval/evaluate_replays.py)"]
    Rep[".SC2Replay Ground Truth"] -.-> Eval
```

---

## Pillar Definitions, Metrics & Verification Strategy

### Pillar 1: Intel & Active Scouting (`bot/intel.py`, future `bot/scout.py`)
- **Responsibility**: Gather accurate observations of enemy bases, tech structures, production, and army while managing scouting feasibility, budget, and loss cost (Probe/Observer/Hallucination/Phoenix).
- **Current Gaps**:
  - No fog-of-war unit memory (forgets enemy army the instant it leaves vision).
  - No explicit scouting budget or ROI tracking (relies on passive/ares scouting).
- **Metrics (scored against `.SC2Replay` ground truth)**:
  1. `base_count_mae`: Mean absolute error of `seen_bases` vs true enemy bases at `t = 180, 240, 360, 480, 600s`.
  2. `tech_detection_latency_s`: Seconds between enemy starting key tech (`SpawningPool`, `StarportTechLab`, `2nd Starport`, `DarkShrine`, `RoachWarren`, `FleetBeacon`, `GreaterSpire`, `LurkerDen`) and our first sighting.
  3. `army_visibility_ratio`: `known_enemy_army_value / true_enemy_army_value` at key checkpoints.
  4. `scout_cost_roi`: Resources lost on scouting units + lost Probe mining time vs information gained.
- **Verification**: Offline replay visibility audit + synthetic fog-of-war unit tests.

### Pillar 2: Opponent Assessment & Prediction (`bot/assessment.py` — NEW)
- **Responsibility**: Infer the opponent's true hidden state, intent, and weaknesses from partial `IntelSnapshot` + game clock.
- **Output (`OpponentAssessment`)**:
  - `est_army_value`, `est_workers`, `est_bases` (with confidence `0..1`).
  - `archetype_probs`: probability distribution over `{CHEESE_RUSH, ONE_BASE_ALLIN, TIMING_ATTACK, MACRO_STANDARD, TURTLE_TECH, AIR_COMMIT}`.
  - `predicted_next_actions`: timed expectations (e.g., `"cloaked_banshee_harass @ 05:15"`, `"ling_flood_wave @ 02:30"`, `"3rd_expand @ 05:30"`).
  - `weaknesses`: actionable tags (e.g., `LOW_ANTI_AIR`, `ZERO_SPLASH`, `GREEDY_ECO`, `IMMOBILE_SIEGE`, `NO_DETECTION`).
- **Metrics (scored against `.SC2Replay` ground truth)**:
  1. `est_army_mae` & `est_workers_mae`: Estimation error vs true replay values.
  2. `cheese_f1` & `archetype_accuracy`: Precision/recall/F1 on early rush, 1-base all-in, mass air, mass roach, and macro classification.
  3. `prediction_hit_rate`: Fraction of predicted next actions that actually occur within the forecast window.
- **Verification**: Feed partial observations from our 100+ local/online replays into `assess_opponent()` and compare against full-visibility replay ground truth.

### Pillar 3: Goal-Oriented Multi-Plan Selection (`bot/strategy.py`)
- **Responsibility**: Generate concrete candidate `Plan`s with explicit **goals & timelines** (milestones), score each candidate's expected win opportunity given `(MacroSnapshot, OpponentAssessment)`, and pick the best plan with hysteresis (no thrashing).
- **Plan Concrete Fields**:
  - `plan_id` (e.g., `HOLD_LING_FLOOD`, `BLINK_COLOSSUS_TIMING`, `PHOENIX_SKYTOS_PIVOT`, `MACRO_4BASE_OUTSCALE`).
  - `milestones`: explicit `(target_time, metric, target_value)` checkpoints (e.g. `("natural_nexus", 105s)`, `("robo_bay", 360s)`, `("third_nexus", 330s)`, `("colossus_count>=2", 450s)`).
  - `win_prob_estimate` & rationale.
- **Metrics**:
  1. `plan_stability`: Plan switches per 5 minutes (avoid oscillation).
  2. `counter_alignment`: Does chosen plan counter the ground-truth enemy composition & exploit its weakness?
  3. `benchmark_alignment`: Comparison against winning top-Protoss replay trajectories in matched `OpponentAssessment` states.
- **Verification**: 216+ state property matrix + counterfactual scenario tests + replay benchmark audit.

### Pillar 4: Plan Execution (`bot/allocator.py`, `bot/macro.py`)
- **Responsibility**: Execute the chosen `Plan` faithfully, on time, and without resource starvation or deadlock.
- **Metrics (independent of whether the Plan itself was right!)**:
  1. `milestone_slip_s`: `actual_completion_time - plan_milestone_time` for Nexus #2/#3/#4, key tech, and first splash/air units.
  2. `composition_l1_error`: `sum(|actual_supply_share[u] - plan.composition[u]|)` over mid-game ticks.
  3. `spending_quotient` (SQ), `avg_unspent_minerals`, `avg_unspent_vespene`.
  4. `supply_block_seconds` & `idle_production_pct` (Robo, Stargate, Gateway idle ratio when resources available).
- **Verification**: Closed-loop multi-tick allocator simulations (`test_allocator.py`) + telemetry-vs-plan execution audit from replays.

### Pillar 5: Battle Outcome Estimation (`bot/battle_eval.py` — NEW, consumed by `bot/combat.py`)
- **Responsibility**: Estimate win probability and expected trade ratio for any local engagement (accounting for unit counters, upgrades, Shield Batteries, Siege Zones, high ground, and army cohesion) to drive `ENGAGE | STAGE | KITE | RETREAT`.
- **Output (`BattleEstimate`)**:
  - `win_prob: float` (`0.0..1.0`)
  - `expected_trade_ratio: float` (`enemy_value_killed / our_value_lost`)
  - `recommendation: BattleAction` (`ENGAGE`, `STAGE`, `KITE`, `RETREAT`)
- **Metrics (scored against real battles extracted from `.SC2Replay` files)**:
  1. `battle_win_accuracy` & `brier_score`: Predicted winner vs actual resources-lost winner across all historical replay engagements.
  2. `trade_ratio_mae`: Predicted trade ratio vs actual trade ratio.
  3. `bad_engage_rate`: Fraction of engagements entered with `win_prob < 0.35` (excluding mandatory base defense).
- **Verification**: Offline replay battle dataset extractor (`archon/eval/extract_battles.py`) + unit tests in Gate 1 + micro_arena scenarios.

---

## Telemetry & Offline Evaluation Infrastructure

1. **Structured Decision Telemetry (`archon/bot/telemetry.py`)**:
   - Opt-in via env var `ARCHON_TELEMETRY_DIR` (zero overhead & zero disk writes on AI Arena ladder unless enabled).
   - Emits compact JSONL records every `~10s` game time (plus on posture/plan transitions and battle engagements) containing:
     - `t`, `snap` (workers, bases, bank, supply, army), `intel` (seen_bases, threat vector, latches), `assessment`, `plan` (posture, target_bases/gates/robos/stargates, composition), `alloc` (reservations, trains), `battle` (win_prob, action).
2. **Offline 5-Pillar Replay Evaluator (`archon/eval/evaluate_replays.py`)**:
   - Parses any `.SC2Replay` (and optional matching `telemetry.jsonl`) to compute:
     - Pillar 1 (Intel visibility/latency), Pillar 2 (Assessment accuracy), Pillar 3 (Plan alignment), Pillar 4 (Execution: SQ, bank float, milestone timing, composition error), Pillar 5 (Battle estimation accuracy).
   - Enables **fast, parallel, independent optimization** of each pillar!

---

## Implementation Roadmap

- **Phase 1 (Foundations & Observability)**:
  - Add `OpponentAssessment`, `PlanMilestone`, `BattleEstimate` types in `archon/bot/types.py`.
  - Add opt-in `archon/bot/telemetry.py` wired cleanly into `main.py` (off by default on ladder).
  - Build `archon/eval/evaluate_replays.py` to score existing local replays across Execution (Pillar 4) and Battle Extraction (Pillar 5) immediately.
- **Phase 2 (Pillar 5 — Battle Outcome Estimator)**:
  - Build pure `archon/bot/battle_eval.py` (counter-matrix + upgrade + defender's advantage + siege-zone evaluator).
  - Validate & calibrate against 100+ historical engagements extracted from `archon/replays/versus/*.SC2Replay`.
  - Wire into `combat.py` so `ArchonBot` stops walking into unwinnable fights and presses winning trades aggressively.
- **Phase 3 (Pillar 2 — Opponent Assessment & Fog-of-War Memory)**:
  - Add fog-of-war unit/structure memory to `intel.py` + create `archon/bot/assessment.py`.
  - Benchmark `assessment.py` accuracy against replay ground truth (`est_army_mae`, `cheese_f1`, `weaknesses`).
- **Phase 4 (Pillar 3 — Goal-Oriented Multi-Plan Selection)**:
  - Upgrade `strategy.py` to generate concrete candidate plans with explicit `PlanMilestone` timelines & EV scoring, consuming `OpponentAssessment`.
- **Phase 5 (Pillar 1 — Budgeted Active Scouting)**:
  - Add `archon/bot/scout.py` (timed Probe / Observer / Hallucinated Phoenix scouting with explicit cost/benefit budget) and track `tech_detection_latency_s` & `base_count_mae`.
- **v2 Upgrade (Closed-Loop Calibration, Hysteresis & Tactical Staging)**:
  - **Joint Ground-Truth Evaluator (`--pair REPLAY TELEMETRY`)**: Scores all 5 pillars in one pass (`base_count_mae`, `army_vis_ratio`, `est_bases/workers/army_mae`, `plan_switches`, `tech_branches`, `SQ`, `comp_l1_err`, `win_acc`, `brier`, `bad_engage_rate`).
  - **Pillar 1/3 Capital-Air & Plan Hysteresis (`StrategyPlanner`)**: Generic `seen_capital_air` latch (`Battlecruiser`/`FusionCore`/`Carrier`/`Mothership`/`BroodLord`) -> `CAPITAL_AIR_TEMPEST` (`FleetBeacon` + `Tempest` + Blink `Stalker`), `45s` non-emergency plan hysteresis, and tech-branch discipline preventing 3-way tech splits.
  - **Pillar 5 Tactical Staging**: Siege-breaker-aware `siege_penalty` in `battle_eval.py` + `BattleAction.STAGE` and siege-aware retreat cutoff (`0.38`) wired into `combat.py`.

