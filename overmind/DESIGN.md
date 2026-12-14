# OvermindBot Design Document
**Hybrid Neuro-Symbolic Offline-RL Zerg Bot & Self-Improving Harness**

> [!NOTE]
> This design doc covers **OvermindBot v0.1** (PR #259, branch `overmind/v0.1-offline-rl-scaffold`) and the **Phase 2 SOTA harness roadmap** drawing from Offline RL (IQL), Chess Engine Testing (Fishtest SPRT / SPSA), Evolutionary Coding Agents (AlphaEvolve / MAP-Elites), and Multi-Agent RL (AlphaStar Exploiters).

---

## 1. Goals & Non-Goals

### Goals
1. **Model-First Principle (Simple Executor, Smart Models)**: Keep the symbolic executor (`macro.py`, `combat.py`) strictly obedient to the learned policies — no hardcoded strategic overrides (`or workers >= X`) that fight `MacroAction` or `DEFEND_RUSH`. Push continuous macro decisions (such as `drone_ratio ∈ [0, 1]`) into the neural model.
2. **Build a competitive Zerg bot from scratch** (`overmind/`) that improves continuously from its own local and ladder games without manual threshold micromanagement.
2. **Keep runtime inference tiny and fast (`< 2 ms` CPU)** so it ships cleanly in an AI Arena zip with zero PyTorch / LightGBM / ONNX runtime dependencies.
3. **Separate high-level strategic/tactical decisions from low-level symbolic execution**, creating a clean RL boundary from day one.
4. **Prevent regressions and local optima** via statistical SPRT gating, Gate 1 invariant tests, and multi-persona / exploiter data diversity.
5. **Isolate cleanly from existing bots**: zero changes to `phoenix/` or `archon/`, while reusing shared repo infrastructure (`harness/`, `scripts/`).

### Non-Goals
- End-to-end pixel/raw-action deep RL (AlphaStar-scale compute is infeasible on a single VM).
- Replacing `ArchonBot` — `ArchonBot` remains the symbolic Protoss flagship and doubles as a local ZvP sparring partner for `OvermindBot`.

---

## 2. System Architecture

```mermaid
flowchart TD
    subgraph Live["Live SC2 Runtime (ares-sc2, < 2ms/step CPU)"]
        Intel["ZergIntel\n(FoW Memory + 36-dim State + 14-dim Combat)"]
        MacroPol["MacroPolicy\n(Pure-NumPy IQL Actor + Scripted Personas)"]
        CombatEval["CombatEvaluator\n(Pure-NumPy MLP P(win_fight))"]
        MacroExec["ZergMacroExecutor\n(Injects, Hatcheries, Tech, Larva)"]
        CombatExec["ZergCombatExecutor\n(Engage/Retreat, Queens, Kite, Sweep)"]
        Logger["TrajectoryRecorder\n(JSONL: transitions + skirmishes)"]
    end

    subgraph Offline["Offline RL & Self-Improvement Harness"]
        Collector["Seed & On-Policy Collector\n(Multi-persona + Opponent Pool)"]
        Dataset["Offline Dataset\n(overmind/data/trajectories/*.jsonl)"]
        IQL["IQL Trainer\n(Expectile V + Bellman Q + AWR Actor)"]
        CombatTr["Combat Trainer\n(BCE MLP on Skirmish Outcomes)"]
        SPRT["Fishtest-Style SPRT Gate\n(Paired Games, Early Accept/Reject)"]
        Models["Promoted Weights\n(overmind/models/*.npz)"]
    end

    Intel --> MacroPol
    Intel --> CombatEval
    MacroPol -->|"MacroAction (every 10s)"| MacroExec
    CombatEval -->|"P(win_fight)"| CombatExec
    MacroPol --> Logger
    CombatExec --> Logger
    Logger --> Dataset
    Collector --> Dataset
    Dataset --> IQL
    Dataset --> CombatTr
    IQL -->|"candidate macro_policy.npz"| SPRT
    CombatTr -->|"candidate combat_eval.npz"| SPRT
    SPRT -->|"ACCEPT_H1"| Models
    Models --> MacroPol
    Models --> CombatEval
```

### Why Zerg + Hybrid Neuro-Symbolic?
- **Zerg's core skill ceiling is sequential larva allocation** (*drones vs. army vs. tech/expand under partial observability*) — a textbook sequential decision problem where hand-tuned `if/else` thresholds are brittle and Offline RL excels.
- **Lower geometric boilerplate** than Terran (wall-offs, add-on swaps, siege lines) or Protoss (pylon power grids), letting us reach a working symbolic executor quickly.
- **Cross-race sparring**: `OvermindBot` (Zerg) can spar directly against `ArchonBot` and `PhoenixBot` (Protoss) locally.

---

## 3. Offline-RL Formulation

Single source of truth: [rl_schema.py](file:///home/antigravity/ferryzhou/sc2_bots/overmind/bot/rl_schema.py).

### 3.1 Macro State Space (`STATE_DIM = 36`, normalized `float32`)
| Group | Dims | Features |
| :--- | :---: | :--- |
| Clock & Matchup | 4 | `game_time_norm`, `vs_terran`, `vs_protoss`, `vs_zerg` |
| Own Economy | 9 | `workers_norm`, `bases_norm`, `minerals_norm`, `vespene_norm`, `supply_used_norm`, `supply_free_norm`, `larva_norm`, `queens_norm`, `saturation_ratio` |
| Tech & Static Def | 9 | `has_pool`, `has_lair`, `has_hive`, `has_roach_warren`, `has_bane_nest`, `has_hydra_den`, `has_spire`, `has_lurker_den`, `static_defense_norm` |
| Own Army | 6 | `own_army_value_norm`, `own_ling_ratio`, `own_roach_ravager_ratio`, `own_hydra_ratio`, `own_air_ratio`, `own_upgrade_score` |
| Enemy Intel (45s FoW Memory) | 8 | `enemy_bases_est`, `enemy_army_value_norm`, `enemy_air_ratio`, `enemy_light_ratio`, `enemy_armored_ratio`, `enemy_threat_at_home`, `enemy_rush_signal`, `army_ratio_log` |

### 3.2 Macro Action Space (`NUM_MACRO_ACTIONS = 12`, sampled every `10s`)
A 10-second decision interval yields only **40–80 steps per game**, making offline RL credit assignment tractable on hundreds to thousands of games rather than millions.

| ID | Action | Symbolic Executor Behavior ([macro.py](file:///home/antigravity/ferryzhou/sc2_bots/overmind/bot/macro.py)) |
| :---: | :--- | :--- |
| 0 | `DRONE_GREED` | Drone cap 75, fast expand |
| 1 | `DRONE_SAFE` | Drone cap 66, balanced Queens/Lings |
| 2 | `EXPAND_MACRO` | Prioritize next Hatchery + saturation |
| 3 | `TECH_LAIR_ROACH` | Lair + Roach Warren + Glial Reconstitution |
| 4 | `TECH_HYDRA_LURKER` | Hydra Den + Grooved Spines / Muscular Augments |
| 5 | `TECH_LING_BANE` | Baneling Nest + Metabolic Boost |
| 6 | `TECH_SPIRE_ANTI_AIR` | Spire + Corruptors |
| 7 | `DEFEND_RUSH` | Halt expansion, extra Queens + Spine Crawlers + Lings |
| 8 | `ARMY_LING_BANE` | Spend larva on Zergling/Baneling |
| 9 | `ARMY_ROACH_RAVAGER` | Spend larva on Roach/Ravager |
| 10 | `ARMY_ROACH_HYDRA` | Spend larva on balanced Roach/Hydra mix |
| 11 | `ATTACK_TIMING` | Commit army to attack + reinforce |

Illegal/nonsensical actions (e.g., `ARMY_ROACH_RAVAGER` without a Roach Warren, `ATTACK_TIMING` with `< 400` army value) are masked out at inference via `valid_action_mask` (`-1e9` logit mask).

### 3.3 Reward Function
- **Dense step shaping** (clipped to `[-0.25, +0.25]` so it assists credit assignment without overriding winning):
  $$r_t = 0.05 \frac{\Delta \text{workers}}{40} + 0.03\,\Delta \text{bases} + 0.08 \frac{\Delta(\text{own\_army} - \text{enemy\_army})}{6000} - 0.004\,\Delta t_{\text{supply\_block}}$$
- **Terminal reward**: `+1.0` Victory, `-1.0` Defeat, `0.0` Tie.

### 3.4 Combat Evaluator (`COMBAT_DIM = 14`)
Predicts $P(\text{win\_fight}) \in [0, 1]$ from local squad features (`own_value`, `enemy_value`, `value_ratio_log`, `hp_frac`, `dps`, `range_avg`, `own_anti_air_ratio`, `enemy_air_ratio`, `splash_count`, `on_creep`).
- Drives `ENGAGE_THRESHOLD = 0.50` and `RETREAT_THRESHOLD = 0.34` in [combat.py](file:///home/antigravity/ferryzhou/sc2_bots/overmind/bot/combat.py).
- Trained offline via binary cross-entropy ([train_combat.py](file:///home/antigravity/ferryzhou/sc2_bots/overmind/train/train_combat.py)) on skirmishes auto-labeled by whether `enemy_value_lost >= own_value_lost`.

---

## 4. Offline RL Algorithm & Pure-NumPy Runtime

### Implicit Q-Learning (IQL) — [train_iql.py](file:///home/antigravity/ferryzhou/sc2_bots/overmind/train/train_iql.py)
We use **IQL** (Kostrikov et al., 2022) because standard off-policy Q-learning suffers from out-of-distribution action extrapolation on static replay datasets. IQL avoids querying unseen actions:
1. **Expectile Value Regression** ($\tau = 0.7$):
   $$\mathcal{L}_V(\psi) = \mathbb{E}_{(s,a)\sim\mathcal{D}}\big[L_2^\tau(Q_{\bar\theta}(s,a) - V_\psi(s))\big]$$
2. **Bellman Q Update** (Polyak target $\bar\theta$, $\gamma = 0.97$):
   $$\mathcal{L}_Q(\theta) = \mathbb{E}_{(s,a,r,s',d)\sim\mathcal{D}}\big[(r + \gamma(1-d)V_\psi(s') - Q_\theta(s,a))^2\big]$$
3. **Advantage-Weighted Actor Extraction** ($\beta = 3.0$, clipped at $w_{\max} = 20$):
   $$\mathcal{L}_\pi(\phi) = -\mathbb{E}_{(s,a)\sim\mathcal{D}}\big[\min(\exp(\beta(Q_{\bar\theta}(s,a)-V_\psi(s))), w_{\max}) \log \pi_\phi(a|s)\big]$$

### Pure-NumPy Inference — [policy.py](file:///home/antigravity/ferryzhou/sc2_bots/overmind/bot/policy.py)
- Both `MacroPolicy` (64×64 hidden MLP) and `CombatEvaluator` (32×32 hidden MLP) are exported as compact `.npz` files and evaluated in pure NumPy.
- **Enforced by Gate 1 AST test** ([test_overmind.py](file:///home/antigravity/ferryzhou/sc2_bots/overmind/tests/test_overmind.py)): `overmind/bot/*.py` is forbidden from importing `torch`, `tensorflow`, `lightgbm`, `xgboost`, `sklearn`, or `onnxruntime`.
- **Cold-start bootstrapping**: 4 scripted personas (`macro_roach_hydra`, `ling_bane_aggro`, `greedy_macro`, `safe_defensive`) + `OVERMIND_EPSILON` exploration generate diverse initial datasets before the first `.npz` weights are promoted.

---

## 5. Verification Gates & Self-Improvement Harness

| Gate | Implementation | Purpose |
| :--- | :--- | :--- |
| **Gate 1: Invariants (`< 1s`)** | [verify.py](file:///home/antigravity/ferryzhou/sc2_bots/overmind/verify.py) + [test_overmind.py](file:///home/antigravity/ferryzhou/sc2_bots/overmind/tests/test_overmind.py) | No heavy ML runtime imports, vector bounds, action masking, reward monotonicity, IQL & CombatEvaluator synthetic convergence, `< 2 ms` CPU latency, SPRT math. |
| **Gate 2: Paired SPRT A/B** | [sprt_gate.py](file:///home/antigravity/ferryzhou/sc2_bots/overmind/harness/sprt_gate.py) + [collect_and_train.py](file:///home/antigravity/ferryzhou/sc2_bots/overmind/harness/collect_and_train.py) | Fishtest-style trinomial Wald SPRT (`elo0=0`, `elo1=35`, `alpha=beta=0.05`) on paired maps/opponents via `OVERMIND_MACRO_MODEL` / `OVERMIND_COMBAT_MODEL` overrides. Early-stops obvious regressions and clear wins. |
| **Gate 3: Downloadable Arena Bots** | [versus.py](file:///home/antigravity/ferryzhou/sc2_bots/harness/versus.py) + [measure_strength.py](file:///home/antigravity/ferryzhou/sc2_bots/harness/measure_strength.py) | Full-game evaluation against real AI Arena bots and `ArchonBot` (`overmind` is registered in `BOT_REGISTRY`). |
| **Gate 4: AI Arena Packaging** | [create_ladder_zip.py](file:///home/antigravity/ferryzhou/sc2_bots/scripts/create_ladder_zip.py) | Bundles `overmind/bot/`, `zerg_builds.yml`, `models/*.npz`, and `ares-sc2` dependencies into `OvermindBot.zip`. |

---

## 6. v0.1 Verification Results

- **Gate 1**: `7/7 passed` in `0.90s`.
- **Live Headless SC2 (`PylonAIE_v4` vs. Medium Protoss)**:
  - **Result**: `Victory` (0 crashes).
  - **Idle worker time**: reduced from `1496.3` → `8.06` (-99.5%) after fixing idle-drone mining and early Extractor over-saturation.
  - **Economy / Combat**: `25,440` minerals, `4,788` vespene, `9,600` enemy unit value + `5,400` structure value killed.
- **End-to-End Offline Training** (3 live games, `213` macro steps, `32` skirmishes):
  - IQL: `v_loss=0.0004`, `q_loss=0.0017`, `actor_loss=0.5981`.
  - `CombatEvaluator`: `bce=0.1007`, `acc=96.9%`.

---

## 7. Phase 2 Roadmap (Next Upgrades & Open Decisions)

1. **Real-Opponent Data Collection & Tiered Curriculum**:
   - Extend [collect_and_train.py](file:///home/antigravity/ferryzhou/sc2_bots/overmind/harness/collect_and_train.py) to run against **downloadable AI Arena bots** (tiered Bronze → Silver → Gold) + **`ArchonBot`** via [versus.py](file:///home/antigravity/ferryzhou/sc2_bots/harness/versus.py), not just built-in AI.
2. **Zerg Symbolic Executor Depth**:
   - Add **Baneling / Ravager / Lurker** morphs + Corrosive Bile micro, **Creep spread** (Queen tumor placement), **Overlord scouting** (dedicated natural/main scout for early rush detection), and **ares-sc2 influence-grid kiting**.
3. **Cross-Domain Harness Upgrades**:
   - **Local Exploiter Pool (AlphaStar-style)**: Maintain 4–6 specialized rush/timing opponents (12-pool, Cannon Rush, Proxy 2-Rax, Fast Air) in the local training mix so the offline policy learns to hold cheese before hitting AI Arena.
   - **SPSA / Optuna Continuous Tuner**: Tune continuous executor constants (`ENGAGE_THRESHOLD`, `RETREAT_THRESHOLD`, worker/gas caps) separately from IQL policy training.
   - **MAP-Elites Archive (AlphaEvolve-style)**: Keep diverse policy checkpoints indexed by *aggression* × *tech path* so re-training never collapses onto one brittle style.

### Open Questions for Review
1. **Model weights in Git**: Currently `models/` is gitignored (`.gitignore` line 24). Should we keep `overmind/models/*.npz` untracked locally / uploaded via release artifacts, or un-ignore `overmind/models/` so promoted weights are versioned directly in Git?
2. **First AI Arena target**: Once we collect 50–100 games against downloadable Bronze/Silver bots + `ArchonBot` and pass SPRT, do you want to register a new AI Arena bot ID for `OvermindBot` to close the online ladder feedback loop?
