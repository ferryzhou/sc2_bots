# Milestone-Driven Bot Idea Pool (v1)

> **Status:** Working idea pool (brainstorming stage — intentionally lightweight, not a rigid architecture spec).  
> **v1 Focus:** **Early rush and timing-attack strategies** — heavily procedural, milestone-driven, offline-iterable, and deterministically measurable in headless SC2.

Existing rush/timing presets already in `sparring/configs/` that can serve as v1 candidates:
- **Protoss:** `protoss_proxy_4gate`, `protoss_blink_timing`, `mimic_zealocalypse`, `mimic_arpy`
- **Terran:** `terran_2base_bio_stim`, `terran_cloaked_banshee`, `mimic_zig_reapers`
- **Zerg:** `zerg_12pool_rush`, `zerg_roach_ravager_timing`, `mimic_12poolbot`

---

## Core Design Principles (Learned from `mining/`)

1. **Separate interface from implementation:** Callers pass typed intents/config; internal heuristics, geometry, or solvers can be swapped or swept freely.
2. **Separate task ("what") from execution ("how"):** Callers express the target outcome or allocation (e.g. `workers_per_gas=3`, `vespene_cap=100`, target milestone `M1`), not per-frame unit commands.
3. **Separate from other operations:** Each module maintains an explicit ownership / non-interference contract (e.g. `excluded_tags` + `_is_non_mining_worker` in `mining/controller.py`) so changes cannot silently break unrelated behavior.
4. **Independent closed-loop benchmark → guaranteed improvements:** Each module ships with its own deterministic headless SC2 benchmark (like `mining/benchmark.py`), letting improvements be proven in isolation before composing them.

---

## Idea Pool (v1)

### A. Visibility & Milestone Measurement
- **[Built] Milestone Stopwatch + Waste Breakdown** (`milestones/`) — Run a target milestone in headless SC2 and emit `T_built`, `T_arrive`, plus where seconds were lost: supply-block time, mineral/gas float, builder delay (gap between affordable frame and build start), and idle production time.
- **[Candidate v1] Reference Milestone Benchmarks from Replays** — Reuse `sparring/reproduce/extractor.py` to extract milestone timestamps from real AI Arena / pro replays as concrete targets to beat or match.

### B. Structuring Rushes & Timings as Milestones
- **[Built] Minimal 3-Milestone Template (`M0 → M1 → M2`)** (`milestones/configs/`)
  - `M0` *(optional safety anchor)*: e.g., ramp wall / 1 Adept / 1 Reaper / 2 Lings (skippable on pure all-ins like Proxy 4-Gate or 12-Pool).
  - `M1` *(launch spike)*: exact army + key upgrade + transport/proxy readiness.
  - `M2` *(follow-up / sustain)*: continuous reinforcement flood or behind-the-push transition.
- **[Built] Score `T_arrive(M1)`, Not Just `T_built(M1)`** — Measure arrival at the staging point / enemy natural, naturally rewarding pre-marching and proxy/forward staging.
- **[Built] Critical-Path Synchronization ("Slack Diagnostics")** — Track `max(T_upgrade, T_army_count, T_transport_or_proxy)` and log the gap between tracks so hidden drift is immediately visible (e.g., Blink finishing 18s before the 8th Stalker, or Marines waiting 20s on Stim).
- **[Built] Pair `T_arrive(M1)` with `Sustain60s`** — Record reinforcement supply arriving in the 60s after `M1` to avoid optimizing launch speed by hollowing out follow-up power (unless explicitly an all-in).

### C. Small, Standalone Execution Modules
- **[Built — PR #380] `mining/`** — Optimal 12-worker split, close-patch priority, multi-base rebalancing, vespene-cap ramp-down, and dual-leg speed-mining (`+11.0%` to `+13.9%` minerals at `game_step=4`).
- **[Built] Builder Pre-Dispatch** (`sparring/engine/macro_exec.py`) — Send a worker `walk_time` before resources hit cost (`minerals >= cost - income_rate * walk_time`) so key structures start on the exact frame resources arrive.
- **[Built] Soft Resource Reservation** (`sparring/engine/macro_exec.py`) — Temporarily hold back lower-priority spending (extra workers, basic units) when a high-priority milestone item (expand, Orbital, tech building, upgrade) is nearly affordable.
- **[Built] Dynamic Supply Lookahead** (`SupplyPolicy.DYNAMIC_LOOKAHEAD`) — Replace fixed `supply_buffer` with `production_rate × supply_build_time - pending_supply` to avoid both early over-building and mid-game supply blocks.
- **[Built] Pre-March Lead Time** (`tactics.pre_march_lead_s`) — Move out when `upgrade_remaining_s <= march_time_s` so Stim/Blink/Ling Speed finishes right upon arrival.
- **[Candidate v1] Tight Race-Mechanic Helpers** — Critical-path Chrono Boost targeting (P), instant Orbital reserve & MULE drops (T), zero-drift Queen Inject + `<3` larva spending (Z).
- **[Candidate v1] Demand-Driven Gas Pull & Re-entry** — Extend `mining/`'s `vespene_cap` so workers pull off gas once the milestone's remaining gas is banked and re-enter in time for the next gas milestone.
- **[Candidate v1] Low-Walk-Cost Building Placement** — Place early buildings near the mineral-line/worker path (and respect ramp walls when required) to cut lost mining trips and prevent stuck units.

### D. Offline Iteration & Procedure Optimization
- **[Candidate v1] Two-Stage Offline Evaluation**
  - *Stage 1 — Solitaire Timing Bench:* Deterministic, zero opponent variance (`T_arrive(M1)`, slack diagnostics, `Sustain60s`, waste breakdown).
  - *Stage 2 — Small Defender Gauntlet:* Sanity-check against a few fixed sparring defenders plus ArchonBot/PhoenixBot to confirm faster timings win more games.
- **[Built] Prerequisite-Driven Steps** (`milestones/procedures/*_opt.yml`) — Replace brittle `at_time_s` wall-clock triggers with prerequisite/state readiness so downstream milestones automatically pull earlier when low-level execution improves.
- **[Candidate v1] Headless SC2 Parameter Sweeps** — Hold a milestone fixed and sweep a handful of procedure knobs (worker count before expand, gas timing, chrono target) using the same pattern as `mining/benchmark.py --mode sweep`.
- **[Built] Execution Dials** — Keep execution helpers toggleable (`speed_mining`, `pre_dispatch_builders`, `pre_march_lead_s`, `reserve_resources`) so the same milestone strategy works as both a sharp competitive timing bot and a calibrated sparring/mimic partner.
- **[Later Shelf] Fast Calibrated Macro Simulator** — Lightweight pure-Python simulator calibrated to `mining/` income rates for searching thousands of build-order schedules, only if headless SC2 sweeps feel too slow.

### E. Later Shelf (Out of v1 Scope)
- **Contact Micro Optimization** — Unit-vs-unit fight execution (can be benchmarked independently using `micro_arena/`).
- **Scouting & Reactive Milestone Switching** — Separate scouting emitting intel beliefs to swap active milestones (plus pre-`M1` emergency defense interrupts).
- **Full Late-Game Adaptive Macro** — Multi-base tech switching and dynamic composition adaptation.

---

## Coupling Traps to Keep in Mind

1. **Single-writer unit ownership:** Prevent two modules from issuing conflicting orders to the same worker/unit tag on the same frame (generalize `excluded_tags` when needed).
2. **Budget contention:** Unreserved worker/unit spend can starve key timing items (as seen on `mimic_zig_reapers`, where faster mining shifted `ORBITALCOMMAND` by `+7.8s`).
3. **Pre-dispatch vs. mining tradeoff:** Sending a builder earlier cuts build delay at the cost of lost mining trips; evaluate net impact via `T_arrive(M1)`.
4. **Tick-rate (`game_step`) decoupling:** Mining peaked at `game_step=4`, micro often wants `2`, and strategy only needs `8–16`; let modules self-throttle internally if needed.
5. **Optimization vs. mimicry objective:** Competitive bots minimize `T_arrive(M1)` (with safety constraints), while mimics match `|T_cand - T_ref|`.

---

## Open Scoping Questions for v1 Rush / Timing

- Which target archetypes and races are in v1 (e.g., 1 rush + 1 two-base timing in one race, or 1 canonical build per race across P/T/Z)?
- What is the primary v1 success bar (fastest `T_arrive(M1)` solitaire, win rate vs. a fixed defender gauntlet, or dual-use for both sparring and ladder bots)?
- What is the first concrete piece to plan once scope is locked (e.g., Milestone Stopwatch / Timing Benchmark on the chosen v1 builds)?
