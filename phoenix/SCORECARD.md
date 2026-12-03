# PhoenixBot Benchmark Scorecard, Modular Architecture & Iteration Progression

> **Live Snapshot:** Iteration 38 shipped on `main` (uploaded to AI Arena `bot-id 772`) | **Unit Tests:** **`15/15` passing** ([`phoenix/tests/test_invariants.py`](./tests/test_invariants.py)) | **Online Verification:** **`#5171880 saycheese` (Elo `1696`) WIN `11:26`** | **Sparring Suite:** **`10W–0L`** (`9` core + `TankLibBot`) | **`ArchonBot` Mirror:** **Victory `10:49`** (`83v0` wk, `9,200v200` army, `3.21x` trade)

---

## 1. Local Benchmark Progression Across Iterations 30 → 35 (`PylonAIE_v4`)

| Opponent | Baseline (`eddf938`, Iter 30) | After Iter 33 (`78605c7`) | After Iter 34 (`13cb155`) | After Iter 35 (Refactored) | Key Iter 35 Delta |
|---|---|---|---|---|---|
| **Sparring Suite** | `9W–0L` | `9W–0L` | `10W–0L` (+ `TankLibBot`) | **`10W–0L` (`twelvepool`, `massling`, `fourgate`, `stalker`, `banshee`, `voidray`, `macroterran`, `macroroach`, `macroprotoss`, `tanklib`)** | **100% zero-regression pass across all 10 archetypes** |
| **`ArchonBot` (Div 4 P)** | *(Lost `#5166519`: `0v77` wk, `0.69x` trade)* | — | Crushing Lead (`82v68` wk, `6525v1525` `4.28x` army, `1.85x` trade) | **Victory `13:18` (`83v1` wk, `10125v100` `101x` army, `16375/6650` `2.46x` trade)** | **Converted Timeout → Outright `13:18` Victory (`2.46x` trade)** |
| `mini-puck` (P, 1590) | Behind (`66v85` wk, `0.69x` army) | Crushing Lead (`4.39x` army) | Crushing Lead (`77v67` wk, `8150v2725` `3.00x` army) | **Victory `11:52` (`82v0` wk, `10125v0` army, `11200/5500` `2.04x` trade)** | **Converted Timeout → Outright `11:52` Victory (`82v0` wk)** |
| `SmoothBrain` (T) | Victory `12:21` (`1.03x` trade) | Victory `11:20` (`2.43x` trade) | Victory `09:13` (`68v0` wk, `7.83x` trade) | **Victory `08:34` (`66v0` wk, `4325v0` army, `6850/525` `13.05x` trade)** | **`39s` faster Victory; trade jumped `7.83x → 13.05x`** |
| `Mulebot` (T, 1673) | Victory (`~10:30`) | Crushing Lead (`83v0` wk) | Victory `08:00` (`3.10x` trade) | **Victory `11:43` (`82v0` wk, `9575v225` army, `11375/1800` `6.32x` trade)** | **Clean Victory; trade doubled `3.10x → 6.32x`** |
| `12PoolBot` (Z, 1821) | Victory `09:04` (`3.67x` trade) | Crushing Lead (`56v3` wk) | Victory `11:25` (`5.18x` trade) | **Victory `09:29` (`39v0` wk, `3325v75` army, `5500/800` `6.88x` trade)** | **`116s` faster Victory; trade `5.18x → 6.88x`** |
| `Creepy_strategies` (P) | Victory `10:52` (`6.68x` trade) | Victory `10:25` (`20.1x` trade) | Crushing Lead (`68v37` wk, `15.6x` army) | **Victory `11:43` (`63v0` wk, `10775v500` army, `5800/375` `15.47x` trade)** | **Converted Timeout → Outright `11:43` Victory (`15.47x` trade)** |
| `Thssprtssbt_fan` (P, 1562) | Victory `09:57` (`3.40x` trade) | Victory `10:13` (`17.9x` trade) | Victory `10:20` (`13.2x` trade) | **Victory `11:00` (`64v0` wk, `6650v300` army, `5250/550` `9.55x` trade)** | **Clean `11:00` Victory (`64v0` wk, `9.55x` trade)** |
| `norman` (P, 1644) | Strong Lead (`67v72` wk) | Strong Lead (`1.28x` army) | Crushing Lead (`51v26` wk, `18.1x` army) | **Victory `08:37` (`55v0` wk, `5175v0` army, `5225/375` `13.93x` trade)** | **Converted Timeout → Outright `08:37` Victory (`13.93x` trade)** |
| `Clicadinha` (Z, 1731) | Crushing Lead (`33.7x` army) | Crushing Lead (`3.82x` army) | Crushing Lead (`77v74` wk, `5.72x` army, `15.41x` trade) | **Crushing Lead (`82v156` wk, `9650v500` `19.3x` army, `8125/400` `20.31x` trade)** | **Army lead `5.72x → 19.3x`; trade `15.41x → 20.31x`** |
| `VeTerran-revived` (T, 1932) | Strong Lead (`2.71x` army) | Lead (`82v72` wk, `1.10x` army) | Strong Lead (`41v39` wk, `1.70x` army) | **Crushing Lead (`82v18` wk, `6100v1650` `3.70x` army, `8875/10050` trade)** | **`+64` worker lead (`82v18`); army lead `1.70x → 3.70x`** |
| **`who` (R, 2044, Div 1)** | `08:10` Defeat (`71` Banshee kills) | Zerg `81v56` wk (`+25` wk) | Terran `2.08x` army, `27.5x` trade | **Strong Lead vs Zerg (`80v55` wk, `9325v5775` `1.61x` army, `6325/5000` `1.27x` trade)** | **`+25` workers, `1.61x` army & positive `1.27x` trade vs Div 1 SwarmHost/Spine** |
| `MicroMachine` (T, 2340, Div 1 #1) | Losing (`0v10575` army) | Survived `12:44` | Reached `12:15` (`4v81` wk, `2400` killed at `500s` wall) | **`12:58` (`459.8s` wall; `4775` army killed — `2.0x` Iter 34)** | **~10% faster step execution reached `12:58` inside `460s` wall; doubled kills vs #1 Div 1** |

*(Non-runnable local Python 3.12 / startup bots: `sludgement2-revived`, `Thssprtssbt`, `oberon` — both `sludgement2-revived` and `Thssprtssbt` defeated live on AI Arena.)*

---

## 2. Structural Refactoring (`phoenix/bot/` — Iteration 35)

Decomposed the remaining giant methods (`_macro` at `1,308` lines / `155` `if`s, `_micro` at `852` lines / `116` `if`s, `_defend_home_threat` at `356` lines, `_micro_observers` at `263` lines, and `on_step` at `210` lines) into **10 cohesive domain modules** and **114 single-responsibility functions** (`47.5` lines average; **max method length reduced `-91.4%` from `1,308` lines → `112` lines**, and actual code volume reduced **`-27%` from `207 KB` → `151 KB`**):

| Module | Iter 34 Lines (Max Fn) | Iter 35 Lines (Funcs / Max Fn) | Responsibility |
|---|---|---|---|
| [`bot/main.py`](./bot/main.py) | `341` (`on_step`: `210L`) | **`182`** (`5` fns / `on_step`: **`49L`**) | Executive `PhoenixBot` lifecycle & 49-line `on_step` coordinator |
| [`bot/helpers.py`](./bot/helpers.py) | *(duplicated inline)* | **`134`** (`13` fns / `18L`) | `BotHelpersMixin`: shared unit/gate/tech/upgrade queries, `_queue_structure`, Blink & Alignment helpers |
| [`bot/consts.py`](./bot/consts.py) | `192` | **`197`** (`1` fn / `_comp`: `6L`) | Compact `_comp()` army compositions, static defense weights, and target priority sets |
| [`bot/intel.py`](./bot/intel.py) | `637` (`70L`) | **`598`** (`19` fns / `52L`) | `IntelMixin`: expansion/proxy verification, deduplicated `_home_threat_units`, rush/2-base-hold/emergency reads |
| [`bot/strategy.py`](./bot/strategy.py) | `401` (`120L`) | **`495`** (`9` fns / `99L`) | `StrategyMixin`: reactive `_choose_army_comp`, `_desired_bases`, `_ground_engage_pos`, `_evaluate_push_hazards`, `_update_attack_decision` |
| [`bot/production.py`](./bot/production.py) | *(inside `macro.py`)* | **`551`** (`13` fns / `88L`) | `ProductionMixin`: Robo/Stargate/Observer/`_morph_archons` training, tracker repair, research, Chrono |
| [`bot/macro.py`](./bot/macro.py) | `1,934` (`_macro`: **`1,308L`**) | **`1,275`** (`19` fns / **`112L`**) | `MacroMixin`: decomposed priority budget planner (`_plan_supply_and_pylons`, `_plan_tech_progression`, `_plan_gateway_spawns_and_scaling`, etc.) |
| [`bot/defense.py`](./bot/defense.py) | *(inside `micro.py`)* | **`837`** (`14` fns / **`106L`**) | `DefenseMixin`: Probe proxy pull & evacuation, `_step_single_observer`, deduplicated `_unrevealed_merge_point`, multi-base defense splitting |
| [`bot/micro.py`](./bot/micro.py) | `1,801` (`_micro`: **`852L`**) | **`966`** (`14` fns / **`107L`**) | `MicroMixin`: `_shoot_best_in_range`, `_select_engagement_target`, `_find_offensive_blink_pos`, `_maneuver_engaged_unit`, `_march_with_cohesion` |
| [`bot/tuning.py`](./bot/tuning.py) & [`bot/compat.py`](./bot/compat.py) | `184` | **`184`** (`7` fns / `27L`) | Cross-entropy parameter optimizer & 4.10 Linux client compatibility patch |

---

## 3. Iteration Progression Summary

- **Iteration 31 ([PR #134](https://github.com/ferryzhou/sc2_bots/pull/134), `017c84f`):** Universal mineral-line flyer & Cloaked Banshee/Oracle defense (`_ground_engage_pos`, `_is_engageable_home_raider`, multi-base defender splitting, `190s` Robo + `195s` Observer #1).
- **Iteration 32 ([PR #135](https://github.com/ferryzhou/sc2_bots/pull/135), `0293c2e`):** Unified `(reserve_m, reserve_g)` → `(free_m, free_g)` priority budget allocator, uninterrupted Probe production + `+6` transfer Probes on 3+ bases. **Promoted live from Division 5 (`1593` Elo) → Division 4 (`1677` Elo)!**
- **Iteration 33 ([PR #142](https://github.com/ferryzhou/sc2_bots/pull/142), `78605c7`):** Raised `LIGHT_TRIGGER` (`5.0 → 10.0`), decoupled `TwilightCouncil` & 2nd/3rd `RoboticsFacility`/`Stargate` scaling, Observer `8–9` tile hover + Cyclone `Lock-On` break, 3–4 base Lanchester staging, `_fortified_static_supply` & high-ground 1-base ramp rallying.
- **Iteration 34 ([PR #143](https://github.com/ferryzhou/sc2_bots/pull/143), `13cb155`):** Initial 6-file split from `5,104`-line `main.py`; `TemplarArchives` + `Archon` splash + `<=3` non-detection Observer cap; `_unexpanded_two_base_hold` (`03:15–06:30`); combat-units-first targeting & proxy-Nexus filter; per-base mineral-line Observer anchoring & AA Stalker base guards.
- **Iteration 35 (Structural Refactoring + PvP Cloak/Staging Fixes):**
  1. **True Method-Level Decomposition:** Split `macro.py` (`1,308`-line `_macro`) into `production.py` + 19 focused planner methods (`<=112L`), split `micro.py` (`852`-line `_micro` + `356`-line `_defend_home_threat`) into `defense.py` + `micro.py` (`<=107L`), extracted `BotHelpersMixin` (`helpers.py`) to eliminate ~55KB of duplicated boilerplate, and slimmed `main.py` `on_step` to `49` lines.
  2. **Unarmed Enemy `Observer` False-Detection Fix (`intel.py`, `defense.py`, `helpers.py`):** Excluded unarmed enemy `Observer`s (`u.is_cloaked == True`) and burrowed `CreepTumor`s from latching `_need_detection` or hijacking Observer/army cloak logic — converting `ArchonBot`, `mini-puck`, `Creepy_strategies`, and `norman` into outright Victories!
  3. **3-Base Immediate Lanchester Staging, PvP Splash Transition & `900m` Mineral-Dump Valve (`strategy.py`, `macro.py`):** Closed the `05:30–06:30` 3rd-Nexus staging gap against low `Tuner` `attack_at_supply` samples, added 3-base `Colossus` transition vs enemy `Colossi`/`2+ Archons` once `>=4` Immortals are out, and allowed Chargelot warp-ins above `900` free minerals even vs splash.
- **Iteration 36 (5-Whys Live Div 4/5 Loss Audit + Invariant Test Suite):**
  1. **Gas/Mineral Balance (`macro.py`):** Added `_desired_workers_per_gas` (`2` at `350g`, `1` at `600g`) and saturation-gated `_desired_gas_buildings` (`2/4/6/8` by workers, stop adding Assimilators at `350g`); blocked 3rd Robo on 2–3 bases and extra Robos vs `VOIDRAY` comps. Reduced `@06:00` gas float from `650–823g` → `288–351g`.
  2. **Colossus Supply-Left & 8s-Timeout Deadlock Fix (`production.py`, `macro.py`):** Added `+4` `supply_buf` when `RoboticsBay` is up/pending, reserved `(300, 200)` for `Colossus` even while the next Pylon is warping (`supply_left < 6`), extended Colossus save window to `14s`, and guaranteed up to `3` Colossi once `RoboticsBay` is ready & `>=3` Immortals are out.
  3. **Twilight & Forge Unstarvation + Smart `Charge`-First (`production.py`, `macro.py`, `strategy.py`):** Removed `reserve_m == 0` gate on idle `TwilightCouncil` & `Forge` `+1 Weapons` research; extracted `_next_twilight_upgrade` prioritizing `Charge` vs Marauder-heavy Bio (without Tanks) and PvP ground while keeping `Blink` first vs Siege Tanks (and raised Chargelot tank-breaker threshold `4 → 8`).
  4. **Anti-Trickle Tank-Contain Leash (`defense.py`):** Kept ramp/townhall hold leash when severely outnumbered (`< 75%` of `>= 10`-supply enemy) and only outer non-Nexus structures are shelled.
  5. **Automated Invariant Unit Tests (`phoenix/tests/test_invariants.py`):** Added `11/11` fast, deterministic unit tests locking all 5 systematic invariants + AST symbol/method-size checks. Local results: **`10W–0L` sparring**, **`ArchonBot` Victory `11:05` (`82v0` wk, `3.16x` trade)**, **`VeTerran-revived` `82v1` wk / `18.8x` army / `3` Colossi**, **`Mulebot` Victory `07:15` (`1,300/0` trade)**.
- **Iteration 37 (Early Victory Conversion, Latest Loss Fixes & `1800s` Strong-Opponent Benchmarks):**
  1. **Early Victory Conversion (`strategy.py`):** Added `overwhelming_lead` (`forces_supply >= 32` and `>= 2.2x` tracked enemy supply when `sim_enemy_sup >= 6` and `known_heavy_siege == 0`) to push immediately without waiting for `46–68` staging supply, and `dominant_push` (`forces_supply >= 22` and `>= 2.0x` enemy supply with `known_heavy_siege == 0`) so a crushing push never regroups. Guarded against fog-of-war false positives and Siege Tank lines (validated by `VeTerran-revived` `1800s` testing).
  2. **Fast Parallel Cleanup Sweep (`main.py`, `micro.py`):** Sorted `expansions_generator` by actual `expansion_locations_list` nearest the enemy main first, and added `_dispatch_cleanup_scouts` to peel 3 fast Stalkers/Zealots to sweep unseen expansions in parallel when `not self.enemy_structures` (fixes `Pigeon` taking `18:39` after wiping their army at `07:58`).
  3. **Proxy 3-Gate Zealot & 1-Base 6-Gate Fixes (`protoss_builds.yml`, `macro.py`):** Fixed `OneBaseDefense` (`#5171805 PerilousProtossBot`) to train `19 zealot` + `21 stalker` + `24 stalker` before extra Gateways; extracted `_desired_worker_target` (`#5171299 saycheese`) staging Probes during `_unexpanded_two_base_hold` (`28 → 34 → 38` gated by army supply `16`/`26`) and delaying `RoboticsFacility` until `army_supply >= 12.0`.
  4. **Verification (`14/14` unit tests, `10W–0L` sparring, `1800s` strong-opponent benchmarks):**
     - `phoenix/tests/test_invariants.py`: **`14/14` PASS** (+3 new Iteration 37 tests).
     - **Sparring Suite:** **`10W–0L`** (`fourgate`, `stalker`, `twelvepool`, `massling`, `banshee`, `voidray`, `macroterran`, `macroroach`, `macroprotoss`, `tanklib`).
     - **`ArchonBot` Mirror:** **Victory `10:49`** (`83v0` wk, `9,200v200` army, `9,075/2,825` `3.21x` trade — faster than Iter 36 `11:05` and Iter 35 `13:18`).
     - **`1800s` Strong Opponents (Next Late-Game Frontiers):** `VeTerran-revived` (`22:25` Defeat: led `82v65` wk & `3` Colossi at `14:00` before `3` Banshees killed `71` units across 5 unprotected bases); `who` (`22:15` Timeout: positive `24,500/20,475` `1.20x` trade vs SwarmHost/Spine turtle); `Clicadinha` (`1800s` wall timeout).
- **Iteration 38 (`OneBaseDefense` Watchdog Deadlock Fix from Online Match Verification):**
  1. **Online Match Verification:** `#5171880 saycheese` (Elo `1696`, 1-base 6-Gate) flipped to **WIN (`11:26`)**; `#5171879 PerilousProtossBot` (Proxy 3-Gate Zealot + Forge) exposed a `01:19–03:15` build-order deadlock where Probe/Zealot losses dropped supply below `21` while `and not self._defense_opening` in `_check_build_order_watchdog` blocked handoff to `_macro()` until `BUILD_ORDER_DEADLINE` (`195s`).
  2. **Watchdog Fix (`macro.py`, `test_invariants.py`):** Removed `not self._defense_opening` from `emergency_handoff` when `in_main_breach` and `CyberneticsCore` is started, and added `defense_stalled` handoff (`time >= 115s` or `minerals >= 240` with `CyberneticsCore`). Verified **`15/15` unit tests PASS** + `fourgate` & `twelvepool` **Victories**.
