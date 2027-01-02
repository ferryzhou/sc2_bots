# Micro Optimization Idea Pool (v1)

> **Status:** Working idea pool (brainstorming stage — durable notes, not a rigid spec).  
> **v1 Focus:** Race-agnostic **contact micro** for the 4 unit families used in our 5 milestone procedures (**`Zergling`**, **`Zealot`**, **`Marine`**, **`Stalker`**), built as a standalone zero-`ares`, pure-Python-testable library consolidated from `archon/bot/skills/` and paired with the multi-round headless SC2 combat arena (`micro_arena/`).

Target milestone procedures served by v1:
- **Zerg:** `zerg_12pool_rush_opt`, `zerg_12pool_speedling_opt` (`Zergling`)
- **Protoss:** `protoss_proxy_4gate_opt` (`Zealot`), `protoss_blink_timing_opt` (`Stalker`)
- **Terran:** `terran_2base_bio_stim_opt` (`Marine`)

---

## Core Design Principles (Same 4-Pillar Contract as `mining/` & `milestones/`)

1. **Separate interface from implementation:** Callers pass typed `CombatConfig` + squad intents (`SkillContext` / `Posture`); internal targeting, kiting, surround, and Blink solvers can be swapped or swept freely.
2. **Separate task ("what") from execution ("how"):** Keep **Layer 1 contact micro** (focus fire, stutter-step, surround, v1 abilities, cohesion) strictly separated from **Layer 2 strategic decisions** (when to attack/retreat, expand, or tech-switch).
3. **Separate from other operations:** Enforce single-writer unit ownership via explicit squad slices / `excluded_tags` so combat orders never conflict with `mining/`, builders, or scouts.
4. **Independent closed-loop benchmark → guaranteed improvements:** Prove win-rate and resource trade-ratio gains in an isolated multi-round headless SC2 combat arena before composing into full games, and keep micro PRs separate from macro/opening PRs per `AGENTS.md`.

---

## Consolidation Strategy (`archon/bot/skills/` + `micro_arena/`)

Instead of rebuilding proven contact micro from scratch, consolidate the existing zero-`ares` skill library from `archon/bot/skills/`:

- **Already built & reusable in `archon/bot/skills/`:**
  - Zero `ares-sc2` dependency across all 19 unit skills (`6,208` lines) and `registry.py`; depends only on `python-sc2` and the 10-field frozen `SkillContext` / `Posture` contract in `archon/bot/types.py`.
  - 712-line shared core in `archon/bot/skills/base.py`: `get_tick_damage_ledger` / `record_assigned_damage` (per-tick anti-overkill ledger), `pick_best_target` (threat-weighted focus fire with lethal-finish & squad-cohesion scoring), `safe_retreat_point` / `is_pathable_or_flyable` (pathable/playable-grid repulsion retreat), `collect_danger_effects` / `dodge_effect_point` (AoE dodging), `DamageTracker`, and `VelocityTracker` (same-tick double-dispatch protection + lead-intercept).
  - 2 of our 4 v1 units already exist and are arena-tuned: `StalkerSkill` (`stalker.py`, 553 lines: damage-reactive defensive Blink, cleanup/offensive Blink, stutter-step) and `ZealotSkill` (`zealot.py`, 229 lines: slot-capacity surround, wounded pullback, non-cancel swing guard).
- **4 gaps to close cleanly:**
  1. Extend `estimate_unit_damage()` in `base.py` beyond Protoss so Terran and Zerg weapon/armor profiles are accurate instead of falling back to `10.0 + atk_upg`.
  2. Build net-new `MarineSkill` and `ZerglingSkill` on the same `UnitSkill` interface.
  3. Generalize `micro_arena/arena_bot.py` and `micro_arena/runner.py` to accept a pluggable race/registry (removing the hardcoded `archon/` import and `Race.Protoss` assumption) while preserving the existing `archon` CLI workflow.
  4. Update `scripts/create_ladder_zip.py` to bundle the new top-level shared package when `archon/` switches over to it.
- **2-stage rollout (keeps `ArchonBot` isolated & safe per `AGENTS.md`):**
  - **Stage 1 — Extract & extend (zero edits to `archon/`):** Lift `base.py` + `SkillContext`/`Posture` + `StalkerSkill` + `ZealotSkill` into the standalone top-level package (`combat/` or `micro/`), extend `estimate_unit_damage()` for P/T/Z, implement `MarineSkill` + `ZerglingSkill`, generalize `micro_arena/` for multi-race registries, and wire the shared package into `sparring/engine/micro.py` behind a default-off opt-in dial.
  - **Stage 2 — De-duplicate `archon/` (separate dedicated PR):** Switch `archon/bot/skills/` to thin re-exports/imports from the shared package, update `scripts/create_ladder_zip.py` to bundle it into `ArchonBot.zip`, and gate against `archon/benchmarks/micro_scores.json`, `archon/tests/`, and `scripts/ab_gate.py`.

---

## Idea Pool (v1)

### A. Isolated Multi-Race Combat Arena & Metrics
- **Generalize existing `micro_arena/`** — Extend `micro_arena/arena_bot.py` and `micro_arena/runner.py` (which already provide the single-process Debug-API multi-round harness and `MicroOpponentBot`) to take a pluggable race/registry so P, T, Z, and `ArchonBot` share one arena while keeping `archon`'s existing CLI behavior intact.
- **Deterministic opponent profiles** — Evaluate against the existing controllable `enemy_ai` baselines (`a_move`, `focus_fire`, `kite`, `smart`) so micro gains are robust rather than tuned to Blizzard AI quirks.
- **CLI workflow matching `mining/benchmark.py`** — Support `--compare` (before → after delta table) and `--mode sweep` (parameter sweeps across thresholds/offsets).
- **Primary arena metrics:**
  - `win_rate` (fraction of rounds won)
  - `trade_ratio` (`value_killed / value_lost` in minerals + gas)
  - `surviving_value_pct` (remaining squad value after victory)
  - `overkill_waste` (excess lethal damage queued on already-doomed targets)
  - `dps_uptime` (fraction of combat ticks firing vs. walking/repositioning)
  - `fight_duration_s`
- **Starter 8–10 unit scenarios** covering all 4 milestone units (e.g., `6 Lings vs Zealots/Probes`, `12 Speedlings vs Stalkers/Marines`, `6 Zealots vs Stalkers/Marines`, `16 Stim Marines vs Zealots+Stalkers`, `8 Blink Stalkers vs Stim Marines`, plus mirror parity checks).
- **Two-stage validation:**
  - *Stage 1 — Isolated arena:* Prove `win_rate` and `trade_ratio` gains against `a_move` and current `sparring/engine/micro.py` (and non-regression on extracted `StalkerSkill`/`ZealotSkill` scenarios).
  - *Stage 2 — Full-game gauntlet:* Plug into the **unmodified** v2 milestone procedures and re-run vs. Blizzard AI + `ArchonBot`/`PhoenixBot` with zero macro changes.

### B. Core Race-Agnostic Contact Micro Primitives (Layer 1)
- **Zero-overkill focus fire + threat-weighted target scoring *(reused from `base.py`, extended for T/Z)*** — Reuse `get_tick_damage_ledger`, `record_assigned_damage`, and `pick_best_target`; expand `estimate_unit_damage()` for Terran/Zerg weapons and armor, and deprioritize buildings while active combat threats are reachable.
- **Weapon-cooldown stutter-step *(reused in `StalkerSkill`, new for `MarineSkill`)*** — Move on weapon cooldown using `safe_retreat_point` multi-threat repulsion to kite shorter-range/melee enemies, and step *forward* between shots when chasing retreating or longer-range targets.
- **Melee surround / wrap-around & anti-bait *(reused in `ZealotSkill`, new for `ZerglingSkill`)*** — Reuse slot-capacity target spreading and non-cancel swing guards; add `Zergling`-specific flank/move-past wrap-around offsets when body-blocked by allies and ignore lone kiting bait when workers or key structures are exposed.
- **Injured unit preservation & safe-terrain Blink-back *(reused from `StalkerSkill` / `ZealotSkill`)*** — Keep damage-reactive Blink-back (`safe_retreat_point` pathable/playable-grid validation) and wounded pullback behind healthy frontliners.
- **Smart v1 combat abilities** — Engagement-timed `Marine` Stim (trigger on real contact, avoid double-stim/low-HP suicide); reuse `Stalker` defensive + cleanup/offensive Blink.
- **Pre-contact concave, squad cohesion & command throttling** — Fan units into a shallow arc before engaging, keep squads grouped to avoid 1-by-1 trickle-ins, and throttle/suppress redundant orders during attack windup to eliminate order churn.

### C. Clean Integration with `sparring/`
- **Toggleable opt-in dial** — Gate the shared micro controller behind a default-off dial in `sparring/engine/micro.py` (so `mimic_*` RQS calibrations stay unchanged until opted in).
- **Zero top-level `sc2` imports** — Keep pure-Python core modules testable with bare `unittest` and `pytest` (same contract as `mining/` and `milestones/`).

### D. Later Shelf (Out of v1 Scope)
- **Splash & spellcaster micro** — Baneling splits, Storm/Disruptor dodge, Siege Tank leapfrog, Medivac pickup/drop juggle, Ravager Corrosive Biles, Sentry Force Fields, Warp Prism juggle (note: many Protoss caster skills already exist in `archon/bot/skills/` for optional Stage 2+ consolidation).
- **Terrain & choke tactics** — High-ground/ramp vision control, choke holding, and mineral-line surround geometry.
- **Layer 2 tactical & strategic decisions** — Fight-or-flee combat simulation, multi-prong splitting/harass arbitration, and post-`M1` milestone transitions or reactive mid-game handoffs.
- **Bot adoption (`archon/` Stage 2 & `phoenix/` later)** — De-duplicate `archon/bot/skills/` in its own A/B-gated PR (with `create_ladder_zip.py` updated), and consider `phoenix/` adoption separately in an A/B-gated PR.

---

## Coupling Traps to Keep in Mind

1. **Attack-windup cancellation:** Issuing a move order before a projectile or melee swing completes drops effective DPS sharply; respect weapon cooldown and windup windows.
2. **`game_step` tension:** `mining/` peaked at `game_step=4`, whereas crisp stutter-step/Blink micro may prefer `game_step=2` (or self-throttling at `step=4`); measure both in the arena before changing full-game step rate.
3. **Overfitting to one `enemy_ai` profile:** A heuristic that dominates `a_move` may feed against `kite` or `smart` opponents; always evaluate across multiple opponent profiles.
4. **Bot isolation & ladder zip bundling (`AGENTS.md`):** Keep Stage 1 completely free of edits to `archon/`, `phoenix/`, or `overmind/`. In Stage 2, update `scripts/create_ladder_zip.py` so `ArchonBot.zip` bundles the new top-level package, otherwise ladder imports will fail.
5. **Preserving `archon`'s existing `micro_arena/` CLI:** Generalizing `micro_arena/runner.py` and `arena_bot.py` for multi-race registries must not break `archon/benchmarks/micro_scores.json` comparisons or existing `--skill` flags.
6. **Keep micro PRs separate from macro PRs:** Never mix contact-micro changes with build-order, production, or expansion changes in the same PR so regressions stay cleanly attributable.

---

## Open Scoping Questions for v1 Micro

- First implementation slice: extract `base.py` + `StalkerSkill`/`ZealotSkill` and add both `MarineSkill` + `ZerglingSkill` together, or add one net-new unit (`MarineSkill` or `ZerglingSkill`) first?
- Top-level package name: `combat/` vs. `micro/`?
- Concrete v1 success bar: minimum `trade_ratio` / `win_rate` gain in the isolated arena vs. `a_move` and current `TacticalController`, plus whether full-game win rate vs. Blizzard AI / `ArchonBot` / `PhoenixBot` is a hard gate for v1.
