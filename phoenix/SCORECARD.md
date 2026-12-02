# PhoenixBot Benchmark Scorecard, Modular Architecture & Iteration Progression

> **Live Snapshot:** `main` at `13cb155` (Iter 34 live on AI Arena `bot-id 772`) | **Online Season 2 (Comp 38):** **Division 4**, Elo **`1677`** (up `+84` Elo from `1593` Div 5; **`2W–0L`** since Iter 34 upload vs `72Tortoises (Z)` & `Osiris (P)`), **`57.25%` WR** | **Sparring Suite:** **`10W–0L`** (`9` core + `TankLibBot`) | **Local Arena Pool:** **`0` Defeats across all 11 runnable bots**

---

## 1. Local Benchmark Progression Across Iterations 30 → 34 (`PylonAIE_v4`)

| Opponent | Baseline (`eddf938`, Iter 30) | After Iter 32 (`0293c2e`) | After Iter 33 (`78605c7`) | After Iter 34 (`13cb155`) | Key Iter 34 Delta |
|---|---|---|---|---|---|
| **Sparring Suite** | `9W–0L` | `9W–0L` | `9W–0L` | **`10W–0L` (+ `TankLibBot` Victory)** | Added `TankLibBot` (`Molly` 1-1-1 archetype) — `0` surviving Tanks/Libs |
| **`ArchonBot` (Div 4 P)** | — *(Lost `#5166519`: `0v77` wk, `0.69x` trade)* | — | — | **Crushing Lead (`82v68` wk, `6525v1525` `4.28x` army, `1.85x` trade)** | **Flipped `#5166519` wipeout via `8` Archons + `16` Immortals + `7` Colossi** |
| `SmoothBrain` (T) | Victory `12:21` (`1.03x` trade, `21` Tank kills) | Victory `11:56` (`2.40x` trade) | Victory `11:20` (`2.43x` trade, `5` Tank kills) | **Victory `09:13` (`68v0` wk, `6850/875` `7.83x` trade, `2` Tank kills)** | **127s faster Victory; trade jumped `2.43x → 7.83x`** |
| `Mulebot` (T, 1673) | Victory (`~10:30` vs Marauder) | Crushing Lead (`83v9` wk) | Crushing Lead (`83v0` wk, `1.42x` trade) | **Victory `08:00` (`35v0` wk, `3600v0` army, `1625/525` `3.10x` trade)** | **Converted Timeout to `08:00` Victory (`3.10x` trade)** |
| `12PoolBot` (Z, 1821) | Victory `09:04` (`3.67x` trade) | Victory `10:30` (`3.22x` trade) | Crushing Lead (`56v3` wk, `3.60x` trade) | **Victory `11:25` (`27v0` wk, `4350v100` army, `7900/1525` `5.18x` trade)** | **Converted Timeout to Victory (`5.18x` trade)** |
| `Thssprtssbt_fan` (P, 1562) | Victory `09:57` (`3.40x` trade) | Strong Lead (`3.60x` trade) | Victory `10:13` (`17.9x` trade) | **Victory `10:20` (`44v1` wk, `6100v0` army, `4950/375` `13.2x` trade)** | Clean `10:20` Victory (`13.2x` trade) |
| `Creepy_strategies` (P) | Victory `10:52` (`6.68x` trade) | Victory `09:40` (`6.50x` trade) | Victory `10:25` (`20.1x` trade) | **Crushing Lead (`68v37` wk, `6625v425` `15.6x` army, `3275/0` `∞` trade)** | **`0` units & `0` Probes lost (`3,275 / 0` trade)** |
| `norman` (P, 1644) | Strong Lead (`67v72` wk) | Strong Lead (`1.54x` army, `1.98x` trade) | Strong Lead (`1.28x` army, `4.07x` trade) | **Crushing Lead (`51v26` wk, `3625v200` `18.1x` army, `3.41x` trade)** | **Army lead jumped `1.28x → 18.1x`; wiped natural** |
| `Clicadinha` (Z, 1731) | Crushing Lead (`33.7x` army) | Strong Lead (`2.11x` army, `2.45x` trade) | Crushing Lead (`3.82x` army, `12.46x` trade) | **Crushing Lead (`77v74` wk, `8725v1525` `5.72x` army, `15.41x` trade)** | **Army lead `3.82x → 5.72x`; trade `12.46x → 15.41x`** |
| `mini-puck` (P, 1590) | Behind (`66v85` wk, `0.69x` army) | Strong Lead (`1.63x` army) | Crushing Lead (`4.39x` army, `3.40x` trade) | **Crushing Lead (`77v67` wk, `8150v2725` `3.00x` army, `1.68x` trade)** | **`+10` workers, `3.00x` army lead, `13,700` killed** |
| `VeTerran-revived` (T, 1932) | Strong Lead (`2.71x` army) | Strong Lead (`2.14x` army) | Lead (`82v72` wk, `1.10x` army) | **Strong Lead (`41v39` wk, `2725v1600` `1.70x` army, `900/275` `3.27x` trade)** | **Army lead `1.10x → 1.70x`; `3.27x` trade** |
| **`who` (R→T, 2044, Div 1)** | **`08:10` Defeat (`71` Banshee kills)** | Held Protoss (`14:17`) | Zerg `81v56` wk (`+25` wk) | **Strong Lead (`37v62` wk, `7475v3600` `2.08x` army, `2750/100` `27.5x` trade)** | **Flipped Div 1 2-Port Banshee Defeat → `2.08x` army & `27.5x` trade (`84 → 12` Banshee kills)** |
| `MicroMachine` (T, 2111, Div 1) | Losing (`0v10575` army) | `12:03` Defeat | Survived `12:44` | **Survived full `12:15` (`Timeout`)** | Zero Defeats across all 11 local bots |

*(Non-runnable local Python 3.12 / startup bots: `sludgement2-revived`, `Thssprtssbt`, `oberon` — both `sludgement2-revived` and `Thssprtssbt` defeated live on AI Arena.)*

---

## 2. Modular Architecture (`phoenix/bot/` — [PR #143](https://github.com/ferryzhou/sc2_bots/pull/143), `13cb155`)

Replaced the `5,104`-line single-file monolith with 6 focused, single-responsibility modules:

| Module | Lines | Responsibility |
|---|---|---|
| [`bot/main.py`](./bot/main.py) | `341` *(down `-93.3%` from `5,104`)* | Top-level `PhoenixBot` lifecycle (`on_start`, `on_step`, `on_unit_created`, `on_end`) & high-level attack/stage orchestration |
| [`bot/consts.py`](./bot/consts.py) | `192` | Unit compositions (`ARMY_COMP`, `CHARGELOT_*`, `CAPITAL_AIR_COMP`), unit-type sets, and timing/supply constants |
| [`bot/intel.py`](./bot/intel.py) | `637` | `IntelMixin`: expansion verification (`_update_enemy_expanded`), composition supply reads, `_unexpanded_two_base_hold`, rush/all-in/contain reads |
| [`bot/strategy.py`](./bot/strategy.py) | `401` | `StrategyMixin`: reactive `_choose_army_comp`, safe 3rd-base `_desired_bases`, `_is_engageable_home_raider` |
| [`bot/macro.py`](./bot/macro.py) | `1,934` | `MacroMixin`: unified priority budget allocator, Robo/Stargate training, `_morph_archons`, `TemplarArchives` CIA scaling, upgrades & Chrono |
| [`bot/micro.py`](./bot/micro.py) | `1,801` | `MicroMixin`: combat-units-first targeting, `Archon` splash micro, per-base mineral-line Observer anchoring, multi-base AA guard split |

---

## 3. Iteration Progression Summary

- **Iteration 31 ([PR #134](https://github.com/ferryzhou/sc2_bots/pull/134), `017c84f`):** Universal mineral-line flyer & Cloaked Banshee/Oracle defense (`_ground_engage_pos`, `_is_engageable_home_raider`, multi-base defender splitting, `190s` Robo + `195s` Observer #1).
- **Iteration 32 ([PR #135](https://github.com/ferryzhou/sc2_bots/pull/135), `0293c2e`):** Unified `(reserve_m, reserve_g)` → `(free_m, free_g)` priority budget allocator replacing 9 competing `saving_for_*` flags, uninterrupted Probe production + `+6` transfer Probes on 3+ bases, faster 3rd/4th/5th Nexuses. **Promoted live from Division 5 (`1593` Elo) → Division 4 (`1677` Elo)!**
- **Iteration 33 ([PR #142](https://github.com/ferryzhou/sc2_bots/pull/142), `78605c7`):** Raised `LIGHT_TRIGGER` (`5.0 → 10.0`), decoupled `TwilightCouncil` & 2nd/3rd `RoboticsFacility`/`Stargate` scaling, Observer `8–9` tile hover + Cyclone `Lock-On` break, 3–4 base Lanchester staging (`38/46/68` supply), cross-map Hellion/Reaper anti-kite-lure filter, `_fortified_static_supply` & high-ground 1-base ramp rallying.
- **Iteration 34 ([PR #143](https://github.com/ferryzhou/sc2_bots/pull/143), `13cb155`):**
  1. **Modularized `phoenix/bot/`** (`5,104`-line `main.py` → `341` lines + 5 focused modules).
  2. **CIA `Archon` Tech & Observer Discipline (`#5166519 ArchonBot`):** Decoupled `TemplarArchives` (ordered after `Robo #2` + `Charge`), surplus-gas WarpGate `HighTemplar` → `_morph_archons`, `Archon` biological-splash micro, Psionic accounting, and `<=3` non-detection Observer cap.
  3. **2-Base Anti-All-In Hold (`#5166517 Molly` 5-Rax, `#5166228 saycheese` 6-Gate, `TankLibBot`):** Fixed premature `_established_macro` latch; added `_unexpanded_two_base_hold` (`03:15–06:30`) to cap bases at `2` and Probes at `38` while boosting to `5–6` Gateways + `2` Natural Shield Batteries and holding defender's advantage until `38` army supply.
  4. **Combat-Units-First Targeting & Proxy-Nexus Filter (`#5166520 RealAura`):** Prioritized non-worker combat units over `40`-HP pulled workers in `ShootTargetInRange` & `reachable_units`, ignored proxy townhalls `< 45` tiles from Main, and detected early worker+unit rushes.
  5. **Multi-Base Banshee/Cloak Defense (`who` Div 1 `2044` Elo):** Per-base anchored home Observers (`<=7.5` tiles of ready Nexuses), secondary-base AA Stalker guard (`2–3` Stalkers vs `>=2` Banshees/Oracles), tightened void-space flyer filtering, and `Forge` + mineral-line `PhotonCannon`s enabled during active `_home_threat()`.
